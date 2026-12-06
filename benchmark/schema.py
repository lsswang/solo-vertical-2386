"""SQLite schema for the benchmark publishing / red-line validation layer.

The treasury schema owns the bond sequence (series, coupons, announcements,
receipts and allocations).  These tables add the course-config and audit layer
that turns that sequence into sourced benchmark curve versions and red-line
cases.  Curve versions are immutable content-addressed snapshots; every seat
action appends an event instead of rewriting history.
"""

from __future__ import annotations

import sqlite3

BENCHMARK_SCHEMA = """
PRAGMA foreign_keys = ON;

-- 两间教研室：课程序列的接收方，各自维护“获批核验版本”。
CREATE TABLE IF NOT EXISTS teaching_offices (
    code                     TEXT PRIMARY KEY,
    name                     TEXT NOT NULL,
    approved_verify_version  TEXT,
    updated_at               TEXT NOT NULL,
    note                     TEXT
);

-- 模拟投资课的班次配置：讲义年份/版次、报警阈值、按配置采用哪条曲线。
CREATE TABLE IF NOT EXISTS courses (
    code                  TEXT PRIMARY KEY,
    title                 TEXT NOT NULL,
    series_code           TEXT NOT NULL,
    office_code           TEXT NOT NULL REFERENCES teaching_offices(code),
    lecture_year          INTEGER NOT NULL,
    lecture_edition       TEXT NOT NULL,
    red_line_bp           INTEGER NOT NULL,
    metric                TEXT NOT NULL DEFAULT 'matured_cash_low_bp',
    curve_adoption        TEXT NOT NULL,   -- LATEST | PIN:<version> | OFFICE_VERIFIED
    report_lock_version   TEXT,            -- 旧报告锁定的事前已发基准
    recalibration_policy  TEXT NOT NULL DEFAULT 'lock_preissued',
    status                TEXT NOT NULL DEFAULT 'active',
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

-- 校验席对年份/版次/阈值的每次调整留痕。
CREATE TABLE IF NOT EXISTS threshold_history (
    id             INTEGER PRIMARY KEY,
    course_code    TEXT NOT NULL REFERENCES courses(code),
    lecture_year   INTEGER NOT NULL,
    lecture_edition TEXT NOT NULL,
    red_line_bp    INTEGER NOT NULL,
    changed_at     TEXT NOT NULL,
    changed_by     TEXT NOT NULL,
    reason         TEXT
);

-- 新公报（按协议重校基准的依据），与债券侧的生效公告互为来源。
CREATE TABLE IF NOT EXISTS bulletins (
    bulletin_no   TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    issued_at     TEXT NOT NULL,
    effective_at  TEXT NOT NULL,
    caliber       TEXT NOT NULL,           -- gross_registered_face | live_pool
    body          TEXT,
    created_at    TEXT NOT NULL
);

-- 课程向教研室交过的固定日期收益序列（申报件，仅供对账；曲线不从此处取数）。
CREATE TABLE IF NOT EXISTS sequence_submissions (
    submission_no  TEXT PRIMARY KEY,
    course_code     TEXT NOT NULL REFERENCES courses(code),
    office_code     TEXT NOT NULL REFERENCES teaching_offices(code),
    series_code     TEXT NOT NULL,
    submitted_at    TEXT NOT NULL,
    packet_json     TEXT NOT NULL,
    note            TEXT,
    created_at      TEXT NOT NULL
);

-- 确收券：现金实收的确认凭证文档；替换时旧券置 superseded 并保留链条。
CREATE TABLE IF NOT EXISTS cash_vouchers (
    voucher_no         TEXT PRIMARY KEY,
    receipt_kind       TEXT NOT NULL CHECK (receipt_kind IN ('redemption', 'coupon')),
    source_label       TEXT NOT NULL,     -- treasury  receipt label (RC-1 / CP-...)
    series_code        TEXT NOT NULL,
    confirmed_at       TEXT NOT NULL,
    confirmed_by       TEXT NOT NULL,
    total_cents        INTEGER NOT NULL,
    status             TEXT NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active', 'superseded')),
    replaces_voucher_no TEXT REFERENCES cash_vouchers(voucher_no),
    evidence_ref       TEXT,
    note               TEXT,
    created_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cash_voucher_lines (
    id           INTEGER PRIMARY KEY,
    voucher_no   TEXT NOT NULL REFERENCES cash_vouchers(voucher_no),
    serial       TEXT NOT NULL,
    period_start TEXT NOT NULL,            -- coupon period start date (YYYY-MM-DD)
    flow_kind    TEXT NOT NULL CHECK (flow_kind IN ('coupon', 'principal')),
    amount_cents INTEGER NOT NULL,
    UNIQUE (voucher_no, serial, period_start, flow_kind)
);

-- 发布端产出的不可变基准曲线版本（内容 digest 防篡改）。
CREATE TABLE IF NOT EXISTS curve_versions (
    version_code  TEXT PRIMARY KEY,
    series_code   TEXT NOT NULL,
    kind          TEXT NOT NULL,          -- preissued | sourced | followup | verified | swap_recheck
    published_at  TEXT NOT NULL,
    as_of         TEXT NOT NULL,
    caliber       TEXT NOT NULL,           -- gross_registered_face | live_pool
    bulletin_no   TEXT REFERENCES bulletins(bulletin_no),
    parent_version TEXT,
    status        TEXT NOT NULL DEFAULT 'active',  -- active | superseded
    digest        TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    source_counts_json TEXT NOT NULL,
    note          TEXT
);

CREATE TABLE IF NOT EXISTS curve_periods (
    id                INTEGER PRIMARY KEY,
    version_code      TEXT NOT NULL REFERENCES curve_versions(version_code),
    period_start      TEXT NOT NULL,
    period_end        TEXT NOT NULL,
    pay_date          TEXT NOT NULL,
    days              INTEGER NOT NULL,
    face_base_cents   INTEGER NOT NULL,
    cash_cents        INTEGER NOT NULL,
    receivable_cents INTEGER NOT NULL,
    non_interest_cents INTEGER NOT NULL,
    alive_cents       INTEGER NOT NULL,
    low_bp            INTEGER NOT NULL,
    high_bp           INTEGER NOT NULL,
    UNIQUE (version_code, period_start)
);

CREATE TABLE IF NOT EXISTS curve_components (
    id              INTEGER PRIMARY KEY,
    version_code    TEXT NOT NULL REFERENCES curve_versions(version_code),
    period_start    TEXT NOT NULL,
    serial          TEXT NOT NULL,
    bucket          TEXT NOT NULL CHECK (bucket IN ('cash', 'receivable', 'non_interest')),
    subkind         TEXT NOT NULL,       -- paid_vouchered | due_unpaid | future_scheduled | evidence_pending | cancelled_cessation
    amount_cents    INTEGER NOT NULL,
    sources_json    TEXT NOT NULL,
    UNIQUE (version_code, period_start, serial, bucket)
);

-- 原报警票：生成时快照曲线版本/阈值/finding，之后只改状态、不改内容。
CREATE TABLE IF NOT EXISTS redline_alerts (
    alert_id        TEXT PRIMARY KEY,
    course_code     TEXT NOT NULL REFERENCES courses(code),
    case_id         TEXT,
    curve_version   TEXT NOT NULL,
    threshold_bp    INTEGER NOT NULL,
    metric          TEXT NOT NULL,
    scope_period_start TEXT,
    severity        TEXT NOT NULL,       -- warning_cash_gap | hard_breach
    finding_json    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'withdrawn', 'confirmed')),
    created_at      TEXT NOT NULL,
    raised_by       TEXT NOT NULL,
    withdrawn_at    TEXT,
    withdrawal_ref  TEXT,
    note            TEXT
);

-- 红线案件（校验席台账，含往年已关闭案件）。
CREATE TABLE IF NOT EXISTS redline_cases (
    case_id           TEXT PRIMARY KEY,
    course_code       TEXT NOT NULL REFERENCES courses(code),
    office_code       TEXT NOT NULL REFERENCES teaching_offices(code),
    lecture_year      INTEGER NOT NULL,
    lecture_edition   TEXT NOT NULL,
    original_alert_id TEXT NOT NULL,
    title             TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'open'
                      CHECK (status IN ('open', 'pending_review', 'closed')),
    close_action      TEXT,              -- warning_withdrawn | case_closed | historical_closed
    opened_at         TEXT NOT NULL,
    closed_at         TEXT,
    resolution_json   TEXT,
    created_at        TEXT NOT NULL
);

-- 待复核边界：保留的证据缺口/不生息段去向。
CREATE TABLE IF NOT EXISTS case_boundaries (
    id           INTEGER PRIMARY KEY,
    case_id      TEXT NOT NULL REFERENCES redline_cases(case_id),
    boundary_code TEXT NOT NULL,
    description  TEXT NOT NULL,
    evidence_ref TEXT,
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'routed_next_period')),
    created_at   TEXT NOT NULL,
    resolved_at  TEXT,
    UNIQUE (case_id, boundary_code)
);

-- 撤销警告凭证（真正的撤销留痕）。
CREATE TABLE IF NOT EXISTS warning_withdrawals (
    withdrawal_no     TEXT PRIMARY KEY,
    alert_id          TEXT NOT NULL REFERENCES redline_alerts(alert_id),
    case_id           TEXT NOT NULL REFERENCES redline_cases(case_id),
    run_id            TEXT,
    evidence_version  TEXT NOT NULL,
    reason            TEXT NOT NULL,
    actor             TEXT NOT NULL,
    withdrawn_at      TEXT NOT NULL
);

-- 案件事件流水：已发历史票的每次追加/处置都只增不改。
CREATE TABLE IF NOT EXISTS case_events (
    id          INTEGER PRIMARY KEY,
    case_id     TEXT NOT NULL REFERENCES redline_cases(case_id),
    event_at    TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    actor       TEXT NOT NULL,
    run_id      TEXT,
    curve_version TEXT,
    alert_id    TEXT,
    detail_json TEXT
);

-- 次次处理运行记录：按课程配置查回的采用曲线、阈值快照与原报警。
CREATE TABLE IF NOT EXISTS processing_runs (
    run_id               TEXT PRIMARY KEY,
    run_at               TEXT NOT NULL,
    scenario             TEXT NOT NULL,
    course_code          TEXT NOT NULL REFERENCES courses(code),
    book_fingerprint     TEXT NOT NULL,
    evidence_fingerprint TEXT NOT NULL,
    adoption_rule        TEXT NOT NULL,
    adopted_curve        TEXT NOT NULL,
    curve_digest         TEXT NOT NULL,
    threshold_bp         INTEGER NOT NULL,
    original_alert_id    TEXT,
    case_id              TEXT,
    action               TEXT,          -- raise_alert | reaffirm | withdraw_warning | close_case | keep_pending | clear
    report_json          TEXT NOT NULL,
    created_at           TEXT NOT NULL
);

-- 午休版本方案裁决记录。
CREATE TABLE IF NOT EXISTS governance_decisions (
    decision_no            TEXT PRIMARY KEY,
    decided_at             TEXT NOT NULL,
    choice                 TEXT NOT NULL,  -- A_uniform_switch | B_dual_version
    historical_recalc_rounds_used INTEGER NOT NULL DEFAULT 0,
    rationale              TEXT NOT NULL,
    active_versions_json   TEXT NOT NULL,
    decided_by             TEXT NOT NULL
);
"""


def init_benchmark_schema(conn: sqlite3.Connection) -> None:
    """Create benchmark tables (idempotent) on an open treasury connection."""
    conn.executescript(BENCHMARK_SCHEMA)
    conn.commit()
