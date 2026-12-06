"""Benchmark publisher: read the real bond sequence and publish sourced intervals.

The publisher never receives a hand-filled red-line state.  For every coupon
period of a series it walks the treasury book:

* **registration**  — ``series`` / ``coupon_periods`` / ``coupons`` (the fixed
  date sequence the course registered);
* **effective announcement** — ``announcements`` + ``announcement_bonds``
  (which named serials are called, and the redemption date);
* **cash actually received** — ``redemption_receipts``/``redemption_allocations``
  and ``coupon_receipts``/``coupon_receipt_allocations`` plus the benchmark
  ``cash_vouchers`` 确收券 that evidence each cash component.

Each expected coupon is partitioned into exactly one bucket:

* ``cash``          — booked paid cash that is also covered by an active 确收券;
* ``receivable``    — contractual amount not yet countable cash (unpaid due /
                      future scheduled, or booked but awaiting voucher evidence);
* ``non_interest``  — coupons cancelled because their serial was truly redeemed
                      (the known early-cessation segment).

Period yields are integer basis points from integer cents (no float drift).
A published version is immutable: its payload is canonical-JSON digest stamped.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Optional

from treasury.bonds import _round_half_up
from treasury.db import norm_dt, parse_dt

CALIBER_GROSS = "gross_registered_face"
CALIBER_LIVE = "live_pool"

BUCKET_CASH = "cash"
BUCKET_RECEIVABLE = "receivable"
BUCKET_NON_INTEREST = "non_interest"


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_of(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()[:16]


def _yield_bp(amount_cents: int, face_base_cents: int, days: int) -> int:
    """Annualised coupon yield in whole bp, half-up rounded (money is cents)."""
    if face_base_cents <= 0 or days <= 0:
        return 0
    return _round_half_up(int(amount_cents) * 365 * 10000, int(face_base_cents) * int(days))


# ---------------------------------------------------------------------------
# Fingerprints — prove which read sequence a run actually used
# ---------------------------------------------------------------------------

def book_fingerprint(conn: sqlite3.Connection, series_code: str) -> str:
    """Fingerprint of the treasury sequence itself (registration + cash book)."""
    series = conn.execute("SELECT * FROM series WHERE code = ?", (series_code,)).fetchone()
    if series is None:
        raise ValueError(f"unknown series: {series_code}")
    sid = int(series["id"])
    payload: dict[str, Any] = {
        "series": {k: series[k] for k in ("code", "face_cents", "coupon_rate_bp",
                                          "post_call_rate_bp", "coupon_paid_through",
                                          "maturity_date")},
        "periods": [dict(r) for r in conn.execute(
            "SELECT start_date,end_date,pay_date FROM coupon_periods WHERE series_id=? ORDER BY start_date",
            (sid,))],
        "bonds": [dict(r) for r in conn.execute(
            "SELECT serial,status,called_at,redeemed_at FROM bonds WHERE series_id=? ORDER BY serial",
            (sid,))],
        "coupons": [dict(r) for r in conn.execute(
            """SELECT b.serial AS serial, c.period_start, c.period_end, c.pay_date,
                      c.amount_cents, c.paid_cents, c.status
               FROM coupons c JOIN bonds b ON b.id=c.bond_id
               WHERE b.series_id=? ORDER BY b.serial, c.period_start""", (sid,))],
        "redemption_receipts": [dict(r) for r in conn.execute(
            """SELECT r.label, r.amount_cents, r.received_at, b.serial AS serial,
                      al.principal_cents, al.coupon_cents
               FROM redemption_receipts r
               JOIN announcements an ON an.id=r.announcement_id
               JOIN series s ON s.id=an.series_id
               JOIN redemption_allocations al ON al.receipt_id=r.id
               JOIN bonds b ON b.id=al.bond_id
               WHERE s.code=? ORDER BY r.label, b.serial""", (series_code,))],
        "coupon_receipts": [dict(r) for r in conn.execute(
            """SELECT cr.label, cr.amount_cents, cr.received_at, b.serial AS serial,
                      c.period_start AS period_start, cra.amount_cents AS line_cents
               FROM coupon_receipts cr
               JOIN coupon_receipt_allocations cra ON cra.receipt_id=cr.id
               JOIN bonds b ON b.id=cra.bond_id
               JOIN coupons c ON c.id=cra.coupon_id
               WHERE cr.series_id=? ORDER BY cr.label, b.serial""", (sid,))],
    }
    return digest_of(payload)


def evidence_fingerprint(conn: sqlite3.Connection) -> str:
    """Fingerprint of the confirmed-voucher layer (确收券 and replacements)."""
    payload = {
        "vouchers": [dict(r) for r in conn.execute(
            """SELECT voucher_no, receipt_kind, source_label, series_code, confirmed_at,
                      total_cents, status, replaces_voucher_no
               FROM cash_vouchers ORDER BY voucher_no""")],
        "lines": [dict(r) for r in conn.execute(
            """SELECT voucher_no, serial, period_start, flow_kind, amount_cents
               FROM cash_voucher_lines ORDER BY voucher_no, serial, period_start, flow_kind""")],
    }
    return digest_of(payload)


# ---------------------------------------------------------------------------
# Sourced interval construction
# ---------------------------------------------------------------------------

def _voucher_evidence(conn: sqlite3.Connection) -> dict[tuple[str, str], list[dict]]:
    """Active coupon-voucher lines keyed by (serial, period_start date)."""
    rows = conn.execute(
        """SELECT l.serial, substr(l.period_start,1,10) AS pstart, l.amount_cents,
                  l.voucher_no, v.confirmed_at, v.confirmed_by
           FROM cash_voucher_lines l
           JOIN cash_vouchers v ON v.voucher_no = l.voucher_no
           WHERE l.flow_kind = 'coupon' AND v.status = 'active'
           ORDER BY l.voucher_no"""
    ).fetchall()
    out: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        out.setdefault((r["serial"], r["pstart"]), []).append(dict(r))
    return out


def _announcement_ref(conn: sqlite3.Connection, bond_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        """SELECT a.label, a.registration_cutoff, a.redemption_date
           FROM announcement_bonds ab
           JOIN announcements a ON a.id = ab.announcement_id
           WHERE ab.bond_id = ? ORDER BY a.id DESC LIMIT 1""",
        (bond_id,),
    ).fetchone()


def _cash_source_refs(conn: sqlite3.Connection, bond_id: int, coupon_id: int) -> list[dict]:
    refs: list[dict] = []
    for r in conn.execute(
        """SELECT rr.label AS receipt_label, rr.received_at, ra.coupon_cents
           FROM redemption_allocations ra
           JOIN redemption_receipts rr ON rr.id = ra.receipt_id
           WHERE ra.bond_id = ? AND ra.coupon_cents > 0""",
        (bond_id,),
    ).fetchall():
        refs.append({"source": "redemption_receipt", "label": r["receipt_label"],
                     "received_at": r["received_at"], "coupon_cents": int(r["coupon_cents"])})
    for r in conn.execute(
        """SELECT cr.label AS receipt_label, cr.received_at, cra.amount_cents
           FROM coupon_receipt_allocations cra
           JOIN coupon_receipts cr ON cr.id = cra.receipt_id
           WHERE cra.coupon_id = ?""",
        (coupon_id,),
    ).fetchall():
        refs.append({"source": "coupon_receipt", "label": r["receipt_label"],
                     "received_at": r["received_at"], "amount_cents": int(r["amount_cents"])})
    return refs


def build_intervals(
    conn: sqlite3.Connection,
    series_code: str,
    as_of: str,
    caliber: str = CALIBER_GROSS,
) -> dict:
    """Read the book and return the sourced two-period interval structure."""
    series = conn.execute("SELECT * FROM series WHERE code = ?", (series_code,)).fetchone()
    if series is None:
        raise ValueError(f"unknown series: {series_code}")
    sid = int(series["id"])
    as_of_dt = parse_dt(as_of)
    vouchers = _voucher_evidence(conn)
    bonds = conn.execute("SELECT * FROM bonds WHERE series_id = ? ORDER BY serial", (sid,)).fetchall()
    periods = conn.execute(
        "SELECT * FROM coupon_periods WHERE series_id = ? ORDER BY start_date", (sid,)
    ).fetchall()

    out_periods: list[dict] = []
    for p in periods:
        p_start_raw = p["start_date"]
        p_end_raw = p["end_date"]
        pay_raw = p["pay_date"]
        pstart_date = p_start_raw[:10]
        days = (parse_dt(p_end_raw) - parse_dt(p_start_raw)).days

        components: list[dict] = []
        cash_total = receivable_total = non_interest_total = 0
        face_base = 0
        for b in bonds:
            coupon = conn.execute(
                "SELECT * FROM coupons WHERE bond_id = ? AND substr(period_start,1,10) = ?",
                (int(b["id"]), pstart_date),
            ).fetchone()
            amount = int(coupon["amount_cents"]) if coupon else 0
            ann = _announcement_ref(conn, int(b["id"]))
            base_sources = {
                "series": series_code,
                "bond_id": int(b["id"]),
                "serial": b["serial"],
                "coupon_id": int(coupon["id"]) if coupon else None,
                "period_start": pstart_date,
                "registration": {
                    "series_code": series_code,
                    "coupon_period_id": int(p["id"]),
                    "rate_bp": int(series["post_call_rate_bp"])
                    if parse_dt(p_start_raw) >= parse_dt(series["coupon_paid_through"])
                    else int(series["coupon_rate_bp"]),
                    "day_count": days,
                },
                "announcement": dict(ann) if ann else None,
                "bond_status": b["status"],
                "redeemed_at": b["redeemed_at"],
            }

            if coupon is not None and coupon["status"] == "cancelled":
                bucket = BUCKET_NON_INTEREST
                subkind = "cancelled_cessation"
                comp_amount = amount
                sources = dict(base_sources)
                sources["cash_refs"] = _cash_source_refs(conn, int(b["id"]), int(coupon["id"]))
                components.append({
                    "serial": b["serial"], "bucket": bucket, "subkind": subkind,
                    "amount_cents": comp_amount, "sources": sources,
                })
                non_interest_total += comp_amount
                # live_pool denominator excludes the dead segment's face.
                if caliber == CALIBER_GROSS:
                    face_base += int(series["face_cents"])
                continue

            paid = int(coupon["paid_cents"]) if coupon else 0
            evidences = vouchers.get((b["serial"], pstart_date), [])
            evidenced = sum(int(e["amount_cents"]) for e in evidences)
            cash_amount = min(paid, evidenced)
            receivable_amount = amount - cash_amount
            cash_refs = _cash_source_refs(conn, int(b["id"]), int(coupon["id"])) if coupon else []
            voucher_refs = [
                {"voucher_no": e["voucher_no"], "confirmed_at": e["confirmed_at"],
                 "confirmed_by": e["confirmed_by"], "amount_cents": e["amount_cents"]}
                for e in evidences
            ]

            if cash_amount > 0:
                components.append({
                    "serial": b["serial"], "bucket": BUCKET_CASH,
                    "subkind": "paid_vouchered", "amount_cents": cash_amount,
                    "sources": {**base_sources, "cash_refs": cash_refs,
                                "vouchers": voucher_refs,
                                "book_paid_cents": paid, "vouchered_cents": evidenced},
                })
                cash_total += cash_amount
                face_base += int(series["face_cents"])
            if receivable_amount > 0:
                if paid > cash_amount:
                    subkind = "evidence_pending"
                elif parse_dt(pay_raw) <= as_of_dt:
                    subkind = "due_unpaid"
                else:
                    subkind = "future_scheduled"
                components.append({
                    "serial": b["serial"], "bucket": BUCKET_RECEIVABLE,
                    "subkind": subkind, "amount_cents": receivable_amount,
                    "sources": {**base_sources, "cash_refs": cash_refs,
                                "vouchers": voucher_refs,
                                "book_paid_cents": paid, "vouchered_cents": evidenced,
                                "pay_date": pay_raw},
                })
                receivable_total += receivable_amount
                face_base += int(series["face_cents"])

        alive = cash_total + receivable_total
        point = {
            "period_start": pstart_date,
            "period_end": p_end_raw[:10],
            "pay_date": pay_raw[:10],
            "days": days,
            "face_base_cents": face_base,
            "cash_cents": cash_total,
            "receivable_cents": receivable_total,
            "non_interest_cents": non_interest_total,
            "alive_cents": alive,
            "low_bp": _yield_bp(cash_total, face_base, days),
            "high_bp": _yield_bp(alive, face_base, days),
            "components": components,
        }
        out_periods.append(point)

    return {
        "series_code": series_code,
        "as_of": norm_dt(as_of),
        "caliber": caliber,
        "face_cents_per_serial": int(series["face_cents"]),
        "periods": out_periods,
    }


# ---------------------------------------------------------------------------
# Versioned publication
# ---------------------------------------------------------------------------

def publish_curve(
    conn: sqlite3.Connection,
    version_code: str,
    *,
    kind: str,
    published_at: str,
    as_of: str,
    caliber: str = CALIBER_GROSS,
    bulletin_no: Optional[str] = None,
    parent_version: Optional[str] = None,
    note: Optional[str] = None,
    series_code: str = "SF26",
) -> dict:
    """Compute intervals from the live book and persist an immutable version."""
    payload = build_intervals(conn, series_code, as_of, caliber=caliber)
    digest = digest_of(payload)
    source_counts = {
        "bonds": conn.execute("SELECT COUNT(*) AS n FROM bonds WHERE series_id = "
                              "(SELECT id FROM series WHERE code=?)", (series_code,)).fetchone()["n"],
        "coupons": conn.execute(
            "SELECT COUNT(*) AS n FROM coupons c JOIN bonds b ON b.id=c.bond_id "
            "JOIN series s ON s.id=b.series_id WHERE s.code=?", (series_code,)).fetchone()["n"],
        "active_vouchers": conn.execute(
            "SELECT COUNT(*) AS n FROM cash_vouchers WHERE status='active'").fetchone()["n"],
        "redemption_receipts": conn.execute("SELECT COUNT(*) AS n FROM redemption_receipts").fetchone()["n"],
        "coupon_receipts": conn.execute("SELECT COUNT(*) AS n FROM coupon_receipts").fetchone()["n"],
    }
    conn.execute(
        """INSERT INTO curve_versions(version_code, series_code, kind, published_at, as_of,
               caliber, bulletin_no, parent_version, status, digest, payload_json,
               source_counts_json, note)
           VALUES (?,?,?,?,?,?,?,?, 'active', ?, ?, ?, ?)""",
        (version_code, series_code, kind, norm_dt(published_at), norm_dt(as_of),
         caliber, bulletin_no, parent_version, digest,
         canonical_json(payload), canonical_json(source_counts), note),
    )
    for p in payload["periods"]:
        conn.execute(
            """INSERT INTO curve_periods(version_code, period_start, period_end, pay_date,
                   days, face_base_cents, cash_cents, receivable_cents, non_interest_cents,
                   alive_cents, low_bp, high_bp)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (version_code, p["period_start"], p["period_end"], p["pay_date"], p["days"],
             p["face_base_cents"], p["cash_cents"], p["receivable_cents"],
             p["non_interest_cents"], p["alive_cents"], p["low_bp"], p["high_bp"]),
        )
        for c in p["components"]:
            conn.execute(
                """INSERT INTO curve_components(version_code, period_start, serial, bucket,
                       subkind, amount_cents, sources_json)
                   VALUES (?,?,?,?,?,?,?)""",
                (version_code, p["period_start"], c["serial"], c["bucket"], c["subkind"],
                 c["amount_cents"], canonical_json(c["sources"])),
            )
    # Versions are immutable published artifacts and all remain queryable at
    # once (the dual-version policy needs V0/V1/V2/V3 coexisting). Lineage is
    # carried by parent_version; status stays 'active' unless a seat retires one.
    conn.commit()
    return {"version_code": version_code, "digest": digest, "payload": payload,
            "source_counts": source_counts}


