# 模拟债券提前停息后，基准曲线上的红线还能继续生效吗？

> 题内合成数据演练报告 · 所有金额为整数分（1 值 = 100.00 元 = 10000 分）· 场景钟 2026-07-10

## 结论（先回答题问）

**能继续生效，但红线不能再按“老预期序列”原样空转。** 本次演练用真正从 SQLite 账本读到的序列（登记 → 生效公告 → 现金实收 → 确收券）重算带来源收益区间后证明：

1. 提前停息只让**真正被批次收回的串号**（A-1、A-3）在赎回日后的 P2 息票 `cancelled`，成为 `non_interest` 已知不生息段；未收回的 A-2、A-4 的息票仍在（与 `baseline_checks/coupons.py` 短例一致）。

2. 红线状态由发布曲线 × 课程配置阈值**计算**得出，没有任何手填状态。2026-07-03 V1 曲线上，已到期 P1 的现金端点仅 **250bp**（496/40000 年化），低于 A 班 2025 版讲义旧红线 **390bp**，而合同区间上沿 500bp 仍在线上 → 生成原报警 `ALM-RED-20260703-A1`（现金待证警告）。

3. 2026-07-10 新序列追加收款 CP-0710（A-2、A-4 的 P1 息票各 2.48，确收券 CV-CP0710）后，V2 的 P1 现金端点回到 **500bp ≥ 390bp**，校验席据此办理了**真正的撤销警告** `WDR-20260710-A1` 并关闭案件 `CASE-RED-2026-001`；原报警票的曲线/阈值/finding 快照原样保留。

4. 午休方案**采纳 B：保留旧口径、只为下一时段签新线、两个有效版本同时可查**。A 班继续用 2025 版第2版讲义 + 旧红线 390bp + V0/V1/V2 办案；B 班/下一时段用 2026 版第1版 + 新公报 `BUL-2026-07-STOP` + 教研室获批核验版 `V3`（活券池分母，P2 = **401bp ≥ 380bp**）。本轮午休历史复算额度占用 **0** 轮（未做提前统一换版）。

5. 两次受控处理分别证明两个杠杆：**只换一张确收券**（EXP1）使基准 P1 现金端点 992→744 分、low 500→**375bp** 重新跌破 390，案件**保留待查**且原报警保持 active；**序列完全固定、只改教研室获批核验版本**（EXP2，两端 head 的 book 指纹相同）则在 V3 下评估清零、案件**关闭**。

## 1. 数据与时间线（全部出自题内合成数据）

| 时间 | 事实 | 来源对象 | 后果 |
| --- | --- | --- | --- |
| 2026-01-01 | SF26 登记：4 只面值 100.00 串号 A-1..A-4；P1 181 天 @500bp=2.48，P2 184 天 @400bp=2.02 | `series`/`coupon_periods`/`coupons` | 固定日期收益序列基线 |
| 2026-06-01 | 生效公告 CALL-2026-01 按串号命名 A-1、A-3（登记截止 06-20）；A-2 已于 06-15 转给 Holder-B | `announcements`/`announcement_bonds`/`transfers` | 只收回具名串号，邻券不受影响 |
| 2026-06-01 | 课程向两间教研室交固定日期序列 SEQ-A/B-20260601；发布 V0 事前已发基准 | `sequence_submissions` + `curve_versions:V0` | V0：P1 500bp、P2 401bp，旧红线在线上 |
| 2026-07-01 09:00 | RC-1 实收 102.48 + 确收券 CV-RC1，只覆盖 A-1（息票 2.48+本金 100） | `redemption_receipts RC-1`、`cash_vouchers CV-RC1` | A-1 赎回；P2 息票 cancelled |
| 2026-07-02 11:00 | RC-2 实收 102.48 + 确收券 CV-RC2，只覆盖 A-3 | `RC-2`、`CV-RC2` | A-3 赎回；P2 息票 cancelled |
| 2026-07-03 18:00 | 发布 V1 带来源区间；RUN-MAIN-01 评估 → 原报警 + 案件 CASE-RED-2026-001 | `curve_versions:V1`、`redline_alerts:ALM-RED-20260703-A1` | P1 现金端 250bp < 390bp，警告立案 |
| 2026-07-10 10:00 | 接新序列：CP-0710 实收 4.96（A-2、A-4 的 P1 息票）+ 确收券 CV-CP0710 | `coupon_receipts:CP-0710`、`CV-CP0710` | 两只在券的到期息票由应收转现金 |
| 2026-07-10 11:00 | 发布 V2 跟进版 | `curve_versions:V2` | P1 现金端 500bp，警告条件消除 |
| 2026-07-10 12:30 | RUN-MAIN-02 按 A 班配置（LATEST→V2）查回采用曲线与原报警；撤销警告 WDR-20260710-A1，案件关闭 | `warning_withdrawals`、`case_events` | 一次真正的撤销警告 |
| 2026-07-10 12:00 | 公报 BUL-2026-07 + V3 活券池核验版；第二教研室批准；午休裁决选 B | `bulletins`、`curve_versions:V3`、`governance_decisions` | 新班/下一时段新线 380bp，双版本并存 |

