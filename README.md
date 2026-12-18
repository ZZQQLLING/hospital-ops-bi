# 医院一体化信息管理与数据可信度平台（Mini HIS + BI + CDR + MDM + Ops + TraceOps）

一个端到端的迷你医院一体化信息系统与数据可信度工程原型（100% 合成模拟数据），覆盖 **HIS 临床与药房/住院闭环**、**ODS/ADS 数仓与 CDR/MDM/Ops 治理**，以及 **TraceOps 证据驱动对账排查与本地 LLM 评测**。

> **免责与隐私声明**：本仓库所有表结构、业务记录与测试数据均为 **100% 虚构的合成模拟数据**，不含任何真实医院或患者隐私信息；Web 服务与本地模型调用均默认仅限本机 `127.0.0.1`。

---

## 30 秒看懂 TraceOps

**门诊人次骤降，是真实业务变化，还是数据没入仓？**

以 `2026-11-18` 心内科（`D01`）为例：普通 BI 看板只能告诉你门诊量掉了；TraceOps 会去核对多方证据——源库快照 **77 条**、数仓实际入仓 **12 条**，差额 **65 条**，且 SeaTunnel 失败批次日志（`SYN-20261118-ods_mz_jsmxb-D01`）正好记录漏同步 **65 条**，据此确认属于管道漏同步（`PIPELINE_GAP`）。

**TraceOps 先查证据，再给结论；证据不够（例如 `2026-12-07` 源库不可达）就明确说没查清（`INSUFFICIENT_EVIDENCE`），绝不硬猜。**

---

## 系统架构

```text
HIS 业务工作站 (门诊挂号/EMPI证件哈希防重 → 医生站/处方 ↔ 检验LIS → 收费发票 → 药房/药库 → 住院床位/医嘱/三测单)
        │  (收费与出院结算实时原子同步 ODS)
        ▼
Oracle 11g / SeaTunnel 2.3.9  ──►  PostgreSQL 17 (Docker 容器 postgres17，双库硬隔离)
                                      ├── hospital_ops       : HIS + 180天约10万行 BI / CDR / MDM / Ops
                                      ├── hospital_traceops  : 90天7类确定性对账剧情 + ads_daily_trust_signals
                                      └── hospital_traceops_eval : 评测克隆库 (+ S6 盲测保养记录)
                                            │
                                            ├──► Web 平台 (web/server.py + web/index.html，纯标准库，RBAC 后端强制隔离)
                                            └──► TraceOps 本地模型评测 (scripts/traceops_agent_demo.py：关键词路由 vs qwen3:8b vs qwen3.5:9b-q4_K_M)
```

---

## 目录结构

```text
.
├── sql/
│   ├── 01_ods_tables.sql               # ODS 门诊结算/检查/住院结算明细表
│   ├── 02_ads_views.sql                # ADS 核心运营指标视图（防多表 JOIN 翻倍）
│   ├── 03_mdm_tables.sql               # MDM 科室/医护/字典/跨系统编码映射/审计日志
│   ├── 04_ops_and_traceops_schema.sql  # ODS 扩展列 + 日历/排班/设备/对账快照/ETL 日志/TraceOps 审计表
│   ├── 05_ads_advanced_views.sql       # 药占比/DRG/患者360 与 ads_daily_trust_signals 可信度视图
│   ├── 06_his_tables.sql               # 一体化 HIS 11 张业务表（含 EMPI id_card_hash 唯一索引）
│   └── 07_his_clinical_ext.sql         # HIS 临床扩展（ICD/协定处方/皮试/退药/医嘱/三测单/转床/事件流）
├── scripts/
│   ├── seed_his_scale.py               # [Profile A] HIS+BI 规模合成数据生成器（Tier A/B/C）
│   ├── generate_hospital_data.py       # [Profile B] TraceOps 90 天对账剧情生成器
│   ├── scenarios_manifest.json         # 7 类确定性故障/业务剧情核对清单
│   └── traceops_agent_demo.py          # TraceOps 端到端多模型评测脚本（关键词路由 vs qwen3:8b vs qwen3.5:9b-q4_K_M 共用 Gate）
├── reports/
│   ├── traceops_agent_vs_rule_report.md   # V5 三方分赛道实测报告（6 标准工单 + 1 改写回归 + 3 开放多跳）
│   └── traceops_agent_vs_rule_results.json # V5 完整工具调用轨迹与五维评分原始 JSON
├── web/
│   ├── server.py                       # HTTP 路由入口与后端 RBAC 守卫（绑定 127.0.0.1:8000）
│   ├── db.py                           # docker exec psql UTF-8 封装（PG_DB 与 TRACEOPS_DB 跨库隔离）
│   ├── auth.py                         # Session Cookie 鉴权（admin / cardio / guest）
│   ├── bi_service.py / ops_service.py / assistant_service.py  # BI 探索、Ops 运维与 Web 本地规则问答
│   ├── cdr_service.py / mdm_service.py # CDR 数据资产/QC-01~04/患者360 与 MDM 主数据管理
│   ├── his_service.py / his_clinical_ext.py # 一体化 HIS 6 大工作站、EMPI 防重与实时联动引擎
│   ├── traceops_service.py             # Web 端 TraceOps 对账中心服务（直连 hospital_traceops）
│   └── index.html                      # 单文件前端（BI / Clinical Clarity Pro HIS / CDR / MDM / Ops / TraceOps）
├── etl/                                # SeaTunnel 2.3.9 增量抽取配置示例
└── tests/                              # 80 项纯标准库自动化单测（RBAC/事务/EMPI/双库契约/TraceOps/评测护栏）
```

