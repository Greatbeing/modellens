"""make_model_list.py turns a ModelLens audit into a LiteLLM model_list.

LiteLLM already health-checks the models it is configured with; the gap this
fills is choosing which models to configure at all. The selection rules and the
YAML it emits are pinned here.
"""
import importlib.util
import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(REPO, "integrations", "litellm", "make_model_list.py")
spec = importlib.util.spec_from_file_location("make_model_list", PATH)
mml = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mml)


def audit(*rows):
    return {"schema": "modellens/audit@1", "gateway": "gw", "summary": {
        "advertised": len(rows), "probed": len(rows)},
        "models": list(rows)}


def row(model, verdict="reliable", lower=34.2, low_evidence=True, median=1000.0):
    return {"id": model, "verdict": verdict, "probes": 2,
            "success_lower": lower, "median_ms": median,
            "low_evidence": low_evidence}


class SelectTest(unittest.TestCase):
    def test_down_models_are_excluded(self):
        got = mml.select_models(audit(row("a/ok"), row("a/dead", "down")))
        self.assertEqual([r["id"] for r in got], ["a/ok"])

    def test_blocked_models_are_excluded_by_default(self):
        got = mml.select_models(audit(row("a/ok"), row("a/blocked", "blocked", lower=0.0)))
        self.assertEqual([r["id"] for r in got], ["a/ok"])

    def test_flaky_kept_by_default_dropped_in_strict_mode(self):
        data = audit(row("a/ok"), row("a/shaky", "flaky", lower=9.5))
        self.assertEqual(len(mml.select_models(data)), 2)
        self.assertEqual([r["id"] for r in mml.select_models(data, keep=("reliable",))],
                         ["a/ok"])

    def test_sorted_by_confidence_not_by_name(self):
        data = audit(row("z/low", lower=20.0), row("a/high", lower=80.0))
        self.assertEqual([r["id"] for r in mml.select_models(data)], ["a/high", "z/low"])

    def test_min_success_filters_on_the_lower_bound(self):
        data = audit(row("a/weak", lower=10.0), row("b/strong", lower=90.0))
        got = mml.select_models(data, min_success=50)
        self.assertEqual([r["id"] for r in got], ["b/strong"])

    def test_min_success_drops_models_with_no_bound(self):
        data = audit({"id": "a/none", "verdict": "reliable", "success_lower": None})
        self.assertEqual(mml.select_models(data, min_success=0), [])

    def test_exclude_is_a_regex(self):
        data = audit(row("a/free:free"), row("b/paid"))
        got = mml.select_models(data, exclude=r":free$")
        self.assertEqual([r["id"] for r in got], ["b/paid"])

    def test_rows_without_an_id_are_skipped(self):
        data = audit(row("a/ok"), {"verdict": "reliable"})
        self.assertEqual([r["id"] for r in mml.select_models(data)], ["a/ok"])


class RenderTest(unittest.TestCase):
    def test_emits_litellm_shape(self):
        out = mml.render([row("a/ok")], "https://gw/v1", "GW_KEY")
        self.assertIn("model_list:", out)
        self.assertIn('- model_name: "a/ok"', out)
        self.assertIn('model: "openai/a/ok"', out)
        self.assertIn('api_base: "https://gw/v1"', out)
        self.assertIn('api_key: "os.environ/GW_KEY"', out)

    def test_api_key_line_omitted_when_no_env_given(self):
        out = mml.render([row("a/ok")], "https://gw/v1", "")
        self.assertNotIn("api_key", out)

    def test_odd_model_ids_are_quoted_so_the_yaml_stays_valid(self):
        # Model ids legitimately contain ':' and '/' — unquoted they break YAML.
        out = mml.render([row("vendor/x:free")], "https://gw/v1", "")
        self.assertIn('model_name: "vendor/x:free"', out)

    def test_verdict_and_evidence_are_annotated(self):
        out = mml.render([row("a/ok", "flaky", 9.5)], "https://gw/v1", "")
        self.assertIn("# ModelLens: flaky, low evidence", out)
        self.assertIn("success_lower=9.5", out)

    def test_empty_selection_is_still_valid_yaml(self):
        out = mml.render([], "https://gw/v1", "")
        self.assertIn("model_list:", out)
        self.assertIn("[]", out)

    def test_output_is_utf8_safe_ascii_or_encodable(self):
        out = mml.render([row("a/ok")], "https://gw/v1", "K")
        out.encode("utf-8")  # must not raise


