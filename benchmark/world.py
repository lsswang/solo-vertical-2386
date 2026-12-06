"""The in-problem synthetic world: fixed dates, integer-cent numbers, phased builds.

Every number here is synthetic and derived from the starting snapshot's SF26
book (100.00-face serials; 5% first period / 4% post-call second period).

Timeline (all timestamps are scenario clocks, not wall clock)
----------------------------------------------------------------
* 2026-01-01  SF26 registered: serials A-1..A-4, two coupon periods
              P1 2026-01-01 -> 2026-07-01 (181d @500bp => 248c = 2.48)
              P2 2026-07-01 -> 2027-01-01 (184d @400bp => 202c = 2.02)
* 2026-06-01  CALL-2026-01 effective announcement names A-1, A-3 (cutoff 06-20)
* 2026-06-01  V0 = pre-issued benchmark from registration + announcement only
* 2026-07-01  RC-1 102.48 确收券 CV-RC1: A-1 P1 coupon 2.48 + principal 100.00
              -> A-1 redeemed; its P2 coupon is cancelled (known non-interest)
* 2026-07-02  RC-2 102.48 确收券 CV-RC2: same for A-3
* 2026-07-03  V1 sourced interval -> original red-line warning ALM-...-A1
* 2026-07-10  New sequence: CP-0710 4.96 = A-2 + A-4 due P1 coupons (2.48 each),
              确收券 CV-CP0710; V2 follow-up curve clears the P1 cash gap
* 2026-07-10  BUL-2026-07 early-cessation recalibration bulletin + V3 verified
              live-pool version for the next period / the new class
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from treasury import bonds
from treasury.db import connect
from treasury.scenario import seed_bonds

from . import cases, config as cfg
from . import publisher
from .schema import init_benchmark_schema

SERIES = "SF26"
FACE = 100 * 100          # 100.00 per serial
P1_COUPON = 248           # 2.48 (500bp, 181 days, half-up)
P2_COUPON = 202           # 2.02 (400bp, 184 days, half-up)
BATCH_CASH = P1_COUPON + FACE   # 10248 = 102.48
NEW_COUPON_CASH = 2 * P1_COUPON  # 496 = 4.96 for A-2 + A-4

T_REGISTER = "2026-01-01T09:00:00"
T_ANNOUNCE = "2026-06-01T09:00:00"
T_V0 = "2026-06-01T18:00:00"
T_RC1 = "2026-07-01T09:00:00"
T_VC1 = "2026-07-01T10:00:00"
T_RC2 = "2026-07-02T11:00:00"
T_VC2 = "2026-07-02T15:00:00"
T_V1 = "2026-07-03T18:00:00"
T_RC3 = "2026-07-10T10:00:00"
T_VC3 = "2026-07-10T10:30:00"
T_V2 = "2026-07-10T11:00:00"
T_SWAP = "2026-07-10T11:30:00"
T_BUL = "2026-07-10T11:45:00"
T_V3 = "2026-07-10T12:00:00"
T_DECIDE = "2026-07-10T12:00:00"
T_HEAD = "2026-07-10T12:30:00"

OFFICE_1 = "OFF-JY-1"   # 第一教研室：已开课 A 班（在场学生持旧版红线）
OFFICE_2 = "OFF-JY-2"   # 第二教研室：未开始 B 班（接受新版）
COURSE_A = "INV-2026-A"
COURSE_B = "INV-2026-B"
COURSE_OLD = "INV-2025"

V0 = "CURVE-SF26-V0-PREISSUED"
V1 = "CURVE-SF26-V1-SOURCED"
V2 = "CURVE-SF26-V2-FOLLOWUP"
V3 = "CURVE-SF26-V3-VERIFIED"
VSWAP = "CURVE-SF26-SWAP1-VOUCHER"

LINE_OLD = 390   # 2025版讲义旧红线（bp）
LINE_NEW = 380   # 2026版讲义新红线（bp）

ACTOR_SEAT = "校验席-林岚"
ACTOR_CASH = "现金室-周岚"
ACTOR_OFFICE = "第一教研室-核验组"


# ---------------------------------------------------------------------------
# Database / registry scaffolding
# ---------------------------------------------------------------------------

def open_world(path: str = ":memory:") -> sqlite3.Connection:
    conn = connect(path)
    init_benchmark_schema(conn)
    return conn


def build_treasury_book(conn: sqlite3.Connection) -> None:
    """The starting snapshot's bond book: series, four serials, transfer, call."""
    seed_bonds(conn)


