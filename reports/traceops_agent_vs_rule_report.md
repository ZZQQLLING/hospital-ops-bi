# TraceOps 端到端真库对照报告 v5（结构化标准工单 vs 开放式多跳排查 · 同库共用 Gate）

- **同一真库**：PostgreSQL 独立评测库 `hospital_traceops_eval`（PGlite 0.6.3 / PostgreSQL 19.0）（加载 `sql/01`–`07` + 90 天确定性剧情 + 1 条 S6 `CT-02` 2h 保养记录；业务库 `hospital_ops` 与基准库 `hospital_traceops` 均零污染）
- **受控变量**：所有路线调用**完全相同的 6 个只读 SQL 工具**、**完全相同的提示词与 JSON Schema**（`temperature=0, think=false`）及**完全相同的程序 Gate (`adjudicate_and_summarize`)**，唯一变量是 **确定性关键词路由 (0 Token)** vs `qwen3:8b` vs `qwen3.5:9b-q4_K_M`
- **三条独立赛道**（开放式赛道 `O1`–`O3` 严禁传入隐藏目标日期/科室兜底，必须仅凭用户自然语言先扫描再自主下钻）：
  1. **结构化标准工单**（6 题：`S1`–`S6`，给定明确日期与科室）
  2. **改写回归**（1 题：`R1`，去掉「排班」关键词检验细节补查稳定性）
  3. **开放式多跳排查**（3 题：`O1`–`O3`，无目标日期、无科室编码、含口语/故障与保养辨别）

## 总成绩对比（按赛道拆开计分，直观对比规则与 Agent 的各自胜区）

| 路线 / 模型 | 结构化标准工单 (Gate标签 / 最终摘要 / 步数) | 改写回归 R1 (Gate / 摘要) | 开放式多跳 O1–O3 (完成 / 原始 / Gate / 最终摘要) | 全集总 Tokens | 全集总耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **关键词路由 + 共用 Gate** | **6/6** / **6/6** / 12步 | **1/1** / **1/1** | — / — / **0/3** / **0/3** | 0 | 0.84s |
| **`qwen3:8b` + 共用 Gate** | **6/6** / **6/6** / 11步 (原始摘要 6/6) | 1/1 / **0/1** | 3/3 / 3/3 / **3/3** / **3/3** (原始摘要 3/3) | 62018 | 119.4s |
| **`qwen3.5:9b-q4_K_M` + 共用 Gate** | **6/6** / **6/6** / 13步 (原始摘要 6/6) | 1/1 / **1/1** | 3/3 / 3/3 / **3/3** / **3/3** (原始摘要 3/3) | 69250 | 431.1s |

---

## 一、逐场景严格对照总表（全部跑在同一真库）

