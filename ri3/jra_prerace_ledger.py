"""RI3 private prereace ledger, independent of final results and legacy assets.

Initial acceptance captures a published card strictly before its race date.
No caller-supplied timestamps, past examples, or fabricated observations.
"""
import argparse
import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote

from jra_intake import Ledger, canonical, digest, cells
from jra_prerace import TZ, card_identity, parse_card, time_gate, CardNumberingPending

TAB = "RI3_JRA_PRERACE"
TAB_ID = 73150003
HEADER = ["race_id","race_date","track","race_number","runner_count",
          "source_url","observed_at","payload_json","sha256"]


def row_for(card, timing, *, allow_same_day=False):
    url = card["source_url"]
    key = card_identity(url)
    day, track, number = key.rsplit("-", 2)
    if card["race_id"] != key or timing["race_id"] != key:
        raise ValueError("prerace race identity mismatch")
    started, completed, post, checked = (
        datetime.fromisoformat(timing[k]) for k in
        ("observed_started_at","observed_completed_at","scheduled_post_at","checked_at")
    )
    if time_gate(url,expected_key=key,started=started,completed=completed,
                 scheduled_post=post,checked_at=checked) != timing:
        raise ValueError("prerace timing metadata mismatch")
    if card["scheduled_post"] != timing["scheduled_post_at"]:
        raise ValueError("prerace post metadata mismatch")
    same_day = checked.astimezone(TZ).date() == date.fromisoformat(day)
    if same_day and not allow_same_day:
        raise ValueError("initial capture requires previous-day observation")
    import re
    runners = card["runners"]
    if (not 1 <= len(runners) <= 18
        or [r["horse_number"] for r in runners] != list(range(1,len(runners)+1))
        or len({r["horse_id"] for r in runners}) != len(runners)
        or any(not re.fullmatch(r"\d{10}",r["horse_id"]) or not r["horse_name"]
               or (r["frame"] is not None and not 1<=r["frame"]<=8) or not isinstance(r["jockey_cell_text"],str) for r in runners)
        or not re.fullmatch(r"[0-9a-f]{64}",card["document_sha256"])):
        raise ValueError("incomplete prerace payload")
    payload = canonical({"card":card,"timing":timing,
                         "usage":"PRERACE_SAME_DAY_SCHEDULED_POST" if same_day else "PRERACE_PRIOR_DAY_ONLY"})
    if len(payload.encode("utf-16-le"))//2 > 48000:
        raise ValueError("prerace payload exceeds safe cell size")
    return [key,day,track,number,str(len(runners)),url,timing["observed_completed_at"],
            payload,digest(payload)]


def audit(rows):
    if not rows or rows[0]!=HEADER:
        raise ValueError("prerace ledger header mismatch")
    found={}
    for row in rows[1:]:
        if len(row)!=len(HEADER) or row[0] in found or digest(row[7])!=row[8]:
            raise ValueError("prerace ledger duplicate or integrity mismatch")
        obj=json.loads(row[7])
        if obj["usage"] not in ("PRERACE_PRIOR_DAY_ONLY","PRERACE_SAME_DAY_SCHEDULED_POST") or row_for(obj["card"],obj["timing"],allow_same_day=obj["usage"]=="PRERACE_SAME_DAY_SCHEDULED_POST")!=row:
            raise ValueError("prerace row metadata mismatch")
        found[row[0]]=row
    return found


