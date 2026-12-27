import unittest
import csv
import io
import zipfile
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

    def test_same_day_completed_results_real_zip(self):
        # Monthly ZIP may mix past, completed same-day, unfinished and future races.
        # The fixture exercises the actual CSV decoder and both result gates.
        data = {kind: [] for kind in HEADERS}
        def add(day, number, *, cancelled=False, missing_rank=False, missing_payout=False, missing_runner=False):
            def row(kind, **fields):
                values = dict.fromkeys(HEADERS[kind], "") | {
                    "競馬場":"大井", "競走年月日":day, "レース番号":str(number)} | fields
                data[kind].append([values[h] for h in HEADERS[kind]])
            row("racelist", 頭数="2", レース名="TEST", 発走時刻="1200")
            row("horselist", 馬番="1", 馬名="甲", 着順="" if cancelled else "1",
                着差="競走取止め" if cancelled else "")
            if not missing_runner:
                row("horselist", 馬番="2", 馬名="乙",
                    着順="" if cancelled or missing_rank else "2",
                    着差="出走取消" if cancelled else "")
            if not missing_payout:
                row("payback", レース名="TEST", 単勝組番="" if cancelled else "1",
                    **{"単勝払戻金（円）":"100"})
        add("20261223", 1)
        add("20261224", 1)
        add("20261224", 2, cancelled=True)
        add("20261224", 3, missing_rank=True)
        add("20261224", 4, missing_payout=True)
        add("20261224", 5, missing_runner=True)
        add("20261225", 1)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for kind, rows in data.items():
                contents = io.StringIO(newline="")
                writer = csv.writer(contents)
                writer.writerow(HEADERS[kind])
                writer.writerows(rows)
                archive.writestr("202612_" + kind + ".csv", contents.getvalue().encode("utf-8-sig"))
        raw = out.getvalue()
        digest = hashlib.sha256(raw).hexdigest()
        receipt = {"receipt":"SAME-DAY-FIXTURE", "filename":"202612_1799000000_race.zip",
                   "source_url":a.SOURCE, "observed_at":"2026-12-24T20:00:00+09:00"}
        approved = a.validate_receipts({"schema":"ri3.nar.owner-archive-receipts.v1",
                                        "receipts":{a.APPROVED_SHA:a.receipt_for(a.APPROVED_SHA),digest:receipt}})
        with patch.object(a,"load_receipts",return_value=approved):
            rows, held = a.build_rows(receipt["filename"], raw, digest)
            self.assertEqual((len(rows),held),(3,4))
            self.assertEqual([r[0] for r in rows],[
                "NAR|2026-12-23|20|01","NAR|2026-12-24|20|01","NAR|2026-12-24|20|02"])
            for r in rows:
                self.assertEqual(a.check_owner_row(r),r[0])
                self.assertEqual(r[6],receipt["observed_at"])
                self.assertIs(json.loads(r[7])["direct_provider_acquisition_proven"],False)
            self.assertEqual(json.loads(rows[2][7])["race_disposition"],"CANCELLED")
            # A direct future-date row must still be rejected even with a plausible payout.
            future = rows[1].copy()
            future[0] = future[0].replace("2026-12-24","2026-12-25")
            future[1] = "2026-12-25"
            payload = json.loads(future[7])
            payload["race_id"] = future[0]
            for csv_row in [payload["race"], *payload["paybacks"], *(r["csv"] for r in payload["runners"])]:
                csv_row["競走年月日"] = "20261225"
            future[7] = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",",":"))
            future[8] = hashlib.sha256(future[7].encode()).hexdigest()
            with self.assertRaisesRegex(ValueError,"owner receipt mismatch"):
                a.check_owner_row(future)

    def test_daily_completed_results_real_zip(self):
        period = "20261227"
        name = period + "_1798350000_race.zip"
        data = {kind: [] for kind in HEADERS}
        def add(kind, number, **fields):
            values = dict.fromkeys(HEADERS[kind], "") | {
                "競馬場":"水沢", "競走年月日":period, "レース番号":str(number)} | fields
            data[kind].append([values[h] for h in HEADERS[kind]])
        for number in (1, 2, 3):
            add("racelist", number, 頭数="2", レース名="TEST", 発走時刻="1200")
            add("horselist", number, 馬番="1", 馬名="甲", 着順="1" if number != 2 else "")
            add("horselist", number, 馬番="2", 馬名="乙", 着順="2" if number != 2 else "")
            if number == 1:
                add("payback", number, レース名="TEST", 単勝組番="1", **{"単勝払戻金（円）":"100"})
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for kind, rows in data.items():
                contents = io.StringIO(newline="")
                writer = csv.writer(contents)
                writer.writerow(HEADERS[kind])
                writer.writerows(rows)
                archive.writestr(period + "_" + kind + ".csv", contents.getvalue().encode("utf-8-sig"))
        raw = out.getvalue()
        digest = hashlib.sha256(raw).hexdigest()
        daily = {"receipt":"DAILY-FIXTURE", "filename":name,
                 "observed_at":"2026-12-27T21:00:00+09:00",
                 "source_url":"https://www.keiba.go.jp/KeibaWeb/TodayRaceInfo/TodayRaceInfoTop"}
        def validate(receipt):
            return a.validate_receipts({"schema":"ri3.nar.owner-archive-receipts.v1",
                       "receipts":{**a.load_receipts(),digest:receipt}})
        approved = validate(daily)
        self.assertIn(digest, validate(dict(daily, source_url=daily["source_url"]+"?vm=r")))
        for bad in (dict(daily, source_url=a.SOURCE),
                    dict(daily, observed_at="2026-12-26T21:00:00+09:00"),
                    dict(daily, source_url=daily["source_url"]+"?unknown=1")):
            with self.assertRaises(ValueError):
                validate(bad)
        with patch.object(a,"load_receipts",return_value=approved):
            rows, held = a.build_rows(name, raw, digest)
            self.assertEqual((len(rows),held),(1,2))
            self.assertEqual(a.check_owner_row(rows[0]),rows[0][0])
            self.assertEqual(rows[0][5],daily["source_url"])
            self.assertIs(json.loads(rows[0][7])["direct_provider_acquisition_proven"],False)
            wrong = rows[0].copy()
            wrong[0] = wrong[0].replace("2026-12-27","2026-12-26")
            wrong[1] = "2026-12-26"
            payload = json.loads(wrong[7])
            payload["race_id"] = wrong[0]
            for info in [payload["race"], *payload["paybacks"], *(r["csv"] for r in payload["runners"])]:
                info["競走年月日"] = "20261226"
            wrong[7] = json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"))
            wrong[8] = hashlib.sha256(wrong[7].encode()).hexdigest()
            with self.assertRaisesRegex(ValueError,"daily archive row date mismatch"):
                a.check_owner_row(wrong)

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
