"""TraceOps reconciliation and evidence-based investigations on the isolated database."""
from datetime import date
import json
import re
from time import perf_counter

from db import PG_DB, TRACEOPS_DB, exec_pg, query_pg_json, sql_escape


VERDICTS = {
    "TRUSTED": ("对账一致", "当前范围内的源库与数仓记录一致。",
                "继续按日巡检，留存源账快照。"),
    "PIPELINE_GAP": ("同步缺口", "源库记录多于数仓，并发现对应的失败批次。",
                     "核查失败批次及补采范围，补采后重新对账。"),
    "METRIC_INFLATION": ("退费口径虚高", "数仓行数超过源账，且包含已退费记录。",
                          "按有效结算口径剔除退费行并重新核算。"),
    "MAPPING_ORPHAN": ("科室映射断链", "对账存在缺口，批次记录了科室映射异常。",
                      "补齐科室编码映射，复核异常记录后重跑受影响批次。"),
    "INSUFFICIENT_EVIDENCE": ("证据不足", "源库不可达或缺少可用快照，证据不足，拒绝猜测。",
                             "恢复源库可用性并补齐对账快照，再发起排查。"),
    "CONTEXT_ALERT": ("业务上下文告警", "源库与数仓对账一致，排班存在停诊或请假记录。",
                      "核对停诊和请假排班，并结合历史同期分析业务量。"),
    "DEVICE_BOTTLENECK": ("设备运行瓶颈", "源库与数仓对账一致，当日有设备故障停机记录。",
                          "核对设备维修时间、检查量和候诊时间，评估分流。"),
    "RECON_MISMATCH": ("对账差异待查", "源库和数仓的行数或金额存在差异，现有证据不足以确定原因。",
                       "核对日期边界、有效记录口径和采集范围。"),
}
OVERVIEW_FILTERS = frozenset(VERDICTS) - {"DEVICE_BOTTLENECK"} | {"", "ALL_ALERTS"}
METRICS = {"mz_visits": "ods_mz_jsmxb", "ct_exams": "ods_mz_jcmxb"}


def _date_value(value, *, required=False):
    if value == "" and not required:
        return ""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise ValueError("请填写有效日期，格式为 YYYY-MM-DD")


def _scope(user, requested_dept):
    role = user.get("role")
    if role not in ("admin", "dept", "guest"):
        raise ValueError("无效的用户角色")
    dept = user.get("dept_code") if role == "dept" else requested_dept
    if not isinstance(dept, str) or (
        not re.fullmatch(r"D[0-9]{2}", dept) and (role == "dept" or dept not in ("", "ALL"))
    ):
        raise ValueError("无效的科室编码")
    return role, dept


def _read(sql):
    if not TRACEOPS_DB or TRACEOPS_DB in (PG_DB, "hospital_ops"):
        raise RuntimeError("TraceOps 必须配置独立数据库")
    return query_pg_json(sql, db_name=TRACEOPS_DB)


def _device_faults_sql(where, note, ct_only=False):
    device_filter = "AND d.device_id = 'CT-01'" if ct_only else ""
    return f"""
        SELECT d.biz_date, d.device_id, d.device_name, d.dept_code, d.status,
               d.downtime_hours, {note} AS note, x.exam_count, x.total_wait_minutes
        FROM public.ops_device_log d
        CROSS JOIN LATERAL (
            SELECT count(*) AS exam_count, coalesce(sum(e.wait_minutes), 0) AS total_wait_minutes
            FROM public.ods_mz_jcmxb e
            WHERE e.jcrq = d.biz_date AND e.device_id = d.device_id AND e.zxksdm = d.dept_code
        ) x
        WHERE d.status = 'FAULT' AND ({where}) {device_filter}
    """


