# 医院一体化信息管理与运营分析平台（Mini HIS + BI + CDR + MDM）

一个端到端的迷你医院一体化信息系统（全模拟脱敏演示数据），同时覆盖 **HIS 临床与药房/药库/住院业务闭环** 与 **源库/ETL → ODS/ADS 数仓 → CDR 临床中心 → MDM 主数据 → ECharts 院长运营驾驶舱**。

> **免责与隐私声明**：本仓库所有表结构与演示数据均为 100% 虚构的合成模拟数据，不包含任何真实医院或患者隐私信息；默认仅监听本机 `127.0.0.1`。

---

## 系统架构

```text
HIS 业务工作站 (门诊挂号 → 医生工作站/电子处方 ↔ 检验科 LIS → 收费发票 → 药房/药库 → 住院押金/床位)
        │  (收费与出院结算实时原子同步 ODS)
        ▼
Oracle 11g / SeaTunnel 2.3.9  ──►  PostgreSQL 17 (ODS / ADS / MDM / HIS)
                                          │
                                          ├──► 模块化 Python 标准库 RBAC API (web/*.py) + 单文件前端 (web/index.html)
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
│   ├── 02_ads_views.sql       # ADS 核心运营指标视图（日报 / 科室排行 / 检查汇总）
│   ├── 03_mdm_tables.sql      # MDM 科室/医护/字典/多系统编码映射/审计日志表
│   └── 06_his_tables.sql      # 一体化 HIS 11 张业务表 + 模拟患者/三库存药品/床位初始数据
├── tests/
│   └── test_his_and_rbac.py   # HIS 业务校验与三级 RBAC 自动化单元测试
└── web/
    ├── server.py              # HTTP 路由入口与后端 RBAC 守卫（默认绑定 127.0.0.1:8000）
    ├── db.py                  # PostgreSQL 执行封装（强制 UTF-8）与审计留痕
    ├── auth.py                # Session Cookie 鉴权与角色会话管理
    ├── bi_service.py          # BI 驾驶舱与 RBAC CSV 导出服务
    ├── cdr_service.py         # CDR 数据资产盘点、QC-01~04 质控与患者 360 时间轴
    ├── mdm_service.py         # MDM 员工/科室/编码映射/质检服务
    ├── his_service.py         # 一体化 HIS 6 大工作站事务与实时 ODS 同步引擎
    └── index.html             # 单文件前端（BI 驾驶舱 + HIS 工作站 + CDR + MDM）
```

---

## 核心特性

1. **一体化 HIS 业务闭环（实时联动 BI 驾驶舱）**
   - **门诊挂号 & 患者建档**：生成排队队列与状态流转；
   - **医生工作站 & 电子处方**：写临床诊断、开具电子处方、下达检验申请、开具住院证；
   - **检验科（LIS）回传**：录入化验结果与危急值标记，实时反馈医生工作站；
   - **门诊收费处 & 模拟电子发票**：按医保类型（职工 70% / 居民 55% / 自费 0%）精确拆分，收费瞬间同步写入 `ods_mz_jsmxb` / `ods_mz_jcmxb`（支持未发药退费冲正）；
   - **药房发药 & 药库三库存管理**：门诊/住院药房发药原子扣库存，低库存预警与药库一键调拨/采购入库；
   - **住院处 & 病房床位图**：凭住院证办理入院、预交押金、可视化分配本科室空床、住院发药记账、出院结算自动计算床位费与退补押金并同步写入 `ods_zy_jsmxb`。
2. **多表 ETL 与防翻倍数仓视图（PostgreSQL ODS / ADS）**
   - 先按日/按就诊号分别聚合再关联，彻底规避一对多 `JOIN` 金额翻倍问题；CDR 实时校验 `QC-01`~`QC-04`。
3. **三级 RBAC 权限控制（后端强制校验）**
   - **全院院长（`admin`）**：全院 BI / HIS / CDR / MDM 读写权限；
   - **单科室主任（`cardio`）**：后端强制行级隔离（仅限 `D01` 心内科），所有写接口返回 `403`；
   - **公开访客（`guest`）**：列级脱敏（屏蔽金额/发票/押金流水，脱敏患者号与手机号），所有写接口返回 `403`。

---

## 快速启动

1. 在 PostgreSQL `hospital_ops` 数据库中按顺序执行幂等迁移脚本：
   - `sql/01_ods_tables.sql`
   - `sql/02_ads_views.sql`
   - `sql/03_mdm_tables.sql`
   - `sql/06_his_tables.sql`
2. 运行本地自动化测试（无需 Docker 或虚拟机）：
   ```bash
   python -X utf8 -m unittest discover -s tests -v
   ```
3. 启动 Web 平台（默认绑定 `127.0.0.1:8000`）：
   ```bash
   python3 web/server.py
   ```
   浏览器访问 `http://127.0.0.1:8000` 即可体验一体化 HIS 工作站与 BI/CDR/MDM 全功能。
