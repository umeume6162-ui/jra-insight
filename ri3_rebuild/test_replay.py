import json, tempfile, unittest
from ri3_rebuild.core import Snapshot,digest
from ri3_rebuild.replay import replay
from ri3_rebuild.formal import make_row
from test_paired import jra,result
class ReplayTest(unittest.TestCase):
    def test_full_card_before_result_and_formal_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=tmp+"/test.db"; s=Snapshot(db)
            for domain in ("JRA","NAR"):
                for kind in ("PRERACE","RESULTS"):
                    rows=[]
                    if domain=="JRA":
                        row=jra() if kind=="PRERACE" else result()
                        p=json.loads(row[-2])
                        row[4]="5"
                        if kind=="RESULTS": p["runners"].append({"馬番":5,"馬名":"5","着順":"取消"})
                        else: p["card"]["runners"].append({"horse_number":5,"horse_name":"5","frame":5})
                        row[-2]=json.dumps(p);row[-1]=digest(row[-2]);rows=[row]
                    s.ingest("r",f"RI3_{domain}_{kind}",rows)
            s.close()
            m={"status":"CARD_ONLY_HOLDOUT_FITTED","train_end":"2025-12-31","fits":{}}
            doc=replay(db,"r",m)
            self.assertEqual(len(doc["cases"][0]["ranking"]),5)
            self.assertEqual(doc["cases"][0]["outcomes"][-1],[5,None])
            a=make_row(doc,"https://example.invalid");b=make_row(doc,"https://example.invalid")
            self.assertEqual(len(a),13);self.assertEqual(a[0],a[12]);self.assertEqual(a[0],b[0])