def build_traceops_overview(user: dict, start_date: str = "", end_date: str = "",
                           dept: str = "", signal: str = "") -> dict:
    start, end = _date_value(start_date), _date_value(end_date)
    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")
    if not isinstance(signal, str) or signal not in OVERVIEW_FILTERS:
        raise ValueError("无效的可信度信号")
    role, scope = _scope(user, dept)
    masked, can_audit = role == "guest", role == "admin"
    start_sql = f"DATE '{start}'" if start else "least(first_day, end_day)"
    end_sql = f"DATE '{end}'" if end else "greatest(last_day, start_day)"
    # Both dates are optional. Resolve either omitted endpoint using the loaded period.
    bounds_sql = f"""
        SELECT coalesce({start_sql}, first_day, CURRENT_DATE) AS from_date,
               coalesce({end_sql}, last_day, CURRENT_DATE) AS to_date
        FROM (
            SELECT min(biz_date) AS first_day, max(biz_date) AS last_day,
                   {f"DATE '{start}'" if start else "NULL::date"} AS start_day,
                   {f"DATE '{end}'" if end else "NULL::date"} AS end_day
            FROM public.dim_calendar
        ) dates
    """
    filter_sql = "TRUE"
    if signal == "ALL_ALERTS":
        filter_sql = "trust_signal <> 'TRUSTED'"
    elif signal:
        filter_sql = f"trust_signal = '{signal}'"
    where_signals = f"s.dept_code = '{scope}'" if scope else "TRUE"
    where_devices = f"AND d.dept_code = '{scope}'" if scope and scope != "ALL" else ""
    faults_sql = _device_faults_sql(
        "d.biz_date BETWEEN (SELECT from_date FROM bounds) AND (SELECT to_date FROM bounds)"
        + where_devices,
        "''::text" if masked else "coalesce(d.note, '')",
    )
    audit_count = "(SELECT count(*) FROM public.traceops_audit_log)" if can_audit else "0"
    audit_query = """
        SELECT audit_id, operator, mode, biz_date, metric_name, dept_code, status, answer,
               latency_ms, created_at
        FROM public.traceops_audit_log ORDER BY created_at DESC, audit_id DESC LIMIT 20
    """
    audits = (f"(SELECT coalesce(json_agg(a ORDER BY created_at DESC, audit_id DESC), '[]') "
              f"FROM ({audit_query}) a)" if can_audit else "'[]'::json")
    amount_columns = ("NULL::numeric AS source_amount, NULL::numeric AS warehouse_amount, "
                      "NULL::numeric AS amount_gap, NULL::text AS batch_errors" if masked else
                      "s.source_amount, s.warehouse_amount, s.amount_gap, s.batch_errors")
    result = _read(f"""
      WITH bounds AS ({bounds_sql}), scoped AS (
        SELECT s.biz_date, s.dept_code, s.dept_name, s.source_available, s.source_rows,
               s.warehouse_rows, s.warehouse_refund_rows, s.row_gap, {amount_columns},
               s.batch_failed_rows, s.has_failed_batch, s.off_doctor_cnt, s.is_holiday,
               coalesce(s.holiday_name, '') AS holiday_name, s.trust_signal
        FROM public.ads_daily_trust_signals s CROSS JOIN bounds b
        WHERE s.biz_date BETWEEN b.from_date AND b.to_date AND {where_signals}
      ), timeline AS (
        SELECT biz_date, dept_code, source_rows, warehouse_rows, row_gap, trust_signal
        FROM scoped WHERE dept_code = '{scope or "ALL"}'
      ), faults AS ({faults_sql})
      SELECT json_build_object(
        'date_range', (SELECT json_build_object('start', from_date, 'end', to_date) FROM bounds),
        'summary', (SELECT json_build_object(
          'total_records', count(*),
          'trusted_count', count(*) FILTER (WHERE trust_signal = 'TRUSTED'),
          'alert_count', count(*) FILTER (WHERE trust_signal <> 'TRUSTED'),
          'pipeline_gap_count', count(*) FILTER (WHERE trust_signal = 'PIPELINE_GAP'),
          'metric_inflation_count', count(*) FILTER (WHERE trust_signal = 'METRIC_INFLATION'),
          'mapping_orphan_count', count(*) FILTER (WHERE trust_signal = 'MAPPING_ORPHAN'),
          'insufficient_evidence_count', count(*) FILTER (WHERE trust_signal = 'INSUFFICIENT_EVIDENCE'),
          'context_alert_count', count(*) FILTER (WHERE trust_signal = 'CONTEXT_ALERT'),
          'device_fault_count', (SELECT count(*) FROM faults),
          'audit_count', {audit_count}
        ) FROM scoped),
        'daily_timeline', (SELECT coalesce(json_agg(t ORDER BY biz_date), '[]') FROM timeline t),
        'signals', (SELECT coalesce(json_agg(s ORDER BY biz_date DESC, dept_code), '[]')
                    FROM scoped s WHERE {filter_sql}),
        'device_faults', (SELECT coalesce(json_agg(f ORDER BY biz_date DESC, device_id), '[]') FROM faults f),
        'audit_logs', {audits}
      )
    """)
    return {
        "db_name": TRACEOPS_DB, "role": role, "masked": masked, "can_audit": can_audit,
        "locked_dept": scope if role == "dept" else "", **result,
    }


