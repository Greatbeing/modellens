"""Offline evidence checks: verify / explain / diff / demo.

No network, no gateway and no credentials: every fixture is a local JSON
document, and timestamps are pinned except where the CLI itself computes now.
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

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import modellens as M  # noqa: E402
import modellens_checks as C  # noqa: E402

NOW = M._parse_ts("2026-12-22T12:00:00Z")


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def model(mid="gw/m", probes=2, ok=2, verdict="reliable", **extra):
    row = {"id": mid, "probes": probes, "ok": ok, "verdict": verdict}
    row.update(extra)
    return row


def snapshot(*models, gateway="gw", generated_at="2026-12-22T12:00:00Z", **extra):
    doc = {"schema": M.AUDIT_JSON_SCHEMA, "gateway": gateway,
           "generated_at": generated_at, "models": list(models)}
    doc.update(extra)
    return doc


def check(tested=2, passed=2, last=True, at="2026-12-22T11:59:00Z"):
    return {"tested": tested, "passed": passed, "last": last, "at": at}


def clean_model(mid="gw/m", **extra):
    checks = {name: check() for name in M.CHECKS}
    return model(mid, checks=checks, **extra)


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.n = 0

    def load(self, doc):
        self.n += 1
        path = os.path.join(self.tmp.name, f"snap{self.n}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        return C.load(path)

    def test_accepts_a_valid_snapshot(self):
        doc = snapshot(clean_model())
        self.assertEqual(self.load(doc), doc)

    def test_rejects_wrong_schema_empty_models_bad_time_and_error_docs(self):
        good = snapshot(clean_model())
        bad_docs = [
            None, [], {}, dict(good, schema="modellens/other@1"),
            dict(good, models=[]), dict(good, generated_at="not-a-time"),
            dict(good, generated_at=123), dict(good, gateway=""),
            dict(good, error="discovery failed"), dict(good, error={"x": 1}),
        ]
        for doc in bad_docs:
            with self.assertRaises(ValueError, msg=repr(doc)):
                self.load(doc)

    def test_rejects_bad_model_entries_counts_and_duplicate_ids(self):
        good = snapshot(clean_model())
        cases = [
            [1], [{"id": ""}], [{"id": 3}], [{"id": "a", "probes": 1, "ok": 2}],
            [{"id": "a", "probes": 0, "ok": 0}], [{"id": "a", "probes": True, "ok": 1}],
            [{"id": "a", "probes": 2, "ok": -1}], [{"id": "a", "probes": "2", "ok": 1}],
            [model("a"), model("a")],
        ]
        for models in cases:
            doc = dict(good, models=models)
            with self.assertRaises(ValueError, msg=repr(models)):
                self.load(doc)


class EvidenceTest(unittest.TestCase):
    def test_new_checks_use_the_last_result_and_reported_time(self):
        m = model(probes=4, checks={"stream": check(4, 3, False, "2026-12-22T11:00:00Z")})
        e = C.evidence(m, "stream", "2026-12-22T12:00:00Z")
        self.assertEqual(e, {"tested": 4, "passed": 3, "last": False,
                             "at": "2026-12-22T11:00:00Z", "basis": "last"})
        m = model(probes=4, checks={"stream": check(4, 4, True, None)})
        e = C.evidence(m, "stream", "2026-12-22T12:00:00Z")
        self.assertEqual((e["last"], e["at"], e["basis"]), (True, None, "last"))

    def test_legacy_audits_fall_back_to_any_pass(self):
        m = model(ok=1, probes=2, stream_ok=True, tools_ok=None, json_ok=False)
        e = C.evidence(m, "chat", "2026-12-22T12:00:00Z")
        self.assertEqual(e, {"tested": 2, "passed": 1, "last": None,
                             "at": "2026-12-22T12:00:00Z", "basis": "any"})
        e = C.evidence(m, "stream", "2026-12-22T12:00:00Z")
        self.assertEqual((e["tested"], e["passed"], e["any"], e["basis"]),
                         (None, None, True, "any"))
        e = C.evidence(m, "tools", "2026-12-22T12:00:00Z")
        self.assertEqual((e["any"], e["basis"]), (None, "any"))
        e = C.evidence(m, "json", "2026-12-22T12:00:00Z")
        self.assertEqual(e["any"], False)

    def test_malformed_checks_are_rejected_not_ignored(self):
        cases = [
            {"checks": "nope"}, {"checks": []},
            {"checks": {"stream": None}}, {"checks": {"stream": []}},
            {"checks": {"stream": {"tested": 1}}},
            {"checks": {"stream": check(True, 1, True)}},
            {"checks": {"stream": check(1, 2, True)}},
            {"checks": {"stream": check(4, 4, True)}},          # tested > probes
            {"checks": {"stream": check(2, 0, True)}},          # last pass, none passed
            {"checks": {"stream": check(2, 2, False)}},         # last fail, all passed
            {"checks": {"stream": check(2, 1, None)}},
            {"checks": {"stream": check(0, 0, None, "x") | {"last": False}}},
            {"checks": {"stream": check(1, 1, True, 7)}},
            {"stream_ok": "yes"}, {"stream_ok": 1},
        ]
        for extra in cases:
            with self.assertRaises(ValueError, msg=repr(extra)):
                C.evidence(model(**extra), "stream", "2026-12-22T12:00:00Z")

    def test_missing_checks_or_none_checks_are_treated_as_legacy(self):
        for m in (model(), model(checks=None)):
            e = C.evidence(m, "stream", "2026-12-22T12:00:00Z")
            self.assertEqual((e["any"], e["basis"]), (None, "any"))

    def test_zero_tested_requires_null_last(self):
        e = C.evidence(model(checks={"stream": check(0, 0, None, None)}),
                       "stream", "2026-12-22T12:00:00Z")
        self.assertEqual((e["tested"], e["passed"], e["last"]), (0, 0, None))


class InspectTest(unittest.TestCase):
    def inspect(self, *models, required=("chat",), minimum=1, max_age=None,
                now=NOW, generated_at="2026-12-22T12:00:00Z"):
        doc = snapshot(*models, generated_at=generated_at)
        return C.inspect(doc, required, minimum, max_age, now)

    def test_validates_requirements_minimum_and_age(self):
        doc = snapshot(clean_model())
        for bad in ("stream", ["stream", 1], ["bogus"], ["stream", "bogus"], None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                C.inspect(doc, bad, 1, None, NOW)
        for bad in (0, -1, True, False, 1.0, "2", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                C.inspect(doc, ["chat"], bad, None, NOW)
        for bad in (True, False, "2", float("nan"), float("inf"), -0.1):
            with self.assertRaises((ValueError, TypeError), msg=repr(bad)):
                C.inspect(doc, ["chat"], 1, bad, NOW)

    def test_required_names_are_deduplicated_and_ordered(self):
        report = self.inspect(clean_model(), required=("stream", "chat", "stream"))
        self.assertEqual(report["required"], ["stream", "chat"])
        self.assertEqual(report["schema"], "modellens/verify@1")
        self.assertTrue(report["models"][0]["eligible"])

    def test_new_checks_pass_fail_thin_unknown_stale(self):
        rows = [
            model("g/pass", checks={"chat": check()}, probes=3),
            model("g/last-fail", checks={"chat": check(2, 1, False)}),
            model("g/never", checks={"chat": check(0, 0, None, None)}, ok=1),
            model("g/undated-pass", checks={"chat": check(2, 2, True, None)}),
            model("g/future", checks={"chat": check(2, 2, True, "2026-12-22T12:01:00Z")}),
            model("g/bad-time-pass", checks={"chat": check(2, 2, True, "yesterday")}),
            model("g/stale", checks={"chat": check(2, 2, True, "2026-12-22T10:00:00Z")}),
        ]
        report = self.inspect(*rows, required=("chat",), max_age=1.0)
        got = {m["id"]: m for m in report["models"]}
        self.assertEqual(got["g/pass"]["states"]["chat"], "pass")
        self.assertTrue(got["g/pass"]["eligible"])
        self.assertEqual(got["g/last-fail"]["states"]["chat"], "fail")
        self.assertEqual(got["g/never"]["states"]["chat"], "unknown")
        self.assertEqual(got["g/undated-pass"]["states"]["chat"], "unknown")
        self.assertEqual(got["g/future"]["states"]["chat"], "unknown")
        self.assertEqual(got["g/bad-time-pass"]["states"]["chat"], "unknown")
        self.assertEqual(got["g/stale"]["states"]["chat"], "stale")
        for mid in ("g/last-fail", "g/never", "g/undated-pass", "g/future",
                    "g/bad-time-pass", "g/stale"):
            self.assertFalse(got[mid]["eligible"], mid)
        # Requiring a check the snapshot never recorded keeps everyone out.
        strict = self.inspect(*rows, required=("chat", "stream"))
        self.assertEqual(strict["summary"]["eligible"], 0)
        pass_row = next(m for m in strict["models"] if m["id"] == "g/pass")
        self.assertEqual(pass_row["reasons"], ["stream:unknown"])

    def test_pass_only_counts_when_required_checks_all_pass(self):
        rows = [
            model("g/ok", checks={"chat": check(), "stream": check()}),
            model("g/no-stream", checks={"chat": check(), "stream": check(2, 1, False)}),
            model("g/no-evidence", checks={"chat": check()}),
        ]
        report = self.inspect(*rows, required=("chat", "stream"))
        got = {m["id"]: m for m in report["models"]}
        self.assertTrue(got["g/ok"]["eligible"])
        self.assertEqual(got["g/no-stream"]["reasons"], ["stream:fail"])
        self.assertEqual(got["g/no-evidence"]["reasons"], ["stream:unknown"])
        self.assertEqual(report["summary"]["eligible"], 1)
        self.assertEqual(report["summary"]["reasons"],
                         {"stream:fail": 1, "stream:unknown": 1})

    def test_legacy_audits_pass_from_generated_at_and_never_claim_chronology(self):
        rows = [
            model("g/legacy-ok", ok=2, probes=2, stream_ok=True),
            model("g/legacy-fail", ok=2, probes=2, stream_ok=False),
            model("g/legacy-unknown", ok=2, probes=2, stream_ok=None),
        ]
        report = self.inspect(*rows, required=("chat", "stream"))
        got = {m["id"]: m for m in report["models"]}
        self.assertTrue(got["g/legacy-ok"]["eligible"])
        self.assertEqual(got["g/legacy-ok"]["evidence"]["stream"]["basis"], "any")
        self.assertIsNone(got["g/legacy-ok"]["evidence"]["stream"]["tested"])
        self.assertIsNone(got["g/legacy-ok"]["evidence"]["stream"]["last"])
        self.assertEqual(got["g/legacy-fail"]["states"]["stream"], "fail")
        self.assertEqual(got["g/legacy-unknown"]["states"]["stream"], "unknown")
        # Legacy `stream_ok=true` only proves at least one pass; with no sample
        # count, a minimum above 1 cannot be proven -> thin, not pass.
        strict = self.inspect(*rows, required=("chat", "stream"), minimum=2)
        thin = {m["id"]: m for m in strict["models"]}["g/legacy-ok"]
        self.assertEqual(thin["states"]["stream"], "thin")
        self.assertEqual(thin["reasons"], ["stream:thin"])

    def test_legacy_chat_uses_probe_counts_and_generated_at_freshness(self):
        doc = snapshot(model("g/old", ok=1, probes=2),
                       generated_at="2026-12-20T12:00:00Z")
        report = C.inspect(doc, ["chat"], minimum=1, max_age=24.0, now=NOW)
        row = report["models"][0]
        self.assertEqual(row["states"]["chat"], "stale")
        self.assertEqual(row["evidence"]["chat"]["at"], "2026-12-20T12:00:00Z")
        # Future-dated snapshot cannot prove current health.
        doc = snapshot(model("g/future", ok=2, probes=2),
                       generated_at="2026-12-22T12:00:01Z")
        row = C.inspect(doc, ["chat"], now=NOW)["models"][0]
        self.assertEqual(row["states"]["chat"], "unknown")

    def test_failure_older_than_max_age_is_stale(self):
        m = model(checks={"chat": check(1, 0, False, "2026-12-20T12:00:00Z")}, ok=0)
        row = self.inspect(m, required=("chat",), max_age=24.0)["models"][0]
        self.assertEqual(row["states"]["chat"], "stale")

    def test_non_chat_models_are_excluded_whatever_their_checks_say(self):
        m = model("g/video", verdict="non_chat", checks={"chat": check()})
        report = self.inspect(m)
        row = report["models"][0]
        self.assertFalse(row["eligible"])
        self.assertEqual(row["reasons"], ["non_chat"])
        self.assertEqual(set(row["states"].values()), {"unknown"})
        self.assertEqual(report["summary"]["eligible"], 0)

    def test_blocked_models_are_excluded_in_new_and_legacy_audits(self):
        new = model("g/blocked", probes=2, ok=0, verdict="blocked",
                    checks={"chat": check(0, 0, None, None)})
        legacy = model("g/old-blocked", probes=2, ok=0, verdict="blocked")
        for m in (new, legacy):
            report = self.inspect(m)
            row = report["models"][0]
            self.assertFalse(row["eligible"], m["id"])
            self.assertEqual(row["reasons"], ["blocked"], m["id"])
            self.assertEqual(set(row["states"].values()), {"unknown"}, m["id"])
            self.assertEqual(report["summary"]["eligible"], 0)

    def test_summary_counts_probes_answers_low_evidence_and_failures(self):
        rows = [
            clean_model("g/a", ok=2, probes=2),
            model("g/b", ok=1, probes=2, checks={"chat": check(2, 1, False)},
                  fail="HTTP 429 rate limit"),
            model("g/c", ok=0, probes=1, fail="HTTP 404"),
            model("g/d", ok=1, probes=5, checks={"chat": check(5, 1, False)}),
        ]
        report = self.inspect(*rows)
        s = report["summary"]
        self.assertEqual(s["sample"], 4)
        self.assertEqual(s["eligible"], 1)
        self.assertEqual(s["answered"], 3)
        self.assertEqual(s["low_evidence"], 3)  # probes < MIN_EVIDENCE (5)
        self.assertEqual(s["failures"], {"HTTP 404": 1})
        by = {m["id"]: m for m in report["models"]}
        self.assertEqual(by["g/a"]["failure"], None)
        self.assertIsNone(by["g/b"]["failure"])  # answered once -> not a failed model
        self.assertEqual(by["g/c"]["failure"], "HTTP 404")
        self.assertEqual(by["g/a"]["median_ms"], None)


class CompareTest(unittest.TestCase):
    def report(self, *models, required=("chat",), minimum=1, max_age=None,
               generated_at="2026-12-22T11:00:00Z"):
        doc = snapshot(*models, generated_at=generated_at)
        return C.inspect(doc, required, minimum, max_age, NOW)

    def test_detects_gained_lost_and_changed_eligibility(self):
        before = self.report(
            model("g/gains", ok=2, probes=2, checks={
                "chat": check(), "stream": check(2, 0, False)}),
            model("g/loses", ok=2, probes=2, checks={
                "chat": check(), "stream": check()}),
            model("g/changed", ok=2, probes=2, checks={
                "chat": check(), "stream": check()}),
            required=("chat", "stream"), generated_at="2026-12-22T11:00:00Z",
        )
        after = self.report(
            model("g/gains", ok=2, probes=2, checks={
                "chat": check(), "stream": check()}),
            model("g/loses", ok=2, probes=2, checks={
                "chat": check(), "stream": check(2, 0, False)}),
            model("g/changed", ok=2, probes=2, checks={
                "chat": check(), "stream": check(), "tools": check()}),
            required=("chat", "stream"), generated_at="2026-12-22T12:00:00Z",
        )
        diff = C.compare(before, after)
        self.assertEqual(diff["schema"], "modellens/diff@1")
        events = {c["id"]: c for c in diff["changes"]}
        self.assertEqual(events["g/gains"]["event"], "gained")
        self.assertEqual(events["g/gains"]["checks"], {"stream": ["fail", "pass"]})
        self.assertEqual(events["g/loses"]["event"], "lost")
        self.assertEqual(events["g/loses"]["checks"], {"stream": ["pass", "fail"]})
        self.assertEqual(events["g/changed"]["event"], "changed")
        self.assertEqual(events["g/changed"]["checks"], {"tools": ["unknown", "pass"]})
        self.assertEqual(diff["lost"], 1)
        self.assertEqual(diff["only_before"], [])
        self.assertEqual(diff["only_after"], [])
        self.assertFalse(diff["scope_changed"])

    def test_tracks_only_before_after_and_scope_change(self):
        before = self.report(clean_model("g/both"), clean_model("g/old-only"))
        after = self.report(clean_model("g/both"), clean_model("g/new-only"))
        after["scope"] = {"catalog_size": 5}
        diff = C.compare(before, after)
        self.assertEqual(diff["only_before"], ["g/old-only"])
        self.assertEqual(diff["only_after"], ["g/new-only"])
        self.assertEqual(diff["changes"], [])
        self.assertTrue(diff["scope_changed"])

    def test_rejects_wrong_gateway_time_order_or_mismatched_requirements(self):
        a = self.report(clean_model())  # generated_at 11:00
        b_later = dict(a, generated_at="2026-12-22T13:00:00Z")
        with self.assertRaises(ValueError):
            C.compare(b_later, a)  # before is newer than after
        for change in ({"gateway": "other"}, {"required": ["stream"]},
                       {"min_samples": 2}, {"max_age_hours": 24.0}):
            with self.assertRaises(ValueError, msg=change):
                C.compare(b_later, dict(a, **change))
        # Same set of requirements in a different order is the same requirements.
        d1 = dict(a, required=["chat", "stream"])
        d2 = dict(b_later, required=["stream", "chat"])
        self.assertEqual(C.compare(d1, d2)["changes"], [])
        self.assertEqual(C.compare(d1, d2)["lost"], 0)


class RenderTest(unittest.TestCase):
    def test_text_and_explain_and_page(self):
        rows = [
            clean_model("g/a-ok", median_ms=1200),
            model("g/z-bad<x>", ok=0, probes=1,
                  checks={"chat": check(1, 0, False)}, fail="HTTP 429 <b>"),
        ]
        report = C.inspect(snapshot(*rows), ["chat"], 1, None, NOW)
        plain = C.text(report)
        self.assertIn("2 sampled | 1 answered at least once | 1 eligible", plain)
        self.assertIn("Legacy checks use any success", plain)
        self.assertIn("Review unknown or stale checks", plain)
        explained = C.text(report, explain=True)
        self.assertIn("g/a-ok  2/2  eligible", explained)
        self.assertIn("2/2  last", explained)
        self.assertIn("HTTP 429", C.text(report))
        page = C.page(report)
        self.assertIn("&lt;x&gt;", page)
        self.assertIn("&lt;b&gt;", page)
        self.assertNotIn("<x>", page)
        self.assertNotIn("<b>", page)
        self.assertEqual(page.count("<tr>"), 3)

    def test_old_snapshots_are_marked_historical(self):
        old = C.inspect(snapshot(clean_model("g/ok"),
                                 generated_at="2026-12-22T04:59:00Z"),
                        ["chat"], 1, None, NOW)
        self.assertTrue(old["snapshot_stale"])
        self.assertEqual(old["snapshot_age_hours"], 7.0)
        self.assertIn("Warning: snapshot is 7.0h old", C.text(old))
        fresh = C.inspect(snapshot(clean_model("g/ok"), generated_at="2026-12-22T12:00:00Z"),
                          ["chat"], 1, None, NOW)
        self.assertFalse(fresh["snapshot_stale"])
        self.assertNotIn("Warning: snapshot", C.text(fresh))
        diff = C.compare(old, fresh)
        self.assertTrue(diff["before_stale"])
        self.assertFalse(diff["after_stale"])
        self.assertIn("Warning: snapshot older than", C.text(diff))

    def test_diff_text_lists_changes(self):
        before = C.inspect(snapshot(clean_model("g/ok")), ["chat"], 1, None, NOW)
        after = C.inspect(snapshot(model("g/ok", ok=0, probes=1, checks={
            "chat": check(1, 0, False)})), ["chat"], 1, None, NOW)
        text = C.text(C.compare(before, after))
        self.assertIn("lost eligibility: 1", text)
        self.assertIn("lost  g/ok  chat: pass -> fail", text)
        self.assertIn("only_before (sample only): -", text)


class OfflineCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "audit.json")
        self.write(snapshot(model("g/ok", ok=2, probes=2,
                                  checks={"chat": check(), "stream": check()}),
                            model("g/bad", ok=1, probes=2,
                                  checks={"chat": check(2, 1, False),
                                          "stream": check(2, 2, True)})))

    def write(self, doc, name="audit.json"):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        return path

    def run_mod(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                rc = C.offline_main(list(argv))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 2
        return rc, out.getvalue(), err.getvalue()

    def test_verify_prints_text_counts_and_json(self):
        rc, out, err = self.run_mod("verify", self.path)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("2 sampled | 2 answered at least once | 1 eligible", out)
        rc, out, err = self.run_mod("verify", self.path, "--require", "stream", "--json")
        self.assertEqual(rc, 0)
        doc = json.loads(out)
        self.assertEqual(doc["required"], ["chat", "stream"])
        self.assertEqual(doc["summary"]["eligible"], 1)

    def test_verify_fail_on_exit_codes(self):
        rc, out, err = self.run_mod("verify", self.path, "--require", "json",
                                    "--fail-on", "empty")
        self.assertEqual((rc, err), (1, ""))
        self.assertIn("0 eligible", out)
        rc, _, _ = self.run_mod("verify", self.path, "--require", "stream")
        self.assertEqual(rc, 0)
        rc, _, _ = self.run_mod("verify", self.path, "--require", "stream",
                                "--fail-on", "excluded")
        self.assertEqual(rc, 1)  # g/bad is excluded
        clean = self.write(snapshot(model("g/ok", checks={
            "chat": check(), "stream": check()})), "clean.json")
        rc, _, _ = self.run_mod("verify", clean, "--require", "stream",
                                "--fail-on", "excluded")
        self.assertEqual(rc, 0)
        rc, _, _ = self.run_mod("verify", clean, "--require", "stream",
                                "--fail-on", "empty")
        self.assertEqual(rc, 0)
        rc, _, _ = self.run_mod("verify", clean, "--require", "tools",
                                "--fail-on", "empty")
        self.assertEqual(rc, 1)

    def test_explain_selects_one_model_and_reports_missing_as_2(self):
        rc, out, err = self.run_mod("explain", self.path, "--model", "g/ok")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("g/ok  2/2  eligible", out)
        self.assertNotIn("g/bad", out)
        rc, out, err = self.run_mod("explain", self.path, "--model", "missing")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("model absent from this sample", err)

    def test_html_report_is_written_once_and_never_overwritten(self):
        html = os.path.join(self.tmp.name, "report.html")
        rc, out, err = self.run_mod("verify", self.path, "--html", html, "--json")
        self.assertEqual((rc, err), (0, ""))
        self.assertTrue(json.loads(out)["summary"])
        with open(html, encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("<!doctype html>", body)
        self.assertIn("g/ok", body)
        rc, out, err = self.run_mod("verify", self.path, "--html", html)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("modellens:", err)

    def test_malformed_snapshot_and_requirements_return_2(self):
        bad = self.write({"schema": "modellens/audit@1", "models": []}, "bad.json")
        rc, out, err = self.run_mod("verify", bad)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("modellens:", err)
        for argv in (["verify", self.path, "--require", "bogus"],
                     ["verify", self.path, "--min-samples", "0"],
                     ["verify", self.path, "--max-age-hours", "-1"],
                     ["verify", self.path, "--max-age-hours", "nan"],
                     ["verify", self.path, "--require", "stream,,chat",
                      "--max-age-hours", "inf"],
                     ["verify", os.path.join(self.tmp.name, "absent.json")]):
            rc, out, err = self.run_mod(*argv)
            self.assertEqual((rc, out), (2, ""), argv)
            self.assertTrue(err.strip(), argv)

    def test_diff_exit_codes_and_requirement_mismatch(self):
        later = os.path.join(self.tmp.name, "later.json")
        with open(later, "w", encoding="utf-8") as fh:
            json.dump(snapshot(
                model("g/ok", ok=0, probes=1, checks={"chat": check(1, 0, False)}),
                model("g/bad", ok=1, probes=2, checks={"chat": check(2, 1, False)}),
                generated_at="2026-12-22T12:30:00Z"), fh)
        rc, out, _ = self.run_mod("diff", self.path, later)
        self.assertEqual(rc, 0)
        self.assertIn("lost eligibility: 1", out)
        rc, out, _ = self.run_mod("diff", self.path, later, "--json")
        self.assertEqual(json.loads(out)["lost"], 1)
        rc, _, _ = self.run_mod("diff", self.path, later, "--fail-on", "loss")
        self.assertEqual(rc, 1)
        rc, _, _ = self.run_mod("diff", self.path, later, "--fail-on", "change")
        self.assertEqual(rc, 1)
        rc, _, err = self.run_mod("diff", later, self.path)
        self.assertEqual(rc, 2)
        self.assertIn("chronological", err)

    def test_demo_runs_offline_from_the_bundled_snapshot(self):
        rc, out, err = self.run_mod("demo", "--json")
        self.assertEqual((rc, err), (0, ""))
        doc = json.loads(out)
        self.assertEqual(doc["schema"], "modellens/verify@1")
        self.assertIn("chat", doc["required"])
        self.assertIn("stream", doc["required"])
        self.assertEqual(doc["summary"]["sample"], 359)
        rc, out, _ = self.run_mod("demo", "--require", "tools", "--fail-on", "empty")
        self.assertEqual(rc, 1)


class ModellensEntryTest(unittest.TestCase):
    """The README's zero-key commands must work through modellens.py itself."""

    def run_cli(self, *argv):
        env = dict(os.environ, MODELLENS_CONFIG="", MODELLENS_DATA="",
                   PYTHONIOENCODING="utf-8")
        return subprocess.run(
            [sys.executable, os.path.join(REPO, "modellens.py"), *argv],
            env=env, capture_output=True, text=True, timeout=60)

    def test_demo_json_via_entrypoint(self):
        r = self.run_cli("demo", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["summary"]["sample"], 359)

    def test_verify_and_explain_via_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(snapshot(clean_model("g/ok")), fh)
            r = self.run_cli("verify", path)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("1 sampled | 1 answered at least once | 1 eligible", r.stdout)
            r = self.run_cli("explain", path, "--model", "g/ok")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("g/ok", r.stdout)
            r = self.run_cli("verify", path, "--require", "bogus")
            self.assertEqual(r.returncode, 2)
            self.assertIn("invalid requirements", r.stderr)


if __name__ == "__main__":
    unittest.main()
