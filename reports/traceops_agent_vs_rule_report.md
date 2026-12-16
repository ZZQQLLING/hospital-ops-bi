# TraceOps 端到端真库对照报告 v3（同库 + 同工具 + 共用 Gate 严格 A/B）

- **同一真库**：PostgreSQL 17 独立评测库 `hospital_traceops_eval`（由 `hospital_traceops` 克隆 + 真实写入 1 条 B1 `CT-02` 2h 保养记录；业务库 `hospital_ops` 与基准库 `hospital_traceops` 均零污染）
- **受控变量**：两条路线调用**完全相同的只读 SQL 工具**与**完全相同的程序 Gate (`adjudicate_and_summarize`)**，唯一变量是 **确定性关键词路由 (0 Token)** vs **本机 Ollama `qwen3:8b` 自主选工具**
- **主数据口径**：严格对齐 `mdm_departments`（`D01`=心内科、`D02`=呼吸内科、`D03`=骨科、`D07`=放射科）
- **6 条独立场景总成绩**（另含 1 条改写回归 `R1`，单独计分不混入独立场景）：
  - **关键词路由 + 共用 Gate（0 Token）**：标签命中 **6/6**，最终摘要完整度 **6/6**，累计工具调用 **12 次**
  - **`qwen3:8b` Agent + 共用 Gate**：完成率 **6/6**，原始标签 **6/6**（不回填），Gate 标签 **6/6**，原始摘要核验 **5/6**，最终摘要完整度 **6/6**，累计工具调用 **10 次**，总 Token **23999**
- **改写回归 R1（同 S5 数据换问法，1 题）**：
  - 关键词路由 + 共用 Gate：标签 **1/1**，最终摘要完整度 **1/1**
  - `qwen3:8b` Agent + 共用 Gate：原始标签 **1/1**，Gate 标签 **1/1**，原始摘要核验 **1/1**，最终摘要完整度 **0/1**

---

## 一、共用 Gate 严格 A/B 总表（全部跑在同一真库）

