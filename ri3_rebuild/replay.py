"""Apply the prior saved card model, then compare with official results.
Historical replay only: never write reconstructed forecasts as live predictions.
"""
from collections import Counter
import json
import sqlite3
from .core import canonical,digest
from .paired import card,pair,rows_for
from .research import DOMAINS,predict

def replay(path,run_id,model):
    if model["status"]!="CARD_ONLY_HOLDOUT_FITTED": raise ValueError("model not fitted")
    summary={}; cases=[]
    with sqlite3.connect(path) as db:
        for d in DOMAINS:
            cards=rows_for(db,run_id,f"RI3_{d}_PRERACE")
            results=rows_for(db,run_id,f"RI3_{d}_RESULTS")
            count=Counter(); brier=baseline=0.
            for key,pre in sorted(cards.items()):
                if pre[1]<=model["train_end"]: continue
                count["later_cards"]+=1
                try:
                    roster=card(d,pre)
                    # Score the ENTIRE prerace roster before consulting outcomes.
                    scores={n:predict({"field":len(roster),"features":v[1]},model["fits"]) for n,v in roster.items()}
                except (ValueError,KeyError,TypeError): count["invalid_card"]+=1; continue
                ranking=sorted(scores,key=lambda n:(-scores[n],n))
                if key not in results: count["waiting_result"]+=1; continue
                res=results[key]
                try: labels,_=pair(d,pre,res)
                except (ValueError,KeyError,TypeError): count["invalid_pair"]+=1; continue
                if not labels: count["no_numeric_outcome"]+=1; continue
                known={r["number"]:r["label"] for r in labels}
                podium={n for n,y in known.items() if y}
                count["evaluated_races"]+=1; count["evaluated_runners"]+=len(known)
                count["scored_runners"]+=len(scores)
                for n,y in known.items():
                    brier+=(scores[n]-y)**2
                    baseline+=(3/len(roster)-y)**2
                # Abstain from a hit/miss decision if a selected runner lacks a numeric result.
                top=ranking[:min(5,len(ranking))]
                if ranking[0] in known:
                    count["top1_evaluable"]+=1; count["top1_podium"]+=int(ranking[0] in podium)
                if len(top)==5 and len(podium)==3 and all(n in known for n in top):
                    count["top5_evaluable"]+=1
                    count["top5_all_podium"]+=int(podium.issubset(top))
                    count["two_axes_podium"]+=int(set(top[:2]).issubset(podium))
                else: count["top5_unresolved"]+=1
                if len(ranking)>1 and scores[ranking[0]]==scores[ranking[1]]: count["top_score_ties"]+=1
                cases.append({"domain":d,"race_id":key,"day":pre[1],"card_sha":pre[8],"result_sha":res[8],
                              "ranking":[[n,round(scores[n],12)] for n in ranking],
                              "outcomes":[[n,known.get(n)] for n in ranking]})
            summary[d]=dict(count)
            if count["evaluated_runners"]:
                summary[d].update(brier=brier/count["evaluated_runners"],baseline_brier=baseline/count["evaluated_runners"])
    return {"schema":"ri3.rebuild.replay.v1","usage":"HISTORICAL_REPLAY_NOT_OFFICIAL_FORECAST",
            "model_id":"RI3-REBUILD-CARD-"+digest(canonical(model)),"train_end":model["train_end"],
            "summary":summary,"cases":cases}
