"""PostgreSQL execution helpers via docker exec psql (UTF-8 enforced)."""
import json
import os
import subprocess

PG_CONTAINER = os.environ.get("PG_CONTAINER", "postgres17")
PG_USER = os.environ.get("PG_USER", "postgres")
PG_DB = os.environ.get("PG_DB", "hospital_ops")
TRACEOPS_DB = os.environ.get("TRACEOPS_DB", "hospital_traceops")


def sql_escape(value: str) -> str:
    return str(value).replace("'", "''")


def query_pg_json(sql: str, db_name: str = None):
    cmd = [
        "docker", "exec", "-i", PG_CONTAINER,
        "psql", "-U", PG_USER, "-d", PG_DB if db_name is None else db_name,
        "-t", "-A", "-v", "ON_ERROR_STOP=1",
    ]
    res = subprocess.run(cmd, input=sql, capture_output=True, encoding="utf-8", check=True)
    raw = res.stdout.strip()
    return json.loads(raw) if raw else {}


def _extract_pg_error(stderr: str) -> str:
    for line in (stderr or "").splitlines():
        s = line.strip()
        if "ERROR:" in s:
            return s.split("ERROR:", 1)[1].strip()
    return (stderr or "").strip() or "数据库操作失败"


def exec_pg(sql: str, db_name: str = None):
    cmd = [
        "docker", "exec", "-i", PG_CONTAINER,
        "psql", "-U", PG_USER, "-d", PG_DB if db_name is None else db_name,
        "-v", "ON_ERROR_STOP=1",
    ]
    res = subprocess.run(cmd, input=sql, capture_output=True, encoding="utf-8")
    if res.returncode != 0:
        raise ValueError(_extract_pg_error(res.stderr))


def audit_sql(operator: str, action: str, entity_type: str, entity_id: str, old_val: str, new_val: str) -> str:
    return (
        "INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value) "
        f"VALUES ('{sql_escape(operator)}', '{sql_escape(action)}', '{sql_escape(entity_type)}', "
        f"'{sql_escape(entity_id)}', '{sql_escape(old_val)}', '{sql_escape(new_val)}');"
    )


def write_audit(operator: str, action: str, entity_type: str, entity_id: str, old_val: str, new_val: str):
    exec_pg(audit_sql(operator, action, entity_type, entity_id, old_val, new_val))
