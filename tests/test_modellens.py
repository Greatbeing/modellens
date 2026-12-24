#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ModelLens core unit tests — stdlib only, no network.

Run: python -m unittest discover -s tests -v
These cover the logic the package is built on: scoring, verdicts, p95, the
history store, recommendations, discovery/pricing parsing, and the MCP wire
protocol. Network is stubbed; nothing here calls a real gateway.
"""
import json
import math
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

import modellens as M  # noqa: E402


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def row(ok, status=200, lat=None, endpoint="e", model="m", probed_at=None):
    # Default probed_at is *now*: a row with no explicit timestamp is fresh
    # evidence. Tests about staleness pass explicit old timestamps + now.
    return {"endpoint": endpoint, "model": model, "ok": ok, "status": status,
            "latency_ms": lat, "probed_at": probed_at or _now_iso()}


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


class ScoreModelTest(unittest.TestCase):
    def test_empty_is_untested(self):
        s = M.score_model([])
        self.assertEqual(s["verdict"], "untested")
        self.assertEqual(s["score"], 0.0)

    def test_all_404_is_dead(self):
        s = M.score_model([row(False, 404) for _ in range(5)])
        self.assertEqual(s["verdict"], "dead")
        self.assertEqual(s["score"], 0.0)

    def test_all_429_is_quota_blocked(self):
        s = M.score_model([row(False, 429) for _ in range(5)])
        self.assertEqual(s["verdict"], "quota_blocked")
        self.assertEqual(s["score"], 0.0)

    def test_zero_success_scores_zero_even_with_latency(self):
        # Failures that are not cancellations (e.g. 500) still score 0.
        s = M.score_model([row(False, 500, lat=10.0)])
        self.assertEqual(s["score"], 0.0)
        self.assertEqual(s["success_rate"], 0.0)

    def test_cancel_rate_drives_unreliable(self):
        rows = [row(True, 200, 100.0) for _ in range(7)] + [row(False, 0) for _ in range(3)]
        s = M.score_model(rows)
        self.assertGreaterEqual(s["cancel_rate"], 30.0)
        self.assertEqual(s["verdict"], "unreliable")

    def test_healthy_threshold(self):
        s = M.score_model([row(True, 200, 2000.0) for _ in range(10)])
        self.assertEqual(s["verdict"], "healthy")

    def test_high_latency_is_mixed_not_healthy(self):
        s = M.score_model([row(True, 200, 5000.0) for _ in range(10)])
        self.assertEqual(s["success_rate"], 100.0)
        self.assertEqual(s["verdict"], "mixed")

    def test_score_formula(self):
        # success 100% (50) + latency 4000ms -> latency_score 50 (30) + cancel 0 (100) (20)
        s = M.score_model([row(True, 200, 4000.0) for _ in range(20)])
        # success is scored on the Wilson lower bound of 20/20, not the raw 100%
        expected = (M.wilson_lower(20, 20) * 100 * 50 + 50 * 30 + 100 * 20) / 100
        self.assertAlmostEqual(s["score"], round(expected, 1), places=1)

    def test_p95_nearest_rank(self):
        lats = [100 + i * 10 for i in range(21)]
        s = M.score_model([row(True, 200, lat) for lat in lats])
        self.assertEqual(s["p95_latency_ms"],
                         sorted(lats)[math.ceil(0.95 * len(lats)) - 1])

    def test_p95_requires_20_samples(self):
        s = M.score_model([row(True, 200, 100.0) for _ in range(19)])
        self.assertIsNone(s["p95_latency_ms"])


class StaleTest(unittest.TestCase):
    NOW = 1790000000.0  # fixed "now" so age math is deterministic

    def _rows(self, age_hours, ok=True, status=200, lat=200.0, n=10):
        ts = _iso(self.NOW - age_hours * 3600)
        return [row(ok, status, lat, probed_at=ts) for _ in range(n)]

    def test_fresh_success_stays_healthy(self):
        s = M.score_model(self._rows(0.5), now=self.NOW)
        self.assertEqual(s["verdict"], "healthy")
        self.assertAlmostEqual(s["age_hours"], 0.5, places=1)

    def test_old_success_becomes_stale_score_kept(self):
        # Staleness is a verdict, not a score penalty: the evidence is old,
        # not bad. The score stays so ranking still shows how good it *was*.
        s = M.score_model(self._rows(7), now=self.NOW)
        self.assertEqual(s["verdict"], "stale")
        self.assertGreater(s["score"], 0)
        self.assertAlmostEqual(s["age_hours"], 7.0, places=1)
        self.assertEqual(s["last_probed_at"], _iso(self.NOW - 7 * 3600))

    def test_stale_boundary(self):
        self.assertEqual(M.score_model(self._rows(5.9), now=self.NOW)["verdict"],
                         "healthy")
        self.assertEqual(M.score_model(self._rows(6.1), now=self.NOW)["verdict"],
                         "stale")

    def test_dead_stays_dead_when_old(self):
        s = M.score_model(self._rows(48, ok=False, status=404), now=self.NOW)
        self.assertEqual(s["verdict"], "dead")

    def test_quota_blocked_stays_quota_blocked_when_old(self):
        s = M.score_model(self._rows(48, ok=False, status=429), now=self.NOW)
        self.assertEqual(s["verdict"], "quota_blocked")

    def test_unreliable_stays_unreliable_when_old(self):
        rows = (self._rows(48, n=7)
                + [row(False, 0, probed_at=_iso(self.NOW - 48 * 3600))
                   for _ in range(3)])
        self.assertEqual(M.score_model(rows, now=self.NOW)["verdict"], "unreliable")

    def test_missing_timestamp_is_never_stale(self):
        # Age unknown means "not proven stale": old history files may lack
        # probed_at, and they must not flip to stale on a guess.
        rows = [{k: v for k, v in r.items() if k != "probed_at"}
                for r in self._rows(0)]
        s = M.score_model(rows, now=self.NOW)
        self.assertEqual(s["verdict"], "healthy")
        self.assertIsNone(s["age_hours"])

    def test_format_age(self):
        self.assertEqual(M._format_age(None), "-")
        self.assertEqual(M._format_age(0.25), "15m")
        self.assertEqual(M._format_age(3.0), "3h")
        self.assertEqual(M._format_age(72.0), "3d")


class StoreTest(unittest.TestCase):
    def test_add_bounds_per_model(self):
        st = M.Store("")
        st.add([row(True, 200, 100.0, model="m") for _ in range(25)])
        self.assertEqual(len(st.for_model("e", "m")), 25)  # keep default is 200; use small keep
        st2 = M.Store("", keep=5)
        st2.add([row(True, 200, 100.0, model="m") for _ in range(9)])
        self.assertEqual(len(st2.for_model("e", "m")), 5)

    def test_add_keeps_newest(self):
        st = M.Store("", keep=2)
        st.add([row(True, 200, 1.0, model="m", probed_at="2026-01-01T00:00:0%dZ" % i)
                for i in range(1, 5)])
        kept = st.for_model("e", "m")
        self.assertEqual([r["probed_at"] for r in kept],
                         ["2026-01-01T00:00:03Z", "2026-01-01T00:00:04Z"])

    def test_trim_without_timestamps_keeps_the_newest_in_order(self):
        # Rows imported by hand have no probed_at.
        # Sorting a newest-first bucket on a missing key kept [newest, oldest]
        # and silently dropped the middle of the history.
        st = M.Store("", keep=2)
        for i in range(10):
            st.add([{"endpoint": "e", "model": "m", "ok": True,
                     "status": 200, "latency_ms": 1.0, "n": i}])
        self.assertEqual([r["n"] for r in st.for_model("e", "m")], [8, 9])

    def test_trim_keeps_each_model_separately(self):
        st = M.Store("", keep=2)
        for i in range(5):
            st.add([{"endpoint": "e", "model": "noisy", "ok": True, "n": i},
                    {"endpoint": "e", "model": "quiet", "ok": True, "n": i}])
        self.assertEqual([r["n"] for r in st.for_model("e", "noisy")], [3, 4])
        self.assertEqual([r["n"] for r in st.for_model("e", "quiet")], [3, 4])

    def test_trim_keys_on_the_pair_not_a_joined_string(self):
        # A tuple key cannot conflate the sentinel a joined string invents:
        # f"{endpoint}/{model}" renders a missing endpoint as "None", which is
        # the same key as an endpoint actually named "None".
        st = M.Store("", keep=1)
        st.add([{"model": "m", "ok": True, "n": 1},                 # no endpoint
                {"endpoint": "None", "model": "m", "ok": True, "n": 2}])
        self.assertEqual(len(st.rows), 2)
        self.assertEqual(sorted(r["n"] for r in st.rows), [1, 2])

    def test_save_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sub", "history.json")
            st = M.Store(path)
            st.add([row(True, 200, 12.0, model="m")])
            st.save()
            st2 = M.Store(path)
            self.assertEqual(len(st2.rows), 1)
            self.assertEqual(st2.rows[0]["model"], "m")

    def test_load_tolerates_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "history.json")
            with open(path, "w") as fh:
                fh.write("{not json")
            st = M.Store(path)
            self.assertEqual(st.rows, [])


class StoreJournalTest(unittest.TestCase):
    """append() must cost O(new rows), not O(history)."""

    def test_append_goes_to_the_journal_without_rewriting_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            st = M.Store(path)
            st.append([{"endpoint": "e", "model": "a", "ok": True}])
            # the main file is untouched: the new row is in the journal
            self.assertFalse(os.path.exists(path))
            self.assertTrue(os.path.exists(path + ".journal"))
            self.assertEqual(len(M.Store(path).rows), 1)
            st.append([{"endpoint": "e", "model": "b", "ok": True}])
            self.assertEqual(len(M.Store(path).rows), 2)

    def test_save_compacts_the_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            st = M.Store(path)
            st.append([{"endpoint": "e", "model": "a", "ok": True}])
            st.save()
            self.assertFalse(os.path.exists(path + ".journal"))
            with open(path, encoding="utf-8") as fh:
                self.assertEqual([r["model"] for r in json.load(fh)["rows"]], ["a"])
            self.assertEqual(len(M.Store(path).rows), 1)

    def test_refresh_sees_another_writers_journal_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            a, b = M.Store(path), M.Store(path)
            a.append([{"endpoint": "e", "model": "from_a", "ok": True}])
            self.assertTrue(b.refresh())
            self.assertEqual([r["model"] for r in b.rows], ["from_a"])
            self.assertFalse(b.refresh())          # nothing new this time

    def test_partial_journal_line_waits_for_its_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            st = M.Store(path)
            st.append([{"endpoint": "e", "model": "a", "ok": True}])
            with open(path + ".journal", "ab") as fh:
                fh.write(b'{"endpoint": "e", "model": "half"')
            fresh = M.Store(path)
            self.assertEqual([r["model"] for r in fresh.rows], ["a"])
            with open(path + ".journal", "ab") as fh:
                fh.write(b'}\n')
            self.assertTrue(fresh.refresh())
            self.assertEqual(sorted(r["model"] for r in fresh.rows), ["a", "half"])


class RecommendTest(unittest.TestCase):
    def _r(self, mid, score, succ, lat, verdict="healthy", pricing=None):
        return {"id": "e/" + mid, "endpoint": "e", "model": mid, "score": score,
                "success_rate": succ, "median_latency_ms": lat, "verdict": verdict,
                "attempts": 10, "pricing": pricing or {"input": None, "output": None}}

    def test_fast_enforces_success_bar(self):
        r = [self._r("bad", 40.0, 50.0, 200.0, "mixed"),
             self._r("good", 60.0, 95.0, 800.0)]
        rec = M.recommend(r, "fast")
        self.assertEqual([p["id"] for p in rec["picks"]], ["e/good"])

    def test_fast_returns_note_when_none_qualify(self):
        rec = M.recommend([self._r("bad", 40.0, 50.0, 200.0, "mixed")], "fast")
        self.assertEqual(rec["picks"], [])
        self.assertIn("90% success bar", rec["note"])

    def test_cheap_prefers_zero_priced(self):
        r = [self._r("paid", 95.0, 100.0, 300.0, pricing={"input": 1.0, "output": 2.0}),
             self._r("free", 80.0, 100.0, 500.0, pricing={"input": 0.0, "output": 0.0})]
        rec = M.recommend(r, "cheap")
        self.assertEqual(rec["picks"][0]["id"], "e/free")
        self.assertIn("zero-priced", rec["note"])

    def test_cheap_falls_back_with_note(self):
        r = [self._r("a", 90.0, 100.0, 500.0), self._r("b", 80.0, 100.0, 300.0)]
        rec = M.recommend(r, "cheap")
        self.assertTrue(rec["picks"])
        self.assertIn("fell back", rec["note"])

    def test_capable_sorts_by_score(self):
        r = [self._r("a", 70.0, 90.0, 100.0), self._r("b", 90.0, 90.0, 900.0)]
        rec = M.recommend(r, "capable")
        self.assertEqual(rec["picks"][0]["id"], "e/b")

    def test_excludes_dead_and_quota(self):
        r = [self._r("dead", 0.0, 0.0, None, "dead"),
             self._r("q", 0.0, 0.0, None, "quota_blocked"),
             self._r("ok", 50.0, 90.0, 400.0)]
        rec = M.recommend(r, "capable")
        self.assertEqual([p["id"] for p in rec["picks"]], ["e/ok"])

    def test_excludes_stale_even_with_top_score(self):
        r = [self._r("stale", 99.0, 100.0, 200.0, "stale"),
             self._r("ok", 50.0, 90.0, 400.0)]
        rec = M.recommend(r, "capable")
        self.assertEqual([p["id"] for p in rec["picks"]], ["e/ok"])

    def test_all_stale_note_says_probe_again(self):
        rec = M.recommend([self._r("old", 90.0, 100.0, 200.0, "stale")], "capable")
        self.assertEqual(rec["picks"], [])
        self.assertIn("stale", rec["note"])
        self.assertIn("probe again", rec["note"])


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        self._orig_get = M._get

    def tearDown(self):
        M._get = self._orig_get

    def _stub(self, status, body):
        calls = []

        def fake(url, timeout, headers=None):
            calls.append(url)
            return status, body, 1.0

        M._get = fake
        return calls

    def test_parse_pricing_reads_priced_and_pricing(self):
        self.assertEqual(M._parse_pricing({"priced": {"input": 1.5, "output": 2}})["input"], 1.5)
        self.assertEqual(M._parse_pricing({"pricing": {"input": 0, "output": 0}}),
                         {"input": 0.0, "output": 0.0})

    def test_parse_pricing_garbage_is_none_not_guess(self):
        self.assertEqual(M._parse_pricing({}), {"input": None, "output": None})
        self.assertEqual(M._parse_pricing({"priced": "free"}),
                         {"input": None, "output": None})
        self.assertEqual(M._parse_pricing({"priced": {"input": -3}})["input"], None)

    def test_discover_detailed_and_filter(self):
        self._stub(200, {"data": [
            {"id": "b", "priced": {"input": 0, "output": 0}},
            {"id": "a"},
            "c",
            {"no": "id"},
        ]})
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        detailed = M.discover_models_detailed(ep)
        self.assertEqual([d["id"] for d in detailed], ["a", "b", "c"])
        self.assertEqual(detailed[1]["pricing"], {"input": 0.0, "output": 0.0})
        self.assertEqual(detailed[0]["pricing"], {"input": None, "output": None})
        self.assertEqual(M.discover_models(ep), ["a", "b", "c"])

    def test_discover_models_filter(self):
        self._stub(200, {"data": [{"id": "gpt-4"}, {"id": "claude-3"}]})
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1", "models": ["gpt"]})
        self.assertEqual(M.discover_models(ep), ["gpt-4"])

    def test_discover_unreachable_returns_empty(self):
        self._stub(500, {})
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        self.assertEqual(M.discover_models(ep), [])


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self._orig_post = M._post
        self._orig_stream = M._open_stream
        self._orig_sse = M._probe_stream_sse

    def tearDown(self):
        M._post = self._orig_post
        M._open_stream = self._orig_stream
        M._probe_stream_sse = self._orig_sse

    def _stream_ok(self, ttft_ms=40.0, total_ms=90.0):
        M._open_stream = lambda ep, model: (200, object(), ttft_ms, None)
        return None

    def test_probe_success_and_stream(self):
        def fake_post(url, payload, timeout, headers=None):
            return 200, {"choices": [{"message": {"content": "OK"}}]}, 12.0

        M._post = fake_post
        M._open_stream = lambda ep, model: (200, object(), 30.0, None)
        # The SSE reader is exercised separately; here it is stubbed to succeed
        # so this test covers the non-stream decision path only.
        orig = M._probe_stream_sse
        M._probe_stream_sse = lambda ep, model: {
            "ok": True, "status": 200, "ttft_ms": 30.0, "latency_ms": 60.0, "error": None}
        try:
            ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
            out = M.probe_model(ep, "m")
        finally:
            M._probe_stream_sse = orig
        self.assertTrue(out["ok"])
        self.assertEqual(out["latency_ms"], 12.0)
        self.assertTrue(out["stream_ok"])
        self.assertEqual(out["ttft_ms"], 30.0)

    def test_probe_error_path(self):
        M._post = lambda *a, **k: (429, {"error": {"message": "quota"}}, 3.0)
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        out = M.probe_model(ep, "m")
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], 429)
        self.assertEqual(out["error"], "quota")

    def test_probe_does_not_stream_when_first_call_failed(self):
        M._post = lambda *a, **k: (500, {}, 3.0)
        called = []
        M._probe_stream_sse = lambda ep, model: called.append(1) or {
            "ok": True, "status": 200, "ttft_ms": 1.0, "latency_ms": 1.0, "error": None}
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        out = M.probe_model(ep, "m")
        self.assertFalse(out["ok"])
        self.assertEqual(called, [])  # no point paying for a stream of a dead model
        self.assertIsNone(out["stream_ok"])


class ProbeValidationTest(unittest.TestCase):
    """HTTP 200 is not success. Each case here is a real gateway lying."""

    def test_error_body_with_200_is_failure(self):
        valid, reason = M._is_valid_chat_response(
            {"error": {"message": "insufficient quota", "code": 429}})
        self.assertFalse(valid)
        self.assertEqual(reason, "body_error")

    def test_raw_wrapper_is_not_a_completion(self):
        # _maybe_json wraps non-JSON (502 HTML, empty body) as {"raw": ...}.
        self.assertFalse(M._is_valid_chat_response({"raw": "<html>502</html>"})[0])
        self.assertEqual(M._is_valid_chat_response({"raw": ""}), (False, "non_json_raw"))

    def test_empty_choices_is_failure(self):
        self.assertEqual(M._is_valid_chat_response({"choices": []}), (False, "empty_choices"))
        self.assertEqual(M._is_valid_chat_response({}), (False, "non_json_raw"))

    def test_empty_content_is_failure(self):
        body = {"choices": [{"message": {"content": "   "}}]}
        self.assertEqual(M._is_valid_chat_response(body), (False, "empty_content"))

    def test_finish_reason_error_is_failure(self):
        body = {"choices": [{"finish_reason": "error", "message": {"content": "x"}}]}
        self.assertEqual(M._is_valid_chat_response(body), (False, "finish_error"))

    def test_reasoning_or_tool_call_counts_as_payload(self):
        self.assertTrue(M._is_valid_chat_response(
            {"choices": [{"message": {"content": "", "reasoning_content": "think"}}]})[0])
        self.assertTrue(M._is_valid_chat_response(
            {"choices": [{"message": {"content": None,
                                      "tool_calls": [{"function": {"name": "x"}}]}}]})[0])

    def test_non_dict_is_failure(self):
        self.assertEqual(M._is_valid_chat_response("ok"), (False, "non_json"))

    def test_network_error_body_is_classified(self):
        import socket as _socket
        body = M._network_error_body(_socket.timeout("timed out"))
        self.assertEqual(body["__error__"]["type"], "timeout")
        self.assertIn("timed out", body["__error__"]["message"])

    def test_failure_message_surfaces_transport_type(self):
        text, etype = M._failure_message(0, {"__error__": {"type": "dns_error",
                                                           "message": "no such host"}}, "")
        self.assertEqual(etype, "dns_error")
        self.assertIn("no such host", text)


class StreamProbeTest(unittest.TestCase):
    """_probe_stream_sse against a stubbed SSE transport."""

    def setUp(self):
        self._orig = M._open_stream

    def tearDown(self):
        M._open_stream = self._orig

    def _serve(self, lines, status=200):
        M._open_stream = lambda ep, model: (status, iter(lines), 10.0, None)

    def test_reads_sse_and_measures_ttft(self):
        self._serve([b'data: {"choices":[{"delta":{"content":"O"}}]}\n',
                     b'data: {"choices":[{"delta":{"content":"K"}}]}\n',
                     b'data: [DONE]\n'])
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        out = M._probe_stream_sse(ep, "m")
        self.assertTrue(out["ok"])
        self.assertIsNotNone(out["ttft_ms"])
        self.assertGreaterEqual(out["latency_ms"], 0)

    def test_done_without_tokens_is_not_ok(self):
        self._serve([b'data: [DONE]\n'])
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        out = M._probe_stream_sse(ep, "m")
        self.assertFalse(out["ok"])
        self.assertIn("no token chunk", out["error"])

    def test_error_event_inside_stream_is_failure(self):
        self._serve([b'data: {"error":{"message":"upstream exploded"}}\n'])
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        out = M._probe_stream_sse(ep, "m")
        self.assertFalse(out["ok"])
        self.assertIn("upstream exploded", out["error"])

    def test_non_200_stream_is_failure(self):
        M._open_stream = lambda ep, model: (200, None, 5.0, "HTTP 502")
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        out = M._probe_stream_sse(ep, "m")
        self.assertFalse(out["ok"])
        self.assertIn("502", out["error"])

    def test_garbage_lines_are_skipped(self):
        self._serve([b': keepalive\n',
                     b'data: not-json\n',
                     b'data: {"choices":[{"delta":{"content":"hi"}}]}\n'])
        ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
        out = M._probe_stream_sse(ep, "m")
        self.assertTrue(out["ok"])


class ArgParsingTest(unittest.TestCase):
    def test_parse_bool_string_false_is_false(self):
        # bool("false") is True in Python — the whole point of the helper.
        self.assertFalse(M._parse_bool("false"))
        self.assertFalse(M._parse_bool("0"))
        self.assertFalse(M._parse_bool(False))
        self.assertFalse(M._parse_bool(0))

    def test_parse_bool_truthy(self):
        for v in (True, 1, "1", "true", "TRUE", "yes", "on"):
            self.assertTrue(M._parse_bool(v), v)

    def test_parse_bool_garbage_falls_back(self):
        self.assertTrue(M._parse_bool("maybe", default=True))
        self.assertFalse(M._parse_bool("maybe", default=False))
        self.assertFalse(M._parse_bool(None))

    def test_clamp_int_bounds(self):
        self.assertEqual(M._clamp_int(-5, 20, 1, 200), 1)      # no negative slice
        self.assertEqual(M._clamp_int(50000, 1, 1, 16), 16)    # no thread storm
        self.assertEqual(M._clamp_int("7", 20, 1, 200), 7)
        self.assertEqual(M._clamp_int(None, 20, 1, 200), 20)
        self.assertEqual(M._clamp_int("abc", 20, 1, 200), 20)

    def test_ranking_default_limit_matches_schema(self):
        # The schema advertises "(default 20)" — the code must use it too.
        self.assertEqual(M.RANKING_DEFAULT_LIMIT, 20)
        schema = {t[0]: t[2] for t in M.TOOLS}["ranking"]
        self.assertIn("default 20", json.dumps(schema))
        self.assertIn("all", schema)


class ScoreEdgeTest(unittest.TestCase):
    """Inputs that used to raise or mislead."""

    def test_missing_latency_earns_no_latency_credit(self):
        rows = [row(True, 200, lat=None) for _ in range(5)]
        s = M.score_model(rows)  # used to TypeError: None / int
        self.assertEqual(s["success_rate"], 100.0)
        self.assertIsNone(s["median_latency_ms"])
        self.assertEqual(s["verdict"], "mixed")
        expected = (M.wilson_lower(5, 5) * 100 * 50 + 0 + 100 * 20) / 100
        self.assertAlmostEqual(s["score"], round(expected, 1), places=1)

    def test_zero_latency_is_fast_not_skipped(self):
        # `(med or 9e9)` made med == 0 read as unmeasured; it is just fast.
        s = M.score_model([row(True, 200, lat=0.0) for _ in range(5)])
        self.assertEqual(s["verdict"], "healthy")

    def test_bool_latency_ignored(self):
        rows = [row(True, 200, lat=True), row(True, 200, lat=100.0)]
        s = M.score_model(rows)
        self.assertEqual(s["median_latency_ms"], 100.0)

    def test_auth_errors_are_named(self):
        s = M.score_model([row(False, 401), row(False, 403)])
        self.assertEqual(s["verdict"], "auth_error")
        self.assertEqual(s["score"], 0.0)

    def test_server_errors_are_failing_not_mixed(self):
        s = M.score_model([row(False, 500), row(False, 502), row(False, 503)])
        self.assertEqual(s["verdict"], "failing")
        self.assertEqual(s["score"], 0.0)

    def test_age_keeps_minute_precision(self):
        now = 1790000000.0
        ts = _iso(now - 17 * 60)  # 17 minutes ago
        s = M.score_model([row(True, 200, 100.0, probed_at=ts)], now=now)
        self.assertAlmostEqual(s["age_hours"] * 60, 17.0, places=0)
        self.assertEqual(M._format_age(s["age_hours"]), "17m")  # not 18m from 0.3h

    def test_all_failing_recommends_nothing(self):
        failing = {"id": "e/x", "endpoint": "e", "model": "x", "score": 0.0,
                   "success_rate": 0.0, "median_latency_ms": None,
                   "verdict": "failing", "attempts": 3, "pricing": {}}
        self.assertEqual(M.recommend([failing], "capable")["picks"], [])


class CliTest(unittest.TestCase):
    """The README's CLI examples must actually run (argparse used to reject them)."""

    def _run(self, *argv):
        import subprocess
        env = dict(os.environ, MODELLENS_CONFIG="", MODELLENS_DATA="",
                   PYTHONIOENCODING="utf-8")
        return subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "modellens.py"), *argv],
            env=env, capture_output=True, text=True, timeout=60)

    def test_version_flag(self):
        r = self._run("--version")
        self.assertEqual(r.returncode, 0)
        self.assertIn(M.SERVER_VERSION, r.stdout)

    def test_once_probe_accepts_documented_flags(self):
        r = self._run("--once", "probe", "--limit", "2", "--workers", "2",
                      "--check-tools", "--no-stream")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No models matched", r.stdout)

    def test_once_ranking_accepts_limit_and_all(self):
        r = self._run("--once", "ranking", "--limit", "5", "--all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No models discovered", r.stdout)

    def test_once_recommend_accepts_profile(self):
        r = self._run("--once", "recommend", "--profile", "fast")
        self.assertEqual(r.returncode, 0, r.stderr)


