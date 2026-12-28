"""Read-only JRA/NAR research context, not an authorized scoring model.

Input: current private research history A:V (header included). Column R may be
omitted as an empty placeholder; frozen rankings and aggregate JSON are not
returned. The snapshot timestamp is caller-attested, not an independent proof
of historical availability. Use only a freshly read snapshot before decision.
"""
import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, date, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
HEADER = ["記録ID","記録日時","レースID","テーマ","事前仮説","確認事実",
          "検証結果","改善方針","根拠URL","データ期間","サンプル数","次回確認",
          "知見ID","比較系列ID","根拠の段階","比較条件","重要な候補変数",
          "集計値JSON（v1）","情報時点・予測入力の可否","予想での扱い",
          "次の検証・判定条件","関連知見ID"]
REFERENCE_STAGES = frozenset((
    "RETROSPECTIVE_OWNER_RECEIPT_ONLY", "探索", "事後探索", "事後記述探索",
    "探索的事後集計", "探索的事後再集計", "探索的事後追試",
    "受領限定事後検証（実データ）", "事後記述探索・所有者受領",
    "事後再検証・前向き別検証待ち", "別日後ろ向き検証・研究のみ",
    "後ろ向き再利用日検証・研究のみ", "探索的事後追試・年齢別拡張",
    "探索的事後対照候補", "RETROSPECTIVE_EXPLORATION",
    "RETROSPECTIVE_TEMPORAL_HOLDOUT",
))

def stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return t

def period_end(text):
    # Strict unambiguous dates only, including same-month shorthand.
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:\s*[〜～–—~]\s*(\d{4}-\d{2}-\d{2}|\d{2}-\d{2}|\d{2}))?", text)
    if not m:
        return None
    try:
        start = date.fromisoformat(m[1])
        end_text = m[2] or m[1]
        if len(end_text) == 2:
            end_text = m[1][:8] + end_text
        elif len(end_text) == 5:
            end_text = m[1][:5] + end_text
        end = date.fromisoformat(end_text)
        return end if start <= end else None
    except ValueError:
        return None


def scoped_period(text, league, record_scope):
    """Accept explicit league-labelled date ranges without guessing missing dates.

    Shared findings can quote both leagues, so ALL periods must be safe at the
    decision boundary even when only one league's local period is displayed.
    """
    direct = period_end(text)
    if direct is not None:
        return direct, text
    if record_scope != {"JRA", "NAR"}:
        return None, None
    pieces = re.split(r"\s*[／/]\s*", text)
    periods = {}
    for piece in pieces:
        m = re.fullmatch(r"(JRA|NAR)\s+(.+)", piece)
        if not m or m[1] in periods:
            return None, None
        end = period_end(m[2])
        if end is None:
            return None, None
        periods[m[1]] = (end, m[2])
    if set(periods) != record_scope or league not in periods:
        return None, None
    return max(x[0] for x in periods.values()), periods[league][1]


def record_day(value, snapshot):
    # Plain date labels cannot establish an intraday historical timestamp.
    # A current snapshot establishes availability no later than its read time.
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:$|[ T（])",value)
    if not m:
        return None
    try:
        day = date.fromisoformat(m[1])
        if "T" in value and value.startswith(m[1]+"T"):
            t = stamp(value)
            return t.astimezone(JST).date() if t <= snapshot else None
        return day if day <= snapshot.astimezone(JST).date() else None
    except ValueError:
        return None

def scope(record_id):
    parts = set(record_id.split("-"))
    found = parts & {"JRA","NAR"} if "KEIRIN" not in parts else set()
    return found if found else set()

