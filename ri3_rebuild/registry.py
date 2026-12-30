"""Private restart checkpoints in the existing management tab, not forecast approval."""
import base64
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from urllib.parse import quote
import zlib
from .core import canonical, digest
from .sheets import SheetsReader

TAB="RI3研究実行管理"
HEADER=["実行ID","記録日時","工程","区分","詳細JSON"]
STAGE="rebuild_retrospective_model_v1"
PREFIX="RI3-REBUILD-MODEL-"
CHUNK=16000

class Registry:
    stage=STAGE
    prefix=PREFIX
    schema="ri3.rebuild.retrospective.v1"
    usage="RETROSPECTIVE_ONLY_NOT_PROSPECTIVE_VALIDATION"
    def __init__(self, reader):
        self.reader=reader
        self.base=reader.base+"/values/"
        meta=reader._get(reader.base,{"fields":"sheets(properties(title,hidden,gridProperties(columnCount)))"})
        if not any(s["properties"].get("title")==TAB and s["properties"].get("hidden") is True
                   and s["properties"]["gridProperties"]["columnCount"]==5 for s in meta["sheets"]):
            raise ValueError("management tab not private or schema changed")
        if self.read("A1:E1")!=[HEADER]: raise ValueError("management header")
    @classmethod
    def from_environment(cls):
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import AuthorizedSession
        if not (os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REF")=="refs/heads/main"
                and os.environ.get("GITHUB_ACTOR")==os.environ.get("GITHUB_REPOSITORY_OWNER")
                and os.environ.get("GITHUB_ACTOR") and os.environ.get("GITHUB_EVENT_NAME") in ("push","workflow_dispatch","schedule")):
            raise RuntimeError("owner main only")
        if os.environ.get("GITHUB_EVENT_NAME")=="schedule":
            from .daily import from_environment
            from_environment()
        creds=Credentials.from_service_account_info(json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
                   scopes=["https://www.googleapis.com/auth/spreadsheets"])
        return cls(SheetsReader(AuthorizedSession(creds),os.environ["JRA_SHEET_ID"]))
    def url(self, cell):
        return self.base+quote(f"'{TAB}'!{cell}",safe="")
    def read(self, cell):
        return self.reader._get(self.url(cell),{"valueRenderOption":"UNFORMATTED_VALUE"}).get("values",[])
    def index(self):
        groups=defaultdict(list)
        for n,row in enumerate(self.read("A:C"),1):
            if len(row)>=3 and row[2]==self.stage and row[0].startswith(self.prefix):
                groups[row[0]].append(n)
        return groups
    def restore(self, key, positions):
        pieces={}
        total=None
        for n in positions:
            rows=self.read(f"A{n}:E{n}")
            if len(rows)!=1 or len(rows[0])!=5: raise ValueError("missing checkpoint chunk")
            row=rows[0]; part=json.loads(row[4])
            if row[0]!=key or row[2]!=self.stage or part["sha"]!=key[len(self.prefix):]:
                raise ValueError("checkpoint identity")
            i=part["part"]; count=part["total"]
            if total is None: total=count
            if count!=total or not 1<=i<=count or i in pieces or row[3]!=f"{i}/{count}":
                raise ValueError("checkpoint parts")
            pieces[i]=part["data"]
        if not total or len(pieces)!=total: raise ValueError("incomplete checkpoint")
        raw=zlib.decompress(base64.b64decode("".join(pieces[i] for i in range(1,total+1)),validate=True)).decode()
        doc=json.loads(raw)
        if digest(raw)!=key[len(self.prefix):] or canonical(doc)!=raw or doc.get("schema")!=self.schema or doc.get("usage")!=self.usage:
            raise ValueError("checkpoint integrity")
        return doc
    def latest(self):
        groups=self.index()
        if not groups: return None
        key=max(groups,key=lambda k:max(groups[k]))
        return self.restore(key,groups[key])
    def save(self, document):
        raw=canonical(document); sha=digest(raw); key=self.prefix+sha
        groups=self.index()
        if key in groups:
            if self.restore(key,groups[key])!=document: raise ValueError("checkpoint collision")
            return "CHECKPOINT_ALREADY_VERIFIED"
        encoded=base64.b64encode(zlib.compress(raw.encode(),level=9)).decode()
        pieces=[encoded[i:i+CHUNK] for i in range(0,len(encoded),CHUNK)]
        stamp=datetime.now(timezone.utc).isoformat()
        values=[[key,stamp,self.stage,f"{i}/{len(pieces)}",canonical({"sha":sha,"part":i,"total":len(pieces),"data":p})]
                for i,p in enumerate(pieces,1)]
        # No POST retry: on response loss independently read before any future attempt.
        try:
            r=self.reader.session.post(self.url("A:E")+":append",
                params={"valueInputOption":"RAW","insertDataOption":"INSERT_ROWS"},
                json={"values":values},timeout=90)
            r.raise_for_status()
        except Exception:
            pass
        groups=self.index()
        if key not in groups or self.restore(key,groups[key])!=document:
            raise RuntimeError("checkpoint write not verified")
        return "CHECKPOINT_SAVED_READBACK_VERIFIED"

class CardRegistry(Registry):
    stage="rebuild_card_model_v1"
    prefix="RI3-REBUILD-CARD-"
    schema="ri3.rebuild.card.v1"
    usage="CARD_ONLY_HISTORICAL_BACKTEST_NOT_LIVE_APPROVAL"

class ReplayRegistry(Registry):
    stage="rebuild_replay_v1"
    prefix="RI3-REBUILD-REPLAY-"
    schema="ri3.rebuild.replay.v1"
    usage="HISTORICAL_REPLAY_NOT_OFFICIAL_FORECAST"