def _investigation_data(day, scope, metric, masked):
    ct = metric == "ct_exams"
    # D07 is the source reporting department for CT-01. Keep the CT snapshot and ODS
    # device counts at the same grain when a caller investigates hospital-wide CT.
    recon_dept = "D07" if ct and scope == "ALL" else scope
    day_sql = f"DATE '{day}'"
    faults_scope = recon_dept if ct else scope
    device_scope = "" if faults_scope == "ALL" else f" AND d.dept_code = '{faults_scope}'"
    faults = _device_faults_sql(
        f"d.biz_date = {day_sql}{device_scope}",
        "''::text" if masked else "coalesce(d.note, '')",
        ct_only=ct,
    )
    batch_errors = "NULL::text" if masked else "string_agg(error_msg, '；' ORDER BY batch_id)"
    amounts = ("NULL::numeric AS source_amount, NULL::numeric AS warehouse_amount, "
               "NULL::numeric AS amount_gap" if masked else
               "source_amount, warehouse_amount, amount_gap")
    if ct:
        signal_sql = f"""
            SELECT coalesce(s.source_available, false) AS source_available,
                   s.source_rows, w.warehouse_rows, s.source_rows - w.warehouse_rows AS row_gap,
                   s.source_amount, w.warehouse_amount,
                   s.source_amount - w.warehouse_amount AS amount_gap,
                   coalesce(s.refund_rows, 0) AS warehouse_refund_rows, 0 AS off_doctor_cnt,
                   CASE WHEN NOT coalesce(s.source_available, false) OR s.source_rows IS NULL
                             OR s.source_amount IS NULL THEN 'INSUFFICIENT_EVIDENCE'
                        WHEN s.source_rows > w.warehouse_rows AND b.has_failed_batch THEN 'PIPELINE_GAP'
                        WHEN s.source_rows <> w.warehouse_rows OR s.source_amount <> w.warehouse_amount
                             THEN 'RECON_MISMATCH'
                        ELSE 'TRUSTED' END AS trust_signal
            FROM (
                SELECT count(*) AS warehouse_rows, coalesce(sum(jcfy), 0) AS warehouse_amount
                FROM public.ods_mz_jcmxb
                WHERE jcrq = {day_sql} AND zxksdm = '{recon_dept}' AND device_id = 'CT-01'
            ) w CROSS JOIN batch b
            LEFT JOIN public.source_recon_snapshot s ON s.biz_date = {day_sql}
              AND s.target_table = '{METRICS[metric]}' AND s.dept_code = '{recon_dept}'
        """
    else:
        signal_sql = f"""
            SELECT source_available, source_rows, warehouse_rows, row_gap, source_amount,
                   warehouse_amount, amount_gap, warehouse_refund_rows, off_doctor_cnt, trust_signal
            FROM public.ads_daily_trust_signals
            WHERE biz_date = {day_sql} AND dept_code = '{scope}'
        """
    schedule_scope = "" if scope == "ALL" else f"AND dept_code = '{scope}'"
    orphan_scope = "" if scope == "ALL" else f"AND m.ksdm = '{scope}'"
    return _read(f"""
        WITH batch AS (
          SELECT count(*) AS batch_count, coalesce(sum(failed_rows), 0) AS failed_rows,
                 coalesce(bool_or(status IN ('PARTIAL_FAIL', 'FAILED')), false) AS has_failed_batch,
                 string_agg(DISTINCT status, '、' ORDER BY status) AS statuses,
                 {batch_errors} AS errors
          FROM public.etl_batch_log
          WHERE biz_date = {day_sql} AND target_table = '{METRICS[metric]}'
            AND dept_code = '{recon_dept}'
        ), comparison AS (
          SELECT source_available, source_rows, warehouse_rows,
                 CASE WHEN source_available THEN row_gap END AS row_gap,
                 warehouse_refund_rows, off_doctor_cnt, trust_signal, {amounts}
          FROM ({signal_sql}) raw
        ), faults AS ({faults}),
        schedule AS (
          SELECT count(DISTINCT emp_no) FILTER (WHERE status = 'SUSPENDED') AS suspended,
                 count(DISTINCT emp_no) FILTER (WHERE status = 'LEAVE') AS on_leave,
                 count(DISTINCT emp_no) FILTER (WHERE status IN ('SUSPENDED', 'LEAVE')) AS off_doctor_cnt
          FROM public.ops_doctor_schedule WHERE biz_date = {day_sql} {schedule_scope}
        )
        SELECT json_build_object(
          'comparison', (SELECT row_to_json(c) FROM comparison c),
          'batch', (SELECT row_to_json(b) FROM batch b),
          'schedule', (SELECT row_to_json(s) FROM schedule s),
          'calendar', (SELECT row_to_json(c) FROM (
            SELECT is_holiday, is_weekend {"" if masked else ", weather_tag"}
            FROM public.dim_calendar WHERE biz_date = {day_sql}
          ) c),
          'faults', (SELECT coalesce(json_agg(f ORDER BY device_id), '[]') FROM faults f),
          'orphans', (SELECT count(*) FROM public.ods_mz_jsmxb m
            LEFT JOIN public.mdm_departments d ON d.dept_code = m.ksdm
            WHERE m.jsrq = {day_sql} AND d.dept_code IS NULL {orphan_scope})
        )
    """)


