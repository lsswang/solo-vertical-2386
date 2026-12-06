# Treasury exercise — callable sinking-fund bonds + pension cash desk

A dependency-free (stdlib only) model of two linked desks, persisted in
SQLite so every operation can be re-opened and audited.

* `treasury/db.py` — schema + integer-cents helpers.
* `treasury/bonds.py` — series, serials, transfers, call announcements,
  batch redemption receipts, holder/coupon reports, amendment.
* `treasury/pension.py` — obligations, received-fund evidence, earmarks vs
  daily authorities, payment/voucher/IOU, single account debit.
* `treasury/scenario.py` — the concrete numbers from the brief and the
  cross-day request sets.
* `treasury/cli.py` — drive any operation against a database file.
* `tests/test_treasury.py` — behavioural tests (stdlib `unittest`).

## How the brief maps to the model

| Brief requirement | Implementation |
| --- | --- |
| Sinking-fund redeems named serials only | `create_announcement` names explicit serials; `named_bonds` scopes everything to `announcement_bonds` |
| Same series, ordered serials, only a few called | `bonds.serial` unique per series; announcements name a subset |
| Contract: principal, coupon before/after call, registration cutoff | `series.face_cents`, `coupon_rate_bp`/`post_call_rate_bp` split at `coupon_paid_through`, `announcement.registration_cutoff` |
| Counter keeps a confirmed transfer | `transfer_bond`; `holder_at` replays transfers ≤ cutoff |
| Announcement only names a range — don’t cancel all same-face or average cash | `apply_redemption_receipt` allocates serial-by-serial; unlisted serials still keep coupons |
| Coupon stops for truly redeemed serials; batch arrival ≠ whole period paid | `_mark_redeemed` cancels future coupons; partial batches only pay accrued coupon of that serial |
| Output named holder’s receivable, real cash, uncalled face | `holder_report` (per-serial principal/coupon received, `uncalled_face_cents`, `next_coupon`) |
| Next period can recall old announcement + holder | `coupon_inquiry` returns `called_by`, `cutoff`, `holder_at_cutoff` |
| Pension desk has own due dates, beneficiaries, reserved/working funds | `obligations` (due_at, beneficiary, kind), `earmarks` (reserved), receipts |
| Accepts only delivered principal/interest evidence + explicit unreceived part | `add_receipt(amount_cents, unreceived_cents)`; only received−unreceived is spendable |
| Independent agreement: pay for real or sign IOU | `attempt_payment` / `sign_iou` |
| Registered bond gets called, cash in time, authority + enough money | `scenario_happy_path` → paid, on time, one common voucher |
| Change only the named serial of the announcement; same class/amount should reach another client | `amend_announcement` swaps one serial; `scenario_amendment` pays Holder-B’s A-2, leaves Holder-A’s A-1 whole |
| Restore arrival evidence, restrict the same cash to another object → arrival unchanged but payment stops | `set_receipt_restriction` + `scenario_restriction_swap` |
| After reload, one unique account debit per flow | `account_debits.payment_id UNIQUE`; `scenario_reload` checks count = 1 |
| End-of-quarter ordinary 5 values due today noon, targeted 6 values due tomorrow | `ORD-Q4` (500.00 @ today 12:00), `TGT-Q4` (600.00 @ tomorrow 12:00) |
| 08:00 real early-redemption 7 values usable for either class | `REC-EARLY-7` (700.00 @ 08:00, usable any) |
| 14:00 real coupon 4 values, targeted use only | `REC-COUPON-4` (400.00 @ 14:00, targeted) |
| Choose earmark-ahead **or** confirm daily authorities at the due window | `mode="earmark"` vs `mode="authority"`; same full-funding voucher either way |
| Keep the complete common voucher | one `vouchers` row per paid flow with lines per receipt |
| Same cross-day set: which pays on time, which is held/gapped, coupon stopped | `scenario_cross_day` vs `scenario_cross_day_full_targeted` |
| Clerk enters new serial + liability-book row and pays an unseen entry | `scenario_new_entry`; CLI `new-serial` / `new-obligation` / `earmark` / `pay` |

## Results (from `python3 -m treasury.scenario`)

* Ordinary 5-value payment (due today noon) is fully reserved from the 08:00
  7-value cash → **paid on time**, one common voucher `V-ORD-Q4#1`.
* Targeted 6-value payment (due tomorrow): the 14:00 4-value coupon is real by
  then but targeted-only; with only 4 reserved, the remainder is a **gap**
  (`TGT-Q4#1` = gap, 0 paid) — unless the unused 2 values are also reserved,
  in which case it becomes a single **paid** voucher spanning two receipts.
* Restriction swap: unrestricted early cash → ordinary **paid**; the same
  receipt re-restricted to another targeted object (arrival `700.00 @ 08:00`
  unchanged) → ordinary **held**.
* Reload: exactly **one** account debit for `ORD-Q4#1` after reopening the file.

## Run