class ProtocolRobustnessTest(unittest.TestCase):
    def setUp(self):
        self.ctx = M.Context("", "")

    def test_non_object_message_is_invalid_request_not_a_crash(self):
        for bad in ([], "hi", 7, None):
            r = M.handle(self.ctx, bad)
            self.assertIsNotNone(r, bad)
            self.assertEqual(r["error"]["code"], -32600, bad)

    def test_tools_call_without_params_is_error(self):
        r = M.handle(self.ctx, {"id": 1, "method": "tools/call"})
        self.assertEqual(r["error"]["code"], -32602)

    def test_tools_call_with_non_object_args_defaults(self):
        r = M.handle(self.ctx, {"id": 2, "method": "tools/call",
                                "params": {"name": "list_models", "arguments": "nope"}})
        self.assertIn("result", r)


class StoreMultiWriterTest(unittest.TestCase):
    """The CLI and the MCP server share one history file."""

    def test_two_instances_do_not_lose_each_others_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            a, b = M.Store(path), M.Store(path)
            a.add([{"endpoint": "e", "model": "a", "ok": True}])
            a.save()
            b.add([{"endpoint": "e", "model": "b", "ok": True}])
            b.save()                       # reloads a's row instead of clobbering
            with open(path, encoding="utf-8") as fh:
                models = sorted(r["model"] for r in json.load(fh)["rows"])
            self.assertEqual(models, ["a", "b"])

    def test_foreign_write_with_equal_mtime_is_still_merged(self):
        # A restored backup / rsync -t / coarse filesystem leaves mtime equal:
        # mtime-based detection misses it, the content hash does not.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            st = M.Store(path)
            st.add([{"endpoint": "e", "model": "mine", "ok": True}])
            st.save()
            before = os.stat(path)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "rows": [
                    {"endpoint": "e", "model": "theirs", "ok": True}]}, fh)
            os.utime(path, (before.st_atime, before.st_mtime))
            st.add([{"endpoint": "e", "model": "mine2", "ok": True}])
            st.save()
            with open(path, encoding="utf-8") as fh:
                models = sorted(r["model"] for r in json.load(fh)["rows"])
            self.assertEqual(models, ["mine2", "theirs"])

    def test_append_is_one_atomic_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            st = M.Store(path)
            st.append([{"endpoint": "e", "model": "m", "ok": True}])
            st2 = M.Store(path)
            self.assertEqual(len(st2.for_model("e", "m")), 1)
            self.assertEqual([f for f in os.listdir(tmp) if f.endswith(".tmp")], [])

    def test_corrupt_history_is_copied_aside_not_destroyed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            st = M.Store(path)
            self.assertEqual(st.rows, [])
            st.append([{"endpoint": "e", "model": "m", "ok": True}])
            backups = [f for f in os.listdir(tmp) if ".corrupt-" in f]
            self.assertEqual(len(backups), 1)
            with open(os.path.join(tmp, backups[0]), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "{not json")

    def test_lock_file_is_reused_not_grown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            st = M.Store(path)
            for i in range(3):
                st.append([{"endpoint": "e", "model": "m", "ok": True, "n": i}])
            self.assertLessEqual(os.path.getsize(path + ".lock"), 8)

    def test_a_server_instance_sees_rows_written_by_another(self):
        # A long-running hosted server only has its own in-memory rows; a CLI
        # probe batch must show up in its next ranking.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            cfg = os.path.join(tmp, "config.json")
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"endpoints": [{"name": "x", "base_url": "http://h/v1"}]}, fh)
            server, cli = M.Store(path), M.Store(path)
            ep = M.Endpoint({"name": "x", "base_url": "http://h/v1"})
            orig_get = M._get
            M._get = lambda *a, **k: (200, {"data": [{"id": "m"}]}, 1.0)
            try:
                cli.append([row(True, 200, 100.0, endpoint="x", model="m")])
                ranking = M.build_ranking(server, [ep])
            finally:
                M._get = orig_get
            self.assertEqual(len(ranking), 1)
            self.assertEqual(ranking[0]["attempts"], 1)
            self.assertEqual(ranking[0]["verdict"], "healthy")

    def test_writer_threads_against_the_same_file_all_land(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            errors = []
            def work(n):
                try:
                    st = M.Store(path)
                    for i in range(5):
                        st.append([{"endpoint": "e", "model": f"m{n}", "ok": True, "n": i}])
                except Exception as exc:
                    errors.append(exc)
            threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            st = M.Store(path)
            for n in range(6):
                self.assertEqual(len(st.for_model("e", f"m{n}")), 5, n)


class StoreConcurrencyTest(unittest.TestCase):
    # Known to fail roughly once in twenty full-suite runs on a loaded Windows
    # box, and never standalone (21 runs) or in ten further full runs. It has
    # not been reproduced on demand, so the assertions record the exception
    # text rather than only the fact that one happened: when it fails in CI the
    # output names the cause instead of costing another investigation.
    def test_concurrent_saves_use_unique_temp_files(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "history.json")
            errors = []

            def work(n):
                try:
                    st = M.Store(path)
                    st.add([row(True, 200, float(n), model="m%d" % n)])
                    for _ in range(10):
                        st.save()
                except Exception as exc:  # a fixed .tmp name races here
                    errors.append(f"{type(exc).__name__}: {exc}")

            threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertTrue(os.path.exists(path))
            import glob as _glob
            self.assertEqual(_glob.glob(os.path.join(tmp, "*.tmp")), [])

    def test_for_model_reads_a_snapshot(self):
        st = M.Store("")
        st.add([row(True, 200, 1.0, model="m")])
        got = st.for_model("e", "m")
        got.clear()  # mutating the returned list must not corrupt the store
        self.assertEqual(len(st.for_model("e", "m")), 1)


class McpProtocolTest(unittest.TestCase):
    def setUp(self):
        self.ctx = M.Context("", "")

    def test_initialize(self):
        r = M.handle(self.ctx, {"id": 1, "method": "initialize"})
        self.assertEqual(r["result"]["protocolVersion"], M.PROTOCOL_VERSION)
        self.assertEqual(r["result"]["serverInfo"]["version"], M.SERVER_VERSION)

    def test_tools_list_has_annotations(self):
        r = M.handle(self.ctx, {"id": 2, "method": "tools/list"})
        tools = r["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["list_models", "probe", "ranking", "recommend", "report", "analyze", "audit"])
        self.assertTrue(all(t.get("annotations") for t in tools))

    def test_annotations_are_honest_about_network(self):
        # ranking/recommend/report do a live read-only /models GET: openWorld=True.
        for name in ("ranking", "recommend", "report"):
            self.assertTrue(M.TOOL_ANNOTATIONS[name]["openWorldHint"], name)
            self.assertTrue(M.TOOL_ANNOTATIONS[name]["readOnlyHint"], name)
        self.assertFalse(M.TOOL_ANNOTATIONS["probe"]["readOnlyHint"])

    def test_unknown_tool_is_error(self):
        r = M.handle(self.ctx, {"id": 3, "method": "tools/call",
                                "params": {"name": "nope", "arguments": {}}})
        self.assertEqual(r["error"]["code"], -32602)

    def test_unknown_method_is_error(self):
        r = M.handle(self.ctx, {"id": 4, "method": "bogus"})
        self.assertEqual(r["error"]["code"], -32601)

    def test_probe_tool_no_endpoints_is_clean_message(self):
        r = M.handle(self.ctx, {"id": 5, "method": "tools/call",
                                "params": {"name": "probe", "arguments": {}}})
        self.assertNotIn("isError", r["result"])
        self.assertIn("No models matched", r["result"]["content"][0]["text"])



class EvidenceConfidenceTest(unittest.TestCase):
    def test_one_lucky_probe_does_not_outrank_a_proven_model(self):
        lucky = M.score_model([row(True, 200, 150.0)])
        proven = M.score_model([row(True, 200, 400.0) for _ in range(40)])
        self.assertTrue(lucky["low_evidence"])
        self.assertFalse(proven["low_evidence"])
        self.assertGreater(proven["score"], lucky["score"])

    def test_wilson_lower_bounds(self):
        self.assertEqual(M.wilson_lower(0, 0), 0.0)
        self.assertAlmostEqual(M.wilson_lower(1, 1), 0.2065, places=3)
        self.assertLess(M.wilson_lower(20, 20), M.wilson_lower(100, 100))
        self.assertLessEqual(M.wilson_lower(100, 100), 1.0)

    def test_lower_bound_reported(self):
        s = M.score_model([row(True, 200, 100.0)])
        self.assertEqual(s["success_rate"], 100.0)
        self.assertAlmostEqual(s["success_lower_bound"], 20.7, places=1)


class AuditTest(unittest.TestCase):
    def rows(self):
        return [
            {"endpoint": "gw", "model": "fast", "ok": True, "status": 200, "latency_ms": 300.0,
             "ttft_ms": 120.0, "stream_ok": True, "tools_ok": True},
            {"endpoint": "gw", "model": "slow", "ok": True, "status": 200, "latency_ms": 12000.0,
             "stream_ok": False},
            {"endpoint": "gw", "model": "gone", "ok": False, "status": 404, "latency_ms": None},
            {"endpoint": "gw", "model": "quota", "ok": False, "status": 429, "latency_ms": None},
        ]

    def test_summary_counts_and_failure_reasons(self):
        md = M.build_audit("gw", 6, self.rows(), generated_at="T")
        self.assertIn("# Gateway audit: gw", md)
        self.assertIn("| Models advertised | 6 |", md)
        self.assertIn("**2/4 (50%)**", md)
        self.assertIn("| Not probed (limit) | 2 |", md)
        self.assertIn("| not found (404) | 1 |", md)
        self.assertIn("| quota / rate limit (429) | 1 |", md)
        self.assertIn("| Streaming works | 1/2 (50%) |", md)
        self.assertIn("12.0s", md)
        # working models first, fastest first
        self.assertLess(md.index("`fast`"), md.index("`slow`"))
        self.assertLess(md.index("`slow`"), md.index("`gone`"))

    def test_empty_run_does_not_crash(self):
        md = M.build_audit("gw", 0, [], generated_at="T")
        self.assertIn("0/0", md)

    def test_tool_audit_probes_and_records(self):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "gw", "base_url": "http://x/v1"})]
        rows = {r["model"]: r for r in self.rows()}
        with mock.patch.object(M, "discover_models", return_value=list(rows)), \
             mock.patch.object(M, "_probe_one", side_effect=lambda ep, m, t, s: dict(rows[m])):
            md = M.tool_audit(ctx, {"limit": 3})
        self.assertIn("| Models probed | 3 |", md)
        self.assertEqual(len(ctx.store.rows), 3)

    def test_tool_audit_needs_endpoint_when_ambiguous(self):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "a", "base_url": "http://a/v1"}),
                         M.Endpoint({"name": "b", "base_url": "http://b/v1"})]
        self.assertIn("audit needs endpoint", M.tool_audit(ctx, {}))


