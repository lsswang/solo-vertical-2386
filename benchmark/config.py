"""Course configuration and the validation seat's managed registries.

The seat manages lecture-note year/edition, alert thresholds and closed cases.
Every processing run resolves *which curve the course config adopts* here, so a
run can never silently compare against an unrelated benchmark:

* ``LATEST``            — newest published version for the series;
* ``PIN:<version>``     — a fixed version (e.g. the pre-issued base locked by a
                          printed old red line / an issued report);
* ``OFFICE_VERIFIED``   — the version the teaching office currently approves as
                          its verification edition.
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from treasury.db import norm_dt, now_iso

from . import publisher


class ConfigError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Offices / courses / thresholds
# ---------------------------------------------------------------------------

def create_office(conn: sqlite3.Connection, code: str, name: str,
                  approved_verify_version: Optional[str] = None,
                  updated_at: Optional[str] = None, note: Optional[str] = None) -> None:
    conn.execute(
        """INSERT INTO teaching_offices(code, name, approved_verify_version, updated_at, note)
           VALUES (?,?,?,?,?)""",
        (code, name, approved_verify_version, norm_dt(updated_at or now_iso()), note),
    )
    conn.commit()


def approve_verify_version(conn: sqlite3.Connection, office_code: str, version_code: str,
                           approved_at: str, actor: str = "校验席") -> None:
    exists = conn.execute("SELECT 1 FROM curve_versions WHERE version_code=?",
                          (version_code,)).fetchone()
    if not exists:
        raise ConfigError(f"cannot approve unknown curve version {version_code}")
    conn.execute(
        "UPDATE teaching_offices SET approved_verify_version=?, updated_at=? WHERE code=?",
        (version_code, norm_dt(approved_at), office_code),
    )
    conn.commit()


def create_course(
    conn: sqlite3.Connection,
    code: str,
    title: str,
    series_code: str,
    office_code: str,
    lecture_year: int,
    lecture_edition: str,
    red_line_bp: int,
    curve_adoption: str,
    report_lock_version: Optional[str] = None,
    recalibration_policy: str = "lock_preissued",
    created_at: Optional[str] = None,
) -> None:
    if curve_adoption not in ("LATEST", "OFFICE_VERIFIED") and not curve_adoption.startswith("PIN:"):
        raise ConfigError(f"unknown curve_adoption rule: {curve_adoption}")
    conn.execute(
        """INSERT INTO courses(code, title, series_code, office_code, lecture_year,
               lecture_edition, red_line_bp, metric, curve_adoption, report_lock_version,
               recalibration_policy, status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?, 'matured_cash_low_bp', ?, ?, ?, 'active', ?, ?)""",
        (code, title, series_code, office_code, lecture_year, lecture_edition,
         red_line_bp, curve_adoption, report_lock_version, recalibration_policy,
         norm_dt(created_at or now_iso()), norm_dt(created_at or now_iso())),
    )
    conn.execute(
        """INSERT INTO threshold_history(course_code, lecture_year, lecture_edition,
               red_line_bp, changed_at, changed_by, reason)
           VALUES (?,?,?,?,?,?,?)""",
        (code, lecture_year, lecture_edition, red_line_bp,
         norm_dt(created_at or now_iso()), "校验席", "课程建账时登记讲义版次与红线阈值"),
    )
    conn.commit()


def get_course(conn: sqlite3.Connection, course_code: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM courses WHERE code=?", (course_code,)).fetchone()
    if row is None:
        raise ConfigError(f"unknown course: {course_code}")
    return row


def set_curve_adoption(conn: sqlite3.Connection, course_code: str, rule: str,
                       changed_at: str, actor: str = "校验席", reason: str = "") -> None:
    """Change only the adoption rule — the sequence and thresholds stay put."""
    if rule not in ("LATEST", "OFFICE_VERIFIED") and not rule.startswith("PIN:"):
        raise ConfigError(f"unknown curve_adoption rule: {rule}")
    conn.execute(
        "UPDATE courses SET curve_adoption=?, updated_at=? WHERE code=?",
        (rule, norm_dt(changed_at), course_code),
    )
    conn.execute(
        """INSERT INTO threshold_history(course_code, lecture_year, lecture_edition,
               red_line_bp, changed_at, changed_by, reason)
           SELECT code, lecture_year, lecture_edition, red_line_bp, ?, ?, ?
           FROM courses WHERE code=?""",
        (norm_dt(changed_at), actor, f"采用曲线配置调整为 {rule}；{reason}", course_code),
    )
    conn.commit()


def change_threshold(conn: sqlite3.Connection, course_code: str, red_line_bp: int,
                     changed_at: str, actor: str = "校验席", reason: str = "") -> None:
    conn.execute("UPDATE courses SET red_line_bp=?, updated_at=? WHERE code=?",
                 (int(red_line_bp), norm_dt(changed_at), course_code))
    row = get_course(conn, course_code)
    conn.execute(
        """INSERT INTO threshold_history(course_code, lecture_year, lecture_edition,
               red_line_bp, changed_at, changed_by, reason)
           VALUES (?,?,?,?,?,?,?)""",
        (course_code, row["lecture_year"], row["lecture_edition"], int(red_line_bp),
         norm_dt(changed_at), actor, reason or "报警阈值调整"),
    )
    conn.commit()


def resolve_adopted_curve(conn: sqlite3.Connection, course: sqlite3.Row) -> dict:
    """Resolve the course config's adoption rule to a concrete curve version."""
    rule = course["curve_adoption"]
    series = course["series_code"]
    if rule == "LATEST":
        row = conn.execute(
            """SELECT * FROM curve_versions WHERE series_code=?
               ORDER BY published_at DESC, rowid DESC LIMIT 1""", (series,)).fetchone()
    elif rule == "OFFICE_VERIFIED":
        office = conn.execute("SELECT approved_verify_version FROM teaching_offices WHERE code=?",
                              (course["office_code"],)).fetchone()
        code = office["approved_verify_version"] if office else None
        if not code:
            raise ConfigError(f"office {course['office_code']} has no approved verify version")
        row = conn.execute("SELECT * FROM curve_versions WHERE version_code=?", (code,)).fetchone()
    elif rule.startswith("PIN:"):
        code = rule.split(":", 1)[1]
        row = conn.execute("SELECT * FROM curve_versions WHERE version_code=?", (code,)).fetchone()
    else:  # pragma: no cover - guarded at write time
        raise ConfigError(f"unsupported adoption rule: {rule}")
    if row is None:
        raise ConfigError(f"adopted curve not found for rule {rule}")
    return {"rule": rule, "version": dict(row),
            "payload": __import__("json").loads(row["payload_json"])}


