import unittest
from unittest.mock import patch
import prerace_store as s

class Fake:
    def __init__(self):
        self.rows=[list(s.HEADER)]
        self.posts=0
    def metadata(self):
        return [{"properties":{"title":s.TAB,"sheetId":s.TAB_ID}}]
    def request(self,method,path,**kw):
        if method=="GET":
            return {"values":[r.copy() for r in self.rows]}
        self.posts+=1
        req=kw["json"]["requests"][0]["appendCells"]
        assert req["sheetId"]==s.TAB_ID
        self.rows.extend([[v["userEnteredValue"]["stringValue"] for v in r["values"]] for r in req["rows"]])
        return {}

class StoreTests(unittest.TestCase):
    def test_append_replay_conflict(self):
        c=Fake()
        row=["key"]+["x"]*8
        with patch.object(s,"check_prerace",side_effect=lambda r:r[0]):
            self.assertEqual(s.save_batch(c,[row]),1)
            self.assertEqual(s.save_batch(c,[row]),0)
            with self.assertRaises(ValueError):
                s.save_batch(c,[row[:-1]+["changed"]])
            self.assertEqual(c.posts,1)
    def test_wrong_tab(self):
        c=Fake()
        with patch.object(c,"metadata",return_value=[]):
            with self.assertRaises(ValueError):
                s.read(c)
        self.assertEqual(c.posts,0)
    def test_unknown_post(self):
        c=Fake()
        original=c.request
        def request(method,path,**kw):
            result=original(method,path,**kw)
            if method=="POST":
                raise RuntimeError("unknown response")
            return result
        with patch.object(c,"request",side_effect=request), patch.object(s,"check_prerace",side_effect=lambda r:r[0]):
            self.assertEqual(s.save_batch(c,[["key"]+["x"]*8]),1)
            self.assertEqual(c.posts,1)
if __name__=="__main__":
    unittest.main()
