"""modellens-newapi turns New API's admin API into a model-level health audit.

The gap: New API's own 渠道健康 tests ONE test model per channel. These tests
pin the client, the aggregation, and the report for the per-model equivalent.
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "integrations", "newapi"))

import modellens_newapi as NA  # noqa: E402


class FakeNewAPI:
    """A tiny stand-in for a New API admin API (channel list + channel test)."""

    def __init__(self, channels, results):
        self.channels = channels            # list of channel dicts
        self.results = results              # {(channel_id, model): (success, message, time)}
        self.calls = []
        self.updates = []                   # (channel_id, models) written via PUT
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                url = urlparse(self.path)
                qs = parse_qs(url.query)
                auth = self.headers.get("Authorization", "")
                if auth != "Bearer test-token":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"success":false,"message":"unauthorized"}')
                    return
                if url.path == "/api/channel/":
                    p = int(qs.get("p", ["1"])[0])
                    size = int(qs.get("page_size", ["100"])[0])
                    size = min(size, 2)          # force pages of 2 for the test
                    items = outer.channels[(p - 1) * size:p * size]
                    body = {"success": True,
                            "data": {"items": items, "total": len(outer.channels),
                                     "page": p, "page_size": size}}
                elif url.path.startswith("/api/channel/test/"):
                    cid = int(url.path.rsplit("/", 1)[1])
                    model = qs.get("model", [""])[0]
                    outer.calls.append((cid, model))
                    ok, message, t = outer.results.get((cid, model), (False, "unknown", 0.0))
                    body = {"success": ok, "message": message, "time": t}
                elif url.path.startswith("/api/channel/") and url.path not in ("/api/channel/", "/api/channel/test/"):
                    # GET /api/channel/{id}: one channel
                    try:
                        cid = int(url.path.rsplit("/", 1)[1])
                    except ValueError:
                        cid = None
                    found = next((c for c in outer.channels if c.get("id") == cid), None)
                    body = {"success": True, "data": found} if found else {"success": False, "message": "not found"}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_PUT(self):
                url = urlparse(self.path)
                auth = self.headers.get("Authorization", "")
                if auth != "Bearer test-token":
                    self.send_response(401)
                    self.end_headers()
                    return
                if url.path != "/api/channel/":
                    self.send_response(404)
                    self.end_headers()
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                except Exception:
                    payload = {}
                # New API rejects a body that carries status; and it must only
                # carry non-sensitive fields (id + models are what we send).
                if "status" in payload or set(payload) - {"id", "models"}:
                    raw = json.dumps({"success": False, "message": "Invalid parameters"}).encode()
                else:
                    target = next((c for c in outer.channels if c.get("id") == payload.get("id")), None)
                    if target is None:
                        raw = json.dumps({"success": False, "message": "not found"}).encode()
                    else:
                        target["models"] = payload.get("models", "")
                        outer.updates.append((payload.get("id"), payload.get("models")))
                        raw = json.dumps({"success": True, "message": "", "data": target}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def ch(cid, name, models, status=1):
    return {"id": cid, "name": name, "models": ",".join(models), "status": status,
            "group": "default", "priority": 0, "weight": 0}


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.srv = FakeNewAPI(
            [ch(1, "alpha", ["m1", "m2"]), ch(2, "beta", ["m1", "m3"]),
             ch(3, "disabled", ["m9"], status=2)],
            {(1, "m1"): (True, "", 0.1), (1, "m2"): (False, "HTTP 429 rate limit", 0.2),
             (2, "m1"): (True, "", 0.3), (2, "m3"): (False, "model not found 404", 0.1)})
        self.client = NA.NewAPIClient(self.srv.url, "test-token", timeout=5)

    def tearDown(self):
        self.srv.stop()

    def test_list_channels_paginates_through_all_pages(self):
        got = self.client.list_channels()
        self.assertEqual([c["id"] for c in got], [1, 2, 3])

    def test_test_channel_model_success_and_failure(self):
        ok = self.client.test_channel_model(1, "m1")
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["time"], 0.1)

        bad = self.client.test_channel_model(1, "m2")
        self.assertFalse(bad["ok"])
        self.assertIn("429", bad["message"])

    def test_wrong_token_raises(self):
        bad = NA.NewAPIClient(self.srv.url, "nope", timeout=5)
        with self.assertRaises(NA.NewAPIError):
            bad.list_channels()


class HelperTest(unittest.TestCase):
    def test_channel_models_splits_comma_string(self):
        self.assertEqual(NA.channel_models({"models": "a, b,,c "}), ["a", "b", "c"])
        self.assertEqual(NA.channel_models({"models": ["x", " y "]}), ["x", "y"])

    def test_channel_enabled(self):
        self.assertTrue(NA.channel_enabled({"status": 1}))
        self.assertFalse(NA.channel_enabled({"status": 2}))
        self.assertFalse(NA.channel_enabled({"status": 3}))

    def test_classify_failure_buckets(self):
        self.assertEqual(NA.classify_failure("HTTP 429 rate limit"), "HTTP 429")
        self.assertEqual(NA.classify_failure("request timed out"), "timeout")
        self.assertEqual(NA.classify_failure("model not found 404"), "HTTP 404")


class BuildAuditTest(unittest.TestCase):
    PAIRS = [
        {"channel_id": 1, "channel": "alpha", "model": "m1", "n": 1, "ok_count": 1,
         "time": 0.1, "message": "", "error_code": None},
        {"channel_id": 1, "channel": "alpha", "model": "m2", "n": 1, "ok_count": 0,
         "time": 0.2, "message": "HTTP 429 rate limit", "error_code": None},
        {"channel_id": 2, "channel": "beta", "model": "m1", "n": 1, "ok_count": 1,
         "time": 0.3, "message": "", "error_code": None},
        {"channel_id": 2, "channel": "beta", "model": "m3", "n": 1, "ok_count": 0,
         "time": 0.1, "message": "model not found 404", "error_code": None},
    ]
    CHANNELS = [ch(1, "alpha", ["m1", "m2"]), ch(2, "beta", ["m1", "m3"])]

    def audit(self):
        return NA.build_audit("http://localhost:3000", self.CHANNELS, self.PAIRS, "T")

    def test_summary_counts(self):
        s = self.audit()["summary"]
        self.assertEqual(s["channels"], 2)
        self.assertEqual(s["channels_enabled"], 2)
        self.assertEqual(s["pairs"], 4)
        self.assertEqual(s["alive"], 2)
        self.assertEqual(s["dead"], 2)
        self.assertEqual(s["models"], 3)             # m1, m2, m3
        self.assertEqual(s["models_dead_everywhere"], 2)  # m2, m3
        self.assertEqual(s["models_only_one_channel"], 0)  # m1 alive on 2; m2/m3 dead everywhere
        self.assertEqual(self.audit()["schema"], NA.AUDIT_SCHEMA)

    def test_only_one_channel_metric(self):
        # m1 alive on ch1 only (ch2 has it dead) -> counts as single-channel.
        pairs = [dict(p) for p in self.PAIRS]
        for p in pairs:
            if p["channel_id"] == 2 and p["model"] == "m1":
                p["ok_count"] = 0
        a = NA.build_audit("http://x", self.CHANNELS, pairs, "T")
        self.assertEqual(a["summary"]["models_only_one_channel"], 1)

    def test_pair_verdicts(self):
        p = {(x["channel_id"], x["model"]): x for x in self.audit()["pairs"]}
        self.assertEqual(p[(1, "m1")]["verdict"], "reliable")
        self.assertEqual(p[(1, "m2")]["verdict"], "down")
        self.assertIn("429", p[(1, "m2")]["message"])

    def test_channel_table_counts(self):
        cs = {c["id"]: c for c in self.audit()["channels"]}
        self.assertEqual(cs[1]["alive"], 1)
        self.assertEqual(cs[1]["dead"], 1)
        self.assertEqual(cs[1]["models"], 2)

    def test_models_dead_everywhere(self):
        de = [m["id"] for m in self.audit()["models"] if m["dead_everywhere"]]
        self.assertEqual(sorted(de), ["m2", "m3"])

    def test_render_report_contains_numbers_and_lists(self):
        md = NA.render_report(self.audit())
        self.assertIn("New API model-level health", md)
        self.assertIn("| **Alive** | **2** |", md)
        self.assertIn("`m2`", md)
        self.assertIn("Channels with dead models", md)

    def test_prune_candidates_lists_dead_models_by_channel(self):
        p = NA.prune_candidates(self.audit())
        self.assertEqual(p["schema"], NA.PRUNE_SCHEMA)
        by = {c["channel_id"]: c["remove_models"] for c in p["channels"]}
        self.assertEqual(by[1], ["m2"])
        self.assertEqual(by[2], ["m3"])


class MainTest(unittest.TestCase):
    def _read(self, path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def _json(self, path):
        return json.loads(self._read(path))

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.srv = FakeNewAPI(
            [ch(1, "alpha", ["m1", "m2"]), ch(2, "beta", ["m1", "m3"]),
             ch(3, "disabled", ["m9"], status=2)],
            {(1, "m1"): (True, "", 0.1), (1, "m2"): (False, "HTTP 429 rate limit", 0.2),
             (2, "m1"): (True, "", 0.3), (2, "m3"): (False, "model not found 404", 0.1)})

    def tearDown(self):
        self.srv.stop()

    def test_main_writes_report_json_and_prune(self):
        out = os.path.join(self.tmp, "r.md")
        js = os.path.join(self.tmp, "r.json")
        pr = os.path.join(self.tmp, "p.json")
        rc = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                      "--out", out, "--json", js, "--prune-out", pr])
        self.assertEqual(rc, 0)
        data = self._json(js)
        self.assertEqual(data["summary"]["pairs"], 4)
        self.assertEqual(data["summary"]["alive"], 2)
        self.assertIn("New API model-level health", self._read(out))
        # disabled channel was skipped (3 channels -> 2 enabled tested)
        self.assertEqual(data["summary"]["channels"], 2)
        self.assertEqual(len(self.srv.calls), 4)

    def test_channel_id_filter(self):
        js = os.path.join(self.tmp, "r.json")
        rc = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                      "--channel-id", "1", "--json", js,
                      "--out", os.path.join(self.tmp, "r.md")])
        self.assertEqual(rc, 0)
        d = self._json(js)
        self.assertEqual(d["summary"]["channels"], 1)
        self.assertEqual(d["summary"]["pairs"], 2)

    def test_contains_filter(self):
        js = os.path.join(self.tmp, "r2.json")
        rc = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                      "--contains", "m3", "--json", js,
                      "--out", os.path.join(self.tmp, "r2.md")])
        self.assertEqual(rc, 0)
        d = self._json(js)
        self.assertEqual(d["summary"]["pairs"], 1)

    def test_bad_token_returns_nonzero(self):
        rc = NA.main(["--base-url", self.srv.url, "--token", "bad",
                      "--json", os.path.join(self.tmp, "x.json"),
                      "--out", os.path.join(self.tmp, "x.md")])
        self.assertEqual(rc, 1)

    def test_no_base_url_returns_2(self):
        self.assertEqual(NA.main(["--token", "x"]), 2)


class ApplyPruneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.srv = FakeNewAPI(
            [ch(1, "alpha", ["m1", "m2"]), ch(2, "beta", ["m1", "m3"])],
            {(1, "m1"): (True, "", 0.1), (1, "m2"): (False, "HTTP 429 rate limit", 0.2),
             (2, "m1"): (True, "", 0.3), (2, "m3"): (False, "model not found 404", 0.1)})
        self.client = NA.NewAPIClient(self.srv.url, "test-token", timeout=5)

    def tearDown(self):
        self.srv.stop()

    def _prune(self):
        channels = self.client.list_channels()
        pairs = NA.probe_pairs(self.client, channels, passes=1)
        audit = NA.build_audit(self.srv.url, channels, pairs)
        return NA.prune_candidates(audit)

    def test_dry_run_writes_nothing(self):
        prune = self._prune()
        before = [c["models"] for c in self.srv.channels]
        report = NA.apply_prune(self.client, prune, dry_run=True)
        self.assertEqual(self.srv.updates, [])
        self.assertEqual([c["models"] for c in self.srv.channels], before)
        self.assertTrue(report["dry_run"])
        planned = [p for p in report["channels"] if p["status"] == "planned"]
        self.assertEqual(len(planned), 2)
        self.assertEqual(planned[0]["after"], ["m1"])

    def test_apply_removes_dead_models_and_writes_backup(self):
        prune = self._prune()
        backup_path = os.path.join(self.tmp, "backup.json")
        report = NA.apply_prune(self.client, prune, dry_run=False, backup_path=backup_path)
        self.assertEqual(report.get("applied"), 2)
        self.assertEqual(report.get("failed"), 0)
        by_id = {c["id"]: c for c in self.srv.channels}
        self.assertEqual(by_id[1]["models"], "m1")
        self.assertEqual(by_id[2]["models"], "m1")
        self.assertEqual(self.srv.updates, [(1, "m1"), (2, "m1")])
        with open(backup_path, encoding="utf-8") as fh:
            backup = json.load(fh)
        self.assertEqual(backup["schema"], NA.BACKUP_SCHEMA)
        self.assertEqual(backup["channels"][0]["before"], ["m1", "m2"])

    def test_payload_only_sends_id_and_models(self):
        # The fake server rejects any extra field; apply succeeding proves the
        # minimal body is what goes over the wire.
        prune = self._prune()
        report = NA.apply_prune(self.client, prune, dry_run=False)
        self.assertEqual(report.get("applied"), 2)

    def test_restore_puts_lists_back(self):
        prune = self._prune()
        backup_path = os.path.join(self.tmp, "backup.json")
        NA.apply_prune(self.client, prune, dry_run=False, backup_path=backup_path)
        with open(backup_path, encoding="utf-8") as fh:
            backup = json.load(fh)
        report = NA.restore_prune(self.client, backup)
        self.assertEqual(report["restored"], 2)
        self.assertEqual(report["failed"], 0)
        by_id = {c["id"]: c for c in self.srv.channels}
        self.assertEqual(by_id[1]["models"], "m1,m2")
        self.assertEqual(by_id[2]["models"], "m1,m3")

    def test_skips_channel_that_would_become_empty_unless_allowed(self):
        self.srv.channels.append(ch(9, "deadend", ["bad1", "bad2"]))
        self.srv.results[(9, "bad1")] = (False, "HTTP 404", 0.1)
        self.srv.results[(9, "bad2")] = (False, "HTTP 404", 0.1)
        prune = self._prune()
        report = NA.apply_prune(self.client, prune, dry_run=False)
        plan = [p for p in report["channels"] if p["channel_id"] == 9][0]
        self.assertEqual(plan["status"], "skip")
        self.assertEqual({c["id"]: c["models"] for c in self.srv.channels}[9], "bad1,bad2")
        report2 = NA.apply_prune(self.client, prune, dry_run=False, allow_empty=True)
        plan2 = [p for p in report2["channels"] if p["channel_id"] == 9][0]
        self.assertEqual(plan2["status"], "applied")
        self.assertEqual({c["id"]: c["models"] for c in self.srv.channels}[9], "")

    def test_skips_when_models_changed_since_audit(self):
        prune = self._prune()
        # after the audit, the channel's list changed (model already removed)
        self.srv.channels[0]["models"] = "m1"
        report = NA.apply_prune(self.client, prune, dry_run=False)
        plan = [p for p in report["channels"] if p["channel_id"] == 1][0]
        self.assertEqual(plan["status"], "skip")
        self.assertIn("changed", plan["reason"])

    def test_cli_apply_and_restore(self):
        js = os.path.join(self.tmp, "r.json")
        rc = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                      "--json", js, "--out", os.path.join(self.tmp, "r.md"),
                      "--apply-prune"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.srv.updates, [(1, "m1"), (2, "m1")])
        backup_path = os.path.join(self.tmp, "r.backup.json")
        self.assertTrue(os.path.exists(backup_path))
        apply_doc = self._read_json(os.path.join(self.tmp, "r.apply.json"))
        self.assertEqual(apply_doc["applied"], 2)
        rc2 = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                       "--restore", backup_path])
        self.assertEqual(rc2, 0)
        by_id = {c["id"]: c for c in self.srv.channels}
        self.assertEqual(by_id[1]["models"], "m1,m2")

    def _read_json(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)


if __name__ == "__main__":
    unittest.main()
