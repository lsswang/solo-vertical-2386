"""One-command end-to-end exercise for the red-line / benchmark extension.

Runs the full synthetic story and writes auditable artifacts under ``out/``::

    python3 -m benchmark.exercise            # build + report
    python3 -m benchmark.exercise --out /tmp/redline_out

Artifacts
---------
* ``benchmark_main.sqlite``      — authoritative ledger (V0..V3, original alert,
                                   genuine warning withdrawal, Plan B decision,
                                   historical closed 2025 case).
* ``run1_voucher_swap.sqlite``   — prescribed processing run 1: replace exactly
                                   one confirmed voucher -> benchmark moves ->
                                   case kept pending.
* ``run2_version_switch.sqlite`` — prescribed processing run 2: fixed sequence,
                                   only the office-approved verified version
                                   adoption changes -> case closed.
* ``exercise_result.json``       — every run report, interval table and ledger.
* ``redline_exercise_report.md`` — human-readable sourced report.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

from treasury.db import money

from . import cases, publisher, world

OUT_DIR = Path(__file__).resolve().parents[1] / "out"

MAIN_DB = "benchmark_main.sqlite"
EXP1_DB = "run1_voucher_swap.sqlite"
EXP2_DB = "run2_version_switch.sqlite"
RESULT_JSON = "exercise_result.json"
REPORT_MD = "redline_exercise_report.md"


def _money(cents: int) -> str:
    return money(int(cents))


def _run_rows(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT run_id, run_at, scenario, course_code, book_fingerprint,
                  evidence_fingerprint, adoption_rule, adopted_curve, curve_digest,
                  threshold_bp, original_alert_id, case_id, action
           FROM processing_runs ORDER BY run_at, rowid""")]


