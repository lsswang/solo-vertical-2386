"""红线演练的端到端断言：用真正读到的序列验证发布端、案件处置与两次对照。

运行：python3 baseline_checks/redline_checks.py
所有数字来自 benchmark.world 的题内合成数据；不手填任何红线状态。
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark import cases, publisher, world


def main() -> int:
    # ---- Main authoritative ledger (in-memory) ---------------------------
    main = world.build_main_world(":memory:")
    conn = main["conn"]

    v1 = {p["period_start"]: p for p in publisher.load_version(conn, world.V1)["periods"]}
    assert v1["2026-01-01"]["cash_cents"] == 496          # A-1 + A-3 P1 coupons
    assert v1["2026-01-01"]["receivable_cents"] == 496   # A-2 + A-4 due
    assert v1["2026-01-01"]["low_bp"] == 250 and v1["2026-01-01"]["high_bp"] == 500
    assert v1["2026-07-01"]["non_interest_cents"] == 404  # A-1 + A-3 cancelled P2
    assert v1["2026-07-01"]["receivable_cents"] == 404   # A-2 + A-4 alive P2
    assert v1["2026-07-01"]["high_bp"] == 200              # gross denominator 40000

    v2 = {p["period_start"]: p for p in publisher.load_version(conn, world.V2)["periods"]}
    assert v2["2026-01-01"]["cash_cents"] == 992 and v2["2026-01-01"]["low_bp"] == 500

    v3 = {p["period_start"]: p for p in publisher.load_version(conn, world.V3)["periods"]}
    assert v3["2026-07-01"]["face_base_cents"] == 20000  # live pool only
    assert v3["2026-07-01"]["high_bp"] == 401

    # Original alert snapshots the V1 curve + 390bp line and stays immutable
    # after the withdrawal.
    led = cases.case_ledger(conn, "CASE-RED-2026-001")
    alert = led["original_alert"]
    assert alert["status"] == "withdrawn"
    assert alert["curve_version"] == world.V1 and alert["threshold_bp"] == world.LINE_OLD
    assert led["case"]["status"] == "closed" and led["case"]["close_action"] == "warning_withdrawn"
    assert conn.execute("SELECT COUNT(*) n FROM warning_withdrawals").fetchone()["n"] == 1
    # Historical 2025 closed case is untouched.
    hist = cases.case_ledger(conn, "CASE-RED-2025-007")
    assert hist["case"]["status"] == "closed" and hist["case"]["close_action"] == "historical_closed"
    # All four versions remain simultaneously queryable with valid digests.
    codes = {r["version_code"] for r in publisher.list_versions(conn, world.SERIES)}
    assert {world.V0, world.V1, world.V2, world.V3} <= codes
    assert all(publisher.verify_digest(conn, c) for c in (world.V0, world.V1, world.V2, world.V3))

    # Every main run recorded the adopted curve and (from the baseline onward)
    # the original alert lookup.
    runs = {r["run_id"]: r for r in conn.execute("SELECT * FROM processing_runs")}
    assert runs["RUN-MAIN-01"]["original_alert_id"] == "ALM-RED-20260703-A1"
    assert runs["RUN-MAIN-02"]["adopted_curve"] == world.V2
    assert runs["RUN-MAIN-02"]["action"] == "withdraw_warning"
    assert runs["RUN-MAIN-03"]["adopted_curve"] == world.V3

    # ---- Experiment 1: one voucher replacement moves the benchmark --------
    e1 = world.build_experiment_world(":memory:", "voucher")
    c1 = e1["conn"]
    swap = {p["period_start"]: p for p in publisher.load_version(c1, world.VSWAP)["periods"]}
    assert swap["2026-01-01"]["cash_cents"] == 744   # 992 - A-4's unconfirmed 248
    assert swap["2026-01-01"]["receivable_cents"] == 248
    assert swap["2026-01-01"]["low_bp"] == 375        # back below the 390 line
    f1 = e1["head_run"]["evaluation"]["findings"][0]
    assert f1["severity"] == "warning_cash_gap" and f1["low_bp"] == 375
    assert e1["action"]["status"] == "pending_review"
    assert e1["action"]["alert_status"] == "active"  # red line keeps working
    old_v = c1.execute("SELECT status FROM cash_vouchers WHERE voucher_no='CV-CP0710'").fetchone()
    new_v = c1.execute("SELECT status, replaces_voucher_no FROM cash_vouchers WHERE voucher_no='CV-CP0710-R1'").fetchone()
    assert old_v["status"] == "superseded" and new_v["status"] == "active"
    assert new_v["replaces_voucher_no"] == "CV-CP0710"

    # ---- Experiment 2: fixed sequence, version-only adoption switch -----
    e2 = world.build_experiment_world(":memory:", "version")
    c2 = e2["conn"]
    assert e2["head_run"]["adopted_curve"]["version_code"] == world.V3
    assert e2["head_run"]["evaluation"]["findings"] == []
    assert e2["action"]["status"] == "closed"
    assert e2["action"]["close_ref"] == "CLOSE-EXP2-001"
    # The prescribed contrast: identical book sequence across the two head runs,
    # different evidence fingerprint only because of the voucher swap.
    assert e1["head_run"]["book_fingerprint"] == e2["head_run"]["book_fingerprint"]
    assert e1["head_run"]["evidence_fingerprint"] != e2["head_run"]["evidence_fingerprint"]

    print("redline_checks: all sourced-interval, alert-lifecycle and two-run assertions passed.")
    print("  V1 P1 low=250bp (<390) -> original warning; RC-3 -> V2 P1 low=500 -> withdrawn.")
    print("  EXP1 one voucher swap -> SWAP P1 low=375 -> keep pending (alert active).")
    print("  EXP2 version-only -> V3 (P2 live high=401bp) -> case closed; book fingerprint identical.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
