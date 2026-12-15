# 医院一体化信息管理与运营分析平台（Mini HIS + BI + CDR + MDM + Ops + TraceOps）

一个端到端的迷你医院一体化信息系统（全模拟脱敏演示数据），同时覆盖 **HIS 临床与药房/药库/住院业务闭环**、**源库/ETL → ODS/ADS 数仓 → CDR 临床中心 → MDM 主数据 → ECharts 院长运营驾驶舱**，以及 **TraceOps 数仓可信度对账与 90 天确定性剧情演练**。

> **免责与隐私声明**：本仓库所有表结构与演示数据均为 100% 虚构的合成模拟数据，不包含任何真实医院或患者隐私信息；默认仅监听本机 `127.0.0.1`。

---

## 系统架构

```text
HIS 业务工作站 (门诊挂号/EMPI防重 → 医生工作站/电子处方 ↔ 检验科 LIS → 收费发票 → 药房/药库 → 住院押金/床位/三测单)
        │  (收费与出院结算实时原子同步 ODS)
        ▼
Oracle 11g / SeaTunnel 2.3.9  ──►  PostgreSQL 17 (ODS / ADS / MDM / HIS / TraceOps 可信度观测层)
                                          │
                                          ├──► 模块化 Python 标准库 RBAC API (web/*.py) + 单文件前端 (web/index.html)
                                          ├──► TraceOps 90 天对账剧情与可信度巡检视图 (ads_daily_trust_signals)
                                          └──► FineBI 6 (可直连 PostgreSQL ADS 视图构建 BI 大屏与交叉对账)
```

---

## 目录结构

```text
.
├── etl/
│   ├── 01_mz_jsmxb.conf                # Oracle 门诊结算（剔除退费）→ PG ods_mz_jsmxb
│   ├── 02_mz_jcmxb.conf                # Oracle 门诊检查明细 → PG ods_mz_jcmxb
│   ├── 03_zy_jsmxb.conf                # Oracle 住院结算明细 → PG ods_zy_jsmxb
│   └── run_all_etl.sh                  # 一键执行全部 SeaTunnel 抽取任务
├── sql/
│   ├── 01_ods_tables.sql               # PostgreSQL ODS 原始明细表 DDL
│   ├── 02_ads_views.sql                # ADS 核心运营指标视图（日报 / 科室排行 / 检查汇总）
│   ├── 03_mdm_tables.sql               # MDM 科室/医护/字典/多系统编码映射/审计日志表
│   ├── 04_ops_and_traceops_schema.sql  # 平滑扩展 ODS 列 + 日历/排班/设备/对账快照/ETL 日志表
│   ├── 05_ads_advanced_views.sql       # 药占比/耗材比/DRG 盈亏/医生工作量/患者360/可信度巡检视图
│   ├── 06_his_tables.sql               # 一体化 HIS 11 张业务表（含 EMPI id_card_hash 唯一索引）+ 初始数据
│   └── 07_his_clinical_ext.sql         # HIS 临床扩展：ICD/协定处方/皮试/退药/医嘱/三测单/转床事件与索引
├── scripts/
│   ├── seed_his_scale.py               # [Profile A] HIS+BI 规模合成数据生成器（Tier A/B/C，180 天约 10 万行 ODS）
│   ├── generate_hospital_data.py       # [Profile B] TraceOps 90 天对账剧情数据生成器（7 类确定性故障/业务剧情）
│   └── scenarios_manifest.json         # TraceOps 7 类剧情基准核对清单
├── tests/
│   ├── test_his_and_rbac.py            # HIS 业务校验与三级 RBAC 自动化单元测试
│   ├── test_his_billing_and_discharge.py # 发票分票退费与出院锁定结算测试
│   ├── test_his_security_and_tx.py     # Loopback、RBAC、脱敏与事务审计测试
│   ├── test_his_clinical_ext.py        # 临床扩展、规模种子与并发安全回归测试
│   ├── test_his_empi_guard.py          # EMPI 证件哈希强防重、空档案清理与报错清洗测试
│   ├── test_ops_and_explore.py         # 运维、探索与助手服务回归测试
│   ├── test_platform_e2e_contract.py   # HTTP 契约、角色范围与页面入口校验
│   ├── test_data_generator.py          # TraceOps 90 天剧情数据生成器回归测试
│   └── test_sql_views.py               # 04/05 Schema 与可信度对账视图契约测试
└── web/
    ├── server.py                       # HTTP 路由入口与后端 RBAC 守卫（默认绑定 127.0.0.1:8000）
    ├── db.py                           # PostgreSQL 执行封装（强制 UTF-8 / 清洁报错提取）与审计留痕
    ├── auth.py                         # Session Cookie 鉴权与角色会话管理
    ├── bi_service.py                   # BI 经营信号、指标探索与 RBAC CSV 导出
    ├── ops_service.py                  # PostgreSQL 健康、HIS 事件与近 24 小时请求统计
    ├── assistant_service.py            # 基于授权数据的只读运营问答
    ├── cdr_service.py                  # CDR 数据资产盘点、QC-01~04 质控与患者 360 时间轴
    ├── mdm_service.py                  # MDM 员工/科室/编码映射/质检服务
    ├── his_service.py                  # 一体化 HIS 6 大工作站事务、EMPI 防重与实时 ODS 同步引擎
    ├── his_clinical_ext.py             # 皮试门禁、退药冲正、住院医嘱、三测单与转床转科事务
    └── index.html                      # 单文件前端（BI 驾驶舱 + Clinical Clarity Pro HIS + CDR + MDM + Ops）
```

