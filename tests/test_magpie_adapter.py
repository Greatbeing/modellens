import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

import modellens_analyze as A


def _row(now, model="m", status=200):
    return {"t": now.isoformat(), "provider": "prov", "model": model, "status": status,
            "ms": 1000, "ttft_ms": 300, "in": 10, "out": 5, "agent": "dsh"}


class MagpieSimplifiedAdapterTest(unittest.TestCase):
    def test_magpie_state_from_usage_jsonl_and_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "usage.jsonl")
            now = datetime.datetime.now(datetime.timezone.utc)
            with open(path, "w", encoding="utf-8") as fh:
                for _ in range(4):
                    fh.write(json.dumps(_row(now)) + "\n")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.magpie_main([path, "--json"])
            self.assertEqual(rc, 0)
            state = json.loads(buf.getvalue())
            self.assertEqual(state["schema"], "modellens/usage@1")
            self.assertEqual(state["totals"]["attempts"], 4)

            snap = os.path.join(tmp, "snap.json")
            with redirect_stdout(io.StringIO()):
                rc = A.magpie_main([path, "--save", snap])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(snap))

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.magpie_main([path, "--compare", snap])
            self.assertEqual(rc, 0)
            self.assertIn("Since the previous snapshot", buf.getvalue())
            self.assertIn("no change", buf.getvalue())

    def test_magpie_missing_file_returns_2(self):
        missing = os.path.join(tempfile.gettempdir(), "no-such-magpie-usage.jsonl")
        with redirect_stdout(io.StringIO()):
            rc = A.magpie_main([missing])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