```bash
python3 -m treasury.scenario          # human-readable report
python3 -m unittest discover -s tests # 32 behavioural tests (18 treasury + 14 benchmark)
python3 -m treasury.cli init /tmp/t.sqlite
python3 -m treasury.cli bond-report /tmp/t.sqlite Holder-A
python3 -m treasury.cli announcement /tmp/t.sqlite CALL-2026-01
python3 -m treasury.cli inquiry /tmp/t.sqlite SF26
python3 -m treasury.cli pay /tmp/t.sqlite ORD-Q4 2026-12-04T12:00:00 earmark
python3 -m treasury.cli flow /tmp/t.sqlite 'ORD-Q4#1'

# Benchmark curve / red-line validation-seat extension (see BENCHMARK_REDLINE.md)
python3 baseline_checks/coupons.py          # coupon short example: only the matched serial stops
python3 baseline_checks/redline_checks.py   # sourced intervals + case actions + two-run contrast
python3 -m benchmark.exercise               # build out/ ledgers + redline_exercise_report.md
python3 -m benchmark.cli cases out/benchmark_main.sqlite
python3 -m benchmark.cli versions out/benchmark_main.sqlite
```

## Invariants worth noting

* Money is integer cents everywhere; no float drift on reload.
* Calling a serial does not zero same-face neighbours; only the receipt’s own
  allocation marks a serial redeemed (and only when principal is complete).
* Future coupons are `cancelled` only when a serial is truly redeemed; a
  partial batch leaves them `scheduled`.
* A receipt’s `usable_for`/`restricted_object_id` is the only thing the
  restriction swap touches — amount, time and evidence stay put.
* `account_debits.payment_id` is `UNIQUE`, so the account debit is
  one-per-flow even if the flow function is re-entered.

## Benchmark red-line extension (`benchmark/`)

The course brief adds a benchmark-publishing / red-line validation layer on top
of the bond book; the full design and the adopted dual-version decision are in
[`BENCHMARK_REDLINE.md`](BENCHMARK_REDLINE.md), with the generated narrative
report at `out/redline_exercise_report.md`.

| Brief requirement | Implementation |
| --- | --- |
| Read registration, effective announcement and real cash into **sourced yield intervals** | `benchmark/publisher.py` walks `series`/`coupons`, `announcements`/`announcement_bonds`, redemption + coupon receipts and `cash_vouchers`; every coupon is partitioned into `cash` / `receivable` / `non_interest` with per-component `sources_json` |
| Two periods, three buckets (countable cash / pending receivable / known non-interest) | `build_intervals` returns P1 (181d @500bp=248c) and P2 (184d @400bp=202c); identity `cash+receivable+non_interest = registered` per coupon; integer-bp `low_bp`/`high_bp` |
| Use the actually read sequence, never a hand-filled red-line status | Alerts are computed by `cases.evaluate_curve(curve, threshold, run_at)`; `book_fingerprint` + `evidence_fingerprint` + curve sha256 digest are stored per run |
| Validation seat keeps lecture year/edition, thresholds, closed cases | `courses` (`lecture_year`/`lecture_edition`/`red_line_bp`), `threshold_history`, `redline_cases` incl. the 2025 closed case `CASE-RED-2025-007`; CLI `benchmark.cli cases` |
| Old reports lock the pre-issued benchmark OR recalibrate via a new bulletin | `courses.report_lock_version` + `recalibration_policy`; adoption rules `LATEST` / `PIN:<version>` / `OFFICE_VERIFIED`; `bulletins` + verified live-pool `V3` under `BUL-2026-07-STOP` |
| New sequence → one real withdraw / close / keep-pending; every run looks up adopted curve + original alert | `cases.withdraw_warning` (main `WDR-20260710-A1`), `cases.close_case` (EXP2), `cases.keep_pending` (EXP1); every `processing_runs` row records resolved curve, threshold snapshot and `original_alert_id`; append-only `case_events` |
| Replace exactly one confirmed voucher to move the benchmark | `config.replace_voucher` supersede chain `CV-CP0710 → CV-CP0710-R1`; republished `SWAP1` moves P1 cash endpoint 500→375bp; DB `out/run1_voucher_swap.sqlite` |
| Fix the sequence, switch only the office-approved verification version, run twice | `out/run2_version_switch.sqlite`: same head book fingerprint, adoption `LATEST → OFFICE_VERIFIED:V3`; the two heads share `book_fingerprint`, differ only in evidence fingerprint |
| Lunch decision: uniform re-version (uses the one recalc round) vs dual valid versions | `governance_decisions` records adopted **B_dual_version**, `historical_recalc_rounds_used=0`; V0–V3 stay simultaneously queryable |
| Response to post-alert additional receipts; preserve issued tickets and pending boundaries | Append-only receipt/voucher → new immutable parented curve → re-evaluate → one of the three actions; `warning_withdrawals`, `case_boundaries`, `case_events` preserve history |

The extension only **adds** to the treasury package: `bonds.apply_coupon_receipt`
and the `coupon_receipts*` tables support coupon-only follow-up cash; all
existing behaviour and tests are unchanged (32 tests total).
