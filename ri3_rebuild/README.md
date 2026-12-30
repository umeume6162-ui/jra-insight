# RI3 independent rebuild — first executable increment

This is a clean-room implementation, not a second production writer. The
existing official four Sheets ledgers and historical records are retained.
No legacy RI3 Python module is imported.

## Implemented
- Read all four official ledgers with the existing service account, read-only scope.
- Read all row ranges dynamically (no fixed total history limit).
- Validate source row schema and payload hash, keep prerace and result separate.
- Private SQLite staging: preserve full row versions, exclude conflicting duplicate
  keys within a snapshot, reread committed data through a separate connection.
- Continue other tables if one table fails. Never treat a partial table read as
  a complete snapshot.
- Public PR CI runs synthetic data only. Owner/main push or manual shadow run reads
  real data and emits only stage statuses. No private artifacts are uploaded.
- Local SQLite is staging only. It is ephemeral in Actions; it is **not** a
  replacement for the official production ledger or persistent execution management.

## Acceptance and cutover
1. PR synthetic tests; then owner/main shadow execution after integration
   with all four ledgers read and staged, no production writes.
2. Build/accept the normalized results/cards/history interfaces and a new
   common model with chronological validation. No target result leakage.
3. Build/accept official acquisition adapters (JRA authorized routes; NAR
   approved archive reader until a permitted unattended source exists),
   official single-writer integration, persistent restart receipts, forecast
   and verification/learning writes.
4. Move schedules only after end-to-end production acceptance, not on CI
   success. No new secrets, site changes, or old writer changes in this PR.

This increment does not collect new official records, make predictions, write
to official Sheets, or operate automatically on a schedule. It does not claim
RI3 is complete.
