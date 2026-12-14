"""MDM master data, crosswalk mapping, quality rules, and audit service."""
import re

from db import audit_sql, exec_pg, query_pg_json, sql_escape

DEPT_RE = re.compile(r"^D\d{2}$")
EMP_NO_RE = re.compile(r"^[A-Za-z0-9_-]{3,20}$")
PHONE_RE = re.compile(r"^[0-9-]{7,20}$")
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,30}$")
SOURCE_SYSTEMS = {"HIS", "LIS", "PACS", "EMR"}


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


def create_employee(payload: dict, user: dict):
    emp_no = str(payload.get("emp_no", "")).strip().upper()
    emp_name = str(payload.get("emp_name", "")).strip()
    gender = str(payload.get("gender", "男")).strip()
    title = str(payload.get("title", "主治医师")).strip()
    dept_code = str(payload.get("dept_code", "")).strip().upper()
    phone = str(payload.get("phone", "")).strip()
    if not EMP_NO_RE.match(emp_no) or not emp_name or not DEPT_RE.match(dept_code) or not PHONE_RE.match(phone):
        raise ValueError("请填写合法的工号(如 EMP1014)、姓名、科室和手机号")
    sql = (
        "BEGIN;\n"
        "INSERT INTO public.mdm_employees (emp_no, emp_name, gender, title, dept_code, phone, status) "
        f"VALUES ('{sql_escape(emp_no)}', '{sql_escape(emp_name)}', '{sql_escape(gender)}', "
        f"'{sql_escape(title)}', '{sql_escape(dept_code)}', '{sql_escape(phone)}', 1);\n"
        + audit_sql(user["username"], "CREATE", "EMPLOYEE", emp_no, "-", f"{emp_name}({title},{dept_code})") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def toggle_employee(payload: dict, user: dict):
    emp_no = str(payload.get("emp_no", "")).strip().upper()
    if not EMP_NO_RE.match(emp_no):
        raise ValueError("非法工号")
    sql = (
        "BEGIN;\n"
        "DO $$ BEGIN "
        "UPDATE public.mdm_employees "
        "SET status = CASE WHEN status = 1 THEN 0 ELSE 1 END, updated_at = NOW() "
        f"WHERE emp_no = '{sql_escape(emp_no)}'; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '未找到员工: %', '{sql_escape(emp_no)}'; END IF; "
        "END $$;\n"
        + audit_sql(user["username"], "TOGGLE", "EMPLOYEE", emp_no, "原状态", "切换在职/离职状态") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def create_mapping(payload: dict, user: dict):
    source_system = str(payload.get("source_system", "")).strip().upper()
    source_code = str(payload.get("source_code", "")).strip()
    source_name = str(payload.get("source_name", "")).strip()
    target_code = str(payload.get("target_code", "")).strip().upper()
    if source_system not in SOURCE_SYSTEMS or not CODE_RE.match(source_code) or not source_name or not DEPT_RE.match(target_code):
        raise ValueError("请填写合法的来源系统(HIS/LIS/PACS/EMR)、原始编码、原始名称及目标标准科室")
    sql = (
        "BEGIN;\n"
        "INSERT INTO public.mdm_code_mapping (source_system, source_code, source_name, target_type, target_code, status) "
        f"VALUES ('{sql_escape(source_system)}', '{sql_escape(source_code)}', '{sql_escape(source_name)}', "
        f"'DEPARTMENT', '{sql_escape(target_code)}', 1);\n"
        + audit_sql(
            user["username"], "CREATE", "MAPPING",
            f"{source_system}:{source_code}", "-", f"{source_name} -> {target_code}"
        ) + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def toggle_mapping(payload: dict, user: dict):
    try:
        map_id = int(payload.get("map_id", 0))
    except Exception:
        map_id = 0
    if map_id <= 0:
        raise ValueError("非法映射ID")
    sql = (
        "BEGIN;\n"
        "DO $$ BEGIN "
        "UPDATE public.mdm_code_mapping "
        "SET status = CASE WHEN status = 1 THEN 0 ELSE 1 END, updated_at = NOW() "
        f"WHERE map_id = {map_id}; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '未找到映射ID: %', {map_id}; END IF; "
        "END $$;\n"
        + audit_sql(user["username"], "TOGGLE", "MAPPING", f"MAP#{map_id}", "原状态", "切换生效/停用状态") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}