## 2. 发布端产出：两期三分类的带来源收益区间（主台账 V0–V3）

分桶恒等式：`现金 + 待证应收 + 已知不生息 = 原登记息票额`。`low_bp` 只按现金桶年化，`high_bp` 按现金+合同应收（仍生息段）年化；不生息段不进分子。未来期间（如 P2 付日 2027-01-01 未到）现金桶天然为 0，红线报警只对**已到期固定日**比较 low 端，未来段以 high 端作为曲线边界/新线依据。EXP1 的换券版 SWAP1 见 4.1 与 2.3。

| 曲线版本 | 口径 | 期间(起) | 天数 | 计现现金 | 待证应收 | 已知不生息 | 现金端low | 合同端high | 分母面值 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `CURVE-SF26-V0-PREISSUED` | gross_registered_face | 2026-01-01 | 181 | 0.00 | 9.92 | 0.00 | **0bp** | 500bp | 400.00 |
| `CURVE-SF26-V0-PREISSUED` | gross_registered_face | 2026-07-01 | 184 | 0.00 | 8.08 | 0.00 | **0bp** | 401bp | 400.00 |
| `CURVE-SF26-V1-SOURCED` | gross_registered_face | 2026-01-01 | 181 | 4.96 | 4.96 | 0.00 | **250bp** | 500bp | 400.00 |
| `CURVE-SF26-V1-SOURCED` | gross_registered_face | 2026-07-01 | 184 | 0.00 | 4.04 | 4.04 | **0bp** | 200bp | 400.00 |
| `CURVE-SF26-V2-FOLLOWUP` | gross_registered_face | 2026-01-01 | 181 | 9.92 | 0.00 | 0.00 | **500bp** | 500bp | 400.00 |
| `CURVE-SF26-V2-FOLLOWUP` | gross_registered_face | 2026-07-01 | 184 | 0.00 | 4.04 | 4.04 | **0bp** | 200bp | 400.00 |
| `CURVE-SF26-V3-VERIFIED` | live_pool | 2026-01-01 | 181 | 9.92 | 0.00 | 0.00 | **500bp** | 500bp | 400.00 |
| `CURVE-SF26-V3-VERIFIED` | live_pool | 2026-07-01 | 184 | 0.00 | 4.04 | 4.04 | **0bp** | 401bp | 200.00 |


### 2.1 关键版本 V1（报警所依据的真实读数）逐券来源

| 期间起 | 串号 | 分桶 | 子状态 | 金额 | 关键来源 |
| --- | --- | --- | --- | ---: | --- |
| 2026-01-01 | A-1 | `cash` | paid_vouchered | 2.48 | 公告 CALL-2026-01; redemption_receipt:RC-1; 确收券 CV-RC1; bond=redeemed |
| 2026-01-01 | A-2 | `receivable` | due_unpaid | 2.48 | 登记日历 |
| 2026-01-01 | A-3 | `cash` | paid_vouchered | 2.48 | 公告 CALL-2026-01; redemption_receipt:RC-2; 确收券 CV-RC2; bond=redeemed |
| 2026-01-01 | A-4 | `receivable` | due_unpaid | 2.48 | 登记日历 |
| 2026-07-01 | A-1 | `non_interest` | cancelled_cessation | 2.02 | 公告 CALL-2026-01; redemption_receipt:RC-1; bond=redeemed |
| 2026-07-01 | A-2 | `receivable` | future_scheduled | 2.02 | 登记日历 |
| 2026-07-01 | A-3 | `non_interest` | cancelled_cessation | 2.02 | 公告 CALL-2026-01; redemption_receipt:RC-2; bond=redeemed |
| 2026-07-01 | A-4 | `receivable` | future_scheduled | 2.02 | 登记日历 |