class EndpointPresetTest(unittest.TestCase):
    def _write_cfg(self, payload):
        td = tempfile.mkdtemp()
        p = os.path.join(td, "config.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        return p

    def test_opendesign_go_preset_expands_defaults_and_env_key(self):
        cfg = self._write_cfg({"endpoints": [{"preset": "opendesign-go"}]})
        with mock.patch.dict(os.environ, {"OPENDESIGN_API_KEY": "sk-test-env"}, clear=False):
            eps = M.load_config(cfg)
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0].name, "opendesign-go")
        self.assertEqual(eps[0].base_url, "https://amr-link.open-design.ai/v1")
        self.assertEqual(eps[0].api_key, "sk-test-env")
        self.assertTrue(eps[0].enabled)

    def test_opendesign_go_preset_allows_overrides_and_opt_out(self):
        cfg = self._write_cfg({"endpoints": [
            {"preset": "opendesign-go", "name": "od-custom", "api_key": "sk-explicit", "enabled": False}
        ]})
        with mock.patch.dict(os.environ, {"OPENDESIGN_API_KEY": "sk-test-env"}, clear=False):
            eps = M.load_config(cfg)
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0].name, "od-custom")
        self.assertEqual(eps[0].api_key, "sk-explicit")
        self.assertFalse(eps[0].enabled)

    def test_unknown_preset_without_base_url_is_skipped(self):
        cfg = self._write_cfg({"endpoints": [
            {"preset": "nonexistent"},
            {"name": "plain", "base_url": "http://127.0.0.1:9999/v1"},
        ]})
        eps = M.load_config(cfg)
        self.assertEqual([e.name for e in eps], ["plain"])

    def test_every_preset_resolves_with_its_env_key(self):
        for name, spec in M.ENDPOINT_PRESETS.items():
            env = spec["api_key_env"]
            cfg = self._write_cfg({"endpoints": [{"preset": name}]})
            with mock.patch.dict(os.environ, {env: "sk-p"}, clear=False):
                eps = M.load_config(cfg)
            self.assertEqual(eps[0].name, name, name)
            self.assertEqual(eps[0].base_url, spec["base_url"], name)
            self.assertEqual(eps[0].api_key, "sk-p", name)

    def test_preset_list_stays_vendor_neutral(self):
        # One lone vendor preset in the table is an ad slot, not a feature:
        # keep the list populated or drop the mechanism. See README.
        self.assertGreaterEqual(len(M.ENDPOINT_PRESETS), 4)


