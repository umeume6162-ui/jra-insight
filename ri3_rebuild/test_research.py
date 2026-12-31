import json, tempfile, unittest
from pathlib import Path
from ri3_rebuild.core import digest, run_snapshot, TABLES, canonical
from ri3_rebuild.research import trial, records_for_run,normalize, select_common_split

def race(domain,day):
    k=f'{domain}-{day}'
    horses=[]
    for n in range(1,6):
        h={"馬番":str(n),"馬名":f"synthetic{n}","着順":str(n),"枠番":str(n)}
        horses.append({"csv":h,"horse_number":n,"horse_name":h["馬名"]} if domain=="NAR" else h)
    payload=canonical({"race":{"レースID":k},"runners":horses})
    return [k,day,"SYNTHETIC","1","5","https://example.invalid",day+"T00:00:00+09:00",payload,digest(payload)]

class ResearchTest(unittest.TestCase):
    def test_full_cycle_and_snapshot_membership(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"private.sqlite"
            dates=[f"2026-01-{n:02d}" for n in range(1,11)]
            def reader(tab):
                domain=tab.split("_")[1]
                return [race(domain,d) for d in dates] if tab.endswith("RESULTS") else []
            run_snapshot(reader,path,"1")
            active,coverage=records_for_run(path,"1")
            self.assertEqual(len(active),100)
            result=trial(path,"1")
            self.assertLess(result["train_end"],result["holdout_start"])
            self.assertEqual(result["training_rows"],70)
            self.assertEqual(result["validation"]["NAR"]["runners"],15)
            self.assertEqual(result["validation"]["JRA"]["runners"],15)
            self.assertEqual(trial(path,"1"),result)
            # A later snapshot must not inherit previous excluded/absent races.
            run_snapshot(lambda tab:reader(tab)[:1],path,"2")
            self.assertEqual(len(records_for_run(path,"2")[0]),10)
    def test_asymmetric_history_common_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"private.sqlite"
            from datetime import date,timedelta
            nar=[(date(2026,1,1)+timedelta(days=i)).isoformat() for i in range(365)]
            jra=[f"2026-{m:02d}-{d:02d}" for m in range(10,13) for d in (1,15)]
            def reader(tab):
                domain=tab.split("_")[1]
                return [race(domain,d) for d in (nar if domain=="NAR" else jra)] if tab.endswith("RESULTS") else []
            # The global 70% cut falls before the short domain begins.
            data=[{"domain":"NAR","date":d} for d in nar]+[{"domain":"JRA","date":d} for d in jra]
            cut=select_common_split(data)
            for domain in ("JRA","NAR"):
                self.assertTrue(any(r["domain"]==domain and r["date"]<cut for r in data))
                self.assertTrue(any(r["domain"]==domain and r["date"]>=cut for r in data))
            run_snapshot(reader,path,"1")
            result=trial(path,"1")
            self.assertLess(result["train_end"],result["holdout_start"])
            self.assertEqual(result["split"],cut)
            self.assertEqual(result["training_rows"]+sum(v["runners"] for v in result["validation"].values()),5*(len(nar)+len(jra)))
    def test_no_shared_cut_is_rejected(self):
        with self.assertRaises(ValueError):
            select_common_split([{"domain":domain,"date":day} for domain,days in
                (("NAR",["2026-01-01","2026-01-02"]),("JRA",["2026-02-01","2026-02-02"])) for day in days])
    def test_cancelled_no_label(self):
        row=race("JRA","2026-01-01")
        p=json.loads(row[7]);p["runners"][0]["着順"]="取消"
        row[7]=canonical(p)
        normalized,excluded=normalize("JRA",row)
        self.assertEqual(normalized,[])
        self.assertEqual(excluded,5)
    def test_result_payoff_fields_not_features(self):
        row=race("JRA","2026-01-01")
        p=json.loads(row[7]);p["runners"][0]["人気"]="1";p["runners"][0]["上がり3F"]="34.2"
        row[7]=canonical(p)
        rows,_=normalize("JRA",row)
        self.assertNotIn("人気",rows[0]["features"]);self.assertNotIn("上がり3F",rows[0]["features"])
        self.assertNotIn("着順",rows[0]["features"])

if __name__=="__main__":unittest.main()
