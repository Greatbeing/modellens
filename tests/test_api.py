"""make_api.py turns published audits into the static API the site serves.

The badge and the per-gateway JSON are what other projects consume, so the
rules that decide which audit is "latest" and what colour a badge gets are
pinned here rather than left to whoever edits the script next.
"""
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import make_api  # noqa: E402


def audit(gateway, generated_at, alive, probed=10):
    return {
        "schema": "modellens/audit@1",
        "gateway": gateway,
        "generated_at": generated_at,
        "summary": {"advertised": probed, "probed": probed, "passes": 2,
                    "alive": alive, "alive_pct": round(alive / probed * 100, 1),
                    "never": probed - alive},
        "models": [],
    }


class BadgeColorTest(unittest.TestCase):
    def test_buckets(self):
        self.assertEqual(make_api.badge_color(100.0), "brightgreen")
        self.assertEqual(make_api.badge_color(90.0), "brightgreen")
        self.assertEqual(make_api.badge_color(89.9), "green")
        self.assertEqual(make_api.badge_color(75.0), "green")
        self.assertEqual(make_api.badge_color(60.0), "yellowgreen")
        self.assertEqual(make_api.badge_color(59.6), "yellow")
        self.assertEqual(make_api.badge_color(40.0), "yellow")
        self.assertEqual(make_api.badge_color(20.0), "orange")
        self.assertEqual(make_api.badge_color(0.0), "red")


class WriteApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.audits = os.path.join(self.tmp, "audits")
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.audits)

    def write(self, name, payload):
        with open(os.path.join(self.audits, name), "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def test_latest_audit_wins_per_gateway(self):
        self.write("old.json", audit("gw", "2026-12-01T00:00:00Z", alive=5))
        self.write("new.json", audit("gw", "2026-12-15T00:00:00Z", alive=8))
        payload = make_api.write_api(self.audits, self.out)
        self.assertEqual(len(payload["gateways"]), 1)  # one entry, not two files
        self.assertEqual(payload["gateways"][0]["alive"], 8)
        self.assertEqual(payload["gateways"][0]["generated_at"], "2026-12-15T00:00:00Z")

    def test_files_written_and_parseable(self):
        self.write("a.json", audit("gw", "2026-12-15T00:00:00Z", alive=8))
        make_api.write_api(self.audits, self.out)
        for rel in ("api/gw.json", "api/badge/gw.json", "api/gateways.json"):
            path = os.path.join(self.out, rel)
            self.assertTrue(os.path.exists(path), rel)
            with open(path, encoding="utf-8") as fh:
                json.load(fh)

    def test_badge_is_shields_endpoint_shape(self):
        self.write("a.json", audit("gw", "2026-12-15T00:00:00Z", alive=8))
        make_api.write_api(self.audits, self.out)
        with open(os.path.join(self.out, "api/badge/gw.json"), encoding="utf-8") as fh:
            badge = json.load(fh)
        self.assertEqual(badge["schemaVersion"], 1)
        self.assertEqual(badge["message"], "80% alive")
        self.assertEqual(badge["color"], "green")
        self.assertIn("label", badge)

    def test_index_lists_every_gateway(self):
        self.write("a.json", audit("alpha", "2026-12-15T00:00:00Z", alive=9))
        self.write("b.json", audit("beta", "2026-12-15T00:00:00Z", alive=1))
        payload = make_api.write_api(self.audits, self.out)
        self.assertEqual([g["gateway"] for g in payload["gateways"]], ["alpha", "beta"])
        self.assertEqual(payload["schema"], make_api.INDEX_SCHEMA)

    def test_unreadable_and_non_audit_files_are_skipped(self):
        self.write("a.json", audit("gw", "2026-12-15T00:00:00Z", alive=8))
        with open(os.path.join(self.audits, "broken.json"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        with open(os.path.join(self.audits, "other.json"), "w", encoding="utf-8") as fh:
            json.dump({"hello": "world"}, fh)
        payload = make_api.write_api(self.audits, self.out)
        self.assertEqual([g["gateway"] for g in payload["gateways"]], ["gw"])

    def test_empty_audits_dir_yields_empty_index(self):
        payload = make_api.write_api(self.audits, self.out)
        self.assertEqual(payload["gateways"], [])


if __name__ == "__main__":
    unittest.main()
