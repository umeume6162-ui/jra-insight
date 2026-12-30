import unittest
from ri3_rebuild.daily import intent, ACCEPTANCE, Receipts, record
from ri3_rebuild.registry import Registry
from test_registry import FakeReader

class DailyTest(unittest.TestCase):
    def test_current_schedule_gate(self):
        env={"GITHUB_ACTIONS":"true","GITHUB_REF":"refs/heads/main","GITHUB_ACTOR":"owner","GITHUB_REPOSITORY_OWNER":"owner",
             "GITHUB_REPOSITORY":"owner/repo","GITHUB_WORKFLOW_REF":"owner/repo/.github/workflows/ri3-research-production.yml@refs/heads/main",
             "GITHUB_EVENT_NAME":"schedule","GITHUB_SHA":"abc"}
        self.assertEqual(intent(env,{"schedule":"30 14 * * *"}),"JRA")
        self.assertEqual(intent(env,{"schedule":"30 15 * * *"}),"NAR")
        with self.assertRaises(KeyError): intent(env,{"schedule":"0 0 * * *"})
        with self.assertRaises(ValueError): intent(dict(env,GITHUB_ACTOR="other"),{"schedule":"30 14 * * *"})
        with self.assertRaises(ValueError): intent(dict(env,GITHUB_WORKFLOW_REF="other"),{"schedule":"30 14 * * *"})
        env["GITHUB_EVENT_NAME"]="push"
        event={"ref":"refs/heads/main","after":"abc","head_commit":{"message":ACCEPTANCE}}
        self.assertEqual(intent(env,event),"ACCEPTANCE")
        with self.assertRaises(ValueError): intent(env,dict(event,after="wrong"))
    def test_receipt_once_and_readback(self):
        reader=FakeReader(); rr=Receipts(Registry(reader))
        record(rr,"JRA","123/1",{},{"research":"test"},"COMPLETE")
        record(rr,"JRA","123/1",{},{"research":"test"},"COMPLETE")
        self.assertEqual(reader.posts,1)
        self.assertEqual(rr.last()["slot"],"JRA")
