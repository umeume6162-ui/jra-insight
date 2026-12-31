"""Shared, strictly retrospective model trial; never emits a live forecast."""
from collections import Counter, defaultdict
import json
import math
import sqlite3
from .core import canonical, digest

DOMAINS=("JRA","NAR")

def number(v):
    v=str(v or "").strip()
    return int(v) if v.isdecimal() and int(v)>0 else None

def scalar(v):
    return str(v).strip() if v is not None and str(v).strip() else None

def features(domain, track, size, horse, race):
    # Fields from official results may differ from snapshots at post time.
    # Use these solely for retrospective association and chronological evaluation.
    out={"domain":domain, "track":domain+":"+track, "field":str(size),
         "frame":scalar(horse.get("枠番")), "age":scalar(horse.get("年齢") or horse.get("齢")),
         "sex":scalar(horse.get("性別") or horse.get("性")),
         "number":scalar(horse.get("馬番")), "surface":scalar(race.get("芝ダート障害") or race.get("芝ダート区分")),
         "distance":scalar(race.get("距離m") or race.get("距離")),
         "weight":scalar(horse.get("斤量") or horse.get("負担重量")),
         "sire":scalar(horse.get("父馬名")), "dam":scalar(horse.get("母馬名")), "damsire":scalar(horse.get("母父馬名")),
         "jockey_label":scalar(horse.get("騎手") or horse.get("騎手名")),
         "trainer_label":scalar(horse.get("調教師")), "breeder_label":scalar(horse.get("生産牧場名"))}
    # Names of people are labels only; scope by domain, never assign an ID.
    for k in ("jockey_label","trainer_label","breeder_label"):
        if out[k] is not None: out[k]=domain+":"+out[k]
    return {k:v for k,v in out.items() if v is not None}

def normalize(domain, row):
    key,day,track,_,size,_,_,raw,_=row; size=int(size)
    data=json.loads(raw); race=data["race"]; runners=data["runners"]
    rid=data.get("race_id") or race.get("レースID")
    if rid and rid!=key: raise ValueError("race identity")
    if len(runners)!=size: raise ValueError("roster size")
    records=[]; seen=set(); ranked=0
    for h in runners:
        csv=h.get("csv",h)
        n=number(csv.get("馬番")); name=scalar(csv.get("馬名"))
        if not n or not name or n in seen: raise ValueError("horse identity")
        if h.get("horse_number") is not None and number(h["horse_number"])!=n: raise ValueError("horse number mismatch")
        if h.get("horse_name") is not None and scalar(h["horse_name"])!=name: raise ValueError("horse name mismatch")
        seen.add(n)
        rank=number(csv.get("着順"))
        if rank is not None: ranked+=1
        records.append({"race_id":key,"date":day,"domain":domain,"number":n,"rank":rank,
                        "features":features(domain,track,size,csv,race)})
    # For supervised trial, known numerical finishers are the population.
    # Cancelled/non-numeric finish statuses are kept in coverage, not relabeled.
    if ranked<4 or not {1,2,3}.issubset({v["rank"] for v in records}): return [],len(records)
    return [dict(r,label=int(r["rank"]<=3),field=ranked) for r in records if r["rank"] is not None],len(records)-ranked

def records_for_run(path, run_id):
    records=[]; coverage={d:Counter() for d in DOMAINS}
    with sqlite3.connect(path) as db:
        for d in DOMAINS:
            tab=f"RI3_{d}_RESULTS"
            verified=db.execute("SELECT status FROM snapshots WHERE run_id=? AND tab=?",(run_id,tab)).fetchone()
            if verified!=("STAGED_VERIFIED",): continue
            rows=db.execute("""SELECT v.row_json FROM snapshot_rows AS s JOIN versions AS v
                ON s.tab=v.tab AND s.race_id=v.race_id AND s.sha=v.sha WHERE s.run_id=? AND s.tab=? ORDER BY s.race_id""",(run_id,tab))
            for (raw,) in rows:
                coverage[d]["source_races"]+=1
                row=json.loads(raw)
                try: result,excluded=normalize(d,row)
                except (KeyError,TypeError,ValueError):
                    coverage[d]["invalid_races"]+=1; continue
                coverage[d]["excluded_runners"]+=excluded
                if result:
                    coverage[d]["eligible_races"]+=1
                    coverage[d]["eligible_runners"]+=len(result)
                    records.extend(result)
                else: coverage[d]["noneligible_races"]+=1
    return records,{k:dict(v) for k,v in coverage.items()}

def sigmoid(x):
    return 1/(1+math.exp(-max(-35,min(35,x))))

def offset(row):
    p=min(.99,3/row["field"])
    return math.log(p/(1-p))

def keys(row):
    return [json.dumps([k,v],ensure_ascii=False,separators=(",",":")) for k,v in sorted(row["features"].items())]

def predict(row, weights):
    return sigmoid(offset(row)+sum(weights.get(k,0.0) for k in keys(row)))