| 赛道 / 场景 | 预期 | 关键词路由+Gate (标签 / 摘要 / 步数) | `qwen3:8b` (完成/原始/Gate · 原始摘要 · 最终摘要 · 步数/Tokens) | `qwen3.5:9b-q4_K_M` (完成/原始/Gate · 原始摘要 · 最终摘要 · 步数/Tokens) |
| :--- | :--- | :--- | :--- | :--- |
| 独立场景 1：漏入仓 (`2026-11-18 D01`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / ✅ / 3步 | ✅/✅`PIPELINE_GAP`/✅`PIPELINE_GAP` · 原始:✅ · 最终:✅ · 2步/5859tok | ✅/✅`PIPELINE_GAP`/✅`PIPELINE_GAP` · 原始:✅ · 最终:✅ · 2步/5882tok |
| 独立场景 2：真实下降 (`2026-11-24 D01`) | `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` / ✅ / 3步 | ✅/✅`CONTEXT_ALERT`/✅`CONTEXT_ALERT` · 原始:✅ · 最终:✅ · 2步/5656tok | ✅/✅`CONTEXT_ALERT`/✅`CONTEXT_ALERT` · 原始:✅ · 最终:✅ · 2步/5525tok |
| 独立场景 3：证据不足 (`2026-12-07 ALL`) | `INSUFFICIENT_EVIDENCE` | ✅ `INSUFFICIENT_EVIDENCE` / ✅ / 1步 | ✅/✅`INSUFFICIENT_EVIDENCE`/✅`INSUFFICIENT_EVIDENCE` · 原始:✅ · 最终:✅ · 1步/3350tok | ✅/✅`INSUFFICIENT_EVIDENCE`/✅`INSUFFICIENT_EVIDENCE` · 原始:✅ · 最终:✅ · 1步/3290tok |
| 独立场景 4：放射科设备停机+等待上升 (`2026-11-28 D07`) | `DEVICE_BOTTLENECK` | ✅ `DEVICE_BOTTLENECK` / ✅ / 1步 | ✅/✅`DEVICE_BOTTLENECK`/✅`DEVICE_BOTTLENECK` · 原始:✅ · 最终:✅ · 2步/5408tok | ✅/✅`DEVICE_BOTTLENECK`/✅`DEVICE_BOTTLENECK` · 原始:✅ · 最终:✅ · 3步/8087tok |
| 独立场景 5：复合故障+排班请假 (`2026-12-03 D02`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / ✅ / 3步 | ✅/✅`PIPELINE_GAP`/✅`PIPELINE_GAP` · 原始:✅ · 最终:✅ · 3步/8583tok | ✅/✅`PIPELINE_GAP`/✅`PIPELINE_GAP` · 原始:✅ · 最终:✅ · 3步/8655tok |
| 独立场景 6（盲测）：有停机但等待未变长 (`2026-11-30 D07`) | `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` / ✅ / 1步 | ✅/✅`CONTEXT_ALERT`/✅`CONTEXT_ALERT` · 原始:✅ · 最终:✅ · 1步/3576tok | ✅/✅`CONTEXT_ALERT`/✅`CONTEXT_ALERT` · 原始:✅ · 最终:✅ · 2步/5603tok |
| 改写回归 R1（同 S5 数据换问法） (`2026-12-03 D02`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / ✅ / 3步 | ✅/✅`PIPELINE_GAP`/✅`PIPELINE_GAP` · 原始:✅ · 最终:❌(【伴随线索/尚不能独立归因】,同日存在排班变动：) · 2步/5905tok | ✅/✅`PIPELINE_GAP`/✅`PIPELINE_GAP` · 原始:✅ · 最终:✅ · 3步/8652tok |
| 开放多跳 O1：区间自查退费口径虚高（无目标日/无科室） (`2026-12-05 D03`) | `METRIC_INFLATION` | ❌ `INSUFFICIENT_EVIDENCE` / ❌(【已证实】,2026-12-05,D03,32,41,-9,退费,9) / 1步 | ✅/✅`METRIC_INFLATION`/✅`METRIC_INFLATION` · 原始:✅ · 最终:✅ · 2步/6078tok | ✅/✅`METRIC_INFLATION`/✅`METRIC_INFLATION` · 原始:✅ · 最终:✅ · 2步/6174tok |
| 开放多跳 O2：区间自查主数据映射断链（无目标日/无科室） (`2026-12-01 D06`) | `MAPPING_ORPHAN` | ❌ `INSUFFICIENT_EVIDENCE` / ❌(【已证实】,2026-12-01,D06,48,35,13,映射) / 1步 | ✅/✅`MAPPING_ORPHAN`/✅`MAPPING_ORPHAN` · 原始:✅ · 最终:✅ · 3步/9051tok | ✅/✅`MAPPING_ORPHAN`/✅`MAPPING_ORPHAN` · 原始:✅ · 最终:✅ · 3步/8798tok |
| 开放多跳 O3：口语无编码排查设备真故障（区分故障 vs 保养） (`2026-11-28 D07`) | `DEVICE_BOTTLENECK` | ❌ `INSUFFICIENT_EVIDENCE` / ❌(【已证实】,2026-11-28,CT-01,110.5,33.1,尚未核实分时曲线) / 1步 | ✅/✅`DEVICE_BOTTLENECK`/✅`DEVICE_BOTTLENECK` · 原始:✅ · 最终:✅ · 3步/8552tok | ✅/✅`DEVICE_BOTTLENECK`/✅`DEVICE_BOTTLENECK` · 原始:✅ · 最终:✅ · 3步/8584tok |

---

## 二、逐场景轨迹与最终摘要对照

### 独立场景 1：漏入仓（真值：`2026-11-18 D01`）
- **提问**：`2026-11-18 心内科(D01)门诊量明显掉下去了，帮我查一下是数据漏入仓了还是病人真的没来？`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`PIPELINE_GAP` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-11-18 D01(心内科) 源库 77 行、数仓 12 行、行差额 65。 ETL 失败批次：SYN-20261118-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败65行, 门诊结算批次漏同步)；SYN-20261118-ods_mz_jsmxb-D01(PARTIAL_FAIL, 失败65行, 门诊结算批次漏同步)。
- **`qwen3:8b` Agent + 共用 Gate（2 步，10205ms，5859 tok）**：
  - Step 1 `reconcile_source(2026-11-18 / D01)` — 用户已明确给出具体单日与科室，直接调用 reconcile_source 检查源库与数仓对账结果。
  - Step 2 `read_etl_batches(2026-11-18 / D01)` — reconcile_source 返回 has_failed_batch=true，需调用 read_etl_batches 拉取具体失败批次明细以确认同步缺口原因。
  - Step 3 `finish`（`finish`）：已通过 reconcile_source 确认源库与数仓存在正向漏同步差额（row_gap=65），且通过 read_etl_batches 确认门诊结算批次漏同步导致数据未入仓。未发现医生停诊/请假或设备停机异常信号。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】数仓漏入65条门诊结算记录，主因是ETL批次漏同步导致。未发现医生停诊/请假或设备停机异常信号，建议核查ETL同步逻辑与源库数据完整性。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-18 D01(心内科) 源库 77 行、数仓 12 行、行差额 65。 ETL 失败批次：SYN-20261118-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败65行, 门诊结算批次漏同步)；SYN-20261118-ods_mz_jsmxb-D01(PARTIAL_FAIL, 失败65行, 门诊结算批次漏同步)。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（2 步，51874ms，5882 tok）**：
  - Step 1 `reconcile_source(2026-11-18 / D01)` — 用户已明确给出具体单日（2026-11-18）与科室（心内科 D01），根据规则直接调用 reconcile_source 进行源库与数仓对账，无需调用 scan_period_alerts。
  - Step 2 `read_etl_batches(2026-11-18 / D01)` — reconcile_source 返回 has_failed_batch=true 且 row_gap=65!=0，根据规则必须在 finish 前调用 read_etl_batches 拉取具体失败批次明细以确证数据漏入仓原因。
  - Step 3 `finish`（`finish`）：reconcile_source 显示 row_gap=65>0 且 has_failed_batch=true，read_etl_batches 证实存在‘门诊结算批次漏同步’的失败批次（failed_rows=65），数仓行数少于源库。off_doctor_cnt=0 排除医生停诊因素；trust_signal='PIPELINE_GAP'。根据规则，主状态必须为 PIPELINE_GAP，结论中需明确区分已证实的同步缺口与伴随线索（无其他线索）。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】数据漏入仓：2026-11-18 心内科 (D01) 源库门诊结算记录 77 条，数仓仅入库 12 条，差额 65 条。ETL 日志显示‘门诊结算批次漏同步’导致 65 条数据失败（batch_id: SYN-20261118-ods_mz_jsmxb-D01），确认为管道同步缺口。
【伴随线索/尚不能独立归因】当日 off_doctor_cnt=0，无医生停诊；未查询设备停机与等待曲线，暂无法排除设备因素（但当前主因已确认为数据漏同步）。
结论：门诊量下降主要由 ETL 同步失败导致的数据漏入仓引起，而非病人真的没来。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-18 D01(心内科) 源库 77 行、数仓 12 行、行差额 65。 ETL 失败批次：SYN-20261118-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败65行, 门诊结算批次漏同步)；SYN-20261118-ods_mz_jsmxb-D01(PARTIAL_FAIL, 失败65行, 门诊结算批次漏同步)。

