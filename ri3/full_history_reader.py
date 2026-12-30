"""Full-history read, research preparation and verified persistence helpers."""
import json
import os
from urllib.parse import quote
from full_history_foundation import build
from full_history_links import integrate
from full_history_received import join_received, join_jra_prerace
from full_history_metrics import analyze, FACTOR_DEFINITIONS, DIRECT_FORM_DEFINITIONS, CARD_RATE_DEFINITIONS, COMPOUND_DEFINITIONS, POOLED_PEDIGREE_FACTORS, POOLED_PEDIGREE_DEFINITION

TABLES = {"RI3_JRA_RESULTS":9,"RI3_NAR_RESULTS":9,"RI3_JRA_PRERACE":9,
          "RI3_NAR_PRERACE":9,"全出走馬成績":27,"全レース台帳":26,
          "馬マスター":13,"出走馬データ":26,"コースマスター":15,
          "騎手マスター":7,"調教師マスター":7,"生産者マスター":6,"血統・関係者分析":17,"コース・馬場分析":16}

def column(n):
    out = ""
    while n:
        n, r = divmod(n-1,26)
        out = chr(65+r)+out
    return out

def range_identity(area):
    """Compare complete A1 coordinates, accepting optional sheet-name quoting."""
    import re
    if not isinstance(area, str) or "!" not in area:
        raise ValueError("missing response range identity")
    sheet, coords = area.rsplit("!", 1)
    if sheet.startswith("'") and sheet.endswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    if not sheet or not re.fullmatch(r"[A-Z]+[1-9][0-9]*:[A-Z]+[1-9][0-9]*", coords):
        raise ValueError("invalid response range identity")
    return sheet, coords

def validated_block(expected, response, *, row_limit, width):
    if not isinstance(response, dict) or range_identity(response.get("range")) != range_identity(expected):
        raise ValueError("response range identity mismatch")
    if response.get("majorDimension", "ROWS") != "ROWS":
        raise ValueError("response is not row-major")
    # Sheets legitimately omits values for an entirely empty range and
    # trailing blank cells. Never truncate a response that exceeds its bounds.
    values = response.get("values", [])
    if (not isinstance(values, list) or len(values) > row_limit
        or any(not isinstance(row, list) or len(row)>width for row in values)):
        raise ValueError("response exceeds requested range bounds")
    return values

def read_all(get, *, chunk=200, progress=None, headers=None, batch_get=None, physical_rows=None):
    if chunk is not None and chunk < 1:
        raise ValueError("invalid chunk")
    meta = get("", {"fields":"sheets.properties(title,gridProperties(rowCount,columnCount))"})
    grids = {s["properties"]["title"]:s["properties"]["gridProperties"] for s in meta["sheets"]}
    if chunk is None:
        chunk = max(grids[name]["rowCount"] for name in TABLES)
    data = {}
    coverage = {}
    for name,width in TABLES.items():
        grid = grids[name]
        if grid["columnCount"] < width or grid["rowCount"] < 1:
            raise ValueError("source schema width or row count mismatch")
        coverage[name] = {"total_grid_rows":grid["rowCount"], "processed_grid_rows":0,
                          "nonempty_rows":0, "total_ranges":(grid["rowCount"]+chunk-1)//chunk,
                          "processed_ranges":0}
    total_ranges = sum(v["total_ranges"] for v in coverage.values())
    processed_ranges = 0
    def emit(name=None):
        if progress is not None:
            current = coverage[name] if name is not None else {}
            progress({"table":name, **current, "processed_ranges":processed_ranges,
                      "total_ranges":total_ranges, "remaining_ranges":total_ranges-processed_ranges,
                      "table_coverage":{k:dict(v) for k,v in coverage.items()}})
    emit()
    for name,width in TABLES.items():
        grid = grids[name]
        rows = []
        physical = [] if physical_rows is not None and name in physical_rows else None
        bounds = [(start, min(start+chunk-1,grid["rowCount"])) for start in range(1,grid["rowCount"]+1,chunk)]
        areas = [f"'{name}'!A{start}:{column(width)}{end}" for start,end in bounds]
        size = 4 if batch_get else 1
        for i in range(0, len(areas), size):
            group = areas[i:i+size]
            limits = bounds[i:i+size]
            if batch_get:
                result = batch_get(group)
                if not isinstance(result, list) or len(result) != len(group):
                    raise ValueError("batch response range count mismatch")
            else:
                result = [get("/values/"+quote(group[0],safe=""),{"valueRenderOption":"FORMATTED_VALUE"})]
            # Validate the entire batch before advancing any coverage.
            blocks = [validated_block(area, response, row_limit=end-start+1, width=width)
                      for area,response,(start,end) in zip(group,result,limits,strict=True)]
            for (start,end), values in zip(limits,blocks,strict=True):
                if start == 1 and (not values or not values[0] or not values[0][0]):
                    raise ValueError("missing source header")
                if physical is not None:
                    physical.extend(values + [[] for _ in range(end-start+1-len(values))])
                for offset,row in enumerate(values):
                    if start+offset == 1:
                        if headers is not None:
                            headers[name] = row
                        continue
                    if any(v not in ("",None) for v in row):
                        rows.append(row+[""]*(width-len(row)))
                processed_ranges += 1
                coverage[name].update(processed_grid_rows=end, nonempty_rows=len(rows),
                                      processed_ranges=coverage[name]["processed_ranges"]+1)
                emit(name)
        data[name] = rows
        if physical is not None:
            physical_rows[name] = physical
    return data