---

## 核心特性

1. **一体化 HIS 业务闭环（实时联动 BI 驾驶舱）**
   - **门诊挂号 & EMPI 患者建档**：支持 18 位模拟证件号 SHA-256 哈希强唯一防重（不落明文、脱敏展示）、姓名+手机号次级防重、0 就诊空档案合规清理留痕；
   - **医生工作站 & 电子处方**：Master-Detail 患者工作台、ICD-10 快选诊断、协定处方套餐、检验申请与住院证；
   - **检验科（LIS）回传**：录入化验结果与危急值标记，实时反馈医生工作站；
   - **门诊收费处 & 模拟电子发票**：按医保类型（职工 70% / 居民 55% / 自费 0%）精确拆分，收费瞬间同步写入 `ods_mz_jsmxb` / `ods_mz_jcmxb`（支持按发票退费冲正）；
   - **药房发药 & 药库三库存管理**：抗菌药皮试门禁、门诊/住院药房发药原子扣库存、退药回库与药库一键调拨/采购入库；
   - **住院处 & 病房床位图**：点击空床办理入院、点击在院床位直达医嘱/护士执行/三测单、转床转科、出院结算自动计算床位费与退补押金并同步写入 `ods_zy_jsmxb`。
2. **多表 ETL、防翻倍数仓视图与 TraceOps 可信度观测（PostgreSQL ODS / ADS）**
   - 先按日/按就诊号分别聚合再关联，彻底规避一对多 `JOIN` 金额翻倍问题；CDR 实时校验 `QC-01`~`QC-04`；
   - `sql/04` 与 `sql/05` 提供 `dim_calendar`、`ops_doctor_schedule`、`ops_device_log`、`etl_batch_log`、`source_recon_snapshot`、`traceops_audit_log` 与 `ads_daily_trust_signals` 等高级分析与对账可信度视图。
3. **三级 RBAC 权限控制（后端强制校验）**
   - **全院院长（`admin`）**：全院 BI / HIS / CDR / MDM / Ops 读写权限；
   - **单科室主任（`cardio`）**：后端强制行级隔离（仅限 `D01` 心内科），所有写接口返回 `403`；
   - **公开访客（`guest`）**：列级脱敏（屏蔽金额/发票/押金流水，脱敏患者号、手机号与证件号），所有写接口返回 `403`。

---

## BI 探索、运维总览与智能助手

- **BI 经营驾驶舱**按紧邻且等长的上一周期绘制对照线。门诊服务量或医疗总收入下降至少 5% 时显示信号，科室收入下降至少 8% 时可下钻。比较基期为零时不生成降幅信号。低库存和危急值按角色展示。
- **BI 自助探索**（`GET /api/bi/explore`）按日、自然周或科室聚合指标，检查项次和检查人次还可按检查项目分组。检查人次在统计范围内按就诊号去重，平均住院日按住院记录计算。访客只能探索非财务服务量，科室账号由后端锁定本科室。
- **运维总览**（`GET /api/ops/overview`）显示数据库状态、质控、近 24 小时范围内的 HIS 事件和请求脉搏。数据库容量、连接明细和 401/403 计数向管理员开放。请求统计在当前服务进程内按整点小时累计，服务重启后重新计数。
- **智能运营助手**（`POST /api/assistant/ask`）根据问题读取经营波动、运维风险、临床待办或质控与主数据，并附证据和页面跳转。问答使用本地规则与数据库，沿用当前账号权限，不写库，也不调用外部模型服务。