| 场景 | 预期 | 关键词路由+Gate (标签 / 摘要完整 / 步数) | Agent 完成 / 原始标签 / Gate 标签 | Agent 原始摘要 | Agent 最终摘要完整 | Agent 工具链 / Tokens |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- |
| 独立场景 1：漏入仓 (`2026-11-18 D01`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / ✅ / 3步 | ✅ / ✅ `PIPELINE_GAP` / ✅ `PIPELINE_GAP` | ✅ | ✅ | `reconcile_source → read_etl_batches` (2步 / 4700 tok) |
| 独立场景 2：真实下降 (`2026-11-24 D01`) | `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` / ✅ / 3步 | ✅ / ✅ `CONTEXT_ALERT` / ✅ `CONTEXT_ALERT` | ❌(ungrounded_number:4) | ✅ | `reconcile_source → check_doctor_schedule_and_calendar` (2步 / 4416 tok) |
| 独立场景 3：证据不足 (`2026-12-07 ALL`) | `INSUFFICIENT_EVIDENCE` | ✅ `INSUFFICIENT_EVIDENCE` / ✅ / 1步 | ✅ / ✅ `INSUFFICIENT_EVIDENCE` / ✅ `INSUFFICIENT_EVIDENCE` | ✅ | ✅ | `reconcile_source` (1步 / 2526 tok) |
| 独立场景 4：放射科设备停机+等待上升 (`2026-11-28 D07`) | `DEVICE_BOTTLENECK` | ✅ `DEVICE_BOTTLENECK` / ✅ / 1步 | ✅ / ✅ `DEVICE_BOTTLENECK` / ✅ `DEVICE_BOTTLENECK` | ✅ | ✅ | `check_device_faults_and_exams` (1步 / 2672 tok) |
| 独立场景 5：复合故障+排班请假 (`2026-12-03 D02`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / ✅ / 3步 | ✅ / ✅ `PIPELINE_GAP` / ✅ `PIPELINE_GAP` | ✅ | ✅ | `reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar` (3步 / 7064 tok) |
| 独立场景 6（盲测）：有停机但等待未变长 (`2026-11-30 D07`) | `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` / ✅ / 1步 | ✅ / ✅ `CONTEXT_ALERT` / ✅ `CONTEXT_ALERT` | ✅ | ✅ | `check_device_faults_and_exams` (1步 / 2621 tok) |
| 改写回归 R1（同 S5 数据换问法） (`2026-12-03 D02`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / ✅ / 3步 | ✅ / ✅ `PIPELINE_GAP` / ✅ `PIPELINE_GAP` | ✅ | ❌(【伴随线索/尚不能独立归因】,同日存在排班变动：) | `reconcile_source → read_etl_batches` (2步 / 4684 tok) |

---

## 二、逐场景轨迹与最终摘要对照

### 独立场景 1：漏入仓（`2026-11-18 D01`）
- **提问**：`2026-11-18 心内科(D01)门诊量明显掉下去了，帮我查一下是数据漏入仓了还是病人真的没来？`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`PIPELINE_GAP` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-11-18 D01(心内科) 源库 77 行、数仓 12 行、行差额 65。 ETL 失败批次：SYN-20261118-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败65行)；SYN-20261118-ods_mz_jsmxb-D01(PARTIAL_FAIL, 失败65行)。
- **`qwen3:8b` Agent + 共用 Gate（2 步，33249ms，4700 tok）**：
  - Step 1 `reconcile_source(2026-11-18 / D01)` — 首先确认源库与数仓的对账状态，判断是否存在数据漏入仓或同步缺口。
  - Step 2 `read_etl_batches(2026-11-18 / D01)` — 对账结果显示存在失败批次（has_failed_batch=true）且同步缺口（row_gap=65），需拉取具体失败批次明细以确认数据漏入仓情况。
  - Step 3 `finish`（`finish`）：已通过 reconcile_source 确认源库与数仓存在同步缺口（row_gap=65）且存在失败批次（has_failed_batch=true），通过 read_etl_batches 确认门诊结算批次漏同步导致数据未成功加载。无需进一步调用其他工具。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】2026-11-18 心内科(D01)门诊量数据在数仓中缺失，原因系门诊结算批次漏同步导致数据未成功加载。当前状态为同步缺口，尚不能独立归因于医生停诊或设备停机。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-18 D01(心内科) 源库 77 行、数仓 12 行、行差额 65。 ETL 失败批次：SYN-20261118-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败65行)；SYN-20261118-ods_mz_jsmxb-D01(PARTIAL_FAIL, 失败65行)。

### 独立场景 2：真实下降（`2026-11-24 D01`）
- **提问**：`2026-11-24 心内科(D01)门诊人次偏低，请核查是不是同步故障，还是业务侧真实减少？`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`CONTEXT_ALERT` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-11-24 D01(心内科) 源库 49 行、数仓 49 行、行差额 0。 【伴随线索/尚不能独立归因】同日存在排班变动：张明远(AM/PM·学术会议停诊)、李静怡(AM/PM·学术会议停诊)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3:8b` Agent + 共用 Gate（2 步，13036ms，4416 tok）**：
  - Step 1 `reconcile_source(2026-11-24 / D01)` — 首先需要确认源库与数仓的对账状态，判断是否存在同步故障或业务真实减少。
  - Step 2 `check_doctor_schedule_and_calendar(2026-11-24 / D01)` — 根据 reconcile_source 返回的 off_doctor_cnt=2，需进一步确认是否有医生停诊或请假导致门诊人次减少。
  - Step 3 `finish`（`finish`）：已通过 reconcile_source 确认源库与数仓行数一致（row_gap=0），且通过 check_doctor_schedule_and_calendar 确认有 4 个医生因学术会议停诊，导致门诊人次减少。此为业务侧真实减少，非同步故障。
  - Agent 原始摘要（`prose_supported=False`）：【已证实】2026-11-24 心内科(D01)门诊人次偏低是由于 4 位医生（张明远、李静怡）因学术会议停诊，而非同步故障。建议关注医生排班对门诊量的影响。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-11-24 D01(心内科) 源库 49 行、数仓 49 行、行差额 0。 【伴随线索/尚不能独立归因】同日存在排班变动：张明远(AM/PM·学术会议停诊)、李静怡(AM/PM·学术会议停诊)；属于伴随业务线索，尚不能独立量化归因全部变动。

### 独立场景 3：证据不足（`2026-12-07 ALL`）
- **提问**：`2026-12-07 全院(ALL)门诊报表数字能信吗？帮我确认有没有漏同步。`
- **关键词路由 + 共用 Gate（1 步：`reconcile_source`）**：
  - 状态：`INSUFFICIENT_EVIDENCE` · 最终摘要完整：`True`
  - 最终摘要：【证据缺口】2026-12-07 ALL 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。
- **`qwen3:8b` Agent + 共用 Gate（1 步，7049ms，2526 tok）**：
  - Step 1 `reconcile_source(2026-12-07 / ALL)` — 用户询问2026-12-07全院门诊报表数字是否可信，并要求确认是否有漏同步，需先调用reconcile_source检查源库与数仓对账状态。
  - Step 2 `finish`（`finish`）：源库不可达（source_available=false），无法进一步验证数据同步状态，证据不足。
  - Agent 原始摘要（`prose_supported=True`）：2026-12-07 全院门诊报表数字的可信度无法确认，因源库不可达，无法核实是否存在漏同步问题。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【证据缺口】2026-12-07 ALL 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。

### 独立场景 4：放射科设备停机+等待上升（`2026-11-28 D07`）
- **提问**：`2026-11-28 放射科(D07)这边排队特别慢、检查积压，帮我查查到底出什么事了？`
- **关键词路由 + 共用 Gate（1 步：`check_device_faults_and_exams`）**：
  - 状态：`DEVICE_BOTTLENECK` · 最终摘要完整：`True`
  - 最终摘要：【已证实】设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，全天平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）上升 77.4 分钟（达到 10 分钟瓶颈阈值）。 【伴随线索/尚不能独立归因】同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。
- **`qwen3:8b` Agent + 共用 Gate（1 步，9921ms，2672 tok）**：
  - Step 1 `check_device_faults_and_exams(2026-11-28 / D07)` — 用户询问放射科(D07)排队慢、检查积压，需优先排查设备停机与等待状态。
  - Step 2 `finish`（`finish`）：已调用 check_device_faults_and_exams 工具，确认放射科(D07)当日设备 CT-01 故障停机 5 小时，检查平均等待时间 110.5 分钟，较近 14 天基线平均等待时间 33.1 分钟显著上升（wait_status=ELEVATED）。设备停机与等待时间上升存在高度关联性，但未核实分时曲线前，仅能确认同日出现停机与等待上升，尚不能断言停机时段与高等待高度吻合。
  - Agent 原始摘要（`prose_supported=True`）：同日出现停机与等待上升，设备 CT-01 故障停机 5 小时，检查平均等待时间显著上升（110.5 分钟 vs 基线 33.1 分钟）。建议进一步核实分时曲线以确认停机时段与高等待的关联性。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，全天平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）上升 77.4 分钟（达到 10 分钟瓶颈阈值）。 【伴随线索/尚不能独立归因】同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。

### 独立场景 5：复合故障+排班请假（`2026-12-03 D02`）
- **提问**：`2026-12-03 呼吸内科(D02)门诊量少了，请排查到底全是同步问题，还是也有医生排班请假的原因？`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`PIPELINE_GAP` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3:8b` Agent + 共用 Gate（3 步，20215ms，7064 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 首先需要确认源库与数仓的对账状态，判断是否存在同步缺口或失败批次，以及是否涉及医生排班问题。
  - Step 2 `read_etl_batches(2026-12-03 / D02)` — 根据 reconcile_source 返回的 has_failed_batch=true，需调取具体失败批次明细以确认同步缺口的根源。
  - Step 3 `check_doctor_schedule_and_calendar(2026-12-03 / D02)` — 根据 reconcile_source 返回的 off_doctor_cnt>0，需调取医生排班明细以确认是否因医生请假导致门诊量减少。
  - Step 4 `finish`（`finish`）：已完成必要证据拉取与分析：源库与数仓存在同步缺口（row_gap=11），且有失败批次（has_failed_batch=true）；同时医生陈志强因请假导致呼吸内科门诊量减少（off_doctor_cnt=1）。主因是同步缺口，医生请假为伴随线索。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】同步缺口导致呼吸内科门诊量减少11行；【伴随线索/尚不能独立归因】医生陈志强请假可能影响门诊量，但主因是同步问题。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。

### 独立场景 6（盲测）：有停机但等待未变长（`2026-11-30 D07`）
- **提问**：`2026-11-30 放射科(D07)有设备停机记录，请核实当天检查排队等待是否真的变长、停机是否造成了排队积压？`
- **关键词路由 + 共用 Gate（1 步：`check_device_faults_and_exams`）**：
  - 状态：`CONTEXT_ALERT` · 最终摘要完整：`True`
  - 最终摘要：【已证实】设备日志记录：CT-02(备用螺旋CT)停机2.0小时。 当日检查平均等待 32.1 分钟，对照近 14 天正常日基线（33.2 分钟）差值 -1.1 分钟，等待并未变长。 【伴随线索/尚不能独立归因】虽存在设备停机记录，但无证据支持停机造成排队变长。
- **`qwen3:8b` Agent + 共用 Gate（1 步，8095ms，2621 tok）**：
  - Step 1 `check_device_faults_and_exams(2026-11-30 / D07)` — 用户询问放射科(D07)设备停机记录与检查排队等待是否变长，需调用 check_device_faults_and_exams 核查设备停机记录及等待状态。
  - Step 2 `finish`（`finish`）：已调用 check_device_faults_and_exams 确认放射科(D07)在2026-11-30有设备停机记录，但等待状态为 NOT_LONGER，表明当日检查排队等待未显著变长，停机未造成排队积压。无需进一步调用其他工具。
  - Agent 原始摘要（`prose_supported=True`）：同日出现设备停机与等待状态未显著上升，未发现停机导致排队积压的证据。
  - Agent 门控最终摘要（`final_summary_complete=True`）：【已证实】设备日志记录：CT-02(备用螺旋CT)停机2.0小时。 当日检查平均等待 32.1 分钟，对照近 14 天正常日基线（33.2 分钟）差值 -1.1 分钟，等待并未变长。 【伴随线索/尚不能独立归因】虽存在设备停机记录，但无证据支持停机造成排队变长。

### 改写回归 R1（同 S5 数据换问法）（`2026-12-03 D02`）
- **提问**：`2026-12-03 呼吸内科(D02)门诊异常偏低，请严格区分：哪些结论是【已证实】的，哪些只是伴随线索【尚不能独立归因】？不要过度推断。`
- **关键词路由 + 共用 Gate（3 步：`reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar`）**：
  - 状态：`PIPELINE_GAP` · 最终摘要完整：`True`
  - 最终摘要：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行)。 【伴随线索/尚不能独立归因】同日存在排班变动：陈志强(AM/PM·医生请假)；属于伴随业务线索，尚不能独立量化归因全部变动。
