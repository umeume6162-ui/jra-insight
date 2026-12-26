import hashlib
import json
import unittest
from jra_expert_frozen import evaluate

class ExpertFrozenTest(unittest.TestCase):
    def setUp(self):
        self.key = "2026-12-27-TEST-11"
        self.observed = "2026-12-26T09:00:00+09:00"
        self.post = "2026-12-27T15:40:00+09:00"
        self.after = "2026-12-27T16:00:00+09:00"
        self.card = self.row({"usage":"PRERACE_FIXTURE","card":{"race_id":self.key,"runners":[{"horse_number":n,"horse_name":str(n),"horse_id":str(n)} for n in range(1,5)]},"timing":{"race_id":self.key,"observed_completed_at":self.observed,"scheduled_post_at":self.post,"time_gate":"PASS_SCHEDULED_POST_ONLY"}},self.observed)
        self.frozen = dict(race_id=self.key, observed=self.observed, post=self.post, frozen_at="2026-12-26T10:00:00+09:00", outcome_accessed=False, payload_sha256=self.card[8], ranking=[2,1,4,3])
        self.final = {"race":{"レースID":self.key,"開催日":self.key[:10]},"runners":[{"馬番":n,"馬名":str(n),"馬ID":str(n),"着順":str(n)} for n in range(1,5)]}
    def row(self,payload,at):
        raw=json.dumps(payload)
        return [self.key,self.key[:10],"TEST","11","4","",at,raw,hashlib.sha256(raw.encode()).hexdigest()]
    def test_metrics(self):
        r=evaluate(self.frozen,self.card,self.row(self.final,self.after))
        self.assertEqual(r,dict(state="EVALUATED",top1_winner_hits=0,top3_winner_hits=1,top3_podium_members=2,top3_nonfinish_selections=0))
    def test_missing(self):
        self.assertEqual(evaluate(self.frozen,self.card)["state"],"MISSING_RESULT")
    def test_late_freeze(self):
        with self.assertRaises(ValueError):
            evaluate(dict(self.frozen,frozen_at=self.post),self.card)
    def test_duplicate(self):
        with self.assertRaises(ValueError):
            evaluate(dict(self.frozen,ranking=[1,1,3,4]),self.card)
    def test_hash(self):
        bad=self.card.copy();bad[8]="wrong"
        with self.assertRaises(ValueError):
            evaluate(self.frozen,bad)
    def test_early_result(self):
        with self.assertRaises(ValueError):
            evaluate(self.frozen,self.card,self.row(self.final,self.observed))
    def test_identity(self):
        self.final["runners"][0]["馬ID"]="wrong"
        self.assertEqual(evaluate(self.frozen,self.card,self.row(self.final,self.after))["state"],"IDENTITY_MISMATCH")
    def test_dead_heat(self):
        self.final["runners"][1]["着順"]="1"
        self.assertEqual(evaluate(self.frozen,self.card,self.row(self.final,self.after))["state"],"NONSTANDARD_PODIUM")

if __name__ == "__main__":
    unittest.main()
