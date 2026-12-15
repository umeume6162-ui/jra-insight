"""RI3 private prereace ledger, independent of final results and legacy assets.

Initial acceptance captures a published card strictly before its race date.
No caller-supplied timestamps, past examples, or fabricated observations.
"""
import argparse
import json
from datetime import date, datetime
from urllib.parse import quote

from jra_intake import Ledger, canonical, digest, cells
from jra_prerace import TZ, card_identity, parse_card, time_gate

TAB = "RI3_JRA_PRERACE"
TAB_ID = 73150003
HEADER = ["race_id","race_date","track","race_number","runner_count",
          "source_url","observed_at","payload_json","sha256"]


def row_for(card, timing):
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
    if checked.astimezone(TZ).date() >= date.fromisoformat(day):
        raise ValueError("initial capture requires previous-day observation")
    import re
    runners = card["runners"]
    if (not 1 <= len(runners) <= 18
        or [r["horse_number"] for r in runners] != list(range(1,len(runners)+1))
        or len({r["horse_id"] for r in runners}) != len(runners)
        or any(not re.fullmatch(r"\d{10}",r["horse_id"]) or not r["horse_name"]
               or not 1<=r["frame"]<=8 or not r["jockey_cell_text"] for r in runners)
        or not re.fullmatch(r"[0-9a-f]{64}",card["document_sha256"])):
        raise ValueError("incomplete prerace payload")
    payload = canonical({"card":card,"timing":timing,
                         "usage":"PRERACE_PRIOR_DAY_ONLY"})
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
        if obj["usage"]!="PRERACE_PRIOR_DAY_ONLY" or row_for(obj["card"],obj["timing"])!=row:
            raise ValueError("prerace row metadata mismatch")
        found[row[0]]=row
    return found


class PreraceLedger(Ledger):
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


def capture(url, *, ledger=None, present=None):
    from jra_source import retrieve_document
    key=card_identity(url)
    day=date.fromisoformat(key[:10])
    started=datetime.now(TZ)
    if day<=started.date():
        raise ValueError("RI3_PRIOR_DAY_REQUIRED")
    ledger=ledger or PreraceLedger()
    present=ledger.ensure() if present is None else present
    if key in present:
        print(canonical({"race_id":key,"receipt":"ALREADY_PRESENT_VERIFIED","writes":0}))
        return "ALREADY_PRESENT_VERIFIED"
    started=datetime.now(TZ)
    if day<=started.date():
        raise ValueError("RI3_PRIOR_DAY_REQUIRED")
    raw=retrieve_document(url)
    completed=datetime.now(TZ)
    card=parse_card(raw,url)
    checked=datetime.now(TZ)
    timing=time_gate(url,expected_key=key,started=started,completed=completed,
                     scheduled_post=datetime.fromisoformat(card["scheduled_post"]),checked_at=checked)
    row=row_for(card,timing)
    if datetime.now(TZ).date()>=day:
        raise ValueError("RI3_PRIOR_DAY_WRITE_CUTOFF")
    receipt=ledger.save(row)
    print(canonical({"race_id":key,"runner_count":int(row[4]),"receipt":receipt,
                     "observation":row[6],"usage":"PRERACE_PRIOR_DAY_ONLY"}),flush=True)
    return receipt


def scheduled():
    import time
    from jra_card_discovery import discover
    from jra_source import SourceRetrievalError
    start=time.monotonic()
    listed=discover()
    if not listed:
        print(canonical({"status":"RI3_PRERACE_NO_FUTURE_PUBLISHED_CARDS","writes":0}),flush=True)
        return
    ledger=PreraceLedger()
    present=ledger.ensure()
    pending=sorted(set(listed)-set(present),key=lambda k:(k[:10],int(k[-2:]),k))
    held=[]
    saved=0
    for key in pending[:12]:
        if time.monotonic()-start>=210:
            break
        try:
            receipt=capture(listed[key],ledger=ledger,present=present)
        except SourceRetrievalError:
            print(canonical({"status":"RI3_PRERACE_SOURCE_STOP","race_id":key}),flush=True)
            raise
        except (ValueError,KeyError,TypeError):
            held.append(key)
            print(canonical({"status":"RI3_PRERACE_HELD","race_id":key}),flush=True)
            continue
        if receipt.startswith("VERIFIED"):
            saved+=1
        present=ledger.read()
    missing=sorted(set(listed)-set(present))
    print(canonical({"status":"RI3_PRERACE_RUN_SUMMARY","listed":len(listed),
                     "verified_listed":len(listed)-len(missing),"saved":saved,
                     "pending_keys":missing,"held_keys":held,
                     "whole_day_completion_proven":False}),flush=True)
    if held:
        raise RuntimeError("RI3_PRERACE_HELD")
    if missing:
        print("::warning::RI3 published future cards still pending")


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
    print("RI3_PRERACE_LEDGER_SELF_TEST_OK")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","initialize","capture","scheduled"])
    p.add_argument("--url")
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    elif args.mode=="initialize":
        initialize()
    elif args.mode=="scheduled":
        scheduled()
    else:
        if not args.url:
            p.error("published future card URL required")
        capture(args.url)