class ReportTest(unittest.TestCase):
    def _ctx(self, models, rows):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "e", "base_url": "http://e/v1"})]
        ctx.store.append(rows)
        return ctx

    def _discover(self, models):
        return mock.patch.object(
            M, "discover_models_detailed",
            side_effect=lambda ep, timeout=20: [{"id": m, "pricing": {}} for m in models])

    def test_untested_models_are_not_ranked(self):
        ctx = self._ctx(["a", "b", "c"], [row(True, 200, 100.0, model="a")])
        with self._discover(["a", "b", "c"]):
            md = M.tool_report(ctx, {})
        self.assertIn("## Top 1 by score", md)
        self.assertIn("| e/a * |", md)
        self.assertIn("2 discovered models are untested", md)

    def test_low_evidence_is_flagged(self):
        ctx = self._ctx(["a"], [row(True, 200, 100.0, model="a")])
        with self._discover(["a"]):
            md = M.tool_report(ctx, {})
        self.assertIn("Evidence:", md)
        self.assertIn("fewer than 5 probes", md)

    def test_report_states_the_generating_version(self):
        ctx = self._ctx(["a"], [row(True, 200, 100.0, model="a")])
        with self._discover(["a"]):
            md = M.tool_report(ctx, {})
        self.assertIn(f"modellens {M.SERVER_VERSION}", md)

    def test_no_tested_models_says_so(self):
        ctx = self._ctx(["a"], [])
        with self._discover(["a"]):
            md = M.tool_report(ctx, {})
        self.assertIn("No tested models yet", md)
        self.assertNotIn("| e/a", md)


