import unittest
from scripts.ec_observation import public_evidence_rows, latest_expected_scfi_release, annotate_public_evidence

class TestPublicEvidence(unittest.TestCase):
    def test_asof_validation_and_deduplication(self):
        base = dict(id="quote", kind="开舱", subject="MSK", period="W01", scope="Shanghai-Europe", min=5500, max=5530, unit="USD/FEU", level="研报转引", source="report", url="https://example.org/data", note="not transaction")
        manual = {"publicEvidence": [
            dict(base, publishedDate="2026-12-25"),
            dict(base, publishedDate="2026-12-25", min=5501),
            dict(base, id="future", publishedDate="2026-12-26"),
            dict(base, id="bad", publishedDate="2026-12-25", min=9000),
            dict(base, id="unsafe", publishedDate="2026-12-25", url="javascript:test"),
        ]}
        rows=public_evidence_rows(manual,"20261225")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["min"],5501)
        self.assertEqual(rows[0]["period"],"W01")
        self.assertEqual(rows[0]["level"],"研报转引")
        self.assertEqual(public_evidence_rows(manual,"20261224"),[])
    
    def test_scfi_holiday_calendar_and_stage(self):
        self.assertEqual(latest_expected_scfi_release("20261225"),"2026-12-25")
        self.assertEqual(latest_expected_scfi_release("20270101"),"2026-12-31")
        self.assertEqual(latest_expected_scfi_release("20270212"),"2027-02-04")
        stages={"stages":[dict(key="deal",status="filled",detail="proxy"),dict(key="load",value="15%",status="filled",detail="GCSP")]}
        annotate_public_evidence(stages,[],"20261225")
        self.assertEqual(stages["stages"][0]["status"],"warn")
        self.assertEqual(stages["stages"][1]["value"],"—")
    
    def test_qualitative_evidence_keeps_null(self):
        row = dict(id="notice", publishedDate="2026-12-24", kind="宣涨", subject="MSK", period="W02", scope="north Europe", min=None, max=None, unit="USD/FEU", level="官方公告", source="official", url="https://example.org/notice", note="amount unavailable")
        self.assertIsNone(public_evidence_rows({"publicEvidence":[row]},"20261225")[0]["min"])

if __name__=="__main__":
    unittest.main()
