import json
import os
import tempfile
import unittest

import modellens_analyze as U


NOW = 1_700_000_000.0


def ts(hours_ago=0.0):
    return NOW - hours_ago * 3600.0


def magpie(model="m", provider="prov", status=200, hours_ago=0.0, ms=1000, ttft=400,
           in_tok=100, out_tok=50, cache_read=0, agent="dsh", **extra):
    import datetime
    t = datetime.datetime.fromtimestamp(ts(hours_ago), datetime.timezone.utc)
    d = {"t": t.isoformat(), "provider": provider, "model": model, "status": status,
         "ms": ms, "ttft_ms": ttft, "agent": agent, "in": in_tok, "out": out_tok,
         "cache_read": cache_read, "req": f"{provider}/{model}"}
    d.update(extra)
    return U.normalize(d)


class UsageNormalizeTest(unittest.TestCase):
    def test_reads_magpie_token_fields(self):
        # The real Magpie usage.jsonl writes in/out/cache_read — not prompt_tokens.
        r = magpie(in_tok=100, out_tok=5, cache_read=900)
        self.assertEqual(r["tokens_in"], 100.0)
        self.assertEqual(r["tokens_out"], 5.0)
        self.assertEqual(r["cache_read"], 900.0)
        self.assertEqual(r["prompt_tokens"], 1000.0)  # in + cache_read

    def test_provider_kept_for_slash_model(self):
        r = magpie(model="deepseek-ai/DeepSeek-V4.1-Flash-1017", provider="modelscope-ai")
        self.assertEqual(r["served"], "modelscope-ai/deepseek-ai/DeepSeek-V4.1-Flash-1017")

    def test_tool_rows_are_not_models(self):
        # A tool call logs only req (no provider/model): not a completion.
        self.assertIsNone(U.normalize({"t": "2026-12-24T00:00:00Z", "req": "find_tools",
                                       "status": 0, "agent": "node", "ms": 41}))

    def test_synthetic_agents_are_flagged(self):
        for agent in ("python-urllib", "magpie", "modellens", "modellens/0.5.0",
                      "Simple-Launcher-Executable"):
            self.assertTrue(U.is_synthetic({"agent": agent}), agent)
        self.assertFalse(U.is_synthetic({"agent": "dsh"}))
        self.assertFalse(U.is_synthetic({"agent": "dsh", "source": "normal"}))


class UsageStateTest(unittest.TestCase):
    def test_state_rules(self):
        self.assertEqual(U.state_of(0, None, 0.0), "unknown")
        self.assertEqual(U.state_of(50, 0.99, 30.0, fresh_hours=24), "stale")
        self.assertEqual(U.state_of(2, 1.0, 1.0, min_evidence=5), "low_evidence")
        self.assertEqual(U.state_of(50, 0.30, 1.0), "failing")
        self.assertEqual(U.state_of(50, 0.70, 1.0), "degraded")
        self.assertEqual(U.state_of(50, 0.96, 1.0), "healthy")

    def test_cancel_and_client_error_are_not_attempts(self):
        rows = [magpie() for _ in range(5)]
        rows.append(magpie(status=499, stop="cancel"))
        rows.append(magpie(status=400, err_type="invalid_request_error", err="bad"))
        rep = U.summarize(rows, now=NOW)
        m = rep["models"][0]
        self.assertEqual(m["n"], 5)          # cancels and client errors excluded
        self.assertEqual(m["cancelled"], 1)
        self.assertEqual(m["client_errors"], 1)
        self.assertEqual(m["success_rate"], 1.0)

    def test_success_and_wilson_and_ttft(self):
        rows = [magpie(ttft=400) for _ in range(18)]
        rows += [magpie(status=502, err_type="service_unavailable", err="x") for _ in range(2)]
        rep = U.summarize(rows, now=NOW)
        m = rep["models"][0]
        self.assertEqual(m["n"], 20)
        self.assertEqual(m["success_rate"], 0.9)
        self.assertLess(m["wilson_lb"], 0.9)
        self.assertEqual(m["ttft_p50_ms"], 400)
        self.assertEqual(m["state"], "degraded")

    def test_freshness_and_sample_size_fields(self):
        rows = [magpie(hours_ago=2) for _ in range(5)]
        rep = U.summarize(rows, now=NOW, min_evidence=5)
        m = rep["models"][0]
        self.assertEqual(m["state"], "healthy")
        self.assertAlmostEqual(m["age_hours"], 2.0, places=1)
        self.assertAlmostEqual(m["success_age_hours"], 2.0, places=1)
        self.assertFalse(m["low_evidence"])

    def test_synthetic_rows_excluded(self):
        rows = [magpie() for _ in range(5)] + [magpie(agent="python-urllib") for _ in range(10)]
        rep = U.summarize(rows, now=NOW)
        self.assertEqual(rep["synthetic_rows_excluded"], 10)
        self.assertEqual(rep["models"][0]["n"], 5)

    def test_models_seen_only_outside_window_are_stale(self):
        rows = [magpie(hours_ago=30) for _ in range(5)]
        rep = U.summarize(rows, now=NOW, window_hours=24)
        self.assertEqual(rep["model_count"], 0)
        self.assertEqual(rep["stale_model_count"], 1)

    def test_load_rows_tolerates_garbage_and_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "u.jsonl")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("not json\n")
                fh.write(json.dumps({"t": ts(0), "provider": "p", "model": "m",
                                     "status": 200, "ms": 10, "agent": "dsh"}) + "\n")
                fh.write(json.dumps({"t": ts(0), "req": "find_tools", "status": 0}) + "\n")
            rows, bad = U.load_rows(p)
            self.assertEqual(len(rows), 1)
            self.assertEqual(bad, 2)


if __name__ == "__main__":
    unittest.main()

class SuccessDefinitionConsistencyTest(unittest.TestCase):
    def test_analyze_by_model_uses_the_same_attempt_denominator_as_state(self):
        import modellens_analyze as A
        rows = [magpie() for _ in range(8)] + [magpie(status=499, stop="cancel") for _ in range(2)]
        rep = A.analyze(rows)
        self.assertEqual(rep["by_model"]["prov/m"]["n"], 8)
        self.assertEqual(rep["by_model"]["prov/m"]["success_rate"], 1.0)
        self.assertEqual(rep["totals"]["attempts"], 8)
        self.assertEqual(rep["totals"]["success_rate"], 1.0)
        self.assertEqual(rep["totals"]["cancelled"], 2)

class RenderWithZeroAttemptsTest(unittest.TestCase):
    def test_render_handles_a_model_whose_observations_were_all_cancelled(self):
        # attempt-based denominator can be 0 for a model: rendering must say "-",
        # not crash on a None success_rate (found while publishing the usage report).
        import modellens_analyze as A
        rows = [magpie(status=499, stop="cancel") for _ in range(3)]
        rep = A.analyze(rows)
        self.assertEqual(rep["by_model"]["prov/m"]["n"], 0)
        self.assertIsNone(rep["by_model"]["prov/m"]["success_rate"])
        text = A.render_markdown(rep)
        self.assertIn("prov/m", text)
