"""Owner shadow-run entry point. Never writes to the official ledger."""
import argparse
import json
from .core import run_snapshot
from .sheets import SheetsReader

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--private-db",required=True)
    parser.add_argument("--run-id",required=True)
    args=parser.parse_args()
    result=run_snapshot(SheetsReader.from_environment(),args.private_db,args.run_id)
    # Output statuses only: no counts, raw rows, models, source IDs, or credentials.
    print(json.dumps({k:v["status"] for k,v in result.items()},sort_keys=True))
    return 1 if any(x["status"]!="STAGED_VERIFIED" or x["rejected"] or x["conflicts"]
                    for x in result.values()) else 0

if __name__=="__main__":
    raise SystemExit(main())