def seed_offices_and_courses(conn: sqlite3.Connection, *, course_a_adoption: str = "LATEST",
                              include_historical: bool = False) -> None:
    cfg.create_office(conn, OFFICE_1, "第一教研室（已开课 A 班·在场组）",
                      updated_at=T_ANNOUNCE,
                      note="接收模拟投资课固定日期序列；A 班学生手持 2025 版讲义旧红线")
    cfg.create_office(conn, OFFICE_2, "第二教研室（未开始 B 班·新版）",
                      updated_at=T_ANNOUNCE,
                      note="接收同一序列；B 班使用 2026 版讲义与获批核验版本")

    cfg.create_course(
        conn, COURSE_A, "模拟投资课·秋季 A 班（已开课）", SERIES, OFFICE_1,
        lecture_year=2025, lecture_edition="第2版", red_line_bp=LINE_OLD,
        curve_adoption=course_a_adoption, report_lock_version=V0,
        recalibration_policy="lock_preissued", created_at=T_ANNOUNCE,
    )
    cfg.create_course(
        conn, COURSE_B, "模拟投资课·秋季 B 班（未开始）", SERIES, OFFICE_2,
        lecture_year=2026, lecture_edition="第1版", red_line_bp=LINE_NEW,
        curve_adoption="OFFICE_VERIFIED", report_lock_version=V3,
        recalibration_policy="bulletin_recalibrate", created_at=T_ANNOUNCE,
    )

    # The fixed-date sequence the course handed to both offices on 2026-06-01.
    submitted_packet = {
        "series": SERIES,
        "fixed_dates": [
            {"date": "2026-07-01", "period": "P1", "contract_rate_bp": 500,
             "expected_coupon_cents": 4 * P1_COUPON, "expected_yield_bp": 500,
             "by_serial": {s: P1_COUPON for s in ("A-1", "A-2", "A-3", "A-4")}},
            {"date": "2027-01-01", "period": "P2", "contract_rate_bp": 400,
             "expected_coupon_cents": 4 * P2_COUPON, "expected_yield_bp": 401,
             "by_serial": {s: P2_COUPON for s in ("A-1", "A-2", "A-3", "A-4")}},
        ],
        "source": "课程按登记与 CALL-2026-01 公告整理的申报序列",
    }
    cfg.add_submission(conn, "SEQ-A-20260601", COURSE_A, OFFICE_1, SERIES, T_ANNOUNCE,
                       submitted_packet, note="A 班旧版红线所附序列")
    cfg.add_submission(conn, "SEQ-B-20260601", COURSE_B, OFFICE_2, SERIES, T_ANNOUNCE,
                       submitted_packet, note="B 班收存的同一固定日期序列")

    if include_historical:
        cfg.create_course(
            conn, COURSE_OLD, "模拟投资课·2025 秋季往届班", "SF25", OFFICE_1,
            lecture_year=2025, lecture_edition="第1版", red_line_bp=420,
            curve_adoption="PIN:CURVE-SF25-V1", report_lock_version="CURVE-SF25-V1",
            recalibration_policy="lock_preissued", created_at="2025-09-01T09:00:00",
        )
        cases.seed_closed_historical_case(
            conn, course_code=COURSE_OLD,
            case_id="CASE-RED-2025-007", alert_id="ALM-RED-20251218-007",
            opened_at="2025-12-12T18:00:00", closed_at="2025-12-18T17:00:00",
            curve_version="CURVE-SF25-V1",
            resolution={"outcome": "证据补齐后撤销警告并关闭案件",
                        "lecture": "2025版 第1版", "threshold_bp": 420},
        )


# ---------------------------------------------------------------------------
# Phased sequence ingestion + publication
# ---------------------------------------------------------------------------

def phase_preissued_v0(conn: sqlite3.Connection) -> dict:
    """V0: benchmark published before any redemption cash — registration+announcement."""
    return publisher.publish_curve(
        conn, V0, kind="preissued", published_at=T_V0, as_of=T_V0,
        caliber=publisher.CALIBER_GROSS, note="事前已发基准：仅来自登记与生效公告的预期息票序列")


