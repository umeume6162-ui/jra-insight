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
        approved = {**a.load_receipts(), sha:{**a.receipt_for(a.APPROVED_SHA), "receipt":"FIXTURE-ONE"}}
        with patch.object(a,"load_receipts",return_value=approved), patch.object(a,"inspect_archive",capture):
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

    def test_multiple_receipts_and_validation(self):
        legacy = a.receipt_for(a.APPROVED_SHA)
        self.assertEqual(legacy["receipt"],"RI3-20261221-NAR-OWNER-PROVENANCE")
        self.assertEqual(legacy["filename"],"202612_1797699657_race.zip")
        raw = b"second approved fixture"
        digest = hashlib.sha256(raw).hexdigest()
        newer = {"receipt":"FIXTURE-TWO","filename":"202612_1799000000_race.zip",
                 "observed_at":"2026-12-24T20:00:00+09:00","source_url":legacy["source_url"]}
        approved = a.validate_receipts({"schema":"ri3.nar.owner-archive-receipts.v1","receipts":{
            a.APPROVED_SHA:legacy,digest:newer}})
        def csv(kind, **kw):
            return dict.fromkeys(HEADERS[kind],"") | {"競馬場":"佐賀","競走年月日":"20261223","レース番号":"1"} | kw
        p = {"race_id":"NAR|2026-12-23|32|01","roster_complete":True,
             "race":csv("racelist",頭数="1",レース名="TEST"),
             "runners":[csv("horselist",馬番="1",馬名="甲",着順="1")],
             "paybacks":[csv("payback",レース名="TEST",単勝組番="1",**{"単勝払戻金（円）":"100"})]}
        def capture(*args, **kwargs):
            self.assertEqual(kwargs["observed_at"].isoformat(),newer["observed_at"])
            kwargs["capture_sink"].append({"payload":p})
        with patch.object(a,"load_receipts",return_value=approved),patch.object(a,"inspect_archive",capture):
            rows,held = a.build_rows(newer["filename"],raw,digest)
            self.assertEqual((len(rows),held),(1,0))
            self.assertEqual(a.check_owner_row(rows[0]),p["race_id"])
            self.assertEqual(rows[0][6],newer["observed_at"])
            self.assertEqual(json.loads(rows[0][7])["owner_receipt"],newer["receipt"])
            self.assertEqual(a.receipt_for(a.APPROVED_SHA),legacy)
            for name, blob, sha in [(a.NAME,raw,digest),(newer["filename"],b"changed",digest),(newer["filename"],raw,"0"*64)]:
                with self.assertRaises(ValueError):
                    a.build_rows(name,blob,sha)
        for invalid in ({**newer,"source_url":"https://evil.example/"},
                        {**newer,"observed_at":"2026-12-24T20:00:00"},
                        {**newer,"receipt":legacy["receipt"]}):
            with self.assertRaises(ValueError):
                a.validate_receipts({"schema":"ri3.nar.owner-archive-receipts.v1","receipts":{a.APPROVED_SHA:legacy,digest:invalid}})

if __name__ == "__main__":
    unittest.main()
