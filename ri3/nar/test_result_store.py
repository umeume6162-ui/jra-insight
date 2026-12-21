"""Hermetic tests. Deliberately no Sheets credentials or live source requests."""
import copy
import hashlib
import json
import unittest
from unittest.mock import patch
import result_store as store


def fixture(number=1):
    key = f"NAR|2026-12-01|11|{number:02d}"
    url = ("https://www.keiba.go.jp/KeibaWeb/TodayRaceInfo/RaceMarkTable?"
           f"k_babaCode=11&k_raceDate=2026%2F12%2F01&k_raceNo={number}")
    data = {"race_id":key, "archive_sha256":"a"*64,
            "official_result":{"kind":"direct_verified_result","race_id":key,
                               "source_url":url,"sha256":"b"*64},
            "runners":[{"horse_number":1,"horse_name":"TEST",
                        "csv":{"馬番":"1","馬名":"TEST","競馬場":"水沢",
                               "競走年月日":"20261201","レース番号":str(number),"着順":"1"}}]}
    payload = json.dumps(data, ensure_ascii=False)
    return [key,"2026-12-01","11",str(number),"1",url,"2026-12-02T01:00:00+09:00",
            payload,hashlib.sha256(payload.encode()).hexdigest()]


class Fake:
    def __init__(self, mode="ok"):
        self.rows = [list(store.HEADER)]
        self.mode = mode
        self.posts = self.reads = 0

    def metadata(self):
        return [{"properties":{"title":store.TAB,"sheetId":0 if self.mode=="wrong" else store.TAB_ID}}]

    def request(self, method, path, **kwargs):
        if method == "GET":
            self.reads += 1
            if self.mode == "race" and self.reads == 2:
                self.rows.append(fixture(2))
            if self.mode == "offline" and self.posts:
                raise TimeoutError()
            return {"values":copy.deepcopy(self.rows)}
        assert method == "POST" and path == ":batchUpdate"
        req, = kwargs["json"]["requests"]
        append = req["appendCells"]
        assert append["sheetId"] == 73150004
        self.posts += 1
        if self.mode == "lost":
            raise TimeoutError()
        for cells in append["rows"]:
            self.rows.append([v["userEnteredValue"]["stringValue"] for v in cells["values"]])
        if self.mode == "duplicate":
            self.rows.append(self.rows[-1])
        if self.mode == "changed":
            self.rows.pop(1)
        if self.mode == "timeout":
            raise TimeoutError()


class Tests(unittest.TestCase):
    def test_locked(self):
        client = Fake()
        with self.assertRaises(ValueError):
            store.save(client, fixture())
        self.assertEqual(client.posts, 0)

    def test_write(self):
        row = fixture()
        with patch.object(store, "REVIEWED_ROWS", {store.fingerprint(row), store.fingerprint(fixture(2))}):
            for mode, receipt in [("ok","VERIFIED_SAVED"), ("timeout","VERIFIED_AFTER_UNKNOWN_RESPONSE")]:
                client = Fake(mode)
                self.assertEqual(store.save(client,row),receipt)
                self.assertEqual(store.save(client,row),"IDENTICAL_REPLAY")
                conflict = row.copy()
                conflict[6] = "2026-12-03T00:00:00+09:00"
                with self.assertRaises(ValueError):
                    store.save(client,conflict)
                self.assertEqual(client.posts,1)
            for mode in ("offline","lost","duplicate","changed","wrong","race"):
                client = Fake(mode)
                if mode == "changed":
                    client.rows.append(fixture(2))
                with self.assertRaises((RuntimeError,ValueError)):
                    store.save(client,row)
                self.assertEqual(client.posts,0 if mode in ("wrong","race") else 1)

    def test_archive_partition(self):
        first, second = fixture(1), fixture(2)
        pending, held = store.partition_archive_rows([first,second], [first])
        self.assertEqual(pending,[second])
        self.assertEqual(held,[first])
        with self.assertRaises(ValueError):
            store.partition_archive_rows([first,first], [])
        self.assertEqual(store.partition_archive_rows([], [first]), ([],[]))

    def test_quota_read_retry(self):
        client = Fake()
        with patch.object(store, "read", side_effect=[RuntimeError("Sheets GET HTTP 429"), [list(store.HEADER)]]) as read, patch("time.sleep") as sleep:
            self.assertEqual(store.read_with_backoff(client), [list(store.HEADER)])
            self.assertEqual(read.call_count, 2)
            sleep.assert_called_once_with(15)
        self.assertEqual(client.posts, 0)
        with patch.object(store, "read", side_effect=RuntimeError("Sheets GET HTTP 403")) as read:
            with self.assertRaises(RuntimeError):
                store.read_with_backoff(client)
            self.assertEqual(read.call_count, 1)

    def test_batch(self):
        rows = [fixture(1), fixture(2)]
        with patch.object(store, "REVIEWED_ROWS", {store.fingerprint(r) for r in rows}):
            for mode in ("ok","timeout"):
                client = Fake(mode)
                self.assertEqual(store.save_batch(client, rows)["saved"], 2)
                self.assertEqual(store.save_batch(client, rows)["replayed"], 2)
                self.assertEqual(client.posts, 1)
            for mode in ("lost","offline","duplicate","changed","wrong","race"):
                client = Fake(mode)
                with self.assertRaises((ValueError,RuntimeError)):
                    store.save_batch(client, rows)
                self.assertEqual(client.posts, 0 if mode in ("wrong","race") else 1)
            client = Fake()
            for invalid in ([rows[0],rows[0]], [rows[0],fixture(3)]):
                with self.assertRaises(ValueError):
                    store.save_batch(client, invalid)
            self.assertEqual(client.posts,0)

    def test_corruption(self):
        for i, value in [(0,"wrong"),(5,fixture(2)[5]),(6,"2026-11-29T00:00:00+09:00"),(8,"x")]:
            row = fixture()
            row[i] = value
            with self.assertRaises(ValueError):
                store.check_result(row)
        with self.assertRaises(ValueError):
            store.audit([["invalid header"]])


if __name__ == "__main__":
    unittest.main()