# ---------------------------------------------------------------------------
# Bulletins / submissions / vouchers
# ---------------------------------------------------------------------------

def create_bulletin(conn: sqlite3.Connection, bulletin_no: str, title: str, issued_at: str,
                    effective_at: str, caliber: str, body: str) -> None:
    conn.execute(
        """INSERT INTO bulletins(bulletin_no, title, issued_at, effective_at, caliber, body, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (bulletin_no, title, norm_dt(issued_at), norm_dt(effective_at), caliber, body, now_iso()),
    )
    conn.commit()


def add_submission(conn: sqlite3.Connection, submission_no: str, course_code: str,
                   office_code: str, series_code: str, submitted_at: str, packet: dict,
                   note: str = "") -> None:
    import json
    conn.execute(
        """INSERT INTO sequence_submissions(submission_no, course_code, office_code, series_code,
               submitted_at, packet_json, note, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (submission_no, course_code, office_code, series_code, norm_dt(submitted_at),
         publisher.canonical_json(packet), note, now_iso()),
    )
    conn.commit()


def add_voucher(conn: sqlite3.Connection, *, voucher_no: str, receipt_kind: str,
                source_label: str, series_code: str, confirmed_at: str, confirmed_by: str,
                lines: list[dict], evidence_ref: Optional[str] = None, note: Optional[str] = None,
                replaces: Optional[str] = None, created_at: Optional[str] = None) -> int:
    """Register a 确收券 with its per-serial/per-period lines.

    ``lines``: ``[{"serial", "period_start" (YYYY-MM-DD), "flow_kind", "amount_cents"}]``.
    """
    total = sum(int(line["amount_cents"]) for line in lines)
    cur = conn.execute(
        """INSERT INTO cash_vouchers(voucher_no, receipt_kind, source_label, series_code,
               confirmed_at, confirmed_by, total_cents, status, replaces_voucher_no,
               evidence_ref, note, created_at)
           VALUES (?,?,?,?,?,?,?, 'active', ?, ?, ?, ?)""",
        (voucher_no, receipt_kind, source_label, series_code, norm_dt(confirmed_at),
         confirmed_by, total, replaces, evidence_ref, note,
         norm_dt(created_at or confirmed_at)),
    )
    vid = int(cur.lastrowid)
    for line in lines:
        conn.execute(
            """INSERT INTO cash_voucher_lines(voucher_no, serial, period_start, flow_kind, amount_cents)
               VALUES (?,?,?,?,?)""",
            (voucher_no, line["serial"], line["period_start"], line["flow_kind"],
             int(line["amount_cents"])),
        )
    conn.commit()
    return vid


def replace_voucher(conn: sqlite3.Connection, old_no: str, new_no: str, *,
                    confirmed_at: str, confirmed_by: str, lines: list[dict],
                    evidence_ref: Optional[str] = None, note: str = "") -> None:
    """Replace exactly one confirmed voucher.

    The old voucher is preserved as ``superseded`` (its lines remain for audit)
    and the new active voucher carries ``replaces_voucher_no``.  The treasury
    arrival facts are untouched — only the benchmark cash-evidence document
    changes, which is exactly the lever in processing run 1.
    """
    old = conn.execute("SELECT * FROM cash_vouchers WHERE voucher_no=?", (old_no,)).fetchone()
    if old is None:
        raise ConfigError(f"no such voucher: {old_no}")
    if old["status"] != "active":
        raise ConfigError(f"voucher {old_no} is already {old['status']}")
    if conn.execute("SELECT 1 FROM cash_vouchers WHERE voucher_no=?", (new_no,)).fetchone():
        raise ConfigError(f"voucher {new_no} already exists")
    conn.execute("UPDATE cash_vouchers SET status='superseded' WHERE voucher_no=?", (old_no,))
    add_voucher(
        conn, voucher_no=new_no, receipt_kind=old["receipt_kind"],
        source_label=old["source_label"], series_code=old["series_code"],
        confirmed_at=confirmed_at, confirmed_by=confirmed_by, lines=lines,
        evidence_ref=evidence_ref, note=note or f"替换 {old_no}：以银行复函为准",
        replaces=old_no, created_at=confirmed_at,
    )


def record_decision(conn: sqlite3.Connection, decision_no: str, decided_at: str, choice: str,
                    rationale: str, active_versions: list[str], decided_by: str = "校验席+课程组",
                    recalc_rounds_used: int = 0) -> None:
    import json
    conn.execute(
        """INSERT INTO governance_decisions(decision_no, decided_at, choice,
               historical_recalc_rounds_used, rationale, active_versions_json, decided_by)
           VALUES (?,?,?,?,?,?,?)""",
        (decision_no, norm_dt(decided_at), choice, int(recalc_rounds_used), rationale,
         json.dumps(active_versions, ensure_ascii=False), decided_by),
    )
    conn.commit()