class MultiPassAuditTest(unittest.TestCase):
    """Several probes per model: the report must fold them, not list repeats."""

    @staticmethod
    def _r(model, ok, lat=None, **kw):
        d = {"endpoint": "gw", "model": model, "ok": ok, "status": 200 if ok else 503,
             "latency_ms": lat, "ttft_ms": None, "stream_ok": None, "tools_ok": None}
        d.update(kw)
        return d

    def test_rows_are_folded_per_model_and_counts_add_up(self):
        rows = ([self._r("steady", True, 400.0)] * 5
                + [self._r("shaky", True, 100.0)] * 2
                + [self._r("shaky", False, status=429)] * 3
                + [self._r("dead", False, status=404)] * 5)
        md = M.build_audit("gw", 3, rows, generated_at="T")
        self.assertIn("| Probes per model | 5 |", md)
        self.assertIn("**2/3 (67%)**", md)          # dead never answered
        self.assertIn("| Answered every pass | 1/3 (33%) |", md)
        self.assertIn("| Answered some passes only | 1/3 (33%) |", md)
        self.assertIn("| Never answered | 1/3 (33%) |", md)
        self.assertEqual(md.count("| `steady`"), 1)  # one row per model
        self.assertIn("| reliable | 5/5 |", md)
        self.assertIn("| flaky | 2/5 |", md)
        self.assertIn("| down: not found (404) | 0/5 |", md)
        self.assertNotIn("fewer than 5 probes", md)

    def test_proven_model_outranks_a_faster_lucky_one(self):
        # shaky is far faster but failed 3 of 5: its lower bound is below steady's.
        rows = ([self._r("steady", True, 4000.0)] * 5
                + [self._r("shaky", True, 100.0)] * 2
                + [self._r("shaky", False, status=503)] * 3)
        md = M.build_audit("gw", 2, rows, generated_at="T")
        self.assertLess(md.index("| `steady`"), md.index("| `shaky`"))

    def test_evidence_footnote_replaces_the_snapshot_warning(self):
        rows = [self._r("a", True, 10.0)] * 5
        md = M.build_audit("gw", 1, rows, generated_at="T")
        self.assertIn("5 real completions per model", md)
        self.assertIn("95% lower bound", md)
        self.assertNotIn("One probe per model is a snapshot", md)

    def test_passes_are_interleaved_and_all_recorded(self):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "gw", "base_url": "http://x/v1"})]
        calls = []

        def fake(ep, m, t, s):
            calls.append(m)
            return {"endpoint": "gw", "model": m, "ok": True, "status": 200, "latency_ms": 1.0}

        with mock.patch.object(M, "discover_models", return_value=["a", "b", "c"]), \
             mock.patch.object(M, "_probe_one", side_effect=fake):
            md = M.tool_audit(ctx, {"passes": 3})
        self.assertEqual(calls[:3], ["a", "b", "c"])   # pass 1 for all...
        self.assertEqual(calls[3:6], ["a", "b", "c"])  # ...before any pass 2
        self.assertEqual(len(calls), 9)
        self.assertEqual(len(ctx.store.rows), 9)
        self.assertIn("| Probes per model | 3 |", md)

    def test_passes_are_clamped(self):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "gw", "base_url": "http://x/v1"})]
        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "_probe_one", return_value={"model": "a", "ok": True}) as p:
            M.tool_audit(ctx, {"passes": 999})
        self.assertEqual(p.call_count, M.AUDIT_MAX_PASSES)


