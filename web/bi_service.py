"""BI overview analytics and RBAC CSV export service."""
import csv
from datetime import date, timedelta
from decimal import Decimal
import io
import re

from db import query_pg_json

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEPT_RE = re.compile(r"^D\d{2}$")


def default_end_date() -> str:
    return max(date.today().isoformat(), "2026-12-09")


def _build_overview_raw(start_date: str, end_date: str, requested_dept: str, user: dict):
    if not DATE_RE.match(start_date):
        start_date = "2026-11-10"
    if not DATE_RE.match(end_date):
        end_date = default_end_date()

    role = user["role"]

    effective_dept = _effective_department(requested_dept, user)

    dept_filter_mz = f"AND ksdm = '{effective_dept}'" if effective_dept else ""
    dept_filter_zy = f"AND ksdm = '{effective_dept}'" if effective_dept else ""
    dept_filter_jc = (
        f"AND jzlsh IN (SELECT jzlsh FROM public.ods_mz_jsmxb WHERE ksdm = '{effective_dept}')"
        if effective_dept else ""
    )

    if role == "guest":
        sql = f"""
        WITH mz AS (
            SELECT jsrq, jzlsh FROM public.ods_mz_jsmxb
            WHERE jsrq BETWEEN '{start_date}' AND '{end_date}'
        ),
        jc AS (
            SELECT jcrq, jzlsh, jcxm, zxksmc FROM public.ods_mz_jcmxb
            WHERE jcrq BETWEEN '{start_date}' AND '{end_date}'
        ),
        mz_daily AS (
            SELECT jsrq AS d, COUNT(*) AS mz_visits
            FROM mz
            GROUP BY jsrq
        ),
        jc_daily AS (
            SELECT jcrq AS d,
                   COUNT(DISTINCT jzlsh) AS exam_visits,
                   COUNT(*) AS exam_items
            FROM jc
            GROUP BY jcrq
        ),
        kpi AS (
            SELECT
                (SELECT COUNT(*) FROM mz) AS mz_visits,
                (SELECT COUNT(DISTINCT jzlsh) FROM jc) AS exam_visits,
                (SELECT COUNT(*) FROM jc) AS exam_items
        ),
        daily_dates AS (
            SELECT jsrq AS d FROM mz UNION SELECT jcrq AS d FROM jc
        ),
        daily AS (
            SELECT
                to_char(dd.d, 'YYYY-MM-DD') AS biz_date,
                COALESCE(md.mz_visits, 0) AS mz_visits,
                COALESCE(jd.exam_visits, 0) AS exam_visits,
                COALESCE(jd.exam_items, 0) AS exam_items
            FROM daily_dates dd
            LEFT JOIN mz_daily md ON md.d = dd.d
            LEFT JOIN jc_daily jd ON jd.d = dd.d
            ORDER BY dd.d
        ),
        exam_agg AS (
            SELECT
                jcxm AS exam_item,
                zxksmc AS exec_dept,
                COUNT(*) AS exam_items
            FROM jc
            GROUP BY jcxm, zxksmc
            ORDER BY exam_items DESC
        )
        SELECT json_build_object(
            'role', 'guest',
            'kpi', (SELECT row_to_json(kpi) FROM kpi),
            'daily', COALESCE((SELECT json_agg(daily) FROM daily), '[]'::json),
            'exam_items', COALESCE((SELECT json_agg(exam_agg) FROM exam_agg), '[]'::json),
            'depts', '[]'::json
        );
        """
        return query_pg_json(sql)

    depts_sql = (
        f"SELECT DISTINCT ksdm AS dept_code, ksmc AS dept_name FROM public.ods_mz_jsmxb WHERE ksdm = '{effective_dept}'"
        if role == "dept"
        else "SELECT DISTINCT ksdm AS dept_code, ksmc AS dept_name FROM public.ods_mz_jsmxb ORDER BY ksdm"
    )
    stock_count = ("(SELECT COUNT(*) FROM public.his_drugs WHERE status=1 AND "
                   "(op_pharmacy_stock < min_stock_alert OR ip_pharmacy_stock < min_stock_alert))"
                   if role == "admin" else "0")
    lab_scope = f"AND req_dept_code = '{effective_dept}'" if effective_dept else ""

    sql = f"""
    WITH mz AS (
        SELECT * FROM public.ods_mz_jsmxb
        WHERE jsrq BETWEEN '{start_date}' AND '{end_date}' {dept_filter_mz}
    ),
    zy AS (
        SELECT * FROM public.ods_zy_jsmxb
        WHERE cyrq BETWEEN '{start_date}' AND '{end_date}' {dept_filter_zy}
    ),
    jc AS (
        SELECT * FROM public.ods_mz_jcmxb
        WHERE jcrq BETWEEN '{start_date}' AND '{end_date}' {dept_filter_jc}
    ),
    kpi AS (
        SELECT
            (SELECT COUNT(*) FROM mz) AS mz_visits,
            COALESCE((SELECT SUM(zfy) FROM mz), 0) AS mz_revenue,
            COALESCE((SELECT SUM(ybje) FROM mz), 0) AS mz_insurance,
            (SELECT COUNT(*) FROM zy) AS zy_discharges,
            COALESCE((SELECT ROUND(AVG(zyts), 1) FROM zy), 0) AS avg_stay_days,
            COALESCE((SELECT SUM(zfy) FROM zy), 0) AS zy_revenue,
            COALESCE((SELECT SUM(ybje) FROM zy), 0) AS zy_insurance,
            (SELECT COUNT(DISTINCT jzlsh) FROM jc) AS exam_visits,
            (SELECT COUNT(*) FROM jc) AS exam_items,
            COALESCE((SELECT SUM(jcfy) FROM jc), 0) AS exam_fee
    ),
    daily_dates AS (
        SELECT jsrq AS d FROM mz
        UNION SELECT cyrq AS d FROM zy
        UNION SELECT jcrq AS d FROM jc
    ),
    mz_daily AS (
        SELECT jsrq AS d,
               COALESCE(SUM(zfy), 0) AS mz_revenue,
               COALESCE(SUM(ybje), 0) AS mz_insurance
        FROM mz
        GROUP BY jsrq
    ),
    zy_daily AS (
        SELECT cyrq AS d,
               COALESCE(SUM(zfy), 0) AS zy_revenue,
               COALESCE(SUM(ybje), 0) AS zy_insurance
        FROM zy
        GROUP BY cyrq
    ),
    jc_daily AS (
        SELECT jcrq AS d,
               COALESCE(SUM(jcfy), 0) AS exam_fee,
               COUNT(DISTINCT jzlsh) AS exam_visits
        FROM jc
        GROUP BY jcrq
    ),
    daily AS (
        SELECT
            to_char(dd.d, 'YYYY-MM-DD') AS biz_date,
            COALESCE(md.mz_revenue, 0) AS mz_revenue,
            COALESCE(zd.zy_revenue, 0) AS zy_revenue,
            COALESCE(md.mz_insurance, 0) + COALESCE(zd.zy_insurance, 0) AS total_insurance,
            COALESCE(jd.exam_fee, 0) AS exam_fee,
            COALESCE(jd.exam_visits, 0) AS exam_visits
        FROM daily_dates dd
        LEFT JOIN mz_daily md ON md.d = dd.d
        LEFT JOIN zy_daily zd ON zd.d = dd.d
        LEFT JOIN jc_daily jd ON jd.d = dd.d
        ORDER BY dd.d
    ),
    dept_rank AS (
        WITH m AS (SELECT ksdm, MAX(ksmc) AS ksmc, SUM(zfy) AS mz_rev FROM mz GROUP BY ksdm),
             z AS (SELECT ksdm, MAX(ksmc) AS ksmc, SUM(zfy) AS zy_rev FROM zy GROUP BY ksdm)
        SELECT
            COALESCE(m.ksdm, z.ksdm) AS dept_code,
            COALESCE(m.ksmc, z.ksmc) AS dept_name,
            COALESCE(m.mz_rev, 0) AS mz_revenue,
            COALESCE(z.zy_rev, 0) AS zy_revenue,
            COALESCE(m.mz_rev, 0) + COALESCE(z.zy_rev, 0) AS total_revenue
        FROM m FULL OUTER JOIN z ON m.ksdm = z.ksdm
        ORDER BY total_revenue DESC
    ),
    exam_agg AS (
        SELECT
            jcxm AS exam_item,
            zxksmc AS exec_dept,
            COUNT(DISTINCT jzlsh) AS exam_visits,
            COUNT(*) AS exam_items,
            SUM(jcfy) AS exam_fee
        FROM jc
        GROUP BY jcxm, zxksmc
        ORDER BY exam_fee DESC
    ),
    depts AS (
        {depts_sql}
    )
    SELECT json_build_object(
        'role', '{role}',
        'locked_dept', '{effective_dept if role == "dept" else ""}',
        'kpi', (SELECT row_to_json(kpi) FROM kpi),
        'daily', COALESCE((SELECT json_agg(daily) FROM daily), '[]'::json),
        'dept_rank', COALESCE((SELECT json_agg(dept_rank) FROM dept_rank), '[]'::json),
        'exam_items', COALESCE((SELECT json_agg(exam_agg) FROM exam_agg), '[]'::json),
        'depts', COALESCE((SELECT json_agg(depts) FROM depts), '[]'::json),
        'low_stock_count', {stock_count},
        'critical_lab_count', (SELECT COUNT(*) FROM public.his_lab_orders
                               WHERE is_critical=1 AND lab_status='COMPLETED' {lab_scope})
    );
    """
    return query_pg_json(sql)


