import os
import tempfile
import unittest

import modellens as M


class CostBudgetTest(unittest.TestCase):
    def test_cost_estimate_uses_advertised_pricing(self):
        prices = [{"input": 1.0, "output": 2.0}]      # USD per million tokens
        plan = M.request_plan({"max_cost": 0.01}, 1, 1, False, False, prices)
        self.assertTrue(plan["allowed"])
        self.assertTrue(plan["cost_known"])
        self.assertAlmostEqual(plan["cost_usd"], (8 * 1.0 + 512 * 2.0) / 1e6, places=6)

    def test_max_cost_refuses_when_estimate_exceeds(self):
        prices = [{"input": 1.0, "output": 2.0}]
        plan = M.request_plan({"max_cost": 0.001}, 1, 1, False, False, prices)
        self.assertFalse(plan["allowed"])
        self.assertIn("max_cost", plan["exceeded"])

    def test_unknown_price_refuses_max_cost(self):
        plan = M.request_plan({"max_cost": 0.5}, 1, 1, False, False, [None])
        self.assertFalse(plan["allowed"])
        self.assertIsNone(plan["cost_usd"])
        self.assertFalse(plan["cost_known"])
        self.assertIn("max_cost", plan["exceeded"])

    def test_daily_budget_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("MODELLENS_SPEND_FILE")
            os.environ["MODELLENS_SPEND_FILE"] = os.path.join(tmp, "spend.json")
            try:
                prices = [{"input": 0.0, "output": 1.0}]   # 512 / 1e6 = 0.000512
                plan = M.request_plan({"daily_budget": 0.01}, 1, 1, False, False, prices)
                self.assertTrue(plan["allowed"])
                self.assertEqual(plan["daily_budget"]["spent_today"], 0.0)
                M.record_spend(plan["cost_usd"])
                plan2 = M.request_plan({"daily_budget": 0.01}, 1, 1, False, False, prices)
                self.assertAlmostEqual(plan2["daily_budget"]["spent_today"],
                                       plan["cost_usd"], places=6)
                # an exhausted budget refuses the next run
                plan3 = M.request_plan({"daily_budget": 0.0001}, 1, 1, False, False, prices)
                self.assertFalse(plan3["allowed"])
                self.assertIn("daily_budget", plan3["exceeded"])
            finally:
                if old is None:
                    os.environ.pop("MODELLENS_SPEND_FILE", None)
                else:
                    os.environ["MODELLENS_SPEND_FILE"] = old


if __name__ == "__main__":
    unittest.main()