### 2.2 V3 核验版（新公报活券池口径）逐券来源

| 期间起 | 串号 | 分桶 | 子状态 | 金额 | 关键来源 |
| --- | --- | --- | --- | ---: | --- |
| 2026-01-01 | A-1 | `cash` | paid_vouchered | 2.48 | 公告 CALL-2026-01; redemption_receipt:RC-1; 确收券 CV-RC1; bond=redeemed |
| 2026-01-01 | A-2 | `cash` | paid_vouchered | 2.48 | coupon_receipt:CP-0710; 确收券 CV-CP0710 |
| 2026-01-01 | A-3 | `cash` | paid_vouchered | 2.48 | 公告 CALL-2026-01; redemption_receipt:RC-2; 确收券 CV-RC2; bond=redeemed |
| 2026-01-01 | A-4 | `cash` | paid_vouchered | 2.48 | coupon_receipt:CP-0710; 确收券 CV-CP0710 |
| 2026-07-01 | A-1 | `non_interest` | cancelled_cessation | 2.02 | 公告 CALL-2026-01; redemption_receipt:RC-1; bond=redeemed |
| 2026-07-01 | A-2 | `receivable` | future_scheduled | 2.02 | 登记日历 |
| 2026-07-01 | A-3 | `non_interest` | cancelled_cessation | 2.02 | 公告 CALL-2026-01; redemption_receipt:RC-2; bond=redeemed |
| 2026-07-01 | A-4 | `receivable` | future_scheduled | 2.02 | 登记日历 |

### 2.3 EXP1 换券后的 SWAP1 逐券分桶（仅一张确收券被替换）

| 期间起 | 串号 | 分桶 | 子状态 | 金额 | 关键来源 |
| --- | --- | --- | --- | ---: | --- |
| 2026-01-01 | A-1 | `cash` | paid_vouchered | 2.48 | 公告 CALL-2026-01; redemption_receipt:RC-1; 确收券 CV-RC1; bond=redeemed |
| 2026-01-01 | A-2 | `cash` | paid_vouchered | 2.48 | coupon_receipt:CP-0710; 确收券 CV-CP0710-R1 |
| 2026-01-01 | A-3 | `cash` | paid_vouchered | 2.48 | 公告 CALL-2026-01; redemption_receipt:RC-2; 确收券 CV-RC2; bond=redeemed |
| 2026-01-01 | A-4 | `receivable` | evidence_pending | 2.48 | coupon_receipt:CP-0710 |
| 2026-07-01 | A-1 | `non_interest` | cancelled_cessation | 2.02 | 公告 CALL-2026-01; redemption_receipt:RC-1; bond=redeemed |
| 2026-07-01 | A-2 | `receivable` | future_scheduled | 2.02 | 登记日历 |
| 2026-07-01 | A-3 | `non_interest` | cancelled_cessation | 2.02 | 公告 CALL-2026-01; redemption_receipt:RC-2; bond=redeemed |
| 2026-07-01 | A-4 | `receivable` | future_scheduled | 2.02 | 登记日历 |

## 3. 主台账：原报警 → 新序列 → 真正撤销警告

- 原报警：`ALM-RED-20260703-A1`，课程 `INV-2026-A`，生成于 2026-07-03 18:00，快照曲线 `CURVE-SF26-V1-SOURCED`、阈值 **390bp**、严重度 `warning_cash_gap`，当前状态 **`withdrawn`**，撤销凭证 `WDR-20260710-A1`。
- 案件：`CASE-RED-2026-001`（2025版讲义 第2版，属 OFF-JY-1），状态 **`closed` / `warning_withdrawn`**。
- 历史台账中另有往届已关闭案件 `CASE-RED-2025-007`（2025版第1版、阈值 420bp，2025-12-18 关闭），新序列处理不会重开它。