def _date_value(raw, fallback):
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        return fallback


def _effective_department(requested, user):
    candidate = user.get("dept_code") if user["role"] == "dept" else (
        requested if user["role"] == "admin" else ""
    )
    if DEPT_RE.fullmatch(candidate or ""):
        return candidate
    if user["role"] == "dept":
        raise ValueError("当前账号未配置有效的科室")
    return ""


def _decline(current, previous):
    return (previous - current) * 100 / previous if previous > 0 else 0


def build_overview(start_date: str, end_date: str, requested_dept: str, user: dict):
    """Add an equal-length prior period and scoped operating signals."""
    start = _date_value(start_date, date(2026, 11, 10))
    end = _date_value(end_date, date.fromisoformat(default_end_date()))
    data = _build_overview_raw(start.isoformat(), end.isoformat(), requested_dept, user)
    length = (end - start).days + 1
    previous = {}
    if 0 < length < start.toordinal():
        previous = _build_overview_raw(
            (start - timedelta(days=length)).isoformat(),
            (start - timedelta(days=1)).isoformat(), requested_dept, user,
        )

    role = user["role"]
    dept = _effective_department(requested_dept, user)
    signals = []

    def add(code, level, title, detail, department=dept, page="bi", tab="overview"):
        signals.append({"code": code, "level": level, "title": title, "detail": detail,
                        "dept_code": department, "target_page": page, "target_tab": tab})

    current_kpi, previous_kpi = data.get("kpi") or {}, previous.get("kpi") or {}
    volume = _decline(current_kpi.get("mz_visits", 0), previous_kpi.get("mz_visits", 0))
    if volume >= 5:
        add("SERVICE_DECLINE", "high" if role == "guest" else "warn", "门诊服务量下降",
            f"本期门诊人次较上期下降 {volume:.1f}%")

    if role != "guest":
        def revenue(kpi):
            return Decimal(str(kpi.get("mz_revenue", 0))) + Decimal(str(kpi.get("zy_revenue", 0)))

        decline = _decline(revenue(current_kpi), revenue(previous_kpi))
        if decline >= 5:
            add("REVENUE_DECLINE", "high", "医疗总收入下降", f"本期总收入较上期下降 {decline:.1f}%")
        current_by_dept = {row["dept_code"]: row for row in data.get("dept_rank", [])}
        for old in previous.get("dept_rank", []):
            code = old["dept_code"]
            if not code or (dept and code != dept):
                continue
            current = Decimal(str(current_by_dept.get(code, {}).get("total_revenue", 0)))
            decline = _decline(current, Decimal(str(old["total_revenue"])))
            if decline >= 8:
                title = f'{old["dept_name"]}收入下降'
                add("DEPT_REVENUE_DECLINE", "high", title, f"较上期下降 {decline:.1f}%",
                    department=code, tab="dept")
        if role == "admin" and data.get("low_stock_count"):
            add("LOW_STOCK", "warn", "低库存药品预警",
                f'当前有 {data["low_stock_count"]} 项药品低于库存预警线',
                department="", page="his", tab="pharm")
        if data.get("critical_lab_count"):
            add("CRITICAL_LAB", "high", "已报告危急值",
                f'当前有 {data["critical_lab_count"]} 项检验报告标记危急值', page="his", tab="lab")

    return {**data, "prev_daily": previous.get("daily", []), "prev_kpi": previous_kpi, "signals": signals}


