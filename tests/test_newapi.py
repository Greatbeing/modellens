"""modellens-newapi turns New API's admin API into a model-level health audit.

The gap: New API's own 渠道健康 tests ONE test model per channel. These tests
pin the client, the aggregation, and the report for the per-model equivalent.
"""
import json
import os
import sys
import tempfile
import threading
import time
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

    def test_optional_legacy_user_header(self):
        self.assertEqual(NA.NewAPIClient("http://x", "tok", user_id=7)._headers()["New-Api-User"], "7")
        self.assertNotIn("New-Api-User", NA.NewAPIClient("http://x", "tok")._headers())
        self.assertNotIn("New-Api-User", self.client._headers())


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
        # Exercise the write/rollback machinery with two verified removals.
        self.srv.results[(1, 'm2')] = (False, 'model not found', 0.1)
        channels = self.client.list_channels()
        pairs = NA.probe_pairs(self.client, channels, passes=1)
        audit = NA.build_audit(self.srv.url, channels, pairs)
        self.backup_path = os.path.join(self.tmp, 'test.backup.json')
        return NA.confirmed_prune(audit, self._previous(audit))

    def _previous(self, audit):
        return dict(audit, generated_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time()-7200)))

    def test_unconfirmed_never_writes(self):
        with self.assertRaises(ValueError):
            NA.apply_prune(self.client, {'channels': []}, dry_run=False)
        self.assertEqual(NA.main(['--base-url', self.srv.url, '--apply-prune']), 2)
        self.assertEqual(self.srv.calls, [])
        self.assertEqual(self.srv.updates, [])

    def test_explicit_removal_accepts_real_newapi_wrapper_formats(self):
        for result in (
            {"ok": False, "error_code": "bad_response_status_code",
             "message": "bad response status code 404, message: The model `x` does not exist or you do not have access to it., body: {}"},
            {"ok": False, "error_code": "model_not_found",
             "message": "bad response status code 404, message: The model `x` does not exist..., body: {}"},
            {"ok": False, "error_code": "model_not_found", "message": ""},
            {"ok": False, "error_code": "model_not_found", "message": "upstream error"},
            {"ok": False, "error_code": None,
             "message": "bad response status code 410, message: model removed, body: {}"},
        ):
            self.assertTrue(NA.explicit_removal(result), result)
        for result in (
            {"ok": False, "error_code": "bad_response_status_code",
             "message": "bad response status code 404, message: upstream route not found, body: {}"},
            {"ok": False, "error_code": "bad_response_status_code",
             "message": "bad response status code 429, message: The model `x` does not exist, body: {}"},
            {"ok": False, "error_code": "model_not_found",
             "message": "bad response status code 429, message: rate limit, body: {}"},
            {"ok": True, "error_code": "model_not_found", "message": "model not found"},
            {"ok": False, "error_code": True, "message": "model not found"},
        ):
            self.assertFalse(NA.explicit_removal(result), result)

    def test_ambiguous_failures_are_review_only(self):
        for message in ('HTTP 404', 'HTTP 429', 'timeout', '502', 'not authorized', 'quota', 'model not found 429'):
            self.assertFalse(NA.explicit_removal({'message': message}))
        audit = NA.build_audit(self.srv.url, [], [])
        for prior in (audit, dict(self._previous(audit), base_url='other')):
            with self.assertRaises(ValueError):
                NA.confirmed_prune(audit, prior)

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
        report = NA.apply_prune(self.client, prune, dry_run=False, backup_path=self.backup_path)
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
        self.assertNotIn(9, [p['channel_id'] for p in prune['channels']])
        # Independently test the final guard if a previously healthy peer disappeared.
        prune['channels'].append(dict(channel_id=9, name='deadend', remove_models=['bad1', 'bad2']))
        report = NA.apply_prune(self.client, prune, dry_run=False, backup_path=self.backup_path)
        plan = [p for p in report["channels"] if p["channel_id"] == 9][0]
        self.assertEqual(plan["status"], "skip")
        self.assertEqual({c["id"]: c["models"] for c in self.srv.channels}[9], "bad1,bad2")
        report2 = NA.apply_prune(self.client, prune, dry_run=False, allow_empty=True,
                                 backup_path=self.backup_path + '.second')
        plan2 = [p for p in report2["channels"] if p["channel_id"] == 9][0]
        self.assertEqual(plan2["status"], "applied")
        self.assertEqual({c["id"]: c["models"] for c in self.srv.channels}[9], "")

    def test_skips_when_models_changed_since_audit(self):
        prune = self._prune()
        # after the audit, the channel's list changed (model already removed)
        self.srv.channels[0]["models"] = "m1"
        report = NA.apply_prune(self.client, prune, dry_run=False, backup_path=self.backup_path)
        plan = [p for p in report["channels"] if p["channel_id"] == 1][0]
        self.assertEqual(plan["status"], "skip")
        self.assertIn("changed", plan["reason"])

    def test_cli_apply_and_restore(self):
        js = os.path.join(self.tmp, "r.json")
        prior = os.path.join(self.tmp, 'prior.json')
        channels = self.client.list_channels()
        audit = NA.build_audit(self.srv.url, channels, NA.probe_pairs(self.client, channels))
        with open(prior, 'w', encoding='utf-8') as f:
            json.dump(self._previous(audit), f)
        rc = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                      "--json", js, "--out", os.path.join(self.tmp, "r.md"),
                      "--apply-prune", "--confirm-audit", prior])
        self.assertEqual(rc, 0)
        self.assertEqual(self.srv.updates, [(2, "m1")])  # 429 stays listed
        backup_path = os.path.join(self.tmp, "r.backup.json")
        self.assertTrue(os.path.exists(backup_path))
        apply_doc = self._read_json(os.path.join(self.tmp, "r.apply.json"))
        self.assertEqual(apply_doc["applied"], 1)
        rc2 = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                       "--restore", backup_path])
        self.assertEqual(rc2, 0)
        by_id = {c["id"]: c for c in self.srv.channels}
        self.assertEqual(by_id[1]["models"], "m1,m2")
        self.assertEqual(by_id[2]["models"], "m1,m3")

    def test_confirmation_window_and_gateway_are_enforced(self):
        channels = self.client.list_channels()
        audit = NA.build_audit(self.srv.url, channels, NA.probe_pairs(self.client, channels))
        now = time.time()
        def prior(hours):
            return dict(audit, generated_at=time.strftime(
                '%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - hours * 3600)))
        for bad in (audit, prior(0.5), prior(8 * 24), prior(-2),
                    dict(prior(2), generated_at='not-a-time'),
                    dict(prior(2), schema='modellens/other@1'),
                    dict(prior(2), base_url='http://other')):
            with self.assertRaises(ValueError, msg=bad.get('generated_at')):
                NA.confirmed_prune(audit, bad)
        ok = NA.confirmed_prune(audit, prior(2))
        self.assertTrue(ok['confirmed'])
        self.assertEqual(ok['base_url'], self.srv.url)

    def test_confirmed_plan_omits_rate_limited_and_only_accepts_explicit_removals(self):
        self.srv.results[(1, 'm2')] = (False, 'model not found', 0.1)  # explicit
        self.srv.results[(2, 'm3')] = (False, 'HTTP 429 rate limit', 0.1)  # ambiguous
        channels = self.client.list_channels()
        audit = NA.build_audit(self.srv.url, channels, NA.probe_pairs(self.client, channels))
        plan = NA.confirmed_prune(audit, self._previous(audit))
        by = {c['channel_id']: c['remove_models'] for c in plan['channels']}
        # m2's explicit "model not found" is removable; the 429 on m3 is not.
        self.assertEqual(by, {1: ['m2']})
        # A generic 404 is not an explicit removal marker: it stays for review.
        self.srv.results[(1, 'm2')] = (False, 'HTTP 404 upstream proxy error', 0.1)
        self.srv.results[(2, 'm3')] = (False, 'model not found 404', 0.1)
        generic = NA.build_audit(self.srv.url, channels, NA.probe_pairs(self.client, channels))
        plan2 = NA.confirmed_prune(generic, self._previous(generic))
        self.assertEqual({c['channel_id']: c['remove_models'] for c in plan2['channels']},
                         {2: ['m3']})

    def test_apply_refuses_unconfirmed_or_unbacked_plan(self):
        prune = self._prune()
        with self.assertRaises(ValueError):
            NA.apply_prune(self.client, prune, dry_run=False, backup_path='')
        with self.assertRaises(ValueError):
            NA.apply_prune(self.client, dict(prune, base_url='http://other'),
                           dry_run=False, backup_path=os.path.join(self.tmp, 'b.json'))
        with self.assertRaises(ValueError):
            NA.apply_prune(self.client, {'channels': prune['channels']},
                           dry_run=False, backup_path=os.path.join(self.tmp, 'b.json'))
        self.assertEqual(self.srv.updates, [])

    def test_model_added_after_audit_is_preserved(self):
        prune = self._prune()
        self.srv.channels[0]['models'] = 'm1,m2,m9'
        report = NA.apply_prune(self.client, prune, dry_run=False,
                                backup_path=self.backup_path)
        self.assertEqual(report['applied'], 2)
        by_id = {c['id']: c for c in self.srv.channels}
        self.assertEqual(by_id[1]['models'], 'm1,m9')
        with open(self.backup_path, encoding='utf-8') as fh:
            backup = json.load(fh)
        self.assertEqual(backup['channels'][0]['before'], ['m1', 'm2', 'm9'])

    def test_restore_refuses_foreign_gateway_or_drifted_channel(self):
        prune = self._prune()
        NA.apply_prune(self.client, prune, dry_run=False, backup_path=self.backup_path)
        with open(self.backup_path, encoding='utf-8') as fh:
            backup = json.load(fh)
        foreign = dict(backup, base_url='http://other')
        self.srv.updates.clear()
        with self.assertRaises(NA.NewAPIError):
            NA.restore_prune(self.client, foreign)
        self.assertEqual(self.srv.updates, [])
        legacy = {k: v for k, v in backup.items() if k != 'base_url'}
        with self.assertRaises(NA.NewAPIError):
            NA.restore_prune(self.client, legacy)
        legacy_entry = dict(backup, channels=[{k: v for k, v in backup['channels'][0].items()
                                                if k != 'after'}])
        with self.assertRaises(NA.NewAPIError):
            NA.restore_prune(self.client, legacy_entry)
        self.assertEqual(self.srv.updates, [])
        self.srv.channels[0]['models'] = 'm1,m2,m7'   # drifted away from before/after
        report = NA.restore_prune(self.client, backup)
        self.assertEqual(report['restored'], 1)      # channel 2 still matches 'after'
        self.assertEqual(report['failed'], 1)
        self.assertIn('changed since prune', report['channels'][0]['reason'])
        self.assertEqual({c['id']: c['models'] for c in self.srv.channels}[1], 'm1,m2,m7')

    def _read_json(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)


class MainGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.srv = FakeNewAPI(
            [ch(1, "alpha", ["m1", "m2"]), ch(2, "beta", ["m1", "m3"])],
            {(1, "m1"): (True, "", 0.1), (1, "m2"): (False, "model not found 404", 0.2),
             (2, "m1"): (True, "", 0.3), (2, "m3"): (False, "HTTP 429 rate limit", 0.1)})

    def tearDown(self):
        self.srv.stop()

    def paths(self):
        return ["--base-url", self.srv.url, "--token", "test-token",
                "--json", os.path.join(self.tmp, "r.json"),
                "--out", os.path.join(self.tmp, "r.md")]

    def write(self, name, doc):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        return path

    def test_confirm_audit_path_collision_or_missing_returns_2(self):
        js = os.path.join(self.tmp, "r.json")
        rc = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                      "--json", js, "--out", os.path.join(self.tmp, "r.md"),
                      "--apply-prune", "--confirm-audit", js])
        self.assertEqual(rc, 2)
        rc = NA.main(["--base-url", self.srv.url, "--token", "test-token",
                      "--json", js, "--out", os.path.join(self.tmp, "r.md"),
                      "--apply-prune", "--confirm-audit", os.path.join(self.tmp, "missing.json")])
        self.assertEqual(rc, 2)
        self.assertEqual(self.srv.calls, [])
        self.assertEqual(self.srv.updates, [])

    def test_bad_confirmation_content_returns_2_without_writes(self):
        prior = self.write("prior.json", {"schema": "modellens/newapi-audit@1"})
        rc = NA.main(self.paths() + ["--apply-prune", "--confirm-audit", prior])
        self.assertEqual(rc, 2)
        self.assertEqual(self.srv.updates, [])

    def test_restore_rejects_bad_schema_and_reports_foreign_backup(self):
        bogus = self.write("bogus.json", {"schema": "something-else"})
        self.assertEqual(NA.main(["--base-url", self.srv.url, "--restore", bogus]), 2)
        missing = os.path.join(self.tmp, "missing.json")
        self.assertEqual(NA.main(["--base-url", self.srv.url, "--restore", missing]), 2)
        foreign = self.write("foreign.json", {
            "schema": NA.BACKUP_SCHEMA, "base_url": "http://other",
            "channels": [{"channel_id": 1, "name": "alpha",
                          "before": ["m1", "m2"], "after": ["m1"]}]})
        self.assertEqual(NA.main(["--base-url", self.srv.url, "--restore", foreign]), 1)
        self.assertEqual(self.srv.updates, [])
        self.assertEqual(self.srv.calls, [])   # restore never probes


if __name__ == "__main__":
    unittest.main()
