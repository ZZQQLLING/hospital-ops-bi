"""CDR clinical data assets, QC rules, and patient 360 timeline service."""
import hmac
import secrets

from db import query_pg_json, sql_escape


_GUEST_PATIENT_KEY = secrets.token_bytes(32)


def build_cdr_assets(user: dict):
    sql = """
    WITH tbls AS (
        SELECT
            c.relname AS table_name,
            CASE
                WHEN c.relname LIKE 'ods_%' THEN 'ODS 临床明细'
                WHEN c.relname LIKE 'his_%' THEN 'HIS 业务操作'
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
    is_guest = role == "guest"
    q_clean = sql_escape(q.strip())
    requested_key = selected_hzbh.strip()

    dept_where = f"AND m.ksdm = '{user['dept_code']}'" if role == "dept" else ""
    if q_clean:
        search_where = (
            f"AND m.ksmc ILIKE '%{q_clean}%'"
            if is_guest else f"AND (m.hzbh ILIKE '%{q_clean}%' OR m.ksmc ILIKE '%{q_clean}%')"
        )
    else:
        search_where = ""

    hz_display = "left(m.hzbh, 1) || '***' || right(m.hzbh, 2)" if is_guest else "m.hzbh"
    fee_display = "NULL::numeric" if is_guest else "SUM(m.zfy)"

    sql_list = f"""
    WITH top_pts AS (
        SELECT
            m.hzbh AS raw_hzbh,
            {hz_display} AS hzbh_display,
            COUNT(*) AS visit_cnt,
            to_char(MAX(m.jsrq), 'YYYY-MM-DD') AS last_visit_date,
            STRING_AGG(DISTINCT m.ksmc, '、') AS depts,
            {fee_display} AS total_fee
        FROM public.ods_mz_jsmxb m
        WHERE 1=1 {dept_where} {search_where}
        GROUP BY m.hzbh
        ORDER BY visit_cnt DESC, last_visit_date DESC, m.hzbh
        LIMIT 25
    ),
    exam_counts AS (
        SELECT m.hzbh,
               COUNT(j.jcid) AS exam_cnt
        FROM public.ods_mz_jsmxb m
        JOIN top_pts p ON p.raw_hzbh = m.hzbh
        LEFT JOIN public.ods_mz_jcmxb j ON j.jzlsh = m.jzlsh
        GROUP BY m.hzbh
    ),
    pts AS (
        SELECT p.*,
               COALESCE(ec.exam_cnt, 0) AS exam_cnt
        FROM top_pts p
        LEFT JOIN exam_counts ec ON ec.hzbh = p.raw_hzbh
    )
    SELECT COALESCE(
        json_agg(pts ORDER BY pts.visit_cnt DESC, pts.last_visit_date DESC, pts.raw_hzbh),
        '[]'::json
    ) FROM pts;
    """
    patients = []
    guest_ids = {}
    for row in query_pg_json(sql_list):
        raw_id = row["raw_hzbh"]
        if is_guest:
            key = "PT_" + hmac.digest(_GUEST_PATIENT_KEY, raw_id.encode("utf-8"), "sha256").hex()
            guest_ids[key] = raw_id
            patients.append({**row, "patient_key": key, "raw_hzbh": None})
        else:
            patients.append({**row, "patient_key": raw_id})

    timeline = []
    target_key = requested_key or (patients[0]["patient_key"] if patients else "")
    target_hzbh = guest_ids.get(target_key, "") if is_guest else target_key
    if is_guest and not target_hzbh:
        target_key = ""

    if target_hzbh:
        zfy_col = "NULL::numeric" if is_guest else "m.zfy"
        yb_col = "NULL::numeric" if is_guest else "m.ybje"
        zf_col = "NULL::numeric" if is_guest else "m.zfje"
        jcfy_col = "NULL::numeric" if is_guest else "j.jcfy"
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
            WHERE m.hzbh = '{sql_escape(target_hzbh)}' {dept_where}
            ORDER BY m.jsrq DESC, m.jzlsh DESC
        )
        SELECT COALESCE(json_agg(visits), '[]'::json) FROM visits;
        """
        try:
            timeline = query_pg_json(sql_tl)
        except Exception:
            if is_guest:
                # A database exception can include the SQL and its internal patient ID.
                raise RuntimeError("患者时间线暂不可用") from None
            raise

    selected_display = next(
        (patient["hzbh_display"] for patient in patients if patient["patient_key"] == target_key), ""
    )

    return {
        "role": role,
        "masked": is_guest,
        "selected_key": target_key,
        "selected_hzbh": selected_display if is_guest else target_key,
        "patients": patients,
        "timeline": timeline,
    }