class AuditHonestyTest(unittest.TestCase):
    """Two things real runs showed a reader would otherwise take for errors."""

    def test_latency_and_ttft_are_labelled_as_separate_requests(self):
        rows = [{"model": "a", "ok": True, "status": 200, "latency_ms": 900.0, "ttft_ms": 1800.0}]
        md = M.build_audit("gw", 1, rows, generated_at="T")
        self.assertIn("| full reply | first token |", md)
        self.assertIn("separate streaming request", md)

    def test_concurrency_is_disclosed_only_when_used(self):
        rows = [{"model": "a", "ok": True, "status": 200, "latency_ms": 10.0}]
        seq = M.build_audit("gw", 1, rows, generated_at="T")
        self.assertIn("1 at a time", seq)
        self.assertNotIn("rate-limits under concurrency", seq)
        par = M.build_audit("gw", 1, rows, generated_at="T", workers=4)
        self.assertIn("4 at a time", par)
        self.assertIn("Ran 4 probes at a time", par)

    def test_429s_under_concurrency_are_flagged_next_to_the_table(self):
        ok = {"model": "a", "ok": True, "status": 200, "latency_ms": 10.0}
        limited = {"model": "b", "ok": False, "status": 429, "latency_ms": None}
        par = M.build_audit("gw", 2, [ok, limited], generated_at="T", workers=4)
        self.assertIn("may be this audit's own doing", par)
        # Sequential, the same 429 is the gateway's verdict: no excuse offered.
        seq = M.build_audit("gw", 2, [ok, limited], generated_at="T")
        self.assertIn("| quota / rate limit (429) | 1 |", seq)
        self.assertNotIn("own doing", seq)


class DiscoveryErrorTest(unittest.TestCase):
    """A rejected key must not be reported as 'your gateway has no models'."""

    def _ctx(self):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "od", "base_url": "https://od/v1", "api_key": "bad"})]
        return ctx

    def _get(self, status, body=None):
        return mock.patch.object(M, "_get", return_value=(status, body or {}, {}))

    def test_audit_says_auth_failed_not_no_models(self):
        with mock.patch.object(M, "discover_models", return_value=[]), self._get(401):
            msg = M.tool_audit(self._ctx(), {})
        self.assertIn("authentication failed", msg)
        self.assertIn("401", msg)
        self.assertNotIn("advertises no models", msg)

    def test_audit_says_not_found_for_wrong_base_url(self):
        with mock.patch.object(M, "discover_models", return_value=[]), self._get(404):
            msg = M.tool_audit(self._ctx(), {})
        self.assertIn("404", msg)
        self.assertIn("/v1", msg)

    def test_audit_says_empty_when_gateway_is_up_but_bare(self):
        with mock.patch.object(M, "discover_models", return_value=[]), self._get(200, {"data": []}):
            msg = M.tool_audit(self._ctx(), {})
        self.assertIn("empty model list", msg)

    def test_list_models_reports_the_reason(self):
        with mock.patch.object(M, "discover_models", return_value=[]), self._get(403):
            out = M.tool_list_models(self._ctx(), {})
        self.assertIn("unavailable", out)
        self.assertIn("403", out)


class MeasurementIndependenceTest(unittest.TestCase):
    """Measurement output must not carry promo links or partner names.

    Scoring, ranking and audit output read only probe results. Pinning the
    output is the cheap way to notice when someone tries to add anything else.
    """

    FORBIDDEN = ("affiliate", "utm_", "ref=", "open-design", "opendesign", "commission")

    def _assert_clean(self, text):
        low = text.lower()
        for word in self.FORBIDDEN:
            self.assertNotIn(word, low, f"measurement output mentions {word!r}")

    def test_audit_report_has_no_partner_name_or_promo_link(self):
        rows = [{"endpoint": "e", "model": "m1", "ok": True, "status": 200, "latency_ms": 100.0},
                {"endpoint": "e", "model": "m2", "ok": False, "status": 429, "latency_ms": None}]
        self._assert_clean(M.build_audit("e", 2, rows, generated_at="T", workers=4))

    def test_report_and_ranking_have_no_promo_link(self):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "e", "base_url": "http://e/v1"})]
        ctx.store.append([row(True, 200, 100.0, model="m1")])
        with mock.patch.object(M, "discover_models_detailed",
                               side_effect=lambda ep, timeout=20: [{"id": "m1", "pricing": {}}]):
            self._assert_clean(M.tool_report(ctx, {}))
            self._assert_clean(M.tool_ranking(ctx, {}))


