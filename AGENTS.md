# AGENTS.md — Hospital Ops BI 并行开发统一规范

所有参与本仓库开发的 AI / Worker 在阅读代码、修改文件、提交分支前，必须遵守以下约定。

---

## 1. 安全与数据红线（不可违背）

- **100% 合成模拟数据**：本仓库所有表结构、测试样本与演示数据均为虚构模拟数据，严禁引入任何真实医院或患者隐私信息。
- **严禁提交任何敏感凭证**：严禁将真实数据库密码、SSH 私钥、Token 等凭证写入代码、配置文件、测试脚本或 Git 提交记录；数据库连接等配置必须通过环境变量注入，仅在仓库中提供不含真实密码的 `.env.example` 占位模板。
- **端口暴露仅限本机 `127.0.0.1`**：所有本地服务调试、Docker Compose 端口映射与虚拟机端口转发均必须绑定 `127.0.0.1`，禁止向公网或局域网无鉴权暴露端口。

---

## 2. RBAC 权限铁律（后端强制校验）

所有身份认证、行级隔离、列级脱敏与写操作拦截**必须在后端（`web/server.py`）强制执行**，严禁仅在前端隐藏 UI 或信任前端传入的 `dept` / 角色参数：

| 账号 | `role` | 权限边界 |
| :--- | :--- | :--- |
| `admin` | `admin` | 全院 BI / CDR / MDM 读写；可切换全院或任意科室；可新增/启停员工与编码映射；可导出全量数据；写操作必须记录 `mdm_audit_log`。 |
| `cardio` | `dept` | **强制锁定 `D01`（心内科）行级数据，只读**；BI / CDR / MDM / CSV 导出均不可越权查看其他科室；所有写接口必须返回 `403`。 |
| `guest` | `guest` | **公开非财务视角，只读**；彻底隐藏所有财务/医保金额字段，脱敏手机号与患者号；所有写接口必须返回 `403`。 |

- 除 `/api/login` 与 `/api/logout` 外，未登录请求所有 `/api/*` 接口必须返回 `401`。
- CSV 导出（`/api/export`）必须复用与查询接口一致的 RBAC 行级/列级裁剪规则。

---

## 3. 技术栈与实现约定

- **前端（`web/index.html`）**：单文件 HTML + ECharts，无前端构建链，保持开箱即用。
- **后端（`web/server.py`）**：仅使用 Python 标准库（`http.server`、`subprocess`、`json`、`csv` 等），通过 `docker exec postgres17 psql -U postgres -d hospital_ops ...` 访问 PostgreSQL 17。
  - 所有 `subprocess.run` 调用**必须显式传入 `encoding="utf-8"`**。
  - 所有拼入 SQL 的外部参数必须先经过正则白名单校验与 `sql_escape` 转义。
- **数仓 SQL（`sql/`）**：分层维护 `01_ods_tables.sql`、`02_ads_views.sql`、`03_mdm_tables.sql`；汇总视图须先按日/就诊号聚合再关联，避免一对多 `JOIN` 导致金额翻倍。
- **仓库与运行环境**：
  - 本地 Git 仓库：`D:\Projects\hospital-ops-bi`
  - GitHub 远端：`git@github.com:ZZQQLLING/hospital-ops-bi.git`
  - Ubuntu 虚拟机（`Work_Ubuntu`）运行目录：`/home/vboxuser/hospital-ops-mini`

---

## 4. 并行协作与文件边界

当前后端逻辑集中在 `web/server.py`、前端逻辑集中在 `web/index.html`。并行开发时**严禁两个 AI 同时修改同一个大文件**，请按文件边界分工：

- **工程化任务**：仅修改/新增 `Dockerfile`、`docker-compose.yml`、`.env.example`、`README.md`，不触碰业务代码。
- **自动化测试任务**：仅修改/新增 `tests/`（如 `tests/test_rbac_and_api.py`），只读业务代码与执行接口验证，不修改业务代码。
- **新业务功能任务**：独占 `web/server.py`、`web/index.html`、`sql/`。

> 如确需多个 AI 并行开发不同业务模块，应先由单个任务完成 `web/server.py` / `web/index.html` 的模块化拆分并合并到 `main`，再开展并行开发。

---

## 5. 唯一虚拟机（`Work_Ubuntu`）部署纪律

`Work_Ubuntu` 中的 PostgreSQL（`postgres17`）与 `8000` 端口为全局唯一共享实例：

- **并行开发阶段禁止直接部署**：每个 Worker 仅在独立的 `git worktree` 和功能分支中修改代码并提交，**严禁直接 `scp` 覆盖 `~/hospital-ops-mini`、重启虚拟机服务或修改共享数据库结构/数据**。
- **统一合并后再联调**：等待所有并行分支审查并合并回 `main` 后，再统一启动 `Work_Ubuntu` 进行一次性同步部署与端到端联调。