def fit(train):
    # Full-batch ridge logistic fit. Hyperparameters govern optimizer/regularization,
    # not fixed factor weights. Low-frequency categories shrink toward zero.
    vocab=Counter(k for r in train for k in keys(r))
    cases=[(offset(r),r["label"],[k for k in keys(r) if vocab[k]>=5]) for r in train]
    w={k:0.0 for k,n in vocab.items() if n>=5}
    for _ in range(40):
        gradient=defaultdict(float)
        for base,y,ks in cases:
            error=y-sigmoid(base+sum(w[k] for k in ks))
            for k in ks: gradient[k]+=error
        for k in w: w[k]+=0.35*(gradient[k]/len(cases)-0.002*w[k])
    return w

def metrics(rows, weights):
    by_race=defaultdict(list)
    base_err=model_err=0.0
    for r in rows:
        p=predict(r,weights); y=r["label"]
        model_err+=(p-y)**2; base_err+=(3/r["field"]-y)**2
        by_race[(r["domain"],r["race_id"])].append((p,r["number"],y))
    return {"races":len(by_race),"runners":len(rows),"model_brier":model_err/len(rows),
            "baseline_brier":base_err/len(rows),
            "top_rank_podium":sum(sorted(x,key=lambda a:(-a[0],a[1]))[0][2] for x in by_race.values()),
            "ties_for_top":sum(sum(z[0]==max(y[0] for y in x) for z in x)>1 for x in by_race.values())}

def select_common_split(records):
    """Select one chronological cut with both domains on either side.

    Preserve the existing 70% date cut if feasible. When one domain has
    shorter coverage, choose a shared cut that minimizes the worst deviation
    from the intended training date fraction across domains. All eligible
    records still enter either training or holdout; no domain-specific cut
    or future information is used.
    """
    from bisect import bisect_left
    dates=sorted({r["date"] for r in records})
    if len(dates)<4: raise ValueError("insufficient distinct dates")
    domain_dates={d:sorted({r["date"] for r in records if r["domain"]==d}) for d in DOMAINS}
    if any(len(v)<2 for v in domain_dates.values()):
        raise ValueError("insufficient independent domain samples")
    def fractions(cut):
        return [bisect_left(v,cut)/len(v) for v in domain_dates.values()]
    def feasible(cut):
        return all(0<f<1 for f in fractions(cut))
    preferred=dates[max(1,int(len(dates)*0.7))]
    if feasible(preferred): return preferred
    candidates=[d for d in dates[1:] if feasible(d)]
    if not candidates: raise ValueError("insufficient independent domain samples")
    def loss(cut):
        errors=[abs(f-0.7) for f in fractions(cut)]
        return max(errors),sum(errors),cut
    return min(candidates,key=loss)

def trial(path, run_id):
    records,coverage=records_for_run(path,run_id)
    split=select_common_split(records)
    train=[r for r in records if r["date"]<split]
    holdout=[r for r in records if r["date"]>=split]
    if not train or not holdout or any(not any(r["domain"]==d for r in part) for part in (train,holdout) for d in DOMAINS):
        raise ValueError("insufficient independent domain samples")
    weights=fit(train)
    if not weights or not any(abs(n)>1e-12 for n in weights.values()): raise ValueError("no fitted model")
    document={"schema":"ri3.rebuild.retrospective.v1","coverage":coverage,"split":split,
              "train_end":max(r["date"] for r in train),"holdout_start":min(r["date"] for r in holdout),
              "training_rows":len(train),"training_races":len({(r["domain"],r["race_id"]) for r in train}),
              "fits":weights,"validation":{d:metrics([r for r in holdout if r["domain"]==d],weights) for d in DOMAINS},
              "usage":"RETROSPECTIVE_ONLY_NOT_PROSPECTIVE_VALIDATION"}
    payload=canonical(document); checksum=digest(payload)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS trials(run_id TEXT PRIMARY KEY, sha TEXT, payload TEXT)")
        existing=db.execute("SELECT sha,payload FROM trials WHERE run_id=?",(run_id,)).fetchone()
        if existing and existing!=(checksum,payload): raise ValueError("trial changed on same run")
        db.execute("INSERT OR IGNORE INTO trials VALUES(?,?,?)",(run_id,checksum,payload))
    # Load a separate committed model and compute all holdout predictions again.
    with sqlite3.connect(path) as db:
        got=db.execute("SELECT sha,payload FROM trials WHERE run_id=?",(run_id,)).fetchone()
    if got!=(checksum,payload): raise RuntimeError("trial readback")
    restored=json.loads(got[1])
    for d in DOMAINS:
        if metrics([r for r in holdout if r["domain"]==d],restored["fits"])!=document["validation"][d]:
            raise RuntimeError("restored model scoring mismatch")
    return document

def evaluate_restored(path, run_id, document):
    """Reapply the preceding persisted estimator to strictly later recorded dates."""
    records,_=records_for_run(path,run_id)
    later=[r for r in records if r["date"]>document["train_end"]]
    if any(not any(r["domain"]==d for r in later) for d in DOMAINS):
        raise ValueError("no later domain evaluation")
    return {d:metrics([r for r in later if r["domain"]==d],document["fits"]) for d in DOMAINS}