---

## Web 演示平台（纯本地规则与数据库，不依赖外部模型）

1. **一体化 HIS 业务工作站（Clinical Clarity Pro）**：
   - 门诊挂号与 **EMPI 主索引**（18 位模拟证件号 SHA-256 哈希强防重，绝不落明文、仅脱敏展示；支持 0 就诊空档案合规清理）；
   - 医生工作站（Master-Detail 患者队列、ICD-10 快选、协定处方套餐、检验申请与住院证）、检验科（LIS 危急值回传）、收费发票日结（按票退费与 ODS 原子同步）、药房皮试门禁/退药回库/三库存调拨、病区床位矩阵/住院医嘱/护士执行/三测单/转床出院。
2. **BI 驾驶舱、CDR、MDM、Ops 与 Web 端 TraceOps 对账中心**：
   - **BI 经营驾驶舱 & 自助探索**（`GET /api/bi/explore`）：等长上期虚线对照、自动经营信号、科室下钻与角色白名单聚合；
   - **CDR & MDM**：全库资产盘点、`QC-01`~`QC-04` 自动质控、患者 360 时间轴检索、多系统编码映射与全量审计日志；
   - **Ops 运维总览**（`GET /api/ops/overview`）：数据库连接水位、24 小时 API 请求/错误/401/403 脉搏与跨部门事件；
   - **Web 智能运营助手**（`POST /api/assistant/ask`）：**基于本地规则与当前账号权限的只读数据库问答，不写库，也不调用 Ollama 或外部 LLM**；
   - **Web TraceOps 数据对账中心**（`GET /api/traceops/overview`、`POST /api/traceops/investigate`）：跨库只读连接 `TRACEOPS_DB`（`hospital_traceops`），支持 90 天可信度脉冲图与 5 层真库证据链排查（仅 `admin` 写入 `traceops_audit_log`，`cardio`/`guest` 严格只读）。
3. **三级 RBAC 权限隔离（后端强制执行）**：
   - `admin`（`admin / admin123`）：全院读写；
   - `cardio`（`cardio / 123456`）：行级锁定 `D01` 心内科，全部写接口返回 `403`；
   - `guest`（`guest / 123456`）：列级脱敏（屏蔽金额/发票/押金/批次错误明细，脱敏患者号/手机号/证件号），全部写接口返回 `403`。

---

## TraceOps：本地模型评测（规则胜区 vs Agent 胜区 · Shared-Gate 对照）

为了实证“什么时候规则最好、什么时候必须上 Agent、换新模型有什么真实收益与代价”，我们提供了独立于 Web 演示的可复现评测脚本 [`scripts/traceops_agent_demo.py`](scripts/traceops_agent_demo.py)，在同一 PostgreSQL 评测库、同一套 6 个只读 SQL 工具、同一提示词/JSON Schema（`temperature=0, think=false`）与共用程序 Gate（四态等待基线 + 字段方向/医生人数核验 + 防回填五维评分）下，分三条赛道对照 **关键词路由（0 Token）**、**`qwen3:8b`** 与 **`qwen3.5:9b-q4_K_M`**：