class PreraceLedger(Ledger):
    audit_rows = staticmethod(audit)

    def ensure(self):
        props=[x["properties"] for x in self.metadata()]
        matches=[x for x in props if x["title"]==TAB or x["sheetId"]==TAB_ID]
        self.sheet_id=TAB_ID
        if matches:
            if matches != [{"sheetId":TAB_ID,"title":TAB}]:
                raise ValueError("prerace tab identity conflict")
        else:
            requests=[
                {"addSheet":{"properties":{"sheetId":TAB_ID,"title":TAB,
                    "gridProperties":{"rowCount":1000,"columnCount":len(HEADER),"frozenRowCount":1}}}},
                {"updateCells":{"start":{"sheetId":TAB_ID,"rowIndex":0,"columnIndex":0},
                    "rows":[cells(HEADER)],"fields":"userEnteredValue"}}]
            try:
                self.request("POST",":batchUpdate",json={"requests":requests})
            except Exception:
                if not any(x["properties"]=={"sheetId":TAB_ID,"title":TAB}
                           for x in self.metadata()):
                    raise
        return self.read()

    def read(self):
        rows=self.request("GET","/values/"+quote("'"+TAB+"'!A:I",safe=""),
                          params={"valueRenderOption":"UNFORMATTED_VALUE"}).get("values",[])
        return audit(rows)

    def save(self,row):
        # Verify the candidate even when the key already exists.
        audit([HEADER,row])
        return super().save(row)


def initialize():
    ledger=PreraceLedger()
    rows=ledger.ensure()
    print(canonical({"status":"RI3_PRERACE_LEDGER_READY","verified_races":len(rows),
                     "verified_runners":sum(int(r[4]) for r in rows.values()),
                     "race_data_writes":0,"source_requests":0,
                     "tab_id":TAB_ID,"mode":"initialize"}),flush=True)


def capture(url, *, ledger=None, present=None, allow_same_day=False):
    from jra_source import retrieve_document
    key=card_identity(url)
    day=date.fromisoformat(key[:10])
    started=datetime.now(TZ)
    if day<started.date() or (day==started.date() and not allow_same_day):
        raise ValueError("RI3_PRIOR_DAY_REQUIRED")
    ledger=ledger or PreraceLedger()
    present=ledger.ensure() if present is None else present
    if key in present:
        print(canonical({"race_id":key,"receipt":"ALREADY_PRESENT_VERIFIED","writes":0}))
        return "ALREADY_PRESENT_VERIFIED"
    started=datetime.now(TZ)
    if day<started.date() or (day==started.date() and not allow_same_day):
        raise ValueError("RI3_PRIOR_DAY_REQUIRED")
    raw=retrieve_document(url)
    completed=datetime.now(TZ)
    # The source header must match the requested race before this gate runs.
    # Late cards must not be misclassified as malformed runner tables.
    def before_runners(post):
        time_gate(url,expected_key=key,started=started,completed=completed,
                  scheduled_post=post,checked_at=completed)
    card=parse_card(raw,url,before_runners=before_runners)
    checked=datetime.now(TZ)
    timing=time_gate(url,expected_key=key,started=started,completed=completed,
                     scheduled_post=datetime.fromisoformat(card["scheduled_post"]),checked_at=checked)
    row=row_for(card,timing,allow_same_day=allow_same_day)
    write_at=datetime.now(TZ)
    if not allow_same_day and write_at.date()>=day:
        raise ValueError("RI3_PRIOR_DAY_WRITE_CUTOFF")
    if write_at<checked:
        raise ValueError("RI3_PRERACE_CLOCK_REVERSED")
    if write_at>datetime.fromisoformat(card["scheduled_post"])-timedelta(minutes=2):
        raise ValueError("RI3_PRERACE_WRITE_CUTOFF")
    receipt=ledger.save(row)
    print(canonical({"race_id":key,"runner_count":int(row[4]),"receipt":receipt,
                     "observation":row[6],"usage":json.loads(row[7])["usage"]}),flush=True)
    return receipt


PRERACE_BATCH_LIMIT = 12


def pending_batch(listed, present, slot):
    """Rotate within each date's stable published-key order; earliest date first."""
    if type(slot) is not int or slot < 0:
        raise ValueError("RI3_PRERACE_INVALID_BATCH_SLOT")
    days={}
    for key in sorted(listed,key=lambda k:(k[:10],int(k[-2:]),k)):
        days.setdefault(key[:10],[]).append(key)
    pending=[]
    for keys in days.values():
        offset=(slot*PRERACE_BATCH_LIMIT)%len(keys)
        rotated=keys[offset:]+keys[:offset]
        pending.extend(k for k in rotated if k not in present)
    return pending[:PRERACE_BATCH_LIMIT]