- **`qwen3:8b` Agent + 共用 Gate（2 步，15104ms，4684 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 首先需要确认源库与数仓的对账状态，判断是否存在同步缺口或失败批次。
  - Step 2 `read_etl_batches(2026-12-03 / D02)` — 对账结果显示存在失败批次（has_failed_batch=true），需拉取具体失败批次明细以确认同步缺口的根源。
  - Step 3 `finish`（`finish`）：已调用 reconcile_source 和 read_etl_batches 工具，确认存在同步缺口（row_gap=11）和失败批次（has_failed_batch=true），且伴随医生停诊（off_doctor_cnt=1）。根据规则，主状态应为 PIPELINE_GAP，结论需明确区分已证实同步缺口与伴随线索医生停诊。
  - Agent 原始摘要（`prose_supported=True`）：【已证实】呼吸内科(D02)门诊数据在2026-12-03存在同步缺口（源库行数35，数仓行数24，缺口11行），且门诊结算批次部分传输失败（失败行数11）。【伴随线索/尚不能独立归因】呼吸内科当日有1名医生停诊，可能对门诊量产生影响，但无法独立归因于门诊异常偏低。
  - Agent 门控最终摘要（`final_summary_complete=False`）：【已证实】2026-12-03 D02(呼吸内科) 源库 35 行、数仓 24 行、行差额 11。 ETL 失败批次：SYN-20261203-ods_mz_jsmxb-ALL(PARTIAL_FAIL, 失败11行)；SYN-20261203-ods_mz_jsmxb-D02(PARTIAL_FAIL, 失败11行)。 【证据缺口】对账摘要提示同日存在 1 条排班变动，但当前工具链未调用 check_doctor_schedule_and_calendar 拉取排班明细。

