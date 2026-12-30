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

## Second executable increment: retrospective research
Snapshots now maintain exact run membership, separating historical versions from
the current snapshot. The common JRA/NAR result adapter verifies race and horse
identity, uses recorded numeric finishes as labels, and preserves reasons for
unusable races and runners. Results and prerace remain separate.

The first independent common estimator uses observed race/roster characteristics
and regularized logistic fitting, with learned coefficients and no fixed
factor ranking. Training ends before the holdout date; held-out performance is
compared to a nominal 3/field baseline by domain. Restored model scoring is
checked after independent SQLite readback. Result-only fields (finish, in-race
position, clock, popularity) are not features. Since the feature source is
result records, even apparently pre-known fields are **retrospective only**.
This does not establish live prospective accuracy or authorize prediction use.
Unknown/non-numeric finishes are not invented. The model is private and
ephemeral; no official research records or models are published or written.
Only the four current official result/prerace ledgers are read; old history
and masters remain to be integrated, without double-counting.

## Third increment: private automatic recovery checkpoint
The existing hidden RI3 research execution management tab is the only write
destination, under the existing single-writer workflow lock. The retrospective
model is serialized as content-addressed compressed chunks, appended once with
RAW values and independently reloaded. A subsequent execution reloads the
previous checkpoint and rescores later recorded dates before saving its new
model. An uncertain append is resolved by reading, never by blindly retrying.
The checkpoint is not a formal research finding or an approved live estimator.
No official data, forecast or research history ledger is modified. No schedule,
permission or website change. Owner/main execution alone can write; PR CI
uses synthetic data only; logs show status codes without model contents.

## Fourth increment: matched cards and labels
Join current official cards and results by domain/race key and exact horse
number/name roster. Train only on structured card fields; result fields are
labels exclusively. Owner-approved NAR card provenance does not require an
extra timestamp proof, but explicit outcome fields are excluded. The shared
estimator uses a chronological holdout; if data are insufficient, persists
coverage instead of inventing a model. The private card checkpoint is separate
from the earlier result-based model and records coverage and validation, not
a live prediction or approved production model. No schedule or ledger changes.

## Fifth increment: prior-model historical replay and formal study
Before fitting/saving the next model, the previous verified card-only model is
loaded and used to score all card runners on later dates. Outcome matching
occurs after scoring; unknown finish statuses are not treated as known losses.
The complete historical evidence is saved privately as a separate replay
checkpoint. A deterministic retrospective study is appended to the existing
research history A:M, independently reread, with no actual prediction or
betting claim. Existing official forecast and verification ledgers are not
modified. Legacy journal consumers skip exactly the independent checkpoint
envelopes while preserving the old event sequence and existing schedule.

## Sixth increment: existing daily production integration
The existing owner production workflow starts this common pipeline within its
single-writer job at the unchanged JRA 23:30 and NAR 00:30 JST slots. The
previous production process continues separately within that same job until
full cutover acceptance; no second schedule or writer is introduced.
A private, independently reread completion/partial receipt identifies actual
inputs and saved record IDs. An unchanged verified input reuses those records
instead of refitting. An explicit owner/main acceptance marker runs the same
daily entry point without claiming a scheduled invocation. Independent shadow
runs remain manual-only; ordinary PR/push CI uses synthetic data.