## HIS 临床扩展与部门能力矩阵

| 部门 | 临床能力 | 实时联动 |
| --- | --- | --- |
| 门诊部 / EMPI | 18位模拟证件哈希防重、空档案清理、挂号队列 | 挂号、患者档案库、医生候诊与事件流实时联动 |
| 医生站 / 全院 | ICD-10 诊断字典、协定处方包、住院医嘱、生命体征三测单 | HIS 工作站、护士站、CDR 与事件流实时联动 |
| 药房 / 药库 | 皮试核对、处方发药退药回库、药品库存冲正、收费日结冲正 | 药品、处方、发票、ODS 与审计日志原子同步 |
| 护士站 / 病区 | 医嘱执行、低库存预警、三测单录入、转床转科 | 床位矩阵、住院费用、管床医生与跨部门事件同步 |
| 收费处 | 按发票冲正处方与检查项、保留首票与二次发票隔离 | ODS 门诊结算和检查明细实时勾稽 |

---

## 双数据库 Profile 隔离规范（重要：严禁混灌同一库）

全套迁移脚本 **`sql/01`–`07` 结构 100% 兼容**，可在任意目标库按顺序幂等执行；但仓库内的**两套合成数据生成器都会写入 `ods_mz_jsmxb` 等 ODS 表且日期范围重叠（2026-09-16 ~ 2026-12-14）**，而 `source_recon_snapshot` 仅对应 TraceOps 90 天剧情数据。**严禁将两套种子灌进同一个数据库**，请按用途分库加载：

| Profile | 推荐数据库名 (`PG_DB`) | 迁移脚本 | 种子生成器 | 适用场景 |
| --- | --- | --- | --- | --- |
| **Profile A（一体化 HIS + 10万行 BI）** | `hospital_ops` | `sql/01`–`07` | `scripts/seed_his_scale.py` | 一体化 HIS、180 天约 10 万行 BI/CDR/MDM/Ops 演示 |
| **Profile B（TraceOps 90 天对账剧情）** | `hospital_traceops` | `sql/01`–`07` | `scripts/generate_hospital_data.py` | TraceOps 可信度巡检与 7 类确定性故障/业务剧情验证（如 `2026-11-18 D01`: 上游 77 / 数仓 12 / 差额 65） |

### 生成命令（仅合成数据，不连接生产或虚拟机）

**Profile A — HIS + BI 规模合成数据**：
```bash
# Tier A：轻量数据（可覆盖测试和演示）
python -X utf8 scripts/seed_his_scale.py --scale A --days 90 --out data/seed_his_tier_a.sql --summary

# Tier B：默认 180 天约 10 万行 ODS 及活态 HIS 队列
python -X utf8 scripts/seed_his_scale.py --scale B --out data/seed_his_tier_b.sql --summary

# Tier C：365 天压力演练
python -X utf8 scripts/seed_his_scale.py --scale C --out data/seed_his_tier_c.sql --summary
```

**Profile B — TraceOps 90 天对账剧情数据**：
```bash
# 默认输出至 data/seed_90d_hospital.sql，并与 scripts/scenarios_manifest.json 核对
python -X utf8 scripts/generate_hospital_data.py --summary
```

---

## 快速启动

1. 在目标 PostgreSQL 17 数据库（如 `hospital_ops` 或 `hospital_traceops`）中按顺序执行幂等迁移脚本：
   - `sql/01_ods_tables.sql`
   - `sql/02_ads_views.sql`
   - `sql/03_mdm_tables.sql`
   - `sql/04_ops_and_traceops_schema.sql`
   - `sql/05_ads_advanced_views.sql`
   - `sql/06_his_tables.sql`
   - `sql/07_his_clinical_ext.sql`
2. 按上表二选一导入对应 Profile 的合成数据（**切勿在同一库混灌两套种子**）。
3. 运行本地全套自动化测试（无需 Docker 或虚拟机）：
   ```bash
   python -X utf8 -m unittest discover -s tests -v
   ```
4. 启动 Web 平台（默认绑定 `127.0.0.1:8000`，可通过 `PG_DB` 指定连接的库）：
   ```bash
   python3 web/server.py
   ```
   浏览器访问 `http://127.0.0.1:8000` 即可体验一体化 HIS 工作站与 BI/CDR/MDM/Ops 全功能。
