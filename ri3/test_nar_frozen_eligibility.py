import hashlib
import json
import unittest
from nar_frozen_eligibility import classify

class EligibilityTest(unittest.TestCase):
    def row(self, **changes):
        key = "NAR|2026-12-21|03|01"
        p = dict(race_id=key, research_eligible=False, direct_provider_acquisition_proven=False,
                 capture={"payload":dict(race_id=key,banei=True,prerace_observation_proven=False,
                                         result_fields_present=False,roster_complete=True)})
        p.update(changes)
        raw=json.dumps(p)
        return [key,"2026-12-21","03","01","9","","2026-12-20T18:50:37+09:00",raw,hashlib.sha256(raw.encode()).hexdigest()]
    def test_limited(self):
        self.assertEqual(classify(self.row()),dict(state="LIMITED_RECEIPT",discipline="BANEI",prospective_evaluation_allowed=False))
    def test_flat_unknown(self):
        self.assertEqual(classify(self.row(capture={}))["discipline"],"UNKNOWN_OR_FLAT")
    def test_no_unverified_promotion(self):
        row=self.row(research_eligible=True,direct_provider_acquisition_proven=True,capture={"payload":dict(prerace_observation_proven=True,result_fields_present=False,roster_complete=True)})
        self.assertEqual(classify(row)["state"],"TIMING_ADAPTER_REQUIRED")
        self.assertFalse(classify(row)["prospective_evaluation_allowed"])
    def test_hash(self):
        row=self.row();row[8]="wrong"
        with self.assertRaises(ValueError): classify(row)
    def test_identity(self):
        with self.assertRaises(ValueError): classify(self.row(race_id="wrong"))
    def test_capture_identity(self):
        with self.assertRaises(ValueError): classify(self.row(capture={"payload":{"race_id":"wrong"}}))

if __name__ == "__main__":
    unittest.main()
