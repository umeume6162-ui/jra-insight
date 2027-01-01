import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from ri3_rebuild.recovery import fallback_intent, fallback_window, scheduled_started, complete_list, public_candidates
from ri3_rebuild.scheduled import PhaseJournal
from ri3_rebuild.registry import Registry
from test_registry import FakeReader

N="2027-01-01T14:30:00Z"
def at(h,m=0,day=1):
    return datetime(2027,1,day,h,m,tzinfo=timezone.utc)
def event():
    return {"action":"completed","workflow_run":{
        "id":123,"name":"RI3 independent JRA intake","workflow_id":455131184,
        "event":"schedule","head_branch":"main","head_repository":{"full_name":"owner/repo"},
        "actor":{"login":"owner"},"status":"completed","conclusion":"success"}}
def env():
    return {"GITHUB_REPOSITORY":"owner/repo","GITHUB_REPOSITORY_OWNER":"owner",
      "GITHUB_ACTOR":"owner","GITHUB_ACTIONS":"true","GITHUB_REF":"refs/heads/main",
      "GITHUB_EVENT_NAME":"workflow_run","RI3_RECOVERY_SLOT":"JRA",
      "GITHUB_WORKFLOW_REF":"owner/repo/.github/workflows/ri3-research-production.yml@refs/heads/main"}
def run(title,created=N):
    return {"path":".github/workflows/ri3-research-production.yml","event":"schedule",
            "display_title":title,"created_at":created}

class RecoveryTest(unittest.TestCase):
    def test_only_owner_successful_scheduled_main_intake(self):
        self.assertEqual(fallback_intent(env(),event()),"JRA")
        self.assertEqual(fallback_intent({**env(),"RI3_RECOVERY_SLOT":"NAR"},event()),"NAR")
        for k,v in [("event","pull_request"),("conclusion","failure"),("head_branch","fork"),
                    ("head_repository",{"full_name":"attacker/repo"}),("actor",{"login":"attacker"}),
                    ("workflow_id",0),("status","in_progress")]:
            e=event();e["workflow_run"][k]=v
            with self.assertRaises(ValueError): fallback_intent(env(),e)
        for k,v in [("GITHUB_ACTOR","other"),("GITHUB_REF","refs/heads/other"),
                    ("RI3_RECOVERY_SLOT","ANY"),("GITHUB_WORKFLOW_REF","other")]:
            with self.assertRaises(ValueError): fallback_intent({**env(),k:v},event())
    def test_grace_and_next_primary(self):
        self.assertFalse(fallback_window(at(19,39),at(19,35)))
        self.assertTrue(fallback_window(at(23,50),at(23,40)))
        self.assertTrue(fallback_window(at(8,0,2),at(23,40)))
        self.assertFalse(fallback_window(at(14,30,2),at(23,40)))
        self.assertFalse(fallback_window(at(23,50),at(19,39)))
    def test_known_and_unknown_runs(self):
        self.assertFalse(scheduled_started([],"JRA",N))
        self.assertTrue(scheduled_started([run("RI3 scheduled: 30 14 * * *")],"JRA",N))
        self.assertTrue(scheduled_started([run("RI3 scheduled: 10 18 * * *")],"JRA",N))
        self.assertFalse(scheduled_started([run("RI3 scheduled: 30 15 * * *")],"JRA",N))
        self.assertTrue(scheduled_started([run("old generic title")],"JRA",N))
        self.assertFalse(scheduled_started([run("old title","2026-12-31T14:30:00Z")],"JRA",N))
        with self.assertRaises(ValueError): complete_list({"total_count":2,"workflow_runs":[{}]},"workflow_runs")
    def test_public_gate_excludes_outside_window_without_api(self):
        e=event(); e["workflow_run"]["updated_at"]="2027-01-01T19:39:00Z"
        with patch("ri3_rebuild.recovery.public_get") as get:
            self.assertEqual(public_candidates(env(),e,at(19,39)),())
            get.assert_not_called()
    def test_public_gate_excludes_already_started_and_incomplete_evidence(self):
        e=event(); e["workflow_run"]["updated_at"]="2027-01-01T23:40:00Z"
        jobs={"total_count":1,"jobs":[{"name":"scheduled","conclusion":"success"}]}
        j=run("RI3 scheduled: 30 14 * * *")
        n=run("RI3 scheduled: 30 15 * * *","2027-01-01T15:30:00Z")
        both={"total_count":2,"workflow_runs":[j,n]}
        only_n={"total_count":1,"workflow_runs":[n]}
        with patch("ri3_rebuild.recovery.public_get",side_effect=[jobs,both,only_n]):
            self.assertEqual(public_candidates(env(),e,at(23,50)),())
        empty={"total_count":0,"workflow_runs":[]}
        with patch("ri3_rebuild.recovery.public_get",side_effect=[jobs,empty,empty]):
            self.assertEqual(public_candidates(env(),e,at(23,50)),("JRA","NAR"))
        with patch("ri3_rebuild.recovery.public_get",side_effect=[jobs,{"total_count":1,"workflow_runs":[]}]):
            with self.assertRaises(ValueError): public_candidates(env(),e,at(23,50))
    def test_same_marker_and_independent_recovery_origin(self):
        reader=FakeReader(); journal=PhaseJournal(Registry(reader))
        journal.save("JRA",N,"daily","123/1",None,source_run_id=99)
        doc=journal.find("JRA",N,"daily")
        self.assertEqual(doc["origin"],"INTAKE_FALLBACK")
        self.assertEqual(doc["source_run_id"],99)
        self.assertEqual(journal.needed("JRA",N),{"daily":False,"legacy":True})
        journal.save("JRA",N,"daily","124/1","10 18 * * *")
        self.assertEqual(reader.posts,1)
        with self.assertRaises(ValueError): journal.save("JRA",N,"legacy","123/1",None)