def summarize(data, headers=None, *, private_details=False, record_view=None):
    legacy_research_rows = []
    legacy_held = 0
    legacy_held_details = {}
    if headers is not None:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from jra_legacy_migration import inherited_plan
        now = datetime.now(ZoneInfo('Asia/Tokyo'))
        existing = {r[0]: r for r in data['RI3_JRA_RESULTS']}
        candidates, _, held = inherited_plan(
            [headers['全レース台帳']] + data['全レース台帳'],
            [headers['全出走馬成績']] + data['全出走馬成績'],
            existing, now.date(), now.isoformat(), held_details=legacy_held_details)
        legacy_research_rows = list(candidates.values())
        legacy_held = len(held)
    result = build({"JRA":data["RI3_JRA_RESULTS"] + legacy_research_rows,"NAR":data["RI3_NAR_RESULTS"]},
                   data["全出走馬成績"],data["全レース台帳"],legacy_held_keys=legacy_held_details)
    links = integrate(result["records"],data["馬マスター"],data["出走馬データ"])
    received = join_received(result["records"],data["RI3_NAR_PRERACE"])
    jra_cards = join_jra_prerace(result["records"],data["RI3_JRA_PRERACE"])
    if record_view is not None:
        record_view.update(result["records"])
    from collections import Counter
    legacy_held_reason_counts=dict(Counter(legacy_held_details.values()))
    return {"research":analyze(result["records"], private_details=private_details),"received_links":received,"jra_prerace_links":jra_cards,"master_history_links":links,"source_rows":{k:len(v) for k,v in data.items()},
            "result_races":result["race_count"],"legacy_research_only_races":len(legacy_research_rows),"legacy_held_races":legacy_held,"legacy_held_reasons":legacy_held_details,
            "legacy_held_reason_counts":legacy_held_reason_counts,
            "integration":result["counts"],
            "conflicts":len(result["conflicts"]),"prediction_authorized":False,
            "masters_and_prerace_integrated":False}

def research_record(summary, *, observed_at, period, source_digest, source_url):
    """Prepare an A:M research record; no write authority or prediction adoption."""
    import hashlib
    import re
    if not re.fullmatch(r"[0-9a-f]{64}", source_digest) or not period or not observed_at:
        raise ValueError("research provenance required")
    if summary.get("prediction_authorized") is not False:
        raise ValueError("retrospective summary required")
    canonical = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    key = hashlib.sha256(("RI3-retrospective-v1|" + source_digest + "|" + period + "|" + canonical).encode()).hexdigest()
    record_id = "RI3-RESEARCH-" + key
    row = [record_id, observed_at, "", "全期間事後研究・探索集計",
           "条件別の好走傾向を探索する", canonical,
           "探索研究・固定評価未採用", "独立検証後に採否判定",
           source_url, period, str(summary["result_races"]) + "R",
           "次回研究で適用条件・反例・時点を確認", record_id]
    if any(len(str(v)) > 45000 for v in row):
        raise ValueError("research record exceeds safe cell size; partition required")
    return row

RESEARCH_HEADER = ["記録ID","記録日時","レースID","テーマ","事前仮説","確認事実","検証結果","改善方針","根拠URL","データ期間","サンプル数","次回確認","知見ID"]

def save_research_record(row, read_rows, append_row):
    """Adapter contract: caller must hold existing writer exclusion.
    read_rows must independently fetch the entire A:M range, including header.
    append_row must target only the existing research sheet using RAW values.
    """
    if len(row) != 13 or not row[0].startswith("RI3-RESEARCH-") or row[0] != row[12]:
        raise ValueError("invalid research record")
    def find(*, exact=False):
        rows = read_rows()
        if not rows or rows[0] != RESEARCH_HEADER:
            raise ValueError("research header mismatch")
        matches = [r for r in rows[1:] if r and r[0] == row[0]]
        if len(matches) > 1:
            raise ValueError("duplicate research ID")
        if matches:
            same = (matches[0] == row) if exact else (matches[0][:1] + matches[0][2:] == row[:1] + row[2:])
            if not same:
                raise ValueError("research ID content conflict")
        return bool(matches)
    if find():
        return "ALREADY_PRESENT_VERIFIED"
    append_row(list(row))
    if not find(exact=True):
        raise RuntimeError("research save readback unconfirmed")
    return "SAVED_VERIFIED"

