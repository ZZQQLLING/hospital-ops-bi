"""In-process operational telemetry and database health overview."""
from collections import OrderedDict
from datetime import datetime, timedelta
from threading import Lock

from bi_service import _effective_department
from db import query_pg_json


PUBLIC_EVENTS = ("REG_CREATE", "LAB_ORDER", "LAB_REPORT")


_telemetry_lock = Lock()
_hour_buckets = OrderedDict()
_recent_requests = []


def record_request(path: str, status: int, latency_ms: float, role: str = "") -> None:
    """Record one request without query parameters or response bodies."""
    clean_path = str(path or "/").split("?", 1)[0][:200]
    now = datetime.now()
    hour = now.strftime("%Y-%m-%d %H:00")
    try:
        latency = max(0.0, float(latency_ms))
    except (TypeError, ValueError):
        latency = 0.0
    code = int(status)
    with _telemetry_lock:
        bucket = _hour_buckets.get(hour)
        if bucket is None:
            bucket = {"requests": 0, "errors": 0, "auth_denies": 0, "latency_sum_ms": 0.0}
            _hour_buckets[hour] = bucket
        bucket["requests"] += 1
        bucket["errors"] += 1 if code >= 400 else 0
        bucket["auth_denies"] += 1 if code in (401, 403) else 0
        bucket["latency_sum_ms"] += latency

        _recent_requests.insert(0, {
            "time": now.strftime("%H:%M:%S"),
            "path": clean_path,
            "status": code,
            "latency_ms": round(latency, 2),
            "role": str(role or "")[:20],
        })
        del _recent_requests[30:]

        cutoff = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
        stale = [key for key in _hour_buckets if datetime.strptime(key, "%Y-%m-%d %H:00") < cutoff]
        for key in stale:
            del _hour_buckets[key]


def _telemetry_snapshot(role: str):
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    hours = [(now - timedelta(hours=offset)).strftime("%Y-%m-%d %H:00") for offset in range(23, -1, -1)]
    pulse = []
    auth_denies = 0
    latency_sum = 0.0
    latency_requests = 0
    with _telemetry_lock:
        for key in hours:
            bucket = _hour_buckets.get(key)
            if bucket:
                requests = bucket["requests"]
                errors = bucket["errors"]
                denies = bucket["auth_denies"]
                latency_sum += bucket["latency_sum_ms"]
                latency_requests += requests
            else:
                requests = errors = denies = 0
            auth_denies += denies
            pulse.append({
                "hour": key[-5:],
                "requests": requests,
                "errors": errors,
                "auth_denies": denies if role == "admin" else 0,
            })
    avg_latency = round(latency_sum / latency_requests, 2) if latency_requests else 0.0
    return pulse, auth_denies if role == "admin" else 0, avg_latency