class DeadlinesTest(unittest.TestCase):
    """A stuck probe must become a failure row, never a stalled audit.

    Measured on a real 359-model run: one model opened the stream and then sent
    keep-alives, which reset the 90s per-read socket timeout, so the audit sat
    on it for 18+ minutes with no way out.
    """

    def test_sse_loop_stops_at_its_deadline(self):
        class KeepAlive:
            """Only comments/keep-alives: no token, so nothing else ends the loop."""

            def __iter__(self):
                while True:
                    yield b": ping\n"

            def close(self):
                pass

        ep = M.Endpoint({"name": "e", "base_url": "http://e/v1"})
        with mock.patch.object(M, "_open_stream", return_value=(200, KeepAlive(), 1.0, None)), \
             mock.patch.object(M, "PROBE_SSE_DEADLINE_S", 0):
            res = M._probe_stream_sse(ep, "m")
        self.assertFalse(res["ok"])
        self.assertIn("stalled past", res["error"])

    def test_probe_one_times_out_instead_of_hanging(self):
        ep = M.Endpoint({"name": "e", "base_url": "http://e/v1"})

        def slow(*a, **k):
            time.sleep(5)
            return {"ok": True}

        with mock.patch.object(M, "probe_model", side_effect=slow), \
             mock.patch.object(M, "PROBE_HARD_DEADLINE_S", 0.2):
            row = M._probe_one(ep, "m", False, True)
        self.assertFalse(row["ok"])
        self.assertEqual(row["error_type"], "timeout")
        self.assertEqual(row["status"], 0)
        self.assertIn("exceeded", row["error"])

    def test_probe_one_still_returns_a_normal_row(self):
        ep = M.Endpoint({"name": "e", "base_url": "http://e/v1"})
        good = {"model": "m", "endpoint": "e", "ok": True, "status": 200, "latency_ms": 5.0}
        with mock.patch.object(M, "probe_model", return_value=dict(good)):
            row = M._probe_one(ep, "m", False, True)
        self.assertTrue(row["ok"])
        self.assertEqual(row["status"], 200)

    def test_probe_one_does_not_swallow_real_errors(self):
        ep = M.Endpoint({"name": "e", "base_url": "http://e/v1"})
        with mock.patch.object(M, "probe_model", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                M._probe_one(ep, "m", False, True)


class FailureClassTest(unittest.TestCase):
    """Statuses that carry a meaning of their own must not read as 'other'."""

    def test_payment_required_is_named(self):
        # 26 of 359 models on a real gateway only ever returned 402.
        self.assertEqual(M._failure_class({"status": 402}),
                         "payment required (402, plan needed)")

    def test_removed_model_is_named(self):
        self.assertEqual(M._failure_class({"status": 410}), "removed (410, model gone)")

    def test_known_classes_unchanged(self):
        cases = {404: "not found (404)", 429: "quota / rate limit (429)",
                 401: "auth (401)", 403: "auth (403)",
                 0: "timeout / cancelled", 502: "server error (502)",
                 200: "bad response (200 but unusable)"}
        for status, want in cases.items():
            self.assertEqual(M._failure_class({"status": status}), want, status)

    def test_unknown_status_still_falls_back(self):
        self.assertEqual(M._failure_class({"status": 418}), "other (418)")

    def test_cloudflare_client_signature_block_is_not_a_model_failure(self):
        # A real 403 on the local gateway: all 40 arena models were marked
        # "auth (403)" and frozen for 24h by the monitor, while opencode got
        # 49/49 HTTP 200 on arena/gpt-6.3-astra. Cloudflare 1010 rejected our
        # probe client's browser signature, not the model.
        row = {"status": 403, "error":
               "Arena: The site owner has blocked access based on your browser's "
               "signature. (HTTP 403, .../cloudflare-1xxx-errors/error-1010/)"}
        self.assertTrue(M.is_client_block(row))
        self.assertIn("client blocked", M._failure_class(row))
        self.assertNotEqual(M._failure_class(row), "auth (403)")
        # A genuine 403 without the fingerprint marker stays auth.
        self.assertFalse(M.is_client_block({"status": 403, "error": "invalid key"}))
        self.assertEqual(M._failure_class({"status": 403, "error": "invalid key"}),
                         "auth (403)")
        self.assertFalse(M.is_client_block({"status": 200, "error": "browser's signature"}))


class ReportUnitsTest(unittest.TestCase):
    """The report header is in models; its failure counts must be too.

    The first published audit said "92x bad request" next to "145 / 359", where
    92 was probe rows (47 models) and 145 was models — two units in one table.
    """

    def test_failure_counts_are_models_not_probe_rows(self):
        import subprocess
        td = tempfile.mkdtemp()
        cfg = os.path.join(td, "c.json")
        data = os.path.join(td, "h.json")
        out = os.path.join(td, "r.md")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        rows = []
        for _ in range(2):  # two probes each, as a real 2-pass audit writes them
            rows.append({"model": "a", "endpoint": "gw", "ok": False, "status": 400})
            rows.append({"model": "b", "endpoint": "gw", "ok": False, "status": 400})
            rows.append({"model": "c", "endpoint": "gw", "ok": True, "status": 200})
        with open(data, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "rows": rows}, fh)
        subprocess.run([sys.executable, "make_report.py", "--data", data,
                        "--config", cfg, "--out", out, "--title", "T"],
                       check=True, capture_output=True, cwd=os.path.dirname(
                           os.path.dirname(os.path.abspath(__file__))))
        with open(out, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("bad request (400, model rejects the call): 2 models", text)
        self.assertNotIn("4×", text)  # 4 probe rows would be the old, wrong count


class JsonOutputTest(unittest.TestCase):
    """The JSON is the artifact other projects consume, so pin its contract.

    A router hook or a model-picker filter reads these fields; a rename here
    silently breaks them, which is why the schema tag and key names are tested.
    """

    @staticmethod
    def _r(model, ok, lat=None, status=200):
        return {"endpoint": "gw", "model": model, "ok": ok,
                "status": 200 if ok else status, "latency_ms": lat,
                "ttft_ms": None, "stream_ok": None, "tools_ok": None}

    def rows(self):
        return ([self._r("steady", True, 400.0)] * 2
                + [self._r("shaky", True, 100.0), self._r("shaky", False, status=429)]
                + [self._r("dead", False, status=404)] * 2)

    def test_schema_and_shape(self):
        d = M.build_audit_json("gw", 3, self.rows(), generated_at="T")
        self.assertEqual(d["schema"], M.AUDIT_JSON_SCHEMA)
        self.assertEqual(d["gateway"], "gw")
        self.assertEqual(d["generated_at"], "T")
        for key in ("advertised", "probed", "passes", "alive", "alive_pct",
                    "reliable", "flaky", "never", "latency_ms", "ttft_ms",
                    "stream", "tools"):
            self.assertIn(key, d["summary"])

    def test_verdicts_and_counts_fold_per_model(self):
        d = M.build_audit_json("gw", 3, self.rows(), generated_at="T")
        by_id = {m["id"]: m for m in d["models"]}
        self.assertEqual(by_id["steady"]["verdict"], "reliable")
        self.assertEqual(by_id["shaky"]["verdict"], "flaky")
        self.assertEqual(by_id["dead"]["verdict"], "down")
        self.assertEqual(by_id["shaky"]["probes"], 2)
        self.assertEqual(by_id["shaky"]["ok"], 1)
        self.assertEqual(by_id["dead"]["fail"], "not found (404)")
        self.assertEqual(d["summary"]["probed"], 3)
        self.assertEqual(d["summary"]["alive"], 2)      # steady + shaky
        self.assertEqual(d["summary"]["reliable"], 1)
        self.assertEqual(d["summary"]["flaky"], 1)
        self.assertEqual(d["summary"]["never"], 1)

    def test_models_are_sorted_by_confidence_then_name(self):
        d = M.build_audit_json("gw", 3, self.rows(), generated_at="T")
        self.assertEqual([m["id"] for m in d["models"]][0], "steady")
        lowers = [m["success_lower"] for m in d["models"]]
        self.assertEqual(lowers, sorted(lowers, reverse=True))

    def test_thin_evidence_is_flagged(self):
        d = M.build_audit_json("gw", 1, [self._r("one", True, 10.0)], generated_at="T")
        self.assertTrue(d["models"][0]["low_evidence"])
        self.assertLess(d["models"][0]["probes"], M.MIN_EVIDENCE)

    def test_failure_breakdown_is_per_model(self):
        d = M.build_audit_json("gw", 3, self.rows(), generated_at="T")
        reasons = {f["reason"]: f["models"] for f in d["failures"]}
        self.assertEqual(reasons["not found (404)"], 1)
        self.assertEqual(reasons["quota / rate limit (429)"], 1)

    def test_empty_run_is_valid_json_not_an_exception(self):
        d = M.build_audit_json("gw", 0, [], generated_at="T")
        self.assertEqual(d["summary"]["probed"], 0)
        self.assertEqual(d["models"], [])
        self.assertIsNone(d["summary"]["latency_ms"]["p50"])

    def test_json_is_parseable_end_to_end(self):
        out = json.loads(json.dumps(M.build_audit_json("gw", 3, self.rows(),
                                                       generated_at="T")))
        self.assertEqual(len(out["models"]), 3)

    def test_report_json_carries_the_ranking(self):
        ctx = M.Context("", os.path.join(tempfile.mkdtemp(), "h.json"))
        ctx.endpoints = [M.Endpoint({"name": "e", "base_url": "http://e/v1"})]
        ctx.store.append([row(True, 200, 100.0, model="m1")])
        with mock.patch.object(M, "discover_models_detailed",
                               side_effect=lambda ep, timeout=20: [{"id": "m1", "pricing": {}}]):
            ranking = M.build_ranking(ctx.store, ctx.endpoints)
        d = M.build_report_json(ctx, ranking)
        self.assertEqual(d["schema"], M.REPORT_JSON_SCHEMA)
        self.assertEqual(d["endpoints"][0]["name"], "e")
        self.assertEqual(d["models"][0]["id"], "e/m1")
        self.assertEqual(d["probes"], 1)

    def test_model_type_name_heuristics(self):
        cases = {
            "text-embedding-3-small": "embedding",
            "bge-large-zh-v1.5": "embedding",
            "dall-e-3": "image",
            "flux-pro-1.1": "image",
            "qwen-image": "image",
            "whisper-1": "audio",
            "gpt-4o-mini-tts": "audio",
            "sora-2": "video",
            "veo-3.0-generate": "video",
            "kling-v2-master": "video",
            "runway-gen4": "video",
            "foo-video": "video",
            "foo-video-v2": "video",
            "hunyuan-video": "video",
            "acme/video-model-1": "video",
        }
        for model, kind in cases.items():
            self.assertEqual(M.classify_model_type(model), (kind, "name"), model)

    def test_model_type_never_flags_chat_models(self):
        # Vision/audio-capable chat models must stay unknown (still probed),
        # never silently hidden as non-chat.
        for model in ("gpt-4o", "gpt-4o-audio-preview", "gpt-4o-realtime-preview",
                      "claude-sonnet-4", "gemini-2.5-pro", "qwen2.5-vl-72b",
                      "llama-3.2-90b-vision", "deepseek-chat", "glm-4v-plus",
                      "kimi-k2", "grok-4", "mistral-large", "o3", "command-r-plus",
                      "thinkingmachines/inkling", "openai/gpt-audio",
                      "myvideochat", "videochat-7b"):
            self.assertEqual(M.classify_model_type(model)[0], "unknown", model)

    def test_model_type_metadata_wins_over_name(self):
        item = {"id": "flux-chat", "architecture": {"modality": "text->text"}}
        self.assertEqual(M.classify_model_type("flux-chat", item), ("chat", "metadata"))
        item = {"id": "mystery", "architecture": {"modality": "text->video"}}
        self.assertEqual(M.classify_model_type("mystery", item), ("video", "metadata"))
        item = {"id": "mystery", "architecture": {"output_modalities": ["image"]}}
        self.assertEqual(M.classify_model_type("mystery", item), ("image", "metadata"))

    def test_probe_skips_non_chat_without_request(self):
        ep = M.Endpoint({"name": "e", "base_url": "http://x/v1"})
        with mock.patch.object(M, "_post", side_effect=AssertionError("must not probe")):
            row = M.probe_model(ep, "sora-2")
        self.assertFalse(row["ok"])
        self.assertEqual(row["type"], "video")
        self.assertEqual(row["error_type"], "non_chat")

    def test_probe_400_error_names_non_chat_type(self):
        ep = M.Endpoint({"name": "e", "base_url": "http://x/v1"})
        body = {"error": {"message": "This is an embedding model; use /embeddings"}}
        with mock.patch.object(M, "_post", return_value=(400, body, 5.0)):
            row = M.probe_model(ep, "mystery-model", check_stream=False)
        self.assertEqual(row["type"], "embedding")
        self.assertEqual(row["error_type"], "non_chat")

    def test_audit_counts_non_chat_separately(self):
        rows = [
            {"model": "gpt-x", "ok": True, "latency_ms": 100, "type": "chat"},
            {"model": "sora-2", "ok": False, "latency_ms": None, "type": "video",
             "error_type": "non_chat", "error": "non-chat model (video)"},
            {"model": "dead-chat", "ok": False, "latency_ms": None, "type": "unknown",
             "status": 500, "error": "HTTP 500"},
        ]
        report = M.build_audit("gw", 3, rows)
        self.assertIn("Non-chat, not probed | 1 (video 1)", report)
        self.assertIn("| type |", report)
        data = M.build_audit_json("gw", 3, rows)
        self.assertEqual(data["summary"]["non_chat"], 1)
        self.assertEqual(data["summary"]["never"], 1)
        by_id = {m["id"]: m for m in data["models"]}
        self.assertEqual(by_id["sora-2"]["verdict"], "non_chat")
        self.assertEqual(by_id["sora-2"]["type"], "video")

    def test_format_switch_is_understood_both_ways(self):
        self.assertTrue(M._want_json({"format": "json"}))
        self.assertTrue(M._want_json({"format": "JSON"}))
        self.assertTrue(M._want_json({"json": True}))
        self.assertTrue(M._want_json({"json": "true"}))
        self.assertFalse(M._want_json({}))
        self.assertFalse(M._want_json({"format": "markdown"}))
        self.assertFalse(M._want_json({"json": "false"}))


class ClientUserAgentTest(unittest.TestCase):
    """Every request ModelLens makes must say who it is.

    Magpie fills usage.jsonl's `agent` from the User-Agent, falling back to the
    executable name. Without an explicit UA our probes got logged under names
    that changed with how they were launched (Python-urllib, ModelLens-Monitor,
    Simple-Launcher-Executable), which made them indistinguishable from real
    client traffic in the passive-evidence path.
    """

    def _capture(self, call):
        seen = {}

        class FakeResp:
            status = 200

            def read(self):
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(req, timeout=None):
            seen["ua"] = req.get_header("User-agent")
            return FakeResp()

        with mock.patch.object(M.urllib.request, "urlopen", fake_urlopen):
            call()
        return seen.get("ua")

    def test_get_and_post_identify_themselves(self):
        ua_get = self._capture(lambda: M._get("http://h/v1/models", 5))
        ua_post = self._capture(
            lambda: M._post("http://h/v1/chat/completions", {"model": "m"}, 5))
        for ua in (ua_get, ua_post):
            self.assertIsNotNone(ua, "no User-Agent header was sent")
            self.assertTrue(ua.startswith("modellens/"), ua)

    def test_stream_probe_identifies_itself(self):
        seen = {}

        class FakeResp:
            status = 200

        def fake_urlopen(req, timeout=None):
            seen["ua"] = req.get_header("User-agent")
            return FakeResp()

        ep = M.Endpoint({"name": "e", "base_url": "http://h/v1"})
        with mock.patch.object(M.urllib.request, "urlopen", fake_urlopen):
            M._open_stream(ep, "m")
        self.assertTrue((seen.get("ua") or "").startswith("modellens/"), seen)

    def test_user_agent_carries_the_version(self):
        self.assertIn(M.SERVER_VERSION, M.CLIENT_USER_AGENT)


if __name__ == '__main__':
    unittest.main()
