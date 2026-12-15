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


if __name__ == "__main__":
    unittest.main()
