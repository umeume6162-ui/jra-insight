import unittest
from datetime import datetime, timezone
from ri3_rebuild.daily import intent
from ri3_rebuild.scheduled import PhaseJournal, slot_at, marker_key
from ri3_rebuild.registry import Registry
from test_registry import FakeReader

class ScheduledTest(unittest.TestCase):
    def test_primary_and_recovery_same_nominal(self):
        at=datetime(2027,1,1,18,10,tzinfo=timezone.utc)
        self.assertEqual(slot_at("JRA",at),"2027-01-01T14:30:00Z")
        self.assertEqual(slot_at("NAR",at),"2027-01-01T15:30:00Z")
        self.assertEqual(slot_at("JRA",datetime(2027,1,2,3,tzinfo=timezone.utc)),"2027-01-01T14:30:00Z")
        self.assertEqual(slot_at("NAR",datetime(2027,1,1,15,tzinfo=timezone.utc)),"2026-12-31T15:30:00Z")
        env={"GITHUB_ACTIONS":"true","GITHUB_REF":"refs/heads/main","GITHUB_ACTOR":"owner","GITHUB_REPOSITORY_OWNER":"owner",
             "GITHUB_REPOSITORY":"owner/repo","GITHUB_WORKFLOW_REF":"owner/repo/.github/workflows/ri3-research-production.yml@refs/heads/main",
             "GITHUB_EVENT_NAME":"schedule"}
        self.assertEqual(intent(env,{"schedule":"10 18 * * *"}),"JRA")
        self.assertEqual(intent(env,{"schedule":"10 19 * * *"}),"NAR")
    def test_partial_recovery_no_duplicates_and_readback(self):
        reader=FakeReader(); j=PhaseJournal(Registry(reader)); n="2027-01-01T14:30:00Z"
        self.assertEqual(j.needed("JRA",n),{"daily":True,"legacy":True})
        j.save("JRA",n,"daily","123/1","30 14 * * *")
        self.assertEqual(j.needed("JRA",n),{"daily":False,"legacy":True})
        reader.lose=True
        j.save("JRA",n,"legacy","124/1","10 18 * * *")
        self.assertEqual(j.needed("JRA",n),{"daily":False,"legacy":False})
        j.save("JRA",n,"daily","125/1","30 14 * * *")
        self.assertEqual(reader.posts,2)
        self.assertEqual(j.needed("NAR","2027-01-01T15:30:00Z"),{"daily":True,"legacy":True})
        self.assertEqual(j.needed("JRA","2027-01-02T14:30:00Z"),{"daily":True,"legacy":True})
        reader.rows.append(reader.rows[-1][:])
        with self.assertRaises(ValueError): j.needed("JRA",n)
    def test_wrong_cron_and_nominal(self):
        j=PhaseJournal(Registry(FakeReader()))
        with self.assertRaises(ValueError): j.save("JRA","2027-01-01T14:30:00Z","daily","123/1","10 19 * * *")
        with self.assertRaises(ValueError): marker_key("JRA","2027-01-01T15:30:00Z","daily")