EXPLORE_METRICS = {
    "mz_visits": ("门诊人次", ("mz",), "COUNT(*)", False),
    "exam_items": ("检查项次", ("exam",), "COUNT(*)", False),
    "exam_visits": ("检查人次", ("exam",), "COUNT(DISTINCT visit_id)", False),
    "mz_revenue": ("门诊收入", ("mz",), "COALESCE(SUM(amount), 0)", True),
    "zy_revenue": ("住院收入", ("zy",), "COALESCE(SUM(amount), 0)", True),
    "total_revenue": ("医疗总收入", ("mz", "zy"), "COALESCE(SUM(amount), 0)", True),
    "total_insurance": ("医保总额", ("mz", "zy"), "COALESCE(SUM(amount), 0)", True),
    "avg_stay_days": ("平均住院日", ("zy",), "COALESCE(ROUND(AVG(amount), 1), 0)", False),
}
PUBLIC_METRICS = {"mz_visits", "exam_items", "exam_visits"}
EXPLORE_DIMENSIONS = {
    "day": ("按日", "TO_CHAR(biz_date, 'YYYY-MM-DD')", "code", "code"),
    "week": ("按周", "TO_CHAR(DATE_TRUNC('week', biz_date), 'YYYY-MM-DD')", "code", "code"),
    "dept": ("按科室", "dept_code", "MAX(dept_name)", "value DESC, code"),
    "exam": ("按检查项目", "exam_item", "code", "value DESC, code"),
}