def phase_first_batches_v1(conn: sqlite3.Connection) -> dict:
    """RC-1/RC-2 real redemption cash + confirmed vouchers, then sourced V1."""
    bonds.apply_redemption_receipt(
        conn, "CALL-2026-01", "RC-1", BATCH_CASH, T_RC1, ["A-1"],
        note="第一批按串号只收回 A-1",
    )
    cfg.add_voucher(
        conn, voucher_no="CV-RC1", receipt_kind="redemption", source_label="RC-1",
        series_code=SERIES, confirmed_at=T_VC1, confirmed_by=ACTOR_CASH,
        lines=[
            {"serial": "A-1", "period_start": "2026-01-01", "flow_kind": "coupon",
             "amount_cents": P1_COUPON},
            {"serial": "A-1", "period_start": "2026-07-01", "flow_kind": "principal",
             "amount_cents": FACE},
        ],
        evidence_ref="银行收款回单 BA-20260701-RC1",
        note="确收券：A-1 息票 2.48 + 本金 100.00")

    bonds.apply_redemption_receipt(
        conn, "CALL-2026-01", "RC-2", BATCH_CASH, T_RC2, ["A-3"],
        note="第二批按串号只收回 A-3",
    )
    cfg.add_voucher(
        conn, voucher_no="CV-RC2", receipt_kind="redemption", source_label="RC-2",
        series_code=SERIES, confirmed_at=T_VC2, confirmed_by=ACTOR_CASH,
        lines=[
            {"serial": "A-3", "period_start": "2026-01-01", "flow_kind": "coupon",
             "amount_cents": P1_COUPON},
            {"serial": "A-3", "period_start": "2026-07-01", "flow_kind": "principal",
             "amount_cents": FACE},
        ],
        evidence_ref="银行收款回单 BA-20260702-RC2",
        note="确收券：A-3 息票 2.48 + 本金 100.00")

    return publisher.publish_curve(
        conn, V1, kind="sourced", published_at=T_V1, as_of=T_V1,
        caliber=publisher.CALIBER_GROSS, parent_version=V0,
        note="首版带来源收益区间：两批实收后 A-1/A-3 后期息票已熄，A-2/A-4 仍在")


def open_original_alert_a(conn: sqlite3.Connection, *, run_id: str,
                          alert_id: str, case_id: str, run_at: str = T_V1) -> dict:
    """Run the baseline processing on V1 and open the original red-line case."""
    report = cases.process_course(
        conn, run_id=run_id, run_at=run_at, scenario="baseline_first_processing",
        course_code=COURSE_A)
    opened = cases.open_original_case(
        conn, course_code=COURSE_A, alert_id=alert_id, case_id=case_id,
        run_at=run_at, curve_version=V1, evaluation=report["evaluation"],
        actor=ACTOR_SEAT, run_id=run_id,
        title=f"提前停息后基准红线预警 {case_id}（P1 到期实收口径低于 {LINE_OLD}bp）")
    return {"run": report, "opened": opened}


def phase_new_sequence_rc3_v2(conn: sqlite3.Connection) -> dict:
    """The new sequence: extra real coupon cash for the two still-alive serials."""
    bonds.apply_coupon_receipt(
        conn, "CP-0710", SERIES, NEW_COUPON_CASH, T_RC3,
        lines=[
            {"serial": "A-2", "period_start": "2026-01-01", "amount_cents": P1_COUPON},
            {"serial": "A-4", "period_start": "2026-01-01", "amount_cents": P1_COUPON},
        ],
        note="新序列追加收款：未被收回的 A-2/A-4 到期 P1 息票各 2.48",
    )
    cfg.add_voucher(
        conn, voucher_no="CV-CP0710", receipt_kind="coupon", source_label="CP-0710",
        series_code=SERIES, confirmed_at=T_VC3, confirmed_by=ACTOR_CASH,
        lines=[
            {"serial": "A-2", "period_start": "2026-01-01", "flow_kind": "coupon",
             "amount_cents": P1_COUPON},
            {"serial": "A-4", "period_start": "2026-01-01", "flow_kind": "coupon",
             "amount_cents": P1_COUPON},
        ],
        evidence_ref="银行息票回单 BA-20260710-CP",
        note="新序列确收券：A-2、A-4 的 P1 息票各 2.48")

    # The course's updated fixed-date sequence packet (申报件，留痕对账用).
    cfg.add_submission(
        conn, "SEQ-NEW-20260710", COURSE_A, OFFICE_1, SERIES, T_RC3,
        {"series": SERIES, "kind": "new_sequence_followup",
         "fixed_dates": [{"date": "2026-07-01", "cash_received_cents": 4 * P1_COUPON,
                          "note": "A-1/A-3 随赎回批收讫；A-2/A-4 由 CP-0710 补收"}],
         "sources": ["RC-1", "RC-2", "CP-0710", "CV-RC1", "CV-RC2", "CV-CP0710"]},
        note="接新序列：追加收款后的固定日期序列")

    return publisher.publish_curve(
        conn, V2, kind="followup", published_at=T_V2, as_of=T_V2,
        caliber=publisher.CALIBER_GROSS, parent_version=V1,
        note="追加收款后的跟进版：P1 四券息票全部计入现金；P2 不生息段保留")


