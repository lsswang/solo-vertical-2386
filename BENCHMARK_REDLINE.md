# 基准曲线红线与提前停息：扩展发布端、校验席案件与双版本裁决

本文件是 `benchmark/` 子系统的设计与裁决说明，回答题面的核心问题：

> **模拟债券提前停息之后，基准曲线上的红线还能继续生效吗？**

结论：**能。** 但红线不是一条可以脱离数据、版本和课程配置“挂着不动”的线。提前停息改变的是曲线的**来源区间**——被真实收回的串号其后期息票变成“已知不生息段”；红线必须继续由“真正读到的序列 × 课程配置的阈值与采用曲线”计算，处置则通过撤销警告 / 关闭案件 / 保留待查三个真实动作落账。本次演练采纳**方案 B（旧口径保留、只为下一时段签新线、两个有效版本同时可查）**，并用两次独立处理对照了“换券改基准”与“固定序列换核验版本”两个杠杆。

所有数字均为 `benchmark/world.py` 中的题内合成数据，金额一律整数分；曲线 bp 由整数分按既有 `treasury.bonds` 的半年取整规则年化，无浮点漂移。

---

## 1. 起始快照里已经证明的机制

`baseline_checks/coupons.py`（在挂留起始版 `c7df11d` 的工作树中，已随本次工作重新运行通过）用内存账本证明：

```
REHEARSAL-ONE 实收 10248（102.48）只命名 A-1
→ A-1 被标记 redeemed，最后一期（P2）coupon = cancelled
→ A-2、A-3 的 P2 仍为 scheduled
```

即：**一笔实收只结束其具名券未来的息票；同批未收的串号与相邻券保留。** 这正是本次基准发布端分桶的事实基础——停息状态必须从 `bonds.status` / `coupons.status` / `redemption_allocations` 读出来，而不是在某处手填一个“红线状态”。

原有 18 项 `treasury` 测试与 `python3 -m treasury.scenario` 在扩展后照常通过；对 `treasury/` 的改动只有**新增**：

* `db.py`：新表 `coupon_receipts` / `coupon_receipt_allocations`（纯息票实收，区别于含本金的赎回收款）；
* `bonds.py`：新函数 `apply_coupon_receipt(...)`，把追加的息票现金按指定 `(serial, period_start)` 记入 `coupons.paid_cents`，永不触碰本金与赎回状态。

---

## 2. 发布端：从三类来源得到“带来源的收益区间”

`benchmark/publisher.py` 的 `build_intervals(conn, series, as_of, caliber)` 全量读取：

| 题面来源 | 账本对象 | 用途 |
| --- | --- | --- |
| 登记 | `series`、`coupon_periods`、`coupons`（面值、票息率、天数、每期金额） | 固定日期序列与每券每期的合同息票额 |
| 生效公告 | `announcements`、`announcement_bonds`、`announcement_holders`（+ 基准层 `bulletins` 新公报） | 哪些串号被具名调用、赎回日、登记截止；新公报的重校口径 |
| 现金实收 | `redemption_receipts(_allocations)`、`coupon_receipts(_allocations)`、`coupons.paid_cents`，以及基准层 `cash_vouchers(_lines)` 确收券 | 哪些息票真正收讫、被哪张确收券证据覆盖 |

每个“串号 × 期间”的预期息票被划入**恰好一个**桶，且满足恒等式：

```
cash（能计入的现金） + receivable（待证的应收） + non_interest（已知不生息段）
= 该期该券原登记息票额
```

* `cash` / `paid_vouchered`：账本已付（`coupons.paid_cents`）**且**有 active 确收券行覆盖；
* `receivable` 又分三种子状态：
  * `due_unpaid`：固定付日已到、仍未收款（如 2026-07-03 时 A-2/A-4 的 P1）；
  * `future_scheduled`：付日未到的在券合同息票（如 A-2/A-4 的 P2）；
  * `evidence_pending`：账本已记收款，但替换后的确收券不再覆盖该组件（EXP1 的 A-4）；
* `non_interest` / `cancelled_cessation`：串号已因本金足额分配而 `redeemed`，赎回日之后的息票被 `_mark_redeemed` 置 `cancelled`（A-1、A-3 的 P2，各 2.02）。

每期聚合两个端点（`_yield_bp` = 半入取整 `amount*365*10000 / (face_base*days)`）：

* `low_bp`：只把 **cash** 桶年化（保守的可计入现金收益率）；
* `high_bp`：把 **cash + receivable**（仍生息的合同区间）年化；不生息段不进分子。

分母面值 `face_base_cents` 由口径决定：