def build_bi_explore(metric: str, dim: str, start_date: str, end_date: str,
                     requested_dept: str, user: dict) -> dict:
    """Group authorized facts once, and calculate the total over those same facts."""
    role = user["role"]
    if role == "guest" and metric not in PUBLIC_METRICS:
        raise ValueError("访客权限仅支持非财务服务量探索")
    if metric not in EXPLORE_METRICS:
        raise ValueError("不支持的 BI 探索指标")
    if dim not in EXPLORE_DIMENSIONS:
        raise ValueError("不支持的 BI 探索维度")
    label, sources, aggregate, currency = EXPLORE_METRICS[metric]
    if dim == "exam" and sources != ("exam",):
        raise ValueError("该指标不支持按检查项目维度探索")
    start = _date_value(start_date, date(2026, 11, 10))
    end = _date_value(end_date, date.fromisoformat(default_end_date()))
    if end < start:
        raise ValueError("开始日期不能晚于结束日期")
    dept = _effective_department(requested_dept, user)
    scope = f"AND ksdm = '{dept}'" if dept else ""
    exam_scope = f"AND m.ksdm = '{dept}'" if dept else ""
    amount = {"total_insurance": "ybje", "avg_stay_days": "zyts"}.get(metric, "zfy" if currency else "0")
    facts = {
        "mz": f"""
            SELECT jsrq AS biz_date, ksdm AS dept_code, ksmc AS dept_name,
                   '' AS exam_item, jzlsh AS visit_id, {amount}::numeric AS amount
            FROM public.ods_mz_jsmxb
            WHERE jsrq BETWEEN '{start}' AND '{end}' {scope}
        """,
        "zy": f"""
            SELECT cyrq AS biz_date, ksdm AS dept_code, ksmc AS dept_name,
                   '' AS exam_item, zylsh AS visit_id, {amount}::numeric AS amount
            FROM public.ods_zy_jsmxb
            WHERE cyrq BETWEEN '{start}' AND '{end}' {scope}
        """,
        "exam": f"""
            SELECT j.jcrq AS biz_date, COALESCE(m.ksdm, '') AS dept_code,
                   COALESCE(m.ksmc, '未关联科室') AS dept_name,
                   j.jcxm AS exam_item, j.jzlsh AS visit_id, 0::numeric AS amount
            FROM public.ods_mz_jcmxb j
            LEFT JOIN public.ods_mz_jsmxb m ON j.jzlsh = m.jzlsh
            WHERE j.jcrq BETWEEN '{start}' AND '{end}' {exam_scope}
        """,
    }
    dim_label, group, row_label, ordering = EXPLORE_DIMENSIONS[dim]
    union = " UNION ALL ".join(facts[source] for source in sources)
    result = query_pg_json(f"""
        WITH facts AS ({union}),
        buckets AS (
            SELECT {group} AS code, {row_label if row_label != "code" else group} AS label,
                   {aggregate} AS value, '' AS secondary
            FROM facts GROUP BY {group}
        )
        SELECT json_build_object(
            'rows', (SELECT COALESCE(json_agg(buckets ORDER BY {ordering}), '[]'::json) FROM buckets),
            'total', (SELECT {aggregate} FROM facts)
        );
    """)
    return {"role": role, "metric": metric, "metric_label": label, "is_currency": currency,
            "dim": dim, "dim_label": dim_label, "rows": result["rows"], "total": result["total"]}