def _evidence(data, metric, status):
    comparison = data["comparison"] or {}
    batch, schedule = data["batch"], data["schedule"]
    calendar, faults, orphans = data["calendar"], data["faults"], data["orphans"]
    available = status != "INSUFFICIENT_EVIDENCE"
    steps = []

    def add(source, level, title, detail):
        steps.append({"step": len(steps) + 1, "source": source, "status": level,
                      "title": title, "detail": detail})

    if available:
        detail = (f"源库 {comparison['source_rows']} 行，数仓 {comparison['warehouse_rows']} 行，"
                  f"行差 {comparison['row_gap']}，退费 {comparison['warehouse_refund_rows']} 行。")
    elif comparison and not comparison["source_available"]:
        detail = "源库不可用或未提供对账快照。"
    else:
        detail = "缺少完整的源库对账数据。"
    source = "source_recon_snapshot / ods_mz_jcmxb" if metric == "ct_exams" else "ads_daily_trust_signals"
    add(source, ("warn" if status in ("PIPELINE_GAP", "METRIC_INFLATION", "MAPPING_ORPHAN",
                                     "RECON_MISMATCH") else "ok") if available else "missing",
        "源库与数仓对账", detail)

    if batch["batch_count"]:
        detail = f"{batch['batch_count']} 个批次，状态 {batch['statuses']}，失败 {batch['failed_rows']} 行。"
        if batch["errors"]:
            detail += f" 批次记录：{batch['errors']}"
    else:
        detail = "没有该日、该指标和科室的批次记录。"
    add("etl_batch_log", "error" if batch["has_failed_batch"] else
        "ok" if batch["batch_count"] else "missing", "同步批次", detail)

    detail = f"{schedule['suspended']} 名医生停诊，{schedule['on_leave']} 名医生请假。"
    if calendar:
        day_type = "节假日" if calendar["is_holiday"] else "周末" if calendar["is_weekend"] else "工作日"
        detail += f" 当日为{day_type}。"
        if calendar.get("weather_tag"):
            detail += f" 天气：{calendar['weather_tag']}。"
    add("ops_doctor_schedule / dim_calendar", "warn" if schedule["off_doctor_cnt"] else
        "ok" if calendar else "missing", "排班与日期上下文", detail)

    detail = "未发现所选范围的设备故障。"
    if faults:
        detail = " ".join(
            f"{fault['device_id']} 停机 {fault['downtime_hours']} 小时，"
            f"检查 {fault['exam_count']} 项，累计等待 {fault['total_wait_minutes']} 分钟。"
            for fault in faults
        )
    add("ops_device_log / ods_mz_jcmxb", "warn" if faults else "ok", "设备运行", detail)

    detail = f"实查数仓门诊明细中有 {orphans} 条记录未匹配到科室主数据。"
    if status == "MAPPING_ORPHAN":
        detail += f" 批次报告映射异常，对账行差为 {comparison['row_gap']}。"
    add("ods_mz_jsmxb / mdm_departments", "warn" if orphans or status == "MAPPING_ORPHAN" else "ok",
        "科室主数据匹配", detail)
    return steps


