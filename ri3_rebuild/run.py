"""Owner shadow-run entry point. Writes only private recovery checkpoints."""
import argparse
import json
from .core import run_snapshot, canonical, digest
from .sheets import SheetsReader
from .research import trial, evaluate_restored
from .registry import Registry, CardRegistry
from .paired import trial_card, verify_card

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--private-db",required=True)
    parser.add_argument("--run-id",required=True)
    args=parser.parse_args()
    result=run_snapshot(SheetsReader.from_environment(),args.private_db,args.run_id)
    # Output statuses only: no counts, raw rows, models, source IDs, or credentials.
    print(json.dumps({k:v["status"] for k,v in result.items()},sort_keys=True))
    failed=any(x["status"]!="STAGED_VERIFIED" or x["rejected"] or x["conflicts"] for x in result.values())
    try:
        doc=trial(args.private_db,args.run_id)
        print("RETROSPECTIVE_MODEL_FITTED_HELDOUT_RESTORED_VERIFIED")
        if not failed:
            registry=Registry.from_environment()
            previous=registry.latest()
            if previous is not None:
                evaluate_restored(args.private_db,args.run_id,previous)
                print("PREVIOUS_CHECKPOINT_REAPPLIED_RETROSPECTIVELY")
            else:
                print("FIRST_CHECKPOINT_NO_PREVIOUS_MODEL")
            print(registry.save(doc))
    except Exception as e:
        print("RETROSPECTIVE_MODEL_FAILED:"+type(e).__name__)
        failed=True
    if all(x["status"]=="STAGED_VERIFIED" for x in result.values()):
        try:
            card_doc=trial_card(args.private_db,args.run_id)
            print(card_doc["status"])
            card_registry=CardRegistry.from_environment()
            status=card_registry.save(card_doc)
            # Read the exact newly saved content, not an earlier model.
            key=card_registry.prefix+digest(canonical(card_doc))
            restored=card_registry.restore(key,card_registry.index()[key])
            verify_card(args.private_db,args.run_id,restored)
            print("CARD_"+status)
        except Exception as e:
            print("CARD_MODEL_FAILED:"+type(e).__name__)
            failed=True
    return int(failed)

if __name__=="__main__":
    raise SystemExit(main())