- **完整实测报告**：[V5 分赛道三方评测报告（traceops_agent_vs_rule_report.md）](reports/traceops_agent_vs_rule_report.md)
- **原始调用轨迹**：[V5 原始轨迹与评分 JSON（traceops_agent_vs_rule_results.json）](reports/traceops_agent_vs_rule_results.json)
- **核心结果（10 场景 = 6 结构化标准工单 + 1 改写回归 `R1` + 3 开放多跳 `O1`–`O3`，开放赛道零隐藏兜底参数）**：
  - **关键词路由 + 共用 Gate（0 Token / 0.84s）**：结构化标准工单 **`6/6`**、改写回归 `R1` **`1/1`**（绝对速度与确定性优势），但开放式多跳（无目标日期/无科室编码/口语表达）降至 **`0/3`**；
  - **`qwen3:8b` + 共用 Gate（62,018 tok / 119.4s）**：标准工单 **`6/6`**、开放多跳 **`3/3`**（自主扫描区间并精准锁定退费虚高 `12-05 D03`、映射断链 `12-01 D06` 与真故障 `11-28 D07`），`R1` 标签 `1/1` 但漏查排班明细（`0/1`）；
  - **`qwen3.5:9b-q4_K_M` + 共用 Gate（69,250 tok / 431.1s）**：全集 **`10/10`**（标准工单 **`6/6`** + 改写回归 **`1/1`** 主动补查排班 + 开放多跳 **`3/3`** 甚至主动对照真故障与保养日），但耗时约 `qwen3:8b` 的 **3.6 倍**；
  - **架构结论**：最优生产形态是**三层混合架构**——L1 规则快路径承接高频标准工单（0 Token）→ L2 本地 Agent 承接模糊/区间/多跳排查 → L3 统一程序 Evidence Gate 守住零幻觉底线。

---

## 双数据库 Profile 隔离规范（重要：严禁混灌同一库）

全套迁移脚本 **`sql/01`–`07` 结构 100% 兼容**，可在任意目标库按顺序幂等执行；但两套合成数据生成器都会写入 `ods_mz_jsmxb` 等 ODS 表且日期区间重叠（`2026-09-16` ~ `2026-12-14`），而 `source_recon_snapshot` 仅对应 TraceOps 90 天剧情数据。**严禁将两套种子灌进同一个数据库**，请按用途分库加载：

| Profile | 推荐数据库名 | 迁移脚本 | 种子生成器 | 适用场景 |
| --- | --- | --- | --- | --- |
| **Profile A（一体化 HIS + 10万行 BI）** | `hospital_ops` | `sql/01`–`07` | `scripts/seed_his_scale.py` | Web 主业务库：一体化 HIS、180 天约 10 万行 BI/CDR/MDM/Ops |
| **Profile B（TraceOps 90 天对账剧情）** | `hospital_traceops` | `sql/01`–`07` | `scripts/generate_hospital_data.py` | Web TraceOps 对账库：90 天 7 类确定性故障/业务剧情（如 `2026-11-18 D01`：77/12/65） |
| **评测克隆库（含盲测 S6）** | `hospital_traceops_eval` | 由 `hospital_traceops` 克隆 | `+1 条 CT-02 保养记录` | `scripts/traceops_agent_demo.py` 本地模型 A/B 评测，不污染业务库与基准库 |

---

## 快速启动

### 前置运行条件（请先核对）

- **Python**：Python 3.8+（纯标准库，无需 `pip install`）。
- **PostgreSQL 17 容器**：当前 [`web/db.py`](web/db.py) 通过 **`docker exec -i <PG_CONTAINER> psql`** 连接数据库（而非直接 TCP 驱动），默认容器名 `PG_CONTAINER=postgres17`、用户 `PG_USER=postgres`；Web 后端同时区分两个库环境变量：
  - `PG_DB=hospital_ops`（HIS / BI / CDR / MDM / Ops 主库）
  - `TRACEOPS_DB=hospital_traceops`（TraceOps 对账中心只读库；代码内建 fail-closed 保护，禁止与 `PG_DB` 指向同一库）
