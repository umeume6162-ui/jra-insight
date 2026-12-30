import unittest
from ri3_rebuild.registry import Registry, HEADER, TAB

class Response:
    def raise_for_status(self): pass

class FakeReader:
    base="fake"
    def __init__(self):
        self.rows=[HEADER[:]]; self.session=self; self.posts=0; self.lose=False
    def _get(self,url,params):
        from urllib.parse import unquote
        if url==self.base:
            return {"sheets":[{"properties":{"title":TAB,"hidden":True,"gridProperties":{"columnCount":5}}}]}
        cell=unquote(url).split("!")[-1]
        if cell=="A:C": return {"values":[row[:3] for row in self.rows]}
        if cell=="A1:E1": return {"values":[self.rows[0]]}
        n=int(cell.split(":")[0][1:])
        return {"values":[self.rows[n-1]]}
    def post(self,url,params,json,timeout):
        self.posts+=1; self.rows.extend(json["values"])
        if self.lose: raise TimeoutError
        return Response()

class RegistryTest(unittest.TestCase):
    def test_persistence_and_idempotence(self):
        reader=FakeReader()
        doc={"schema":"ri3.rebuild.retrospective.v1","usage":"RETROSPECTIVE_ONLY_NOT_PROSPECTIVE_VALIDATION","fits":{"horse":0.8}}
        self.assertIsNone(Registry(reader).latest())
        self.assertEqual(Registry(reader).save(doc),"CHECKPOINT_SAVED_READBACK_VERIFIED")
        self.assertEqual(Registry(reader).latest(),doc)
        self.assertEqual(Registry(reader).save(doc),"CHECKPOINT_ALREADY_VERIFIED")
        self.assertEqual(reader.posts,1)
        reader.lose=True
        other=dict(doc,fits={"horse":0.9})
        self.assertEqual(Registry(reader).save(other),"CHECKPOINT_SAVED_READBACK_VERIFIED")
        self.assertEqual(Registry(reader).latest(),other)
        self.assertEqual(reader.posts,2)
        reader.rows[-1][-1]="{}"
        with self.assertRaises((KeyError,ValueError)): Registry(reader).latest()
