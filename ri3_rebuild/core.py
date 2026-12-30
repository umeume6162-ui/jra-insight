"""Independent RI3 recovery core. No dependency on the legacy RI3 modules."""
import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

TABLES = tuple(f"RI3_{d}_{k}" for d in ("JRA", "NAR") for k in ("RESULTS", "PRERACE"))

def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def read_record(table, row):
    if table not in TABLES or len(row) != 9:
        raise ValueError("schema")
    key, day, track, number, count, source, observed, payload, recorded_hash = row
    if not key or not track or not source or not observed:
        raise ValueError("identity")
    date.fromisoformat(day)
    if not 1 <= int(number) <= 12 or int(count) <= 0:
        raise ValueError("race dimensions")
    if digest(payload) != recorded_hash:
        raise ValueError("payload digest")
    p = json.loads(payload)
    if not isinstance(p, dict):
        raise ValueError("payload type")
    # PRERACE is intentionally not normalized as a result.
    raw = canonical(row)
    return key, digest(raw), raw, int(count)

class Snapshot:
    """A private SQLite staging store, never a production writer.

    Each source version is append-only. A repeated snapshot is a no-op;
    changed source versions and source omissions are preserved as evidence.
    One transaction per completed table; a failed read cannot mark it complete.
    """
    def __init__(self, path):
        self.path = Path(path)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS versions(
          tab TEXT, race_id TEXT, sha TEXT, row_json TEXT NOT NULL, runners INTEGER NOT NULL,
          PRIMARY KEY(tab,race_id,sha));
        CREATE TABLE IF NOT EXISTS snapshots(
          run_id TEXT, tab TEXT, status TEXT NOT NULL, inventory TEXT NOT NULL,
          PRIMARY KEY(run_id,tab));
        CREATE TABLE IF NOT EXISTS snapshot_rows(
          run_id TEXT, tab TEXT, race_id TEXT, sha TEXT,
          PRIMARY KEY(run_id,tab,race_id),
          FOREIGN KEY(tab,race_id,sha) REFERENCES versions(tab,race_id,sha));
        """)
    def close(self):
        self.db.close()
    def ingest(self, run_id, table, rows):
        if table not in TABLES:
            raise ValueError("table")
        items, seen, rejected, duplicates, conflicts = [], {}, 0, 0, 0
        conflicted = set()
        for row in rows:
            if not row or not any(row):
                continue
            try:
                record = read_record(table, row)
            except (ValueError, TypeError, OverflowError):
                rejected += 1
                continue
            key, sha, _, _ = record
            if key in seen:
                if seen[key] == sha:
                    duplicates += 1
                else:
                    conflicts += 1
                    conflicted.add(key)
                continue
            seen[key] = sha
            items.append(record)
        items = [i for i in items if i[0] not in conflicted]
        inventory = {"races":len(items), "runners":sum(x[3] for x in items),
                     "rejected":rejected, "duplicates":duplicates, "conflicts":conflicts}
        stamp = digest(canonical(sorted((x[0], x[1]) for x in items)))
        inventory["snapshot_digest"] = stamp
        inv = canonical(inventory)
        with self.db:
            old = self.db.execute("SELECT inventory FROM snapshots WHERE run_id=? AND tab=?",
                                  (run_id, table)).fetchone()
            if old and old[0] != inv:
                raise ValueError("run ID reused with different input")
            self.db.executemany("INSERT OR IGNORE INTO versions VALUES(?,?,?,?,?)",
                                ((table, *x) for x in items))
            self.db.executemany("INSERT OR IGNORE INTO snapshot_rows VALUES(?,?,?,?)",
                                ((run_id,table,x[0],x[1]) for x in items))
            self.db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?,?,?)",
                            (run_id, table, "STAGED", inv))
        # Separate connection verifies durable committed values (not local variables).
        with sqlite3.connect(self.path) as other:
            for key, sha, raw, count in items:
                got = other.execute("SELECT row_json,runners FROM versions WHERE tab=? AND race_id=? AND sha=?",
                                    (table,key,sha)).fetchone()
                if got != (raw,count):
                    raise RuntimeError("stage readback failed")
            receipt = other.execute("SELECT inventory FROM snapshots WHERE run_id=? AND tab=?",
                                    (run_id,table)).fetchone()
            membership = other.execute("SELECT race_id,sha FROM snapshot_rows WHERE run_id=? AND tab=? ORDER BY race_id",
                                       (run_id,table)).fetchall()
            if membership != sorted((x[0],x[1]) for x in items):
                raise RuntimeError("snapshot membership mismatch")
            if receipt != (inv,):
                raise RuntimeError("receipt readback failed")
            other.execute("UPDATE snapshots SET status='STAGED_VERIFIED' WHERE run_id=? AND tab=?",
                          (run_id,table))
        return inventory

def run_snapshot(reader, path, run_id):
    """Try all four ledgers even when one provider read fails.

    No retry of permanent access errors, no raw private data in output.
    """
    result = {}
    s = Snapshot(path)
    try:
        for tab in TABLES:
            try:
                info = s.ingest(run_id, tab, reader(tab))
                result[tab] = {"status":"STAGED_VERIFIED", **info}
            except Exception as e:
                # Never emit exception messages; they could include private data.
                result[tab] = {"status":"FAILED", "error_type":type(e).__name__}
    finally:
        s.close()
    return result