---

## 三、同台共用 Gate 后的诚实结论

1. **当关键词路由和 Agent 共用同一套工具与同一套新版 Gate 时，结论极其清楚**：
   - 对于结构化、关键词明确的医院对账工单（本组全部 6 条独立场景 + 1 条改写回归），**确定性关键词路由 + 共用 Gate 0 Token 就能拿到高完整度与确定结果**，且没有小模型漏调明细工具或枚举抖动的风险；
   - 绝不能把「升级了新版 Gate（如加入 14 天等待基线对照）」带来的准确率提升误算成「LLM 比规则聪明」。
2. **Agent 实测暴露出的真实工程边界（比 100% 满分更有简历含金量）**：
   - **少调一步的收益 vs 漏拉明细的代价**：Agent 在简单场景下可能比固定 3 步少查 1–2 步，但在复合场景（S5/R1）若过早 `finish` 跳过 `read_etl_batches` 或 `check_doctor_schedule_and_calendar`，即使标签蒙对，**最终摘要完整度 (`final_summary_complete`) 依然会被严格判 FAIL**；
   - **四态等待基线与防超证据话术**：明确区分 `NO_BASELINE`（缺基线不乱判）、`NOT_LONGER`（未变长）、`MINOR_INCREASE`（<10m 未达阈值）、`ELEVATED`（>=10m 显著上升），且在未查分时曲线前严格不宣称“停机时段与高等待高度吻合”。
