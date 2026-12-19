"""Synthetic CI, no provider contact and no credentials."""
import unittest
from unittest.mock import patch
import bulletin
import result_store as store
from test_result_store import Fake, fixture


class TestBulletin(unittest.TestCase):
    def test_parse(self):
        source = ("競走成績表 2026年度 水沢競馬 12月9日\n 第 1 競走 TEST\n"
                  " 1  1  1 テスト 54.0 ★騎手  50.4   39.4\n 計 1 頭\n")
        with patch.object(bulletin, "NUMBERS", (1,)):
            self.assertEqual(bulletin.parse(source)[0][4],"1")
            for bad in (source.replace("12月","11月"),source.replace("計 1","計 2"),
                        source.replace("50.4","不明"),source+"\f"+source):
                with self.assertRaises(ValueError):
                    bulletin.parse(bad)

    def test_read_only_probe(self):
        source = ("競走成績表 2026年度 船橋競馬 12月7日\n 第 1 競走 TEST\n"
                  " 1  1  1 テスト 54.0 ★騎手  50.4   39.4\n 計 1 頭\n")
        expected = {1:(1,bulletin.roster_digest([("1","1","1","テスト","54.0","★","50.4")]))}
        good = bulletin.probe_text(source, expected)
        self.assertEqual(good["matched_races"],1)
        self.assertEqual(good["writes"],0)
        for bad in (source.replace("12月7日","12月8日"), source.replace("テスト","別馬"),
                    source.replace("計 1","計 2"), source+"\f"+source,
                    source.replace("50.4","不明"), source.replace("第 1","第 2")):
            result = bulletin.probe_text(bad,expected)
            self.assertEqual(result["matched_races"],0)
            self.assertEqual(result["writes"],0)
            self.assertTrue(result["held"])
        with self.assertRaises(ValueError):
            bulletin.fetch("https://example.com/other.pdf")
        with self.assertRaises(ValueError):
            bulletin.probe(b"not a PDF")

    def test_next_probe_profiles(self):
        for venue, races, runners in (("kasamatsu",9,96),("kanazawa",8,68)):
            header, expected = bulletin.NEXT_PROBE_CONFIG[venue]
            self.assertEqual(len(expected), races)
            self.assertEqual(sum(n for n, _ in expected.values()), runners)
            report = bulletin.compare_next_probe_text("", venue)
            self.assertEqual(report["writes"], 0)
            self.assertEqual(len(report["held"]), races)
        with self.assertRaises(KeyError):
            bulletin.compare_next_probe_text("", "unknown")

    def test_custom_probe_header(self):
        source = ("競走成績表 2026年度 笠松競馬 12月2日\n 第 1 競走 TEST\n"
                  " 1  1  1 テスト 54.0 ★騎手  50.4   39.4\n 計 1 頭\n")
        expected = {1:(1,bulletin.roster_digest([("1","1","1","テスト","54.0","★","50.4")]))}
        tokens = ("競走成績表", "2026年度", "笠松競馬", "12月2日")
        report, _ = bulletin.compare_probe_text(source, expected, header_tokens=tokens)
        self.assertEqual(report["matched_races"], 1)
        self.assertEqual(report["writes"], 0)
        self.assertEqual(bulletin.probe_text(source, expected)["held"], {1:"HEADER"})
        for bad in (source.replace("笠松競馬","金沢競馬"), source.replace("12月2日","12月3日")):
            report, _ = bulletin.compare_probe_text(bad, expected, header_tokens=tokens)
            self.assertEqual(report["held"], {1:"HEADER"})
        with self.assertRaises(ValueError):
            bulletin.compare_probe_text(source, expected, header_tokens=())

    def test_funabashi_row_and_no_write_gate(self):
        source = ("競走成績表 2026年度 船橋競馬 12月7日\n 第 1 競走 TEST\n"
                  " 1  1  1 テスト 54.0 ★騎手  50.4   39.4\n 計 1 頭\n")
        entries = bulletin.normalized_roster([("1","1","1","テスト","54.0","★","50.4")])
        with patch.object(bulletin,"PROBE_EXPECTED",{1:(1,bulletin.digest_roster(entries))}):
            report, matched = bulletin.compare_probe_text(source)
            self.assertEqual(report["matched_races"],1)
            row = bulletin.funabashi_row(1,matched[1])
            self.assertEqual(store.check_result(row),row[0])
            with self.assertRaises(ValueError):
                bulletin.funabashi_row(1,[])
            client = Fake()
            with self.assertRaises(ValueError):
                bulletin.run(client,b"changed",pause=0,extractor=bulletin.extract_funabashi)
            self.assertEqual(client.posts,0)
            with patch.object(store,"REVIEWED_ROWS",{store.fingerprint(row)}), patch("builtins.print"):
                bulletin.run(client,b"",pause=0,extractor=lambda _: [row])
                bulletin.run(client,b"",pause=0,extractor=lambda _: [row])
                self.assertEqual(client.posts,1)
            altered = row.copy()
            altered[6] = "2026-12-18T01:00:00+09:00"
            with self.assertRaises(ValueError):
                store.check_result(altered)
        with patch.object(bulletin,"FUNABASHI_PDF",bulletin.sha(b"%PDF-test")), patch("bulletin.subprocess.run") as convert:
            convert.return_value.stdout=source.encode()
            with self.assertRaises(ValueError):
                bulletin.extract_funabashi(b"%PDF-test")

    def test_next_acceptance(self):
        for venue in ("kasamatsu", "kanazawa"):
            entries = bulletin.normalized_roster([("1","1","1","テスト","54.0","★","50.4")])
            header, _ = bulletin.NEXT_PROBE_CONFIG[venue]
            config = {venue:(header,{1:(1,bulletin.digest_roster(entries))})}
            with patch.object(bulletin,"NEXT_PROBE_CONFIG",config):
                row = bulletin.next_row(venue,1,entries)
                self.assertEqual(store.check_result(row),row[0])
                with self.assertRaises(ValueError):
                    bulletin.next_row(venue,1,[])
                client = Fake()
                with self.assertRaises(ValueError):
                    bulletin.extract_next(b"changed",venue)
                # Even a structurally valid canonical row requires an independent
                # full-row fingerprint; a six-field roster digest alone is insufficient.
                with patch.object(store,"REVIEWED_ROWS",set()):
                    self.assertFalse(store.reviewed_row(row))
                    with self.assertRaises(ValueError):
                        bulletin.run(client,b"",pause=0,extractor=lambda _: [row])
                self.assertEqual(client.posts,0)
                with patch.object(bulletin,"NEXT_PROBE_CONFIG",{venue:(header,{1:(1,"0"*64)})}):
                    with self.assertRaises(ValueError):
                        bulletin.next_row(venue,1,entries)
                with patch.object(store,"REVIEWED_ROWS",{store.fingerprint(row)}), patch("builtins.print"):
                    self.assertTrue(store.reviewed_row(row))
                    bad = row.copy()
                    bad[6] = "2026-12-18T01:00:00+09:00"
                    self.assertFalse(store.reviewed_row(bad))
                    with self.assertRaises(ValueError):
                        bulletin.run(Fake(),b"",pause=0,extractor=lambda _: [bad])
                    for _ in range(2):
                        bulletin.run(client,b"",pause=0,extractor=lambda _: [row])
                self.assertEqual(client.posts,1)
                altered = row.copy()
                altered[6] = "2026-12-18T01:00:00+09:00"
                with self.assertRaises(ValueError):
                    store.check_result(altered)

    def test_digest(self):
        with self.assertRaises(ValueError):
            bulletin.extract(b"unreviewed")

    def test_stop_before_partial_write(self):
        client = Fake()
        rows = [fixture(1),fixture(2)]
        with patch.object(bulletin,"extract",return_value=rows), patch("builtins.print"):
            with patch.object(store,"REVIEWED_ROWS",{store.fingerprint(rows[0])}):
                with self.assertRaises(ValueError):
                    bulletin.run(client,b"",pause=0)
                self.assertEqual(client.posts,0)
            with patch.object(store,"REVIEWED_ROWS",set(map(store.fingerprint,rows))):
                for _ in range(2):
                    bulletin.run(client,b"",pause=0)
                self.assertEqual(client.posts,2)


if __name__ == "__main__":
    unittest.main()
