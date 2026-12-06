"""Behavioural tests for the benchmark publisher / red-line validation seat."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from treasury import bonds
from treasury.db import connect

from benchmark import cases, config as cfg, publisher, world
from benchmark.schema import init_benchmark_schema


class PublisherIntervalTests(unittest.TestCase):
    def setUp(self):
        self.conn = world.open_world(":memory:")
        world.build_treasury_book(self.conn)
        world.seed_offices_and_courses(self.conn, include_historical=False)
        world.phase_preissued_v0(self.conn)
        world.phase_first_batches_v1(self.conn)

    def test_v1_reads_real_sequence_and_splits_three_buckets(self):
        v1 = {p["period_start"]: p for p in
              publisher.load_version(self.conn, world.V1)["periods"]}
        p1, p2 = v1["2026-01-01"], v1["2026-07-01"]
        # P1: A-1/A-3 coupons paid via the two batch receipts; A-2/A-4 due.
        self.assertEqual(p1["cash_cents"], 496)
        self.assertEqual(p1["receivable_cents"], 496)
        self.assertEqual(p1["non_interest_cents"], 0)
        self.assertEqual((p1["low_bp"], p1["high_bp"]), (250, 500))
        # P2: the two redeemed serials' coupons are dead; the other two live.
        self.assertEqual(p2["cash_cents"], 0)
        self.assertEqual(p2["receivable_cents"], 404)
        self.assertEqual(p2["non_interest_cents"], 404)
        self.assertEqual((p2["low_bp"], p2["high_bp"]), (0, 200))

    def test_buckets_partition_every_registered_coupon(self):
        for code, expected_p1, expected_p2 in ((world.V0, 992, 808), (world.V1, 992, 808)):
            rows = self.conn.execute(
                "SELECT period_start, bucket, SUM(amount_cents) AS n FROM curve_components "
                "WHERE version_code=? GROUP BY period_start, bucket", (code,)).fetchall()
            totals = {}
            for r in rows:
                totals.setdefault(r["period_start"], 0)
                totals[r["period_start"]] += int(r["n"])
            self.assertEqual(totals["2026-01-01"], expected_p1)
            self.assertEqual(totals["2026-07-01"], expected_p2)

    def test_each_component_carries_sources(self):
        row = self.conn.execute(
            "SELECT sources_json FROM curve_components WHERE version_code=? AND serial='A-1' "
            "AND period_start='2026-01-01'", (world.V1,)).fetchone()
        src = json.loads(row["sources_json"])
        self.assertEqual(src["announcement"]["label"], "CALL-2026-01")
        self.assertTrue(any(ref["label"] == "RC-1" for ref in src["cash_refs"]))
        self.assertTrue(any(v["voucher_no"] == "CV-RC1" for v in src["vouchers"]))

    def test_digest_covers_payload_and_detects_tampering(self):
        self.assertTrue(publisher.verify_digest(self.conn, world.V1))
        self.conn.execute(
            "UPDATE curve_versions SET payload_json = ? WHERE version_code=?",
            (publisher.canonical_json({"tampered": True}), world.V1))
        self.conn.commit()
        self.assertFalse(publisher.verify_digest(self.conn, world.V1))

    def test_coupon_only_receipt_extension(self):
        conn = world.open_world(":memory:")
        world.build_treasury_book(conn)
        res = bonds.apply_coupon_receipt(
            conn, "CP-TEST", world.SERIES, 2 * world.P1_COUPON, world.T_RC3,
            lines=[{"serial": "A-2", "period_start": "2026-01-01", "amount_cents": world.P1_COUPON},
                   {"serial": "A-4", "period_start": "2026-01-01", "amount_cents": world.P1_COUPON}])
        self.assertEqual(len(res["allocated"]), 2)
        for serial in ("A-2", "A-4"):
            c = conn.execute(
                "SELECT c.status, c.paid_cents FROM coupons c JOIN bonds b ON b.id=c.bond_id "
                "WHERE b.serial=? AND substr(c.period_start,1,10)='2026-01-01'", (serial,)).fetchone()
            self.assertEqual(c["status"], "paid")
            self.assertEqual(int(c["paid_cents"]), world.P1_COUPON)
        # The redeemed-neighbours are untouched by a coupon-only receipt.
        a1 = conn.execute(
            "SELECT status FROM bonds WHERE serial='A-1'").fetchone()
        self.assertEqual(a1["status"], "outstanding")
        with self.assertRaises(bonds.TreasuryError):
            bonds.apply_coupon_receipt(
                conn, "CP-BAD", world.SERIES, 100, world.T_RC3,
                lines=[{"serial": "A-2", "period_start": "2026-01-01", "amount_cents": 50}])


class LifecycleTests(unittest.TestCase):
    def test_mainline_withdraws_warning_after_followup_cash(self):
        main = world.build_main_world(":memory:")
        conn = main["conn"]
        led = cases.case_ledger(conn, "CASE-RED-2026-001")
        self.assertEqual(led["case"]["status"], "closed")
        self.assertEqual(led["case"]["close_action"], "warning_withdrawn")
        self.assertEqual(led["original_alert"]["status"], "withdrawn")
        self.assertEqual(led["original_alert"]["curve_version"], world.V1)  # snapshot immutable
        self.assertEqual(led["original_alert"]["threshold_bp"], world.LINE_OLD)
        self.assertEqual(len(led["withdrawals"]), 1)
        # The P2 cessation/forward boundaries are routed to the V3 next-period line.
        self.assertEqual(main["boundaries_routed"], 2)
        statuses = {b["boundary_code"]: b["status"] for b in led["boundaries"]}
        self.assertTrue(all(s == "routed_next_period" for s in statuses.values()))
        self.assertTrue(any(e["event_type"] == "boundaries_routed" for e in led["events"]))
        # Withdrawal is one-shot.
        with self.assertRaises(cases.CaseError):
            cases.withdraw_warning(
                conn, case_id="CASE-RED-2026-001", withdrawal_no="WDR-DUP",
                run_id="RUN-MAIN-02", evidence_version=world.V2, reason="dup",
                withdrawn_at=world.T_HEAD)

    def test_historical_closed_case_is_not_reopened(self):
        main = world.build_main_world(":memory:")
        conn = main["conn"]
        before = conn.execute(
            "SELECT status FROM redline_cases WHERE case_id='CASE-RED-2025-007'").fetchone()["status"]
        cases.process_course(conn, run_id="RUN-X", run_at=world.T_HEAD,
                             scenario="later", course_code=world.COURSE_A)
        after = conn.execute(
            "SELECT status FROM redline_cases WHERE case_id='CASE-RED-2025-007'").fetchone()["status"]
        self.assertEqual((before, after), ("closed", "closed"))

    def test_exp1_voucher_swap_keeps_case_pending_and_alert_live(self):
        e1 = world.build_experiment_world(":memory:", "voucher")
        conn = e1["conn"]
        self.assertEqual(e1["action"]["status"], "pending_review")
        self.assertEqual(e1["action"]["alert_status"], "active")
        led = cases.case_ledger(conn, "CASE-EXP1-001")
        self.assertEqual(led["case"]["status"], "pending_review")
        self.assertTrue(any(b["boundary_code"] == "BND-EXP1-A4-VOUCHER-EVIDENCE"
                            and b["status"] == "open" for b in led["boundaries"]))
        # The replaced voucher chain is preserved.
        old = conn.execute("SELECT status FROM cash_vouchers WHERE voucher_no='CV-CP0710'").fetchone()
        new = conn.execute("SELECT replaces_voucher_no, status FROM cash_vouchers "
                           "WHERE voucher_no='CV-CP0710-R1'").fetchone()
        self.assertEqual(old["status"], "superseded")
        self.assertEqual((new["replaces_voucher_no"], new["status"]), ("CV-CP0710", "active"))

    def test_exp2_version_only_switch_closes_case(self):
        e2 = world.build_experiment_world(":memory:", "version")
        conn = e2["conn"]
        self.assertEqual(e2["head_run"]["adopted_curve"]["version_code"], world.V3)
        self.assertEqual(e2["head_run"]["course"]["adoption_rule"], "OFFICE_VERIFIED")
        self.assertEqual(e2["head_run"]["evaluation"]["findings"], [])
        self.assertEqual(e2["action"]["status"], "closed")
        # No voucher changed in this replay.
        self.assertEqual(
            conn.execute("SELECT COUNT(*) n FROM cash_vouchers WHERE status='superseded'").fetchone()["n"], 0)

    def test_cross_experiment_book_sequence_fingerprint_is_fixed(self):
        e1 = world.build_experiment_world(":memory:", "voucher")
        e2 = world.build_experiment_world(":memory:", "version")
        self.assertEqual(e1["head_run"]["book_fingerprint"], e2["head_run"]["book_fingerprint"])
        self.assertNotEqual(e1["head_run"]["evidence_fingerprint"],
                            e2["head_run"]["evidence_fingerprint"])


class ConfigResolutionTests(unittest.TestCase):
    def test_adoption_rules_resolve_per_course_config(self):
        conn = world.open_world(":memory:")
        world.build_treasury_book(conn)
        world.seed_offices_and_courses(conn)
        world.phase_preissued_v0(conn)
        world.phase_first_batches_v1(conn)
        world.phase_new_sequence_rc3_v2(conn)

        course_a = cfg.get_course(conn, world.COURSE_A)  # LATEST -> V2 (V3 not published yet)
        resolved = cfg.resolve_adopted_curve(conn, course_a)
        self.assertEqual(resolved["version"]["version_code"], world.V2)

        cfg.set_curve_adoption(conn, world.COURSE_A, f"PIN:{world.V0}", world.T_DECIDE)
        resolved = cfg.resolve_adopted_curve(conn, cfg.get_course(conn, world.COURSE_A))
        self.assertEqual(resolved["version"]["version_code"], world.V0)

        world.phase_verified_v3(conn)
        cfg.approve_verify_version(conn, world.OFFICE_1, world.V3, world.T_DECIDE)
        cfg.set_curve_adoption(conn, world.COURSE_A, "OFFICE_VERIFIED", world.T_DECIDE)
        resolved = cfg.resolve_adopted_curve(conn, cfg.get_course(conn, world.COURSE_A))
        self.assertEqual(resolved["version"]["version_code"], world.V3)

    def test_office_without_approval_raises(self):
        conn = world.open_world(":memory:")
        world.build_treasury_book(conn)
        world.seed_offices_and_courses(conn)
        course_b = cfg.get_course(conn, world.COURSE_B)  # OFFICE_VERIFIED, no approval yet
        with self.assertRaises(cfg.ConfigError):
            cfg.resolve_adopted_curve(conn, course_b)

    def test_threshold_changes_are_history_and_run_snapshots(self):
        main = world.build_main_world(":memory:")
        conn = main["conn"]
        cfg.change_threshold(conn, world.COURSE_A, 300, "2026-07-11T09:00:00",
                            reason="校验席演练调整")
        # The original alert ticket and the 07-03 run keep the 390 snapshot.
        alert = conn.execute("SELECT threshold_bp FROM redline_alerts WHERE alert_id=?",
                            ("ALM-RED-20260703-A1",)).fetchone()
        run = conn.execute("SELECT threshold_bp FROM processing_runs WHERE run_id='RUN-MAIN-01'").fetchone()
        self.assertEqual(alert["threshold_bp"], world.LINE_OLD)
        self.assertEqual(run["threshold_bp"], world.LINE_OLD)
        self.assertEqual(cfg.get_course(conn, world.COURSE_A)["red_line_bp"], 300)
        hist = conn.execute("SELECT COUNT(*) n FROM threshold_history WHERE course_code=?",
                            (world.COURSE_A,)).fetchone()["n"]
        self.assertEqual(hist, 2)  # course creation + this threshold change


class ArtifactTests(unittest.TestCase):
    def test_collect_result_writes_reopenable_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            from benchmark.exercise import collect_result, MAIN_DB, EXP1_DB, EXP2_DB, RESULT_JSON, REPORT_MD
            result = collect_result(Path(td))
            for name in (MAIN_DB, EXP1_DB, EXP2_DB, RESULT_JSON, REPORT_MD):
                self.assertTrue((Path(td) / name).exists(), name)
            payload = json.loads((Path(td) / RESULT_JSON).read_text(encoding="utf-8"))
            self.assertTrue(payload["cross_checks"]["all_digests_verified"])
            report = (Path(td) / REPORT_MD).read_text(encoding="utf-8")
            for needle in ("ALM-RED-20260703-A1", "WDR-20260710-A1", "CV-CP0710-R1",
                           "BUL-2026-07-STOP", "B_dual_version", "375bp", "401bp"):
                self.assertIn(needle, report)
            # The file ledger reopens and still has the expected rows.
            conn = connect(str(Path(td) / MAIN_DB))
            init_benchmark_schema(conn)
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM processing_runs").fetchone()["n"], 3)
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM redline_cases").fetchone()["n"], 2)
            conn.close()


if __name__ == "__main__":
    unittest.main()
