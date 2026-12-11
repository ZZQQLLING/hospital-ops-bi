#!/usr/bin/env python3
"""
Mini Hospital Operations & MDM Platform Backend (with Backend-Enforced RBAC)
Roles:
  - admin  (admin / admin123):  Full hospital BI + full MDM read/write (add/toggle staff)
  - cardio (cardio / 123456):   Locked to D01 (心内科) in both BI & MDM (read-only)
  - guest  (guest / 123456):    Public non-financial BI + masked active staff directory (read-only)
"""
import csv
import io
import json
import os
import re
import secrets
import subprocess
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

WEB_DIR = os.path.dirname(os.path.abspath(__file__))
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEPT_RE = re.compile(r"^D\d{2}$")
EMP_NO_RE = re.compile(r"^[A-Za-z0-9_-]{3,20}$")
PHONE_RE = re.compile(r"^[0-9-]{7,20}$")
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,30}$")
SOURCE_SYSTEMS = {"HIS", "LIS", "PACS", "EMR"}

USERS = {
    "admin": {
        "password": "admin123",
        "role": "admin",
        "display_name": "全院院长 (全知全能)",
        "dept_code": None,
        "dept_name": "全院科室",
    },
    "cardio": {
        "password": "123456",
        "role": "dept",
        "display_name": "心内科主任 (仅限心内科)",
        "dept_code": "D01",
        "dept_name": "心内科",
    },
    "guest": {
        "password": "123456",
        "role": "guest",
        "display_name": "公开访客 (仅限公开指标)",
        "dept_code": None,
        "dept_name": "全院公开视角",
    },
}

SESSIONS = {}


def sql_escape(s: str) -> str:
    return s.replace("'", "''")


def query_pg_json(sql: str):
    cmd = [
        "docker", "exec", "postgres17",
        "psql", "-U", "postgres", "-d", "hospital_ops",
        "-t", "-A", "-c", sql,
    ]
    res = subprocess.run(cmd, capture_output=True, encoding="utf-8", check=True)
    raw = res.stdout.strip()
    return json.loads(raw) if raw else {}


def exec_pg(sql: str):
    cmd = [
        "docker", "exec", "postgres17",
        "psql", "-U", "postgres", "-d", "hospital_ops",
        "-v", "ON_ERROR_STOP=1", "-c", sql,
    ]
    subprocess.run(cmd, capture_output=True, encoding="utf-8", check=True)

def write_audit(operator: str, action: str, entity_type: str, entity_id: str, old_val: str, new_val: str):
    sql = (
        "INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value) "
        f"VALUES ('{sql_escape(operator)}', '{sql_escape(action)}', '{sql_escape(entity_type)}', "
        f"'{sql_escape(entity_id)}', '{sql_escape(old_val)}', '{sql_escape(new_val)}');"
    )
    exec_pg(sql)

