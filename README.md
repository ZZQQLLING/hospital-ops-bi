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
│   ├── 01_ods_tables.sql      # PostgreSQL ODS 原始明细表 DDL
│   └── 02_ads_views.sql       # ADS 核心运营指标视图（日报 / 科室排行 / 检查汇总）
└── web/
    ├── server.py              # Python 后端服务（Session Cookie 鉴权 + 后端防越权）
    └── index.html             # ECharts 医院运营驾驶舱前端页面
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

1. 在 PostgreSQL 中创建 `hospital_ops` 数据库并依次执行 `sql/01_ods_tables.sql` 和 `sql/02_ads_views.sql`。
2. 配置环境变量 `ORACLE_PWD` / `PG_PWD` 后运行 `etl/run_all_etl.sh 2026-11-10` 执行数据抽取。
3. 启动 Web 驾驶舱：
   ```bash
   python3 web/server.py
   ```
   浏览器访问 `http://127.0.0.1:8000` 即可体验三级角色权限与交互图表。
