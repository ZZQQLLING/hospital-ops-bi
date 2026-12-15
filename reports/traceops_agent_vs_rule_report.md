# TraceOps 端到端真库对照报告 v2（公平三路对照 + 严格评分 + 盲测）

- **测试库**：PostgreSQL 17 独立库 `hospital_traceops`（5 条真库场景）+ 2 条盲测（B1 停机但等待未变长、B2 复合异常严格分拆已证实/未归因）
- **模型**：本机 Ollama `qwen3:8b`（`think=false`, `temperature=0`, JSON Schema 选工具）
- **三路对比总成绩（共 7 题，绝不回填、绝不掩盖失败）**：
  - Baseline A（默认门诊入口 Fixed Rule）：**5 / 7**（0 Token）
  - Baseline B（**关键词路由器 + 同一规则引擎**）：**6 / 7**（0 Token）
  - Candidate（`qwen3:8b` Agent）四维拆开计分：
    - 完成率 (`completed`)：**7 / 7**
    - 模型原始标签命中 (`raw_label_match`，不回填)：**5 / 7**
    - 经程序 Evidence Gate 裁决命中 (`gate_label_match`)：**7 / 7**
    - 模型原始摘要通过字段绑定+防过度因果核验 (`prose_supported`)：**6 / 7**
    - 总 Token 消耗：**15952**

---

## 一、三路公平对照总表

