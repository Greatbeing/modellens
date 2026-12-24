"""diff_usage_reports: added / gone / state change / metric-only change."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import modellens_analyze as A  # noqa: E402


def _state(models):
    return {"schema": "modellens/usage@1", "models": models}


def _m(mid, state, rate=0.99, ttft=1000, n=10):
    return {"id": mid, "state": state, "n": n, "success_rate": rate, "ttft_p50_ms": ttft}


class UsageDiffTest(unittest.TestCase):
    def test_added_gone_changed_and_metric_only(self):
        old = _state([
            _m("a", "healthy"), _m("b", "degraded"), _m("c", "healthy"),
            _m("e", "healthy"), _m("s", "healthy", rate=0.99, ttft=1000),
        ])
        new = _state([
            _m("a", "degraded"), _m("b", "healthy"), _m("c", "healthy", rate=0.95),
            _m("d", "healthy"), _m("s", "healthy", rate=0.99, ttft=2000),
        ])
        lines, payload = A.diff_usage_reports(old, new)
        text = "\n".join(lines)
        self.assertIn("~ a: healthy -> degraded", text)
        self.assertIn("~ b: degraded -> healthy", text)
        self.assertIn("  c: healthy (success 0.99 -> 0.95", text)
        self.assertIn("+ d: healthy", text)
        self.assertIn("- e: gone", text)
        self.assertIn("TTFT p50 1000 -> 2000", text)
        self.assertEqual(len(payload["changed"]), 2)
        self.assertEqual(payload["old_models"], 5)
        self.assertEqual(payload["new_models"], 5)

    def test_wrapped_report_and_no_change(self):
        rep = {"state": _state([_m("a", "healthy")])}
        lines, payload = A.diff_usage_reports(rep, rep)
        self.assertEqual(lines, ["no change"])
        self.assertEqual(payload["changed"], [])


if __name__ == "__main__":
    unittest.main()