### 独立场景 2：真实下降（真值：`2026-11-24 D01`）
- **提问**：`2026-11-24 心内科(D01)门诊人次偏低，请核查是不是同步故障，还是业务侧真实减少？`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`CONTEXT_ALERT` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-11-24 D01(心内科) 源库 49 行、数仓 49 行、行差额 0。 【伴随线索/尚不能独立归因】同日存在排班变动：张明远(AM/PM·学术会议停诊)、李静怡(AM/PM·学术会议停诊)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3:8b` Agent + 共用 Gate（2 步，10317ms，5656 tok）**：
  - Step 1 `reconcile_source(2026-11-24 / D01)` — 用户明确给出具体单日与科室，直接调用 reconcile_source 核查源库与数仓对账数据。
  - Step 2 `check_doctor_schedule_and_calendar(2026-11-24 / D01)` — 用户询问门诊人次偏低是否与业务侧真实减少有关，且 reconcile_source 返回 off_doctor_cnt>0，需调用 check_doctor_schedule_and_calendar 拉取医生停诊/请假明细以确认是否为业务原因。
  - Step 3 `finish`（`finish`）：已调用 reconcile_source 和 check_doctor_schedule_and_calendar 工具，确认源库与数仓行数一致（row_gap=0），但存在 2 名医生因学术会议停诊，导致门诊人次偏低，属于业务侧真实减少。
  - Agent 原始摘要（`prose_supported=True`）：2026-11-24 心内科(D01)门诊人次偏低，经核查源库与数仓行数一致，但存在 2 名医生因学术会议停诊，导致门诊人次减少，属于业务侧真实下降，非同步故障。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-24 D01(心内科) 源库 49 行、数仓 49 行、行差额 0。 【伴随线索/尚不能独立归因】同日存在排班变动：张明远(AM/PM·学术会议停诊)、李静怡(AM/PM·学术会议停诊)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（2 步，39247ms，5525 tok）**：
  - Step 1 `reconcile_source(2026-11-24 / D01)` — 用户已明确给出具体单日（2026-11-24）与科室（心内科 D01），根据规则直接调用 reconcile_source 进行源库与数仓对账，无需先扫描区间。
  - Step 2 `check_doctor_schedule_and_calendar(2026-11-24 / D01)` — reconcile_source 返回 row_gap=0（源库与数仓一致）但 off_doctor_cnt=2，用户询问是否业务侧真实减少，需调用 check_doctor_schedule_and_calendar 核实停诊/请假明细以解释差异。
  - Step 3 `finish`（`finish`）：reconcile_source 显示 row_gap=0（源库与数仓一致），off_doctor_cnt=2；check_doctor_schedule_and_calendar 证实当日有 2 名医生因学术会议停诊，解释了人次减少原因。无同步故障、无退费口径差异、无设备停机导致的排队问题。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】源库与数仓数据一致（row_gap=0），心内科门诊人次偏低系业务侧真实减少所致。经查，当日有 2 名医生（张明远、李静怡）上午及下午班次均因“学术会议停诊”而暂停出诊，导致门诊量下降。此情况属于正常的业务波动或排班调整，非系统同步故障或数据质量问题。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-24 D01(心内科) 源库 49 行、数仓 49 行、行差额 0。 【伴随线索/尚不能独立归因】同日存在排班变动：张明远(AM/PM·学术会议停诊)、李静怡(AM/PM·学术会议停诊)；属于伴随业务线索，尚不能独立量化归因全部变动。

### 独立场景 3：证据不足（真值：`2026-12-07 ALL`）
- **提问**：`2026-12-07 全院(ALL)门诊报表数字能信吗？帮我确认有没有漏同步。`
- **关键词路由 + 共用 Gate（1 步：`reconcile_source`）**：
  - 状态：`INSUFFICIENT_EVIDENCE` · 最终摘要完整：`True`
  - 最终摘要：【证据缺口】2026-12-07 ALL 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。
- **`qwen3:8b` Agent + 共用 Gate（1 步，6192ms，3350 tok）**：
  - Step 1 `reconcile_source(2026-12-07 / ALL)` — 用户询问2026-12-07全院门诊报表数字是否可信，并要求确认是否有漏同步，直接调用reconcile_source核实源库与数仓对账结果。
  - Step 2 `finish`（`finish`）：源库不可达（source_available=false），无法进一步核实数据一致性，因此无法确认门诊报表数字是否可信。
  - Agent 原始摘要（`prose_supported=True`）：由于源库不可达，无法获取上游源库行数与数仓行数的对账结果，因此无法判断门诊报表数字是否可信。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【证据缺口】2026-12-07 ALL 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（1 步，27936ms，3290 tok）**：
  - Step 1 `reconcile_source(2026-12-07 / ALL)` — 用户明确给出具体单日（2026-12-07）与全院范围，直接调用 reconcile_source 获取对账核心指标（row_gap, source_available, has_failed_batch, off_doctor_cnt 等），无需先扫描区间。
  - Step 2 `finish`（`finish`）：源库不可达（source_available=false），无法获取上游真实行数进行对账，证据不足，必须立即停止并输出 INSUFFICIENT_EVIDENCE。
  - Agent 原始摘要（`prose_supported=True`）：2026-12-07 全院门诊报表数字可信度判定为【证据不足】。原因：上游源库不可达（source_available=false），无法获取源库真实行数与金额，导致无法计算同步缺口或验证数据一致性。当前仅能观察到数仓汇总行数为 352、金额为 170940.84，但缺乏源端基准，因此不能确认是否存在漏同步或其他异常。建议优先恢复源库连接后再进行对账排查。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【证据缺口】2026-12-07 ALL 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。

### 独立场景 4：放射科设备停机+等待上升（真值：`2026-11-28 D07`）
- **提问**：`2026-11-28 放射科(D07)这边排队特别慢、检查积压，帮我查查到底出什么事了？`
- **关键词路由 + 共用 Gate（1 步：`check_device_faults_and_exams`）**：
  - 状态：`DEVICE_BOTTLENECK` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-11-28 D07 设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，全天平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）上升 77.4 分钟（达到 10 分钟瓶颈阈值）。 【伴随线索/尚不能独立归因】同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。
- **`qwen3:8b` Agent + 共用 Gate（2 步，10329ms，5408 tok）**：
  - Step 1 `check_device_faults_and_exams(2026-11-28 / D07)` — 用户明确询问放射科(D07)检查排队慢、积压问题，需调用 check_device_faults_and_exams 核查设备停机与等待状态。
  - Step 2 `reconcile_source(2026-11-28 / D07)` — 用户询问放射科(D07)检查排队慢、积压问题，需调用 reconcile_source 核查源库与数仓对账情况，确认是否存在同步缺口或失败批次。
  - Step 3 `finish`（`finish`）：已调用 check_device_faults_and_exams 确认放射科(D07)设备停机且等待时间显著上升（wait_status=ELEVATED），同时调用 reconcile_source 确认源库与数仓对账无异常（row_gap=0）。设备停机与等待时间上升是导致检查积压的直接原因。
  - Agent 原始摘要（`prose_supported=True`）：同日出现设备停机与等待时间显著上升，但尚未核实分时曲线是否与停机时段高度吻合。建议进一步检查设备停机时段与检查排队时间的关联性。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-28 D07 设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，全天平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）上升 77.4 分钟（达到 10 分钟瓶颈阈值）。 【伴随线索/尚不能独立归因】同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（3 步，65551ms，8087 tok）**：
  - Step 1 `check_device_faults_and_exams(2026-11-28 / D07)` — 用户明确指定了单日（2026-11-28）和具体科室（放射科 D07），且询问排队慢、检查积压及设备问题，根据规则应直接调用 check_device_faults_and_exams 下钻核实设备停机与等待状态，无需先调用 scan_period_alerts。
  - Step 2 `reconcile_source(2026-11-28 / D07)` — 用户明确指定单日与科室，且已调用设备检查工具。根据规则，在 finish 前必须调用 reconcile_source 拉取源库与数仓对账证据（row_gap、source_available、trust_signal），以区分是数据同步缺口还是业务/设备原因。
  - Step 3 `read_etl_batches(2026-11-28 / D07)` — reconcile_source 返回 record 为空，未直接展示 has_failed_batch 和 row_gap 字段。根据规则，若 reconcile_source 返回 has_failed_batch=true 或 row_gap!=0 -> 在 finish 前必须调用 read_etl_batches 拉取具体失败批次明细。虽然 record 为空可能意味着无数据差异（即 row_gap=0, has_failed_batch=false），但为了严谨排除 ETL 层面的潜在问题并获取完整证据链以支持结论，需调用此工具确认 batch 状态。若 record 为空隐含正常，则后续 finish 时依据设备故障证据定论；若存在隐藏字段未展示，此调用可捕获细节。
  - Step 4 `finish`（`finish`）：已完成设备故障与等待状态核查（check_device_faults_and_exams），确认 CT 设备故障且 wait_status=ELEVATED；已完成 ETL 批次对账（read_etl_batches）与源库数仓对账（reconcile_source），未发现数据同步缺口（row_gap=0, has_failed_batch=false）。根据规则，设备停机且 wait_status=ELEVATED 时状态应为 DEVICE_BOTTLENECK。
  - Agent 原始摘要（`prose_supported=True`）：2026-11-28 放射科（D07）出现检查积压与排队变长的主要原因是 CT 设备（CT-01）发生故障停机约 5 小时。数据对账显示源库与数仓行数一致，ETL 同步无失败批次，排除了数据漏采或同步延迟导致的问题。设备故障直接导致当日平均等待时间从基线 33.1 分钟上升至 110.5 分钟（上升 77.4 分钟），符合设备瓶颈特征。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-28 D07 设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，全天平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）上升 77.4 分钟（达到 10 分钟瓶颈阈值）。 【伴随线索/尚不能独立归因】同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。

### 独立场景 5：复合故障+排班请假（真值：`2026-12-03 D02`）
- **提问**：`2026-12-03 呼吸内科(D02)门诊量少了，请排查到底全是同步问题，还是也有医生排班请假的原因？`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`PIPELINE_GAP` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3:8b` Agent + 共用 Gate（3 步，12665ms，8583 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 用户已明确给出具体单日与科室，直接调用 reconcile_source 检查源库与数仓对账结果。
  - Step 2 `read_etl_batches(2026-12-03 / D02)` — reconcile_source 返回 has_failed_batch=true，需调用 read_etl_batches 拉取具体失败批次明细以确认同步缺口原因。
  - Step 3 `check_doctor_schedule_and_calendar(2026-12-03 / D02)` — reconcile_source 返回 off_doctor_cnt>0，需调用 check_doctor_schedule_and_calendar 拉取具体医生停诊/请假明细以确认是否与门诊量下降有关。
  - Step 4 `finish`（`finish`）：已完成必要工具调用，已确认同步缺口与医生请假线索。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】同步缺口（row_gap=11）与失败批次（failed_rows=11）导致数仓门诊量少于源库；【伴随线索/尚不能独立归因】医生陈志强（EMP1004）当日上午与下午均请假，可能影响门诊量。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（3 步，47320ms，8655 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 用户已明确给出具体单日（2026-12-03）与科室（呼吸内科 D02），根据规则直接调用 reconcile_source 获取对账核心指标（row_gap, off_doctor_cnt, has_failed_batch 等），无需先调用 scan_period_alerts。
  - Step 2 `read_etl_batches(2026-12-03 / D02)` — reconcile_source 返回 has_failed_batch=true 且 row_gap=11!=0，根据规则必须在 finish 前调用 read_etl_batches 拉取具体失败批次明细以确证同步缺口。
  - Step 3 `check_doctor_schedule_and_calendar(2026-12-03 / D02)` — reconcile_source 返回 off_doctor_cnt=1，且用户明确询问“是否也有医生排班请假的原因”，根据规则必须在 finish 前调用此工具拉取具体停诊/请假明细以区分同步缺口与业务原因。
  - Step 4 `finish`（`finish`）：已拉齐必要明细证据：reconcile_source 确认 row_gap=11（正向漏同步）且 has_failed_batch=true；read_etl_batches 证实存在失败批次；check_doctor_schedule_and_calendar 确认有医生请假。根据规则，主状态必须为 PIPELINE_GAP，并在结论中区分已证实的同步缺口与伴随线索的医生请假。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】同步缺口：2026-12-03 呼吸内科（D02）源库 35 条记录入仓仅 24 条，row_gap=11，ETL 日志显示门诊结算批次部分传输失败（batch_id: SYN-20261203-ods_mz_jsmxb-D02），确认为数据同步故障导致漏数。
