import hashlib
import json
import unittest
from jra_expert_frozen import evaluate, evaluate_research_rows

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

    def research_rows(self):
        original = "RI3-TEST-EXPERT-FROZEN-V1"
        record = "RI3-TEST-EXPERT-STRUCTURED-V1"
        a = [""] * 13
        a[0] = a[12] = original
        a[1] = "2026-12-26"
        a[5] = "原本SHA " + self.card[8] + "。"
        a[6] = "順位・点数: 2:90,1:85,4:80,3:75。"
        b = [""] * 18
        b[0] = b[12] = record
        b[1] = a[1]
        b[17] = json.dumps(self.frozen)
        return [a,b], record

    def test_research_preflight(self):
        rows, record = self.research_rows()
        r = evaluate_research_rows(rows,record,self.card)
        self.assertTrue(r["input_verified"])
        self.assertEqual(r["state"],"MISSING_RESULT")

    def test_research_result(self):
        rows, record = self.research_rows()
        r = evaluate_research_rows(rows,record,self.card,self.row(self.final,self.after))
        self.assertEqual(r["state"],"EVALUATED")
        self.assertEqual(r["top3_podium_members"],2)

    def test_research_changed_order(self):
        rows, record = self.research_rows()
        rows[1][17] = json.dumps(dict(self.frozen,ranking=[1,2,4,3]))
        with self.assertRaises(ValueError):
            evaluate_research_rows(rows,record,self.card)

    def test_research_missing_or_duplicate(self):
        rows, record = self.research_rows()
        for invalid in (rows[1:],rows+rows[:1],rows+rows[1:]):
            with self.assertRaises(ValueError):
                evaluate_research_rows(invalid,record,self.card)

    def test_research_source_hash(self):
        rows, record = self.research_rows()
        rows[0][5] = "原本SHA " + "0"*64 + "。"
        with self.assertRaises(ValueError):
            evaluate_research_rows(rows,record,self.card)

    def test_research_wrong_link(self):
        rows, record = self.research_rows()
        rows[0][12] = "OTHER"
        with self.assertRaises(ValueError):
            evaluate_research_rows(rows,record,self.card)

if __name__ == "__main__":
    unittest.main()