def phase_verified_v3(conn: sqlite3.Connection) -> dict:
    """New bulletin + office-approved verified live-pool version for next period."""
    cfg.create_bulletin(
        conn, "BUL-2026-07-STOP", "关于 SF26 分批提前赎回后基准曲线重校的公报",
        issued_at=T_BUL, effective_at=T_V3, caliber=publisher.CALIBER_LIVE,
        body=("CALL-2026-01 项下 A-1、A-3 已真实收回，其 2026-07-01 之后息票依法熄灭；"
              "自下一固定日期 2027-01-01 起，基准核验版按仍生息的 A-2/A-4 活券池计分母，"
              "已熄灭段列为 known_non_interest，不得再计入收益区间上沿。"),
    )
    return publisher.publish_curve(
        conn, V3, kind="verified", published_at=T_V3, as_of=T_V3,
        caliber=publisher.CALIBER_LIVE, bulletin_no="BUL-2026-07-STOP", parent_version=V2,
        note="教研室获批核验版本：新公报口径，为下一时段签新线")


# ---------------------------------------------------------------------------
# Ready-made worlds for the driver
# ---------------------------------------------------------------------------

def build_main_world(path: str) -> dict:
    """The authoritative ledger: full story + genuine warning withdrawal + Plan B."""
    conn = open_world(path)
    build_treasury_book(conn)
    seed_offices_and_courses(conn, include_historical=True)
    phase_preissued_v0(conn)
    phase_first_batches_v1(conn)
    base = open_original_alert_a(
        conn, run_id="RUN-MAIN-01", alert_id="ALM-RED-20260703-A1",
        case_id="CASE-RED-2026-001")
    phase_new_sequence_rc3_v2(conn)
    head = cases.process_course(
        conn, run_id="RUN-MAIN-02", run_at=T_HEAD,
        scenario="mainline_new_sequence_withdraw", course_code=COURSE_A,
        case_id="CASE-RED-2026-001")
    withdrawal = cases.withdraw_warning(
        conn, case_id="CASE-RED-2026-001", withdrawal_no="WDR-20260710-A1",
        run_id="RUN-MAIN-02", evidence_version=V2,
        reason=("新序列 CP-0710/CV-CP0710 实收 A-2、A-4 到期 P1 息票各 2.48；"
                "V2 显示 P1 现金端点 500bp 已回到旧红线 390bp 之上，原现金待证警告撤销"),
        actor=ACTOR_SEAT, withdrawn_at=T_HEAD)
    phase_verified_v3(conn)
    cfg.approve_verify_version(conn, OFFICE_2, V3, T_DECIDE, actor=ACTOR_OFFICE)
    decision = cfg.record_decision(
        conn, "DEC-LUNCH-20260710", T_DECIDE, choice="B_dual_version",
        rationale=("午休仅一轮历史复算额度：不提前统一换版（那会占用复算且改写在办口径）；"
                  "A 班保留 2025 版旧口径与 V0/V1/V2 旧红线立即办案并完成撤销；"
                  "B 班/下一时段启用 2026 版与教研室获批 V3 核验线（380bp）。"
                  "V0/V1/V2/V3 同时可查，已发历史票不改写。"),
        active_versions=[V0, V1, V2, V3], recalc_rounds_used=0,
        decided_by="课程组+两间教研室+校验席")
    routed = cases.route_structural_boundaries(
        conn, case_id="CASE-RED-2026-001", routed_at=T_DECIDE,
        target_version=V3, actor=ACTOR_SEAT)
    run_b = cases.process_course(
        conn, run_id="RUN-MAIN-03", run_at=T_HEAD,
        scenario="mainline_new_class_verified_version", course_code=COURSE_B,
        action="clear")
    conn.commit()
    return {"conn": conn, "path": path, "base_run": base["run"], "head_run": head,
            "withdrawal": withdrawal, "new_class_run": run_b, "decision": decision,
            "boundaries_routed": routed}