def build_overview(start_date: str, end_date: str, requested_dept: str, user: dict):
    if not DATE_RE.match(start_date):
        start_date = "2026-11-10"
    if not DATE_RE.match(end_date):
        end_date = "2026-12-09"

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
        f"AND jzlsh IN (SELECT jzlsh FROM ods_mz_jsmxb WHERE ksdm = '{effective_dept}')"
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
                (SELECT COUNT(*) FROM mz WHERE jsrq = dd.d) AS mz_visits,
                (SELECT COUNT(DISTINCT jzlsh) FROM jc WHERE jcrq = dd.d) AS exam_visits
            FROM daily_dates dd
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
    daily AS (
        SELECT
            to_char(dd.d, 'YYYY-MM-DD') AS biz_date,
            COALESCE((SELECT SUM(zfy) FROM mz WHERE jsrq = dd.d), 0) AS mz_revenue,
            COALESCE((SELECT SUM(zfy) FROM zy WHERE cyrq = dd.d), 0) AS zy_revenue,
            COALESCE((SELECT SUM(ybje) FROM mz WHERE jsrq = dd.d), 0)
              + COALESCE((SELECT SUM(ybje) FROM zy WHERE cyrq = dd.d), 0) AS total_insurance,
            COALESCE((SELECT SUM(jcfy) FROM jc WHERE jcrq = dd.d), 0) AS exam_fee
        FROM daily_dates dd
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


def build_mdm_data(q: str, user: dict):
    role = user["role"]
    q_clean = sql_escape(q.strip())
    search_emp = (
        f"AND (e.emp_no ILIKE '%{q_clean}%' OR e.emp_name ILIKE '%{q_clean}%' OR d.dept_name ILIKE '%{q_clean}%' OR e.title ILIKE '%{q_clean}%')"
        if q_clean else ""
    )

    if role == "dept":
        emp_scope = f"AND e.dept_code = '{user['dept_code']}'"
        dept_scope = f"WHERE d.dept_code = '{user['dept_code']}'"
        map_scope = f"AND m.target_code = '{user['dept_code']}'"
        phone_expr = "e.phone"
    elif role == "guest":
        # Public view: active staff only + backend phone masking (138****1001)
        emp_scope = "AND e.status = 1"
        dept_scope = "WHERE d.status = 1"
        map_scope = "AND m.status = 1"
        phone_expr = "CASE WHEN length(e.phone) >= 7 THEN left(e.phone, 3) || '****' || right(e.phone, 4) ELSE '****' END"
    else:
        emp_scope = ""
        dept_scope = ""
        map_scope = ""
        phone_expr = "e.phone"

    sql = f"""
    WITH emps AS (
        SELECT
            e.emp_no,
            e.emp_name,
            e.gender,
            e.title,
            e.dept_code,
            d.dept_name,
            {phone_expr} AS phone,
            e.status,
            to_char(e.updated_at, 'YYYY-MM-DD HH24:MI') AS updated_at
        FROM public.mdm_employees e
        JOIN public.mdm_departments d ON e.dept_code = d.dept_code
        WHERE 1=1 {emp_scope} {search_emp}
        ORDER BY e.status DESC, e.emp_no
    ),
    depts AS (
        SELECT
            d.dept_code,
            d.dept_name,
            d.dept_type,
            d.status,
            (SELECT COUNT(*) FROM public.mdm_employees e WHERE e.dept_code = d.dept_code AND e.status = 1) AS active_staff_cnt
        FROM public.mdm_departments d
        {dept_scope}
        ORDER BY d.dept_code
    ),
    dicts AS (
        SELECT dict_type, dict_type_cn, dict_code, dict_name, status
        FROM public.mdm_dict_values
        ORDER BY dict_type, dict_code
    ),
    audits AS (
        SELECT log_id, operator, action, entity_type, entity_id,
               COALESCE(old_value, '-') AS old_value,
               COALESCE(new_value, '-') AS new_value,
               to_char(created_at, 'YYYY-MM-DD HH24:MI:SS') AS created_at
        FROM public.mdm_audit_log
        ORDER BY log_id DESC
        LIMIT 30
    ),
    mappings AS (
        SELECT
            m.map_id,
            m.source_system,
            m.source_code,
            m.source_name,
            m.target_type,
            m.target_code,
            d.dept_name AS target_name,
            m.status,
            to_char(m.updated_at, 'YYYY-MM-DD HH24:MI') AS updated_at
        FROM public.mdm_code_mapping m
        JOIN public.mdm_departments d ON m.target_code = d.dept_code
        WHERE 1=1 {map_scope}
        ORDER BY m.status DESC, m.target_code, m.source_system, m.map_id
    ),
    quality_rules AS (
        SELECT
            'MQ-01' AS rule_code,
            '启用科室编码映射覆盖率' AS rule_name,
            (SELECT COUNT(*) FROM public.mdm_departments d
             WHERE d.status = 1 AND NOT EXISTS (
                 SELECT 1 FROM public.mdm_code_mapping m
                 WHERE m.target_code = d.dept_code AND m.status = 1
             )) AS issue_cnt,
            COALESCE((
                SELECT '未映射科室：' || STRING_AGG(d.dept_code || ' ' || d.dept_name, '、' ORDER BY d.dept_code)
                FROM public.mdm_departments d
                WHERE d.status = 1 AND NOT EXISTS (
                    SELECT 1 FROM public.mdm_code_mapping m
                    WHERE m.target_code = d.dept_code AND m.status = 1
                )
            ), '全部启用科室均已建立有效外系统映射') AS detail
        UNION ALL
        SELECT
            'MQ-02',
            '在职医护手机号合规性 (11位)',
            (SELECT COUNT(*) FROM public.mdm_employees WHERE status = 1 AND phone !~ '^[0-9]{{11}}$'),
            CASE WHEN (SELECT COUNT(*) FROM public.mdm_employees WHERE status = 1 AND phone !~ '^[0-9]{{11}}$') = 0
                 THEN '所有在职人员手机号格式合规'
                 ELSE '存在非 11 位数字的在职人员手机号' END
        UNION ALL
        SELECT
            'MQ-03',
            '组织归属有效性 (停用科室无在职员工)',
            (SELECT COUNT(*) FROM public.mdm_employees e
             JOIN public.mdm_departments d ON e.dept_code = d.dept_code
             WHERE e.status = 1 AND d.status = 0),
            CASE WHEN (SELECT COUNT(*) FROM public.mdm_employees e
                       JOIN public.mdm_departments d ON e.dept_code = d.dept_code
                       WHERE e.status = 1 AND d.status = 0) = 0
                 THEN '无归属至停用科室的在职员工'
                 ELSE '存在在职员工挂靠在已停用科室下' END
        UNION ALL
        SELECT
            'MQ-04',
            '编码映射目标有效性 (不指向停用科室)',
            (SELECT COUNT(*) FROM public.mdm_code_mapping m
             JOIN public.mdm_departments d ON m.target_code = d.dept_code
             WHERE m.status = 1 AND d.status = 0),
            CASE WHEN (SELECT COUNT(*) FROM public.mdm_code_mapping m
                       JOIN public.mdm_departments d ON m.target_code = d.dept_code
                       WHERE m.status = 1 AND d.status = 0) = 0
                 THEN '全部生效映射均指向启用状态的标准科室'
                 ELSE '存在生效映射指向已停用科室' END
    )
    SELECT json_build_object(
        'role', '{role}',
        'can_edit', {'true' if role == 'admin' else 'false'},
        'employees', COALESCE((SELECT json_agg(emps) FROM emps), '[]'::json),
        'departments', COALESCE((SELECT json_agg(depts) FROM depts), '[]'::json),
        'dicts', COALESCE((SELECT json_agg(dicts) FROM dicts), '[]'::json),
        'audits', {("COALESCE((SELECT json_agg(audits) FROM audits), '[]'::json)" if role == "admin" else "'[]'::json")},
        'mappings', COALESCE((SELECT json_agg(mappings) FROM mappings), '[]'::json),
        'quality', json_build_object(
            'total_rules', (SELECT COUNT(*) FROM quality_rules),
            'passed_rules', (SELECT COUNT(*) FROM quality_rules WHERE issue_cnt = 0),
            'score', (SELECT ROUND(COUNT(*) FILTER (WHERE issue_cnt = 0) * 100.0 / GREATEST(COUNT(*), 1))::int FROM quality_rules),
            'rules', COALESCE((SELECT json_agg(quality_rules) FROM quality_rules), '[]'::json)
        )
    );
    """
    return query_pg_json(sql)



def build_cdr_assets(user: dict):
    sql = """
    WITH tbls AS (
        SELECT
            c.relname AS table_name,
            CASE
                WHEN c.relname LIKE 'ods_%' THEN 'ODS 临床明细'
                WHEN c.relname LIKE 'mdm_audit%' THEN 'AUDIT 审计留痕'
                WHEN c.relname LIKE 'mdm_%' THEN 'MDM 主数据'
                ELSE 'OTHER'
            END AS layer,
            (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text::int AS row_count,
            pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r'
        ORDER BY layer, c.relname
    ),
    qc AS (
        SELECT 'QC-01' AS rule_code, '门诊费用勾稽校验 (总费=医保+自费)' AS rule_name, 'ods_mz_jsmxb' AS target_table,
               (SELECT COUNT(*) FROM public.ods_mz_jsmxb WHERE zfy <> ybje + zfje) AS error_cnt
        UNION ALL
        SELECT 'QC-02', '住院费用勾稽校验 (总费=医保+自费)', 'ods_zy_jsmxb',
               (SELECT COUNT(*) FROM public.ods_zy_jsmxb WHERE zfy <> ybje + zfje)
        UNION ALL
        SELECT 'QC-03', '门诊检查关联完整性校验 (无孤儿检查单)', 'ods_mz_jcmxb',
               (SELECT COUNT(*) FROM public.ods_mz_jcmxb j WHERE NOT EXISTS (SELECT 1 FROM public.ods_mz_jsmxb m WHERE m.jzlsh = j.jzlsh))
        UNION ALL
        SELECT 'QC-04', '医护主数据手机号格式校验 (11位数字)', 'mdm_employees',
               (SELECT COUNT(*) FROM public.mdm_employees WHERE phone !~ '^[0-9]{11}$')
    )
    SELECT json_build_object(
        'summary', json_build_object(
            'table_count', (SELECT COUNT(*) FROM tbls),
            'total_rows', COALESCE((SELECT SUM(row_count) FROM tbls), 0),
            'qc_total', (SELECT COUNT(*) FROM qc),
            'qc_passed', (SELECT COUNT(*) FROM qc WHERE error_cnt = 0)
        ),
        'tables', COALESCE((SELECT json_agg(tbls) FROM tbls), '[]'::json),
        'qc_rules', COALESCE((SELECT json_agg(qc) FROM qc), '[]'::json)
    );
    """
    return query_pg_json(sql)


def build_cdr_patients(q: str, selected_hzbh: str, user: dict):
    role = user["role"]
    q_clean = sql_escape(q.strip())
    hz_clean = sql_escape(selected_hzbh.strip())

    dept_where = f"AND m.ksdm = '{user['dept_code']}'" if role == "dept" else ""
    search_where = f"AND (m.hzbh ILIKE '%{q_clean}%' OR m.ksmc ILIKE '%{q_clean}%')" if q_clean else ""
    hz_display = (
        "left(hzbh, 1) || '***' || right(hzbh, 2)"
        if role == "guest" else "hzbh"
    )
    fee_display = "NULL::numeric" if role == "guest" else "SUM(m.zfy)"

    sql_list = f"""
    WITH pts AS (
        SELECT
            m.hzbh AS raw_hzbh,
            {hz_display} AS hzbh_display,
            COUNT(*) AS visit_cnt,
            (SELECT COUNT(*) FROM public.ods_mz_jcmxb j WHERE j.jzlsh = ANY(ARRAY_AGG(m.jzlsh))) AS exam_cnt,
            to_char(MAX(m.jsrq), 'YYYY-MM-DD') AS last_visit_date,
            STRING_AGG(DISTINCT m.ksmc, '、') AS depts,
            {fee_display} AS total_fee
        FROM public.ods_mz_jsmxb m
        WHERE 1=1 {dept_where} {search_where}
        GROUP BY m.hzbh
        ORDER BY visit_cnt DESC, last_visit_date DESC, m.hzbh
        LIMIT 25
    )
    SELECT COALESCE(json_agg(pts), '[]'::json) FROM pts;
    """
    patients = query_pg_json(sql_list)

    timeline = []
    target_hz = hz_clean or (patients[0]["raw_hzbh"] if patients else "")
    if target_hz:
        zfy_col = "NULL::numeric" if role == "guest" else "m.zfy"
        yb_col = "NULL::numeric" if role == "guest" else "m.ybje"
        zf_col = "NULL::numeric" if role == "guest" else "m.zfje"
        jcfy_col = "NULL::numeric" if role == "guest" else "j.jcfy"
        sql_tl = f"""
        WITH visits AS (
            SELECT
                m.jzlsh,
                to_char(m.jsrq, 'YYYY-MM-DD') AS visit_date,
                m.ksdm,
                m.ksmc,
                {zfy_col} AS zfy,
                {yb_col} AS ybje,
                {zf_col} AS zfje,
                COALESCE((
                    SELECT json_agg(json_build_object(
                        'jcid', j.jcid,
                        'jcxm', j.jcxm,
                        'zxksmc', j.zxksmc,
                        'jcfy', {jcfy_col}
                    ) ORDER BY j.jcid)
                    FROM public.ods_mz_jcmxb j
                    WHERE j.jzlsh = m.jzlsh
                ), '[]'::json) AS exams
            FROM public.ods_mz_jsmxb m
            WHERE m.hzbh = '{sql_escape(target_hz)}' {dept_where}
            ORDER BY m.jsrq DESC, m.jzlsh DESC
        )
        SELECT COALESCE(json_agg(visits), '[]'::json) FROM visits;
        """
        timeline = query_pg_json(sql_tl)

    return {
        "role": role,
        "masked": role == "guest",
        "selected_hzbh": target_hz,
        "patients": patients,
        "timeline": timeline,
    }


def excel_text(val) -> str:
    return f"\t{val}" if val is not None and str(val) != "" else ""


def build_export_csv(export_type: str, qs: dict, user: dict):
    buf = io.StringIO()
    w = csv.writer(buf)
    role = user["role"]

    if export_type == "bi_daily":
        start_date = qs.get("start", ["2026-11-10"])[0]
        end_date = qs.get("end", ["2026-12-09"])[0]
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
        data = build_cdr_patients(q, "", user)
        w.writerow(["患者编号", "就诊次数", "检查项次", "最近就诊日期", "涉及科室", "累计费用(元)"])
        for p in data.get("patients", []):
            fee = "已脱敏" if data["masked"] else p["total_fee"]
            w.writerow([p["hzbh_display"], p["visit_cnt"], p["exam_cnt"], excel_text(p["last_visit_date"]), p["depts"], fee])
        filename = f"cdr_patients_{role}.csv"
    elif export_type == "mdm_employees":
        q = qs.get("q", [""])[0]
        data = build_mdm_data(q, user)
        w.writerow(["工号", "姓名", "性别", "职称", "科室编码", "所属科室", "联系电话", "状态", "更新时间"])
        for e in data.get("employees", []):
            st = "在职" if e["status"] == 1 else "离职/停用"
            w.writerow([e["emp_no"], e["emp_name"], e["gender"], e["title"], e["dept_code"], e["dept_name"], excel_text(e["phone"]), st, excel_text(e["updated_at"])])
        filename = f"mdm_employees_{role}.csv"
    elif export_type == "mdm_mappings":
        data = build_mdm_data("", user)
        w.writerow(["映射ID", "来源系统", "外系统编码", "外系统名称", "目标科室编码", "标准科室名称", "状态", "更新时间"])
        for m in data.get("mappings", []):
            st = "生效" if m["status"] == 1 else "停用"
            w.writerow([m["map_id"], m["source_system"], excel_text(m["source_code"]), m["source_name"], m["target_code"], m["target_name"], st, excel_text(m["updated_at"])])
        filename = f"mdm_mappings_{role}.csv"
    else:
        return None, None

    # Prepend UTF-8 BOM so Excel on Windows opens Chinese characters without mojibake
    return filename, ("\ufeff" + buf.getvalue()).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _current_user(self):
        raw_cookie = self.headers.get("Cookie", "")
        c = SimpleCookie()
        c.load(raw_cookie)
        sid = c["session_id"].value if "session_id" in c else None
        return SESSIONS.get(sid) if sid else None

    def _send_json(self, data, status=200, extra_headers=None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            with open(os.path.join(WEB_DIR, "index.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/me":
            user = self._current_user()
            if not user:
                self._send_json({"authenticated": False}, 401)
                return
            self._send_json({
                "authenticated": True,
                "username": user["username"],
                "role": user["role"],
                "display_name": user["display_name"],
                "dept_code": user["dept_code"],
                "dept_name": user["dept_name"],
            })
        elif parsed.path == "/api/overview":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            qs = parse_qs(parsed.query)
            start_date = qs.get("start", ["2026-11-10"])[0]
            end_date = qs.get("end", ["2026-12-09"])[0]
            dept = qs.get("dept", [""])[0]
            try:
                self._send_json(build_overview(start_date, end_date, dept, user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/cdr/assets":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            try:
                self._send_json(build_cdr_assets(user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/cdr/patients":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            qs = parse_qs(parsed.query)
            q = qs.get("q", [""])[0]
            hzbh = qs.get("hzbh", [""])[0]
            try:
                self._send_json(build_cdr_patients(q, hzbh, user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/mdm/data":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            qs = parse_qs(parsed.query)
            q = qs.get("q", [""])[0]
            try:
                self._send_json(build_mdm_data(q, user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/export":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            qs = parse_qs(parsed.query)
            export_type = qs.get("type", [""])[0]
            try:
                filename, content = build_export_csv(export_type, qs, user)
                if not filename:
                    self._send_json({"error": "不支持的导出类型"}, 400)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        else:
            self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}

        if parsed.path == "/api/login":
            username = str(payload.get("username", "")).strip()
            password = str(payload.get("password", ""))
            u = USERS.get(username)
            if not u or u["password"] != password:
                self._send_json({"error": "账号或密码错误"}, 401)
                return
            sid = secrets.token_hex(24)
            SESSIONS[sid] = {
                "username": username,
                "role": u["role"],
                "display_name": u["display_name"],
                "dept_code": u["dept_code"],
                "dept_name": u["dept_name"],
            }
            self._send_json(
                {"ok": True, "user": SESSIONS[sid]},
                200,
                [("Set-Cookie", f"session_id={sid}; Path=/; HttpOnly; SameSite=Lax")],
            )
        elif parsed.path == "/api/logout":
            raw_cookie = self.headers.get("Cookie", "")
            c = SimpleCookie()
            c.load(raw_cookie)
            if "session_id" in c:
                SESSIONS.pop(c["session_id"].value, None)
            self._send_json(
                {"ok": True},
                200,
                [("Set-Cookie", "session_id=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")],
            )
        elif parsed.path == "/api/mdm/employees":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            if user["role"] != "admin":
                self._send_json({"error": "权限不足：仅全院管理员可新增主数据"}, 403)
                return
            emp_no = str(payload.get("emp_no", "")).strip().upper()
            emp_name = str(payload.get("emp_name", "")).strip()
            gender = str(payload.get("gender", "男")).strip()
            title = str(payload.get("title", "主治医师")).strip()
            dept_code = str(payload.get("dept_code", "")).strip().upper()
            phone = str(payload.get("phone", "")).strip()
            if not EMP_NO_RE.match(emp_no) or not emp_name or not DEPT_RE.match(dept_code) or not PHONE_RE.match(phone):
                self._send_json({"error": "请填写合法的工号(如 EMP1014)、姓名、科室和手机号"}, 400)
                return
            try:
                sql = (
                    f"INSERT INTO public.mdm_employees (emp_no, emp_name, gender, title, dept_code, phone, status) "
                    f"VALUES ('{sql_escape(emp_no)}', '{sql_escape(emp_name)}', '{sql_escape(gender)}', "
                    f"'{sql_escape(title)}', '{sql_escape(dept_code)}', '{sql_escape(phone)}', 1);"
                )
                exec_pg(sql)
                write_audit(user["username"],"CREATE","EMPLOYEE",emp_no,"-",f"{emp_name}({title},{dept_code})")
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"error": "新增失败（工号可能已存在）：" + str(e)}, 400)
        elif parsed.path == "/api/mdm/employees/toggle":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            if user["role"] != "admin":
                self._send_json({"error": "权限不足：仅全院管理员可修改员工状态"}, 403)
                return
            emp_no = str(payload.get("emp_no", "")).strip().upper()
            if not EMP_NO_RE.match(emp_no):
                self._send_json({"error": "非法工号"}, 400)
                return
            try:
                sql = (
                    f"UPDATE public.mdm_employees "
                    f"SET status = CASE WHEN status = 1 THEN 0 ELSE 1 END, updated_at = NOW() "
                    f"WHERE emp_no = '{sql_escape(emp_no)}';"
                )
                exec_pg(sql)
                write_audit(user["username"], "TOGGLE", "EMPLOYEE", emp_no, "原状态", "切换在职/离职状态")
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/mdm/mappings":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            if user["role"] != "admin":
                self._send_json({"error": "权限不足：仅全院管理员可新增编码映射"}, 403)
                return
            source_system = str(payload.get("source_system", "")).strip().upper()
            source_code = str(payload.get("source_code", "")).strip()
            source_name = str(payload.get("source_name", "")).strip()
            target_code = str(payload.get("target_code", "")).strip().upper()
            if source_system not in SOURCE_SYSTEMS or not CODE_RE.match(source_code) or not source_name or not DEPT_RE.match(target_code):
                self._send_json({"error": "请填写合法的来源系统(HIS/LIS/PACS/EMR)、原始编码、原始名称及目标标准科室"}, 400)
                return
            try:
                sql = (
                    "INSERT INTO public.mdm_code_mapping (source_system, source_code, source_name, target_type, target_code, status) "
                    f"VALUES ('{sql_escape(source_system)}', '{sql_escape(source_code)}', '{sql_escape(source_name)}', "
                    f"'DEPARTMENT', '{sql_escape(target_code)}', 1);"
                )
                exec_pg(sql)
                write_audit(
                    user["username"], "CREATE", "MAPPING",
                    f"{source_system}:{source_code}", "-", f"{source_name} -> {target_code}"
                )
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"error": "新增映射失败（同一系统的原始编码可能已存在）：" + str(e)}, 400)
        elif parsed.path == "/api/mdm/mappings/toggle":
            user = self._current_user()
            if not user:
                self._send_json({"error": "请先登录"}, 401)
                return
            if user["role"] != "admin":
                self._send_json({"error": "权限不足：仅全院管理员可修改映射状态"}, 403)
                return
            try:
                map_id = int(payload.get("map_id", 0))
            except Exception:
                map_id = 0
            if map_id <= 0:
                self._send_json({"error": "非法映射ID"}, 400)
                return
            try:
                sql = (
                    f"UPDATE public.mdm_code_mapping "
                    f"SET status = CASE WHEN status = 1 THEN 0 ELSE 1 END, updated_at = NOW() "
                    f"WHERE map_id = {map_id};"
                )
                exec_pg(sql)
                write_audit(user["username"], "TOGGLE", "MAPPING", f"MAP#{map_id}", "原状态", "切换生效/停用状态")
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        else:
            self.send_error(404)


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", 8000), Handler)
    print("Hospital Ops + MDM Platform listening on http://0.0.0.0:8000", flush=True)
    srv.serve_forever()
