"""0.3.0 evidence-first contracts: budgets, capabilities, strict routing, monitor.

No gateway or paid API is called: transports are stubbed and histories are local.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import modellens as M  # noqa: E402
import modellens_monitor as MON  # noqa: E402
import modellens_proxy as P  # noqa: E402


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def probe_row(ok=True, timestamp=None, latency=100.0, status=None, **extra):
    if status is None:
        status = 200 if ok else 500
    row = {"model": "m", "endpoint": "gw", "ok": ok, "status": status,
           "latency_ms": latency if ok else None, "stream_ok": None, "tools_ok": None,
           "probed_at": iso(timestamp if timestamp is not None else time.time() - 60)}
    row.update(extra)
    return row


class RequirementParsingTest(unittest.TestCase):
    def test_require_accepts_comma_text_and_iterables(self):
        self.assertEqual(M._required_checks(" Stream , TOOLS,stream "), {"stream", "tools"})
        self.assertEqual(M._required_checks(["Stream", "json,tools"]), {"stream", "json", "tools"})
        self.assertEqual(M._required_checks(("stream",)), {"stream"})
        self.assertEqual(M._required_checks({"STREAM"}), {"stream"})
        self.assertEqual(M._required_checks(""), set())
        self.assertEqual(M._required_checks(None), set())

    def test_require_rejects_unknown_and_bad_types(self):
        for value in ("bogus", "stream,nope", ["stream", "nope"], ["stream", 1],
                      ("stream", None), {"stream": True}, 5, True):
            with self.assertRaises(ValueError, msg=repr(value)):
                M._required_checks(value)

    def test_min_samples_accepts_positive_int_or_ascii_digits(self):
        self.assertEqual(M._min_samples(None), 1)
        self.assertEqual(M._min_samples(""), 1)
        self.assertEqual(M._min_samples(1), 1)
        self.assertEqual(M._min_samples(3), 3)
        self.assertEqual(M._min_samples("3"), 3)
        self.assertEqual(M._min_samples(" 3 "), 3)

    def test_min_samples_rejects_bool_float_negative_and_unicode_digits(self):
        for value in (True, False, 0, -1, 1.5, 2.0, "0", "-1", "1.5", "abc",
                      "２", "\u0662", [], {}, "  "):
            with self.assertRaises(ValueError, msg=repr(value)):
                M._min_samples(value)


class BudgetPlanTest(unittest.TestCase):
    def test_request_plan_is_the_worst_case_upper_bound(self):
        plan = M.request_plan({"check_json": True}, count=2, passes=3,
                              stream=True, tools=True)
        attempts = 6
        self.assertEqual(plan["schema"], "modellens/plan@1")
        self.assertEqual(plan["models"], 2)
        self.assertEqual(plan["passes"], 3)
        self.assertEqual(plan["calls"], {"chat": attempts, "stream": attempts,
                                        "tools": attempts, "json": attempts})
        self.assertEqual(plan["max_requests"], attempts * 4)
        self.assertEqual(plan["max_output_tokens"], attempts * (
            M.PROBE_MAX_TOKENS + M.STREAM_PROBE_MAX_TOKENS
            + M.TOOLS_PROBE_MAX_TOKENS + M.JSON_PROBE_MAX_TOKENS))
        self.assertEqual(plan["limits"], {})
        self.assertEqual(plan["exceeded"], [])
        self.assertTrue(plan["allowed"])
        self.assertIsNone(plan["cost_usd"])

    def test_disabled_followups_are_not_reserved(self):
        plan = M.request_plan({}, 3, 2, stream=False, tools=False)
        self.assertEqual(plan["calls"], {"chat": 6, "stream": 0, "tools": 0, "json": 0})
        self.assertEqual(plan["max_requests"], 6)
        self.assertEqual(plan["max_output_tokens"], 6 * M.PROBE_MAX_TOKENS)

    def test_limits_accept_ascii_digit_strings_and_mark_exceeded(self):
        args = {"max_requests": "5", "max_output_tokens": "2000", "check_json": False}
        plan = M.request_plan(args, 2, 2, stream=True, tools=False)
        self.assertEqual(plan["max_requests"], 8)
        self.assertEqual(plan["exceeded"], ["max_requests", "max_output_tokens"])
        self.assertFalse(plan["allowed"])
        self.assertEqual(plan["limits"], {"max_requests": 5, "max_output_tokens": 2000})

    def test_equal_to_limit_is_allowed(self):
        plan = M.request_plan({"max_requests": 2, "max_output_tokens": 1024},
                              2, 1, stream=False, tools=False)
        self.assertEqual(plan["limits"], {"max_requests": 2, "max_output_tokens": 1024})
        self.assertTrue(plan["allowed"])

    def test_invalid_limits_are_budget_errors(self):
        for bad in (True, False, 1.5, -1, " 5", "5 ", "５", "abc", "", None, []):
            for key in ("max_requests", "max_output_tokens"):
                with self.assertRaises(M.BudgetError, msg=(key, repr(bad))):
                    M.request_plan({key: bad}, 1, 1, stream=False, tools=False)

    def test_plan_or_stop_preview_and_stop(self):
        plan = M.request_plan({}, 2, 1, stream=False, tools=False)
        preview = M.plan_or_stop({"plan": "true"}, plan)
        self.assertEqual(json.loads(preview), plan)
        self.assertEqual(M.plan_or_stop({"plan": True}, plan), json.dumps(plan, indent=2))
        self.assertEqual(M.plan_or_stop({"plan": "1"}, plan), json.dumps(plan, indent=2))
        self.assertIsNone(M.plan_or_stop({}, plan))
        self.assertIsNone(M.plan_or_stop({"plan": "false"}, plan))
        self.assertIsNone(M.plan_or_stop({"plan": "0"}, plan))

    def test_plan_or_stop_rejects_bad_preview_flag_and_over_budget(self):
        plan = M.request_plan({"max_requests": 1}, 2, 1, stream=False, tools=False)
        with self.assertRaises(M.BudgetError):
            M.plan_or_stop({"plan": "maybe"}, plan)
        with self.assertRaises(M.BudgetError) as cm:
            M.plan_or_stop({}, plan)
        msg = str(cm.exception)
        self.assertIn("No completions sent. Budget exceeded:", msg)
        self.assertIn("max_requests needs 2, limit 1", msg)
        # Preview still works even when the plan exceeds the limit.
        self.assertEqual(json.loads(M.plan_or_stop({"plan": True}, plan))["exceeded"],
                         ["max_requests"])


class ProbeTransportTest(unittest.TestCase):
    def setUp(self):
        self.ep = M.Endpoint({"name": "gw", "base_url": "http://local/v1"})

    def test_stream_and_json_and_tool_probes_use_the_budgeted_token_caps(self):
        payloads = []

        def fake_post(url, payload, timeout, headers=None):
            payloads.append(payload)
            if "tools" in payload:
                body = {"choices": [{"message": {"tool_calls": [
                    {"function": {"name": "modellens_ping", "arguments": "{}"}}]}}]}
            else:
                body = {"choices": [{"message": {"content": '{"ping":"pong"}'}}]}
            return 200, body, 1.0

        with mock.patch.object(M, "_post", side_effect=fake_post):
            self.assertTrue(M.probe_tools(self.ep, "m"))
            self.assertTrue(M.probe_json(self.ep, "m"))
        self.assertEqual(payloads[0]["max_tokens"], M.TOOLS_PROBE_MAX_TOKENS)
        self.assertEqual(payloads[1]["max_tokens"], M.JSON_PROBE_MAX_TOKENS)
        self.assertEqual(payloads[1]["response_format"], {"type": "json_object"})

    def test_open_stream_uses_the_budgeted_token_cap(self):
        seen = []

        class Resp:
            status = 200

        def fake_urlopen(req, timeout):
            seen.append(json.loads(req.data.decode("utf-8")))
            return Resp()

        with mock.patch.object(M.urllib.request, "urlopen", fake_urlopen):
            status, resp, _ms, err = M._open_stream(self.ep, "m")
        self.assertEqual((status, err), (200, None))
        self.assertIsNotNone(resp)
        self.assertTrue(seen[0]["stream"])
        self.assertEqual(seen[0]["max_tokens"], M.STREAM_PROBE_MAX_TOKENS)

    def test_tool_probe_requires_one_exact_call_with_empty_json_arguments(self):
        good = {"name": "modellens_ping", "arguments": "{}"}
        cases = [
            ({"tool_calls": [{"function": good}]}, True),
            ({"tool_calls": [{"function": {"name": "modellens_ping", "arguments": "{\"x\":1}"}}]}, False),
            ({"tool_calls": [{"function": {"name": "modellens_ping", "arguments": "not json"}}]}, False),
            ({"tool_calls": [{"function": {"name": "other", "arguments": "{}"}}]}, False),
            ({"tool_calls": [{"function": good}, {"function": good}]}, False),
            ({"tool_calls": []}, None),
            ({"content": "pong"}, False),
        ]
        for message, expected in cases:
            body = {"choices": [{"message": message}]}
            with mock.patch.object(M, "_post", return_value=(200, body, 1.0)):
                self.assertIs(M.probe_tools(self.ep, "m"), expected, message)

    def test_tool_and_json_probes_return_none_on_transport_or_invalid_body(self):
        with mock.patch.object(M, "_post", return_value=(429, {}, 1.0)):
            self.assertIsNone(M.probe_tools(self.ep, "m"))
            self.assertIsNone(M.probe_json(self.ep, "m"))
        with mock.patch.object(M, "_post", return_value=(200, {"choices": []}, 1.0)):
            self.assertIsNone(M.probe_tools(self.ep, "m"))
            self.assertIs(M.probe_json(self.ep, "m"), False)

    def test_json_probe_requires_the_exact_object(self):
        for content, expected in (('{"ping":"pong"}', True), ('{"ping": "pong"}', True),
                                  ('{"ping":"pong","extra":1}', False), ("pong", False),
                                  (None, False)):
            body = {"choices": [{"message": {"content": content}}]}
            with mock.patch.object(M, "_post", return_value=(200, body, 1.0)):
                self.assertIs(M.probe_json(self.ep, "m"), expected, content)

    def test_checked_probe_only_tests_json_after_chat_success(self):
        with mock.patch.object(M, "_probe_one", return_value={"ok": False}), \
             mock.patch.object(M, "probe_json") as pj:
            row = M.checked_probe(self.ep, "m", False, False, True)
        pj.assert_not_called()
        self.assertNotIn("json_ok", row)
        with mock.patch.object(M, "_probe_one", return_value={"ok": True}), \
             mock.patch.object(M, "probe_json", return_value=True) as pj:
            row = M.checked_probe(self.ep, "m", False, False, True)
        pj.assert_called_once()
        self.assertTrue(row["json_ok"])


class FakeResp:
    def __init__(self, lines):
        self.lines = lines
        self.closed = False

    def __iter__(self):
        return iter(self.lines)

    def close(self):
        self.closed = True


class StreamOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.ep = M.Endpoint({"name": "gw", "base_url": "http://local/v1"})

    def run_sse(self, lines):
        with mock.patch.object(M, "_open_stream",
                               return_value=(200, FakeResp(lines), 10.0, None)):
            return M._probe_stream_sse(self.ep, "m")

    def test_done_after_tokens_marks_complete(self):
        out = self.run_sse([b'data: {"choices":[{"delta":{"content":"hi"}}]}\n',
                            b"data: [DONE]\n"])
        self.assertTrue(out["ok"])
        self.assertTrue(out["complete"])

    def test_finish_reason_marks_complete_without_done_line(self):
        out = self.run_sse([b'data: {"choices":[{"delta":{"content":"hi"},'
                            b'"finish_reason":"stop"}]}\n'])
        self.assertTrue(out["ok"])
        self.assertTrue(out["complete"])

    def test_tokens_without_finish_or_done_are_ok_but_incomplete(self):
        out = self.run_sse([b'data: {"choices":[{"delta":{"content":"hi"}}]}\n'])
        self.assertTrue(out["ok"])
        self.assertFalse(out["complete"])

    def test_content_filter_is_a_failure_even_after_tokens(self):
        out = self.run_sse([b'data: {"choices":[{"delta":{"content":"hi"}}]}\n',
                            b'data: {"choices":[{"delta":{},"finish_reason":"content_filter"}]}\n'])
        self.assertFalse(out["ok"])
        self.assertIn("content_filter", out["error"])

    def test_late_stream_error_overrides_earlier_tokens(self):
        out = self.run_sse([b'data: {"choices":[{"delta":{"content":"hi"}}]}\n',
                            b'data: {"error":{"message":"upstream died"}}\n'])
        self.assertFalse(out["ok"])
        self.assertIn("upstream died", out["error"])

    def test_probe_model_records_visible_exact_and_complete(self):
        body = {"choices": [{"message": {"content": "OK"}}]}
        with mock.patch.object(M, "_post", return_value=(200, body, 12.0)), \
             mock.patch.object(M, "_probe_stream_sse",
                               return_value={"ok": True, "complete": True,
                                             "ttft_ms": 3.0, "latency_ms": 8.0, "error": None}):
            row = M.probe_model(self.ep, "m")
        self.assertTrue(row["visible_ok"])
        self.assertTrue(row["exact_ok"])
        self.assertTrue(row["complete_ok"])
        self.assertTrue(row["stream_ok"])
        with mock.patch.object(M, "_post", return_value=(
                200, {"choices": [{"message": {"content": "hello"}}]}, 12.0)), \
             mock.patch.object(M, "_probe_stream_sse",
                               return_value={"ok": True, "complete": False,
                                             "ttft_ms": None, "latency_ms": 8.0, "error": None}):
            row = M.probe_model(self.ep, "m")
        self.assertTrue(row["visible_ok"])
        self.assertFalse(row["exact_ok"])
        self.assertFalse(row["complete_ok"])


class CapabilityEvidenceTest(unittest.TestCase):
    def test_counts_exclude_non_chat_and_client_blocks_and_use_latest_timestamp(self):
        rows = [
            probe_row(True, timestamp=100, stream_ok=True, tools_ok=True),
            probe_row(False, timestamp=300, status=429, stream_ok=False),
            probe_row(True, timestamp=200, stream_ok=False),
            probe_row(False, timestamp=400, status=403, error_type="client_blocked"),
            probe_row(False, timestamp=500, status=0, error_type="non_chat"),
        ]
        ev = M.capability_evidence(rows)
        self.assertEqual(ev["chat"], {"tested": 3, "passed": 2, "last": False,
                                      "at": iso(300)})
        self.assertEqual(ev["stream"], {"tested": 3, "passed": 1, "last": False,
                                        "at": iso(300)})
        self.assertEqual(ev["tools"], {"tested": 1, "passed": 1, "last": True,
                                       "at": iso(100)})
        self.assertEqual(ev["json"], {"tested": 0, "passed": 0, "last": None, "at": None})

    def test_audit_json_persists_checks(self):
        rows = [probe_row(True, timestamp=100, stream_ok=True, complete_ok=True,
                          visible_ok=True, exact_ok=True, json_ok=True),
                probe_row(True, timestamp=200, stream_ok=False, complete_ok=False,
                          visible_ok=True, exact_ok=False, json_ok=False)]
        doc = M.build_audit_json("gw", 1, rows, generated_at=iso(300))
        checks = doc["models"][0]["checks"]
        self.assertEqual(tuple(checks), M.CHECKS)
        self.assertEqual(checks["chat"]["tested"], 2)
        self.assertEqual(checks["stream"], {"tested": 2, "passed": 1,
                                            "last": False, "at": iso(200)})
        self.assertEqual(checks["complete"], {"tested": 2, "passed": 1,
                                              "last": False, "at": iso(200)})
        self.assertTrue(checks["json"]["last"] is False)
        self.assertEqual(checks["visible"]["passed"], 2)
        self.assertEqual(checks["exact"]["passed"], 1)

    def test_client_blocks_are_not_counted_as_down_models(self):
        rows = [
            probe_row(False, timestamp=100, status=403, error_type="client_blocked",
                      error="blocked based on your browser's signature"),
            probe_row(False, timestamp=200, status=403, error_type="client_blocked",
                      error="blocked based on your browser's signature"),
            probe_row(True, timestamp=100),
        ]
        rows[-1]["model"] = "gw/alive"
        doc = M.build_audit_json("gw", 2, rows, generated_at=iso(300))
        by_id = {m["id"]: m for m in doc["models"]}
        self.assertEqual(by_id["m"]["verdict"], "blocked")
        self.assertEqual(by_id["m"]["checks"]["chat"],
                         {"tested": 0, "passed": 0, "last": None, "at": None})
        self.assertEqual(by_id["m"]["fail"], None)
        self.assertEqual(doc["summary"]["blocked"], 1)
        self.assertEqual(doc["summary"]["probed"], 1)
        self.assertEqual(doc["summary"]["never"], 0)
        self.assertEqual(doc["summary"]["alive"], 1)
        md = M.build_audit("gw", 2, rows, generated_at="T")
        self.assertIn("Probed, but blocked by the client | 1 (no model evidence)", md)
        self.assertIn("blocked by client (no model evidence)", md)
        self.assertNotIn("down: client blocked", md)

    def test_mixed_blocked_rows_use_evaluated_chat_denominator_in_both_formats(self):
        rows = [probe_row(True, timestamp=100 + i, latency=100.0) for i in range(2)]
        rows += [probe_row(False, timestamp=200 + i, status=403,
                           error_type="client_blocked",
                           error="blocked based on your browser's signature")
                 for i in range(3)]
        doc = M.build_audit_json("gw", 1, rows, generated_at=iso(300))
        m = doc["models"][0]
        self.assertEqual(m["verdict"], "reliable")
        self.assertEqual(m["ok"], 2)
        self.assertEqual(m["probes"], 5)
        self.assertEqual(m["checks"]["chat"]["tested"], 2)
        # Client-blocked rows are not model evidence and cannot fill the floor.
        self.assertTrue(m["low_evidence"])
        md = M.build_audit("gw", 1, rows, generated_at="T")
        row_line = next(ln for ln in md.splitlines() if ln.startswith("| `m`"))
        self.assertIn("| reliable | 2/2 |", row_line)
        self.assertIn("| `m` * |", row_line)
        self.assertIn("fewer than 5 probes", md)


class RecommendRequirementsTest(unittest.TestCase):
    def setUp(self):
        self.store = M.Store("")
        self.ctx = SimpleNamespace(store=self.store, endpoints=[])
        self.now = time.time()

    def ranking_row(self, stats):
        return {**stats, "endpoint": "gw", "model": "m", "id": "gw/m", "pricing": {}}

    def call(self, rows, args):
        store = M.Store("")
        store.add([dict(r, endpoint="gw", model="m") for r in rows])
        self.ctx.store = store
        stats = M.score_model(rows, now=self.now)
        with mock.patch.object(M, "build_ranking", return_value=[self.ranking_row(stats)]):
            return M.tool_recommend(self.ctx, args)

    def fresh(self, n=3, **extra):
        return [probe_row(True, timestamp=self.now - 120 + i * 10, **extra)
                for i in range(n)]

    def test_require_is_case_insensitive_and_accepts_lists(self):
        out = self.call(self.fresh(3, stream_ok=True), {"require": " STREAM ", "min_samples": 3})
        self.assertIn("1. gw/m", out)
        self.assertIn("[verified: chat, stream; min samples 3; latest pass fresh]", out)
        out = self.call(self.fresh(3, stream_ok=True, tools_ok=True, json_ok=True),
                        {"require": ["STREAM,tools", "JSON"]})
        self.assertIn("verified: chat, json, stream, tools", out)

    def test_minimum_samples_age_and_latest_result_are_all_enforced(self):
        msg = "No verified candidate: check required capabilities, freshness and sample count."
        self.assertEqual(self.call(self.fresh(2, stream_ok=True),
                                   {"require": "stream", "min_samples": 3}), msg)
        old = [probe_row(True, timestamp=self.now - 7 * 3600, stream_ok=True)] * 3
        self.assertEqual(self.call(old, {"require": "stream"}), msg)
        rows = self.fresh(3, stream_ok=True)
        rows.append(probe_row(False, timestamp=self.now - 5, status=500))
        self.assertEqual(self.call(rows, {"require": "stream"}), msg)
        untimed = [probe_row(True, timestamp=0, stream_ok=True) for _ in range(3)]
        for row in untimed:
            row.pop("probed_at")
        self.assertEqual(self.call(untimed, {"require": "stream"}), msg)

    def test_non_chat_and_client_blocks_do_not_fill_the_sample_floor(self):
        for extra in ({"error_type": "non_chat"}, {"error_type": "client_blocked"},
                      {"status": 403, "error": "blocked based on your browser's signature"}):
            rows = self.fresh(2, stream_ok=True)
            rows.append(probe_row(True, timestamp=self.now - 1, stream_ok=True, **extra))
            out = self.call(rows, {"require": "stream", "min_samples": 3})
            self.assertEqual(out, "No verified candidate: check required capabilities, "
                                  "freshness and sample count.", extra)

    def test_empty_require_still_works_without_verified_heading(self):
        out = self.call(self.fresh(1), {})
        self.assertIn("Profile: capable", out)
        self.assertNotIn("[verified:", out)

    def test_bad_require_or_min_samples_raise_and_mcp_marks_error(self):
        with mock.patch.object(M, "build_ranking", return_value=[]):
            for args in ({"require": "bogus"}, {"require": ["stream", 1]},
                         {"min_samples": True}, {"min_samples": 0},
                         {"min_samples": -1}, {"min_samples": 1.5},
                         {"min_samples": "２"}, {"min_samples": "abc"}):
                with self.assertRaises(ValueError, msg=args):
                    M.tool_recommend(self.ctx, args)
            resp = M.handle(self.ctx, {
                "id": 7, "method": "tools/call",
                "params": {"name": "recommend", "arguments": {"require": "bogus"}}})
        result = resp["result"]
        self.assertTrue(result["isError"])
        self.assertIn("unknown check", result["content"][0]["text"])


class ToolBudgetIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.ep = SimpleNamespace(enabled=True, name="gw", base_url="http://local/v1")
        self.appended = []

        def append(rows):
            self.appended.extend(rows)
            raise AssertionError("must not record probes when plan/budget stops the run")

        self.store = SimpleNamespace(append=append)
        self.ctx = SimpleNamespace(store=self.store, endpoints=[self.ep])

    def test_audit_plan_returns_scope_and_upper_bounds_without_probing(self):
        with mock.patch.object(M, "discover_models", return_value=["a", "b", "c"]), \
             mock.patch.object(M, "checked_probe", side_effect=AssertionError("probed")):
            out = M.tool_audit(self.ctx, {"endpoint": "gw", "limit": 2, "passes": 2,
                                          "check_stream": False, "plan": True})
        plan = json.loads(out)
        self.assertEqual(plan["scope"], {"catalog_size": 3, "matched": 3, "selected": 2,
                                         "filter": "", "sampling": "catalog_order"})
        self.assertEqual(plan["models"], 2)
        self.assertEqual(plan["passes"], 2)
        self.assertEqual(plan["max_requests"], 4)
        self.assertEqual(plan["max_output_tokens"], 4 * M.PROBE_MAX_TOKENS)
        self.assertEqual(self.appended, [])

    def test_audit_over_budget_returns_2_before_any_probe(self):
        with mock.patch.object(M, "discover_models", return_value=["a", "b", "c"]), \
             mock.patch.object(M, "checked_probe", side_effect=AssertionError("probed")):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = M.run_once(self.ctx, "audit", {"endpoint": "gw", "limit": 3,
                                                    "check_stream": False,
                                                    "max_requests": 2})
        self.assertEqual(rc, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("No completions sent. Budget exceeded:", err.getvalue())
        self.assertEqual(self.appended, [])

    def test_audit_json_error_when_no_models_and_no_discovery(self):
        with mock.patch.object(M, "discover_models", return_value=[]), \
             mock.patch.object(M, "_discovery_failure", return_value="gateway down"):
            out = M.tool_audit(self.ctx, {"endpoint": "gw", "format": "json"})
        doc = json.loads(out)
        self.assertEqual(doc, {"schema": M.AUDIT_JSON_SCHEMA, "gateway": "gw",
                               "error": "gateway down"})

    def test_probe_plan_counts_json_and_tools_requests(self):
        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "checked_probe", side_effect=AssertionError("probed")):
            out = M.tool_probe(self.ctx, {"endpoint": "gw", "limit": 1,
                                          "check_stream": False, "check_tools": True,
                                          "check_json": True, "plan": True})
        plan = json.loads(out)
        self.assertEqual(plan["calls"], {"chat": 1, "stream": 0, "tools": 1, "json": 1})
        self.assertEqual(plan["max_requests"], 3)
        self.assertEqual(plan["max_output_tokens"],
                         M.PROBE_MAX_TOKENS + M.TOOLS_PROBE_MAX_TOKENS + M.JSON_PROBE_MAX_TOKENS)

    def test_plan_errors_are_caught_by_run_once(self):
        def bad(ctx, args):
            raise ValueError("boom")

        with mock.patch.object(M, "TOOLS", [("bad", "", {}, bad)]):
            err = io.StringIO()
            with redirect_stderr(err):
                rc = M.run_once(self.ctx, "bad", {})
        self.assertEqual(rc, 2)
        self.assertIn("modellens: boom", err.getvalue())


class CliRequirementTest(unittest.TestCase):
    def run_cli(self, *argv):
        env = dict(os.environ, MODELLENS_CONFIG="", MODELLENS_DATA="",
                   PYTHONIOENCODING="utf-8")
        return subprocess.run(
            [sys.executable, os.path.join(REPO, "modellens.py"), *argv],
            env=env, capture_output=True, text=True, timeout=60)

    def test_invalid_require_and_min_samples_exit_2(self):
        r = self.run_cli("--once", "recommend", "--require", "bogus")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown check", r.stderr)
        r = self.run_cli("--once", "recommend", "--min-samples", "0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("min_samples", r.stderr)

    def test_flags_are_scoped_to_their_commands(self):
        r = self.run_cli("--once", "ranking", "--require", "stream")
        self.assertEqual(r.returncode, 2)
        r = self.run_cli("--once", "ranking", "--plan")
        self.assertEqual(r.returncode, 2)


class StrictProxyTest(unittest.TestCase):
    NOW = M._parse_ts("2026-12-22T12:00:00Z")

    def build(self, rows, cfg=None, overrides=None, capability=True):
        store = M.Store("")
        store.add([dict(r, endpoint="gw", model="m") for r in rows])
        ep = SimpleNamespace(enabled=True, name="gw",
                             **({"capabilities": overrides} if capability and overrides else {}))
        ctx = SimpleNamespace(store=store, endpoints=[ep])
        discovery = SimpleNamespace(models=lambda ep: [{"id": "m"}])
        cfg_obj = P.ProxyConfig(cfg or {})
        return P.build_table(ctx, cfg_obj, discovery, now=self.NOW), cfg_obj

    def fresh(self, n=5, **extra):
        return [probe_row(True, timestamp=self.NOW - 300 + i * 10, **extra)
                for i in range(n)]

    def test_strict_accepts_fresh_repeated_chat_evidence(self):
        table, cfg = self.build(self.fresh(), {"strict_evidence": True})
        self.assertEqual(len(table.candidates), 1)
        self.assertEqual(table.stale_fallback, [])
        ladder = P.build_ladder(table, cfg, "capable", P.Need(), P.Breaker(cfg),
                                P.Sticky(0), None, roll=0.99, now=self.NOW)
        self.assertEqual([c.model for c in ladder["ladder"]], ["m"])
        self.assertEqual(ladder["reason"], "only_candidate")

    def test_strict_rejects_thin_last_failure_and_future_evidence(self):
        cases = {
            "thin": self.fresh(4),
            "last-failure": self.fresh() + [probe_row(False, timestamp=self.NOW - 5),
                                            ],
            "future": [probe_row(True, timestamp=self.NOW + 3600) for _ in range(5)],
        }
        for name, rows in cases.items():
            table, _ = self.build(rows, {"strict_evidence": True})
            self.assertEqual(table.candidates, [], name)
            self.assertEqual(table.stale_fallback, [], name)
            self.assertIn("insufficient_evidence",
                          [s["reason"] for s in table.skipped], name)

    def test_strict_never_uses_stale_fallback(self):
        old = [probe_row(True, timestamp=self.NOW - 7 * 3600) for _ in range(5)]
        table, _ = self.build(old, {"strict_evidence": True, "allow_stale_fallback": True})
        self.assertEqual(table.candidates, [])
        self.assertEqual(table.stale_fallback, [])
        self.assertEqual(table.skipped[0]["reason"], "verdict:stale")
        cfg = P.ProxyConfig({"strict_evidence": True, "allow_stale_fallback": True})
        ladder = P.build_ladder(table, cfg, "capable", P.Need(), P.Breaker(cfg),
                                P.Sticky(0), None, roll=0.99, now=self.NOW)
        self.assertEqual(ladder["ladder"], [])
        self.assertEqual(ladder["reason"], "no_candidate")
        self.assertFalse(ladder["degraded"])

    def test_explicit_stale_fallback_only_when_enabled_and_not_strict(self):
        old = [probe_row(True, timestamp=self.NOW - 7 * 3600) for _ in range(5)]
        table, cfg = self.build(old, {"allow_stale_fallback": True})
        self.assertEqual(table.candidates, [])
        self.assertEqual(len(table.stale_fallback), 1)
        ladder = P.build_ladder(table, cfg, "capable", P.Need(), P.Breaker(cfg),
                                P.Sticky(0), None, roll=0.99, now=self.NOW)
        self.assertEqual([c.model for c in ladder["ladder"]], ["m"])
        self.assertEqual(ladder["reason"], "stale_fallback")
        self.assertTrue(ladder["degraded"])

        table_off, cfg_off = self.build(old, {})
        self.assertEqual(table_off.stale_fallback, [])
        ladder_off = P.build_ladder(table_off, cfg_off, "capable", P.Need(),
                                    P.Breaker(cfg_off), P.Sticky(0), None,
                                    roll=0.99, now=self.NOW)
        self.assertEqual(ladder_off["ladder"], [])
        self.assertEqual(ladder_off["reason"], "no_candidate")

    def test_gate_stale_is_blocked_when_strict_even_if_fallback_enabled(self):
        cand = P.Cand(endpoint="gw", model="m", score=80.0, verdict="stale",
                      success_rate=100.0, median_ms=100.0, ttft_ms=None, attempts=5,
                      age_hours=7.0, pricing={}, caps={}, probe_rows=5, proxy_rows=0)
        both = P.ProxyConfig({"strict_evidence": True, "allow_stale_fallback": True})
        self.assertEqual(P.gate_reason(cand, P.Need(), both), "stale")
        self.assertIsNone(P.gate_reason(cand, P.Need(),
                                        P.ProxyConfig({"allow_stale_fallback": True})))

    def test_strict_requires_fresh_capability_measurements(self):
        rows = self.fresh() + [probe_row(True, timestamp=self.NOW - 7 * 3600,
                                         stream_ok=True, tools_ok=True)]
        table, cfg = self.build(rows, {"strict_evidence": True})
        self.assertEqual(len(table.candidates), 1)
        cand = table.candidates[0]
        self.assertIsNone(cand.caps["stream"])
        self.assertIsNone(cand.caps["tools"])
        self.assertEqual(P.gate_reason(cand, P.Need(stream=True), cfg), "stream_unverified")
        self.assertEqual(P.gate_reason(cand, P.Need(tools=True), cfg), "tools_unverified")

    def test_strict_accepts_fresh_capability_measurement(self):
        rows = self.fresh()
        rows[-1]["stream_ok"] = True
        rows[-1]["tools_ok"] = False
        table, cfg = self.build(rows, {"strict_evidence": True})
        cand = table.candidates[0]
        self.assertIs(cand.caps["stream"], True)
        self.assertIs(cand.caps["tools"], False)
        self.assertIsNone(P.gate_reason(cand, P.Need(stream=True), cfg))
        self.assertEqual(P.gate_reason(cand, P.Need(tools=True), cfg), "tools_unverified")

    def test_strict_ignores_capability_values_from_non_chat_or_client_block_rows(self):
        for extra in ({"error_type": "non_chat"}, {"error_type": "client_blocked"}):
            rows = self.fresh()
            rows.append(probe_row(True, timestamp=self.NOW - 5, stream_ok=True, **extra))
            table, _ = self.build(rows, {"strict_evidence": True})
            self.assertIsNone(table.candidates[0].caps["stream"], extra)

    def test_explicit_capability_override_wins_under_strict(self):
        rows = self.fresh() + [probe_row(True, timestamp=self.NOW - 7 * 3600,
                                         stream_ok=True)]
        table, cfg = self.build(rows, {"strict_evidence": True},
                                overrides={"m": {"stream": True}})
        self.assertIs(table.candidates[0].caps["stream"], True)
        self.assertIsNone(P.gate_reason(table.candidates[0], P.Need(stream=True), cfg))

    def test_strict_turns_off_permissive_caps(self):
        cfg = P.ProxyConfig({"strict_evidence": True, "permissive_caps": True})
        base = dict(endpoint="gw", model="m", score=80.0, verdict="healthy",
                    success_rate=100.0, median_ms=100.0, ttft_ms=None, attempts=5,
                    age_hours=0.1, pricing={}, probe_rows=5, proxy_rows=0)
        for need, caps, reason in (
                (P.Need(stream=True), {"stream": None}, "stream_unverified"),
                (P.Need(tools=True), {"tools": None}, "tools_unverified"),
                (P.Need(json_mode=True), {"json": None}, "json_unverified"),
                (P.Need(vision=True), {"vision": None}, "vision_unverified")):
            cand = P.Cand(**base, caps=caps)
            self.assertEqual(P.gate_reason(cand, need, cfg), reason)
            permissive = P.ProxyConfig({"permissive_caps": True})
            self.assertIsNone(P.gate_reason(cand, need, permissive), reason)
        false_stream = P.Cand(**base, caps={"stream": False})
        self.assertEqual(P.gate_reason(false_stream, P.Need(stream=True), cfg), "no_stream")


class MonitorEvidenceTest(unittest.TestCase):
    NOW = 1_700_000_000.0

    def test_non_chat_rows_stay_unknown_and_keep_prior_success_time(self):
        rows = [
            probe_row(True, timestamp=self.NOW - 1000),
            {"model": "m", "endpoint": "gw", "ok": False, "status": 0,
             "error_type": "non_chat", "probed_at": iso(self.NOW - 100)},
        ]
        st = MON.derive_states(rows, "gw")["m"]
        self.assertEqual(st["state"], MON.STATE_UNKNOWN)
        self.assertTrue(st["non_chat"])
        self.assertEqual(st["last_ok_at"], iso(self.NOW - 1000))

    def test_non_chat_rows_are_never_due_and_status_marks_them(self):
        rows = [{"model": "sora-2", "endpoint": "gw", "ok": False, "status": 0,
                 "error_type": "non_chat", "probed_at": iso(self.NOW - 100)}]
        states = MON.derive_states(rows, "gw")
        self.assertEqual(MON.pick_due(["sora-2"], states, self.NOW, 60, 120), [])
        status = MON.build_status("gw", ["sora-2", "never"], states, self.NOW, 60, 120, [])
        by_id = {m["id"]: m for m in status["models"]}
        self.assertEqual(by_id["sora-2"]["probe"], "non_chat")
        self.assertIsNone(by_id["sora-2"]["next_due_at"])
        self.assertIsNone(by_id["sora-2"]["evidence"])
        self.assertEqual(by_id["sora-2"]["state"], MON.STATE_UNKNOWN)
        self.assertIn("next_due_at", by_id["never"])
        self.assertNotIn("probe", by_id["never"])

    def test_monitor_does_not_transition_on_non_chat_or_client_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "config.json")
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
            data = os.path.join(tmp, "history.json")
            status = os.path.join(tmp, "status.json")
            ctx = M.Context(cfg, data)
            ctx.store.append([probe_row(True, timestamp=self.NOW - 100)])
            mon = MON.Monitor(ctx, ctx.endpoints[0], status,
                              now_fn=lambda: self.NOW, sleep_fn=lambda s: None)
            for row in (
                {"model": "m", "endpoint": "gw", "ok": False, "status": 0,
                 "error_type": "non_chat", "probed_at": iso(self.NOW)},
                {"model": "m", "endpoint": "gw", "ok": False, "status": 403,
                 "error": "blocked based on your browser's signature",
                 "probed_at": iso(self.NOW)},
            ):
                with mock.patch.object(M, "probe_model", return_value=dict(row)):
                    got = mon.probe_one("m", "alive")
                self.assertEqual(got["model"], "m")
                self.assertEqual(mon.transitions, [], row)
            stored = [r for r in ctx.store.for_model("gw", "m")
                      if r.get("source") == "monitor"]
            self.assertEqual(len(stored), 2)

    def test_run_once_skips_non_chat_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "config.json")
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
            data = os.path.join(tmp, "history.json")
            status = os.path.join(tmp, "status.json")
            st = M.Store(data)
            st.append([{"model": "sora-2", "endpoint": "gw", "ok": False, "status": 0,
                        "error_type": "non_chat", "probed_at": iso(self.NOW - 100)}])
            ctx = M.Context(cfg, data)
            mon = MON.Monitor(ctx, ctx.endpoints[0], status,
                              now_fn=lambda: self.NOW, sleep_fn=lambda s: None)
            with mock.patch.object(M, "discover_models", return_value=["sora-2"]), \
                 mock.patch.object(M, "probe_model", side_effect=AssertionError("probed")):
                self.assertEqual(mon.run_once(self.NOW), 0)
            with open(status, encoding="utf-8") as fh:
                doc = json.load(fh)
            entry = doc["models"][0]
            self.assertEqual(entry["state"], MON.STATE_UNKNOWN)
            self.assertEqual(entry["probe"], "non_chat")
            self.assertIsNone(entry["next_due_at"])
            self.assertEqual(doc["summary"]["unknown"], 1)

    def test_client_blocked_ids_back_off_and_do_not_starve_other_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "config.json")
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
            data = os.path.join(tmp, "history.json")
            status = os.path.join(tmp, "status.json")
            blocked = [f"a-blocked-{i}" for i in range(5)]
            ctx = M.Context(cfg, data)
            ctx.store.append([
                {"model": m, "endpoint": "gw", "ok": False, "status": 403,
                 "error": "error code: 1010 blocked based on your browser's signature",
                 "error_type": "client_blocked", "probed_at": iso(self.NOW - 100)}
                for m in blocked])
            states = MON.derive_states(ctx.store.rows, "gw")
            due = MON.pick_due(blocked + ["z-normal"], states, self.NOW, 3600, 21600,
                               client_block_interval=900)
            self.assertEqual([m for m, _ in due], ["z-normal"])
            later = MON.pick_due(blocked + ["z-normal"], states, self.NOW + 801,
                                 3600, 21600, client_block_interval=900)
            self.assertEqual(later[0][0], "z-normal")       # never-probed still first
            self.assertEqual(len(later), 6)

            mon = MON.Monitor(ctx, ctx.endpoints[0], status,
                              now_fn=lambda: self.NOW, sleep_fn=lambda s: None,
                              batch=5, client_block_interval=900)
            probed = []

            def fake_probe(ep, model, check_stream=True):
                probed.append(model)
                return probe_row(True, timestamp=self.NOW, model=model)

            with mock.patch.object(M, "discover_models",
                                   return_value=blocked + ["z-normal-1", "z-normal-2"]), \
                 mock.patch.object(M, "probe_model", side_effect=fake_probe):
                self.assertEqual(mon.run_once(self.NOW), 2)
            self.assertEqual(sorted(probed), ["z-normal-1", "z-normal-2"])
            with open(status, encoding="utf-8") as fh:
                doc = json.load(fh)
            entry = {m["id"]: m for m in doc["models"]}["a-blocked-0"]
            self.assertEqual(entry["state"], MON.STATE_UNKNOWN)
            self.assertEqual(entry["evidence"], None)
            self.assertEqual(entry["next_due_at"], iso(self.NOW - 100 + 900))

            # A previously alive model whose latest attempt was client-blocked
            # must also wait out the backoff instead of looking due every pass.
            known_rows = [
                {"model": "z-known", "endpoint": "gw", "ok": True, "status": 200,
                 "latency_ms": 50.0, "probed_at": iso(self.NOW - 7200)},
                {"model": "z-known", "endpoint": "gw", "ok": False, "status": 403,
                 "error": "error code: 1010 blocked based on your browser's signature",
                 "error_type": "client_blocked", "probed_at": iso(self.NOW - 100)},
            ]
            known_states = MON.derive_states(known_rows, "gw")
            self.assertEqual(known_states["z-known"]["state"], MON.STATE_ALIVE)
            self.assertEqual(MON.pick_due(["z-known"], known_states, self.NOW, 3600, 21600,
                                          client_block_interval=900), [])
            recovered = MON.pick_due(["z-known"], known_states, self.NOW + 801,
                                     3600, 21600, client_block_interval=900)
            self.assertEqual([m for m, _ in recovered], ["z-known"])
            st = MON.build_status("gw", ["z-known"], known_states, self.NOW, 3600, 21600, [],
                                  client_block_interval=900)
            self.assertEqual(st["models"][0]["next_due_at"], iso(self.NOW - 100 + 900))


if __name__ == "__main__":
    unittest.main()