def build_experiment_world(path: str, lever: str) -> dict:
    """Independent replay DB for one prescribed processing run.

    lever='voucher'  -> replace exactly one 确收券, benchmark moves, keep pending.
    lever='version'  -> fixed sequence, only the office-approved verification
                        version adoption changes, case closes.
    """
    assert lever in ("voucher", "version")
    tag = "EXP1" if lever == "voucher" else "EXP2"
    conn = open_world(path)
    build_treasury_book(conn)
    seed_offices_and_courses(conn, course_a_adoption="LATEST", include_historical=False)
    phase_preissued_v0(conn)
    phase_first_batches_v1(conn)
    base = open_original_alert_a(
        conn, run_id=f"RUN-{tag}-BASE", alert_id=f"ALM-{tag}-001",
        case_id=f"CASE-{tag}-001")
    phase_new_sequence_rc3_v2(conn)

    if lever == "voucher":
        # The single prescribed data lever: replace one confirmed voucher.
        cfg.replace_voucher(
            conn, "CV-CP0710", "CV-CP0710-R1", confirmed_at=T_SWAP,
            confirmed_by="银行复函核验-周岚",
            lines=[
                {"serial": "A-2", "period_start": "2026-01-01", "flow_kind": "coupon",
                 "amount_cents": P1_COUPON},
            ],
            evidence_ref="银行复函 BA-20260710-CP-R1（仅确认 A-2 段）",
            note="替换一张确收券：A-4 段 2.48 复函未确认，退回待证")
        swap = publisher.publish_curve(
            conn, VSWAP, kind="swap_recheck", published_at=T_SWAP, as_of=T_V2,
            caliber=publisher.CALIBER_GROSS, parent_version=V2,
            note="仅因 CV-CP0710→CV-CP0710-R1 替换而重算的基准；账本序列未变")
        head = cases.process_course(
            conn, run_id=f"RUN-{tag}-HEAD", run_at=T_HEAD,
            scenario="exp1_replace_one_confirmed_voucher", course_code=COURSE_A,
            case_id=f"CASE-{tag}-001")
        action = cases.keep_pending(
            conn, case_id=f"CASE-{tag}-001",
            boundary_code="BND-EXP1-A4-VOUCHER-EVIDENCE",
            boundary_description=("被替换确收券 CV-CP0710-R1 仅覆盖 A-2 的 P1 息票 2.48；"
                                  "A-4 的 2.48 虽已在账本 CP-0710 收款，却缺 active 确收证据，"
                                  "计入待证应收；原红线报警保持生效"),
            run_id=f"RUN-{tag}-HEAD", curve_version=VSWAP, actor=ACTOR_SEAT,
            decided_at=T_HEAD, evidence_ref="CV-CP0710-R1 / BA-20260710-CP-R1")
        return {"conn": conn, "path": path, "tag": tag, "lever": lever,
                "base_run": base["run"], "head_run": head, "action": action,
                "swap_version": swap["version_code"]}

    # lever == 'version': sequence fingerprint stays identical; only adoption moves.
    phase_verified_v3(conn)
    cfg.approve_verify_version(conn, OFFICE_1, V3, T_DECIDE, actor=ACTOR_OFFICE)
    cfg.set_curve_adoption(
        conn, COURSE_A, "OFFICE_VERIFIED", T_DECIDE, actor=ACTOR_OFFICE,
        reason="固定序列不动；仅改调第一教研室获批核验版本 V3（BUL-2026-07 活券池口径）")
    head = cases.process_course(
        conn, run_id=f"RUN-{tag}-HEAD", run_at=T_HEAD,
        scenario="exp2_fixed_sequence_version_only_switch", course_code=COURSE_A,
        case_id=f"CASE-{tag}-001")
    action = cases.close_case(
        conn, case_id=f"CASE-{tag}-001", close_ref=f"CLOSE-{tag}-001",
        run_id=f"RUN-{tag}-HEAD", curve_version=V3,
        resolution=("固定序列（book fingerprint 与基线一致）经新序列 RC-3 补齐 P1 现金，"
                    "且课程仅切换到教研室获批 V3 核验版：P1 现金端点 500bp、P2 活券池 401bp "
                    "均不低于旧红线 390bp；提前停息段已按公报隔离为 known_non_interest"),
        actor=ACTOR_SEAT, closed_at=T_HEAD)
    return {"conn": conn, "path": path, "tag": tag, "lever": lever,
            "base_run": base["run"], "head_run": head, "action": action}
