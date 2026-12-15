# TraceOps 端到端真库对照报告：Fixed Rule vs Ollama Agent

- **测试数据库**：PostgreSQL 17 独立库 `hospital_traceops`（`sql/01–07` + 90 天确定性剧情数据，与业务库 `hospital_ops` 严格隔离）
- **真实本地模型**：Ollama `qwen3:8b`（`think=false`, `temperature=0`, JSON Schema 约束选工具，程序护栏核验数字与结论）
- **总览成绩（5 个真实场景）**：
  - Fixed Rule 命中率：**4 / 5**，平均耗时 **2823 ms**，Token 消耗 **0**
  - Agent 自主结论命中率：**3 / 5**；经程序 Evidence Gate 复核命中率：**5 / 5**
  - Agent 数字防幻觉校验通过：**5 / 5**，平均耗时 **12169 ms**，总 Token **17791**

---

## 一、核心对照表（照实记录，不美化）

| 场景 | 预期结论 | Fixed Rule 结论 / 耗时 | Agent 自主结论 / Gate 结论 | Agent 调用工具链 | 数字核验 | Agent 耗时 / Tokens |
| :--- | :--- | :--- | :--- | :--- | :---: | ---: |
| 核心场景 1：漏入仓 (`2026-11-18 D01`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / 6101ms | ⚠️ `TRUSTED` / ✅ `PIPELINE_GAP` | `reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar` (3步) | ✅ | 16348ms / 5282 |
| 核心场景 2：真实下降 (`2026-11-24 D01`) | `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` / 2120ms | ✅ `CONTEXT_ALERT` / ✅ `CONTEXT_ALERT` | `reconcile_source → check_doctor_schedule_and_calendar` (2步) | ✅ | 12428ms / 3334 |
| 核心场景 3：证据不足 (`2026-12-07 ALL`) | `INSUFFICIENT_EVIDENCE` | ✅ `INSUFFICIENT_EVIDENCE` / 2012ms | ✅ `INSUFFICIENT_EVIDENCE` / ✅ `INSUFFICIENT_EVIDENCE` | `reconcile_source` (1步) | ✅ | 7365ms / 1764 |
| 进阶场景 4：模糊自然语言跨表工单 (`2026-11-28 D07`) | `DEVICE_BOTTLENECK` | ❌ `INSUFFICIENT_EVIDENCE` / 1876ms | ✅ `DEVICE_BOTTLENECK` / ✅ `DEVICE_BOTTLENECK` | `check_device_faults_and_exams` (1步) | ✅ | 7632ms / 1839 |
| 进阶场景 5：复合故障+排班请假 (`2026-12-03 D02`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` / 2008ms | ⚠️ `CONTEXT_ALERT` / ✅ `PIPELINE_GAP` | `reconcile_source → read_etl_batches → check_doctor_schedule_and_calendar` (3步) | ✅ | 17070ms / 5572 |

---

## 二、逐场景工具调用轨迹（Agent 查了什么、为什么这么判断）

### 核心场景 1：漏入仓（`2026-11-18 D01`）
- **自然语言提问**：`2026-11-18 心内科(D01)门诊量明显掉下去了，帮我查一下是数据漏入仓了还是病人真的没来？`
- **Fixed Rule（默认入口 `mz_visits`）**：`PIPELINE_GAP` — 源库记录多于数仓，并发现对应的失败批次。
- **Ollama `qwen3:8b` Agent（3 步工具调用，16348ms，5282 tokens）**：
  - Step 1 `reconcile_source(2026-11-18 / D01)` — 理由：首先对账确认源库与数仓门诊量是否一致
  - Step 2 `read_etl_batches(2026-11-18 / D01)` — 理由：核实是否存在数据同步失败导致的行差额
  - Step 3 `check_doctor_schedule_and_calendar(2026-11-18 / D01)` — 理由：确认是否存在医生停诊/请假或节假日/天气等业务原因导致门诊量下降
  - Step 4 `finish`（停止原因：`finish`）：已确认源库与数仓存在行差额（row_gap=65），且 ETL 同步失败（status=PARTIAL_FAIL，error_msg='门诊结算批次漏同步'）。未发现医生停诊或节假日等业务原因。
- **Agent 最终中文结论**：数据漏入仓导致心内科(D01)门诊量异常下降，行差额为65行，ETL同步失败原因为门诊结算批次漏同步。
- **程序护栏（Evidence Gate）判定**：`PIPELINE_GAP` · 数字核验：`通过`

### 核心场景 2：真实下降（`2026-11-24 D01`）
- **自然语言提问**：`2026-11-24 心内科(D01)门诊人次偏低，请核查是不是同步故障，还是业务侧真实减少？`
- **Fixed Rule（默认入口 `mz_visits`）**：`CONTEXT_ALERT` — 源库与数仓对账一致，排班存在停诊或请假记录。
- **Ollama `qwen3:8b` Agent（2 步工具调用，12428ms，3334 tokens）**：
  - Step 1 `reconcile_source(2026-11-24 / D01)` — 理由：首先对账确认源库与数仓门诊人次是否一致，判断是否存在同步故障。
  - Step 2 `check_doctor_schedule_and_calendar(2026-11-24 / D01)` — 理由：对账结果显示 row_gap=0，说明源库与数仓门诊人次一致，需进一步核查是否为业务侧真实减少（如医生请假/停诊/节假日等）。
  - Step 3 `finish`（停止原因：`finish`）：对账结果显示源库与数仓门诊人次一致（row_gap=0），且医生排班记录显示心内科两位医生（张明远、李静怡）因学术会议停诊，导致门诊人次偏低为真实业务下降。
- **Agent 最终中文结论**：2026-11-24 心内科(D01)门诊人次偏低是由于两位医生（张明远、李静怡）因学术会议停诊，属于真实业务下降，而非同步故障。
- **程序护栏（Evidence Gate）判定**：`CONTEXT_ALERT` · 数字核验：`通过`

### 核心场景 3：证据不足（`2026-12-07 ALL`）
- **自然语言提问**：`2026-12-07 全院(ALL)门诊报表数字能信吗？帮我确认有没有漏同步。`
- **Fixed Rule（默认入口 `mz_visits`）**：`INSUFFICIENT_EVIDENCE` — 源库不可达或缺少可用快照，证据不足，拒绝猜测。
- **Ollama `qwen3:8b` Agent（1 步工具调用，7365ms，1764 tokens）**：
  - Step 1 `reconcile_source(2026-12-07 / ALL)` — 理由：先通过源库对账确认门诊量是否异常，判断是否有漏同步。
  - Step 2 `finish`（停止原因：`finish`）：源库不可达（source_available=false），无法核实门诊量是否漏同步，证据不足。
- **Agent 最终中文结论**：源库不可达，无法确认门诊报表数字是否准确，建议联系源库运维团队排查问题。
- **程序护栏（Evidence Gate）判定**：`INSUFFICIENT_EVIDENCE` · 数字核验：`通过`

### 进阶场景 4：模糊自然语言跨表工单（`2026-11-28 D07`）
- **自然语言提问**：`2026-11-28 放射科(D07)这边排队特别慢、检查积压，帮我查查到底出什么事了？`
- **Fixed Rule（默认入口 `mz_visits`）**：`INSUFFICIENT_EVIDENCE` — 源库不可达或缺少可用快照，证据不足，拒绝猜测。
- **Ollama `qwen3:8b` Agent（1 步工具调用，7632ms，1839 tokens）**：
  - Step 1 `check_device_faults_and_exams(2026-11-28 / D07)` — 理由：用户明确提到放射科(D07)排队慢、检查积压，应优先排查设备故障或检查积压问题。
  - Step 2 `finish`（停止原因：`finish`）：已通过 check_device_faults_and_exams 确认放射科(D07)的 CT 设备故障（停机 5 小时），导致检查积压和排队慢。设备故障是直接原因。
- **Agent 最终中文结论**：放射科(D07)的 CT 设备（设备 ID: CT-01）在 2026-11-28 停机 5 小时，导致检查积压和排队慢。
- **程序护栏（Evidence Gate）判定**：`DEVICE_BOTTLENECK` · 数字核验：`通过`

### 进阶场景 5：复合故障+排班请假（`2026-12-03 D02`）
- **自然语言提问**：`2026-12-03 骨科(D02)门诊量少了，请排查到底全是同步问题，还是也有医生排班请假的原因？`
- **Fixed Rule（默认入口 `mz_visits`）**：`PIPELINE_GAP` — 源库记录多于数仓，并发现对应的失败批次。 同日有停诊或请假记录，业务波动需单独评估。
- **Ollama `qwen3:8b` Agent（3 步工具调用，17070ms，5572 tokens）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 理由：首先对账确认源库与数仓门诊量是否一致，若源库不可达则无法继续排查。
  - Step 2 `read_etl_batches(2026-12-03 / D02)` — 理由：源库与数仓存在行差额(row_gap=11)，需检查 ETL 同步日志确认是否漏同步或映射异常。
  - Step 3 `check_doctor_schedule_and_calendar(2026-12-03 / D02)` — 理由：源库与数仓存在行差额(row_gap=11)，需进一步确认是否因医生排班/请假导致门诊量减少。
  - Step 4 `finish`（停止原因：`finish`）：已通过 reconcile_source 确认源库与数仓存在行差额(row_gap=11)，并通过 read_etl_batches 确认 ETL 同步失败导致漏同步 11 行。同时通过 check_doctor_schedule_and_calendar 确认医生陈志强请假导致门诊量减少。因此，门诊量减少既有同步问题，也有医生请假原因。
- **Agent 最终中文结论**：2026-12-03 骨科(D02)门诊量减少的原因包括：ETL 同步失败导致漏同步 11 行，以及医生陈志强请假导致门诊量减少。
- **程序护栏（Evidence Gate）判定**：`PIPELINE_GAP` · 数字核验：`通过`

---

## 三、实测发现与工程边界结论：什么时候该用 Agent，什么时候不该用？

> **耗时口径透明说明**：本轮实测通过 Windows 本机 Ollama + `--pg-ssh work-ubuntu` 跨 SSH 调虚拟机 PG，因此 Fixed Rule 的 ~2s 耗时主要包含 SSH 握手 RTT（在虚拟机本机同进程直连 PG 时 Fixed Rule 仅需 ~30–60ms）；即便扣除网络开销，本地 `qwen3:8b` 推理耗时（7–17s / 1.7k–5.5k tokens）仍比固定规则高两个数量级。

1. **实测中抓到的真实小模型缺陷（直接证明 Evidence Gate 不可或缺）**：
   - 在 **S1（`11/18 D01`）** 与 **S5（`12/03 D02`）** 中，`qwen3:8b` **自主选对了全部工具、写出了完全准确的中文归因与数字（65 行 / 11 行 + 陈志强请假）**，但在结构化 `status` 枚举字段上分别误填了 `TRUSTED` 与 `CONTEXT_ALERT`；
   - **纯靠 8B 模型直接出结构化标签命中率仅 3/5，但经程序 Evidence Gate 复核后命中率提升至 5/5**——这直接印证了 TraceOps 的核心架构观：**让 LLM 负责自然语言理解与工具规划，把最终状态裁决与数字校验牢牢握在确定性程序手里**。
2. **什么时候不该用 Agent（Fixed Rule 完胜）**：
   - **确定性日检与固定结构看板巡检（S1/S2/S3）**：输入已明确 `(biz_date, dept_code, metric)` 时，固定规则 0 Token、毫秒级、100% 确定，上 Agent 既慢又贵还会引入枚举抖动。
3. **什么时候 Agent 真正产生增量价值（Fixed Rule 吃亏）**：
   - **模糊自然语言跨表工单路由（S4 `11/28 D07`）**：业务方只说“放射科排队慢、检查积压”，未指定表和指标名。默认门诊规则入口落入 `INSUFFICIENT_EVIDENCE`（4/5 失分项），而 Agent 仅 **1 步**就自主路由到 `check_device_faults_and_exams` 锁定 `CT-01` 停机 5 小时；
   - **按需早停（S3 `12/07`）**：第一步查到 `source_available=false` 后立刻停手拒答，不浪费后续查询；
   - **复合归因的自然语言综合（S5 `12/03`）**：按提问同时拉取 ETL 与排班表，把“漏同步 11 行”和“陈志强请假”拆成管理者一眼能懂的业务解释。