class ResearchBatchIncomplete(RuntimeError):
    """Stopped safely; verified receipts and pending IDs are private task state."""
    def __init__(self, receipts, pending_ids):
        super().__init__("research batch incomplete; inspect receipt and resume via preflight")
        self.receipts = receipts
        self.pending_ids = pending_ids


def save_research_records(rows, read_rows, append_row, *, append_rows=None):
    """Save candidates with the existing exclusive RAW research writer.

    One full independent preflight read and one post-write read, not two
    full reads for every partition. Never retries an uncertain append.
    Caller retains writer exclusion for the entire call. No new permission,
    sheet, API, or writer is supplied by this adapter.
    """
    candidates = [list(row) for row in rows]
    expected = {}
    for row in candidates:
        if (len(row) != 13 or not isinstance(row[0], str)
                or not row[0].startswith("RI3-RESEARCH-") or row[0] != row[12]
                or row[0] in expected):
            raise ValueError("invalid or duplicate research candidate ID")
        expected[row[0]] = row
    if not expected:
        return {}

    def read_matches():
        actual = read_rows()
        if not actual or actual[0] != RESEARCH_HEADER:
            raise ValueError("research header mismatch")
        matched = {}
        for row in actual[1:]:
            if not row or row[0] not in expected:
                continue
            if row[0] in matched:
                raise ValueError("duplicate research ID")
            matched[row[0]] = list(row)
        return matched

    existing = read_matches()
    receipts = {}
    # Check every candidate before making ANY change.
    for key, row in existing.items():
        target = expected[key]
        if row[:1] + row[2:] != target[:1] + target[2:]:
            raise ValueError("research ID content conflict")
        receipts[key] = "ALREADY_PRESENT_VERIFIED"
    pending = [key for key in expected if key not in existing]
    if not pending:
        return receipts

    # Byte-bounded multi-row RAW append, not a population limit. The
    # ASCII-escaped JSON is a conservative estimate of request body size.
    # Plan all chunks before the first write; no uncertain POST is retried.
    batches = []
    if append_rows is None:
        batches = [[key] for key in pending]
    else:
        part = []
        used = 128  # JSON request envelope and safety margin
        for key in pending:
            size = len(json.dumps(expected[key], ensure_ascii=True).encode("utf-8")) + 2
            if size + 128 > 1_000_000:
                raise ValueError("single research row exceeds append capacity")
            if part and used + size > 1_000_000:
                batches.append(part)
                part = []
                used = 128
            part.append(key)
            used += size
        if part:
            batches.append(part)
    attempted = []
    uncertain = set()
    for batch in batches:
        attempted.extend(batch)
        try:
            if append_rows is None:
                append_row(expected[batch[0]].copy())
            else:
                append_rows([expected[key].copy() for key in batch])
        except Exception:
            # A remote request may have committed despite an unknown response.
            # No subsequent append; independently reread every attempted ID.
            uncertain = set(batch)
            break
    try:
        after = read_matches()
    except Exception:
        # A write may have arrived; only preflight-confirmed IDs are known.
        raise ResearchBatchIncomplete(receipts, pending) from None
    for key, row in existing.items():
        if after.get(key) != row:
            raise ValueError("existing research record changed during batch")
    for key in attempted:
        if key not in after:
            continue
        if after[key] != expected[key]:
            raise ValueError("research batch exact A:M readback conflict")
        receipts[key] = ("SAVED_VERIFIED_AFTER_UNKNOWN_RESPONSE"
                         if key in uncertain else "SAVED_VERIFIED")
    remaining = [key for key in expected if key not in receipts]
    if remaining:
        raise ResearchBatchIncomplete(receipts, remaining)
    return receipts


