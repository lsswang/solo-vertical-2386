"""Red-line evaluation, case ledger and the validation seat's actions.

A processing run is fully traceable: it records the course config's resolved
adopted curve (with digest), the threshold snapshot, both sequence fingerprints
and the case's original alert.  The engine only *evaluates*; the three seat
actions below are explicit state transitions with append-only events:

* :func:`withdraw_warning` — the alerted cash gap is cured by new sourced cash
  (evidence complete); the original alert ticket is withdrawn and the case
  closes with ``warning_withdrawn``.
* :func:`close_case`       — the matter is resolved through the approved verified
  version / agreement (e.g. cessation re-calibrated to the live-pool line); the
  case closes with ``case_closed``.
* :func:`keep_pending`     — evidence is missing or sources conflict; the case
  stays ``pending_review`` with explicit boundaries and the original red line
  remains active (no hand-filled status).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from treasury.db import norm_dt, now_iso, parse_dt

from . import config as config_mod
from . import publisher


class CaseError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_curve(payload: dict, threshold_bp: int, run_at: str) -> dict:
    """Compare a published interval curve against the course red line.

    Rule (documented with the course metric ``matured_cash_low_bp``):

    * A **matured** fixed date (pay date <= run time) is judged on the
      countable-cash endpoint ``low_bp``.  If it is below the line while the
      contractual interval upper bound ``high_bp`` is at/above the line, the
      finding is a curable ``warning_cash_gap`` (cash evidence pending).  If
      even ``high_bp`` is below the line it is ``hard_breach``.
    * A **future** period is reported as a boundary on the sourced contractual
      point ``high_bp`` (a known structural segment such as early cessation),
      but does not by itself raise a matured-date alarm.
    """
    run_dt = parse_dt(run_at)
    findings: list[dict] = []
    boundaries: list[dict] = []
    for p in payload["periods"]:
        pay_dt = parse_dt(p["pay_date"])
        base = {
            "period_start": p["period_start"], "pay_date": p["pay_date"],
            "low_bp": p["low_bp"], "high_bp": p["high_bp"],
            "cash_cents": p["cash_cents"], "receivable_cents": p["receivable_cents"],
            "non_interest_cents": p["non_interest_cents"],
            "face_base_cents": p["face_base_cents"],
            "threshold_bp": int(threshold_bp),
        }
        if pay_dt <= run_dt:
            if p["low_bp"] < threshold_bp:
                severity = "warning_cash_gap" if p["high_bp"] >= threshold_bp else "hard_breach"
                missing_bp = threshold_bp - p["low_bp"]
                findings.append({**base, "severity": severity, "kind": "matured_cash_gap",
                                 "shortfall_bp": missing_bp,
                                 "curable_by_receivables": p["high_bp"] >= threshold_bp})
        else:
            if p["high_bp"] < threshold_bp:
                boundaries.append({**base, "kind": "forward_curve_below_line",
                                    "gap_bp": threshold_bp - p["high_bp"],
                                    "note": "future segment's sourced contractual point is under the line"})
            if p["non_interest_cents"] > 0:
                boundaries.append({
                    "period_start": p["period_start"], "kind": "known_non_interest_segment",
                    "non_interest_cents": p["non_interest_cents"],
                    "note": "cancelled coupons of truly redeemed serials; excluded from the live curve",
                })
    return {"findings": findings, "boundaries": boundaries,
            "action_recommendation": recommend(findings, boundaries)}


def recommend(findings: list[dict], boundaries: list[dict]) -> str:
    if any(f["severity"] == "hard_breach" for f in findings):
        return "keep_pending"
    if findings:
        return "withdraw_or_keep_evidence"  # decided from the new evidence by the seat
    return "clear"


# ---------------------------------------------------------------------------
# Case / alert construction (the original alarm ticket)
# ---------------------------------------------------------------------------

def _event(conn, case_id: str, event_at: str, event_type: str, actor: str,
           run_id: Optional[str] = None, curve_version: Optional[str] = None,
           alert_id: Optional[str] = None, detail: Optional[dict] = None) -> None:
    conn.execute(
        """INSERT INTO case_events(case_id, event_at, event_type, actor, run_id,
               curve_version, alert_id, detail_json)
           VALUES (?,?,?,?,?,?,?,?)""",
        (case_id, norm_dt(event_at), event_type, actor, run_id, curve_version, alert_id,
         publisher.canonical_json(detail or {})),
    )


def add_boundary(conn, case_id: str, boundary_code: str, description: str,
                 created_at: str, evidence_ref: Optional[str] = None,
                 status: str = "open") -> None:
    conn.execute(
        """INSERT INTO case_boundaries(case_id, boundary_code, description, evidence_ref,
               status, created_at, resolved_at)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(case_id, boundary_code) DO UPDATE SET
             description=excluded.description, evidence_ref=excluded.evidence_ref""",
        (case_id, boundary_code, description, evidence_ref, status, norm_dt(created_at),
         norm_dt(created_at) if status != "open" else None),
    )


def open_original_case(
    conn: sqlite3.Connection,
    *,
    course_code: str,
    alert_id: str,
    case_id: str,
    run_at: str,
    curve_version: str,
    evaluation: dict,
    actor: str = "校验席-值班",
    title: Optional[str] = None,
    run_id: Optional[str] = None,
) -> dict:
    """Create the immutable original alert + case from the first real breach."""
    course = config_mod.get_course(conn, course_code)
    if not evaluation["findings"]:
        raise CaseError("cannot open a red-line case without a matured finding")
    primary = evaluation["findings"][0]
    severity = primary["severity"]
    conn.execute(
        """INSERT INTO redline_alerts(alert_id, course_code, case_id, curve_version,
               threshold_bp, metric, scope_period_start, severity, finding_json, status,
               created_at, raised_by, note)
           VALUES (?,?,?,?,?, 'matured_cash_low_bp', ?, ?, ?, 'active', ?, ?,
                   '首次处理按课程配置采用的曲线生成的原报警票，快照不可改写')""",
        (alert_id, course_code, case_id, curve_version, int(course["red_line_bp"]),
         primary["period_start"], severity, publisher.canonical_json(primary),
         norm_dt(run_at), actor),
    )
    conn.execute(
        """INSERT INTO redline_cases(case_id, course_code, office_code, lecture_year,
               lecture_edition, original_alert_id, title, status, opened_at, created_at)
           VALUES (?,?,?,?,?,?,?, 'open', ?, ?)""",
        (case_id, course_code, course["office_code"], int(course["lecture_year"]),
         course["lecture_edition"], alert_id,
         title or f"红线案件 {case_id}（{course['lecture_year']}版讲义 第{course['lecture_edition']}次）",
         norm_dt(run_at), norm_dt(run_at)),
    )
    _event(conn, case_id, run_at, "alert_raised", actor, run_id=run_id,
           curve_version=curve_version, alert_id=alert_id,
           detail={"finding": primary, "all_findings": evaluation["findings"],
                   "boundaries": evaluation["boundaries"]})
    for b in evaluation["boundaries"]:
        code = f"BND-{case_id}-{b['kind']}-{b.get('period_start', 'x')}"
        add_boundary(conn, case_id, code, b.get("note") or b["kind"], run_at,
                     evidence_ref=f"curve:{curve_version}")
    if run_id:
        # The baseline run that produced the alarm is itself linked to the
        # original ticket, so every run record can look the alert back up.
        conn.execute(
            "UPDATE processing_runs SET original_alert_id=?, case_id=?, action='raise_alert' "
            "WHERE run_id=?", (alert_id, case_id, run_id),
        )
    conn.commit()
    return {"alert_id": alert_id, "case_id": case_id, "severity": severity,
            "primary_finding": primary}


def seed_closed_historical_case(
    conn: sqlite3.Connection, *, course_code: str, case_id: str, alert_id: str,
    opened_at: str, closed_at: str, curve_version: str, resolution: dict,
    actor: str = "校验席-往届值班",
) -> None:
    """Register an already-closed red-line case from a prior lecture edition."""
    course = config_mod.get_course(conn, course_code)
    conn.execute(
        """INSERT INTO redline_alerts(alert_id, course_code, case_id, curve_version,
               threshold_bp, metric, scope_period_start, severity, finding_json, status,
               created_at, raised_by, withdrawn_at, withdrawal_ref, note)
           VALUES (?,?,?,?,?, 'matured_cash_low_bp', '2026-01-01', 'warning_cash_gap',
                   ?, 'withdrawn', ?, ?, ?, 'WDR-HIST', '往年版次已办结红线案件，仅作台账留存')""",
        (alert_id, course_code, case_id, curve_version, int(course["red_line_bp"]),
         publisher.canonical_json({"historical": True, "resolution": resolution}),
         norm_dt(opened_at), actor, norm_dt(closed_at)),
    )
    conn.execute(
        """INSERT INTO redline_cases(case_id, course_code, office_code, lecture_year,
               lecture_edition, original_alert_id, title, status, close_action,
               opened_at, closed_at, resolution_json, created_at)
           VALUES (?,?,?,?,?,?,?, 'closed', 'historical_closed', ?, ?, ?, ?)""",
        (case_id, course_code, course["office_code"], int(course["lecture_year"]),
         course["lecture_edition"], alert_id, f"往届红线案件 {case_id}（已关闭）",
         norm_dt(opened_at), norm_dt(closed_at), publisher.canonical_json(resolution),
         norm_dt(closed_at)),
    )
    _event(conn, case_id, opened_at, "alert_raised", actor, curve_version=curve_version,
           alert_id=alert_id, detail={"historical": True})
    _event(conn, case_id, closed_at, "case_closed", actor, curve_version=curve_version,
           alert_id=alert_id, detail=resolution)
    conn.commit()


# ---------------------------------------------------------------------------
# Processing runs — the “次次按课程配置查回采用的曲线和原报警” entry point
# ---------------------------------------------------------------------------

def latest_case_for_course(conn: sqlite3.Connection, course_code: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM redline_cases WHERE course_code=? ORDER BY opened_at DESC, rowid DESC LIMIT 1",
        (course_code,)).fetchone()


def process_course(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    run_at: str,
    scenario: str,
    course_code: str,
    case_id: Optional[str] = None,
    curve_override: Optional[str] = None,
    action: Optional[str] = None,
) -> dict:
    """Resolve the course's adopted curve, evaluate it and persist a run record.

    Returns the full report.  The run always carries the original alert id of
    the course's case (explicit ``case_id`` wins) so every handling can look
    back at the original alarm ticket and its snapshots.
    """
    course = config_mod.get_course(conn, course_code)
    if curve_override:
        vrow = conn.execute("SELECT * FROM curve_versions WHERE version_code=?",
                            (curve_override,)).fetchone()
        if vrow is None:
            raise CaseError(f"curve override not found: {curve_override}")
        adopted = {"rule": f"OVERRIDE:{curve_override}", "version": dict(vrow),
                   "payload": json.loads(vrow["payload_json"])}
    else:
        adopted = config_mod.resolve_adopted_curve(conn, course)
    version = adopted["version"]
    evaluation = evaluate_curve(adopted["payload"], int(course["red_line_bp"]), run_at)

    case = None
    original_alert_id = None
    if case_id:
        case = conn.execute("SELECT * FROM redline_cases WHERE case_id=?", (case_id,)).fetchone()
        if case is None:
            raise CaseError(f"unknown case: {case_id}")
        original_alert_id = case["original_alert_id"]
    else:
        case = latest_case_for_course(conn, course_code)
        if case:
            original_alert_id = case["original_alert_id"]

    book_fp = publisher.book_fingerprint(conn, course["series_code"])
    evidence_fp = publisher.evidence_fingerprint(conn)
    report = {
        "run_id": run_id,
        "run_at": norm_dt(run_at),
        "scenario": scenario,
        "course": {
            "code": course["code"], "title": course["title"],
            "office_code": course["office_code"],
            "lecture_year": int(course["lecture_year"]),
            "lecture_edition": course["lecture_edition"],
            "red_line_bp": int(course["red_line_bp"]),
            "adoption_rule": course["curve_adoption"],
            "report_lock_version": course["report_lock_version"],
            "recalibration_policy": course["recalibration_policy"],
        },
        "adopted_curve": {
            "version_code": version["version_code"], "kind": version["kind"],
            "published_at": version["published_at"], "as_of": version["as_of"],
            "caliber": version["caliber"], "bulletin_no": version["bulletin_no"],
            "parent_version": version["parent_version"], "digest": version["digest"],
        },
        "threshold_bp": int(course["red_line_bp"]),
        "original_alert_id": original_alert_id,
        "case_id": case["case_id"] if case else case_id,
        "book_fingerprint": book_fp,
        "evidence_fingerprint": evidence_fp,
        "evaluation": evaluation,
        "recommended_action": evaluation["action_recommendation"],
        "digest_verified": publisher.verify_digest(conn, version["version_code"]),
    }
    conn.execute(
        """INSERT INTO processing_runs(run_id, run_at, scenario, course_code, book_fingerprint,
               evidence_fingerprint, adoption_rule, adopted_curve, curve_digest, threshold_bp,
               original_alert_id, case_id, action, report_json, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (run_id, norm_dt(run_at), scenario, course_code, book_fp, evidence_fp,
         adopted["rule"], version["version_code"], version["digest"],
         int(course["red_line_bp"]), original_alert_id,
         report["case_id"], action, publisher.canonical_json(report), now_iso()),
    )
    if case:
        _event(conn, case["case_id"], run_at, "run_processed", "校验席引擎", run_id=run_id,
               curve_version=version["version_code"], alert_id=original_alert_id,
               detail={"scenario": scenario, "findings": evaluation["findings"],
                       "boundaries": evaluation["boundaries"], "action": action})
    conn.commit()
    return report


