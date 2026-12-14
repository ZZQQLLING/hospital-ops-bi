# 医院综合运营管理与数据抽取平台（Mini Hospital Ops BI）

一个端到端的迷你医院综合运营分析平台（全模拟脱敏演示数据），完整覆盖从 **源库 → ETL 增量清洗 → 数仓分层视图 → 后端 RBAC 鉴权 API → ECharts 交互驾驶舱** 的全链路。

> **免责与隐私声明**：本仓库所有表结构与演示数据均为 100% 虚构的合成模拟数据，不包含任何真实医院或患者隐私信息。

---

## 系统架构

```text
Oracle 11g (源业务库: TB_MZ_JSMXB / TB_MZ_JCMXB / TB_ZY_JSMXB)
        │
        ▼  Apache SeaTunnel 2.3.9 (增量抽取 / 剔除退费 / 主键幂等 UPSERT)
PostgreSQL 17 (ODS 明细表 → ADS 汇总指标视图)
        │
        ├──► Python RBAC REST API (server.py) + ECharts 驾驶舱 (index.html)
        └──► FineBI 6 (可直连 PostgreSQL ADS 视图构建 BI 大屏与交叉对账)
```

---

## 目录结构

```text
.
├── etl/
│   ├── 01_mz_jsmxb.conf       # Oracle 门诊结算（剔除退费）→ PG ods_mz_jsmxb
│   ├── 02_mz_jcmxb.conf       # Oracle 门诊检查明细 → PG ods_mz_jcmxb
│   ├── 03_zy_jsmxb.conf       # Oracle 住院结算明细 → PG ods_zy_jsmxb
│   └── run_all_etl.sh         # 一键执行全部 SeaTunnel 抽取任务
├── sql/
│   ├── 01_ods_tables.sql            # PostgreSQL ODS 原始明细表 DDL
│   ├── 02_ads_views.sql             # ADS 核心运营指标视图（日报 / 科室排行 / 检查汇总）
│   ├── 03_mdm_tables.sql            # MDM 科室/员工/字典/多系统编码映射/审计日志表
│   ├── 04_ops_and_traceops_schema.sql # 平滑扩展 ODS 列 + 日历/排班/设备/对账/ETL日志表
│   └── 05_ads_advanced_views.sql    # 药占比/耗材比/DRG盈亏/医生工作量/患者360/可信度巡检视图
├── scripts/
│   ├── generate_hospital_data.py    # 90 天 100% 合成医院数据生成器（含 7 类确定性故障/业务剧情）
│   └── scenarios_manifest.json      # 7 类剧情基准核对清单
├── tests/
│   ├── test_data_generator.py       # 数据生成器确定性、财务勾稽、质控与剧情回归单测
│   └── test_sql_views.py            # SQL Schema 与可信度视图契约校验测试
└── web/
    ├── server.py                    # Python 后端服务（Session Cookie 鉴权 + 后端防越权）
    └── index.html                   # ECharts 医院运营驾驶舱前端页面
```

---

## 核心特性

1. **多表 ETL 增量抽取与清洗（Apache SeaTunnel）**
   - 支持动态日期参数 `${start_date}` 增量抽取；
   - 自动剔除退费记录（`xgbz = 0`），自动处理 Oracle 大写列名到 PostgreSQL 小写列名映射；
   - 基于主键 `primary_keys` 实现幂等覆盖写入（重跑不产生重复数据）。
2. **防翻倍数仓视图（PostgreSQL ADS 层）**
   - 涵盖 5 大医院核心指标：**门诊收入、全院医保与占比、全院住院与平均住院日、门诊检查人次（按就诊号去重）、门诊检查费用**；
   - 先按日/按就诊号分别聚合再关联，彻底规避一对多 `JOIN` 金额翻倍问题。
3. **三级 RBAC 权限控制（后端强制校验）**
   - **全院院长（`admin`）**：全院及任意科室视角，查看全部财务/医保/住院/检查指标；
   - **单科室主任（`cardio`）**：后端强制行级隔离（仅限 `D01` 心内科），修改 URL 参数亦无法越权；
   - **公开访客（`guest`）**：列级脱敏，后端仅返回公开服务量与检查热度，彻底屏蔽所有财务/医保金额。

---

## 快速启动

1. **初始化数仓表与视图（按顺序幂等执行）**：在 PostgreSQL `hospital_ops` 数据库中依次执行：
   - `sql/01_ods_tables.sql`
   - `sql/02_ads_views.sql`
   - `sql/03_mdm_tables.sql`
   - `sql/04_ops_and_traceops_schema.sql`
   - `sql/05_ads_advanced_views.sql`
2. **生成 90 天合成演示数据（纯本地、零外部依赖、不连接生产或虚拟机）**：
   ```bash
   python -X utf8 scripts/generate_hospital_data.py --summary
   ```
   - 默认将幂等事务 SQL 写入 `data/seed_90d_hospital.sql`（已在 `.gitignore` 中忽略，严禁将生成的大体积 seed 文件提交至 Git），并同步校验清单 `scripts/scenarios_manifest.json`；
   - 如需自定义输出路径或范围，可传 `--output-sql`、`--manifest`、`--seed`、`--start-date`、`--days`；
   - 需要跑真实 ETL 时，再通过环境变量注入 `DB_PASSWORD`（严禁提交任何真实密码）执行 `etl/run_all_etl.sh 2026-11-10`。
3. **运行本地自动化校验**：
   ```bash
   python -X utf8 -m unittest discover -s tests -v
   ```
4. **启动 Web 驾驶舱（端口仅限 `127.0.0.1` 访问）**：
   ```bash
   python3 web/server.py
   ```
   浏览器访问 `http://127.0.0.1:8000` 即可体验三级角色权限与交互图表。
