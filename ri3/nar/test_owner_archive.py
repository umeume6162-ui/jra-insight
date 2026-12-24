import unittest
import hashlib
import json
from unittest.mock import patch
import owner_archive as a
from csv_intake import HEADERS

class OwnerTests(unittest.TestCase):
    def test_receipt(self):
        raw = b"fixture"
        sha = hashlib.sha256(raw).hexdigest()
        def csv(kind, **kw):
            return dict.fromkeys(HEADERS[kind],"") | {"競馬場":"帯広ば","競走年月日":"20261219","レース番号":"1"} | kw
        p = {"race_id":"NAR|2026-12-19|03|01","roster_complete":True,
             "race":csv("racelist",頭数="2",レース名="TEST"),
             "runners":[csv("horselist",馬番="1",馬名="甲",着順="1"),csv("horselist",馬番="2",馬名="乙",着順="1")],
             "paybacks":[csv("payback",レース名="TEST",単勝組番="1",**{"単勝払戻金（円）":"100"})]}
        def capture(*args, **kwargs):
            kwargs["capture_sink"].append({"payload":p})
        with patch.object(a,"APPROVED_SHA",sha), patch.object(a,"inspect_archive",capture):
            rows,held = a.build_rows(a.NAME,raw,sha)
            self.assertEqual((len(rows),held),(1,0))
            self.assertEqual(a.check_owner_row(rows[0]),p["race_id"])
            self.assertEqual(json.loads(rows[0][7])["runners"][1]["csv"]["着順"],"1")
            with self.assertRaises(ValueError):
                a.build_rows(a.NAME,raw,"0"*64)
            for label in ("出走取消","競走中止","競走除外","失格"):
                p["runners"][1].update({"着順":"","着差":label})
                accepted,held = a.build_rows(a.NAME,raw,sha)
                self.assertEqual((len(accepted),held),(1,0))
                self.assertEqual(json.loads(accepted[0][7])["runners"][1]["csv"]["着差"],label)
                self.assertEqual(json.loads(accepted[0][7])["runners"][1]["csv"]["着順"],"")
            p["runners"][1]["着差"]=""
            self.assertEqual(a.build_rows(a.NAME,raw,sha),([],1))
            p["runners"][1].update({"着順":"1","着差":""})
            p["runners"][0].update({"着順":"","着差":"競走取止め"})
            p["runners"][1].update({"着順":"","着差":"出走取消"})
            p["paybacks"][0]["単勝組番"] = ""
            accepted,held = a.build_rows(a.NAME,raw,sha)
            self.assertEqual((len(accepted),held),(1,0))
            self.assertEqual(json.loads(accepted[0][7])["race_disposition"],"CANCELLED")
            p["paybacks"][0]["単勝払戻金（円）"] = ""
            self.assertEqual(a.build_rows(a.NAME,raw,sha),([],1))
            p["paybacks"]=[]
            self.assertEqual(a.build_rows(a.NAME,raw,sha),([],1))

if __name__ == "__main__":
    unittest.main()