def scheduled(*, discover_cards=None, ledger_factory=None, capture_card=None, monotonic=None, batch_slot=None, allow_same_day=False):
    """Same entrypoint for cron and explicit owner recovery; no fake live evidence."""
    import time
    from jra_card_discovery import discover
    from jra_source import SourceRetrievalError
    discover_cards=discover_cards or (lambda:discover(include_today=allow_same_day))
    ledger_factory=ledger_factory or PreraceLedger
    capture_card=capture_card or (lambda url, **kwargs:capture(url,allow_same_day=allow_same_day,**kwargs))
    monotonic=monotonic or time.monotonic
    start=monotonic()
    listed=discover_cards()
    if not listed:
        report={"status":"RI3_PRERACE_NO_FUTURE_PUBLISHED_CARDS","listed":0,
                "saved":0,"writes":0,"whole_day_completion_proven":False}
        print(canonical(report),flush=True)
        return report
    # Revalidate discovery keys before obtaining write credentials.
    if any(card_identity(url)!=key for key,url in listed.items()):
        raise ValueError("RI3_PRERACE_DISCOVERY_KEY_MISMATCH")
    ledger=ledger_factory()
    present=ledger.ensure()
    # Use the JST two-hour slot, never a persisted mutable cursor.
    # Repeated holds must not permanently block the next same-day batch.
    slot=datetime.now(TZ).hour//2 if batch_slot is None else batch_slot
    pending=pending_batch(listed,present,slot)
    held=[]
    cutoff=[]
    deferred=[]
    saved=0
    attempted=0
    deadline=False
    numbering_fallback=False
    cutoff_fallback=False
    for index,key in enumerate(pending):
        if monotonic()-start>=210:
            deadline=True
            break
        attempted+=1
        try:
            receipt=capture_card(listed[key],ledger=ledger,present=present)
        except SourceRetrievalError:
            print(canonical({"status":"RI3_PRERACE_SOURCE_STOP","race_id":key}),flush=True)
            raise
        except CardNumberingPending:
            deferred.append(key)
            print(canonical({"status":"RI3_PRERACE_NUMBERING_PENDING","race_id":key,"writes":0}),flush=True)
            # Only explicit numbering-pending (not source or integrity failure)
            # can justify using the remaining bounded attempts on a later date.
            if attempted==6 and len(deferred)==6 and len({k[:10] for k in deferred})==1:
                later=pending_batch({k:v for k,v in listed.items() if k[:10]>key[:10]},present,slot)
                remaining=len(pending)-index-1
                if later and remaining:
                    tail=later+[k for k in pending[index+1:] if k not in later]
                    pending[index+1:]=tail[:remaining]
                    numbering_fallback=True
            continue
        except (ValueError,KeyError,TypeError) as exc:
            if allow_same_day and isinstance(exc,ValueError) and str(exc) in ("RI3_TOO_CLOSE_TO_POST","RI3_PRERACE_WRITE_CUTOFF"):
                cutoff.append(key)
                print(canonical({"status":"RI3_PRERACE_CUTOFF_UNSAVED","race_id":key,"reason":str(exc),"writes":0}),flush=True)
                if attempted==6 and len(cutoff)==6 and len({k[:10] for k in cutoff})==1:
                    later=pending_batch({k:v for k,v in listed.items() if k[:10]>key[:10]},present,slot)
                    remaining=len(pending)-index-1
                    if later and remaining:
                        tail=later+[k for k in pending[index+1:] if k not in later]
                        pending[index+1:]=tail[:remaining]
                        cutoff_fallback=True
                continue
            held.append(key)
            reason=str(exc)
            if not re.fullmatch(r"RI3_[A-Z_]+",reason):
                reason={"KeyError":"RI3_CARD_FIELD_MISSING","TypeError":"RI3_CARD_TYPE_UNVERIFIED"}.get(type(exc).__name__,"RI3_CARD_STRUCTURE_OR_LEDGER_UNVERIFIED")
            print(canonical({"status":"RI3_PRERACE_HELD","race_id":key,"reason":reason}),flush=True)
            continue
        present=ledger.read()
        if key not in present or receipt not in ("VERIFIED_SAVED","VERIFIED_AFTER_UNKNOWN_RESPONSE","ALREADY_PRESENT_VERIFIED","ALREADY_PRESENT"):
            raise RuntimeError("RI3_PRERACE_RECEIPT_OR_READBACK_UNVERIFIED")
        if receipt.startswith("VERIFIED"):
            saved+=1
    missing=sorted(set(listed)-set(present))
    report={"status":"RI3_PRERACE_RUN_SUMMARY","listed":len(listed),
            "verified_listed":len(listed)-len(missing),"saved":saved,
            "attempted":attempted,"deadline_reached":deadline,
            "batch_slot":slot,"selected_keys":pending,
            "numbering_fallback":numbering_fallback,"cutoff_fallback":cutoff_fallback,
            "pending_keys":missing,"held_keys":held,"numbering_pending_keys":deferred,
            "cutoff_unsaved_keys":cutoff,
            "all_listed_verified":not missing and not held and not deadline,
            "whole_day_completion_proven":False}
    print(canonical(report),flush=True)
    if held:
        raise RuntimeError("RI3_PRERACE_HELD")
    if deadline:
        raise RuntimeError("RI3_PRERACE_DEADLINE_REACHED")
    if missing:
        print("::warning::RI3 published future cards still pending")
    return report


