"""Render-path regression tests for the usage-first analyze report.

The analyze()/render_markdown() branches for speed evidence, provider
consistency, routing regret, forecast signals and catalogue coverage were
never exercised by the small synthetic fixtures used before the audit.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import modellens_analyze as A  # noqa: E402

BASE = 1_800_000_000.0


def _row(provider="pa", model="m1", status=200, ms=1000, ttft=400, in_tok=100, out_tok=50,
         ts=BASE, req=None, agent="dsh", **extra):
    d = {"t": ts, "provider": provider, "model": model, "status": status, "ms": ms,
         "ttft_ms": ttft, "agent": agent, "in": in_tok, "out": out_tok, "cache_read": 0}
    if req:
        d["req"] = req
    d.update(extra)
    return A.normalize(d)


def rich_rows():
    rows = []
    # two providers serving the same bare model -> consistency section
    for i in range(30):
        rows.append(_row("pa", "m1", ts=BASE + i * 600, req="group/auto"))
    for i in range(20):
        rows.append(_row("pb", "m1", ts=BASE + i * 900, req="group/auto"))
    # quota failures in the second half -> quota_exhaustion_rising + failure_burst
    for i in range(10):
        rows.append(_row("pa", "m2", ts=BASE + i * 300))
    for i in range(15):
        rows.append(_row("pa", "m2", status=429, ts=BASE + 12 * 3600 + i * 60,
                         ms=None, ttft=None, in_tok=0, out_tok=0, err="rate limit"))
    # slower later -> latency_creep
    for i in range(20):
        rows.append(_row("pc", "m3", ms=1000, ttft=300, ts=BASE + i * 600))
    for i in range(20):
        rows.append(_row("pc", "m3", ms=3000, ttft=900, ts=BASE + 13 * 3600 + i * 600))
    return rows


CATALOG = ["pa/m1", "pb/m1", "pa/m2", "pc/m3", "pa/missing"]


class AnalyzeRichRenderTest(unittest.TestCase):
    def test_all_sections_are_present_and_do_not_crash(self):
        rep = A.analyze(rich_rows(), catalog=CATALOG, top=20)
        md = A.render_markdown(rep)
        for section in ("## Speed evidence (real traffic, not probes)",
                        "TTFT by prompt size", "Providers by speed evidence:",
                        "## Consistency — same model, different providers",
                        "## Routing regret", "## Forecast signals",
                        "Catalogue:"):
            self.assertIn(section, md)
        signals = {s["signal"] for s in rep["forecast_signals"]}
        self.assertTrue({"quota_exhaustion_rising", "latency_creep", "failure_burst"} <= signals)
        self.assertIn("m1", rep["speed_evidence"]["consistency_same_model_across_providers"])
        self.assertIn("group/auto", rep["routing"])

    def test_json_is_serialisable(self):
        import json
        rep = A.analyze(rich_rows(), catalog=CATALOG, top=20)
        json.dumps(rep)


if __name__ == "__main__":
    unittest.main()