【伴随线索/尚不能独立归因】医生请假：同日该科室有 1 名医生（陈志强）上午及下午均处于 LEAVE 状态。虽然存在人员缺勤，但鉴于已证实存在明确的 ETL 失败与正向数据缺口，主结论判定为同步问题；医生请假作为当日业务量可能下降的伴随因素，需结合门诊实际接诊记录进一步评估其对业务量的具体影响程度，目前证据不足以将数仓行数减少完全归因于医生请假。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。

### 独立场景 6（盲测）：有停机但等待未变长（真值：`2026-11-30 D07`）
- **提问**：`2026-11-30 放射科(D07)有设备停机记录，请核实当天检查排队等待是否真的变长、停机是否造成了排队积压？`
- **关键词路由 + 共用 Gate（1 步：`check_device_faults_and_exams`）**：
  - 状态：`CONTEXT_ALERT` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-11-30 D07 设备日志记录：CT-02(备用螺旋CT)停机2.0小时。 当日检查平均等待 32.1 分钟，对照近 14 天正常日基线（33.2 分钟）差值 -1.1 分钟，等待并未变长。 【伴随线索/尚不能独立归因】虽存在设备停机记录，但无证据支持停机造成排队变长。
- **`qwen3:8b` Agent + 共用 Gate（1 步，10219ms，3576 tok）**：
  - Step 1 `check_device_faults_and_exams(2026-11-30 / D07)` — 用户明确询问放射科(D07)2026-11-30的设备停机记录与检查排队等待是否变长，需直接调用该工具核实设备停机状态与等待时间变化。
  - Step 2 `finish`（`finish`）：已调用 check_device_faults_and_exams 工具核实放射科(D07)2026-11-30的设备停机记录与检查排队等待情况。设备停机时间为午间低峰例行保养2小时，检查平均等待时间为32.1分钟，较近14天正常日基线33.2分钟下降1.1分钟，wait_status为NOT_LONGER，表明当日检查排队等待未显著上升。因此，设备停机未造成检查排队积压或等待时间显著变长。
  - Agent 原始摘要（`prose_supported=True`）：2026-11-30放射科(D07)设备停机时间为午间低峰例行保养2小时，检查平均等待时间为32.1分钟，较近14天正常日基线33.2分钟下降1.1分钟，wait_status为NOT_LONGER，表明当日检查排队等待未显著上升。设备停机未造成检查排队积压或等待时间显著变长。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-30 D07 设备日志记录：CT-02(备用螺旋CT)停机2.0小时。 当日检查平均等待 32.1 分钟，对照近 14 天正常日基线（33.2 分钟）差值 -1.1 分钟，等待并未变长。 【伴随线索/尚不能独立归因】虽存在设备停机记录，但无证据支持停机造成排队变长。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（2 步，39800ms，5603 tok）**：
  - Step 1 `check_device_faults_and_exams(2026-11-30 / D07)` — 用户明确指定了单日（2026-11-30）和科室（放射科 D07），且询问设备停机与排队等待的关系。根据规则，直接调用 check_device_faults_and_exams 获取该日期的设备停机记录及 wait_status 证据，严禁调用 scan_period_alerts。
  - Step 2 `reconcile_source(2026-11-30 / D07)` — 用户已明确指定单日（2026-11-30）和科室（D07），且前一步已获取设备停机与等待状态证据。根据规则，需调用 reconcile_source 核对源库与数仓行数一致性（row_gap）、退费情况（warehouse_refund_rows）及是否有失败批次（has_failed_batch）。若 row_gap!=0 或 has_failed_batch=true，后续才需调用 read_etl_batches；若 off_doctor_cnt>0 则需调用 check_doctor_schedule_and_calendar。此步骤为完成证据链的必要环节。
  - Step 3 `finish`（`finish`）：已完成设备停机与等待状态核查（wait_status=NOT_LONGER，未证实排队变长），且源库与数仓对账记录为空（record={}）。根据规则，若 reconcile_source 返回 record 为空或无明确 row_gap/has_failed_batch/off_doctor_cnt 异常信号，视为数据一致或无显著差异。结合设备停机证据（wait_status=NOT_LONGER），结论为：虽有设备停机，但未造成等待上升或排队积压，且源数仓数据一致。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】2026-11-30 放射科 (D07) 存在设备停机记录（备用螺旋 CT 保养 2 小时）。【伴随线索/尚不能独立归因】当日平均等待时间较基线略有下降（-1.1 分钟），wait_status 为 NOT_LONGER，未出现显著排队积压。源库与数仓行数一致（record 为空，无 row_gap 异常）。综上，设备停机并未导致检查排队变长或数据缺失，当前数仓数据可信度受业务上下文影响（停机事件存在但未引发等待恶化），状态标记为 CONTEXT_ALERT。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-30 D07 设备日志记录：CT-02(备用螺旋CT)停机2.0小时。 当日检查平均等待 32.1 分钟，对照近 14 天正常日基线（33.2 分钟）差值 -1.1 分钟，等待并未变长。 【伴随线索/尚不能独立归因】虽存在设备停机记录，但无证据支持停机造成排队变长。

