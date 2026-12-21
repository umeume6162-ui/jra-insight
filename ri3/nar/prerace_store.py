"""NAR prior-day receipt ledger adapter. No live CLI or workflow authorization."""
from urllib.parse import quote
from ledger_gate import HEADER
from owner_prerace import check_prerace

TAB = "RI3_NAR_PRERACE"
TAB_ID = 73150005

def audit(rows):
    if not rows or tuple(rows[0]) != HEADER:
        raise ValueError("unexpected ledger header")
    seen = set()
    for row in rows[1:]:
        if not all(isinstance(v,str) for v in row):
            raise ValueError("invalid cell type")
        key = check_prerace(row)
        if key in seen:
            raise ValueError("duplicate race")
        seen.add(key)
    return seen

def read(client):
    props = [x["properties"] for x in client.metadata()]
    targets = [(x["title"],x["sheetId"]) for x in props if x["title"] == TAB or x["sheetId"] == TAB_ID]
    if targets != [(TAB,TAB_ID)]:
        raise ValueError("wrong ledger")
    rows = client.request("GET","/values/"+quote("'"+TAB+"'!A:I",safe=""),params={"valueRenderOption":"FORMULA"}).get("values",[])
    audit(rows)
    return rows

def read_with_backoff(client):
    import time
    for delay in (0,15,30,60,120):
        if delay:
            time.sleep(delay)
        try:
            return read(client)
        except RuntimeError as exc:
            if "Sheets GET HTTP 429" not in str(exc):
                raise
    raise RuntimeError("Sheets GET HTTP 429 after bounded read retries")

def save_batch(client, rows):
    """Caller must establish receipt authenticity, approval and writer lock."""
    incoming = {}
    for row in rows:
        key = check_prerace(row)
        if key in incoming:
            raise ValueError("duplicate incoming race")
        incoming[key] = row
    before = read_with_backoff(client)
    existing = {r[0]:r for r in before[1:]}
    pending = []
    for key,row in incoming.items():
        if key in existing:
            if existing[key] != row:
                raise ValueError("conflicting race")
        else:
            pending.append(row)
    if not pending:
        return 0
    if read_with_backoff(client) != before:
        raise RuntimeError("ledger changed before append")
    request = {"requests":[{"appendCells":{"sheetId":TAB_ID,"fields":"userEnteredValue","rows":[{"values":[{"userEnteredValue":{"stringValue":v}} for v in row]} for row in pending]}}]}
    import json
    if len(json.dumps(request).encode()) > 1800000:
        raise ValueError("batch too large")
    try:
        client.request("POST",":batchUpdate",json=request)
    except Exception:
        pass
    try:
        after = read_with_backoff(client)
    except Exception as exc:
        raise RuntimeError("readback unavailable; reconcile before retry") from exc
    if after != before + pending:
        raise RuntimeError("readback mismatch; reconcile before retry")
    return len(pending)
