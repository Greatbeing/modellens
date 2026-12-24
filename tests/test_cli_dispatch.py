"""CLI dispatch tests: the top-level `modellens.py <command>` paths.

The command implementations are unit-tested directly; these tests cover the
argv dispatch added over time (checkup / magpie / doctor / verify) and catch
a missing import or a wrong branch in main().
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = os.path.join(ROOT, "modellens.py")


def _run(*args):
    return subprocess.run([sys.executable, ENTRY, *args], cwd=ROOT, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)


def _write_usage(tmp):
    path = os.path.join(tmp, "usage.jsonl")
    now = datetime.datetime.now(datetime.timezone.utc)
    with open(path, "w", encoding="utf-8") as fh:
        for i in range(6):
            fh.write(json.dumps({
                "t": (now - datetime.timedelta(minutes=5 * i)).isoformat(),
                "provider": "prov", "model": "m", "status": 200, "ms": 1000,
                "ttft_ms": 300, "in": 10, "out": 5, "agent": "dsh"}) + "\n")
    return path


class CliDispatchTest(unittest.TestCase):
    def test_checkup_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_usage(tmp)
            r = _run("checkup", path, "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            rep = json.loads(r.stdout)
            self.assertEqual(rep["schema"], "modellens/usage-report@1")
            self.assertIn("state", rep)
            self.assertIn("analysis", rep)

    def test_magpie_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_usage(tmp)
            r = _run("magpie", path, "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["schema"], "modellens/usage@1")

    def test_analyze_state_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_usage(tmp)
            r = _run("analyze", path, "--state", "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["schema"], "modellens/usage@1")

    def test_doctor_report(self):
        r = _run("doctor", os.path.join(ROOT, "audits", "magpie-2026-12.json"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ModelLens Gateway Health Report", r.stdout)
        self.assertIn("359 models advertised", r.stdout)

    def test_verify_eligibility_gate(self):
        r = _run("verify", os.path.join(ROOT, "audits", "magpie-2026-12.json"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("eligible", r.stdout)


if __name__ == "__main__":
    unittest.main()
