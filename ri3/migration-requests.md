# RI3 historical JRA migration operation requests

Each entry records an explicit bounded historical operation request, not a successful save. Final receipts and original data remain in the private canonical ledgers; public aggregate audit is independent. The adjacent owner/main commit trailer selects one to three exact past race keys. No raw result data or credentials belong here.

- 2026-12-16: requested next one-race historical migration after verified first acceptance.

- 2026-12-16: requested subsequent one-race migration after the previous automatic aggregate audit succeeded.

## Bounded operation
- The owner/main commit trailer accepts one to three distinct past JRA keys, comma-separated without spaces, e.g. `RI3-Legacy-JRA-Probe: YYYY-MM-DD-TRACK-RR,YYYY-MM-DD-TRACK-RR`. A Save trailer uses the same explicit key list. No discovery, future dates, duplicate keys, or mixed operation markers.
- Each race follows the existing fresh official-source/legacy comparison, atomic private row save and readback, serially under the same writer lock; wait at least three seconds between races. The first error stops the batch; earlier independently verified rows remain and later races are not attempted. Check receipts and the private ledger before requesting a replay. Public auto-audit runs only on successful Save workflow completion; otherwise use the existing independent audit after ledger confirmation. Schedules and prerace acquisition unchanged.

- 2026-12-16: requested first bounded three-race acceptance after PR #89 CI and main readback.

- 2026-12-16: requested the next three ordinary historical races after verified partial acceptance; the held race is excluded pending diagnosis.

- 2026-12-16: requested read-only diagnosis of the earlier held race using fixed phase codes after PR #90 CI and main readback; no save requested.

- 2026-12-16: requested three additional ordinary Chukyo historical races after the Pages gate acceptance; prior held race excluded. Actual save depends on official comparison and readback.

- 2026-12-17: requested three historical races after fresh ledger preflight; official verification and readback required.

- 2026-12-17: requested next three historical races after direct confirmation of 15 RI3 results.

- 2026-12-17: read-only diagnosis of Kyoto 1R after partial batch acceptance.

- 2026-12-17: requested next three historical races, excluding held Kyoto 1R.

- 2026-12-17: requested next three historical races after 20R ledger confirmation, excluding pending Kyoto 9R.

- 2026-12-17: requested next three historical races after 24R ledger confirmation.

- 2026-12-17: owner-approved capture-first one-time legacy inheritance. Read-only preflight: 245 candidates/3404 runners, 27 already matched, 9 held. Private bounded atomic writes via existing concurrency; preserve original evidence and quality status. Save/readback required.

- 2026-12-17: one-time inheritance success, direct ledger 272 unique races/3765 runners. Request independent aggregate publication audit; result capture and optional-field completion remain distinct.

- 2026-12-17: Rechecked the 9 held races (120 rows) against the migration gate. Request official comparison and conditional save for three ordinary candidate races (30 rows) after the 272-race readback. Preserve all evidence holds, including the disputed name. No change to scheduled collection.

- 2026-12-17: Run 49854585253 confirmed 3/3, ledger readback 275 races. Request the remaining three ordinary candidates (16 + 16 + 13) through the same official comparison gate. Keep cancellation, exclusion and name dispute separate.

- 2026-12-17: Run 49854826619 saved 3/3. Six additions passed independent checks. Verify both nonstarter cases, preserving listed rows separately from starters. Keep disputed identity on hold.

- 2026-12-17: Read-only comparison for the final disputed record. Do not modify master or accept an alias automatically.

- 2026-12-17: Run 49855027699 verified 2/2 with nonstarters. Probe 49855092946 confirmed all 18 official result rows. Recheck and save the official result only. Keep master spelling reconciliation and cross-source identity on hold.

## RI3 official horse-ID supplements (not legacy migration)

- 2026-12-17: request official ID-only supplement for 2026-11-07-FUKUSHIMA-11 (16 blanks) through PR #100's existing single-writer operation. Preserve the original result and evidence; confirm independent readback before any subsequent request.

- 2026-12-17: 福島11R 16/16 verified (run 50041604773). Request next official ID-only supplement for 2026-11-14-KYOTO-06 (16 blanks); preserve all original evidence, verify independently.