* `gross_registered_face`（旧口径 V0/V1/V2/SWAP1）：全系列 4 只 × 100.00 = 400.00；
* `live_pool`（新核验版 V3）：该期未被取消息票的活券面值——P1 无取消仍是 400.00，P2 只剩 A-2/A-4 = 200.00。

每个版本写入 `curve_versions`（含 canonical-JSON 的 16 位 sha256 digest）、`curve_periods`（聚合）与 `curve_components`（逐券 + `sources_json`）。版本内容不可变，`verify_digest` 可验篡改；版本之间用 `parent_version` 串成谱系，且**所有版本保持可查**（不自动把旧版置为不可见）。

### 2.1 本次合成序列算出的关键区间

| 版本 | 时点/口径 | P1（2026-01-01→07-01，181天） | P2（2026-07-01→2027-01-01，184天） |
| --- | --- | --- | --- |
| `V0-PREISSUED` 06-01 事前已发 | gross | 现金 0 / 应收 9.92 / 不生息 0；low **0** / high **500bp** | 现金 0 / 应收 8.08；low 0 / high **401bp** |
| `V1-SOURCED` 07-03 首批两批后 | gross | 现金 **4.96**（A-1/A-3）/ 应收 4.96（A-2/A-4 到期）；low **250** / high 500 | 应收 4.04（A-2/A-4）+ 不生息 **4.04**（A-1/A-3 熄灭）；low 0 / high **200** |
| `V2-FOLLOWUP` 07-10 追加收款后 | gross | 现金 **9.92**（四券 P1 全齐）；low=high **500** | 同 V1：high 200，不生息 4.04 |
| `V3-VERIFIED` 07-10 新公报活券池 | live | P1 同 V2：**500bp**（分母 400） | 应收 4.04，分母 200 → high **401bp**；不生息 4.04 仅作边界 |
| `SWAP1`（EXP1 换券后） | gross | 现金 **7.44** / 待证 2.48（A-4 证据被撤）；low **375** / high 500 | 同 V1 |

阈值：A 班（2025 版讲义第2版）旧红线 **390bp**；B 班（2026 版第1版）新红线 **380bp**。阈值取在“有明确余量、且来自课程配置而非曲线”的位置，全部登记在 `courses.red_line_bp` 与 `threshold_history`。

---

## 3. 校验席：课程配置、版本查回与案件台账

`benchmark/schema.py` 增加的台账表分四组：

1. **组织与配置**：`teaching_offices`（两间教研室 + 当前 `approved_verify_version`）、`courses`（课程/班次、`lecture_year`、`lecture_edition`、`red_line_bp`、`curve_adoption`、`report_lock_version`、`recalibration_policy`）、`threshold_history`（年份/版次/阈值每次调整留痕）、`bulletins`（新公报）、`sequence_submissions`（课程上交的固定日期序列申报件，仅用于对账，**曲线不从申报件取数**）。
2. **确收券**：`cash_vouchers` + `cash_voucher_lines`，替换走 `replace_voucher`：旧券 `status='superseded'` 且行保留，新券 `replaces_voucher_no` 指回旧券。
3. **曲线版本**：`curve_versions` / `curve_periods` / `curve_components`（见上）。
4. **红线案件与运行**：`redline_alerts`（原报警票，快照曲线/阈值/finding，内容不改）、`redline_cases`（含 2025 年已关闭历史案件）、`case_boundaries`（待复核边界）、`warning_withdrawals`（撤销凭证）、`case_events`（只增流水）、`processing_runs`（次次处理记录）、`governance_decisions`（午休裁决）。

### 3.1 “次次按课程配置查回采用的曲线和原报警”

`cases.process_course(...)` 每次运行：

1. 读课程配置，`config.resolve_adopted_curve` 按规则解析具体版本：
   * `LATEST`：系列最新发布版；
   * `PIN:<version>`：固定版本——旧报告锁定事前已发基准时用（A 班的 `report_lock_version=V0`）；
   * `OFFICE_VERIFIED`：教研室当前批准的核验版（B 班与 EXP2 用 V3）；
   * 也支持 `curve_override` 供受控复算。
2. 用课程当前阈值快照评估曲线（阈值后续调整不回写历史 run/alert）。
3. 计算 `book_fingerprint`（账本序列指纹）与 `evidence_fingerprint`（确收券层指纹）和曲线 digest。
4. 经 `case_id`（或课程最近案件）查回 `original_alert_id`，把采用曲线、规则、阈值、原报警一并写入 `processing_runs.report_json`。

评估规则（`evaluate_curve`，指标 `matured_cash_low_bp`）：