def build_ops_overview(user: dict) -> dict:
    role = user.get("role", "guest")
    dept = _effective_department("", user)
    is_admin = role == "admin"
    pulse, auth_denies, avg_latency = _telemetry_snapshot(role)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    where_events = ""
    lab_scope = ""
    event_summary = "ev.summary" if is_admin else "NULL::text"
    if role == "dept":
        where_events = (f"AND ev.dept_code = '{dept}' AND ev.is_alert = 1 "
                        "AND ev.event_type IN ('LAB_CRITICAL','SKIN_TEST','WARD_ORDER','VITALS')")
        lab_scope = f"AND req_dept_code = '{dept}'"
    elif role == "guest":
        event_types = ", ".join(f"'{event_type}'" for event_type in PUBLIC_EVENTS)
        where_events = f"AND ev.event_type IN ({event_types})"

    counts_sql = """
        (SELECT COUNT(*) FROM pg_stat_activity) AS total_connections,
        (SELECT COUNT(*) FROM pg_stat_activity WHERE state = 'active') AS active_connections,
        (SELECT setting::int FROM pg_settings WHERE name = 'max_connections') AS max_connections,
        pg_size_pretty(pg_database_size(current_database())) AS db_size_pretty,
        (SELECT COALESCE(SUM((xpath(
            '/row/n/text()',
            query_to_xml(format('SELECT count(*) AS n FROM ONLY %I.%I', n.nspname, c.relname),
                         false, true, '')
         ))[1]::text::bigint), 0)
         FROM pg_class c
         JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public' AND c.relkind = 'r') AS total_rows
    """ if is_admin else """
        0 AS total_connections, 0 AS active_connections, 0 AS max_connections,
        '受限' AS db_size_pretty, 0 AS total_rows
    """
    low_stock_sql = ("(SELECT COUNT(*) FROM public.his_drugs WHERE status=1 AND "
                     "(op_pharmacy_stock < min_stock_alert OR ip_pharmacy_stock < min_stock_alert))"
                     if is_admin else "0")
    missing_mappings_sql = """
        (SELECT COUNT(*) FROM public.mdm_departments d
         WHERE d.status=1 AND NOT EXISTS (
           SELECT 1 FROM public.mdm_code_mapping m
           WHERE m.target_code=d.dept_code AND m.status=1 AND m.target_type='DEPARTMENT' AND m.source_code <> ''
         ))
    """ if is_admin else "0"
    lab_counts_sql = f"""
        (SELECT COUNT(*) FROM public.his_lab_orders WHERE lab_status='ORDERED' {lab_scope}) AS pending_labs,
        (SELECT COUNT(*) FROM public.his_lab_orders WHERE lab_status='COMPLETED' AND is_critical=1 {lab_scope}) AS critical_labs
    """ if role != "guest" else "0 AS pending_labs, 0 AS critical_labs"

    sql = f"""
    WITH db_stats AS (
        SELECT
            (SELECT COUNT(*) FROM pg_tables WHERE schemaname = 'public') AS table_count,
            {counts_sql}
    ),
    qc AS (
        SELECT 'QC-01' AS code,
               (SELECT COUNT(*) FROM public.ods_mz_jsmxb WHERE zfy <> ybje + zfje) AS errors
        UNION ALL SELECT 'QC-02', (SELECT COUNT(*) FROM public.ods_zy_jsmxb WHERE zfy <> ybje + zfje)
        UNION ALL SELECT 'QC-03',
               (SELECT COUNT(*) FROM public.ods_mz_jcmxb j
                WHERE NOT EXISTS (SELECT 1 FROM public.ods_mz_jsmxb m WHERE m.jzlsh=j.jzlsh))
        UNION ALL SELECT 'QC-04',
               (SELECT COUNT(*) FROM public.mdm_employees WHERE phone !~ '^[0-9]{{11}}$')
    ),
    signals_db AS (
        SELECT
            {low_stock_sql} AS low_stock,
            {missing_mappings_sql} AS missing_mappings,
            {lab_counts_sql}
    ),
    events AS (
        SELECT ev.event_id, ev.event_type, ev.source_module, ev.target_module,
               ev.dept_code, {event_summary} AS summary, ev.is_alert,
               to_char(ev.created_at,'YYYY-MM-DD HH24:MI:SS') AS created_at
        FROM public.his_events ev
        WHERE ev.created_at >= NOW() - INTERVAL '24 hours' {where_events}
    ),
    recent_events AS (
        SELECT * FROM events
        ORDER BY event_id DESC
        LIMIT 20
    )
    SELECT json_build_object(
        'db', (SELECT row_to_json(db_stats) FROM db_stats),
        'qc_total', (SELECT COUNT(*) FROM qc),
        'qc_passed', (SELECT COUNT(*) FROM qc WHERE errors=0),
        'qc_errors', (SELECT COALESCE(json_agg(qc), '[]'::json) FROM qc),
        'signals_db', (SELECT row_to_json(signals_db) FROM signals_db),
        'events', COALESCE((SELECT json_agg(recent_events ORDER BY event_id DESC) FROM recent_events), '[]'::json),
        'event_count', (SELECT COUNT(*) FROM events)
    );
    """

    data = query_pg_json(sql)
    db = data["db"]
    signals_db = data.get("signals_db") or {}
    recent_events = data.get("events") or []

    table_count = int(db.get("table_count", 0) or 0)
    total_rows = int(db.get("total_rows", 0) or 0)
    active = int(db.get("active_connections", 0) or 0)
    total_connections = int(db.get("total_connections", 0) or 0)
    max_connections = int(db.get("max_connections", 0) or 0)
    qc_passed = int(data.get("qc_passed", 0) or 0)
    qc_total = int(data.get("qc_total", 0) or 0)
    low_stock = int(signals_db.get("low_stock", 0) or 0)
    pending_labs = int(signals_db.get("pending_labs", 0) or 0)
    critical_labs = int(signals_db.get("critical_labs", 0) or 0)
    missing_mappings = int(signals_db.get("missing_mappings", 0) or 0)

    signals = []
    if is_admin:
        if qc_passed < qc_total:
            signals.append({"code": "QC_ERRORS", "level": "high", "title": "数据质控异常", "detail": f"{qc_total-qc_passed} 项 QC 未通过", "target_page": "cdr", "target_tab": "assets"})
        if low_stock:
            signals.append({"code": "LOW_STOCK", "level": "warn", "title": "药品库存预警", "detail": f"{low_stock} 项药品低于预警线", "target_page": "his", "target_tab": "pharm"})
        if missing_mappings:
            signals.append({"code": "MDM_MISSING", "level": "warn", "title": "主数据缺失映射", "detail": f"{missing_mappings} 条编码映射不完整", "target_page": "mdm", "target_tab": "mapping"})
    elif qc_passed == qc_total and qc_total:
        signals.append({"code": "QC_HEALTHY", "level": "info", "title": "公共数据质控健康", "detail": "当前公开质控项均通过", "target_page": "cdr", "target_tab": "assets"})
    if role != "guest":
        if critical_labs:
            signals.append({"code": "CRITICAL_LAB", "level": "high", "title": "已报告危急值",
                            "detail": f"{critical_labs} 项检验报告标记危急值", "target_page": "his", "target_tab": "lab"})
        if pending_labs:
            signals.append({"code": "PENDING_LAB", "level": "warn", "title": "检验待回传",
                            "detail": f"{pending_labs} 张检验单待回传", "target_page": "his", "target_tab": "lab"})

    public_event_fields = ("event_type", "dept_code", "is_alert", "created_at")
    recent_events_out = recent_events if is_admin else [
        {field: event.get(field) for field in public_event_fields} for event in recent_events
    ]

    cards = {
        "table_count": table_count,
        "total_rows": total_rows if is_admin else 0,
        "active_connections": active if is_admin else 0,
        "max_connections": max_connections if is_admin else 0,
        "recent_events_24h": int(data.get("event_count", len(recent_events_out))),
        "risk_signals_count": len(signals),
        "auth_denies_24h": auth_denies,
        "avg_latency_ms": avg_latency,
    }
    resources = {
        "db_size_pretty": str(db.get("db_size_pretty", "未知")) if is_admin else "受限",
        "active_connections": active if is_admin else 0,
        "total_connections": total_connections if is_admin else 0,
        "max_connections": max_connections if is_admin else 0,
        "qc_passed": qc_passed,
        "qc_total": qc_total,
    }
    return {
        "role": role,
        "db_ready": True,
        "server_time": now,
        "cards": cards,
        "resources": resources,
        "pulse_24h": pulse,
        "recent_his_events": recent_events_out,
        "signals": signals,
    }
