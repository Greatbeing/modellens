import io
import json
import os
import unittest
from contextlib import redirect_stdout

import modellens_doctor as D

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIT = os.path.join(ROOT, "audits", "magpie-2026-12.json")


class DoctorReportTest(unittest.TestCase):
    def test_report_numbers_match_the_published_audit(self):
        with open(AUDIT, encoding="utf-8") as fh:
            doc = json.load(fh)
        rep = D.build_report(doc, now=1_800_000_000.0)
        self.assertEqual(rep["schema"], "modellens/doctor@1")
        self.assertEqual((rep["advertised"], rep["responded"], rep["passed_streaming"],
                          rep["failed_chat"]), (359, 214, 201, 145))
        att = {a["kind"]: a["count"] for a in rep["attention"]}
        self.assertEqual(att["quota_or_rate_limit"], 27)
        self.assertEqual(att["payment_required"], 25)
        self.assertEqual(att["no_stream_check"], 13)
        self.assertIn("Review provider quotas", rep["recommendations"])
        self.assertIn("Verify streaming before enabling stream-only clients",
                      rep["recommendations"])

    def test_text_report_reads_like_the_concept(self):
        with open(AUDIT, encoding="utf-8") as fh:
            doc = json.load(fh)
        text = D.render(D.build_report(doc, now=1_800_000_000.0))
        for line in ("ModelLens Gateway Health Report", "359 models advertised",
                     "214 models responded", "201 models passed streaming",
                     "145 models failed both chat attempts", "Attention required:",
                     "Recommendations:", "27 quota or rate-limit failures",
                     "25 payment-required failures",
                     "13 responders without a successful stream check"):
            self.assertIn(line, text)

    def test_doctor_cli_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = D.doctor_main([AUDIT, "--json"])
        self.assertEqual(rc, 0)
        rep = json.loads(buf.getvalue())
        self.assertEqual(rep["schema"], "modellens/doctor@1")

    def test_doctor_missing_or_bad_file_returns_2(self):
        with redirect_stdout(io.StringIO()):
            rc = D.doctor_main([os.path.join(ROOT, "no-such-audit.json")])
        self.assertEqual(rc, 2)
        with redirect_stdout(io.StringIO()):
            rc = D.doctor_main([os.path.join(ROOT, "pyproject.toml")])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