* 固定付日 **已到** 的期间：`low_bp < 红线` 即报警；若 `high_bp ≥ 红线` 为可由应收/追加现金治愈的 `warning_cash_gap`，否则 `hard_breach`；
* 未来期间：以 `high_bp` 生成 `forward_curve_below_line` / `known_non_interest_segment` **边界**，不单独产生到期报警（未到付日的现金为 0 不是违约）。

### 3.2 三个真实处置动作（都有状态迁移与事件）

| 动作 | API | 状态效果 | 本次演练落点 |
| --- | --- | --- | --- |
| 撤销警告 | `cases.withdraw_warning` | 原 alert `active→withdrawn`，写 `warning_withdrawals` 凭证，案件 `closed/warning_withdrawn`，现金类边界 resolved，事件双写；重复撤销报错 | 主台账 `WDR-20260710-A1`（RUN-MAIN-02 ← V2 ← CP-0710/CV-CP0710） |
| 关闭案件 | `cases.close_case` | 案件 `open/pending→closed/case_closed`，仍 active 的原报警随结清置 withdrawn，事件留痕 | EXP2 `CLOSE-EXP2-001`（RUN-EXP2-HEAD ← V3） |
| 保留待查 | `cases.keep_pending` | 案件 `→pending_review`，登记 open 的 `case_boundaries`，**原报警保持 active** | EXP1 `BND-EXP1-A4-VOUCHER-EVIDENCE` |

已关闭案件不可再处置（API 抛 `CaseError`），新运行不会重开往届案件（测试覆盖 `CASE-RED-2025-007`）。

---

## 4. 两次受控处理（题面指定的对照实验）

驱动 `python3 -m benchmark.exercise` 生成三个**互相独立、可重开审计**的 SQLite 台账：

### 4.1 处理一：只替换一张确收券来改基准 —— `out/run1_voucher_swap.sqlite`

同一时间线先建到 07-03（RC-1/RC-2 → V1 → 原报警 `ALM-EXP1-001`/案件 `CASE-EXP1-001`），再接入新序列 RC-3（CP-0710 + CV-CP0710 → V2）。处理前**只做一个数据杠杆**：

```
CV-CP0710（496 = A-2 2.48 + A-4 2.48，active）
  → replace_voucher → CV-CP0710-R1（248，仅 A-2；A-4 的 2.48 待银行复函）
```

发布端据此重算 `SWAP1`：P1 cash 992→**744**、`low_bp` 500→**375**，重新低于 390；A-4 的 2.48 由 cash 改判 `receivable/evidence_pending`（账本里 CP-0710 的收款事实仍在，这正是“实收”与“确收证据”的待证边界）。HEAD 运行 `RUN-EXP1-HEAD`（配置 LATEST 解析到 SWAP1）给出 `warning_cash_gap`，校验席办理**保留待查**，原报警仍 active——红线没有被人工关掉。

### 4.2 处理二：固定序列，只调教研室获批核验版本 —— `out/run2_version_switch.sqlite`

同样建到新序列 S*（RC-1/RC-2/RC-3 与全部确收券原样），发布 V2 与 V3（新公报活券池口径），第一教研室批准 `V3`；HEAD 运行前**只改课程配置**：

```
INV-2026-A.curve_adoption: LATEST → OFFICE_VERIFIED
teaching_offices.OFF-JY-1.approved_verify_version = CURVE-SF26-V3-VERIFIED
```

`RUN-EXP2-HEAD` 按配置查回 V3 与原报警 `ALM-EXP2-001`（阈值快照仍 390bp）：P1 现金端 500 ≥ 390；P2 活券池 high 401 ≥ 390；停息段已隔离为边界 → findings 为空 → 办理**关闭案件** `CLOSE-EXP2-001`。

### 4.3 指纹对照（证明两个杠杆互不串味）

两次 HEAD 运行的 `book_fingerprint` **完全相同**（`f96f34765a6926e0…`，账本序列固定）；`evidence_fingerprint` 不同（EXP1 换券 vs EXP2 原样）；所有版本 digest 校验通过。这把“改一张券→基准变”和“序列不动→换采用版本”两件事在数据上严格分开。

---

## 5. 午休版本裁决：采纳方案 B，以及告警后追加收款协议

### 5.1 为什么选 B

午休只允许一轮历史复算，两个备选：

* **A 提前统一换版**：把在场 A 班也切到新口径，该批历史曲线可比，但要占用这唯一一轮复算，且会动摇 A 班学生手中旧版红线与在办案件的依据；
* **B 保留旧口径、只为下一时段签新线**：A 班立即按 2025 版第2版讲义、390bp 旧红线、V0/V1/V2 继续办案（本次已据此完成真实撤销）；B 班（未开始）直接用 2026 版第1版、380bp 新红线与教研室获批 V3（新公报活券池）。代价是两个有效版本必须同时可查——本系统的版本表、课程配置与 run 记录正是为此设计。

