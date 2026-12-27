"""Read-only research foundation. No ledger writes or prediction authorization."""
import json
import unicodedata
from collections import Counter

def norm(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split())

def number(value):
    s = norm(value)
    return int(s) if s.isdecimal() and int(s) > 0 else None

def build(ledgers, legacy_rows, legacy_races, *, legacy_held_keys=()):
    """Inputs are full, headerless Sheets rows; retain source boundaries."""
    records, conflicts = {}, []
    races = set()
    counts = Counter()
    for domain, rows in ledgers.items():
        for row in rows:
            race = row[0]
            if race in races:
                raise ValueError("duplicate race: " + race)
            races.add(race)
            payload = json.loads(row[7])
            for runner in payload["runners"]:
                csv = runner.get("csv", {})
                n = number(runner.get("馬番") or runner.get("horse_number") or csv.get("馬番"))
                name = norm(runner.get("馬名") or runner.get("horse_name") or csv.get("馬名"))
                key = (race, n)
                if not n or not name or key in records:
                    raise ValueError("invalid runner identity: " + race)
                records[key] = dict(domain=domain, race_id=race, date=row[1], number=n,
                    name=name, finish=number(runner.get("着順") or csv.get("着順")),
                    official_id=runner.get("馬ID") or runner.get("horse_id"),
                    observed_at=row[6], source=row[5], raw=runner, legacy=None,
                    race_metadata=payload.get('race', {}), source_hash=row[8] if len(row)>8 else None)
                counts[domain] += 1
    old = {r[0]: r for r in legacy_races}
    held = set(legacy_held_keys)
    seen = set()
    for row in legacy_rows:
        counts["legacy_read"] += 1
        # The whole legacy race failed the canonical eligibility comparison.
        # Do not attach its auxiliary fields even to matching individual horses.
        # The independently accepted official result remains in records.
        if row[0] in held:
            counts["legacy_held_rows_excluded"] += 1
            continue
        key = (row[0], number(row[2]))
        if key in seen:
            conflicts.append((key, "duplicate legacy"))
            continue
        seen.add(key)
        race = old.get(row[0])
        if not race or not key[1] or not norm(row[4]) or "公式" not in str(row[26]) or "公式" not in str(race[25]):
            counts["legacy_unverified"] += 1
            continue
        from urllib.parse import urlsplit
        if any(not ((urlsplit(str(u)).hostname or "") == "jra.go.jp" or (urlsplit(str(u)).hostname or "").endswith(".jra.go.jp")) for u in (row[25], race[24])):
            counts["legacy_unverified"] += 1
            continue
        if key in records:
            target = records[key]
            if target["name"] != norm(row[4]) or (target["official_id"] and row[1] and str(target["official_id"]) != str(row[1])):
                conflicts.append((key, "identity conflict"))
                continue
            target["legacy"] = row
            counts["legacy_joined"] += 1
        elif row[0] in races:
            conflicts.append((key, "unmatched runner in existing race"))
        else:
            # Separate candidate, never silently merge or authorize training.
            counts["legacy_only_pending"] += 1
    return {"records": records, "counts": dict(counts), "conflicts": conflicts,
            "race_count": len(races), "prediction_authorized": False}

def self_test():
    row = ["r","2026-01-01","X","1","1","source","time",json.dumps({"runners":[{"馬番":"1","馬名":"馬","着順":"1"}]})]
    old = [""]*27
    old[0],old[2],old[4],old[25],old[26] = "r","1","馬","https://www.jra.go.jp/a","公式"
    race = [""]*26
    race[0],race[24],race[25] = "r","https://www.jra.go.jp/b","公式"
    result = build({"JRA":[row]},[old],[race])
    assert len(result["records"]) == 1
    assert result["counts"]["legacy_joined"] == 1
    assert not result["prediction_authorized"]
    old[21] = "父"
    held = build({"JRA":[row]},[old],[race],legacy_held_keys={"r"})
    assert held["race_count"] == 1
    assert held["records"][("r",1)]["finish"] == 1
    assert held["records"][("r",1)]["legacy"] is None
    assert held["counts"]["legacy_held_rows_excluded"] == 1
    assert "legacy_joined" not in held["counts"]
    old[4] = "別馬"
    assert len(build({"JRA":[row]},[old],[race])["conflicts"]) == 1

if __name__ == "__main__":
    self_test()
