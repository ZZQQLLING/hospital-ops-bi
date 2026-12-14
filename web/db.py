"""PostgreSQL execution helpers via docker exec psql (UTF-8 enforced)."""
import json
import os
import subprocess

PG_CONTAINER = os.environ.get("PG_CONTAINER", "postgres17")
PG_USER = os.environ.get("PG_USER", "postgres")
PG_DB = os.environ.get("PG_DB", "hospital_ops")


def sql_escape(value: str) -> str:
    return str(value).replace("'", "''")


def query_pg_json(sql: str):
    cmd = [
        "docker", "exec", "-i", PG_CONTAINER,
        "psql", "-U", PG_USER, "-d", PG_DB,
        "-t", "-A", "-v", "ON_ERROR_STOP=1",
    ]
    res = subprocess.run(cmd, input=sql, capture_output=True, encoding="utf-8", check=True)
    raw = res.stdout.strip()
    return json.loads(raw) if raw else {}


def exec_pg(sql: str):
    cmd = [
        "docker", "exec", "-i", PG_CONTAINER,
        "psql", "-U", PG_USER, "-d", PG_DB,
        "-v", "ON_ERROR_STOP=1",
    ]
    subprocess.run(cmd, input=sql, capture_output=True, encoding="utf-8", check=True)


def audit_sql(operator: str, action: str, entity_type: str, entity_id: str, old_val: str, new_val: str) -> str:
    return (
        "INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value) "
        f"VALUES ('{sql_escape(operator)}', '{sql_escape(action)}', '{sql_escape(entity_type)}', "
        f"'{sql_escape(entity_id)}', '{sql_escape(old_val)}', '{sql_escape(new_val)}');"
    )


def write_audit(operator: str, action: str, entity_type: str, entity_id: str, old_val: str, new_val: str):
    exec_pg(audit_sql(operator, action, entity_type, entity_id, old_val, new_val))