def excel_text(val) -> str:
    return f"\t{val}" if val is not None and str(val) != "" else ""


def build_export_csv(export_type: str, qs: dict, user: dict, cdr_patients_fn, mdm_data_fn):
    buf = io.StringIO()
    w = csv.writer(buf)
    role = user["role"]

    if export_type == "bi_daily":
        start_date = qs.get("start", ["2026-11-10"])[0]
        end_date = qs.get("end", [default_end_date()])[0]
        dept = qs.get("dept", [""])[0]
        data = build_overview(start_date, end_date, dept, user)
        if role == "guest":
            w.writerow(["日期", "门诊服务人次", "门诊检查人次"])
            for r in data.get("daily", []):
                w.writerow([excel_text(r["biz_date"]), r["mz_visits"], r["exam_visits"]])
        else:
            w.writerow(["日期", "门诊收入(元)", "住院收入(元)", "医保总额(元)", "检查费用(元)"])
            for r in data.get("daily", []):
                w.writerow([excel_text(r["biz_date"]), r["mz_revenue"], r["zy_revenue"], r["total_insurance"], r["exam_fee"]])
        filename = f"bi_daily_{role}.csv"
    elif export_type == "cdr_patients":
        q = qs.get("q", [""])[0]
        data = cdr_patients_fn(q, "", user)
        w.writerow(["患者编号", "就诊次数", "检查项次", "最近就诊日期", "涉及科室", "累计费用(元)"])
        for p in data.get("patients", []):
            fee = "已脱敏" if data["masked"] else p["total_fee"]
            w.writerow([p["hzbh_display"], p["visit_cnt"], p["exam_cnt"], excel_text(p["last_visit_date"]), p["depts"], fee])
        filename = f"cdr_patients_{role}.csv"
    elif export_type == "mdm_employees":
        q = qs.get("q", [""])[0]
        data = mdm_data_fn(q, user)
        w.writerow(["工号", "姓名", "性别", "职称", "科室编码", "所属科室", "联系电话", "状态", "更新时间"])
        for e in data.get("employees", []):
            st = "在职" if e["status"] == 1 else "离职/停用"
            w.writerow([e["emp_no"], e["emp_name"], e["gender"], e["title"], e["dept_code"], e["dept_name"], excel_text(e["phone"]), st, excel_text(e["updated_at"])])
        filename = f"mdm_employees_{role}.csv"
    elif export_type == "mdm_mappings":
        data = mdm_data_fn("", user)
        w.writerow(["映射ID", "来源系统", "外系统编码", "外系统名称", "目标科室编码", "标准科室名称", "状态", "更新时间"])
        for m in data.get("mappings", []):
            st = "生效" if m["status"] == 1 else "停用"
            w.writerow([m["map_id"], m["source_system"], excel_text(m["source_code"]), m["source_name"], m["target_code"], m["target_name"], st, excel_text(m["updated_at"])])
        filename = f"mdm_mappings_{role}.csv"
    else:
        return None, None

    return filename, ("\ufeff" + buf.getvalue()).encode("utf-8")