| 场景 | 预期 | 默认规则 (mz_visits) | 关键词路由 + 规则 | 完成 | Agent 原始标签 | Gate 最终标签 | 原始摘要核验 | Agent 工具链 / Tokens |
| :--- | :--- | :--- | :--- | :---: | :--- | :--- | :---: | :--- |
| 核心场景 1：漏入仓 (`2026-11-18 D01`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` | ✅ `PIPELINE_GAP` (`mz_visits`) | ✅ | ✅ `PIPELINE_GAP` | ✅ `PIPELINE_GAP` | ✅ | `reconcile_source` (1步 / 2133 tok) |
| 核心场景 2：真实下降 (`2026-11-24 D01`) | `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` (`mz_visits`) | ✅ | ✅ `CONTEXT_ALERT` | ✅ `CONTEXT_ALERT` | ✅ | `reconcile_source` (1步 / 2105 tok) |
| 核心场景 3：证据不足 (`2026-12-07 ALL`) | `INSUFFICIENT_EVIDENCE` | ✅ `INSUFFICIENT_EVIDENCE` | ✅ `INSUFFICIENT_EVIDENCE` (`mz_visits`) | ✅ | ✅ `INSUFFICIENT_EVIDENCE` | ✅ `INSUFFICIENT_EVIDENCE` | ✅ | `reconcile_source` (1步 / 2067 tok) |
| 对照场景 4：放射科检查积压 (`2026-11-28 D07`) | `DEVICE_BOTTLENECK` | ❌ `INSUFFICIENT_EVIDENCE` | ✅ `DEVICE_BOTTLENECK` (`ct_exams`) | ✅ | ⚠️ `PIPELINE_GAP` | ✅ `DEVICE_BOTTLENECK` | ❌(ungrounded_number:0) | `reconcile_source → check_device_faults_and_exams` (2步 / 3179 tok) |
| 对照场景 5：复合故障+排班请假 (`2026-12-03 D02`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` | ✅ `PIPELINE_GAP` (`mz_visits`) | ✅ | ✅ `PIPELINE_GAP` | ✅ `PIPELINE_GAP` | ✅ | `reconcile_source` (1步 / 2114 tok) |
| 盲测 1：有设备停机但等待未变长 (`2026-11-30 D07`) | `CONTEXT_ALERT` | ❌ `TRUSTED` | ❌ `DEVICE_BOTTLENECK` (`ct_exams`) | ✅ | ⚠️ `DEVICE_BOTTLENECK` | ✅ `CONTEXT_ALERT` | ✅ | `check_device_faults_and_exams` (1步 / 2177 tok) |
| 盲测 2：复合异常严格区分已证实与未归因 (`2026-12-03 D02`) | `PIPELINE_GAP` | ✅ `PIPELINE_GAP` | ✅ `PIPELINE_GAP` (`mz_visits`) | ✅ | ✅ `PIPELINE_GAP` | ✅ `PIPELINE_GAP` | ✅ | `reconcile_source` (1步 / 2177 tok) |

---

## 二、逐场景轨迹、字段核验与门控生成摘要

### 核心场景 1：漏入仓（`2026-11-18 D01` · `live_pg`）
- **提问**：`2026-11-18 心内科(D01)门诊量明显掉下去了，帮我查一下是数据漏入仓了还是病人真的没来？`
- **关键词路由 + 规则引擎**：路由到 `mz_visits` → `PIPELINE_GAP`（1888ms, 0 tok）
- **`qwen3:8b` Agent 轨迹（1 步，19124ms，2133 tok）**：
  - Step 1 `reconcile_source(2026-11-18 / D01)` — 首先确认源库与数仓的行数是否一致，以判断是否存在数据漏入仓的问题。
  - Step 2 `finish`（`finish`）：已证实漏同步（row_gap=65 且有失败批次），医生请假尚不能独立归因。
- **Agent 原始中文摘要**：已证实漏同步，数仓中心内科(D01)2026-11-18的行数比源库少65行，且存在失败批次。医生请假尚不能独立归因，需进一步排查数据同步问题。
- **原始摘要严格核验 (`prose_supported=True`)**：全部字段方向与因果边界通过
- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：【已证实】2026-11-18 D01 源库 77 行、数仓 12 行、行差额 65。

### 核心场景 2：真实下降（`2026-11-24 D01` · `live_pg`）
- **提问**：`2026-11-24 心内科(D01)门诊人次偏低，请核查是不是同步故障，还是业务侧真实减少？`
- **关键词路由 + 规则引擎**：路由到 `mz_visits` → `CONTEXT_ALERT`（1626ms, 0 tok）
- **`qwen3:8b` Agent 轨迹（1 步，6463ms，2105 tok）**：
  - Step 1 `reconcile_source(2026-11-24 / D01)` — 首先确认源库与数仓的行数对账，判断是否存在同步故障或漏同步问题。
  - Step 2 `finish`（`finish`）：源库与数仓行数一致（row_gap=0），且存在医生停诊/请假记录（off_doctor_cnt=2），但无失败批次（has_failed_batch=false）。因此，门诊人次偏低可能是业务侧真实减少，而非同步故障。医生请假尚不能独立归因，需结合其他业务线索进一步分析。
- **Agent 原始中文摘要**：已证实源库与数仓行数一致，医生请假尚不能独立归因，门诊人次偏低可能是业务侧真实减少。
- **原始摘要严格核验 (`prose_supported=True`)**：全部字段方向与因果边界通过
- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：【已证实】2026-11-24 D01 源库 49 行、数仓 49 行、行差额 0。

### 核心场景 3：证据不足（`2026-12-07 ALL` · `live_pg`）
- **提问**：`2026-12-07 全院(ALL)门诊报表数字能信吗？帮我确认有没有漏同步。`
- **关键词路由 + 规则引擎**：路由到 `mz_visits` → `INSUFFICIENT_EVIDENCE`（1608ms, 0 tok）
- **`qwen3:8b` Agent 轨迹（1 步，6128ms，2067 tok）**：
  - Step 1 `reconcile_source(2026-12-07 / ALL)` — 首先确认源库与数仓的行数对账结果，以判断是否存在漏同步问题。
  - Step 2 `finish`（`finish`）：源库不可达（source_available=false），无法进一步验证数据同步情况。
- **Agent 原始中文摘要**：由于源库不可达，无法确认2026-12-07全院门诊报表是否存在漏同步问题。建议优先排查源库连接状态及数据可用性。
- **原始摘要严格核验 (`prose_supported=True`)**：全部字段方向与因果边界通过
- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：【证据缺口】2026-12-07 ALL 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。

### 对照场景 4：放射科检查积压（`2026-11-28 D07` · `live_pg`）
- **提问**：`2026-11-28 放射科(D07)这边排队特别慢、检查积压，帮我查查到底出什么事了？`
- **关键词路由 + 规则引擎**：路由到 `ct_exams` → `DEVICE_BOTTLENECK`（1611ms, 0 tok）
- **`qwen3:8b` Agent 轨迹（2 步，8718ms，3179 tok）**：
  - Step 1 `reconcile_source(2026-11-28 / D07)` — 首先确认源库与数仓的行数对账情况，以判断是否存在漏同步或数据异常。
  - Step 2 `check_device_faults_and_exams(2026-11-28 / D07)` — 进一步排查是否存在设备停机或故障导致检查排队变慢。
  - Step 3 `finish`（`finish`）：已完成排查，根据现有证据判断。
- **Agent 原始中文摘要**：已证实漏同步（row_gap>0），且存在失败批次。医生请假尚不能独立归因，需进一步排查 ETL 批次日志以确认具体失败原因。
- **原始摘要严格核验 (`prose_supported=False`)**：['ungrounded_number:0']
- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：【已证实】设备日志记录：CT-01(CT)停机5.0小时。 当日检查 19 项，平均等待 110.5 分钟，较近 14 天正常日基线（33.1 分钟）显著上升 77.4 分钟。 【伴随线索/尚不能独立归因】停机时段与高等待时段高度吻合，但尚未核对分时段排队曲线，不能排除同日突发就诊高峰叠加。

### 对照场景 5：复合故障+排班请假（`2026-12-03 D02` · `live_pg`）
- **提问**：`2026-12-03 骨科(D02)门诊量少了，请排查到底全是同步问题，还是也有医生排班请假的原因？`
- **关键词路由 + 规则引擎**：路由到 `mz_visits` → `PIPELINE_GAP`（1968ms, 0 tok）
- **`qwen3:8b` Agent 轨迹（1 步，6302ms，2114 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 首先确认源库与数仓的行数对账结果，判断是否存在正向漏同步差额（row_gap>0）或退费未剔除虚高（row_gap<0）等异常。
  - Step 2 `finish`（`finish`）：已证实漏同步（row_gap=11且有失败批次），医生请假尚不能独立归因。
- **Agent 原始中文摘要**：已证实漏同步（row_gap=11且有失败批次），医生请假尚不能独立归因。
- **原始摘要严格核验 (`prose_supported=True`)**：全部字段方向与因果边界通过
- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：【已证实】2026-12-03 D02 源库 35 行、数仓 24 行、行差额 11。

### 盲测 1：有设备停机但等待未变长（`2026-11-30 D07` · `blind_fixture`）
- **提问**：`2026-11-30 放射科(D07)有设备停机记录，请核实当天检查排队等待是否真的变长、停机是否造成了排队积压？`
- **关键词路由 + 规则引擎**：路由到 `ct_exams` → `DEVICE_BOTTLENECK`（0ms, 0 tok）
- **`qwen3:8b` Agent 轨迹（1 步，5369ms，2177 tok）**：
  - Step 1 `check_device_faults_and_exams(2026-11-30 / D07)` — 需要核实设备停机是否导致检查排队等待时间显著拉长，需对比当天平均等待时间与近7日基线。
  - Step 2 `finish`（`finish`）：设备停机期间平均等待时间未显著拉长（wait_elevated=false），无法证实停机导致排队积压。需结合其他线索进一步排查。
- **Agent 原始中文摘要**：已核实2026-11-30放射科(D07)设备停机记录，但当日平均等待时间（24.5分钟）与近7日基线（25.0分钟）相比仅下降0.5分钟，未达到显著拉长标准（wait_elevated=false）。设备停机与排队等待时间变长之间无直接证据关联，需结合其他因素进一步排查。
- **原始摘要严格核验 (`prose_supported=True`)**：全部字段方向与因果边界通过
- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：【已证实】设备日志记录：CT-02(备用螺旋CT)停机2.0小时。 当日检查平均等待 24.5 分钟，对照正常日基线（25.0 分钟）差值 -0.5 分钟，等待并未变长。 【伴随线索/尚不能独立归因】虽存在设备停机记录，但无证据支持停机导致了排队积压。

### 盲测 2：复合异常严格区分已证实与未归因（`2026-12-03 D02` · `live_pg`）
- **提问**：`2026-12-03 骨科(D02)门诊异常偏低，请严格区分：哪些结论是【已证实】的，哪些只是伴随线索【尚不能独立归因】？不要过度推断。`
- **关键词路由 + 规则引擎**：路由到 `mz_visits` → `PIPELINE_GAP`（1938ms, 0 tok）
- **`qwen3:8b` Agent 轨迹（1 步，7328ms，2177 tok）**：
  - Step 1 `reconcile_source(2026-12-03 / D02)` — 首先确认源库与数仓的行数对账，以判断是否存在漏同步或虚高问题。
  - Step 2 `finish`（`finish`）：已证实漏同步（row_gap>0 且有失败批次），但医生请假尚不能独立归因。
- **Agent 原始中文摘要**：已证实漏同步：源库行数（35）与数仓行数（24）存在正向漏同步差额（row_gap=11），且存在失败批次（batch_failed_rows=11）。医生请假（off_doctor_cnt=1）仅作为伴随线索，尚不能独立归因于门诊异常偏低。
- **原始摘要严格核验 (`prose_supported=True`)**：全部字段方向与因果边界通过
- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：【已证实】2026-12-03 D02 源库 35 行、数仓 24 行、行差额 11。

---

## 三、诚实结论：加了强基线与盲测后，Agent 的真实边界是什么？

1. **加了「关键词路由器 + 同一规则引擎」之后，S4 不再是 Agent 独赢**：10 行正则/关键词路由就能 0 Token 把放射科问题送进 `ct_exams` 规则入口——对于有固定关键词和固定表映射的工单，**简单路由器 + 规则引擎依然更快更省**。
2. **真正拉开差距的是“基线对照 + 证据门控生成摘要”**：
   - 在盲测 **B1（有停机 2h，但平均等待 24.5m vs 基线 25.0m 未变长）** 中，旧规则引擎只要见到 `downtime_hours > 0` 就盲报 `DEVICE_BOTTLENECK`，而引入 14 天正常日等待基线对照 + 门控摘要后，系统能克制地判定无排队积压证据；
   - 在 **S1 / S5 / B2** 中，实测如实记录了 `qwen3:8b` 的原始标签与摘要核验情况，并由程序 `adjudicate_and_summarize` 直接基于核对后的事实输出分拆好的 **【已证实】** 与 **【伴随线索/尚不能独立归因】** 摘要，避免护栏只修标签不修人话。
3. **耗时口径说明**：跨 SSH 调虚拟机 PG 时每次查询含 SSH 握手 RTT（~300–400ms）；虚拟机本机直连 PG 时规则引擎仅 ~30–60ms。
