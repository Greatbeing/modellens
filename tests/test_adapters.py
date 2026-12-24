import io
import json
import os
import sqlite3
import tempfile
import unittest
import time
from contextlib import redirect_stdout

import modellens_analyze as A


def _db(path):
    con = sqlite3.connect(path)
    return con


class NewApiAdapterTest(unittest.TestCase):
    """New API / one-api SQLite logs -> rows. Columns copied from model/log.go."""

    def _make_newapi(self, tmp):
        path = os.path.join(tmp, "new-api.db")
        con = _db(path)
        con.execute("""CREATE TABLE channels (id INTEGER PRIMARY KEY, name TEXT)""")
        con.execute("""CREATE TABLE logs (
            id INTEGER PRIMARY KEY, user_id INTEGER, created_at INTEGER, type INTEGER,
            content TEXT, username TEXT, token_name TEXT, model_name TEXT, quota INTEGER,
            prompt_tokens INTEGER, completion_tokens INTEGER, use_time INTEGER,
            is_stream BOOLEAN, channel_id INTEGER, request_id TEXT, other TEXT)""")
        con.executemany("INSERT INTO channels (id, name) VALUES (?,?)",
                        [(1, "ProviderA"), (2, "ProviderB")])
        con.executemany(
            "INSERT INTO logs (created_at, type, model_name, prompt_tokens, completion_tokens,"
            " use_time, channel_id) VALUES (?,?,?,?,?,?,?)",
            [(1_700_000_000, 2, "m1", 100, 5, 3, 1),
             (1_700_000_010, 2, "m1", 120, 6, 4, 1),
             (1_700_000_020, 5, "m1", 0, 0, 0, 1),          # error log
             (1_700_000_030, 1, "topup-model", 0, 0, 0, 1)])  # not a model attempt
        con.commit()
        con.close()
        return path

    def test_detect_and_load_newapi(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._make_newapi(tmp)
            self.assertEqual(A.detect_format(path), "newapi")
            rows, bad = A.load_evidence(path)
            self.assertEqual(bad, 0)
            self.assertEqual(len(rows), 3)                 # type 1 is not an attempt
            ok = [r for r in rows if r["ok"]]
            self.assertEqual(len(ok), 2)
            self.assertEqual({r["served"] for r in rows}, {"ProviderA/m1"})
            self.assertEqual(ok[0]["class"], "success")
            self.assertEqual(ok[0]["ms"], 3000.0)           # use_time is seconds
            self.assertEqual(ok[0]["prompt_tokens"] if "prompt_tokens" in ok[0] else ok[0]["tokens_in"], 100.0)
            err = [r for r in rows if not r["ok"]][0]
            self.assertNotEqual(err["class"], "success")

    def test_oneapi_elapsed_time_is_milliseconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "one-api.db")
            con = _db(path)
            con.execute("CREATE TABLE channels (id INTEGER PRIMARY KEY, name TEXT)")
            con.execute("""CREATE TABLE logs (id INTEGER PRIMARY KEY, created_at INTEGER,
                type INTEGER, model_name TEXT, prompt_tokens INTEGER, completion_tokens INTEGER,
                elapsed_time INTEGER, channel_id INTEGER)""")
            con.execute("INSERT INTO channels VALUES (1,'P')")
            con.execute("INSERT INTO logs (created_at,type,model_name,prompt_tokens,"
                        "completion_tokens,elapsed_time,channel_id) VALUES "
                        "(1700000000,2,'m',10,2,1500,1)")
            con.commit()
            con.close()
            rows, _ = A.load_evidence(path)
            self.assertEqual(rows[0]["ms"], 1500.0)         # already ms

    def test_not_a_gateway_db_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.db")
            con = _db(path)
            con.execute("CREATE TABLE stuff (a)")
            con.commit()
            con.close()
            self.assertEqual(A.detect_format(path), "unknown")
            with self.assertRaises(ValueError):
                A.load_evidence(path)


class LiteLlmAdapterTest(unittest.TestCase):
    def _make(self, tmp):
        path = os.path.join(tmp, "litellm.db")
        con = _db(path)
        con.execute("""CREATE TABLE LiteLLM_SpendLogs (request_id TEXT, api_key TEXT,
            model TEXT, api_base TEXT, custom_llm_provider TEXT, call_type TEXT,
            spend REAL, total_tokens INTEGER, prompt_tokens INTEGER,
            completion_tokens INTEGER, startTime TEXT, endTime TEXT)""")
        con.execute("""CREATE TABLE LiteLLM_ErrorLogs (request_id TEXT, api_base TEXT,
            model_group TEXT, litellm_model_name TEXT, model_id TEXT, request_kwargs TEXT,
            exception_type TEXT, status_code TEXT, exception_string TEXT,
            startTime TEXT, endTime TEXT)""")
        con.execute("INSERT INTO LiteLLM_SpendLogs VALUES "
                    "('r1','k','gpt-4o-mini','http://x/v1','openai','acompletion',0.01,"
                    "120,100,20,'2026-12-24T00:00:00Z','2026-12-24T00:00:02Z')")
        con.execute("INSERT INTO LiteLLM_ErrorLogs VALUES "
                    "('r2','http://x/v1','g','gpt-4o-mini','',NULL,'RateLimitError',"
                    "'429','rate limited','2026-12-24T00:00:03Z','2026-12-24T00:00:04Z')")
        con.commit()
        con.close()
        return path

    def test_load_litellm_spend_and_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._make(tmp)
            self.assertEqual(A.detect_format(path), "litellm")
            rows, bad = A.load_evidence(path)
            self.assertEqual(bad, 0)
            self.assertEqual(len(rows), 2)
            ok = [r for r in rows if r["ok"]][0]
            self.assertEqual(ok["served"], "openai/gpt-4o-mini")
            self.assertEqual(ok["ms"], 2000.0)
            self.assertEqual(ok["tokens_in"], 100.0)
            err = [r for r in rows if not r["ok"]][0]
            self.assertEqual(err["class"], "rate_limit")   # status 429 -> class


class CheckupTest(unittest.TestCase):
    def test_checkup_and_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "new-api.db")
            recent = int(time.time()) - 60
            con = _db(path)
            con.execute("CREATE TABLE channels (id INTEGER PRIMARY KEY, name TEXT)")
            con.execute("""CREATE TABLE logs (id INTEGER PRIMARY KEY, created_at INTEGER,
                type INTEGER, model_name TEXT, prompt_tokens INTEGER, completion_tokens INTEGER,
                use_time INTEGER, channel_id INTEGER)""")
            con.execute("INSERT INTO channels VALUES (1,'P')")
            con.executemany("INSERT INTO logs (created_at,type,model_name,prompt_tokens,"
                            "completion_tokens,use_time,channel_id) VALUES (?,?,?,?,?,?,?)",
                            [(recent, 2, "m", 10, 2, 1, 1)] * 3)
            con.commit()
            con.close()

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.checkup_main([path, "--json"])
            self.assertEqual(rc, 0)
            rep = json.loads(buf.getvalue())
            self.assertEqual(rep["schema"], "modellens/usage-report@1")
            self.assertIn("state", rep)
            self.assertIn("analysis", rep)

            # diff against itself is "no change"
            lines, payload = A.diff_usage_reports(rep, rep)
            self.assertEqual(lines, ["no change"])

            # a state change is reported
            old = json.loads(json.dumps(rep))
            old["state"]["models"][0]["state"] = "degraded"
            lines, payload = A.diff_usage_reports(old, rep)
            self.assertTrue(any("->" in ln for ln in lines))


if __name__ == "__main__":
    unittest.main()
