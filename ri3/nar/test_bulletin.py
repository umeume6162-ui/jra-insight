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
