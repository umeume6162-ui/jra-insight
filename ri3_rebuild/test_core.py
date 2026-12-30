import tempfile
import unittest
from pathlib import Path
from ri3_rebuild.core import TABLES, Snapshot, digest, run_snapshot

def row(key="synthetic",payload='{"race":{}}'):
    return [key,"2026-01-01","SYNTHETIC","1","2","https://example.invalid","2026-01-01T00:00:00+09:00",payload,digest(payload)]

class CoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"private.sqlite"
    def tearDown(self):
        self.tmp.cleanup()
    def test_independent_durable_receipt_and_idempotency(self):
        with self.tmp:
            p=Snapshot(self.path)
            self.assertEqual(p.ingest("1",TABLES[0],[row()])["races"],1)
            p.close()
            p=Snapshot(self.path)
            self.assertEqual(p.ingest("1",TABLES[0],[row()])["races"],1)
            self.assertEqual(p.db.execute("SELECT count(*) FROM versions").fetchone()[0],1)
            self.assertEqual(p.db.execute("SELECT status FROM snapshots").fetchone()[0],"STAGED_VERIFIED")
            p.close()
    def test_changed_version_preserves_prior(self):
        p=Snapshot(self.path)
        p.ingest("1",TABLES[0],[row()])
        p.ingest("2",TABLES[0],[row(payload='{"race":{"changed":true}}')])
        self.assertEqual(p.db.execute("SELECT count(*) FROM versions").fetchone()[0],2)
        p.close()
    def test_rejected_hash_and_conflict(self):
        p=Snapshot(self.path)
        invalid=row("invalid");invalid[-1]="bad"
        info=p.ingest("1",TABLES[0],[row(),row(payload='{"x":2}'),invalid])
        self.assertEqual((info["races"],info["rejected"],info["conflicts"]),(0,1,1))
        p.close()
    def test_partial_read_not_marked_complete_other_tables_continue(self):
        def reader(tab):
            yield row()
            if tab==TABLES[0]:
                raise PermissionError("synthetic")
        result=run_snapshot(reader,self.path,"1")
        self.assertEqual(result[TABLES[0]]["status"],"FAILED")
        self.assertTrue(all(result[t]["status"]=="STAGED_VERIFIED" for t in TABLES[1:]))
        p=Snapshot(self.path)
        self.assertEqual(p.db.execute("SELECT count(*) FROM snapshots").fetchone()[0],3)
        p.close()
    def test_prerace_and_result_are_separate(self):
        result=run_snapshot(lambda _: [row()],self.path,"1")
        self.assertEqual(len(result),4)
        p=Snapshot(self.path)
        self.assertEqual(p.db.execute("SELECT count(*) FROM versions").fetchone()[0],4)
        p.close()

if __name__=="__main__":
    unittest.main()
