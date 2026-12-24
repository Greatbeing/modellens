"""Tests for modellens_analyze: evidence mined from calls already paid for."""
import json
import os
import sys
import tempfile
import pathlib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from modellens_analyze import analyze, classify, load_rows, normalize, synthetic_rows


def row(**kw):
    base = {"t": 1766500000, "req": "group/auto", "provider": "kilo",
            "model": "m1", "status": 200, "err_type": "", "err": "",
            "ms": 800, "ttft_ms": 300, "agent": "claude"}
    base.update(kw)
    return normalize(base)


class TestAnalyze(unittest.TestCase):

    def test_arrearage_beats_http_400(self):
        # Magpie reports upstream arrears as 400; attribution must land on the
        # provider account, not the client or the model.
        assert classify({"status": 400, "err_type": "arrearage", "err": "Arrearage"}) == "arrearage"
        rep = analyze([row(status=400, err_type="arrearage", err="Arrearage")] * 30)
        assert rep["failure_attribution"]["by_layer"] == {"provider_account": 30}

    def test_cancelled_is_not_failure(self):
        rep = analyze([row(err_type="cancelled", stop="cancelled")] * 10 + [row()] * 10)
        assert rep["totals"]["cancelled"] == 10
        assert rep["totals"]["failures"] == 0
        assert rep["waste_bill"]["failed_calls"] == 0

    def test_synthetic_probe_rows_excluded(self):
        rows = [row()] * 10 + [row(agent="modellens/0.5.0", source="probe")] * 5
        rep = analyze(rows)
        assert rep["totals"]["calls"] == 10
        assert rep["window"]["synthetic_rows_excluded"] == 5

    def test_waste_bill_counts_tokens_only_when_logged(self):
        with_tok = [row(status=502, err_type="service_unavailable", err="x",
                        prompt_tokens=1000, completion_tokens=0)] * 4
        rep = analyze(with_tok)
        assert rep["waste_bill"]["wasted_tokens"] == 4000
        rep2 = analyze([row(status=502, err_type="service_unavailable", err="x")] * 4)
        assert rep2["waste_bill"]["wasted_tokens"] is None
        assert rep2["waste_bill"]["wasted_wall_seconds"] > 0

    def test_demand_map_catalogue_coverage(self):
        rep = analyze([row()] * 20, catalog=["kilo/m1", "pool/dead-1", "pool/dead-2"])
        assert rep["demand_map"]["catalogue_with_traffic"] == 1
        assert rep["demand_map"]["catalogue_no_traffic"] == 2
        assert any("zero real traffic" in r for r in rep["recommendations"])

    def test_routing_regret_flags_proven_bad(self):
        good = [row(model="good")] * 100
        bad = [row(model="bad", status=502, err_type="service_unavailable", err="x")] * 60
        rep = analyze(good + bad)
        assert rep["routing"]["group/auto"]["calls_served_by_proven_bad_models"] == 60
        assert any("Prune or demote" in r for r in rep["recommendations"])

    def test_wilson_lb_punishes_small_samples(self):
        rep = analyze([row(model="tiny")] * 2 + [row(model="proven")] * 200)
        assert rep["by_model"]["kilo/tiny"]["wilson_lb"] < rep["by_model"]["kilo/proven"]["wilson_lb"]

    def test_load_rows_tolerates_garbage(self):
        p = pathlib.Path(tempfile.mkdtemp()) / "usage.jsonl"
        p.write_text("\n".join([
            json.dumps({"t": 1766500000, "provider": "kilo", "model": "m1", "status": 200}),
            "not json",
            json.dumps({"no": "ids"}),
            "",
        ]), encoding="utf-8")
        rows, bad = load_rows(str(p))
        assert len(rows) == 1 and bad == 2

    def test_synthetic_demo_shape(self):
        rep = analyze(synthetic_rows(n=2000))
        assert rep["schema"] == "modellens/analyze@1"
        assert rep["totals"]["calls"] == 2000
        assert rep["failure_attribution"]["by_layer"]
        assert rep["honest_limits"]


if __name__ == "__main__":
    unittest.main()


class TestSpeedEvidence(unittest.TestCase):
    def test_decode_and_goodput(self):
        # 1000 output tokens, ttft 500ms, total 2500ms -> decode 500 tok/s.
        ok = [row(ms=2500, ttft_ms=500, prompt_tokens=4000,
                  completion_tokens=1000)] * 10
        dead = [row(ms=2500, status=502, err_type="service_unavailable",
                    err="x", prompt_tokens=4000, completion_tokens=0)] * 10
        rep = analyze(ok + dead)
        s = rep["by_model"]["kilo/m1"]
        assert s["decode_tokens_per_s_p50"] == 500.0
        assert s["ttft_p50_ms"] == 500
        # goodput counts failures in the denominator: 10000 tok / 50s.
        assert s["goodput_tokens_per_s"] == 200.0
        assert rep["speed_evidence"]["ttft_by_prompt_size"]["2-8k"]["n"] == 10