- **本地模型评测额外依赖（仅运行 `traceops_agent_demo.py` 时需要）**：本机启动 [Ollama](https://ollama.com/)（监听 `127.0.0.1:11434`，脚本自动绕过系统代理）并已拉取待对比模型（如 `ollama pull qwen3:8b` 与 `qwen3.5:9b-q4_K_M`）。

### 1. 运行本地自动化单元测试（无需 Docker / Ollama）

```bash
python -X utf8 -m unittest discover -s tests -v
```

### 2. 初始化双数据库与各自种子（切勿混灌）

在运行中的 `postgres17` 容器内分别创建 `hospital_ops` 与 `hospital_traceops`，并对两个库按顺序执行幂等迁移脚本：
- `sql/01_ods_tables.sql`
- `sql/02_ads_views.sql`
- `sql/03_mdm_tables.sql`
- `sql/04_ops_and_traceops_schema.sql`
- `sql/05_ads_advanced_views.sql`
- `sql/06_his_tables.sql`
- `sql/07_his_clinical_ext.sql`

```bash
# 创建双库（示例）
docker exec -i postgres17 psql -U postgres -d postgres -c "CREATE DATABASE hospital_ops;"
docker exec -i postgres17 psql -U postgres -d postgres -c "CREATE DATABASE hospital_traceops;"

# 按顺序在两个库执行 01-07
for db in hospital_ops hospital_traceops; do
  for f in sql/01_ods_tables.sql sql/02_ads_views.sql sql/03_mdm_tables.sql sql/04_ops_and_traceops_schema.sql sql/05_ads_advanced_views.sql sql/06_his_tables.sql sql/07_his_clinical_ext.sql; do
    docker exec -i postgres17 psql -U postgres -d "$db" -v ON_ERROR_STOP=1 < "$f"
  done
done

# Profile A -> 仅灌入 hospital_ops（Tier B 约 10 万行，也可用 --scale A --days 10 快速试用）
python -X utf8 scripts/seed_his_scale.py --scale B --out data/seed_his_tier_b.sql --summary
docker exec -i postgres17 psql -U postgres -d hospital_ops -v ON_ERROR_STOP=1 < data/seed_his_tier_b.sql

# Profile B -> 仅灌入 hospital_traceops（90 天 7 类确定性剧情）
python -X utf8 scripts/generate_hospital_data.py --output-sql data/seed_90d_hospital.sql --summary
docker exec -i postgres17 psql -U postgres -d hospital_traceops -v ON_ERROR_STOP=1 < data/seed_90d_hospital.sql
```

### 3. 启动 Web 平台（默认绑定 `127.0.0.1:8000`）

```bash
PG_CONTAINER=postgres17 PG_DB=hospital_ops TRACEOPS_DB=hospital_traceops python3 -X utf8 web/server.py
```

浏览器访问 `http://127.0.0.1:8000` 即可按 `admin` / `cardio` / `guest` 三种角色体验完整平台。

### 4. 复现 TraceOps V5 分赛道多模型评测（`hospital_traceops_eval` + `qwen3:8b` vs `qwen3.5:9b-q4_K_M`）

```bash
# 1) 克隆独立评测库，避免改动 hospital_traceops 基准数据
docker exec -i postgres17 psql -U postgres -d postgres -c "DROP DATABASE IF EXISTS hospital_traceops_eval;"
docker exec -i postgres17 psql -U postgres -d postgres -c "CREATE DATABASE hospital_traceops_eval WITH TEMPLATE hospital_traceops;"

# 2) 写入盲测 S6 记录（2026-11-30 D07 备用螺旋CT 例行保养 2h，当日真实检查等待未变长）
docker exec -i postgres17 psql -U postgres -d hospital_traceops_eval -c "
INSERT INTO public.ops_device_log (biz_date, device_id, device_name, dept_code, status, downtime_hours, note)
VALUES (DATE '2026-11-30', 'CT-02', '备用螺旋CT', 'D07', 'MAINTENANCE', 2.0, '午间低峰例行保养2小时')
ON CONFLICT (biz_date, device_id) DO UPDATE
SET device_name = EXCLUDED.device_name, dept_code = EXCLUDED.dept_code,
    status = EXCLUDED.status, downtime_hours = EXCLUDED.downtime_hours, note = EXCLUDED.note;
"

# 3) 确保本机 Ollama 已拉取待测模型，运行同库同 Gate 多模型对照并生成报告
ollama pull qwen3:8b
python -X utf8 scripts/traceops_agent_demo.py --models qwen3:8b,qwen3.5:9b-q4_K_M --pg-db hospital_traceops_eval
# 也可单模型复测（--model qwen3:8b），或经 SSH（--pg-ssh work-ubuntu）/ 本机回环 PG 桥接（--pg-http http://127.0.0.1:15432/query）执行
```
