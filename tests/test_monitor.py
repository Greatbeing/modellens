"""The monitor: adaptive due logic, status document, transitions.

The status file is what a person (or another tool) reads to answer "which
models work right now", so the counting and the state folding are pinned here.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import modellens as M  # noqa: E402
import modellens_monitor as MON  # noqa: E402


def iso(ts):
    return MON._now_iso(ts)


def probe_row(model, ok, status=200, probed_at=None, endpoint="gw", latency=100.0):
    return {"endpoint": endpoint, "model": model, "ok": ok, "status": status,
            "latency_ms": latency, "stream_ok": None, "tools_ok": None,
            "error": None, "error_type": None,
            "probed_at": probed_at or iso(1_700_000_000)}


class DeriveStatesTest(unittest.TestCase):
    def test_latest_row_decides_state(self):
        rows = [probe_row("a", True, probed_at="2026-12-16T00:00:00Z"),
                probe_row("a", False, 429, probed_at="2026-12-16T01:00:00Z")]
        st = MON.derive_states(rows, "gw")
        self.assertEqual(st["a"]["state"], MON.STATE_DOWN)
        self.assertIn("429", st["a"]["fail"])
        self.assertEqual(st["a"]["last_ok_at"], "2026-12-16T00:00:00Z")

    def test_out_of_order_rows_do_not_override_newer_state(self):
        rows = [probe_row("a", False, 429, probed_at="2026-12-16T01:00:00Z"),
                probe_row("a", True, probed_at="2026-12-16T00:00:00Z")]
        st = MON.derive_states(rows, "gw")
        self.assertEqual(st["a"]["state"], MON.STATE_DOWN)

    def test_other_endpoints_and_bad_rows_are_ignored(self):
        rows = [probe_row("a", True), probe_row("b", True, endpoint="other"),
                {"endpoint": "gw", "model": "", "ok": True}, {"endpoint": "gw"}]
        st = MON.derive_states(rows, "gw")
        self.assertEqual(set(st), {"a"})

    def test_model_with_no_rows_is_absent(self):
        self.assertEqual(MON.derive_states([], "gw"), {})

    def test_client_signature_block_does_not_overwrite_a_good_state(self):
        # A real Cloudflare 1010 on arena: the probe client was rejected, not
        # the model. It must neither mark a working model down nor freeze an
        # unknown model for --structural-interval (24h).
        good = probe_row("arena/gpt-6.3-astra", True, probed_at="2026-12-16T00:00:00Z")
        blocked = probe_row("arena/gpt-6.3-astra", False, 403,
                            probed_at="2026-12-16T01:00:00Z")
        blocked["error"] = ("Arena: The site owner has blocked access based on "
                            "your browser's signature. (HTTP 403, error-1010/)")
        st = MON.derive_states([good, blocked], "gw")
        self.assertEqual(st["arena/gpt-6.3-astra"]["state"], MON.STATE_ALIVE)
        self.assertIsNone(st["arena/gpt-6.3-astra"]["fail"])
        # A never-probed model stays unknown, so it is first in line next pass.
        self.assertEqual(st, {"arena/gpt-6.3-astra": st["arena/gpt-6.3-astra"]})
        self.assertNotIn("arena/other", MON.derive_states([blocked], "gw"))

    def test_a_real_403_still_marks_the_model_down(self):
        real = probe_row("arena/forbidden", False, 403, probed_at="2026-12-16T01:00:00Z")
        real["error"] = "invalid api key"
        st = MON.derive_states([real], "gw")
        self.assertEqual(st["arena/forbidden"]["state"], MON.STATE_DOWN)
        self.assertIn("auth (403)", st["arena/forbidden"]["fail"])


class DueLogicTest(unittest.TestCase):
    NOW = 2_000_000.0

    def test_unknown_is_always_due(self):
        self.assertTrue(MON.is_due(MON.STATE_UNKNOWN, None, self.NOW, 3600, 21600))

    def test_alive_uses_alive_interval(self):
        self.assertFalse(MON.is_due(MON.STATE_ALIVE, self.NOW - 100, self.NOW, 3600, 21600))
        self.assertTrue(MON.is_due(MON.STATE_ALIVE, self.NOW - 3600, self.NOW, 3600, 21600))

    def test_down_waits_longer(self):
        self.assertFalse(MON.is_due(MON.STATE_DOWN, self.NOW - 3600, self.NOW, 3600, 21600))
        self.assertTrue(MON.is_due(MON.STATE_DOWN, self.NOW - 21600, self.NOW, 3600, 21600))

    def test_unknown_first_then_oldest(self):
        states = {
            "old": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 7200},
            "fresh": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 100},
            "dead": {"state": MON.STATE_DOWN, "probed_ts": self.NOW - 30000},
        }
        due = MON.pick_due(["fresh", "old", "never", "dead"], states, self.NOW, 3600, 21600)
        self.assertEqual([m for m, _ in due], ["never", "dead", "old"])
        self.assertEqual(due[0][1], MON.STATE_UNKNOWN)

    def test_nothing_due_when_all_fresh(self):
        states = {"a": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 10}}
        self.assertEqual(MON.pick_due(["a"], states, self.NOW, 3600, 21600), [])

    def test_excluded_models_are_never_due_even_when_unknown(self):
        # An unknown model is normally always due; --no-probe must win, or the
        # monitor would probe it on the very next pass.
        due = MON.pick_due(["opendesign-go/x", "a/fresh"], {}, self.NOW, 3600, 21600,
                           exclude=("opendesign-go",))
        self.assertEqual([m for m, _ in due], ["a/fresh"])


class StatusDocumentTest(unittest.TestCase):
    NOW = 1_700_000_000.0

    def _status(self):
        rows = [
            probe_row("a/alive", True, probed_at=iso(self.NOW - 100), latency=123.0),
            probe_row("b/down", False, 429, probed_at=iso(self.NOW - 100)),
        ]
        states = MON.derive_states(rows, "gw")
        return MON.build_status("gw", ["a/alive", "b/down", "c/never"], states,
                                self.NOW, 3600, 21600, [])

    def test_schema_and_summary(self):
        s = self._status()
        self.assertEqual(s["schema"], MON.STATUS_SCHEMA)
        self.assertEqual(s["gateway"], "gw")
        self.assertEqual(s["summary"]["advertised"], 3)
        self.assertEqual(s["summary"]["alive"], 1)
        self.assertEqual(s["summary"]["down"], 1)
        self.assertEqual(s["summary"]["unknown"], 1)
        self.assertEqual(s["summary"]["monitored"], 3)
        self.assertAlmostEqual(s["summary"]["alive_pct"], 33.3, places=1)

    def test_advertised_is_the_catalog_even_when_a_filter_narrows_the_set(self):
        # --contains must not turn a 359-model gateway into "advertised: 4".
        s = MON.build_status("gw", ["a/one"], {}, self.NOW, 3600, 21600,
                             [], advertised=359)
        self.assertEqual(s["summary"]["advertised"], 359)
        self.assertEqual(s["summary"]["monitored"], 1)

    def test_models_are_ordered_alive_down_unknown(self):
        s = self._status()
        self.assertEqual([m["id"] for m in s["models"]], ["a/alive", "b/down", "c/never"])
        self.assertEqual(s["models"][1]["state"], MON.STATE_DOWN)
        self.assertIn("429", s["models"][1]["fail"])
        self.assertEqual(s["models"][0]["latency_ms"], 123.0)

    def test_unknown_model_has_no_probe_time(self):
        s = self._status()
        never = [m for m in s["models"] if m["id"] == "c/never"][0]
        self.assertIsNone(never["probed_at"])
        self.assertIsNone(never["last_ok_at"])
        self.assertEqual(never["state"], MON.STATE_UNKNOWN)

    def test_markdown_has_the_counts_and_lists(self):
        md = MON.render_status_md(self._status())
        self.assertIn("# ModelLens status — gw", md)
        self.assertIn("1 alive", md)
        self.assertIn("a/alive", md)
        self.assertIn("b/down", md)
        self.assertIn("quota / rate limit (429)", md)
        self.assertIn("## Unknown", md)

    def test_providers_roll_up_the_same_states(self):
        # One line per provider prefix: a channel-level outage should be visible
        # without reading 500 model rows ("qwencloud: 1 alive of 49").
        s = self._status()
        self.assertEqual(s["providers"]["a"],
                         {"total": 1, "alive": 1, "down": 0, "unknown": 0,
                          "structural_down": 0, "excluded": 0})
        self.assertEqual(s["providers"]["b"]["down"], 1)
        self.assertEqual(s["providers"]["c"]["unknown"], 1)
        self.assertEqual(sum(p["total"] for p in s["providers"].values()), len(s["models"]))
        md = MON.render_status_md(s)
        self.assertIn("## By provider", md)
        self.assertIn("| a | 1 | 0 | 0 | 0 | 1 |", md)

    def test_provider_rollup_tracks_structural_and_excluded(self):
        rows = [probe_row("p1/x", False, 403, probed_at=iso(self.NOW - 100)),
                probe_row("p1/y", True, probed_at=iso(self.NOW - 100))]
        states = MON.derive_states(rows, "gw")
        s = MON.build_status("gw", ["p1/x", "p1/y", "p1/z"], states, self.NOW,
                             3600, 21600, [], excluded={"p1/z"})
        p = s["providers"]["p1"]
        self.assertEqual((p["total"], p["alive"], p["down"], p["unknown"]),
                         (3, 1, 1, 1))
        self.assertEqual(p["structural_down"], 1)
        self.assertEqual(p["excluded"], 1)

    def test_transitions_show_in_markdown(self):
        s = self._status()
        s["transitions"] = [{"at": "2026-12-16T00:00:00Z", "model": "a/alive",
                             "from": "alive", "to": "down", "fail": "quota / rate limit (429)"}]
        md = MON.render_status_md(s)
        self.assertIn("Recent changes", md)
        self.assertIn("went down", md)

    def test_excluded_models_are_listed_without_a_due_time(self):
        # Excluded models stay visible (the gateway still lists them) but must
        # not claim a due time, which would read as "about to be checked".
        states = MON.derive_states([probe_row("a/alive", True, probed_at=iso(self.NOW - 100))], "gw")
        s = MON.build_status("gw", ["a/alive", "c/never"], states, self.NOW, 3600, 21600, [],
                             excluded={"c/never"})
        self.assertEqual(s["summary"]["probe_excluded"], 1)
        entry = [m for m in s["models"] if m["id"] == "c/never"][0]
        self.assertEqual(entry["probe"], "excluded")
        self.assertIsNone(entry["next_due_at"])
        self.assertEqual(entry["state"], MON.STATE_UNKNOWN)
        md = MON.render_status_md(s)
        self.assertIn("1 excluded from probing", md)
        self.assertIn("c/never", md)


class MonitorRunTest(unittest.TestCase):
    NOW = 1_700_000_000.0

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "config.json")
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        self.data = os.path.join(self.tmp, "history.json")
        self.status = os.path.join(self.tmp, "status.json")

    def make_monitor(self, **kw):
        ctx = M.Context(self.cfg, self.data)
        return MON.Monitor(ctx, ctx.endpoints[0], self.status,
                           now_fn=lambda: self.NOW, sleep_fn=lambda s: None, **kw)

    def seed(self, rows):
        st = M.Store(self.data)
        st.append(rows)

    def test_probe_that_goes_down_is_recorded_as_transition(self):
        self.seed([probe_row("a", True, probed_at=iso(self.NOW - 7200))])
        mon = self.make_monitor()

        def fake(ep, model, check_stream=True):
            return probe_row(model, False, 429, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            n = mon.run_once(self.NOW)
        self.assertEqual(n, 1)
        self.assertEqual(len(mon.transitions), 1)
        t = mon.transitions[0]
        self.assertEqual((t["model"], t["from"], t["to"]), ("a", "alive", "down"))
        self.assertIn("429", t["fail"])

        with open(self.status, encoding="utf-8") as fh:
            status = json.load(fh)
        self.assertEqual(status["summary"]["down"], 1)
        self.assertEqual(status["transitions"][0]["model"], "a")
        self.assertTrue(os.path.exists(os.path.splitext(self.status)[0] + ".md"))

    def test_first_sighting_unknown_to_alive_is_not_a_transition(self):
        mon = self.make_monitor()

        def fake(ep, model, check_stream=True):
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        self.assertEqual(mon.transitions, [])
        with open(self.status, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["summary"]["alive"], 1)

    def test_recovery_is_recorded_down_to_alive(self):
        self.seed([probe_row("a", False, 429, probed_at=iso(self.NOW - 100000))])
        mon = self.make_monitor()

        def fake(ep, model, check_stream=True):
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        self.assertEqual(mon.transitions[0]["from"], "down")
        self.assertEqual(mon.transitions[0]["to"], "alive")

    def test_fresh_model_is_not_probed_again(self):
        self.seed([probe_row("a", True, probed_at=iso(self.NOW - 10))])
        mon = self.make_monitor()
        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "probe_model") as p:
            n = mon.run_once(self.NOW)
        self.assertEqual(n, 0)
        p.assert_not_called()

    def test_batch_limits_probes_per_pass(self):
        mon = self.make_monitor(batch=2)

        def fake(ep, model, check_stream=True):
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a", "b", "c", "d"]), \
             mock.patch.object(M, "probe_model", side_effect=fake) as p:
            n = mon.run_once(self.NOW)
        self.assertEqual(n, 2)
        self.assertEqual(p.call_count, 2)

    def test_webhook_fires_on_transition(self):
        self.seed([probe_row("a", True, probed_at=iso(self.NOW - 7200))])
        mon = self.make_monitor(webhook="http://hook.test/x")

        def fake(ep, model, check_stream=True):
            return probe_row(model, False, 429, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "probe_model", side_effect=fake), \
             mock.patch.object(MON.urllib.request, "urlopen") as up:
            mon.run_once(self.NOW)
        up.assert_called_once()
        req = up.call_args[0][0]
        self.assertEqual(req.full_url, "http://hook.test/x")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], "a")
        self.assertEqual(body["to"], "down")

    def test_previous_transitions_survive_restart(self):
        self.seed([probe_row("a", True, probed_at=iso(self.NOW - 7200))])
        mon = self.make_monitor()

        def fake(ep, model, check_stream=True):
            return probe_row(model, False, 429, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        again = self.make_monitor()
        self.assertEqual(len(again.transitions), 1)

    def test_cli_once_writes_status(self):
        with mock.patch.object(M, "discover_models", return_value=["a"]), \
             mock.patch.object(M, "probe_model",
                               side_effect=lambda ep, m, check_stream=True:
                               probe_row(m, True, probed_at=iso(self.NOW))):
            rc = MON.main(["--config", self.cfg, "--data", self.data,
                           "--status", self.status, "--once", "--batch", "1"])
        self.assertEqual(rc, 0)
        with open(self.status, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["summary"]["alive"], 1)

    def test_cli_no_probe_flag_skips_that_provider(self):
        with mock.patch.object(M, "discover_models",
                               return_value=["opendesign-go/x", "a/ok"]), \
             mock.patch.object(M, "probe_model",
                               side_effect=lambda ep, m, check_stream=True:
                               probe_row(m, True, probed_at=iso(self.NOW))) as p:
            rc = MON.main(["--config", self.cfg, "--data", self.data,
                           "--status", self.status, "--once", "--batch", "5",
                           "--no-probe", "opendesign-go"])
        self.assertEqual(rc, 0)
        self.assertEqual([c.args[1] for c in p.call_args_list], ["a/ok"])
        with open(self.status, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["summary"]["probe_excluded"], 1)

    def test_contains_filter_reports_catalog_and_monitored_separately(self):
        mon = self.make_monitor(contains="a/")

        def fake(ep, model, check_stream=True):
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a/1", "b/2"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        with open(self.status, encoding="utf-8") as fh:
            summary = json.load(fh)["summary"]
        self.assertEqual(summary["advertised"], 2)
        self.assertEqual(summary["monitored"], 1)
        self.assertEqual(summary["alive"], 1)

    def test_no_probe_models_stay_in_status_but_are_not_probed(self):
        mon = self.make_monitor(no_probe=("opendesign-go",))

        def fake(ep, model, check_stream=True):
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models",
                               return_value=["opendesign-go/x", "a/ok"]), \
             mock.patch.object(M, "probe_model", side_effect=fake) as p:
            n = mon.run_once(self.NOW)
        self.assertEqual(n, 1)
        self.assertEqual([c.args[1] for c in p.call_args_list], ["a/ok"])
        with open(self.status, encoding="utf-8") as fh:
            status = json.load(fh)
        self.assertEqual(status["summary"]["probe_excluded"], 1)
        ids = [m["id"] for m in status["models"]]
        self.assertIn("opendesign-go/x", ids)
        excluded = [m for m in status["models"] if m["id"] == "opendesign-go/x"][0]
        self.assertEqual(excluded["probe"], "excluded")
        self.assertIsNone(excluded["next_due_at"])

    def test_unchanged_pass_does_not_rewrite_the_status(self):
        # A pass with nothing due changes nothing. On a 508-model gateway the
        # JSON is ~180 KB and the markdown ~25 KB, and rewriting them every
        # --tick (10 s) cost ~2 GB/day of identical bytes.
        self.seed([probe_row("a/x", True, probed_at=iso(self.NOW - 10))])
        mon = self.make_monitor()
        with mock.patch.object(M, "discover_models", return_value=["a/x"]), \
             mock.patch.object(M, "probe_model") as p:
            mon.run_once(self.NOW)
            p.assert_not_called()                  # nothing due
            first = os.path.getmtime(self.status)
            written = os.path.getsize(self.status)
            time.sleep(0.02)
            mon.run_once(self.NOW + 1)
        self.assertEqual(os.path.getsize(self.status), written)
        self.assertEqual(os.path.getmtime(self.status), first)
        with open(self.status, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["summary"]["alive"], 1)

    def test_status_still_refreshes_after_the_interval(self):
        # Skipping identical writes must not turn the file into a dead letter:
        # past --status-interval it is rewritten even without a change.
        self.seed([probe_row("a/x", True, probed_at=iso(self.NOW - 10))])
        mon = self.make_monitor(status_interval=300)
        with mock.patch.object(M, "discover_models", return_value=["a/x"]):
            mon.run_once(self.NOW)
            first = os.path.getmtime(self.status)
            time.sleep(0.02)
            mon.run_once(self.NOW + 400)           # interval elapsed
        self.assertGreater(os.path.getmtime(self.status), first)

    def test_a_change_is_written_even_inside_the_interval(self):
        self.seed([probe_row("a/x", True, probed_at=iso(self.NOW - 100000))])
        mon = self.make_monitor(status_interval=3600)

        def fake(ep, model, check_stream=True):
            return probe_row(model, False, 429, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["a/x"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        with open(self.status, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["summary"]["down"], 1)

    def test_signature_ignores_the_clocks(self):
        a = MON.build_status("gw", ["a/x"], {}, self.NOW, 3600, 21600, [],
                             catalog={"checked_at": "2026-01-01T00:00:00Z"})
        b = MON.build_status("gw", ["a/x"], {}, self.NOW + 50, 3600, 21600, [],
                             catalog={"checked_at": "2026-01-01T00:01:00Z"})
        self.assertEqual(MON.Monitor._status_signature(a),
                         MON.Monitor._status_signature(b))
        c = MON.build_status("gw", ["a/x"], {}, self.NOW + 50, 3600, 21600, [],
                             catalog={"checked_at": "2026-01-01T00:01:00Z"})
        c["summary"]["alive"] = 9
        self.assertNotEqual(MON.Monitor._status_signature(a),
                            MON.Monitor._status_signature(c))


class CatalogChangeTest(unittest.TestCase):
    """The gateway's /models list changes over time; the monitor must notice
    new models and probe them without being told."""

    NOW = 1_700_000_000.0

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "config.json")
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        self.data = os.path.join(self.tmp, "history.json")
        self.status = os.path.join(self.tmp, "status.json")

    def _mon(self, **kw):
        ctx = M.Context(self.cfg, self.data)
        return MON.Monitor(ctx, ctx.endpoints[0], self.status,
                           now_fn=lambda: self.NOW, sleep_fn=lambda s: None, **kw)

    def test_added_model_is_recorded(self):
        mon = self._mon()
        with mock.patch.object(M, "discover_models",
                               side_effect=[["a", "b"], ["a", "b", "c"]]):
            mon.models(self.NOW)
            got = mon.models(self.NOW + 601)
        self.assertEqual(got, ["a", "b", "c"])
        self.assertEqual(mon.catalog_events,
                         [{"at": iso(self.NOW + 601), "change": "added", "model": "c"}])

    def test_removed_model_is_recorded(self):
        mon = self._mon()
        with mock.patch.object(M, "discover_models",
                               side_effect=[["a", "b"], ["a"]]):
            mon.models(self.NOW)
            mon.models(self.NOW + 601)
        self.assertEqual(mon.catalog_events[0]["change"], "removed")
        self.assertEqual(mon.catalog_events[0]["model"], "b")

    def test_added_model_is_probed_on_the_next_pass(self):
        st = M.Store(self.data)
        st.append([probe_row("a", True, probed_at=iso(self.NOW - 10)),
                   probe_row("b", True, probed_at=iso(self.NOW - 10))])
        mon = self._mon()
        seen = []

        def fake(ep, model, check_stream=True):
            seen.append(model)
            return probe_row(model, True, probed_at=iso(self.NOW + 601))

        with mock.patch.object(M, "discover_models",
                               side_effect=[["a", "b"], ["a", "b", "c"]]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.models(self.NOW)
            mon.models(self.NOW + 601)
            mon.run_once(self.NOW + 601)
        self.assertEqual(seen, ["c"])   # a/b still fresh; the new model is probed first

    def test_catalog_changes_persist_across_restart(self):
        mon = self._mon()
        with mock.patch.object(M, "discover_models",
                               side_effect=[["a"], ["a", "c"]]):
            mon.models(self.NOW)
            mon.models(self.NOW + 601)
            mon.write_status(self.NOW + 601)
        again = self._mon()
        self.assertEqual(again.catalog_events, mon.catalog_events)
        # same list again: no duplicate event
        with mock.patch.object(M, "discover_models", return_value=["a", "c"]):
            again.models(self.NOW + 1202)
        self.assertEqual(len(again.catalog_events), 1)

    def test_catalog_webhook_event(self):
        mon = self._mon(webhook="http://hook.test/x")
        with mock.patch.object(M, "discover_models",
                               side_effect=[["a"], ["a", "c"]]), \
             mock.patch.object(MON.urllib.request, "urlopen") as up:
            mon.models(self.NOW)
            mon.models(self.NOW + 601)
        up.assert_called_once()
        body = json.loads(up.call_args[0][0].data.decode("utf-8"))
        self.assertEqual(body["event"], "catalog")
        self.assertEqual(body["added"], ["c"])
        self.assertEqual(body["removed"], [])

    def test_status_document_and_markdown_show_catalog_changes(self):
        mon = self._mon()
        with mock.patch.object(M, "discover_models",
                               side_effect=[["a"], ["a", "c"]]):
            mon.models(self.NOW)
            mon.models(self.NOW + 601)
            status = mon.write_status(self.NOW + 601)
        self.assertEqual(status["catalog"]["changes"][0]["model"], "c")
        self.assertEqual(status["catalog"]["total"], 2)
        md = MON.render_status_md(status)
        self.assertIn("## Catalog changes", md)
        self.assertIn("`c` new", md)

    def test_first_discovery_does_not_report_everything_as_new(self):
        mon = self._mon()          # no previous status -> _catalog_ids is None
        with mock.patch.object(M, "discover_models", return_value=["a", "b"]):
            mon.models(self.NOW)
        self.assertEqual(mon.catalog_events, [])


class StructuralFailureTest(unittest.TestCase):
    """A model that answered 404 will still answer 404 in six hours.

    Measured on two real gateways: 72% and 85% of the down models were in this
    group, so re-probing them every down_interval spent quota to learn nothing.
    """

    NOW = 1_700_000_000.0

    def st(self, status, state=MON.STATE_DOWN):
        return {"state": state, "status": status}

    def test_structural_statuses(self):
        for code in (400, 402, 403, 404, 410):
            self.assertTrue(MON.is_structural_failure(self.st(code)), code)

    def test_transient_statuses(self):
        for code in (429, 500, 502, 503, 504, 0, 499, None):
            self.assertFalse(MON.is_structural_failure(self.st(code)), code)

    def test_alive_is_never_structural(self):
        self.assertFalse(MON.is_structural_failure(self.st(200, MON.STATE_ALIVE)))
        self.assertFalse(MON.is_structural_failure(None))

    def test_interval_for(self):
        self.assertEqual(MON.interval_for(self.st(200, MON.STATE_ALIVE), 3600, 21600, 86400), 3600)
        self.assertEqual(MON.interval_for(self.st(429), 3600, 21600, 86400), 21600)
        self.assertEqual(MON.interval_for(self.st(404), 3600, 21600, 86400), 86400)
        self.assertEqual(MON.interval_for(None, 3600, 21600, 86400), 0.0)

    def test_structural_dead_is_not_due_before_its_interval(self):
        states = {"gone": {"state": MON.STATE_DOWN, "status": 404,
                           "probed_ts": self.NOW - 21600}}
        # 6h since the probe: a transient failure would be due, a structural one not.
        due = MON.pick_due(["gone"], states, self.NOW, 3600, 21600, 86400)
        self.assertEqual(due, [])
        due_later = MON.pick_due(["gone"], states, self.NOW + 86400 - 21600, 3600, 21600, 86400)
        self.assertEqual([m for m, _ in due_later], ["gone"])

    def test_transient_dead_still_due_at_down_interval(self):
        states = {"slow": {"state": MON.STATE_DOWN, "status": 429,
                           "probed_ts": self.NOW - 21600}}
        self.assertEqual([m for m, _ in
                          MON.pick_due(["slow"], states, self.NOW, 3600, 21600, 86400)],
                         ["slow"])

    def test_status_document_reports_the_split(self):
        rows = [probe_row("ok", True, probed_at=iso(self.NOW - 10)),
                probe_row("gone", False, 404, probed_at=iso(self.NOW - 10)),
                probe_row("limited", False, 429, probed_at=iso(self.NOW - 10))]
        states = MON.derive_states(rows, "gw")
        s = MON.build_status("gw", ["ok", "gone", "limited"], states, self.NOW,
                             3600, 21600, [], structural_interval=86400)
        self.assertEqual(s["summary"]["down"], 2)
        self.assertEqual(s["summary"]["structural_down"], 1)
        self.assertEqual(s["intervals_s"]["structural_down"], 86400)
        by = {m["id"]: m for m in s["models"]}
        self.assertEqual(by["gone"]["fail_status"], 404)
        # gone waits 24h, limited waits 6h
        self.assertEqual(by["gone"]["next_due_at"], iso(self.NOW - 10 + 86400))
        self.assertEqual(by["limited"]["next_due_at"], iso(self.NOW - 10 + 21600))
        md = MON.render_status_md(s)
        self.assertIn("can't recover without a change", md)

    def test_monitor_skips_structural_dead_models(self):
        tmp = tempfile.mkdtemp()
        cfg = os.path.join(tmp, "config.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        data = os.path.join(tmp, "history.json")
        M.Store(data).append([probe_row("gone", False, 404, probed_at=iso(self.NOW - 21600)),
                              probe_row("limited", False, 429, probed_at=iso(self.NOW - 21600))])
        ctx = M.Context(cfg, data)
        mon = MON.Monitor(ctx, ctx.endpoints[0], os.path.join(tmp, "status.json"),
                          now_fn=lambda: self.NOW, sleep_fn=lambda s: None,
                          structural_interval=86400)
        seen = []

        def fake(ep, model, check_stream=True):
            seen.append(model)
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=["gone", "limited"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        self.assertEqual(seen, ["limited"])   # 404 model is not re-probed at 6h

    def test_cli_accepts_structural_interval(self):
        tmp = tempfile.mkdtemp()
        cfg = os.path.join(tmp, "config.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        status = os.path.join(tmp, "status.json")
        with mock.patch.object(M, "discover_models", return_value=["gone"]), \
             mock.patch.object(M, "probe_model",
                               side_effect=lambda ep, m, check_stream=True:
                               probe_row(m, False, 404, probed_at=iso(self.NOW))):
            rc = MON.main(["--config", cfg, "--data", os.path.join(tmp, "h.json"),
                           "--status", status, "--once", "--structural-interval", "43200"])
        self.assertEqual(rc, 0)
        with open(status, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["intervals_s"]["structural_down"], 43200)
        self.assertEqual(doc["summary"]["structural_down"], 1)


class PassiveUsageTest(unittest.TestCase):
    """The gateway's own usage log is a probe that costs nothing.

    Every served request in it proves a model alive (or records why it failed),
    so a model with real traffic does not need to be probed at all.
    """

    NOW = 1_700_000_000.0

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.log = os.path.join(self.tmp, "usage.jsonl")
        self.status = os.path.join(self.tmp, "status.json")
        self.cfg = os.path.join(self.tmp, "config.json")
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        self.data = os.path.join(self.tmp, "history.json")

    def make_monitor(self, **kw):
        ctx = M.Context(self.cfg, self.data)
        return MON.Monitor(ctx, ctx.endpoints[0], self.status,
                           now_fn=lambda: self.NOW, sleep_fn=lambda s: None,
                           usage_log=self.log, **kw)

    def write_status_doc(self, doc):
        with open(self.status, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def write_log(self, *entries):
        with open(self.log, "w", encoding="utf-8") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

    def entry(self, req, status=200, err=None, err_type=None, stop=None, ago=60, ms=900):
        import datetime
        t = datetime.datetime.fromtimestamp(
            self.NOW - ago, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f0+00:00")
        e = {"t": t, "req": req, "model": req.split("/")[-1], "status": status, "ms": ms,
             "ttft_ms": 300}
        if err:
            e["err"] = err
        if err_type:
            e["err_type"] = err_type
        if stop:
            e["stop"] = stop
        return e

    def gateway_entry(self, req, provider, model, status=200, ago=60, ms=900):
        """A row shaped like a real Magpie log line: routing group + served model."""
        import datetime
        t = datetime.datetime.fromtimestamp(
            self.NOW - ago, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f0+00:00")
        return {"t": t, "req": req, "provider": provider, "model": model,
                "status": status, "ms": ms, "ttft_ms": 300, "agent": "dsh"}

    def test_ok_entry_is_evidence_of_life(self):
        self.write_log(self.entry("gw/model-a"))
        ev, off = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertEqual(ev["gw/model-a"]["state"], MON.STATE_ALIVE)
        self.assertEqual(ev["gw/model-a"]["source"], "usage")
        self.assertEqual(ev["gw/model-a"]["latency_ms"], 900)
        self.assertGreater(off, 0)

    def test_failure_entry_is_evidence_of_failure(self):
        self.write_log(self.entry("gw/model-b", status=400, err="Access denied",
                                  err_type="Arrearage"))
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertEqual(ev["gw/model-b"]["state"], MON.STATE_DOWN)
        self.assertEqual(ev["gw/model-b"]["status"], 402)   # arrears, not a dead model

    def test_client_cancellation_is_not_evidence(self):
        self.write_log(self.entry("gw/model-c", err="canceled", err_type="agent_canceled",
                                  stop="canceled"))
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertEqual(ev, {})

    def test_old_entries_are_ignored(self):
        self.write_log(self.entry("gw/model-d", ago=90000))
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertEqual(ev, {})

    def test_probe_and_gateway_test_rows_are_not_passive_evidence(self):
        # Our own active probes go through Magpie and land in the same usage
        # log as agent Python-urllib. Counting them would let a probe certify
        # itself as "real traffic". Gateway tests and model-list calls are
        # synthetic too; real clients (dsh, claude, opencode, ...) still count.
        own = self.entry("gw/model-own")
        own["agent"] = "Python-urllib"
        gw_test = self.entry("gw/model-test")
        gw_test["kind"] = "provider_test"
        gw_probe = self.entry("gw/model-probe")
        gw_probe.update(agent="magpie", source="probe")
        search = self.entry("gw/model-search")
        search["source"] = "search"
        real = self.entry("gw/model-real")
        real["agent"] = "dsh"
        self.write_log(own, gw_test, gw_probe, search, real)
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertEqual(set(ev), {"gw/model-real"})

    def test_renamed_probe_clients_are_still_not_evidence(self):
        # Magpie derives `agent` from the request's User-Agent, then from the
        # executable name. Our own probes therefore kept arriving under names
        # nobody predicted: before 0.2.19 the console-script launcher
        # (Simple-Launcher-Executable) and the installed monitor exe
        # (ModelLens-Monitor). Measured on the local log: 312 catalogue ids
        # looked "proven by traffic" and only 9 came from a real client.
        names = ("ModelLens-Monitor", "modellens", "modellens/0.2.19",
                 "Simple-Launcher-Executable", "PYTHON-URLLIB")
        entries = []
        for i, name in enumerate(names):
            e = self.entry("gw/model-%d" % i)
            e["agent"] = name
            entries.append(e)
        real = self.entry("gw/model-real")
        real["agent"] = "dsh"
        self.write_log(*entries, real)
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertEqual(set(ev), {"gw/model-real"})

    def test_our_own_client_user_agent_is_recognised(self):
        # The UA this package now sends must be filtered, or the fix only holds
        # until the next release renames it again.
        self.assertTrue(M.CLIENT_USER_AGENT.lower().startswith("modellens/"))
        self.assertTrue(MON.is_synthetic_usage({"agent": M.CLIENT_USER_AGENT}))
        self.assertFalse(MON.is_synthetic_usage({"agent": "dsh"}))

    def test_routing_group_request_credits_the_model_that_served_it(self):
        # Measured on a real 511-model gateway: a client asking for a routing
        # group logs req="group/auto-x" and model="deepseek-v4.1-flash". Keying
        # on `req` alone credited the group and gave the model no evidence at
        # all; provider + model is the catalogue id.
        self.write_log(self.gateway_entry("group/auto-x", "workbuddy", "deepseek-v4.1-flash"))
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertIn("workbuddy/deepseek-v4.1-flash", ev)
        self.assertIn("group/auto-x", ev)      # the group was really used too

    def test_provider_qualified_model_name_does_not_create_a_phantom(self):
        # A served model whose own name contains a slash must be prefixed with
        # its provider; adding the bare name would never match the catalogue.
        self.write_log(self.gateway_entry(
            "group/daily", "modelscope", "deepseek-ai/DeepSeek-V4.1-Flash-1214"))
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertIn("modelscope/deepseek-ai/DeepSeek-V4.1-Flash-1214", ev)
        self.assertNotIn("deepseek-ai/DeepSeek-V4.1-Flash-1214", ev)

    def test_bare_model_without_provider_is_kept_only_when_it_has_a_path(self):
        e = self.gateway_entry("group/y", "", "nvidia/qwen/qwen4-35b-a3b")
        self.write_log(e)
        ev, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertIn("nvidia/qwen/qwen4-35b-a3b", ev)
        # A bare name with no slash can never be a catalogue id.
        self.write_log(self.gateway_entry("group/z", "", "plain-name"))
        ev2, _ = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        self.assertEqual(set(ev2), {"group/z"})

    def test_resume_offset_does_not_reprocess(self):
        self.write_log(self.entry("gw/model-e"))
        ev1, off = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        ev2, off2 = MON.read_usage(self.log, off, 86400.0, self.NOW, "gw")
        self.assertEqual(len(ev1), 1)
        self.assertEqual(ev2, {})          # nothing new to read
        self.assertEqual(off, off2)

    def test_rotated_log_restarts_from_zero(self):
        self.write_log(self.entry("gw/model-f"))
        _, off = MON.read_usage(self.log, 0, 86400.0, self.NOW, "gw")
        # A rotated log is a new, smaller file: the stored offset is past its end.
        self.write_log(self.entry("a/b"))
        ev, off2 = MON.read_usage(self.log, off, 86400.0, self.NOW, "gw")
        self.assertIn("a/b", ev)
        self.assertLess(off2, off + 1)

    def test_newer_usage_beats_older_probe_and_vice_versa(self):
        probe_states = {"a": {"state": MON.STATE_DOWN, "status": 503,
                              "probed_ts": self.NOW - 300}}
        ev = {"a": {"state": MON.STATE_ALIVE, "status": 200, "fail": None,
                    "probed_at": iso(self.NOW - 60), "probed_ts": self.NOW - 60,
                    "source": "usage", "latency_ms": 5, "ttft_ms": 1}}
        merged = MON.merge_passive(probe_states, ev)
        self.assertEqual(merged["a"]["state"], MON.STATE_ALIVE)
        # an older usage sample must not override a fresher probe
        old = {"a": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 900,
                     "probed_at": iso(self.NOW - 900), "source": "usage"}}
        self.assertEqual(MON.merge_passive(probe_states, old)["a"]["state"], MON.STATE_DOWN)

    def test_traffic_proven_model_is_probed_far_less_often(self):
        states = {"m": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 30000,
                        "probed_at": iso(self.NOW - 30000), "source": "usage"}}
        # 8h old: due under the 4h alive interval, not due under a 24h usage one
        self.assertEqual(MON.pick_due(["m"], states, self.NOW, 14400, 21600, 86400),
                         [("m", MON.STATE_ALIVE)])
        self.assertEqual(MON.pick_due(["m"], states, self.NOW, 14400, 21600, 86400, 86400), [])

    def test_default_passive_interval_keeps_the_model_routable(self):
        # recommend and the proxy score only the probe history; passive
        # evidence is merged into status.json but never appended to the store.
        # So a traffic-proven model needs a real probe row inside
        # STALE_AFTER_HOURS to stay routable, and the passive re-probe interval
        # must be shorter than that bar. The old 24h default against a 6h bar
        # left such a model routable for a quarter of every interval.
        bar = M.STALE_AFTER_HOURS * 3600.0
        self.assertLess(MON.USAGE_INTERVAL, bar)
        self.assertLess(self.make_monitor().usage_interval, bar)
        # And it really is re-probed early enough: four hours after the traffic
        # sample it is due, so a probe lands before the bar expires.
        states = {"m": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 4 * 3600,
                        "probed_at": iso(self.NOW - 4 * 3600), "source": "usage"}}
        self.assertEqual(
            MON.pick_due(["m"], states, self.NOW, 14400, 21600, 86400,
                         MON.USAGE_INTERVAL),
            [("m", MON.STATE_ALIVE)])

    def test_status_reports_which_states_came_from_traffic(self):
        states = {"seen": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 60,
                           "probed_at": iso(self.NOW - 60), "source": "usage",
                           "latency_ms": 10}}
        s = MON.build_status("gw", ["seen"], states, self.NOW, 3600, 21600, [],
                             passive={"models": 1}, usage_interval=86400)
        self.assertEqual(s["summary"]["passive_alive"], 1)
        self.assertEqual(s["models"][0]["evidence"], "usage")
        self.assertEqual(s["usage"], {"models": 1})
        self.assertEqual(s["intervals_s"]["usage"], 86400)
        self.assertIn("proven by real traffic", MON.render_status_md(s))

    def test_passive_evidence_survives_a_restart(self):
        # The offset says where the log was left, not what the rows before it
        # proved. Measured on the local gateway: one restart dropped
        # traffic-proven states from 293 to 12, so those models went back to
        # unknown and were probed again — spending exactly the quota this path
        # exists to save.
        self.write_log(self.entry("gw/model-seen"))
        first = self.make_monitor()
        with mock.patch.object(M, "discover_models", return_value=["gw/model-seen"]), \
             mock.patch.object(M, "probe_model") as p:
            first.run_once(self.NOW)
        p.assert_not_called()               # traffic already proved it

        log_before = os.path.getsize(self.log)
        second = self.make_monitor()        # a fresh process on the same files
        self.assertIn("gw/model-seen", second._usage)
        with mock.patch.object(M, "discover_models", return_value=["gw/model-seen"]), \
             mock.patch.object(M, "probe_model") as p2:
            n = second.run_once(self.NOW)
        self.assertEqual(n, 0)              # still nothing to probe
        p2.assert_not_called()
        self.assertEqual(os.path.getsize(self.log), log_before)

    def test_restored_evidence_is_written_back_and_keeps_counts(self):
        self.write_log(self.entry("gw/model-seen"))
        # discover_models must be patched too: the real call would hit
        # http://gw/v1, and an empty catalogue would drop the model from the
        # status no matter what the evidence says.
        with mock.patch.object(M, "discover_models", return_value=["gw/model-seen"]):
            self.make_monitor().run_once(self.NOW)
        with open(self.status, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["summary"]["passive_alive"], 1)
        ev = doc["usage"]["evidence"]["gw/model-seen"]
        self.assertEqual(ev["state"], MON.STATE_ALIVE)
        self.assertEqual(ev["source"], "usage")
        # A second write from the restored state must not lose it.
        again = self.make_monitor()
        with mock.patch.object(M, "discover_models", return_value=["gw/model-seen"]):
            again.run_once(self.NOW)
        with open(self.status, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["summary"]["passive_alive"], 1)

    def test_stale_restored_evidence_is_dropped(self):
        self.write_status_doc({"usage": {"offset": 0, "evidence": {
            "gw/old": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 90000,
                       "probed_at": iso(self.NOW - 90000)}}}})
        self.write_log()                     # empty log: nothing re-reads it
        self.assertEqual(self.make_monitor()._usage, {})

    def test_malformed_restored_evidence_is_ignored(self):
        self.write_status_doc({"usage": {"offset": 0, "evidence": {
            "gw/no-ts": {"state": MON.STATE_ALIVE},
            "gw/bad-state": {"state": "weird", "probed_ts": self.NOW - 60},
            "gw/not-dict": "nope",
            "": {"state": MON.STATE_ALIVE, "probed_ts": self.NOW - 60},
            "gw/ok": {"state": MON.STATE_DOWN, "status": 429,
                      "probed_ts": self.NOW - 60, "probed_at": iso(self.NOW - 60)}}}})
        self.write_log()
        mon = self.make_monitor()
        self.assertEqual(set(mon._usage), {"gw/ok"})
        self.assertEqual(mon._usage["gw/ok"]["state"], MON.STATE_DOWN)

    def test_prune_drops_evidence_past_max_age(self):
        self.write_log(self.entry("gw/fresh"))
        mon = self.make_monitor()
        mon._usage["gw/stale"] = {"state": MON.STATE_ALIVE,
                                  "probed_ts": self.NOW - 200000,
                                  "probed_at": iso(self.NOW - 200000), "source": "usage"}
        with mock.patch.object(M, "discover_models", return_value=["gw/fresh"]):
            mon.run_once(self.NOW)
        self.assertNotIn("gw/stale", mon._usage)
        self.assertIn("gw/fresh", mon._usage)


class ConcurrencyTest(unittest.TestCase):
    """--concurrency: one wave for a whole batch, 429s re-checked serially."""

    NOW = 1_700_000_000.0

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "config.json")
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        self.data = os.path.join(self.tmp, "history.json")
        self.status = os.path.join(self.tmp, "status.json")

    def make_monitor(self, **kw):
        ctx = M.Context(self.cfg, self.data)
        kw.setdefault("now_fn", lambda: self.NOW)
        kw.setdefault("sleep_fn", lambda s: None)
        return MON.Monitor(ctx, ctx.endpoints[0], self.status, **kw)

    def seed(self, rows):
        st = M.Store(self.data)
        st.append(rows)

    def _due(self, models):
        return [probe_row(m, True, probed_at=iso(self.NOW - 7200)) for m in models]

    def test_concurrency_probes_a_whole_batch_in_one_wave(self):
        models = ["a", "b", "c", "d"]
        self.seed(self._due(models))
        mon = self.make_monitor(concurrency=4, batch=4)
        calls = []

        def fake(ep, model, check_stream=True):
            calls.append(model)
            return probe_row(model, True, probed_at=iso(self.NOW), latency=50.0)

        with mock.patch.object(M, "discover_models", return_value=models), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            n = mon.run_once(self.NOW)
        self.assertEqual(n, 4)
        self.assertEqual(sorted(calls), models)
        with open(self.status, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["summary"]["alive"], 4)

    def test_self_induced_429_is_rechecked_and_the_limit_backs_off(self):
        models = ["a", "b", "c", "d"]
        self.seed(self._due(models))
        mon = self.make_monitor(concurrency=4, batch=4)
        seen = {"a": 0}

        def fake(ep, model, check_stream=True):
            if model == "a":
                seen["a"] += 1
                if seen["a"] == 1:
                    return probe_row(model, False, 429, probed_at=iso(self.NOW))
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=models), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        # 429 under concurrency, then OK when probed alone -> it was ours.
        self.assertEqual(seen["a"], 2)
        rows_a = [r for r in mon.ctx.store.rows if r["model"] == "a"]
        self.assertTrue(rows_a[-1]["ok"])
        self.assertEqual(sum(1 for r in rows_a if r.get("status") == 429), 0)
        self.assertEqual(mon.transitions, [])      # no bogus alive -> down
        self.assertEqual(mon._limit, 2)            # AIMD: 4 -> 2

    def test_a_429_that_survives_the_serial_recheck_is_believed(self):
        models = ["a", "b"]
        self.seed(self._due(models))
        mon = self.make_monitor(concurrency=2, batch=2)

        def fake(ep, model, check_stream=True):
            if model == "a":
                return probe_row(model, False, 429, probed_at=iso(self.NOW))
            return probe_row(model, True, probed_at=iso(self.NOW))

        with mock.patch.object(M, "discover_models", return_value=models), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        self.assertEqual(mon._limit, 2)            # genuine quota, no backoff
        self.assertEqual([(t["model"], t["to"]) for t in mon.transitions],
                         [("a", "down")])

    def test_loop_sleeps_only_when_a_pass_probed_nothing(self):
        # Work-conserving: no tick sleep after a pass that did work.
        ctx = M.Context(self.cfg, self.data)
        sleeps = []
        mon = MON.Monitor(ctx, ctx.endpoints[0], self.status,
                          now_fn=lambda: self.NOW, sleep_fn=lambda s: sleeps.append(s))
        with mock.patch.object(mon, "run_once", side_effect=[2, 0, 1]):
            mon.loop(max_iterations=3)
        self.assertEqual(sleeps, [mon.tick])


class AdaptiveTimeoutTest(unittest.TestCase):
    NOW = 1_700_000_000.0

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "config.json")
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump({"endpoints": [{"name": "gw", "base_url": "http://gw/v1"}]}, fh)
        self.data = os.path.join(self.tmp, "history.json")
        self.status = os.path.join(self.tmp, "status.json")

    def make_monitor(self, **kw):
        ctx = M.Context(self.cfg, self.data)
        return MON.Monitor(ctx, ctx.endpoints[0], self.status,
                           now_fn=lambda: self.NOW, sleep_fn=lambda s: None, **kw)

    def seed(self, rows):
        st = M.Store(self.data)
        st.append(rows)

    def test_helper_uses_fast_floor_slow_cap_and_default(self):
        self.assertEqual(MON.adaptive_timeout([]), MON.ADAPTIVE_TIMEOUT_DEFAULT)
        fast = [probe_row("a", True, latency=500.0) for _ in range(5)]
        self.assertEqual(MON.adaptive_timeout(fast), MON.ADAPTIVE_TIMEOUT_FLOOR)
        slow = [probe_row("a", True, latency=45000.0)]
        self.assertEqual(MON.adaptive_timeout(slow), M.PROBE_TIMEOUT)
        mixed = [probe_row("a", True, latency=1000.0) for _ in range(9)]
        mixed.append(probe_row("a", True, latency=10000.0))
        self.assertEqual(MON.adaptive_timeout(mixed), 30.0)

    def test_adaptive_timeout_is_passed_per_model_only_when_opted_in(self):
        seen = {}
        # a: five fast successes -> floor 15 s; b: no history -> default 30 s
        self.seed([probe_row("a", True, latency=500.0, probed_at=iso(self.NOW - 7200))
                   for _ in range(5)])
        mon = self.make_monitor(adaptive_timeout=True)

        def fake(ep, model, check_stream=True, timeout=None):
            seen[model] = timeout
            return probe_row(model, True, probed_at=iso(self.NOW), latency=50.0)

        with mock.patch.object(M, "discover_models", return_value=["a", "b"]), \
             mock.patch.object(M, "probe_model", side_effect=fake):
            mon.run_once(self.NOW)
        self.assertEqual(seen["a"], 15.0)
        self.assertEqual(seen["b"], MON.ADAPTIVE_TIMEOUT_DEFAULT)

        # default (off): no timeout keyword reaches probe_model at all
        self.data = os.path.join(self.tmp, "history2.json")
        calls = []
        mon2 = self.make_monitor()

        def fake2(ep, model, check_stream=True):
            calls.append(model)
            return probe_row(model, True, probed_at=iso(self.NOW), latency=50.0)

        with mock.patch.object(M, "discover_models", return_value=["a", "b"]), \
             mock.patch.object(M, "probe_model", side_effect=fake2):
            mon2.run_once(self.NOW)
        self.assertEqual(sorted(calls), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
