"""Single-writer append of an independently verified retrospective study."""
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import re
from .core import canonical,digest

TAB="研究・改善履歴"
HEADER=["記録ID","記録日時","レースID","テーマ","事前仮説","確認事実","検証結果","改善方針",
        "根拠URL","データ期間","サンプル数","次回確認","知見ID"]

def make_row(doc,source_url):
    cases=doc["cases"]
    if not cases: raise ValueError("no historical verification")
    key="RI3-RESEARCH-"+digest("RI3-rebuild-replay-v1|"+canonical(doc))
    days=[c["day"] for c in cases]; counts=doc["summary"]
    total=sum(v.get("evaluated_runners",0) for v in counts.values())
    summary={"model_id":doc["model_id"],"replay_id":"RI3-REBUILD-REPLAY-"+digest(canonical(doc)),
             "training_end":doc["train_end"],"summary":counts,"usage":doc["usage"]}
    return [key,datetime.now(timezone(timedelta(hours=9))).isoformat(),"JRA/NAR 共通",
            "発走前カードモデル・保存済モデルの事後再現検証",
            "保存済み発走前カードモデルを学習期間後の全頭に適用し公式確定結果と照合",
            canonical(summary),"発走前カードのみから再現した順位と公式結果を照合。実際の発走前予想・買い目実績ではない。",
            "候補評価の反例・対象不足を次回学習に反映。固定評価・正式予想への採用は未承認。",
            source_url,min(days)+"/"+max(days),f"{len(cases)}R／{total}頭",
            "新規データによる独立期間評価、総合評価項目の拡充、実発走前予想との照合",key]

class FormalWriter:
    def __init__(self,reader):
        self.reader=reader
    def url(self,area):
        return self.reader.base+"/values/"+quote(f"'{TAB}'!{area}",safe="")
    def read(self,area):
        return self.reader._get(self.url(area),{"valueRenderOption":"UNFORMATTED_VALUE"}).get("values",[])
    def history(self):
        # Read the canonical A:M history in one API request. On oversized
        # responses, split by grid extent rather than a fixed history limit.
        try:
            all_rows=self.read("A:M")
        except Exception as exc:
            if getattr(getattr(exc,"response",None),"status_code",None) not in (413,503,504):
                raise
        else:
            yield from enumerate(all_rows,1)
            return
        metadata=self.reader._get(self.reader.base,{"fields":"sheets(properties(title,gridProperties(rowCount)))"})
        size=next(s["properties"]["gridProperties"]["rowCount"] for s in metadata["sheets"] if s["properties"]["title"]==TAB)
        for start in range(1,size+1,200):
            end=min(start+199,size)
            yield from enumerate(self.read(f"A{start}:M{end}"),start)
    def locate(self,key):
        rows=[]; correction_rows=set()
        for i,r in self.history():
            if i==1:
                if r[:13]!=HEADER: raise ValueError("research history schema")
            elif r and r[0]==key: rows.append(i)
            if len(r)>7 and "訂正" in str(r[3]):
                refs=lambda v:set(map(int,re.findall(r"(?<![A-Za-z0-9])(?:A|R)([1-9][0-9]*)(?![A-Za-z0-9])",str(v))))
                correction_rows.update(refs(r[3])&refs(r[7]))
            if r and r[0]!=key and any(key in str(v) for v in r) and any("訂正" in str(v) or "取消" in str(v) or "撤回" in str(v) for v in r):
                raise ValueError("research corrected")
        if set(rows)&correction_rows: raise ValueError("research referenced by correction")
        if len(rows)>1: raise ValueError("duplicate research ID")
        return rows[0] if rows else None
    def save(self,row):
        if len(row)!=13 or row[0]!=row[12] or not row[0].startswith("RI3-RESEARCH-"): raise ValueError("research row")
        n=self.locate(row[0]); existed=n is not None
        if not existed:
            # No blind retry on an ambiguous POST. Locate by stable ID.
            try:
                r=self.reader.session.post(self.url("A:M")+":append",params={"valueInputOption":"RAW","insertDataOption":"INSERT_ROWS"},json={"values":[row]},timeout=90)
                r.raise_for_status()
            except Exception:
                pass
            n=self.locate(row[0])
        if n is None: raise RuntimeError("research append not verified")
        r=self.read(f"A{n}:M{n}")
        if len(r)!=1 or len(r[0])!=13: raise RuntimeError("research readback")
        if existed:
            # Existing timestamp must remain unmodified on later runs.
            if r[0][0:1]+r[0][2:]!=row[0:1]+row[2:]: raise ValueError("research ID collision")
        elif r[0]!=row: raise RuntimeError("13 cell verification")
        return "RESEARCH_ALREADY_VERIFIED" if existed else "RESEARCH_SAVED_13_CELLS_VERIFIED"
