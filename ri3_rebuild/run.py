"""Owner shadow-run entry point. Writes private checkpoints and retrospective research only."""
import argparse
import json
from .core import run_snapshot, canonical, digest
from .sheets import SheetsReader
from .research import trial, evaluate_restored
from .registry import Registry, CardRegistry, ReplayRegistry
from .replay import replay
from .formal import FormalWriter, make_row
import os
from .paired import trial_card, verify_card

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--private-db",required=True)
    parser.add_argument("--run-id",required=True)
    parser.add_argument("--daily",action="store_true")
    args=parser.parse_args()
    from .daily import Receipts,from_environment,check_previous,record
    slot=from_environment() if args.daily else None
    result=run_snapshot(SheetsReader.from_environment(),args.private_db,args.run_id)
    # Output statuses only: no counts, raw rows, models, source IDs, or credentials.
    print(json.dumps({k:v["status"] for k,v in result.items()},sort_keys=True))
    failed=any(x["status"]!="STAGED_VERIFIED" or x["rejected"] or x["conflicts"] for x in result.values())
    refs={}
    source="https://docs.google.com/spreadsheets/d/"+os.environ["JRA_SHEET_ID"]+"/edit"
    registry=Registry.from_environment()
    receipts=Receipts(registry) if slot else None
    if slot and not failed:
        previous_refs=check_previous(registry,receipts.last(),result,source)
        if previous_refs:
            record(receipts,slot,args.run_id,result,previous_refs,"COMPLETE")
            print("DAILY_UNCHANGED_INPUT_REUSED_WITH_VERIFIED_STUDY")
            return 0
    try:
        doc=trial(args.private_db,args.run_id)
        print("RETROSPECTIVE_MODEL_FITTED_HELDOUT_RESTORED_VERIFIED")
        if not failed:
            previous=registry.latest()
            if previous is not None:
                evaluate_restored(args.private_db,args.run_id,previous)
                print("PREVIOUS_CHECKPOINT_REAPPLIED_RETROSPECTIVELY")
            else:
                print("FIRST_CHECKPOINT_NO_PREVIOUS_MODEL")
            print(registry.save(doc))
            refs["result_model"]=registry.prefix+digest(canonical(doc))
    except Exception as e:
        print("RETROSPECTIVE_MODEL_FAILED:"+type(e).__name__)
        failed=True
    if all(x["status"]=="STAGED_VERIFIED" for x in result.values()):
        try:
            card_doc=trial_card(args.private_db,args.run_id)
            print(card_doc["status"])
            card_registry=CardRegistry(registry.reader)
            # Use the independently persisted prior model, not the newly fitted one.
            prior=card_registry.latest()
            if prior is not None and prior["status"]=="CARD_ONLY_HOLDOUT_FITTED":
                replay_doc=replay(args.private_db,args.run_id,prior)
                if replay_doc["cases"]:
                    replay_registry=ReplayRegistry(card_registry.reader)
                    print("REPLAY_"+replay_registry.save(replay_doc))
                    replay_key=replay_registry.prefix+digest(canonical(replay_doc))
                    checked=replay_registry.restore(replay_key,replay_registry.index()[replay_key])
                    row=make_row(checked,source)
                    print(FormalWriter(card_registry.reader).save(row))
                    refs.update(replay=replay_key,research=row[0])
                else:
                    print("REPLAY_NO_ELIGIBLE_OUTCOMES")
            else:
                print("REPLAY_NO_PRIOR_FITTED_MODEL")
            status=card_registry.save(card_doc)
            # Read the exact newly saved content, not an earlier model.
            key=card_registry.prefix+digest(canonical(card_doc))
            restored=card_registry.restore(key,card_registry.index()[key])
            verify_card(args.private_db,args.run_id,restored)
            print("CARD_"+status)
            if restored["status"]=="CARD_ONLY_HOLDOUT_FITTED": refs["card_model"]=key
        except Exception as e:
            print("CARD_MODEL_FAILED:"+type(e).__name__+":"+str(getattr(getattr(e,"response",None),"status_code","NO_HTTP_STATUS")))
            failed=True
    if slot:
        complete=not failed and set(refs)=={"result_model","card_model","replay","research"}
        record(receipts,slot,args.run_id,result,refs,"COMPLETE" if complete else "INCOMPLETE")
        if not complete: failed=True
    return int(failed)

if __name__=="__main__":
    raise SystemExit(main())