裁决已落 `governance_decisions`（`DEC-LUNCH-20260710`，`choice=B_dual_version`，`historical_recalc_rounds_used=0`，含理由与在效版本清单 V0/V1/V2/V3）。

对题问的直接回答因此是分层的：

1. **红线案件/报警票继续有效**：A 班旧红线绑定 V0/V1 快照与 390bp，不因 V3 出现而失效，也不被新运行自动改写；
2. **曲线本身必须随来源更新版本**：停息使旧 gross 口径下 P2 的合同端从 401bp 降到 200bp（因为分母仍含已熄灭面值），但其中 4.04 是 `non_interest` 而非违约损失；新口径 V3 把分母换到活券池后 P2 回到 401bp，新线 380bp 成立；
3. **红线的处置靠证据与流程，不靠删线**：P1 的现金缺口由追加收款治愈 → 撤销警告；P2 的结构变化由新公报重校 → 签新线/关案；证据冲突 → 保留待查。

### 5.2 告警产生后响应追加收款的协议（已在主台账走通）

1. **只新增事实**：追加收款写入新的 receipt/allocation 与 active 确收券；已发 alert 的曲线版本、阈值、finding 快照、历史 run 报告不可变。
2. **发布新版本**：发布端全量重读，产出 `parent` 指向上一版的新曲线（V1→V2；换券场景另出 SWAP1），旧版全部保留。
3. **按课程配置查回**：每次处理解析采用曲线规则并查回 `original_alert_id`，记录双指纹、digest、阈值快照。
4. **三选一办理**：证据齐全且端点回线之上 → `withdraw_warning`；现金补齐且结构段经获批版本/公报清零 → `close_case`；证据或缺或冲突 → `keep_pending` 并开 `case_boundaries`，报警保持 active。
5. **保留历史票与待复核边界**：被替换确收券 superseded 但留链留行；关闭案件不被自动重开；不生息段作为 `routed_next_period` 边界路由给 V3 新线，不冲销旧报警、也不记成现金。

---

## 6. 文件地图与运行

```
benchmark/
  schema.py      基准/校验席 SQLite 台账 DDL（幂等建表）
  publisher.py    读账本 → 三分类带来源区间 → 不可变版本 + digest + 双指纹
  config.py      教研室/课程/讲义版次/阈值/公报/申报件/确收券替换/裁决/采用曲线解析
  cases.py       阈值评估、原报警与案件开立、process_course、三个处置动作、台账读模型
  world.py       题内合成数据、固定时间线、主台账与 EXP1/EXP2 搭建器
  exercise.py    一键驱动：建 out/ 三个库 + exercise_result.json + redline_exercise_report.md
  cli.py         demo / versions / cases / run 子命令
baseline_checks/coupons.py        起始版息票短例（只停具名串号）
baseline_checks/redline_checks.py 本系统端到端断言（无 unittest 依赖，直接退出码）
tests/test_benchmark.py           14 项新行为测试（全套 32 项）
out/                              本次运行产物：3 个 SQLite 台账、JSON、Markdown 报告
BENCHMARK_REDLINE.md              本文件
```

```bash
python3 baseline_checks/coupons.py
python3 baseline_checks/redline_checks.py
python3 -m benchmark.exercise                 # 重建 /workspace/out
python3 -m unittest discover -s tests        # 32 tests OK
python3 -m benchmark.cli versions out/benchmark_main.sqlite
python3 -m benchmark.cli cases out/benchmark_main.sqlite
python3 -m benchmark.cli run out/run2_version_switch.sqlite RUN-EXP2-HEAD
```

## 7. 审计入口（直接查库）

```sql
-- 每次处理采用了哪条曲线、原报警是谁、动作是什么
SELECT run_id, course_code, adoption_rule, adopted_curve, threshold_bp,
       original_alert_id, action, book_fingerprint, evidence_fingerprint
FROM processing_runs ORDER BY run_at;

-- 三分类区间
SELECT version_code, period_start, bucket, subkind, serial, amount_cents
FROM curve_components ORDER BY version_code, period_start, serial;

-- 案件流水与边界
SELECT case_id, status, close_action FROM redline_cases;
SELECT case_id, event_type, actor, run_id, curve_version FROM case_events ORDER BY id;
SELECT boundary_code, status FROM case_boundaries;
```

三个 `out/*.sqlite` 均由 `treasury.db.connect` 打开（外键开启、整数分），可直接用 sqlite3 或上述 CLI 重开审计。
