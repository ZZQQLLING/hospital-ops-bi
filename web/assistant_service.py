"""Answer operational questions with evidence from local read-only services."""

from decimal import Decimal

from bi_service import build_overview, default_end_date
from cdr_service import build_cdr_assets
from his_service import build_his_dashboard
from ops_service import build_ops_overview


def _scope_notice(user):
    if user["role"] == "dept":
        return f"科室范围：{user.get('dept_name') or '本科室'} {user.get('dept_code') or ''} · 只读"
    if user["role"] == "guest":
        return "公开服务量与健康状态 · 只读"
    return "全院或已选统计科室 · 只读"


def ask_assistant(question: str, context: dict, user: dict) -> dict:
    text = str(question or "").strip().lower()
    if not text:
        raise ValueError("请输入问题")
    role = user["role"]
    context = context if isinstance(context, dict) else {}
    evidence, actions = [], []

    def add(label, value, note):
        evidence.append({"label": label, "value": str(value), "note": note})

    def link(label, page, tab, department=""):
        actions.append({"label": label, "target_page": page, "target_tab": tab, "dept_code": department})

    if any(k in text for k in ("质控", "qc", "mdm", "主数据", "体检")):
        intent = "data_quality"
        assets = build_cdr_assets(user).get("summary") or {}
        passed = f'{assets.get("qc_passed", 0)}/{assets.get("qc_total", 0)}'
        summary = f"数据质控通过 {passed} 项。"
        add("QC 通过项", passed, "QC-01 至 QC-04：费用勾稽、检查关联与主数据格式")
        link("查看数据质控", "cdr", "assets")
        if role == "admin":
            ops = build_ops_overview(user)
            signal = next((s for s in ops["signals"] if s["code"] == "MDM_MISSING"), None)
            if ops["db_ready"]:
                add("科室编码映射", "需关注" if signal else "已覆盖",
                    signal["detail"] if signal else "启用科室均存在有效映射")
                link("查看主数据质检", "mdm", "quality")

    elif any(k in text for k in ("运维", "风险", "连接", "安全", "拦截", "接口")):
        intent = "operations"
        ops = build_ops_overview(user)
        db_status = "就绪" if ops["db_ready"] else "暂不可用"
        summary = f"数据库{db_status}。"
        add("数据库状态", db_status, "公共健康摘要")
        resources = ops["resources"]
        if ops["db_ready"]:
            add("QC 通过项", f'{resources["qc_passed"]}/{resources["qc_total"]}', "质控通过项")
        if role == "admin":
            cards = ops["cards"]
            if ops["db_ready"]:
                add("活跃连接", cards["active_connections"], f'连接上限 {cards["max_connections"]}')
            add("认证和权限拦截", cards["auth_denies_24h"], "近 24 个整点小时的 401 和 403")
            add("平均延迟", f'{cards["avg_latency_ms"]:.2f} ms', "近 24 个整点小时")
        for signal in ops["signals"][:3]:
            add(signal["title"], signal["level"], signal["detail"])
        link("查看运维总览", "ops", "overview")

    elif any(k in text for k in ("药房", "库存", "床位", "待办", "检验", "危急", "医嘱", "皮试")):
        intent = "clinical_operations"
        data = build_his_dashboard(user).get("summary") or {}
        pending = int(data.get("pending_labs", 0))
        summary = f"待回传检验 {pending} 项。"
        add("待回传检验", pending, "按当前账号可见的工作站队列统计")
        if role != "guest":
            occupied, total = data.get("occupied_beds", 0), data.get("total_beds", 0)
            summary += f"在院床位 {occupied}/{total} 张。"
            add("床位占用", f"{occupied}/{total}", "当前病区床位")
            add("已标记危急值", data.get("critical_labs", 0), "已标记危急值的检验单")
            add("待执行医嘱", data.get("pending_ward_orders", 0), "护士站待办")
        if role == "admin":
            add("低库存药品", data.get("low_stock_drugs", 0), "门诊或住院药房低于预警线")
        tab = "pharm" if role == "admin" and ("库存" in text or "药房" in text) else "lab"
        link("查看临床工作站", "his", tab, user.get("dept_code") or "")

    else:
        intent = "revenue_trend"
        department = str(context.get("dept") or "")
        data = build_overview(context.get("start", "2026-11-10"),
                              context.get("end", default_end_date()), department, user)
        current, previous = data.get("kpi") or {}, data.get("prev_kpi") or {}
        visits, exams = current.get("mz_visits", 0), current.get("exam_items", 0)
        summary = f"本期门诊服务 {visits} 人次、检查 {exams} 项。"
        add("本期门诊人次", visits, "统计期内门诊服务量")
        add("本期检查项次", exams, "统计期内检查明细")
        if "mz_visits" in previous:
            add("上期门诊人次", previous["mz_visits"], "紧邻的等长统计周期")
        if role != "guest":
            total = sum(Decimal(str(current.get(field, 0))) for field in ("mz_revenue", "zy_revenue"))
            add("医疗总收入", f"{total:.2f} 元", "门诊收入与住院收入合计")
        for signal in data.get("signals", [])[:3]:
            add(signal["title"], "需关注", signal["detail"])
        link("查看经营趋势", "bi", "overview", user.get("dept_code") or "")

    return {"ok": True, "role": role, "scope_notice": _scope_notice(user),
            "intent": intent, "summary": summary, "evidence": evidence, "actions": actions}