def build_context(rows, league, snapshot_at, decision_at, target_post_at, *, series=None, limit=20):
    if league not in ("JRA","NAR") or not isinstance(limit,int) or not 1<=limit<=100:
        raise ValueError("invalid league or limit")
    snapshot, decision, post = map(stamp,(snapshot_at,decision_at,target_post_at))
    if not snapshot <= decision < post:
        raise ValueError("snapshot must precede decision and scheduled post")
    if not rows or rows[0] != HEADER:
        raise ValueError("unexpected research header")
    indexed = {}
    for n, row in enumerate(rows[1:],2):
        if not row or not any(row):
            continue
        if len(row)>22 or any(not isinstance(x,str) for x in row):
            raise ValueError("invalid cell type or row width")
        r = row + [""]*(22-len(row))
        if not r[0] or r[0] in indexed:
            raise ValueError("missing or duplicate research record ID")
        indexed[r[0]] = (n,r)
    counts = Counter()
    candidates = []
    target_day = post.astimezone(JST).date()
    for key,(n,r) in indexed.items():
        state = None
        record_scope = scope(key)
        end, local_period = scoped_period(r[9], league, record_scope)
        if league not in record_scope:
            state = "SCOPE_UNCONFIRMED_OR_OTHER"
        elif r[12] != key or not r[13] or not r[14] or not r[19]:
            state = "UNSTRUCTURED_REVIEW_REQUIRED"
        elif record_day(r[1],snapshot) is None:
            state = "RECORD_TIME_UNCONFIRMED"
        elif r[21].endswith("（期間訂正・再現検証）"):
            successor = r[21][:-len("（期間訂正・再現検証）")]
            # Do not silently use an old record even when its correction is absent.
            state = "CORRECTION_LINKED" if successor in indexed else "CORRECTION_MISSING"
        elif r[14] not in REFERENCE_STAGES:
            state = "STAGE_REVIEW_REQUIRED"
        elif (end is None or end >= target_day
              or end > snapshot.astimezone(JST).date()):
            state = "PERIOD_UNCONFIRMED_OR_TARGET_DAY"
        elif series is not None and r[13] != series:
            state = "OTHER_SERIES"
        else:
            state = "REFERENCE_ONLY"
            day = record_day(r[1],snapshot)
            candidates.append((day,n,{"record_id":key,"series":r[13],"theme":r[3],
                "recorded_date":day.isoformat(),"data_period":r[9],"league_data_period":local_period,
                "scope_leagues":sorted(record_scope),"shared_finding":len(record_scope)>1,"sample":r[10],
                "stage":r[14],"conditions":r[15],"variables":r[16],
                "finding":r[6],"treatment":r[19],"next_validation":r[20],
                "related_id":r[21],"usage":"QUALITATIVE_REVIEW_ONLY",
                "fixed_weight_allowed":False,"feature_input_allowed":False}))
        counts[state] += 1
    candidates.sort(key=lambda x:(x[0],x[1]),reverse=True)
    # Hash only the columns consumed by this adapter, not raw rankings (R).
    snapshot_hash = hashlib.sha256(json.dumps(
        [list(r[:17])+list(r[18:]) for _,r in indexed.values()],
        ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    return {"usage":"RESEARCH_REFERENCE_CONTEXT_ONLY","league":league,
            "snapshot_at":snapshot_at,"decision_at":decision_at,"target_post_at":target_post_at,
            "snapshot_reference_sha256":snapshot_hash,"records":len(indexed),
            "counts":dict(sorted(counts.items())),"candidate_count":len(candidates),
            "returned_count":min(limit,len(candidates)),"references":[x[2] for x in candidates[:limit]],
            "authorized_model_changes":0,"historical_availability_independently_proven":False}

def build_am_research_context(rows, snapshot_at):
    """Private all-period A:M research handoff, NOT a prediction input.

    A:M is the current canonical research write format. A knowledge ID may
    differ from a record ID. Preserve the exact source period and evidence,
    without assuming a COMMON label proves cross-league applicability.
    """
    snapshot = stamp(snapshot_at)
    if not rows or list(rows[0]) != HEADER[:13]:
        raise ValueError("unexpected A:M research header")
    counts = Counter()
    indexed = set()
    references = []
    for n, row in enumerate(rows[1:], 2):
        if not row or not any(row):
            continue
        if len(row) > 13 or any(v is not None and not isinstance(v, str) for v in row):
            raise ValueError("invalid A:M row width or cell type")
        r = ["" if v is None else v for v in row] + [""] * (13 - len(row))
        key = r[0]
        if not key or key in indexed:
            raise ValueError("missing or duplicate research record ID")
        indexed.add(key)
        if not key.startswith("RI3-") or "KEIRIN" in key.upper():
            counts["OTHER_OR_LEGACY_SCOPE"] += 1
            continue
        if record_day(r[1], snapshot) is None:
            counts["RECORD_TIME_UNCONFIRMED"] += 1
            continue
        if not all(r[i].strip() for i in (3, 5, 6, 9, 10, 12)):
            counts["INCOMPLETE_RESEARCH_RECORD"] += 1
            continue
        # This is a research-to-research reference, not the stricter
        # prediction-time A:V gate. Never infer missing scope or period.
        counts["RESEARCH_REVIEW_ONLY"] += 1
        references.append({"record_id":key,"knowledge_id":r[12],
            "source_row":n,"recorded_at":r[1],"theme":r[3],
            "hypothesis":r[4],"evidence":r[5],"finding":r[6],
            "improvement":r[7],"source":r[8],"data_period":r[9],
            "sample":r[10],"next_validation":r[11],
            "explicit_id_scope":sorted(scope(key)),
            "usage":"RESEARCH_REVIEW_ONLY","fixed_weight_allowed":False,
            "feature_input_allowed":False})
    # Current A:M correction notes may identify prior rows (A123/R123)
    # in both the theme and improvement policy, not in a dedicated ID field.
    # A row position is not a stable record identity: expose only a review
    # relationship, never silently establish a definitive supersession.
    import re
    row_ref = re.compile(r"(?<![A-Za-z0-9])(?:A|R)([1-9][0-9]*)(?![A-Za-z0-9])")
    by_row = {ref["source_row"]:ref for ref in references}
    review = []
    held_rows = set()
    for ref in references:
        if "訂正" not in ref["theme"]:
            continue
        theme_rows = set(map(int,row_ref.findall(ref["theme"])))
        policy_rows = set(map(int,row_ref.findall(ref["improvement"])))
        for target_row in sorted(theme_rows):
            target = by_row.get(target_row)
            corroborated = target_row in policy_rows
            linked = corroborated and target is not None and target_row < ref["source_row"]
            review.append({"correction_record_id":ref["record_id"],
                "correction_source_row":ref["source_row"],
                "referenced_source_row":target_row,
                "candidate_target_record_id":target["record_id"] if linked else None,
                "state":"REVIEW_CORRECTION_TARGET" if linked else "REVIEW_UNRESOLVED_CORRECTION",
                "independent_identity_confirmed":False})
            if linked:
                held_rows.add(target_row)
    held = []
    usable = []
    for ref in references:
        if ref["source_row"] in held_rows:
            counts["RESEARCH_REVIEW_ONLY"] -= 1
            counts["CORRECTION_TARGET_REVIEW_REQUIRED"] += 1
            held.append({**ref,"usage":"CORRECTION_TARGET_REVIEW_REQUIRED"})
        else:
            usable.append(ref)
    references=usable
    digest = hashlib.sha256(json.dumps(rows, ensure_ascii=False,
                    separators=(",",":")).encode()).hexdigest()
    return {"usage":"PRIVATE_RESEARCH_REVIEW_ONLY","snapshot_at":snapshot_at,
            "snapshot_sha256":digest,"records":len(indexed),
            "counts":dict(sorted(counts.items())),
            "reference_count":len(references),"references":references,
            "correction_review":review,"held_correction_references":held,
            "prediction_authorized":False,"authorized_model_changes":0,
            "historical_availability_independently_proven":False}


def self_test():
    import unittest
    class Tests(unittest.TestCase):
        def row(self,key="RI3-NAR-TEST",stage="RETROSPECTIVE_OWNER_RECEIPT_ONLY",period="2026-12-21〜22",when="2026-12-26"):
            r=[""]*22
            r[0]=r[12]=key; r[1]=when; r[3]="theme"; r[6]="finding"; r[9]=period
            r[13]="SERIES"; r[14]=stage; r[17]="PRIVATE_FROZEN_RANKINGS"; r[19]="固定加点不可"
            return r
        def run_context(self,*rows,**kw):
            return build_context([HEADER,*rows],"NAR","2026-12-26T18:00:00+09:00",
                                 "2026-12-26T18:01:00+09:00","2026-12-27T15:00:00+09:00",**kw)
        def test_reference(self):
            q=self.run_context(self.row())
            self.assertEqual(q["candidate_count"],1)
            self.assertFalse(q["references"][0]["fixed_weight_allowed"])
            self.assertNotIn("PRIVATE_FROZEN_RANKINGS",json.dumps(q))
        def test_scope(self):
            self.assertEqual(self.run_context(self.row("RI3-JRA-TEST"))["candidate_count"],0)
        def test_future_timestamp(self):
            self.assertEqual(self.run_context(self.row(when="2026-12-26T18:02:00+09:00"))["candidate_count"],0)
        def test_target_date(self):
            self.assertEqual(self.run_context(self.row(period="2026-12-27"))["candidate_count"],0)
        def test_period_after_snapshot(self):
            q=build_context([HEADER,self.row(period="2026-12-27")],"NAR","2026-12-26T18:00:00+09:00",
                            "2026-12-26T18:01:00+09:00","2026-12-28T15:00:00+09:00")
            self.assertEqual(q["candidate_count"],0)
        def test_unknown_period(self):
            self.assertEqual(self.run_context(self.row(period="正式収録範囲"))["candidate_count"],0)
        def test_frozen(self):
            self.assertEqual(self.run_context(self.row(stage="PRE_RESULT_INPUT_VERIFIED"))["candidate_count"],0)
        def test_invalid_timing(self):
            with self.assertRaises(ValueError):
                build_context([HEADER],"NAR","2026-12-27T16:00:00+09:00","2026-12-27T16:00:00+09:00","2026-12-27T15:00:00+09:00")
        def test_duplicate(self):
            with self.assertRaises(ValueError): self.run_context(self.row(),self.row())
        def test_correction(self):
            old=self.row(); old[21]="RI3-NAR-NEW（期間訂正・再現検証）"
            q=self.run_context(old,self.row("RI3-NAR-NEW"))
            self.assertEqual(q["counts"]["CORRECTION_LINKED"],1)
            self.assertEqual(q["references"][0]["record_id"],"RI3-NAR-NEW")
            self.assertEqual(self.run_context(old)["counts"]["CORRECTION_MISSING"],1)
        def test_series(self):
            self.assertEqual(self.run_context(self.row(),series="OTHER")["candidate_count"],0)
        def test_unknown_stage(self):
            self.assertEqual(self.run_context(self.row(stage="APPROVED"))["candidate_count"],0)
        def test_unstructured(self):
            r=self.row();r[12]=""
            self.assertEqual(self.run_context(r)["counts"]["UNSTRUCTURED_REVIEW_REQUIRED"],1)
        def test_new_historical_stages(self):
            for stage in ("RETROSPECTIVE_EXPLORATION","RETROSPECTIVE_TEMPORAL_HOLDOUT"):
                q=self.run_context(self.row(stage=stage))
                self.assertEqual(q["candidate_count"],1)
                self.assertFalse(q["references"][0]["feature_input_allowed"])
        def test_cross_period(self):
            r=self.row("RI3-JRA-NAR-TEST",stage="RETROSPECTIVE_EXPLORATION",
                       period="JRA 2026-11-07〜12-26／NAR 2026-12-01〜24")
            q=self.run_context(r)
            self.assertEqual(q["candidate_count"],1)
            self.assertEqual(q["references"][0]["league_data_period"],"2026-12-01〜24")
            self.assertEqual(q["references"][0]["scope_leagues"],["JRA","NAR"])
        def test_cross_shared_future(self):
            r=self.row("RI3-JRA-NAR-TEST",stage="RETROSPECTIVE_TEMPORAL_HOLDOUT",
                       period="JRA 2026-11-07〜12-27／NAR 2026-12-01〜24")
            self.assertEqual(self.run_context(r)["counts"]["PERIOD_UNCONFIRMED_OR_TARGET_DAY"],1)
        def test_cross_missing_or_duplicate(self):
            for period in ("JRA 2026-11-07〜12-26","JRA 2026-11-07〜12-26／JRA 2026-12-01〜24"):
                r=self.row("RI3-JRA-NAR-TEST",period=period)
                self.assertEqual(self.run_context(r)["candidate_count"],0)
        def test_am_research_handoff(self):
            first=self.row("RI3-20261227-COMMON-TEST",period="正式台帳全収録期間")[:13]
            first[5]="限定受領と正式結果の照合条件"
            first[6]="探索結果"
            first[10]="587走"
            first[12]="RI3-KNOWLEDGE-TEST"
            second=first.copy(); second[0]="RI3-RESEARCH-"+"a"*64
            future=first.copy(); future[0]="RI3-FUTURE"; future[1]="2026-12-28"
            q=build_am_research_context([HEADER[:13], first, second, future],
                                        "2026-12-27T23:00:00+09:00")
            self.assertEqual(q["reference_count"],2)
            self.assertEqual(q["counts"]["RECORD_TIME_UNCONFIRMED"],1)
            self.assertEqual(q["references"][0]["knowledge_id"],"RI3-KNOWLEDGE-TEST")
            self.assertEqual(q["references"][0]["data_period"],"正式台帳全収録期間")
            self.assertEqual(q["references"][0]["explicit_id_scope"],[])
            self.assertFalse(q["prediction_authorized"])
            self.assertFalse(q["references"][0]["feature_input_allowed"])
            self.assertFalse(q["references"][1]["fixed_weight_allowed"])
            with self.assertRaises(ValueError):
                build_am_research_context([HEADER[:13],first,first],
                                          "2026-12-27T23:00:00+09:00")
            # Canonical A:M support must not weaken the existing A:V gate.
            legacy_gate=first.copy(); legacy_gate[0]="RI3-NAR-AM"; legacy_gate[12]=legacy_gate[0]
            self.assertEqual(self.run_context(legacy_gate)["candidate_count"],0)
        def test_am_explicit_correction_review(self):
            old=self.row("RI3-OLD")[:13]
            old[5]="evidence"; old[10]="10"
            correction=old.copy(); correction[0]="RI3-CORRECTION"; correction[12]="RI3-NEW-KNOWLEDGE"
            correction[3]="A2期間訂正"; correction[7]="A2の結論を保全し期間を訂正"
            q=build_am_research_context([HEADER[:13],old,correction],
                                         "2026-12-27T23:00:00+09:00")
            self.assertEqual([r["record_id"] for r in q["references"]],["RI3-CORRECTION"])
            self.assertEqual(q["held_correction_references"][0]["record_id"],"RI3-OLD")
            self.assertEqual(q["correction_review"][0]["candidate_target_record_id"],"RI3-OLD")
            self.assertFalse(q["correction_review"][0]["independent_identity_confirmed"])
            self.assertEqual(q["counts"]["CORRECTION_TARGET_REVIEW_REQUIRED"],1)
            self.assertEqual(sum(q["counts"].values()),q["records"])
            self.assertFalse(q["prediction_authorized"])
            # Theme-only, missing, or forward references cannot establish a link.
            for theme,policy in (("A2訂正","no reference"),("R99訂正","R99を訂正"),("R3訂正","R3を訂正")):
                correction[3]=theme; correction[7]=policy
                q=build_am_research_context([HEADER[:13],old,correction],"2026-12-27T23:00:00+09:00")
                self.assertEqual(q["reference_count"],2)
                self.assertEqual(q["correction_review"][0]["state"],"REVIEW_UNRESOLVED_CORRECTION")
                self.assertEqual(q["held_correction_references"],[])
        def test_same_year_short_dates(self):
            self.assertEqual(period_end("2026-11-07〜12-26"),date(2026,12,26))
            self.assertIsNone(period_end("2026-12-31〜01-01"))
        def test_cross_not_single_scope(self):
            r=self.row(period="JRA 2026-11-07〜12-26／NAR 2026-12-01〜24")
            self.assertEqual(self.run_context(r)["candidate_count"],0)
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(Tests)
    if not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful():
        raise SystemExit(1)

if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rows",type=Path)
    p.add_argument("--am-research",action="store_true",help="Private A:M research-only handoff")
    p.add_argument("--league",choices=("JRA","NAR"))
    p.add_argument("--snapshot-at")
    p.add_argument("--decision-at")
    p.add_argument("--target-post-at")
    p.add_argument("--series")
    p.add_argument("--limit",type=int,default=20)
    a=p.parse_args()
    if a.rows is None:
        self_test()
    elif a.am_research:
        if not a.snapshot_at:
            p.error("snapshot time required")
        print(json.dumps(build_am_research_context(json.loads(a.rows.read_text()),
                         a.snapshot_at),ensure_ascii=False))
    else:
        if not all((a.league,a.snapshot_at,a.decision_at,a.target_post_at)):
            p.error("league, snapshot, decision and target post required")
        print(json.dumps(build_context(json.loads(a.rows.read_text()),a.league,a.snapshot_at,
                 a.decision_at,a.target_post_at,series=a.series,limit=a.limit),ensure_ascii=False))