def load_version(conn: sqlite3.Connection, version_code: str) -> dict:
    row = conn.execute("SELECT * FROM curve_versions WHERE version_code=?",
                       (version_code,)).fetchone()
    if row is None:
        raise ValueError(f"unknown curve version: {version_code}")
    payload = json.loads(row["payload_json"])
    return {"row": dict(row), "payload": payload,
            "periods": [dict(r) for r in conn.execute(
                "SELECT * FROM curve_periods WHERE version_code=? ORDER BY period_start",
                (version_code,))]}


def list_versions(conn: sqlite3.Connection, series_code: Optional[str] = None) -> list[dict]:
    if series_code:
        rows = conn.execute(
            "SELECT version_code, kind, published_at, as_of, caliber, bulletin_no, "
            "parent_version, status, digest FROM curve_versions WHERE series_code=? "
            "ORDER BY published_at, rowid", (series_code,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT version_code, series_code, kind, published_at, as_of, caliber, "
            "bulletin_no, parent_version, status, digest FROM curve_versions "
            "ORDER BY published_at, rowid").fetchall()
    return [dict(r) for r in rows]


def verify_digest(conn: sqlite3.Connection, version_code: str) -> bool:
    """Recompute the payload digest from stored JSON (tamper check)."""
    row = conn.execute("SELECT payload_json, digest FROM curve_versions WHERE version_code=?",
                       (version_code,)).fetchone()
    if row is None:
        return False
    return digest_of(json.loads(row["payload_json"])) == row["digest"]