def source_checked(action, *args, **kwargs):
    """Classify source-policy stops at the CLI boundary without raw exception output."""
    from jra_source import SourceRetrievalError
    try:
        return action(*args, **kwargs)
    except SourceRetrievalError as exc:
        print(canonical({**exc.diagnostic(),"stream":"JRA_PRERACE"}),flush=True)
        raise SystemExit(1) from None


def scheduled_self_test():
    from jra_prerace import SAMPLE
    from jra_source import SourceRetrievalError
    from unittest.mock import Mock
    key=card_identity(SAMPLE)
    # Exercise the real adapter wiring, not injected scheduler callbacks.
    from unittest.mock import patch
    for enabled in (False,True):
        adapter_ledger=Mock()
        adapter_ledger.ensure.return_value={}
        adapter_ledger.read.return_value={key:["test-only"]}
        with patch("jra_card_discovery.discover",return_value={key:SAMPLE}) as discovery, patch(__name__+".capture",return_value="VERIFIED_SAVED") as writer:
            report=scheduled(ledger_factory=lambda:adapter_ledger,monotonic=lambda:0,batch_slot=0,allow_same_day=enabled)
            discovery.assert_called_once_with(include_today=enabled)
            writer.assert_called_once_with(SAMPLE,allow_same_day=enabled,ledger=adapter_ledger,present={})
            assert report["saved"]==1
    factory=Mock()
    assert scheduled(discover_cards=lambda:{},ledger_factory=factory)["saved"]==0
    factory.assert_not_called()
    try:
        scheduled(discover_cards=lambda:{"wrong":SAMPLE},ledger_factory=factory)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid discovery key accepted")
    factory.assert_not_called()
    # Both discovery and capture source stops must remain terminal and safe.
    from contextlib import redirect_stdout
    from io import StringIO
    error=SourceRetrievalError("PRIVATE_RAW_DETAIL",phase="ROBOTS",reason="HTTP",http_status=403)
    for stage in ("discovery","capture"):
        output=StringIO()
        stopped_ledger=Mock()
        stopped_ledger.ensure.return_value={}
        stopped_factory=Mock(return_value=stopped_ledger)
        discover_mock=Mock(side_effect=error) if stage=="discovery" else Mock(return_value={key:SAMPLE})
        cap_mock=Mock(side_effect=error)
        with redirect_stdout(output):
            try:
                source_checked(scheduled,discover_cards=discover_mock,ledger_factory=stopped_factory,
                               capture_card=cap_mock,monotonic=lambda:0)
            except SystemExit as exc:
                assert exc.code==1
            else:
                raise AssertionError("source stop accepted")
        expected={**error.diagnostic(),"stream":"JRA_PRERACE"}
        assert canonical(expected) in output.getvalue()
        assert "PRIVATE_RAW_DETAIL" not in output.getvalue()
        discover_mock.assert_called_once()
        if stage=="discovery":
            stopped_factory.assert_not_called()
            cap_mock.assert_not_called()
        else:
            cap_mock.assert_called_once()
            stopped_ledger.read.assert_not_called()
        stopped_ledger.save.assert_not_called()
    print("RI3_PRERACE_SOURCE_STOP_SELF_TEST_OK")
    ledger=Mock()
    ledger.ensure.return_value={}
    ledger.read.return_value={key:["test-only"]}
    cap=Mock(return_value="VERIFIED_SAVED")
    report=scheduled(discover_cards=lambda:{key:SAMPLE},ledger_factory=lambda:ledger,capture_card=cap,monotonic=lambda:0)
    assert report["saved"]==1 and report["all_listed_verified"] and not report["whole_day_completion_proven"]
    cap.assert_called_once()
    ledger.ensure.return_value={key:["test-only"]}
    cap.reset_mock()
    report=scheduled(discover_cards=lambda:{key:SAMPLE},ledger_factory=lambda:ledger,capture_card=cap,monotonic=lambda:0)
    assert report["saved"]==0 and report["attempted"]==0
    cap.assert_not_called()
    ledger.ensure.return_value={}
    ledger.read.return_value={}
    for error in (SourceRetrievalError("test source stop"),ValueError("test held"),None):
        try:
            scheduled(discover_cards=lambda:{key:SAMPLE},ledger_factory=lambda:ledger,
                      capture_card=Mock(side_effect=error,return_value="VERIFIED_SAVED"),monotonic=lambda:0)
        except (SourceRetrievalError,RuntimeError):
            pass
        else:
            raise AssertionError("failed or unverified capture accepted")
    ledger.ensure.return_value={}
    deferred_report=scheduled(discover_cards=lambda:{key:SAMPLE},ledger_factory=lambda:ledger,
        capture_card=Mock(side_effect=CardNumberingPending("RI3_CARD_NUMBERING_NOT_PRESENT")),monotonic=lambda:0)
    assert deferred_report["saved"]==0 and deferred_report["numbering_pending_keys"]==[key]
    assert not deferred_report["all_listed_verified"] and not deferred_report["held_keys"]
    for reason in ("RI3_TOO_CLOSE_TO_POST","RI3_PRERACE_WRITE_CUTOFF"):
        cutoff_report=scheduled(discover_cards=lambda:{key:SAMPLE},ledger_factory=lambda:ledger,
            capture_card=Mock(side_effect=ValueError(reason)),monotonic=lambda:0,allow_same_day=True)
        assert cutoff_report["cutoff_unsaved_keys"]==[key] and cutoff_report["pending_keys"]==[key]
        assert not cutoff_report["all_listed_verified"] and not cutoff_report["held_keys"] and cutoff_report["saved"]==0
    try:
        scheduled(discover_cards=lambda:{key:SAMPLE},ledger_factory=lambda:ledger,
            capture_card=Mock(side_effect=ValueError("RI3_PRERACE_CLOCK_REVERSED")),monotonic=lambda:0,allow_same_day=True)
    except RuntimeError as exc:
        assert str(exc)=="RI3_PRERACE_HELD"
    else:
        raise AssertionError("clock reversal must remain an integrity hold")
    times=iter([0,211])
    try:
        scheduled(discover_cards=lambda:{key:SAMPLE},ledger_factory=lambda:ledger,capture_card=cap,monotonic=lambda:next(times))
    except RuntimeError as exc:
        assert str(exc)=="RI3_PRERACE_DEADLINE_REACHED"
    else:
        raise AssertionError("deadline treated as success")
    cap.assert_not_called()
    # 36 published races across three venues, synthetic inputs only.
    from unittest.mock import patch
    keys=[f"2026-12-19-{track}-{number:02d}" for track in ("CHUKYO","HANSHIN","NAKAYAMA") for number in range(1,13)]
    cards={k:k for k in keys}
    store={}
    fake=Mock()
    fake.ensure.side_effect=lambda:dict(store)
    fake.read.side_effect=lambda:dict(store)
    def save_test(url, **kwargs):
        assert url not in store
        store[url]=["synthetic test only"]
        return "VERIFIED_SAVED"
    with patch(__name__+".card_identity",side_effect=lambda url:url):
        for n in (12,24,36):
            report=scheduled(discover_cards=lambda:cards,ledger_factory=lambda:fake,
                             capture_card=save_test,monotonic=lambda:0,batch_slot=0)
            assert len(store)==n and report["saved"]==12
            assert len(report["pending_keys"])==36-n
            assert report["all_listed_verified"]==(n==36)
        report=scheduled(discover_cards=lambda:cards,ledger_factory=lambda:fake,
                         capture_card=save_test,monotonic=lambda:0)
        assert report["saved"]==0 and report["attempted"]==0
    # Persistent holds in one batch must not starve other same-day cards.
    ordered=sorted(cards,key=lambda k:(k[:10],int(k[-2:]),k))
    blocked=set(ordered[:12])
    assert set(pending_batch(cards,{},0))==blocked
    assert not (set(pending_batch(cards,{},1)) & blocked)
    assert len(set(pending_batch(cards,{},0)+pending_batch(cards,{},1)+pending_batch(cards,{},2)))==36
    store.clear()
    def save_except_blocked(url, **kwargs):
        if url in blocked:
            raise ValueError("RI3_TEST_PERSISTENT_HOLD")
        return save_test(url,**kwargs)
    with patch(__name__+".card_identity",side_effect=lambda url:url):
        try:
            scheduled(discover_cards=lambda:cards,ledger_factory=lambda:fake,
                      capture_card=save_except_blocked,monotonic=lambda:0,batch_slot=0)
        except RuntimeError as exc:
            assert str(exc)=="RI3_PRERACE_HELD"
        else:
            raise AssertionError("persistent holds incorrectly accepted")
        assert not store
        for slot in (1,2):
            report=scheduled(discover_cards=lambda:cards,ledger_factory=lambda:fake,
                             capture_card=save_except_blocked,monotonic=lambda:0,batch_slot=slot)
            assert report["saved"]==12 and not report["all_listed_verified"]
        assert set(store)==set(cards)-blocked
        assert set(report["pending_keys"])==blocked
    # A later date must not displace eligible earlier-date pending cards.
    later={k.replace("2026-12-19","2026-12-20"):None for k in cards}
    assert all(k.startswith("2026-12-19") for k in pending_batch({**cards,**later},{},2))
    # Earlier date numbering is unavailable, but later cards can be ready.
    both={**cards,**{k.replace("2026-12-19","2026-12-20"):k.replace("2026-12-19","2026-12-20") for k in cards}}
    store.clear()
    def numbering_then_save(url, **kwargs):
        if url.startswith("2026-12-19"):
            raise CardNumberingPending("RI3_CARD_NUMBERING_NOT_PRESENT")
        return save_test(url,**kwargs)
    with patch(__name__+".card_identity",side_effect=lambda url:url):
        report=scheduled(discover_cards=lambda:both,ledger_factory=lambda:fake,
                         capture_card=numbering_then_save,monotonic=lambda:0,batch_slot=0)
        assert report["numbering_fallback"] and report["attempted"]==12
        assert len(report["numbering_pending_keys"])==6 and report["saved"]==6
        assert all(k.startswith("2026-12-20") for k in store)
        assert len(report["pending_keys"])==66 and not report["all_listed_verified"]
        assert len(set(report["selected_keys"]))==12
        # With ready earlier cards, retain full earlier-day priority.
        store.clear()
        report=scheduled(discover_cards=lambda:both,ledger_factory=lambda:fake,
                         capture_card=save_test,monotonic=lambda:0,batch_slot=0)
        assert report["saved"]==12 and not report["numbering_fallback"]
        assert all(k.startswith("2026-12-19") for k in store)
    store.clear()
    def cutoff_then_save(url, **kwargs):
        if url.startswith("2026-12-19"):
            raise ValueError("RI3_TOO_CLOSE_TO_POST")
        return save_test(url,**kwargs)
    with patch(__name__+".card_identity",side_effect=lambda url:url):
        report=scheduled(discover_cards=lambda:both,ledger_factory=lambda:fake,
                         capture_card=cutoff_then_save,monotonic=lambda:0,batch_slot=0,allow_same_day=True)
        assert report["cutoff_fallback"] and report["attempted"]==12 and report["saved"]==6
        assert len(report["cutoff_unsaved_keys"])==6 and len(report["pending_keys"])==66
        assert not report["all_listed_verified"] and len(set(report["selected_keys"]))==12
        assert all(k.startswith("2026-12-20") for k in store)
    print("RI3_PRERACE_NUMBERING_FALLBACK_SELF_TEST_OK")
    print("RI3_PRERACE_BATCH_FAIRNESS_SELF_TEST_OK")
    print("RI3_PRERACE_36_RACE_BATCH_SELF_TEST_OK")
    print("RI3_PRERACE_SCHEDULED_SELF_TEST_OK")



