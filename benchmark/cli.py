"""Command line for the benchmark red-line extension.

Examples::

    python3 -m benchmark.cli demo                 # rebuild out/ artifacts + report
    python3 -m benchmark.cli versions out/benchmark_main.sqlite
    python3 -m benchmark.cli cases out/benchmark_main.sqlite
    python3 -m benchmark.cli run out/run2_version_switch.sqlite RUN-EXP2-HEAD
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from treasury.db import connect, money

from . import cases, publisher
from .schema import init_benchmark_schema
from .exercise import collect_result


def _open(path: str):
    conn = connect(path)
    init_benchmark_schema(conn)
    return conn


def cmd_demo(args) -> int:
    result = collect_result(Path(args.out))
    print(f"exercise complete; report: {Path(args.out) / 'redline_exercise_report.md'}")
    print(f"main case: {result['main']['case_ledger']['case']['status']}/"
          f"{result['main']['case_ledger']['case']['close_action']}")
    print(f"exp1: {result['exp1_voucher_swap']['action']['status']} | "
          f"exp2: {result['exp2_version_switch']['action']['status']}")
    return 0


def cmd_versions(args) -> int:
    conn = _open(args.path)
    for v in publisher.list_versions(conn, args.series or None):
        print(f"{v['version_code']:<32} {v['kind']:<12} {v['caliber']:<24} "
              f"as_of={v['as_of'][:16]} digest={v['digest']} verified={publisher.verify_digest(conn, v['version_code'])}")
        for p in conn.execute(
                "SELECT period_start,cash_cents,receivable_cents,non_interest_cents,low_bp,high_bp "
                "FROM curve_periods WHERE version_code=? ORDER BY period_start", (v["version_code"],)):
            print(f"    {p['period_start']}: cash={money(p['cash_cents'])} recv={money(p['receivable_cents'])} "
                  f"non_interest={money(p['non_interest_cents'])} low={p['low_bp']}bp high={p['high_bp']}bp")
    return 0


def cmd_cases(args) -> int:
    conn = _open(args.path)
    rows = conn.execute(
        """SELECT c.case_id, c.course_code, c.lecture_year, c.lecture_edition, c.status,
                  c.close_action, c.original_alert_id, a.status AS alert_status, a.curve_version,
                  a.threshold_bp
           FROM redline_cases c JOIN redline_alerts a ON a.alert_id = c.original_alert_id
           ORDER BY c.opened_at""").fetchall()
    for r in rows:
        print(f"{r['case_id']}  course={r['course_code']}  notes={r['lecture_year']}/{r['lecture_edition']}  "
              f"case={r['status']}/{r['close_action'] or '-'}  alert={r['original_alert_id']}({r['alert_status']})  "
              f"curve={r['curve_version']} line={r['threshold_bp']}bp")
    return 0


def cmd_run(args) -> int:
    conn = _open(args.path)
    row = conn.execute("SELECT * FROM processing_runs WHERE run_id=?", (args.run_id,)).fetchone()
    if row is None:
        print(f"no run {args.run_id}", file=sys.stderr)
        return 2
    report = json.loads(row["report_json"])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="benchmark.cli", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("demo", help="run the full exercise and write out/ artifacts")
    s.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "out"))
    s.set_defaults(func=cmd_demo)

    s = sub.add_parser("versions", help="list published curve versions and interval points")
    s.add_argument("path")
    s.add_argument("--series", default="SF26")
    s.set_defaults(func=cmd_versions)

    s = sub.add_parser("cases", help="list red-line cases with their original alerts")
    s.add_argument("path")
    s.set_defaults(func=cmd_cases)

    s = sub.add_parser("run", help="show one processing run's full report")
    s.add_argument("path")
    s.add_argument("run_id")
    s.set_defaults(func=cmd_run)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