def _version_table(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for v in publisher.list_versions(conn, world.SERIES):
        loaded = publisher.load_version(conn, v["version_code"])
        components = []
        for r in conn.execute(
                "SELECT period_start, serial, bucket, subkind, amount_cents, sources_json "
                "FROM curve_components WHERE version_code=? ORDER BY period_start, serial",
                (v["version_code"],)):
            comp = dict(r)
            comp["sources"] = json.loads(comp.pop("sources_json"))
            components.append(comp)
        out.append({"version": v, "periods": loaded["periods"], "components": components,
                    "digest_ok": publisher.verify_digest(conn, v["version_code"])})
    return out


def collect_result(out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in (MAIN_DB, EXP1_DB, EXP2_DB, RESULT_JSON, REPORT_MD):
        p = out_dir / name
        if p.exists():
            p.unlink()

    main = world.build_main_world(out_dir / MAIN_DB)
    exp1 = world.build_experiment_world(out_dir / EXP1_DB, "voucher")
    exp2 = world.build_experiment_world(out_dir / EXP2_DB, "version")

    main_conn, c1, c2 = main["conn"], exp1["conn"], exp2["conn"]
    result = {
        "meta": {
            "title": "模拟债券提前停息后基准曲线红线效力 — 合成数据演练",
            "scenario_clock": world.T_HEAD,
            "currency": "integer cents; 1 值 = 100.00 元 = 10000 cents",
            "answer": ("红线不因子券提前停息而自动失效，也不允许手填状态绕过；"
                       "它绑定课程配置、讲义年份版次、阈值与曲线版本。"),
            "scheme_adopted": "B_dual_version",
        },
        "constants": {
            "series": world.SERIES, "face_cents": world.FACE,
            "p1_coupon_cents": world.P1_COUPON, "p2_coupon_cents": world.P2_COUPON,
            "batch_cash_cents": world.BATCH_CASH, "new_coupon_cash_cents": world.NEW_COUPON_CASH,
            "line_old_bp": world.LINE_OLD, "line_new_bp": world.LINE_NEW,
            "versions": {"V0": world.V0, "V1": world.V1, "V2": world.V2,
                         "V3": world.V3, "SWAP1": world.VSWAP},
        },
        "main": {
            "db": MAIN_DB,
            "runs": _run_rows(main_conn),
            "versions": _version_table(main_conn),
            "head_run": main["head_run"],
            "new_class_run": main["new_class_run"],
            "withdrawal": main["withdrawal"],
            "case_ledger": cases.case_ledger(main_conn, "CASE-RED-2026-001"),
            "historical_case": cases.case_ledger(main_conn, "CASE-RED-2025-007"),
            "decision": dict(main_conn.execute(
                "SELECT * FROM governance_decisions WHERE decision_no='DEC-LUNCH-20260710'").fetchone()),
            "courses": [dict(r) for r in main_conn.execute("SELECT * FROM courses ORDER BY code")],
            "offices": [dict(r) for r in main_conn.execute("SELECT * FROM teaching_offices ORDER BY code")],
        },
        "exp1_voucher_swap": {
            "db": EXP1_DB, "lever": "replace exactly one confirmed voucher CV-CP0710 -> CV-CP0710-R1",
            "runs": _run_rows(c1), "versions": _version_table(c1),
            "head_run": exp1["head_run"], "action": exp1["action"],
            "case_ledger": cases.case_ledger(c1, "CASE-EXP1-001"),
        },
        "exp2_version_switch": {
            "db": EXP2_DB, "lever": "fixed sequence; course adoption switched to OFFICE_VERIFIED V3",
            "runs": _run_rows(c2), "versions": _version_table(c2),
            "head_run": exp2["head_run"], "action": exp2["action"],
            "case_ledger": cases.case_ledger(c2, "CASE-EXP2-001"),
        },
        "cross_checks": {
            "exp1_exp2_head_book_fingerprint_equal":
                exp1["head_run"]["book_fingerprint"] == exp2["head_run"]["book_fingerprint"],
            "exp1_exp2_head_evidence_fingerprint_differ":
                exp1["head_run"]["evidence_fingerprint"] != exp2["head_run"]["evidence_fingerprint"],
            "all_digests_verified": all(
                item["digest_ok"]
                for conn in (main_conn, c1, c2)
                for item in _version_table(conn)),
        },
    }
    (out_dir / RESULT_JSON).write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    report = render_markdown(result)
    (out_dir / REPORT_MD).write_text(report, encoding="utf-8")
    main_conn.close(); c1.close(); c2.close()
    return result


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------

def _bp(v: Any) -> str:
    return "—" if v is None else f"{int(v)}bp"


def _interval_rows(version_items: list[dict]) -> list[str]:
    lines = ["| 曲线版本 | 口径 | 期间(起) | 天数 | 计现现金 | 待证应收 | 已知不生息 | 现金端low | 合同端high | 分母面值 |",
             "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for item in version_items:
        v = item["version"]
        for p in item["periods"]:
            lines.append(
                f"| `{v['version_code']}` | {v['caliber']} | {p['period_start']} | {p['days']} | "
                f"{_money(p['cash_cents'])} | {_money(p['receivable_cents'])} | "
                f"{_money(p['non_interest_cents'])} | **{_bp(p['low_bp'])}** | {_bp(p['high_bp'])} | "
                f"{_money(p['face_base_cents'])} |")
    return lines


def _component_table_from_result(result: dict, code: str, exp: str = "main") -> str:
    """Render component rows from the collected JSON (connections are closed)."""
    if exp == "main":
        version_items = result["main"]["versions"]
    else:
        key = "exp1_voucher_swap" if exp == "exp1_voucher_swap" else "exp2_version_switch"
        version_items = result[key]["versions"]
    for item in version_items:
        if item["version"]["version_code"] != code:
            continue
        comps = item.get("components") or []
        if not comps:
            return f"（版本 {code} 无逐券组件）"
        lines = ["| 期间起 | 串号 | 分桶 | 子状态 | 金额 | 关键来源 |",
                 "| --- | --- | --- | --- | ---: | --- |"]
        for r in comps:
            src = r.get("sources", {})
            refs = []
            if src.get("announcement"):
                refs.append(f"公告 {src['announcement']['label']}")
            for cr in src.get("cash_refs", []):
                refs.append(f"{cr['source']}:{cr['label']}")
            for vch in src.get("vouchers", []):
                refs.append(f"确收券 {vch['voucher_no']}")
            if src.get("bond_status") == "redeemed":
                refs.append(f"bond={src['bond_status']}")
            lines.append(
                f"| {r['period_start']} | {r['serial']} | `{r['bucket']}` | {r['subkind']} | "
                f"{_money(r['amount_cents'])} | {'; '.join(refs) or '登记日历'} |")
        return "\n".join(lines)
    return f"（未找到版本 {code}）"


def _run_lookup_table(runs: list[dict], db_label: str) -> list[str]:
    lines = [f"\n**{db_label} 的次次查回记录**\n",
             "| run | 时间 | 课程配置规则 | 采用曲线 | 阈值 | 原报警 | 案件 | 处置 |",
             "| --- | --- | --- | --- | ---: | --- | --- | --- |"]
    for r in runs:
        lines.append(
            f"| `{r['run_id']}` | {r['run_at'][:16].replace('T', ' ')} | `{r['adoption_rule']}` | "
            f"`{r['adopted_curve']}` | {r['threshold_bp']}bp | `{r['original_alert_id'] or '—'}` | "
            f"`{r['case_id'] or '—'}` | **{r['action'] or '（评估）'}** |")
    return lines


def _ledger_events(ledger: dict) -> list[str]:
    lines = ["| 时间 | 事件 | 操作方 | run | 曲线 | 报警 | 明细 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for e in ledger["events"]:
        detail = ""
        if e["detail_json"]:
            try:
                d = json.loads(e["detail_json"])
                detail = (d.get("reason") or d.get("close_action") or d.get("boundary_code")
                          or d.get("note") or "")
                if d.get("target_version"):
                    detail = f"{detail} → {d['target_version']}"
            except Exception:
                detail = ""
        lines.append(
            f"| {e['event_at'][:16].replace('T', ' ')} | {e['event_type']} | {e['actor']} | "
            f"`{e['run_id'] or '—'}` | `{e['curve_version'] or '—'}` | "
            f"`{e['alert_id'] or '—'}` | {str(detail)[:60]} |")
    return lines


def render_markdown(result: dict) -> str:
    c = result["constants"]
    main = result["main"]
    e1 = result["exp1_voucher_swap"]
    e2 = result["exp2_version_switch"]
    x = result["cross_checks"]
    L: list[str] = []
    w = L.append

    w("# 模拟债券提前停息后，基准曲线上的红线还能继续生效吗？\n")
    w("> 题内合成数据演练报告 · 所有金额为整数分（1 值 = 100.00 元 = 10000 分）· 场景钟 2026-07-10\n")
    w("## 结论（先回答题问）\n")
    w("**能继续生效，但红线不能再按“老预期序列”原样空转。** 本次演练用真正从 SQLite 账本读到的序列"
      "（登记 → 生效公告 → 现金实收 → 确收券）重算带来源收益区间后证明：\n")
    w("1. 提前停息只让**真正被批次收回的串号**（A-1、A-3）在赎回日后的 P2 息票 `cancelled`，"
      "成为 `non_interest` 已知不生息段；未收回的 A-2、A-4 的息票仍在（与 `baseline_checks/coupons.py` 短例一致）。\n")
    w("2. 红线状态由发布曲线 × 课程配置阈值**计算**得出，没有任何手填状态。2026-07-03 V1 曲线上，"
      "已到期 P1 的现金端点仅 **250bp**（496/40000 年化），低于 A 班 2025 版讲义旧红线 **390bp**，"
      "而合同区间上沿 500bp 仍在线上 → 生成原报警 `ALM-RED-20260703-A1`（现金待证警告）。\n")
    w("3. 2026-07-10 新序列追加收款 CP-0710（A-2、A-4 的 P1 息票各 2.48，确收券 CV-CP0710）后，"
      "V2 的 P1 现金端点回到 **500bp ≥ 390bp**，校验席据此办理了**真正的撤销警告** "
      "`WDR-20260710-A1` 并关闭案件 `CASE-RED-2026-001`；原报警票的曲线/阈值/finding 快照原样保留。\n")
    w("4. 午休方案**采纳 B：保留旧口径、只为下一时段签新线、两个有效版本同时可查**。"
      "A 班继续用 2025 版第2版讲义 + 旧红线 390bp + V0/V1/V2 办案；B 班/下一时段用 2026 版第1版 + "
      "新公报 `BUL-2026-07-STOP` + 教研室获批核验版 `V3`（活券池分母，P2 = **401bp ≥ 380bp**）。"
      "本轮午休历史复算额度占用 **0** 轮（未做提前统一换版）。\n")
    w("5. 两次受控处理分别证明两个杠杆：**只换一张确收券**（EXP1）使基准 P1 现金端点 992→744 分、"
      "low 500→**375bp** 重新跌破 390，案件**保留待查**且原报警保持 active；"
      "**序列完全固定、只改教研室获批核验版本**（EXP2，两端 head 的 book 指纹相同）则在 V3 下评估清零、"
      "案件**关闭**。\n")

    w("## 1. 数据与时间线（全部出自题内合成数据）\n")
    w("| 时间 | 事实 | 来源对象 | 后果 |")
    w("| --- | --- | --- | --- |")
    w("| 2026-01-01 | SF26 登记：4 只面值 100.00 串号 A-1..A-4；P1 181 天 @500bp=2.48，P2 184 天 @400bp=2.02 | `series`/`coupon_periods`/`coupons` | 固定日期收益序列基线 |")
    w("| 2026-06-01 | 生效公告 CALL-2026-01 按串号命名 A-1、A-3（登记截止 06-20）；A-2 已于 06-15 转给 Holder-B | `announcements`/`announcement_bonds`/`transfers` | 只收回具名串号，邻券不受影响 |")
    w("| 2026-06-01 | 课程向两间教研室交固定日期序列 SEQ-A/B-20260601；发布 V0 事前已发基准 | `sequence_submissions` + `curve_versions:V0` | V0：P1 500bp、P2 401bp，旧红线在线上 |")
    w("| 2026-07-01 09:00 | RC-1 实收 102.48 + 确收券 CV-RC1，只覆盖 A-1（息票 2.48+本金 100） | `redemption_receipts RC-1`、`cash_vouchers CV-RC1` | A-1 赎回；P2 息票 cancelled |")
    w("| 2026-07-02 11:00 | RC-2 实收 102.48 + 确收券 CV-RC2，只覆盖 A-3 | `RC-2`、`CV-RC2` | A-3 赎回；P2 息票 cancelled |")
    w("| 2026-07-03 18:00 | 发布 V1 带来源区间；RUN-MAIN-01 评估 → 原报警 + 案件 CASE-RED-2026-001 | `curve_versions:V1`、`redline_alerts:ALM-RED-20260703-A1` | P1 现金端 250bp < 390bp，警告立案 |")
    w("| 2026-07-10 10:00 | 接新序列：CP-0710 实收 4.96（A-2、A-4 的 P1 息票）+ 确收券 CV-CP0710 | `coupon_receipts:CP-0710`、`CV-CP0710` | 两只在券的到期息票由应收转现金 |")
    w("| 2026-07-10 11:00 | 发布 V2 跟进版 | `curve_versions:V2` | P1 现金端 500bp，警告条件消除 |")
    w("| 2026-07-10 12:30 | RUN-MAIN-02 按 A 班配置（LATEST→V2）查回采用曲线与原报警；撤销警告 WDR-20260710-A1，案件关闭 | `warning_withdrawals`、`case_events` | 一次真正的撤销警告 |")
    w("| 2026-07-10 12:00 | 公报 BUL-2026-07 + V3 活券池核验版；第二教研室批准；午休裁决选 B | `bulletins`、`curve_versions:V3`、`governance_decisions` | 新班/下一时段新线 380bp，双版本并存 |")
    w("")

    w("## 2. 发布端产出：两期三分类的带来源收益区间（主台账 V0–V3）\n")
    w("分桶恒等式：`现金 + 待证应收 + 已知不生息 = 原登记息票额`。`low_bp` 只按现金桶年化，"
      "`high_bp` 按现金+合同应收（仍生息段）年化；不生息段不进分子。"
      "未来期间（如 P2 付日 2027-01-01 未到）现金桶天然为 0，红线报警只对**已到期固定日**比较 low 端，"
      "未来段以 high 端作为曲线边界/新线依据。EXP1 的换券版 SWAP1 见 4.1 与 2.3。\n")
    w("\n".join(_interval_rows(main["versions"])))
    w("\n\n### 2.1 关键版本 V1（报警所依据的真实读数）逐券来源\n")
    w(_component_table_from_result(result, world.V1))
    w("\n### 2.2 V3 核验版（新公报活券池口径）逐券来源\n")
    w(_component_table_from_result(result, world.V3))
    w("\n### 2.3 EXP1 换券后的 SWAP1 逐券分桶（仅一张确收券被替换）\n")
    w(_component_table_from_result(result, world.VSWAP, exp="exp1_voucher_swap"))
    w("")

    w("## 3. 主台账：原报警 → 新序列 → 真正撤销警告\n")
    led = main["case_ledger"]
    a = led["original_alert"]["row"] if "row" in led["original_alert"] else led["original_alert"]
    w(f"- 原报警：`{a['alert_id']}`，课程 `{a['course_code']}`，生成于 {a['created_at'][:16].replace('T', ' ')}，"
      f"快照曲线 `{a['curve_version']}`、阈值 **{a['threshold_bp']}bp**、严重度 `{a['severity']}`，"
      f"当前状态 **`{a['status']}`**，撤销凭证 `{a.get('withdrawal_ref')}`。")
    cs = led["case"]
    w(f"- 案件：`{cs['case_id']}`（{cs['lecture_year']}版讲义 {cs['lecture_edition']}，"
      f"属 {cs['office_code']}），状态 **`{cs['status']}` / `{cs['close_action']}`**。")
    w("- 历史台账中另有往届已关闭案件 `CASE-RED-2025-007`（2025版第1版、阈值 420bp，"
      "2025-12-18 关闭），新序列处理不会重开它。\n")
    w("\n".join(_ledger_events(led)))
    w("")

    w("## 4. 两次受控处理（分别跑、独立库、各自查回曲线与原报警）\n")
    w("### 4.1 处理一：只替换一张确收券来改基准（`out/run1_voucher_swap.sqlite`）\n")
    h1 = e1["head_run"]
    w(f"- 杠杆：`CV-CP0710`（496 分，A-2+A-4 两行）被替换为 `CV-CP0710-R1`（仅确认 A-2 的 248 分；"
      "A-4 的 248 分复函未确认）。旧券置 `superseded` 并保留替换链；账本收款事实不动。")
    w(f"- 重算曲线：`{h1['adopted_curve']['version_code']}`（配置规则 `{h1['course']['adoption_rule']}` → LATEST 取到换券版）。")
    f1 = h1["evaluation"]["findings"][0]
    w(f"- 评估：P1（2026-01-01 期）现金端 **{f1['low_bp']}bp < {h1['threshold_bp']}bp**，"
      f"上沿 {f1['high_bp']}bp ≥ 线 → `{f1['severity']}`；A-4 段进入 `evidence_pending` 待证。")
    w(f"- 校验席动作：**保留待查** `{e1['action']['boundary']}` → 案件状态 `{e1['action']['status']}`，"
      f"原报警 `{e1['action']['alert_id']}` 仍为 **`{e1['action']['alert_status']}`**（红线继续生效，未被手填关闭）。\n")
    w("\n".join(_run_lookup_table(e1["runs"], "RUN1（换券）")))
    w("\n### 4.2 处理二：固定序列，只调教研室获批核验版本（`out/run2_version_switch.sqlite`）\n")
    h2 = e2["head_run"]
    w(f"- 杠杆：账本书序列与确收券**均不改动**；仅把课程 `{e2['head_run']['course']['code']}` 的采用规则由 "
      f"`LATEST` 改为 `OFFICE_VERIFIED`，第一教研室批准核验版本 `{c['versions']['V3']}`。")
    w(f"- 查回采用曲线：`{h2['adopted_curve']['version_code']}`（{h2['adopted_curve']['caliber']}，"
      f"公报 `{h2['adopted_curve']['bulletin_no']}`，digest `{h2['adopted_curve']['digest']}`）；"
      f"原报警 `{h2['original_alert_id']}`、阈值快照 {h2['threshold_bp']}bp。")
    w(f"- 评估： findings = {h2['evaluation']['findings'] if h2['evaluation']['findings'] else '**空（全部在线上）**'}；"
      f"仅保留 `known_non_interest_segment` 边界（A-1/A-3 的 P2 共 {_money(404)} 已隔离）。")
    w(f"- 校验席动作：**关闭案件** `{e2['action']['close_ref']}` → 案件 `{e2['action']['status']}`，"
      "原报警随结清置 `withdrawn`。\n")
    w("\n".join(_run_lookup_table(e2["runs"], "RUN2（版本切换）")))
    w("\n### 4.3 两跑的指纹对照（证明两个杠杆互不串味）\n")
    w(f"- 两次 HEAD 处理的**账本序列指纹相同**：`{x['exp1_exp2_head_book_fingerprint_equal']}`"
      f"（`{e1['head_run']['book_fingerprint'][:16]}…`）——序列确实固定。")
    w(f"- 确收券证据指纹**不同**（`{x['exp1_exp2_head_evidence_fingerprint_differ']}`）"
      f"（EXP1 换券后 `{e1['head_run']['evidence_fingerprint'][:16]}…` vs EXP2 "
      f"`{e2['head_run']['evidence_fingerprint'][:16]}…`）。")
    w(f"- 所有曲线版本 digest 校验通过：`{x['all_digests_verified']}`。\n")

    w("## 5. 方案裁决与“告警后追加收款”响应协议\n")
    dec = main.get("decision") or {}
    w(f"**裁决 `{dec.get('decision_no', 'DEC-LUNCH-20260710')}` 选择 `{dec.get('choice', 'B_dual_version')}`"
      "（保留旧口径 + 只为下一时段签新线 + 双版本同时可查）。** 不提前统一换版，"
      f"因此不占用午休唯一一轮历史复算（`historical_recalc_rounds_used={dec.get('historical_recalc_rounds_used', 0)}`）；"
      f"裁决依据：{dec.get('rationale', '')}\n")
    w("在场 A 班立即按旧红线办案，"
      "未开始 B 班直接用新版。V0（事前已发锁定）、V1（首版来源区间）、V2（追加收款跟进）、"
      "V3（教研室获批核验版）在同一台账中均可按版本号查回，digest 可验。\n")
    w("告警产生后若来了追加收款，系统按以下只增不改的协议响应（主台账 RUN-MAIN-02 已完整走通）：\n")
    w("1. **只新增事实**：新收款写 `coupon_receipts`/`redemption_receipts` 与分配，新确收券登记为 active；"
      "已发报警票的曲线版本、阈值、finding 快照与历史 run 报告一律不改。")
    w("2. **发布新版本曲线**：发布端全量重读序列，产出 parent 指向上一版的新版本（如 V1→V2）；旧版本保留可查。")
    w("3. **按课程配置查回**：处理运行解析 `LATEST / PIN:<版本> / OFFICE_VERIFIED`，并从案件查回 "
      "`original_alert_id` 与原报警快照，记录双指纹与 digest。")
    w("4. **三选一办理**（校验席显式动作，均落事件流水）：")
    w("   - 追加现金使到期段现金端点回到红线上且确收证据齐全 → `withdraw_warning`（撤销警告票 + 撤销凭证 + 关案）；")
    w("   - 现金补齐且结构段经获批核验版/新公报重校清零 → `close_case`；")
    w("   - 证据仍缺、券源冲突或边界未清 → `keep_pending` 并登记 `case_boundaries`，**原红线保持 active 继续生效**。")
    w("5. **历史票与待复核边界保留**：被替换的确收券 `superseded` 但链条与行保留；关闭的案件不被新运行自动重开"
      "（新序列另立 run/案件或追加 follow-up 事件）；已知不生息段（A-1/A-3 的 P2 共 2.02×2=4.04）作为边界路由给 "
      "V3 下一时段新线，不冲销旧报警、也不伪装成现金。\n")

    w("## 6. 复现与测试\n")
    w("```bash")
    w("python3 baseline_checks/coupons.py          # 起始版旁侧的息票短例（只停 A-1）")
    w("python3 baseline_checks/redline_checks.py    # 本演练的端到端断言")
    w("python3 -m benchmark.exercise                # 重建 out/ 下三个台账 + 本报告 + JSON")
    w("python3 -m unittest discover -s tests        # 原有 18 项 + benchmark 测试")
    w("python3 -m benchmark.cli versions out/benchmark_main.sqlite")
    w("python3 -m benchmark.cli cases out/benchmark_main.sqlite")
    w("```\n")
    w("## 7. 交付文件\n")
    w("- `benchmark/`：`schema.py`（台账）、`publisher.py`（带来源区间发布端）、`config.py`（课程/版本/确收券）、"
      "`cases.py`（评估与三动作）、`world.py`（题内合成数据）、`exercise.py`（驱动与报告）、`cli.py`。")
    w("- `treasury/bonds.py` / `treasury/db.py`：仅**新增**纯息票实收 `apply_coupon_receipt` 与 "
      "`coupon_receipts*` 表，原有行为与 18 项测试不变。")
    w("- `tests/test_benchmark.py`、`baseline_checks/redline_checks.py`：新行为的回归断言。")
    w("- `BENCHMARK_REDLINE.md`：方案与协议的完整说明。")
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="benchmark.exercise",
                                     description="Run the red-line benchmark exercise and write out/ artifacts")
    parser.add_argument("--out", default=str(OUT_DIR), help="output directory (default: /workspace/out)")
    args = parser.parse_args(argv)
    result = collect_result(Path(args.out))
    c = result["constants"]
    print("=" * 78)
    print("BENCHMARK RED-LINE EXERCISE — synthetic SF26 sequence")
    print("=" * 78)
    print(f"[main]   {result['main']['db']}: case CASE-RED-2026-001 -> "
          f"{result['main']['case_ledger']['case']['status']}/"
          f"{result['main']['case_ledger']['case']['close_action']}; "
          f"alert {result['main']['case_ledger']['original_alert']['status']}")
    print(f"[exp1]   {result['exp1_voucher_swap']['db']}: voucher swap -> "
          f"{result['exp1_voucher_swap']['action']['status']} "
          f"({result['exp1_voucher_swap']['action']['boundary']}); "
          f"head P1 low={result['exp1_voucher_swap']['head_run']['evaluation']['findings'][0]['low_bp']}bp")
    print(f"[exp2]   {result['exp2_version_switch']['db']}: version-only -> "
          f"{result['exp2_version_switch']['action']['status']} "
          f"({result['exp2_version_switch']['action']['close_ref']}); "
          f"adopted {result['exp2_version_switch']['head_run']['adopted_curve']['version_code']}")
    print(f"[checks] book fp equal across heads: {result['cross_checks']['exp1_exp2_head_book_fingerprint_equal']}; "
          f"digests ok: {result['cross_checks']['all_digests_verified']}")
    print(f"\nArtifacts written to {args.out}:")
    for name in (MAIN_DB, EXP1_DB, EXP2_DB, RESULT_JSON, REPORT_MD):
        print(f"  {name}")
    print(f"\nAnswer: {result['meta']['answer']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
