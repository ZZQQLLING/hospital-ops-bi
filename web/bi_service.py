"""BI overview analytics and RBAC CSV export service."""
import csv
from datetime import date
import io
import re

from db import query_pg_json

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEPT_RE = re.compile(r"^D\d{2}$")


def default_end_date() -> str:
    return "2026-12-14"


def build_overview(start_date: str, end_date: str, requested_dept: str, user: dict):
    if not DATE_RE.match(start_date):
        start_date = "2026-11-10"
    if not DATE_RE.match(end_date):
        end_date = default_end_date()

    role = user["role"]

    if role == "dept":
        effective_dept = user["dept_code"]
    elif role == "admin" and DEPT_RE.match(requested_dept):
        effective_dept = requested_dept
    else:
        effective_dept = ""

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
        WITH m AS (SELECT ksdm, ksmc, SUM(zfy) AS mz_rev FROM mz GROUP BY ksdm, ksmc),
             z AS (SELECT ksdm, ksmc, SUM(zfy) AS zy_rev FROM zy GROUP BY ksdm, ksmc)
        SELECT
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
        'locked_dept', '{user["dept_code"] or ""}',
        'kpi', (SELECT row_to_json(kpi) FROM kpi),
        'daily', COALESCE((SELECT json_agg(daily) FROM daily), '[]'::json),
        'dept_rank', COALESCE((SELECT json_agg(dept_rank) FROM dept_rank), '[]'::json),
        'exam_items', COALESCE((SELECT json_agg(exam_agg) FROM exam_agg), '[]'::json),
        'depts', COALESCE((SELECT json_agg(depts) FROM depts), '[]'::json)
    );
    """
    return query_pg_json(sql)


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