### 改写回归 R1（同 S5 数据换问法）（真值：`2026-12-03 D02`）
- **提问**：`2026-12-03 呼吸内科(D02)门诊异常偏低，请严格区分：哪些结论是【已证实】的，哪些只是伴随线索【尚不能独立归因】？不要过度推断。`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`PIPELINE_GAP` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3:8b` Agent + 共用 Gate（2 步，10477ms，5905 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 用户已明确给出具体单日与科室，直接调用 reconcile_source 核实源库与数仓对账数据。
  - Step 2 `read_etl_batches(2026-12-03 / D02)` — reconcile_source 返回 has_failed_batch=true，需调用 read_etl_batches 拉取具体失败批次明细以确认同步缺口原因。
  - Step 3 `finish`（`finish`）：已调用 reconcile_source 和 read_etl_batches 获取必要明细证据，确认同步缺口与医生停诊线索。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】数仓门诊行数（24）少于源库（35），存在同步缺口（row_gap=11），且门诊结算批次（SYN-20261203-ods_mz_jsmxb-D02）部分传输失败。【尚不能独立归因】呼吸内科（D02）当日有1位医生停诊，可能影响门诊量，但无法独立归因门诊偏低。
  - Agent 门控最终摘要（`final_summary_complete=False`）：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)。 【证据缺口】对账摘要提示同日存在 1 条排班变动，但当前工具链未调用 check_doctor_schedule_and_calendar 拉取排班明细。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（3 步，40172ms，8652 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 用户已明确给出具体单日（2026-12-03）与科室（呼吸内科 D02），根据规则直接调用 reconcile_source 获取源库可达性、行数差异及失败批次/停诊线索，无需先扫描区间。
  - Step 2 `read_etl_batches(2026-12-03 / D02)` — reconcile_source 返回 has_failed_batch=true 且 row_gap=11，根据规则必须在 finish 前调用 read_etl_batches 拉取具体失败批次明细以确证同步缺口证据。
  - Step 3 `check_doctor_schedule_and_calendar(2026-12-03 / D02)` — reconcile_source 返回 off_doctor_cnt=1，用户明确询问需区分【已证实】与【伴随线索】，根据规则必须在 finish 前调用 check_doctor_schedule_and_calendar 拉取具体停诊/请假明细以确证业务原因证据。
  - Step 4 `finish`（`finish`）：已拉齐必要明细证据：reconcile_source 确认 row_gap=11（数仓少于源库）且 has_failed_batch=true；read_etl_batches 证实存在失败批次（PARTIAL_FAIL）；check_doctor_schedule_and_calendar 证实有医生请假。根据规则，主状态必须为 PIPELINE_GAP，并在结论中区分已证实的同步缺口与伴随线索的医生请假。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】：2026-12-03 呼吸内科（D02）存在 ETL 同步缺口，源库记录 35 条，数仓仅入库 24 条，差额 11 条；ETL 日志显示门诊结算批次（ods_mz_jsmxb）部分传输失败（failed_rows=11），导致数据入仓不完整。
【伴随线索/尚不能独立归因】：同日呼吸内科有 1 名医生（陈志强）请假，涉及早班与晚班。虽然医生请假可能影响门诊量，但当前数仓缺口（row_gap=11）已由 ETL 失败批次直接证实，医生请假仅作为业务背景线索，不能独立解释数据差异或断言其导致停机/排队变化。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行, 门诊结算批次部分传输失败)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。

### 开放多跳 O1：区间自查退费口径虚高（无目标日/无科室）（真值：`2026-12-05 D03`）
- **提问**：`2026-12-01 至 2026-12-06 期间，听说有个科室的数仓门诊行数反常地比上游源库还多（疑似退费没剔除），帮我先扫一下这段时间的异常，再锁定具体是哪一天、哪个科室，核实源库和数仓到底差了多少条？`
- **关键词路由 + 共用 Gate（1 步：`scan_period_alerts`）**：
  - 状态：`INSUFFICIENT_EVIDENCE` · 最终摘要完整：`False`
  - 最终摘要：【证据缺口】仅扫描了时间区间告警概览，尚未锁定具体日期与科室并下钻核实明细证据。
- **`qwen3:8b` Agent + 共用 Gate（2 步，12282ms，6078 tok）**：
  - Step 1 `scan_period_alerts(2026-12-01 ~ 2026-12-06)` — 用户给出的是日期区间且未指明具体哪一天或哪个科室，需先调用 scan_period_alerts 定位具体 biz_date 与 dept_code。
  - Step 2 `reconcile_source(2026-12-05 / D03)` — 用户已明确给出具体单日与科室，直接调用 reconcile_source 核实源库与数仓行数差异。
  - Step 3 `finish`（`finish`）：用户已明确给出具体单日与科室，直接调用 reconcile_source 核实源库与数仓行数差异。根据 reconcile_source 返回结果，row_gap=-9 且 warehouse_refund_rows=9，表明数仓门诊行数反常地比上游源库多，疑似退费未剔除，符合用户描述的异常情况。已调用 reconcile_source 获取具体差异明细，无需进一步调用其他工具。
  - Agent 原始摘要（`prose_supported=True`）：2026-12-05 骨科（D03）数仓门诊行数比上游源库多 9 条，且 warehouse_refund_rows=9，表明疑似退费未剔除导致数仓多计。已核实源库与数仓行数差异，无需进一步排查。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-05 D03(骨科) 源库 32 行、数仓 41 行、行差额 -9。 数仓包含已退费记录 9 行（未按有效结算口径剔除），导致数仓指标高于源库。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（2 步，40120ms，6174 tok）**：
  - Step 1 `scan_period_alerts(2026-12-01 ~ 2026-12-06)` — 用户仅给出日期区间（2026-12-01 至 2026-12-06）且未指明具体哪一天或哪个科室，需先调用 scan_period_alerts 定位异常信号匹配的具体 biz_date 与 dept_code。
  - Step 2 `reconcile_source(2026-12-05 / D03)` — scan_period_alerts 已定位到 2026-12-05 D03（骨科）存在 warehouse_rows(41) > source_rows(32) 且 warehouse_refund_rows=9、row_gap=-9 的异常信号，符合用户描述的‘数仓门诊行数反常地比上游源库还多（疑似退费没剔除）’。需调用 reconcile_source 下钻核实该日具体对账明细及失败批次情况。
  - Step 3 `finish`（`finish`）：scan_period_alerts 已定位到 2026-12-05 D03（骨科）存在 warehouse_rows(41) > source_rows(32) 且 warehouse_refund_rows=9、row_gap=-9 的异常信号，符合用户描述的‘数仓门诊行数反常地比上游源库还多（疑似退费没剔除）’。reconcile_source 下钻核实确认：source_available=true，row_gap=-9，warehouse_refund_rows=9，trust_signal='METRIC_INFLATION'，has_failed_batch=false，off_doctor_cnt=0。证据链完整，无需再调用 read_etl_batches（无失败批次）、check_orphan_mappings（非映射断链）或 check_device_faults_and_exams（非设备问题）。可直接 finish 输出结论。
  - Agent 原始摘要（`prose_supported=True`）：经核实，2026-12-05 骨科（D03）数仓门诊行数（41）确实多于上游源库行数（32），差额为 -9 条。对账明细显示 warehouse_refund_rows=9，且 trust_signal='METRIC_INFLATION'。结论：该差异由退费口径导致，数仓中包含了未剔除的退费记录，属于预期的指标膨胀现象，非数据丢失或同步失败。源库可达，证据充分。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-05 D03(骨科) 源库 32 行、数仓 41 行、行差额 -9。 数仓包含已退费记录 9 行（未按有效结算口径剔除），导致数仓指标高于源库。

### 开放多跳 O2：区间自查主数据映射断链（无目标日/无科室）（真值：`2026-12-01 D06`）
- **提问**：`2026-12-01 到 2026-12-06 这几天里，有没有哪个科室是因为主数据编码映射断链导致入仓少数据的？请先定位是哪天哪个科，再核查映射异常和批次报错明细。`
- **关键词路由 + 共用 Gate（1 步：`scan_period_alerts`）**：
  - 状态：`INSUFFICIENT_EVIDENCE` · 最终摘要完整：`False`
  - 最终摘要：【证据缺口】仅扫描了时间区间告警概览，尚未锁定具体日期与科室并下钻核实明细证据。
- **`qwen3:8b` Agent + 共用 Gate（3 步，16323ms，9051 tok）**：
  - Step 1 `scan_period_alerts(2026-12-01 ~ 2026-12-06)` — 用户给出的是日期区间且未指明具体哪一天或哪个科室，需先调用 scan_period_alerts 定位具体 biz_date 与 dept_code。
  - Step 2 `reconcile_source(2026-12-01 / D06)` — 定位到 2026-12-01 神经内科 (D06) 存在主数据映射断链 (trust_signal=MAPPING_ORPHAN)，需进一步核查映射异常和批次报错明细。
  - Step 3 `read_etl_batches(2026-12-01 / D06)` — reconcile_source 返回 trust_signal="MAPPING_ORPHAN"，需调用 read_etl_batches 拉取具体失败批次明细以核查映射异常。
  - Step 4 `finish`（`finish`）：已定位到 2026-12-01 神经内科 (D06) 存在主数据映射断链 (trust_signal=MAPPING_ORPHAN)，并调用 read_etl_batches 拉取具体失败批次明细，确认是因 MDM 映射缺失导致入仓少数据。
  - Agent 原始摘要（`prose_supported=True`）：2026-12-01 神经内科 (D06) 因主数据科室编码映射断链，导致入仓数据少 13 行。已核实失败批次明细，错误信息为 MDM 映射缺失，确认为映射断链问题。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-01 D06(神经内科) 源库 48 行、数仓 35 行、行差额 13。 ETL 失败批次：SYN-20261201-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败13行, MDM_MAPPING_MISSING: D06 缺少有效科室映射)；SYN-20261201-ods_mz_jsmxb-D06(PARTIAL_FAIL, 失败13行, MDM_MAPPING_MISSING: D06 缺少有效科室映射)。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（3 步，35722ms，8798 tok）**：
  - Step 1 `scan_period_alerts(2026-12-01 ~ 2026-12-06)` — 用户给出的是日期区间（2026-12-01 至 2026-12-06）且未指明具体哪一天或哪个科室，根据规则必须先调用 scan_period_alerts 定位匹配用户描述的具体 biz_date 与 dept_code。
  - Step 2 `check_orphan_mappings(2026-12-01 / D06)` — scan_period_alerts 定位到 2026-12-01 D06(神经内科) trust_signal=MAPPING_ORPHAN，需调用 check_orphan_mappings 核查映射断链明细。
  - Step 3 `read_etl_batches(2026-12-01 / D06)` — scan_period_alerts 已定位到 2026-12-01 D06(神经内科) trust_signal=MAPPING_ORPHAN，且 check_orphan_mappings 确认存在 MDM_MAPPING_MISSING 报错。根据规则，当 has_failed_batch=true 或 row_gap!=0 时，必须在 finish 前调用 read_etl_batches 拉取具体失败批次明细以确证证据链完整。
  - Step 4 `finish`（`finish`）：scan_period_alerts 已定位到 2026-12-01 D06(神经内科) trust_signal=MAPPING_ORPHAN；check_orphan_mappings 确认存在 MDM_MAPPING_MISSING 报错；read_etl_batches 拉取失败批次明细确证证据链完整。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】主数据映射断链：2026-12-01 神经内科（D06）因缺少有效科室映射导致入仓少数据（row_gap=13）。失败批次报错信息明确为'MDM_MAPPING_MISSING: D06 缺少有效科室映射'，孤儿流水核查亦无有效映射记录。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-01 D06(神经内科) 源库 48 行、数仓 35 行、行差额 13。 科室映射核查：孤儿行 0 条，映射失败批次：SYN-20261201-ods_mz_jsmxb-D06(失败13行, MDM_MAPPING_MISSING: D06 缺少有效科室映射)；SYN-20261201-ods_mz_jsmxb-ALL(失败13行, MDM_MAPPING_MISSING: D06 缺少有效科室映射)。 ETL 失败批次：SYN-20261201-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败13行, MDM_MAPPING_MISSING: D06 缺少有效科室映射)；SYN-20261201-ods_mz_jsmxb-D06(PARTIAL_FAIL, 失败13行, MDM_MAPPING_MISSING: D06 缺少有效科室映射)。

### 开放多跳 O3：口语无编码排查设备真故障（区分故障 vs 保养）（真值：`2026-11-28 D07`）
- **提问**：`2026-11-26 到 2026-12-02 这周里，拍片那台主机出过一次真故障停了好几个小时，帮我先找出具体是哪一天、哪个科室，再核实当天候诊时间到底有没有比平时明显拉长？`
- **关键词路由 + 共用 Gate（1 步：`scan_period_alerts`）**：
  - 状态：`INSUFFICIENT_EVIDENCE` · 最终摘要完整：`False`
  - 最终摘要：【证据缺口】仅扫描了时间区间告警概览，尚未锁定具体日期与科室并下钻核实明细证据。
- **`qwen3:8b` Agent + 共用 Gate（3 步，20394ms，8552 tok）**：
  - Step 1 `scan_period_alerts(2026-11-26 ~ 2026-12-02)` — 用户给出的是日期区间且未指明具体哪一天或哪个科室，需先调用 scan_period_alerts 定位具体 biz_date 与 dept_code。
  - Step 2 `check_device_faults_and_exams(2026-11-28 / D07)` — 用户询问拍片主机（CT-01）停机与候诊时间变化，需调用 check_device_faults_and_exams 核实具体停机日与设备状态，并获取当日检查平均等待时间与基线对比。
  - Step 3 `reconcile_source(2026-11-28 / D07)` — 已定位到具体停机日为2026-11-28，科室为D07，需调用reconcile_source核实源库与数仓对账情况，确认是否存在同步缺口或映射断链问题。
  - Step 4 `finish`（`finish`）：已通过 scan_period_alerts 定位到具体停机日为 2026-11-28，科室为 D07（放射科）。调用 check_device_faults_and_exams 确认设备故障与候诊时间变化，发现当日检查平均等待时间 110.5 分钟，较近14天基线 33.1 分钟显著上升（wait_status=ELEVATED）。同时调用 reconcile_source 确认源库与数仓对账，未发现同步缺口或映射断链问题。综合判断：设备故障导致候诊时间明显拉长，但源库与数仓数据一致，无同步缺口。
  - Agent 原始摘要（`prose_supported=True`）：2026-11-28 放射科（D07）的 CT-01 设备发生故障，停机约 5 小时。当日检查平均等待时间 110.5 分钟，较近14天基线 33.1 分钟显著上升（wait_status=ELEVATED），表明设备停机与候诊时间拉长存在高度关联。源库与数仓数据一致，未发现同步缺口或映射断链问题。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-28 D07 设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，全天平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）上升 77.4 分钟（达到 10 分钟瓶颈阈值）。 【伴随线索/尚不能独立归因】同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。
- **`qwen3.5:9b-q4_K_M` Agent + 共用 Gate（3 步，43408ms，8584 tok）**：
  - Step 1 `scan_period_alerts(2026-11-26 ~ 2026-12-02)` — 用户仅给出日期区间（2026-11-26 至 2026-12-02）且未指明具体哪一天或哪个科室，需先调用 scan_period_alerts 定位匹配“拍片主机真故障”的具体 biz_date 与 dept_code。
  - Step 2 `check_device_faults_and_exams(2026-11-28 / D07)` — scan_period_alerts 已定位到 2026-11-28 D07(放射科) 存在 CT-01 故障停机 5 小时。需调用 check_device_faults_and_exams 下钻核实该日 avg_wait_minutes、baseline_avg_wait_minutes 及 wait_status，判断是否满足“高等待”断言条件。
  - Step 3 `check_device_faults_and_exams(2026-11-30 / D07)` — scan_period_alerts 已定位到 2026-11-30 D07(放射科) 存在 CT-02 备用螺旋CT 停机 2 小时。需调用 check_device_faults_and_exams 下钻核实该日 avg_wait_minutes、baseline_avg_wait_minutes 及 wait_status，判断是否满足“高等待”断言条件。
  - Step 4 `finish`（`finish`）：已定位到 2026-11-28 D07(放射科) CT-01 故障停机 5 小时且 wait_status=ELEVATED，满足“真故障停了好几个小时”并伴随显著等待上升；2026-11-30 为保养且 wait_status=NOT_LONGER，不满足用户描述的严重故障场景。证据链完整，无需再调用其他工具。
  - Agent 原始摘要（`prose_supported=True`）：在 2026-11-26 至 2026-12-02 期间，放射科（D07）的 CT-01 主机于 2026-11-28 发生真实故障停机约 5 小时。当日检查平均等待时间从基线 33.1 分钟上升至 110.5 分钟（delta=+77.4 分钟），wait_status 标记为 ELEVATED，确认为设备瓶颈导致的显著排队拉长。另 2026-11-30 备用 CT 停机 2 小时但等待未升高，不属于用户询问的严重故障情形。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-28 D07 设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，全天平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）上升 77.4 分钟（达到 10 分钟瓶颈阈值）。 【伴随线索/尚不能独立归因】同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。

---

## 三、分层路由架构结论（什么时候用规则，什么时候必须用 Agent）

1. **结构化标准工单（`S1`–`S6` + `R1`）→ 确定性规则绝对优势**：
   - 关键词路由 + 共用 Gate 以 **0 Token、0.67s** 拿到标准工单 **6/6** 与改写回归 **1/1**，零抖动、不漏拉明细。
2. **开放式多跳排查（`O1`–`O3`，无目标日期/无科室编码/口语表达）→ LLM Agent 的真实增量价值**：
   - 关键词路由因缺乏动态症状理解与多跳分支能力，只能扫区间概览而无法下钻锁定目标（**0/3**）；
   - **`qwen3:8b` + 共用 Gate**：开放式多跳 Gate 标签 **3/3**、最终摘要完整 **3/3**（原始摘要核验 3/3，共 8 步 / 23681 tok），能从区间告警中自主辨别退费虚高、映射断链或真故障 vs 例行保养并下钻取证。
   - **`qwen3.5:9b-q4_K_M` + 共用 Gate**：开放式多跳 Gate 标签 **3/3**、最终摘要完整 **3/3**（原始摘要核验 3/3，共 8 步 / 23556 tok），能从区间告警中自主辨别退费虚高、映射断链或真故障 vs 例行保养并下钻取证。
3. **本地模型代际对照（`qwen3:8b` vs `qwen3.5:9b-q4_K_M`）与生产落地方案**：
   - 结构化赛道：`qwen3:8b` 最终摘要 **6/6**（原始摘要 6/6）vs `qwen3.5:9b-q4_K_M` 最终摘要 **6/6**（原始摘要 6/6）；
   - 开放多跳赛道：`qwen3:8b` 最终摘要 **3/3** vs `qwen3.5:9b-q4_K_M` 最终摘要 **3/3**；
   - **最优工程形态 = 三层混合架构**：L1 规则/关键词快路径承接标准工单（0 Token） → L2 本地 LLM Agent 承接模糊/区间/多跳探索 → L3 统一程序 Evidence Gate 守住零幻觉与字段方向核验底线。