def set_run_action(conn: sqlite3.Connection, run_id: str, action: str) -> None:
    conn.execute("UPDATE processing_runs SET action=? WHERE run_id=?", (action, run_id))
    conn.commit()


# ---------------------------------------------------------------------------
# The three genuine seat actions
# ---------------------------------------------------------------------------

def _load_case_and_alert(conn, case_id: str) -> tuple[sqlite3.Row, sqlite3.Row]:
    case = conn.execute("SELECT * FROM redline_cases WHERE case_id=?", (case_id,)).fetchone()
    if case is None:
        raise CaseError(f"unknown case: {case_id}")
    alert = conn.execute("SELECT * FROM redline_alerts WHERE alert_id=?",
                         (case["original_alert_id"],)).fetchone()
    if alert is None:
        raise CaseError(f"original alert missing for case {case_id}")
    return case, alert


def withdraw_warning(
    conn: sqlite3.Connection,
    *,
    case_id: str,
    withdrawal_no: str,
    run_id: str,
    evidence_version: str,
    reason: str,
    actor: str = "校验席-林岚",
    withdrawn_at: str,
) -> dict:
    """Genuinely withdraw the original warning after new sourced cash clears it."""
    case, alert = _load_case_and_alert(conn, case_id)
    if case["status"] == "closed":
        raise CaseError(f"case {case_id} already closed; historical ticket is immutable")
    if alert["status"] != "active":
        raise CaseError(f"alert {alert['alert_id']} is {alert['status']}; cannot withdraw again")
    ts = norm_dt(withdrawn_at)
    conn.execute(
        "UPDATE redline_alerts SET status='withdrawn', withdrawn_at=?, withdrawal_ref=? WHERE alert_id=?",
        (ts, withdrawal_no, alert["alert_id"]),
    )
    conn.execute(
        """INSERT INTO warning_withdrawals(withdrawal_no, alert_id, case_id, run_id,
               evidence_version, reason, actor, withdrawn_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (withdrawal_no, alert["alert_id"], case_id, run_id, evidence_version, reason, actor, ts),
    )
    conn.execute(
        """UPDATE redline_cases SET status='closed', close_action='warning_withdrawn',
               closed_at=?, resolution_json=? WHERE case_id=?""",
        (ts, publisher.canonical_json({
            "withdrawal_no": withdrawal_no, "run_id": run_id,
            "evidence_version": evidence_version, "reason": reason, "actor": actor}),
         case_id),
    )
    # Resolve the matured cash-gap boundaries; cessation/forward boundaries
    # are routed to the new-period verified line and stay as audit records.
    for b in conn.execute("SELECT * FROM case_boundaries WHERE case_id=?", (case_id,)).fetchall():
        if "known_non_interest" not in b["boundary_code"] and "forward_curve" not in b["boundary_code"]:
            conn.execute("UPDATE case_boundaries SET status='resolved', resolved_at=? WHERE id=?",
                         (ts, int(b["id"])))
    _event(conn, case_id, ts, "warning_withdrawn", actor, run_id=run_id,
           curve_version=evidence_version, alert_id=alert["alert_id"],
           detail={"withdrawal_no": withdrawal_no, "reason": reason})
    _event(conn, case_id, ts, "case_closed", actor, run_id=run_id,
           curve_version=evidence_version, alert_id=alert["alert_id"],
           detail={"close_action": "warning_withdrawn"})
    set_run_action(conn, run_id, "withdraw_warning")
    conn.commit()
    return {"case_id": case_id, "alert_id": alert["alert_id"],
            "withdrawal_no": withdrawal_no, "status": "closed"}


def close_case(
    conn: sqlite3.Connection,
    *,
    case_id: str,
    close_ref: str,
    run_id: str,
    curve_version: str,
    resolution: str,
    actor: str = "校验席-林岚",
    closed_at: str,
) -> dict:
    """Close a case after the matter is cleared via evidence and/or the approved version."""
    case, alert = _load_case_and_alert(conn, case_id)
    if case["status"] == "closed":
        raise CaseError(f"case {case_id} already closed")
    ts = norm_dt(closed_at)
    if alert["status"] == "active":
        conn.execute(
            "UPDATE redline_alerts SET status='withdrawn', withdrawn_at=?, withdrawal_ref=? WHERE alert_id=?",
            (ts, close_ref, alert["alert_id"]),
        )
    conn.execute(
        """UPDATE redline_cases SET status='closed', close_action='case_closed',
               closed_at=?, resolution_json=? WHERE case_id=?""",
        (ts, publisher.canonical_json({"close_ref": close_ref, "run_id": run_id,
                                        "curve_version": curve_version,
                                        "resolution": resolution, "actor": actor}), case_id),
    )
    _event(conn, case_id, ts, "case_closed", actor, run_id=run_id,
           curve_version=curve_version, alert_id=alert["alert_id"],
           detail={"close_ref": close_ref, "resolution": resolution})
    # Closing under the approved version/evidence clears the open review
    # boundaries attached to the case (their disposition is in the resolution).
    conn.execute(
        "UPDATE case_boundaries SET status='resolved', resolved_at=? "
        "WHERE case_id=? AND status='open'", (ts, case_id))
    set_run_action(conn, run_id, "close_case")
    conn.commit()
    return {"case_id": case_id, "alert_id": alert["alert_id"], "close_ref": close_ref,
            "status": "closed"}


def route_structural_boundaries(
    conn: sqlite3.Connection, *, case_id: str, routed_at: str,
    target_version: str, actor: str = "校验席-林岚", run_id: Optional[str] = None,
) -> int:
    """Route known non-interest / forward-curve boundaries to the next-period
    verified line (Plan B handoff).  The case may already be closed; the routing
    is appended to the immutable event ledger."""
    ts = norm_dt(routed_at)
    rows = conn.execute(
        "SELECT id, boundary_code FROM case_boundaries WHERE case_id=? AND status='open'",
        (case_id,)).fetchall()
    moved = 0
    for r in rows:
        if "known_non_interest" in r["boundary_code"] or "forward_curve" in r["boundary_code"]:
            conn.execute(
                "UPDATE case_boundaries SET status='routed_next_period', resolved_at=? WHERE id=?",
                (ts, int(r["id"])))
            moved += 1
    if moved:
        _event(conn, case_id, ts, "boundaries_routed", actor, run_id=run_id,
               curve_version=target_version,
               detail={"routed": moved, "target_version": target_version,
                       "note": "停息/远期曲线边界随方案B路由到下一时段获批核验线"})
    conn.commit()
    return moved


def keep_pending(
    conn: sqlite3.Connection,
    *,
    case_id: str,
    boundary_code: str,
    boundary_description: str,
    run_id: str,
    curve_version: str,
    actor: str = "校验席-林岚",
    decided_at: str,
    evidence_ref: Optional[str] = None,
) -> dict:
    """Keep a case under review with an explicit pending boundary; alarm stays live."""
    case, alert = _load_case_and_alert(conn, case_id)
    if case["status"] == "closed":
        raise CaseError(f"case {case_id} already closed; cannot keep it pending")
    ts = norm_dt(decided_at)
    add_boundary(conn, case_id, boundary_code, boundary_description, ts,
                 evidence_ref=evidence_ref, status="open")
    conn.execute(
        "UPDATE redline_cases SET status='pending_review' WHERE case_id=?", (case_id,))
    _event(conn, case_id, ts, "kept_pending", actor, run_id=run_id,
           curve_version=curve_version, alert_id=alert["alert_id"],
           detail={"boundary_code": boundary_code, "boundary_description": boundary_description,
                   "alert_remains": alert["status"]})
    set_run_action(conn, run_id, "keep_pending")
    conn.commit()
    return {"case_id": case_id, "alert_id": alert["alert_id"], "status": "pending_review",
            "boundary": boundary_code, "alert_status": alert["status"]}


# ---------------------------------------------------------------------------
# Read models for reports / CLI
# ---------------------------------------------------------------------------

def case_ledger(conn: sqlite3.Connection, case_id: str) -> dict:
    case = conn.execute("SELECT * FROM redline_cases WHERE case_id=?", (case_id,)).fetchone()
    if case is None:
        raise CaseError(f"unknown case: {case_id}")
    alert = conn.execute("SELECT * FROM redline_alerts WHERE alert_id=?",
                         (case["original_alert_id"],)).fetchone()
    events = [dict(r) for r in conn.execute(
        "SELECT event_at,event_type,actor,run_id,curve_version,alert_id,detail_json "
        "FROM case_events WHERE case_id=? ORDER BY event_at, id", (case_id,))]
    boundaries = [dict(r) for r in conn.execute(
        "SELECT boundary_code,description,evidence_ref,status,created_at,resolved_at "
        "FROM case_boundaries WHERE case_id=? ORDER BY id", (case_id,))]
    withdrawals = [dict(r) for r in conn.execute(
        "SELECT * FROM warning_withdrawals WHERE case_id=? ORDER BY withdrawn_at", (case_id,))]
    return {"case": dict(case), "original_alert": dict(alert), "events": events,
            "boundaries": boundaries, "withdrawals": withdrawals}