| 时间 | 事件 | 操作方 | run | 曲线 | 报警 | 明细 |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-07-03 18:00 | alert_raised | 校验席-林岚 | `RUN-MAIN-01` | `CURVE-SF26-V1-SOURCED` | `ALM-RED-20260703-A1` |  |
| 2026-07-10 12:00 | boundaries_routed | 校验席-林岚 | `—` | `CURVE-SF26-V3-VERIFIED` | `—` | 停息/远期曲线边界随方案B路由到下一时段获批核验线 → CURVE-SF26-V3-VERIFIED |
| 2026-07-10 12:30 | run_processed | 校验席引擎 | `RUN-MAIN-02` | `CURVE-SF26-V2-FOLLOWUP` | `ALM-RED-20260703-A1` |  |
| 2026-07-10 12:30 | warning_withdrawn | 校验席-林岚 | `RUN-MAIN-02` | `CURVE-SF26-V2-FOLLOWUP` | `ALM-RED-20260703-A1` | 新序列 CP-0710/CV-CP0710 实收 A-2、A-4 到期 P1 息票各 2.48；V2 显示 P1 现金端 |
| 2026-07-10 12:30 | case_closed | 校验席-林岚 | `RUN-MAIN-02` | `CURVE-SF26-V2-FOLLOWUP` | `ALM-RED-20260703-A1` | warning_withdrawn |

## 4. 两次受控处理（分别跑、独立库、各自查回曲线与原报警）

### 4.1 处理一：只替换一张确收券来改基准（`out/run1_voucher_swap.sqlite`）

- 杠杆：`CV-CP0710`（496 分，A-2+A-4 两行）被替换为 `CV-CP0710-R1`（仅确认 A-2 的 248 分；A-4 的 248 分复函未确认）。旧券置 `superseded` 并保留替换链；账本收款事实不动。
- 重算曲线：`CURVE-SF26-SWAP1-VOUCHER`（配置规则 `LATEST` → LATEST 取到换券版）。
- 评估：P1（2026-01-01 期）现金端 **375bp < 390bp**，上沿 500bp ≥ 线 → `warning_cash_gap`；A-4 段进入 `evidence_pending` 待证。
- 校验席动作：**保留待查** `BND-EXP1-A4-VOUCHER-EVIDENCE` → 案件状态 `pending_review`，原报警 `ALM-EXP1-001` 仍为 **`active`**（红线继续生效，未被手填关闭）。


**RUN1（换券） 的次次查回记录**

| run | 时间 | 课程配置规则 | 采用曲线 | 阈值 | 原报警 | 案件 | 处置 |
| --- | --- | --- | --- | ---: | --- | --- | --- |
| `RUN-EXP1-BASE` | 2026-07-03 18:00 | `LATEST` | `CURVE-SF26-V1-SOURCED` | 390bp | `ALM-EXP1-001` | `CASE-EXP1-001` | **raise_alert** |
| `RUN-EXP1-HEAD` | 2026-07-10 12:30 | `LATEST` | `CURVE-SF26-SWAP1-VOUCHER` | 390bp | `ALM-EXP1-001` | `CASE-EXP1-001` | **keep_pending** |

### 4.2 处理二：固定序列，只调教研室获批核验版本（`out/run2_version_switch.sqlite`）

- 杠杆：账本书序列与确收券**均不改动**；仅把课程 `INV-2026-A` 的采用规则由 `LATEST` 改为 `OFFICE_VERIFIED`，第一教研室批准核验版本 `CURVE-SF26-V3-VERIFIED`。
- 查回采用曲线：`CURVE-SF26-V3-VERIFIED`（live_pool，公报 `BUL-2026-07-STOP`，digest `f3383981dfa9bd89`）；原报警 `ALM-EXP2-001`、阈值快照 390bp。
- 评估： findings = **空（全部在线上）**；仅保留 `known_non_interest_segment` 边界（A-1/A-3 的 P2 共 4.04 已隔离）。
- 校验席动作：**关闭案件** `CLOSE-EXP2-001` → 案件 `closed`，原报警随结清置 `withdrawn`。


**RUN2（版本切换） 的次次查回记录**

| run | 时间 | 课程配置规则 | 采用曲线 | 阈值 | 原报警 | 案件 | 处置 |
| --- | --- | --- | --- | ---: | --- | --- | --- |
| `RUN-EXP2-BASE` | 2026-07-03 18:00 | `LATEST` | `CURVE-SF26-V1-SOURCED` | 390bp | `ALM-EXP2-001` | `CASE-EXP2-001` | **raise_alert** |
| `RUN-EXP2-HEAD` | 2026-07-10 12:30 | `OFFICE_VERIFIED` | `CURVE-SF26-V3-VERIFIED` | 390bp | `ALM-EXP2-001` | `CASE-EXP2-001` | **close_case** |

