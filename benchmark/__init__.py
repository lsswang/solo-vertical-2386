"""Benchmark curve publisher + red-line validation seat for the course exercise.

The package extends the treasury bond book with the layer the brief asks for:

* ``benchmark.schema``  — course/offices, lecture editions, thresholds,
  confirmed-receipt vouchers (确收券), bulletins, immutable curve versions,
  red-line alerts/cases and the append-only processing ledger.
* ``benchmark.publisher`` — reads the *real* bond sequence (registration,
  effective call announcements, booked cash and confirmed vouchers) and publishes
  sourced yield intervals that split every expected coupon into
  ``cash`` / ``receivable`` / ``non_interest`` components.
* ``benchmark.config``  — course configuration resolution (which curve a run
  adopts) and confirmed-voucher replacement.
* ``benchmark.cases``   — threshold evaluation, original-alert lookup and the
  three genuine seat actions: withdraw warning, close case, keep pending.
* ``benchmark.world``   — the in-problem synthetic data and phased timelines.
* ``benchmark.exercise`` — the one-command main ledger plus the two prescribed
  processing runs (voucher swap; version-only switch) and the written report.

All money is integer cents; all curve values are derived by reading the
database — no red-line status is ever hand-filled.
"""

__all__ = ["schema", "publisher", "config", "cases", "world", "exercise"]