def snapshot_identity(data, headers):
    """Identify the full source window and content without publishing rows."""
    import hashlib
    from datetime import date
    dates = []
    for name in ("RI3_JRA_RESULTS", "RI3_NAR_RESULTS"):
        dates.extend(date.fromisoformat(r[1]) for r in data[name])
    # Include the legacy source window, even when some races remain held.
    legacy_header = headers["全レース台帳"]
    index = legacy_header.index("開催日")
    for row in data["全レース台帳"]:
        try:
            dates.append(date.fromisoformat(row[index]))
        except (ValueError, IndexError):
            continue
    if not dates:
        raise ValueError("no dated result source")
    digest = hashlib.sha256(json.dumps({"headers": headers, "data": data},
        ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return f"{min(dates).isoformat()}/{max(dates).isoformat()} (source window)", digest

def prepare_snapshot_record(data, headers, summary, *, observed_at, source_url):
    """Bind the record to the actual input snapshot, not merely aggregate counts."""
    period, digest = snapshot_identity(data, headers)
    return research_record(summary, observed_at=observed_at, period=period,
        source_digest=digest, source_url=source_url)

FACTOR_NAMES = {"sire":"父","dam":"母","damsire":"母父","breeder_label":"生産者名",
                "frame":"枠","jockey_label":"騎手名","trainer_label":"調教師名",
                "carried_weight":"斤量","body_weight_band":"馬体重20kg帯","body_weight_change":"馬体重増減",
                "age":"年齢","sex":"性別","age_sex":"年齢×性別",
                "horse_number":"馬番","age_carried_weight":"年齢×斤量",
                "fourth_corner_band":"4角位置帯","closing_rank":"上がり3F順位",
                "prior_recorded_finish":"収録直近着順","prior_recorded_gap":"収録間隔","prior_recorded_corner":"収録直近4角位置帯",
                "prior_recorded_two_pattern":"収録前2走複勝圏推移",
                "card_recent_finish":"出走表明記前走着順","card_recent_gap":"出走表明記前走間隔","card_recent_two_pattern":"出走表明記前2走複勝圏推移",
                "reported_career_band":"原本掲載通算複勝率帯","reported_course_band":"原本掲載競馬場複勝率帯",
                "reported_distance_band":"原本掲載当距離複勝率帯",
                "card_career_band":"出走情報掲載通算複勝率帯","card_course_band":"出走情報掲載競馬場複勝率帯",
                "card_distance_band":"出走情報掲載当距離複勝率帯","card_course_distance_band":"出走情報掲載競馬場×当距離複勝率帯",
                "card_recent_finish_gap":"前走着順×出走間隔","age_weight_change":"年齢×馬体重増減","sex_carried_weight":"性別×斤量",
                "sire_distance_band":"父×距離帯・馬場","damsire_distance_band":"母父×距離帯・馬場",
                "sire_card_finish":"父×出走表明記前走着順","damsire_card_finish":"母父×出走表明記前走着順",
                "learned_card_model":"AI評価モデル時系列学習"}

def factor_research_records(summary, factor, *, observed_at, period, source_digest,
                            source_url, detail_units=30000):
    """Private deterministic A:M candidates, one theme across every condition.

    Partition by cell capacity, not a limit on population or group count.
    A returned partition is not a completed theme or a saved record.
    Names are descriptive source labels, not official cross-horse IDs.
    """
    import hashlib
    import re
    from datetime import datetime
    if (factor not in FACTOR_NAMES or not re.fullmatch(r"[0-9a-f]{64}",source_digest)
        or not period or datetime.fromisoformat(observed_at).utcoffset() is None
        or not isinstance(detail_units,int) or not 1<=detail_units<=30000
        or summary.get("prediction_authorized") is not False):
        raise ValueError("invalid private factor record request")
    profile=summary["research"]["factor_profiles"]
    groups=[g for g in profile["private_condition_groups"] if g["factor"]==factor]
    if not groups:
        return []
    coverage=profile["coverage"][factor]
    if (len(groups)!=coverage["condition_groups"]
            or sum(g["observed"]["n"] for g in groups)!=coverage["observations"]
            or sum(g["observed"]["top3"] for g in groups)!=coverage["top3"]):
        raise ValueError("factor detail coverage mismatch")
    def canonical(obj):
        return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    def units(text):
        return len(text.encode("utf-16-le"))//2
    parts=[]
    current=[]
    used=2
    for g in groups:
        size=units(canonical(g))+1
        if size+2>detail_units:
            raise ValueError("single condition exceeds cell partition capacity")
        if current and used+size>detail_units:
            parts.append(current)
            current=[]
            used=2
        current.append(g)
        used+=size
    if current:
        parts.append(current)
    common={"schema":"ri3.private.factor-exploration.v1","factor":factor,
        "source_snapshot_sha256":source_digest,"source_rows":summary["source_rows"],
        "source_result_races":summary["result_races"],"source_window":period,
        "legacy_held_races":summary.get("legacy_held_races",0),
        "all_condition_groups":len(groups),"all_factor_observations":coverage["observations"],
        "missing_factor_or_outcome":profile["missing"].get(factor,0),
        "pedigree_label_conflicts":profile["pedigree_conflicts"].get(factor,0),
        "partition_count":len(parts),"prediction_authorized":False,
        "fixed_weight_authorized":False,"identity_resolution":False,
        "comparison":"Other labels in same explicit domain/track/surface/distance/going; good-going reference for same label/track/surface/distance when available. Unknown condition has no matched comparison. Unadjusted, no causal inference. Rates are 0-1; unknown is null."}
    if factor in FACTOR_DEFINITIONS:
        common["factor_definition"]=FACTOR_DEFINITIONS[factor]
    if factor in ("sire","dam","damsire"):
        common["pedigree_source_counts"]=profile.get("pedigree_sources",{}).get(factor,{})
        common["jra_card_pedigree_coverage"]=profile.get("card_pedigree_coverage",{}).get(factor,{})
    if factor in ("age","sex","age_sex"):
        common["demographic_source_conflicts"]=profile.get("demographic_conflicts",{}).get(factor,0)
        common["label_definition"]={
            "age":"Explicit positive race age; reconciled result/verified legacy/received source",
            "sex":"Explicit normalized 牡/牝/せん only",
            "age_sex":"Both age and sex explicit and non-conflicting"}[factor]
    if factor in ("carried_weight","body_weight_band","body_weight_change"):
        common["numeric_source_conflicts"]=profile.get("numeric_conflicts",{}).get(factor,0)
        common["label_definition"]={"carried_weight":"Exact explicit positive carried kg, normalized decimal",
            "body_weight_band":"Explicit positive integer body kg, disjoint 20kg bands",
            "body_weight_change":"Explicit signed change: <=-10, -9..-1, 0, 1..9, >=10 kg"}[factor]
    if factor == "horse_number":
        common["label_definition"]="Validated official result race/runner number; not a horse identity"
    if factor == "age_carried_weight":
        common["label_definition"]="Both explicit reconciled race age and exact carried kg; no inferred values"
        common["age_source_conflicts"]=profile.get("demographic_conflicts",{}).get("age",0)
        common["weight_source_conflicts"]=profile.get("numeric_conflicts",{}).get("carried_weight",0)
    if factor == "fourth_corner_band":
        common["label_definition"]="Actual final fourth-corner relative field thirds; source group crossing a boundary is unknown. Not intrinsic running style or pre-race input."
    if factor == "closing_rank":
        common["label_definition"]="Explicit positive closing 3F within complete ranked finisher field; equal times share competition rank. Result-only, never pre-race input."
    if factor in ("prior_recorded_finish","prior_recorded_gap","prior_recorded_corner"):
        common["label_definition"]="Last uniquely linked earlier recorded ranked result, same domain official ID and name; not actual previous start. Date gaps are recorded gaps, not proven rest. Earlier source observation before target race day is separately counted; no prospective authorization."
        common["prior_recorded_coverage"]=profile["prior_recorded_coverage"].get(factor,{})
    if factor=="prior_recorded_two_pattern":
        common["label_definition"]="Two most recent uniquely linked earlier recorded ranked results, same domain official ID and name, in chronological order; top3/outside transition. Not actual preceding starts. Both source observations before target day required for time-proven coverage. Retrospective only."
        common["prior_recorded_coverage"]=profile["prior_recorded_coverage"].get(factor,{})
    if factor in DIRECT_FORM_DEFINITIONS:
        common["label_definition"]=DIRECT_FORM_DEFINITIONS[factor]
        common["direct_form_coverage"]=profile["direct_form_coverage"].get(factor,{})
    if factor in CARD_RATE_DEFINITIONS:
        common["label_definition"]=CARD_RATE_DEFINITIONS[factor]
        common["card_rate_coverage"]=profile["card_rate_coverage"].get(factor,{})
    if factor in COMPOUND_DEFINITIONS:
        common["label_definition"]=COMPOUND_DEFINITIONS[factor]
        common["component_comparison"]="Within the same explicit race condition, compare only runners with both fields present, holding one component fixed and varying the other. No causal effect, fixed scoring, or pre-race authorization."
    if factor in POOLED_PEDIGREE_FACTORS:
        common["aggregation_scope"]=POOLED_PEDIGREE_DEFINITION
        source_factor="damsire" if factor.startswith("damsire_") else "sire"
        common["pedigree_source_counts"]=profile.get("pedigree_sources",{}).get(source_factor,{})
        common["jra_card_pedigree_coverage"]=profile.get("card_pedigree_coverage",{}).get(source_factor,{})
        common["pedigree_label_conflicts"]=profile.get("pedigree_conflicts",{}).get(source_factor,0)
        common["comparison"]="Pooled tracks within domain/surface/distance band/going, other labels within this same pooled condition; not track-adjusted. Good-going reference in the same pool. Unknown conditions have no matched comparison."
    output=[]
    cursor=0
    for i,part in enumerate(parts,1):
        n=sum(g["observed"]["n"] for g in part)
        detail={**common,"partition":i,"group_start":cursor+1,
                "group_end":cursor+len(part),"partition_observations":n,
                "conditions":part}
        cursor+=len(part)
        evidence=canonical(detail)
        record_id="RI3-RESEARCH-"+hashlib.sha256(("RI3-factor-v1|"+evidence).encode()).hexdigest()
        row=[record_id,observed_at,"",f"全期間事後探索・{FACTOR_NAMES[factor]} ({i}/{len(parts)})",
            "同一競走条件におけるラベル別の好走・凡走傾向を探索",evidence,
            "事後記述・比較未補正・固定評価未採用（母数と反例は確認事実）",
            "少数例・欠損・相違を保留し、独立期間で再検証",
            source_url,period,f"{n}走（当区分）／{coverage['observations']}走（全対象）",
            "全区分のID・保存・独立再読を確認し、別期間で検証",record_id]
        if any(units(str(v))>45000 for v in row):
            raise ValueError("factor record exceeds safe cell size")
        output.append(row)
    if cursor!=len(groups):
        raise RuntimeError("factor partition coverage mismatch")
    return output

def prepare_factor_records(get, *, batch_get, progress, observed_at, source_url, factor):
    """Formal private research task only; same full-period read and source gates.

    Caller checks existing research IDs and saves with the existing exclusive
    research writer. Does not write, run a task, or authorize a prediction.
    Never call from the public workflow or print private candidates.
    """
    headers={}
    data=read_all(get,progress=progress,headers=headers,batch_get=batch_get)
    summary=summarize(data,headers=headers,private_details=True)
    period,digest=snapshot_identity(data,headers)
    return factor_research_records(summary,factor,observed_at=observed_at,
        period=period,source_digest=digest,source_url=source_url)

def persist_progress(path, event):
    # Aggregate metadata only; never store source rows or credentials.
    import tempfile
    from pathlib import Path
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".progress-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(event, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def prepare_read_only(get, *, batch_get, progress, observed_at, source_url):
    """Return an A:M candidate and aggregate receipt inside the caller process.
    
    Only the authorized official research task may use the candidate with its
    existing private research writer. This function never writes to Sheets,
    emits raw data or authorizes prediction. Public CI uses synthetic data only.
    """
    headers = {}
    data = read_all(get, progress=progress, headers=headers, batch_get=batch_get)
    summary = summarize(data, headers=headers)
    record = prepare_snapshot_record(data, headers, summary,
        observed_at=observed_at, source_url=source_url)
    return record, acceptance_receipt(summary, record)

def acceptance_receipt(summary, record):
    """Diagnostic receipt allowlist: no research values, labels or source URL."""
    if summary.get("prediction_authorized") is not False:
        raise ValueError("retrospective summary required")
    return {"status":"RI3_READ_ONLY_CANDIDATE_PREPARED",
            "prepared_research_id":record[0],
            "source_rows":dict(summary["source_rows"]),
            "result_races":summary["result_races"],
            "legacy_held_races":summary["legacy_held_races"],
            "legacy_held_reason_counts":dict(summary.get("legacy_held_reason_counts",{})),
            "legacy_held_rows_excluded":summary.get("integration",{}).get("legacy_held_rows_excluded",0),
            "jra_prerace_link_counts":dict(summary.get("jra_prerace_links",{})),
            "nar_received_link_counts":dict(summary.get("received_links",{})),
            "conflicts":summary["conflicts"],
            "prediction_authorized":False,"writes":0,
            "official_research_saved":False}

def self_test():
    from urllib.parse import unquote
    def get(path,params):
        if not path:
            return {"sheets":[{"properties":{"title":k,"gridProperties":{"rowCount":5,"columnCount":v}}} for k,v in TABLES.items()]}
        area = unquote(path.removeprefix("/values/"))
        if "A1:" in area:
            values=[["header"],["first"]]
        elif "A3:" in area:
            values=[[],["later"]]
        else:
            values=[["last"]]
        return {"range":area,"majorDimension":"ROWS","values":values}
    events = []
    data = read_all(get,chunk=2,progress=events.append)
    assert len(events) == 1 + 3 * len(TABLES)
    assert events[0]["remaining_ranges"] == 3 * len(TABLES)
    assert events[-1]["remaining_ranges"] == 0
    assert all(v["processed_grid_rows"]==5 and v["processed_ranges"]==3
               for v in events[-1]["table_coverage"].values())
    assert events[-1]['processed_ranges'] == events[-1]['total_ranges']
    assert events[-1]['processed_grid_rows'] == 5
    assert all([r[0] for r in rows]==["first","later","last"] for rows in data.values())
    assert len(data)==len(TABLES)
    calls = []
    def fake_batch(areas):
        calls.append(areas)
        return [get('/values/'+quote(a,safe=''),{}) for a in areas]
    assert read_all(get,chunk=2,batch_get=fake_batch) == data
    assert len(calls) == len(TABLES)
    # Real Sheets responses may omit quotes around a simple tab name.
    assert validated_block("'RI3_JRA_RESULTS'!A1:I2",
        {"range":"RI3_JRA_RESULTS!A1:I2","majorDimension":"ROWS"},
        row_limit=2,width=9)==[]
    # No false progress or accepted rows for wrong order, shape or bounds.
    from copy import deepcopy
    def reject_batch(change):
        observed=[]
        def bad_batch(areas):
            return change(deepcopy(fake_batch(areas)))
        try:
            read_all(get,chunk=2,batch_get=bad_batch,progress=observed.append)
        except ValueError:
            assert len(observed)==1 and observed[0]["processed_ranges"]==0
        else:
            raise AssertionError("invalid batch accepted")
    reject_batch(lambda r:list(reversed(r)))
    reject_batch(lambda r:r[:-1])
    reject_batch(lambda r:[{**r[0],"range":"Other!A1:I2"},*r[1:]])
    reject_batch(lambda r:[{**r[0],"range":"RI3_JRA_RESULTS!A1:I3"},*r[1:]])
    reject_batch(lambda r:[{**r[0],"majorDimension":"COLUMNS"},*r[1:]])
    reject_batch(lambda r:[{**r[0],"values":[["x"]]*3},*r[1:]])
    reject_batch(lambda r:[{**r[0],"values":[["x"]*10]},*r[1:]])
    reject_batch(lambda r:[{**r[0],"values":[]},*r[1:]])
    sample = {"prediction_authorized": False, "result_races": 2}
    args = dict(period="2026-01-01/2026-01-02", source_digest="a"*64, source_url="https://www.jra.go.jp/")
    first = research_record(sample, observed_at="2026-01-03", **args)
    second = research_record(sample, observed_at="2026-01-04", **args)
    assert len(first) == 13 and first[0] == second[0] == first[12]
    stored = [RESEARCH_HEADER.copy()]
    read = lambda: [r.copy() for r in stored]
    assert save_research_record(first, read, stored.append) == 'SAVED_VERIFIED'
    assert save_research_record(second, read, stored.append) == 'ALREADY_PRESENT_VERIFIED'
    assert len(stored) == 2
    # New writes require exact A:M readback, while an already-present,
    # identical deterministic ID preserves its original observation time.
    wrong_time=[RESEARCH_HEADER.copy()]
    def alter_time(row):
        row[1]="unexpected time"
        wrong_time.append(row)
    try:
        save_research_record(first,lambda:wrong_time,alter_time)
    except ValueError:
        pass
    else:
        raise AssertionError("altered observation time accepted on new write")
    try:
        save_research_record(first,lambda:[RESEARCH_HEADER.copy()],lambda row:None)
    except RuntimeError:
        pass
    else:
        raise AssertionError("missing readback accepted")
    receipt=acceptance_receipt({**sample,"source_rows":{"T":2},"legacy_held_races":0,
        "conflicts":0,"research":{"private":"synthetic sensitive research values"}},first)
    assert receipt["writes"]==0 and not receipt["official_research_saved"]
    assert receipt["legacy_held_rows_excluded"] == 0
    assert receipt["nar_received_link_counts"] == {}
    # Synthetic private factor records: all groups preserved across partitions,
    # same snapshot gives identical IDs, no detail crosses the public receipt.
    from full_history_metrics import factor_profiles
    cases={}
    for i in range(6):
        cases[i]={"domain":"NAR","race_id":f"test{i}","date":"2026-01-01",
          "raw":{"csv":{"父馬名":"PRIVATE_TEST_"+str(i)}},"finish":i+1}
    profile=factor_profiles(cases,private_details=True)
    private={**sample,"source_rows":{"T":6},"research":{"factor_profiles":profile}}
    fargs=dict(period=args["period"],source_digest=args["source_digest"],source_url=args["source_url"],
               detail_units=1500)
    rows=factor_research_records(private,"sire",observed_at="2026-01-03T00:00:00+09:00",**fargs)
    again=factor_research_records(private,"sire",observed_at="2026-01-04T00:00:00+09:00",**fargs)
    assert len(rows)>1 and [v[0] for v in rows]==[v[0] for v in again]
    pieces=[json.loads(v[5]) for v in rows]
    assert sum(len(p["conditions"]) for p in pieces)==6
    assert sum(p["partition_observations"] for p in pieces)==6
    assert pieces[0]["group_start"]==1 and pieces[-1]["group_end"]==6
    assert all(p["partition_count"]==len(rows) and not p["prediction_authorized"] for p in pieces)
    assert factor_research_records(private,"dam",observed_at="2026-01-03T00:00:00+09:00",**fargs)==[]
    public=acceptance_receipt({**private,"legacy_held_races":0,"conflicts":0},first)
    assert "PRIVATE_TEST" not in json.dumps(public)
    saved=[RESEARCH_HEADER.copy()]
    for row in rows:
        assert save_research_record(row,lambda:saved,saved.append)=="SAVED_VERIFIED"
    for row in again:
        assert save_research_record(row,lambda:saved,saved.append)=="ALREADY_PRESENT_VERIFIED"
    # Multi-partition save: two complete reads, no duplicate append, exact
    # independent reread, preflight all conflicts, resume a partial batch.
    bulk = [RESEARCH_HEADER.copy()]
    bulk_reads = []
    def bulk_read():
        bulk_reads.append(1)
        return [r.copy() for r in bulk]
    assert set(save_research_records(rows, bulk_read, bulk.append).values()) == {"SAVED_VERIFIED"}
    assert len(bulk_reads) == 2 and len(bulk) == len(rows)+1
    assert set(save_research_records(again, bulk_read, bulk.append).values()) == {"ALREADY_PRESENT_VERIFIED"}
    assert len(bulk_reads) == 3 and len(bulk) == len(rows)+1
    multi = [RESEARCH_HEADER.copy()]
    calls = []
    def append_many(batch):
        calls.append(len(batch))
        multi.extend(batch)
    assert set(save_research_records(rows, lambda:multi, None, append_rows=append_many).values()) == {"SAVED_VERIFIED"}
    assert calls == [len(rows)] and len(multi)==len(rows)+1
    uncertain_rows = [RESEARCH_HEADER.copy()]
    calls.clear()
    def unknown_many(batch):
        calls.append(len(batch))
        uncertain_rows.extend(batch[:1])
        raise TimeoutError("unknown response")
    try:
        save_research_records(rows, lambda:uncertain_rows, None, append_rows=unknown_many)
    except ResearchBatchIncomplete as exc:
        assert exc.receipts == {rows[0][0]:"SAVED_VERIFIED_AFTER_UNKNOWN_RESPONSE"}
        assert exc.pending_ids == [row[0] for row in rows[1:]]
    else:
        raise AssertionError("uncertain multi-row append reported complete")
    assert calls == [len(rows)] and len(uncertain_rows)==2
    assert set(save_research_records(again,lambda:uncertain_rows,None,append_rows=uncertain_rows.extend).values()) == {"ALREADY_PRESENT_VERIFIED","SAVED_VERIFIED"}
    conflicted = [RESEARCH_HEADER.copy(), rows[-1].copy()]
    conflicted[-1][5] = "changed"
    try:
        save_research_records(rows, lambda:conflicted, conflicted.append)
    except ValueError:
        assert len(conflicted) == 2
    else:
        raise AssertionError("batch preflight conflict accepted")
    partial = [RESEARCH_HEADER.copy()]
    def interrupted_append(row):
        partial.append(row)
        raise TimeoutError("unknown response")
    try:
        save_research_records(rows, lambda:partial, interrupted_append)
    except ResearchBatchIncomplete as exc:
        assert exc.receipts == {rows[0][0]:"SAVED_VERIFIED_AFTER_UNKNOWN_RESPONSE"}
        assert exc.pending_ids == [r[0] for r in rows[1:]]
    else:
        raise AssertionError("partial batch reported complete")
    assert len(partial) == 2
    assert save_research_records(again, lambda:partial, partial.append)[rows[0][0]] == "ALREADY_PRESENT_VERIFIED"
    assert len(partial) == len(rows)+1
    try:
        save_research_records(rows, lambda:[RESEARCH_HEADER.copy()], lambda row:None)
    except ResearchBatchIncomplete as exc:
        assert not exc.receipts and len(exc.pending_ids) == len(rows)
    else:
        raise AssertionError("missing batch readback accepted")
    changed_after = [RESEARCH_HEADER.copy()]
    def alter_batch_time(row):
        row[1] = "unexpected"
        changed_after.append(row)
    try:
        save_research_records(rows, lambda:changed_after, alter_batch_time)
    except ValueError:
        pass
    else:
        raise AssertionError("changed new observation accepted")
    try:
        save_research_records([rows[0], rows[0]], lambda:bulk, bulk.append)
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate input accepted")
    nar_receipt=acceptance_receipt({**sample,"source_rows":{"T":2},"legacy_held_races":0,
        "conflicts":0,"received_links":{"audited_receipts":1,"joined":2}},first)
    assert nar_receipt["nar_received_link_counts"] == {"audited_receipts":1,"joined":2}
    held_receipt=acceptance_receipt({**sample,"source_rows":{"T":2},"legacy_held_races":1,
        "legacy_held_reason_counts":{"OFFICIAL_RUNNER_IDENTITY_OR_FINISH_MISMATCH":1},
        "legacy_held_reasons":{"private-race-key":"OFFICIAL_RUNNER_IDENTITY_OR_FINISH_MISMATCH"},
        "integration":{"legacy_held_rows_excluded":2},"conflicts":0},first)
    assert held_receipt["legacy_held_rows_excluded"] == 2
    assert "private-race-key" not in json.dumps(held_receipt)
    assert receipt["prepared_research_id"]==first[0]
    assert "synthetic sensitive" not in json.dumps(receipt)
    assert args["source_url"] not in json.dumps(receipt)
    assert first[5] not in json.dumps(receipt)
    conflict = first.copy()
    conflict[5] = 'changed'
    try:
        save_research_record(conflict, read, stored.append)
    except ValueError:
        pass
    else:
        raise AssertionError('conflicting record accepted')
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'progress.json'
        persist_progress(path, events[0])
        persist_progress(path, events[-1])
        assert json.loads(path.read_text(encoding='utf-8')) == events[-1]

if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["self-test"]:
        self_test()
    else:
        raise SystemExit("Specify self-test")