def investigate_traceops_case(payload: dict, user: dict) -> dict:
    started = perf_counter()
    if not isinstance(payload, dict):
        raise ValueError("排查请求必须为 JSON 对象")
    day = _date_value(payload.get("biz_date", ""), required=True)
    role, scope = _scope(user, payload.get("dept_code", "ALL"))
    scope = scope or "ALL"
    metric = payload.get("metric_name", "mz_visits")
    if not isinstance(metric, str) or metric not in METRICS:
        raise ValueError("无效的排查指标")

    data = _investigation_data(day, scope, metric, role == "guest")
    comparison = data["comparison"] or {}
    if not comparison.get("source_available"):
        status = "INSUFFICIENT_EVIDENCE"
    else:
        status = comparison["trust_signal"]
        if status == "TRUSTED" and data["faults"]:
            status = "DEVICE_BOTTLENECK"
    title, conclusion, action = VERDICTS[status]
    actions = [action]
    if status == "PIPELINE_GAP" and data["schedule"]["off_doctor_cnt"]:
        conclusion += " 同日有停诊或请假记录，业务波动需单独评估。"
        actions.append("结合排班和历史同期，区分真实业务变化与漏采行数。")
    evidence_chain = _evidence(data, metric, status)
    metrics = {
        "source_rows": comparison.get("source_rows"), "warehouse_rows": comparison.get("warehouse_rows", 0),
        "row_gap": comparison.get("row_gap"), "source_amount": comparison.get("source_amount"),
        "warehouse_amount": comparison.get("warehouse_amount"), "amount_gap": comparison.get("amount_gap"),
        "warehouse_refund_rows": comparison.get("warehouse_refund_rows", 0),
        "off_doctor_cnt": data["schedule"]["off_doctor_cnt"],
        "device_downtime_hours": sum((float(fault["downtime_hours"]) for fault in data["faults"]), 0.0),
    }
    latency_ms = round((perf_counter() - started) * 1000)
    persisted = role == "admin"
    if persisted:
        operator = sql_escape(user.get("username", "admin"))
        evidence = sql_escape(json.dumps(evidence_chain, ensure_ascii=False))
        exec_pg(f"""
          INSERT INTO public.traceops_audit_log
            (operator, mode, biz_date, metric_name, dept_code, status, answer, evidence_json, latency_ms)
          VALUES ('{operator}', 'rule_engine', DATE '{day}', '{metric}', '{scope}', '{status}',
                  '{sql_escape(conclusion)}', '{evidence}'::jsonb, {latency_ms})
        """, db_name=TRACEOPS_DB)
    return {
        "ok": True, "biz_date": day, "dept_code": scope, "metric_name": metric,
        "status": status, "verdict_title": title, "conclusion": conclusion,
        "persisted_audit": persisted, "latency_ms": latency_ms, "metrics": metrics,
        "evidence_chain": evidence_chain, "recommended_actions": actions,
    }