def self_test():
    from jra_prerace import SAMPLE
    from datetime import timedelta
    key=card_identity(SAMPLE)
    post=datetime(2026,12,12,16,15,tzinfo=TZ)
    started=post-timedelta(days=1)
    completed=started+timedelta(seconds=2)
    timing=time_gate(SAMPLE,expected_key=key,started=started,completed=completed,
                     scheduled_post=post,checked_at=completed)
    card={"race_id":key,"source_url":SAMPLE,"scheduled_post":post.isoformat(),
          "document_sha256":"a"*64,"runners":[{"horse_id":"2024100001","horse_number":1,
          "horse_name":"TEST","frame":1,"jockey_cell_text":"TEST"}]}
    row=row_for(card,timing)
    assert audit([HEADER,row])=={key:row}
    optional_card={**card,"runners":[{**card["runners"][0],"jockey_cell_text":"","frame":None}]}
    optional_row=row_for(optional_card,timing)
    assert audit([HEADER,optional_row])=={key:optional_row}
    # Actual shared atomic writer path, including replay and readback.
    class InMemoryPrerace(PreraceLedger):
        def __init__(self):
            self.sheet_id=TAB_ID
            self.rows=[HEADER]
            self.writes=0
        def read(self):
            return audit(self.rows)
        def request(self,method,suffix="",**kwargs):
            assert method=="POST" and suffix==":batchUpdate"
            self.writes+=1
            values=kwargs["json"]["requests"][0]["appendCells"]["rows"]
            self.rows.extend([[c["userEnteredValue"]["stringValue"] for c in r["values"]] for r in values])
    fake=InMemoryPrerace()
    assert fake.save(row)=="VERIFIED_SAVED" and fake.read()=={key:row}
    assert fake.save(row)=="ALREADY_PRESENT" and fake.writes==1
    print("RI3_PRERACE_SHARED_WRITER_SELF_TEST_OK")
    for bad in ([HEADER,row,row],[HEADER,row[:-1]],[HEADER,row[:-1]+["0"*64]]):
        try:
            audit(bad)
        except ValueError:
            continue
        raise AssertionError("bad ledger accepted")
    late=post-timedelta(minutes=10)
    same_day=time_gate(SAMPLE,expected_key=key,started=late,completed=late,
                       scheduled_post=post,checked_at=late)
    try:
        row_for(card,same_day)
    except ValueError:
        pass
    else:
        raise AssertionError("same-day sample accepted by initial policy")
    same_row=row_for(card,same_day,allow_same_day=True)
    assert json.loads(same_row[7])["usage"]=="PRERACE_SAME_DAY_SCHEDULED_POST"
    assert audit([HEADER,same_row])=={key:same_row}
    assert row_for(card,timing,allow_same_day=True)==row
    from unittest.mock import patch
    with patch("jra_source.retrieve_document") as source, patch(__name__+".PreraceLedger") as ledger:
        try:
            capture(SAMPLE)
        except ValueError:
            pass
        else:
            raise AssertionError("past card accepted")
        source.assert_not_called()
        ledger.assert_not_called()
    # Synthetic clock and source only: never write a historical example to production.
    from unittest.mock import Mock
    fake=InMemoryPrerace()
    with patch(__name__+".datetime", wraps=datetime) as clock, patch("jra_source.retrieve_document",return_value=b"fixture"), patch(__name__+".parse_card",return_value=card):
        clock.now.return_value=late
        assert capture(SAMPLE,ledger=fake,present={},allow_same_day=True)=="VERIFIED_SAVED"
        assert fake.read()=={key:same_row}
    fake=InMemoryPrerace()
    with patch(__name__+".datetime", wraps=datetime) as clock, patch("jra_source.retrieve_document",return_value=b"fixture"), patch(__name__+".parse_card",return_value=card):
        clock.now.side_effect=[late,late,late,late,post]
        try:
            capture(SAMPLE,ledger=fake,present={},allow_same_day=True)
        except ValueError as exc:
            assert str(exc)=="RI3_PRERACE_WRITE_CUTOFF"
        else:
            raise AssertionError("post-time write accepted")
        assert fake.writes==0
    # The 12/27 evening run encountered runner-table errors on already closed
    # race windows. Use a real header parser with an intentionally ambiguous
    # table: only the closed window may bypass runner parsing; future cards
    # still fail the unchanged integrity checks.
    header = """<div class="race_header"><div class="date">2026年12月12日（土曜） 5回中山3日</div>
    <div class="race_number"><img alt="12レース"></div><div class="time">発走時刻：16時15分</div>
    <div class="course">コース：1600メートル（芝）</div><div class="race_name">テスト</div></div>"""
    ambiguous=header+'<table><tr><td class="horse">A</td></tr></table>'*2
    for observed,document,expected_error in (
        (post,ambiguous,"RI3_TOO_CLOSE_TO_POST"),
        (late,ambiguous,"RI3_CARD_RUNNER_TABLE_MULTIPLE"),
        (post,ambiguous.replace("12レース","11レース"),"RI3_CARD_URL_PAGE_MISMATCH"),
    ):
        fake=InMemoryPrerace()
        with patch(__name__+".datetime", wraps=datetime) as clock, patch("jra_source.retrieve_document",return_value=document):
            clock.now.return_value=observed
            try:
                capture(SAMPLE,ledger=fake,present={},allow_same_day=True)
            except ValueError as exc:
                assert str(exc)==expected_error
            else:
                raise AssertionError("unverified card accepted")
            assert fake.writes==0 and fake.read()=={}
    print("RI3_PRERACE_CUTOFF_BEFORE_RUNNER_PARSE_SELF_TEST_OK")
    scheduled_self_test()
    print("RI3_PRERACE_LEDGER_SELF_TEST_OK")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","initialize","capture","scheduled"])
    p.add_argument("--url")
    p.add_argument("--allow-same-day",action="store_true",help="Explicit opt-in; scheduled post gate still required")
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    elif args.mode=="initialize":
        initialize()
    elif args.mode=="scheduled":
        source_checked(scheduled,allow_same_day=args.allow_same_day)
    else:
        if not args.url:
            p.error("published future card URL required")
        source_checked(capture,args.url,allow_same_day=args.allow_same_day)