### 4.3 两跑的指纹对照（证明两个杠杆互不串味）

- 两次 HEAD 处理的**账本序列指纹相同**：`True`（`f96f34765a6926e0…`）——序列确实固定。
- 确收券证据指纹**不同**（`True`）（EXP1 换券后 `d37a9b5ad22b245e…` vs EXP2 `a1ebc4c2e948d99a…`）。
- 所有曲线版本 digest 校验通过：`True`。

## 5. 方案裁决与“告警后追加收款”响应协议

**裁决 `DEC-LUNCH-20260710` 选择 `B_dual_version`（保留旧口径 + 只为下一时段签新线 + 双版本同时可查）。** 不提前统一换版，因此不占用午休唯一一轮历史复算（`historical_recalc_rounds_used=0`）；裁决依据：午休仅一轮历史复算额度：不提前统一换版（那会占用复算且改写在办口径）；A 班保留 2025 版旧口径与 V0/V1/V2 旧红线立即办案并完成撤销；B 班/下一时段启用 2026 版与教研室获批 V3 核验线（380bp）。V0/V1/V2/V3 同时可查，已发历史票不改写。

在场 A 班立即按旧红线办案，未开始 B 班直接用新版。V0（事前已发锁定）、V1（首版来源区间）、V2（追加收款跟进）、V3（教研室获批核验版）在同一台账中均可按版本号查回，digest 可验。

告警产生后若来了追加收款，系统按以下只增不改的协议响应（主台账 RUN-MAIN-02 已完整走通）：

1. **只新增事实**：新收款写 `coupon_receipts`/`redemption_receipts` 与分配，新确收券登记为 active；已发报警票的曲线版本、阈值、finding 快照与历史 run 报告一律不改。
2. **发布新版本曲线**：发布端全量重读序列，产出 parent 指向上一版的新版本（如 V1→V2）；旧版本保留可查。
3. **按课程配置查回**：处理运行解析 `LATEST / PIN:<版本> / OFFICE_VERIFIED`，并从案件查回 `original_alert_id` 与原报警快照，记录双指纹与 digest。
4. **三选一办理**（校验席显式动作，均落事件流水）：
   - 追加现金使到期段现金端点回到红线上且确收证据齐全 → `withdraw_warning`（撤销警告票 + 撤销凭证 + 关案）；
   - 现金补齐且结构段经获批核验版/新公报重校清零 → `close_case`；
   - 证据仍缺、券源冲突或边界未清 → `keep_pending` 并登记 `case_boundaries`，**原红线保持 active 继续生效**。
5. **历史票与待复核边界保留**：被替换的确收券 `superseded` 但链条与行保留；关闭的案件不被新运行自动重开（新序列另立 run/案件或追加 follow-up 事件）；已知不生息段（A-1/A-3 的 P2 共 2.02×2=4.04）作为边界路由给 V3 下一时段新线，不冲销旧报警、也不伪装成现金。

## 6. 复现与测试

```bash
python3 baseline_checks/coupons.py          # 起始版旁侧的息票短例（只停 A-1）
python3 baseline_checks/redline_checks.py    # 本演练的端到端断言
python3 -m benchmark.exercise                # 重建 out/ 下三个台账 + 本报告 + JSON
python3 -m unittest discover -s tests        # 原有 18 项 + benchmark 测试
python3 -m benchmark.cli versions out/benchmark_main.sqlite
python3 -m benchmark.cli cases out/benchmark_main.sqlite
```

## 7. 交付文件

- `benchmark/`：`schema.py`（台账）、`publisher.py`（带来源区间发布端）、`config.py`（课程/版本/确收券）、`cases.py`（评估与三动作）、`world.py`（题内合成数据）、`exercise.py`（驱动与报告）、`cli.py`。
- `treasury/bonds.py` / `treasury/db.py`：仅**新增**纯息票实收 `apply_coupon_receipt` 与 `coupon_receipts*` 表，原有行为与 18 项测试不变。
- `tests/test_benchmark.py`、`baseline_checks/redline_checks.py`：新行为的回归断言。
- `BENCHMARK_REDLINE.md`：方案与协议的完整说明。
