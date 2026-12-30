import json
import unittest
from ri3_rebuild.paired import pair,card

def row(p):
    return ["race","2026-01-01","track","1","4","source","observed",json.dumps(p),"hash"]
def jra():
    return row({"usage":"PRERACE_PRIOR_DAY_ONLY","card":{"race_id":"race","course_text":"芝 1,600メートル","runners":[{"horse_number":i,"horse_name":str(i),"frame":i} for i in range(1,5)]}})
def result():
    return row({"race":{"レースID":"race","距離m":"9999"},"runners":[{"馬番":i,"馬名":str(i),"着順":i,"斤量":"9999","騎手名":"RESULT_ONLY"} for i in range(1,5)]})
class PairTest(unittest.TestCase):
    def test_no_result_features(self):
        rows,_=pair("JRA",jra(),result())
        self.assertEqual(len(rows),4)
        self.assertEqual(rows[0]["features"]["distance"],"1600")
        self.assertNotIn("weight",rows[0]["features"])
        self.assertNotIn("jockey_label",rows[0]["features"])
    def test_name_mismatch(self):
        r=result();p=json.loads(r[-2]);p["runners"][0]["馬名"]="different";r[-2]=json.dumps(p)
        with self.assertRaises(ValueError): pair("JRA",jra(),r)
    def test_nar_owner_receipt_no_independent_proof(self):
        p={"race_id":"race","acceptance_approval":"approved","capture":{"payload":{"race_id":"race","roster_complete":True,"result_fields_present":False,"race":{},"runners":[{"馬番":i,"馬名":str(i)} for i in range(1,5)]}}}
        self.assertEqual(len(card("NAR",row(p))),4)
        p["capture"]["payload"]["runners"][0]["着順"]="1"
        with self.assertRaises(ValueError): card("NAR",row(p))