class LoadAuditTest(unittest.TestCase):
    def test_rejects_non_audit_json(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "x.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"hello": "world"}, handle)
        with self.assertRaises(SystemExit):
            mml.load_audit(path)


class RequireChecksTest(unittest.TestCase):
    def test_parse_require_normalizes_text_lists_and_dedupes(self):
        self.assertEqual(mml.parse_require(None), ())
        self.assertEqual(mml.parse_require(""), ())
        self.assertEqual(mml.parse_require(" Stream , TOOLS,stream "), ("stream", "tools"))
        self.assertEqual(mml.parse_require(["Stream,json", "json", " tools "]),
                         ("stream", "json", "tools"))
        self.assertEqual(mml.parse_require(("stream",)), ("stream",))
        self.assertEqual(mml.parse_require({"STREAM"}), ("stream",))

    def test_parse_require_rejects_unknown_and_bad_types(self):
        for bad in ("bogus", "stream,nope", ["stream", "nope"], ["stream", 1],
                    ("stream", None), {"stream": True}, 5, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                mml.parse_require(bad)

    def test_check_passed_new_checks_use_last_only(self):
        row = {"id": "a/ok", "verdict": "reliable", "ok": 2, "checks": {
            "chat": {"tested": 2, "passed": 2, "last": True},
            "stream": {"tested": 2, "passed": 0, "last": False},
            "tools": {"tested": 0, "passed": 0, "last": None},
            "json": {"tested": 1, "passed": 1, "last": 1},   # not a bool
        }}
        self.assertTrue(mml.check_passed(row, "chat"))
        self.assertFalse(mml.check_passed(row, "stream"))
        self.assertFalse(mml.check_passed(row, "tools"))
        self.assertFalse(mml.check_passed(row, "json"))

    def test_check_passed_old_audits_use_boolean_fields(self):
        row = {"id": "a/ok", "ok": 3, "stream_ok": True, "tools_ok": False,
               "json_ok": None}
        self.assertTrue(mml.check_passed(row, "chat"))
        self.assertTrue(mml.check_passed(row, "stream"))
        self.assertFalse(mml.check_passed(row, "tools"))
        self.assertFalse(mml.check_passed(row, "json"))
        self.assertFalse(mml.check_passed({"ok": 0}, "chat"))
        self.assertFalse(mml.check_passed({"chat_ok": 2}, "chat"))
        self.assertFalse(mml.check_passed({"stream_ok": 1}, "stream"))
        self.assertTrue(mml.check_passed({"checks": "broken", "stream_ok": True}, "stream"))
        self.assertTrue(mml.check_passed({"checks": {"tools": {"tested": 1}},
                                          "tools_ok": True}, "tools"))

    def test_select_models_filters_on_required_checks(self):
        data = audit(
            dict(row("a/full"), ok=2, stream_ok=True, tools_ok=True),
            dict(row("a/stream"), ok=2, stream_ok=True, tools_ok=False),
            dict(row("a/legacy"), ok=2, stream_ok=None, tools_ok=True),
            dict(row("a/new"), ok=2, checks={"stream": {"last": True},
                                             "tools": {"last": True}}),
            dict(row("a/newfail"), ok=2, checks={"stream": {"last": False},
                                                 "tools": {"last": True}}),
        )
        self.assertEqual({r["id"] for r in mml.select_models(data, require="stream")},
                         {"a/full", "a/stream", "a/new"})
        self.assertEqual({r["id"] for r in mml.select_models(data, require=["STREAM", "tools"])},
                         {"a/full", "a/new"})
        # Even without extra requirements, chat evidence must be present.
        self.assertEqual(mml.select_models(audit(row("a/nochat")), require="stream"), [])


class MainRequireTest(unittest.TestCase):
    def run_main(self, argv, audit_doc):
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        import io
        path = os.path.join(tempfile.mkdtemp(), "audit.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(audit_doc, handle)
        out, err = io.StringIO(), io.StringIO()
        old = sys.argv
        sys.argv = ["make_model_list.py", "--audit", path,
                    "--base-url", "https://gw.example/v1", *argv]
        try:
            with redirect_stdout(out), redirect_stderr(err):
                rc = mml.main()
        finally:
            sys.argv = old
        return rc, out.getvalue(), err.getvalue()

    def test_unknown_require_exits_before_writing_yaml(self):
        doc = audit(dict(row("a/ok"), ok=2, stream_ok=True))
        with self.assertRaises(SystemExit) as cm:
            self.run_main(["--require", "bogus"], doc)
        self.assertIn("unknown check", str(cm.exception.code))

    def test_require_filters_the_generated_model_list(self):
        doc = audit(dict(row("a/ok"), ok=2, stream_ok=True),
                    dict(row("b/plain"), ok=2, stream_ok=False))
        rc, out, err = self.run_main(["--require", "stream"], doc)
        self.assertEqual(rc, 0)
        self.assertIn('model_name: "a/ok"', out)
        self.assertNotIn("b/plain", out)
        self.assertIn("1 of 2 probed", err)


if __name__ == "__main__":
    unittest.main()
