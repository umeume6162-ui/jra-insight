"""Owner shadow-run entry point. Never writes to the official ledger."""
import argparse
import json
from .core import run_snapshot
from .sheets import SheetsReader
from .research import trial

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
        trial(args.private_db,args.run_id)
        print("RETROSPECTIVE_MODEL_FITTED_HELDOUT_RESTORED_VERIFIED")
    except Exception as e:
        print("RETROSPECTIVE_MODEL_FAILED:"+type(e).__name__)
        failed=True
    return int(failed)

if __name__=="__main__":
    raise SystemExit(main())
