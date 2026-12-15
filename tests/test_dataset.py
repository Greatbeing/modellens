"""make_dataset.py turns published audits into a HuggingFace dataset.

The dataset is the citable artifact, so its columns and its licence are pinned:
a silent column rename would break every notebook that reads it.
"""
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import make_dataset  # noqa: E402


def audit(gateway="gw", generated_at="2026-12-15T00:00:00Z", models=None):
    models = models or [
        {"id": "a/one", "verdict": "reliable", "probes": 2, "ok": 2,
         "success_lower": 34.2, "median_ms": 900.0, "ttft_ms": 400.0,
         "stream_ok": True, "tools_ok": None, "fail": None, "low_evidence": True},
        {"id": "a/two", "verdict": "down", "probes": 2, "ok": 0,
         "success_lower": 0.0, "median_ms": None, "ttft_ms": None,
         "stream_ok": None, "tools_ok": None, "fail": "not found (404)",
         "low_evidence": True},
    ]
    return {
        "schema": "modellens/audit@1", "gateway": gateway,
        "generated_at": generated_at,
        "summary": {"advertised": 2, "probed": 2, "passes": 2, "alive": 1,
                    "alive_pct": 50.0, "reliable": 1, "flaky": 0, "never": 1,
                    "latency_ms": {"p50": 900.0, "p90": 900.0},
                    "ttft_ms": {"p50": 400.0}},
        "models": models,
    }


class DatasetBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.audits = os.path.join(self.tmp, "audits")
        self.out = os.path.join(self.tmp, "ds")
        os.makedirs(self.audits)

    def write(self, name, payload):
        with open(os.path.join(self.audits, name), "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def rows(self, rel="models.jsonl"):
        with open(os.path.join(self.out, rel), encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_columns_are_the_documented_ones(self):
        self.write("a.json", audit())
        make_dataset.build(self.audits, self.out)
        for row in self.rows():
            self.assertEqual(list(row), make_dataset.COLUMNS)

    def test_one_row_per_model_per_audit(self):
        self.write("a.json", audit())
        make_dataset.build(self.audits, self.out)
        self.assertEqual([r["model"] for r in self.rows()], ["a/one", "a/two"])
        self.assertEqual(self.rows()[1]["fail"], "not found (404)")

    def test_gateway_row_carries_the_summary(self):
        self.write("a.json", audit())
        make_dataset.build(self.audits, self.out)
        gw = self.rows("gateways.jsonl")[0]
        self.assertEqual(gw["alive"], 1)
        self.assertEqual(gw["never"], 1)
        self.assertEqual(gw["latency_p50_ms"], 900.0)
        self.assertEqual(gw["ttft_p50_ms"], 400.0)

    def test_two_audits_of_one_gateway_are_two_dated_rows(self):
        # Unlike the API index (which keeps the newest), a dataset keeps history:
        # "did this model stop working" is a question about the sequence.
        self.write("a.json", audit(generated_at="2026-12-01T00:00:00Z"))
        self.write("b.json", audit(generated_at="2026-12-15T00:00:00Z"))
        make_dataset.build(self.audits, self.out)
        self.assertEqual(len(self.rows()), 4)
        self.assertEqual(len(self.rows("gateways.jsonl")), 2)

    def test_card_has_valid_frontmatter(self):
        self.write("a.json", audit())
        make_dataset.build(self.audits, self.out)
        with open(os.path.join(self.out, "README.md"), encoding="utf-8") as fh:
            card = fh.read()
        try:
            import yaml
        except ImportError:
            self.skipTest("pyyaml not installed")
        front = yaml.safe_load(card.split("---")[1])
        self.assertEqual(front["license"], "cc-by-4.0")
        self.assertEqual([c["config_name"] for c in front["configs"]],
                         ["models", "gateways"])

    def test_card_states_the_limitations(self):
        self.write("a.json", audit())
        make_dataset.build(self.audits, self.out)
        with open(os.path.join(self.out, "README.md"), encoding="utf-8") as fh:
            card = fh.read()
        for phrase in ("One vantage point", "A snapshot", "No quality judgement",
                       "Wilson lower bound", "one at a time"):
            self.assertIn(phrase, card)

    def test_broken_and_non_audit_files_are_skipped(self):
        self.write("a.json", audit())
        with open(os.path.join(self.audits, "broken.json"), "w", encoding="utf-8") as fh:
            fh.write("{nope")
        self.write("empty.json", {"hello": "world"})
        stats = make_dataset.build(self.audits, self.out)
        self.assertEqual(stats["rows"], 2)

    def test_audit_without_models_is_not_published(self):
        payload = audit()
        payload["models"] = []
        self.write("a.json", payload)
        stats = make_dataset.build(self.audits, self.out)
        self.assertEqual(stats["rows"], 0)


if __name__ == "__main__":
    unittest.main()
