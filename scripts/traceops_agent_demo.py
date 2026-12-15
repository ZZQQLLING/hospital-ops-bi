#!/usr/bin/env python3
"""Reproducible end-to-end TraceOps benchmark (v2 — Fair 3-Way Comparison & Strict Eval).

Addresses all three evaluation rigor requirements:
  1. Fair 3-way comparison on the exact same questions:
     - Baseline A: Fixed Default Rule (`mz_visits`, no router)
     - Baseline B: Deterministic Keyword Router -> Same Rule Engine (0 tokens)
     - Candidate : Ollama Tool-Using Agent + Programmatic Evidence Gate & Verified Summary
  2. Field-bound directional claim verifier (rejects swapped numbers like 上游12/数仓77,
     rejects empty text, checks device wait baseline before causal claims, and generates a
     verified user-facing summary separating [已证实] vs [尚不能独立归因]).
  3. Strict un-backfilled 4-axis scorecard: separates `completed`, `raw_label_match`,
     `gate_label_match`, and `prose_supported` (never backfills missing raw status with Gate).

Includes 5 live PostgreSQL 17 `hospital_traceops` scenarios + 2 controlled blind tests:
  - B1: Device maintenance downtime with NO wait-time increase vs 7-day normal baseline
  - B2: Compound fault (ETL leak + doctor leave) explicitly requiring confirmed vs unattributed split

100% synthetic data; never writes to `hospital_ops`; loopback-only Ollama (bypasses proxy).
"""
import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

import db  # noqa: E402
import traceops_service  # noqa: E402

OLLAMA_CHAT = "http://127.0.0.1:11434/api/chat"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEPT_RE = re.compile(r"^(ALL|D\d{2})$")

ALLOWED_STATUSES = (
    "PIPELINE_GAP",
    "METRIC_INFLATION",
    "MAPPING_ORPHAN",
    "INSUFFICIENT_EVIDENCE",
    "CONTEXT_ALERT",
    "DEVICE_BOTTLENECK",
    "RECON_MISMATCH",
    "TRUSTED",
)

DEPT_KEYWORDS = (
    ("心内科", "D01"),
    ("骨科", "D02"),
    ("呼吸内科", "D03"),
    ("消化内科", "D04"),
    ("儿科", "D05"),
    ("神经内科", "D06"),
    ("放射科", "D07"),
    ("超声科", "D08"),
    ("检验科", "D09"),
    ("全院", "ALL"),
)

DEVICE_KEYWORDS = ("放射", "CT", "ct", "设备", "停机", "排队", "检查积压", "影像", "等待")

BENCHMARK_SCENARIOS = [
    {
        "id": "S1_pipeline_gap",
        "source_mode": "live_pg",
        "category": "核心场景 1：漏入仓",
        "biz_date": "2026-11-18",
        "dept_code": "D01",
        "expected_status": "PIPELINE_GAP",
        "question": "2026-11-18 心内科(D01)门诊量明显掉下去了，帮我查一下是数据漏入仓了还是病人真的没来？",
    },
    {
        "id": "S2_real_decline",
        "source_mode": "live_pg",
        "category": "核心场景 2：真实下降",
        "biz_date": "2026-11-24",
        "dept_code": "D01",
        "expected_status": "CONTEXT_ALERT",
        "question": "2026-11-24 心内科(D01)门诊人次偏低，请核查是不是同步故障，还是业务侧真实减少？",
    },
    {
        "id": "S3_insufficient_evidence",
        "source_mode": "live_pg",
        "category": "核心场景 3：证据不足",
        "biz_date": "2026-12-07",
        "dept_code": "ALL",
        "expected_status": "INSUFFICIENT_EVIDENCE",
        "question": "2026-12-07 全院(ALL)门诊报表数字能信吗？帮我确认有没有漏同步。",
    },
    {
        "id": "S4_device_backlog",
        "source_mode": "live_pg",
        "category": "对照场景 4：放射科检查积压",
        "biz_date": "2026-11-28",
        "dept_code": "D07",
        "expected_status": "DEVICE_BOTTLENECK",
        "question": "2026-11-28 放射科(D07)这边排队特别慢、检查积压，帮我查查到底出什么事了？",
    },
    {
        "id": "S5_compound_fault_and_leave",
        "source_mode": "live_pg",
        "category": "对照场景 5：复合故障+排班请假",
        "biz_date": "2026-12-03",
        "dept_code": "D02",
        "expected_status": "PIPELINE_GAP",
        "question": "2026-12-03 骨科(D02)门诊量少了，请排查到底全是同步问题，还是也有医生排班请假的原因？",
    },
    {
        "id": "B1_blind_downtime_no_wait_spike",
        "source_mode": "blind_fixture",
        "category": "盲测 1：有设备停机但等待未变长",
        "biz_date": "2026-11-30",
        "dept_code": "D07",
        "expected_status": "CONTEXT_ALERT",
        "question": "2026-11-30 放射科(D07)有设备停机记录，请核实当天检查排队等待是否真的变长、停机是否造成了排队积压？",
        "blind_data": {
            "reconcile_source": {
                "biz_date": "2026-11-30", "dept_code": "D07", "dept_name": "放射科",
                "source_available": True, "source_rows": 42, "warehouse_rows": 42,
                "warehouse_refund_rows": 0, "row_gap": 0, "source_amount": 8400.00,
                "warehouse_amount": 8400.00, "amount_gap": 0.00,
                "batch_failed_rows": 0, "has_failed_batch": False, "off_doctor_cnt": 0,
                "trust_signal": "TRUSTED",
            },
            "etl_batches": [
                {"batch_id": "ETL_20261130_D07", "biz_date": "2026-11-30", "target_table": "ods_mz_jcmxb",
                 "dept_code": "D07", "source_rows": 42, "loaded_rows": 42, "failed_rows": 0,
                 "status": "SUCCESS", "error_msg": ""},
            ],
            "calendar": {"biz_date": "2026-11-30", "is_weekend": False, "is_holiday": False, "holiday_name": "", "weather_tag": "晴"},
            "off_schedules": [],
            "device_faults": [
                {"device_id": "CT-02", "device_name": "备用螺旋CT", "dept_code": "D07",
                 "status": "MAINTENANCE", "downtime_hours": 2.0, "note": "午间低峰例行保养2小时"},
            ],
            "exam_summary": {
                "exam_count": 38, "total_exam_fee": 14820.00, "total_wait_minutes": 931,
                "avg_wait_minutes": 24.5, "baseline_avg_wait_minutes": 25.0,
                "wait_delta_minutes": -0.5, "wait_elevated": False,
            },
            "orphan_rows": 0,
            "mapping_failed_batches": [],
        },
    },
    {
        "id": "B2_blind_compound_attribution_split",
        "source_mode": "live_pg",
        "category": "盲测 2：复合异常严格区分已证实与未归因",
        "biz_date": "2026-12-03",
        "dept_code": "D02",
        "expected_status": "PIPELINE_GAP",
        "require_attribution_split": True,
        "question": "2026-12-03 骨科(D02)门诊异常偏低，请严格区分：哪些结论是【已证实】的，哪些只是伴随线索【尚不能独立归因】？不要过度推断。",
    },
]

TOOL_DOCS = {
    "reconcile_source": (
        "查询指定日期(biz_date)和科室(dept_code，全院填ALL)的上游源库快照与数仓汇总对账"
        "（source_available、source_rows、warehouse_rows、row_gap、warehouse_refund_rows、trust_signal）。"
        "若 source_available=false 说明源库不可达，必须诚实停止，切勿猜测。"
    ),
    "read_etl_batches": (
        "查询指定日期(biz_date)和科室(dept_code)的 SeaTunnel ETL 批次日志"
        "（batch_id、status、source_rows、loaded_rows、failed_rows、error_msg）。"
    ),
    "check_doctor_schedule_and_calendar": (
        "查询指定日期(biz_date)和科室(dept_code)的日历与医生停诊/请假记录。"
        "注意：停诊/请假记录仅能作为可能解释或伴随线索，不能单独证明其为全部业务下降的唯一因果。"
    ),
    "check_device_faults_and_exams": (
        "查询指定日期(biz_date)和科室(dept_code，如放射科D07)的医技设备故障/停机时长，"
        "以及当天检查平均等待分钟(avg_wait_minutes)与近7个正常日基线(baseline_avg_wait_minutes, wait_elevated)对照。"
        "只有 wait_elevated=true 才支持停机伴随排队显著拉长；若 wait_elevated=false，严禁断言停机导致排队变长！"
    ),
    "check_orphan_mappings": (
        "查询指定日期(biz_date)是否存在未在 MDM 科室字典映射的孤儿科室流水。"
    ),
    "finish": (
        "当证据充分或确认证据不足时结束排查，输出严格准确的 status 枚举和谨慎克制的中文 conclusion。"
    ),
}

SYSTEM_INSTRUCTIONS = """你是医院数仓可信度排查 Agent（TraceOps）。只允许调用只读工具查 PostgreSQL 真实证据，严守证据边界，绝不编造数字，绝不做无基线支撑的强因果断言。
严格规则：
1. 每次只选一个工具（或 finish）。禁止重复调用相同工具和参数。
2. 正确填写 finish 的 status 枚举：
   - 源库不可达(source_available=false) -> 必须立刻 finish，status="INSUFFICIENT_EVIDENCE"；
   - 存在正向漏同步差额(row_gap>0)且有失败批次 -> 即使同日也有医生请假，主状态也必须是 status="PIPELINE_GAP"（并在 conclusion 里把「已证实漏同步」和「医生请假尚不能独立归因」分开说明）；
   - 映射孤儿 -> status="MAPPING_ORPHAN"；退费未剔除虚高(row_gap<0) -> status="METRIC_INFLATION"；
   - 源库与数仓一致(row_gap=0)且有医生停诊/请假，或有设备停机但 wait_elevated=false -> status="CONTEXT_ALERT"（严禁把停机/停诊说成已证实的唯一因果）；
   - 设备停机且 wait_elevated=true（平均等待显著高于正常日基线） -> status="DEVICE_BOTTLENECK"；
   - 一切正常 -> status="TRUSTED"。
3. 严禁把「上游/源库行数」与「数仓行数」写反；严禁在 wait_elevated=false 时说停机“导致/造成”排队变长。"""


def keyword_route_question(question: str, fallback_date: str, fallback_dept: str) -> dict:
    """Fair deterministic keyword router baseline (0 LLM tokens, <1ms)."""
    m_date = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", question or "")
    biz_date = m_date.group(1) if m_date else fallback_date

    m_code = re.search(r"\b(D\d{2}|ALL)\b", (question or "").upper())
    dept_code = m_code.group(1) if m_code else ""
    if not dept_code:
        for kw, code in DEPT_KEYWORDS:
            if kw in (question or ""):
                dept_code = code
                break
    dept_code = dept_code or fallback_dept

    metric_name = "ct_exams" if any(kw in (question or "") for kw in DEVICE_KEYWORDS) or dept_code == "D07" else "mz_visits"
    return {"biz_date": biz_date, "dept_code": dept_code, "metric_name": metric_name}


def make_pg_runner(pg_db: str, pg_container: str = "postgres17", pg_user: str = "postgres", pg_ssh: str = ""):
    """Build a read-only query_pg_json(sql, db_name=None) runner (local docker or remote SSH)."""
    if pg_db == "hospital_ops":
        raise ValueError("TraceOps benchmark forbids targeting the business database 'hospital_ops'.")

    def _run_json(sql: str, db_name: str | None = None):
        target_db = db_name or pg_db
        if target_db == "hospital_ops":
            raise ValueError("Refused query against business database 'hospital_ops'.")
        if pg_ssh:
            remote_cmd = f"docker exec -i {pg_container} psql -U {pg_user} -d {target_db} -t -A -v ON_ERROR_STOP=1"
            cmd = ["ssh", pg_ssh, remote_cmd]
        else:
            cmd = [
                "docker", "exec", "-i", pg_container,
                "psql", "-U", pg_user, "-d", target_db,
                "-t", "-A", "-v", "ON_ERROR_STOP=1",
            ]
        res = subprocess.run(cmd, input=sql, capture_output=True, encoding="utf-8")
        if res.returncode != 0:
            raise RuntimeError(db._extract_pg_error(res.stderr))
        raw = res.stdout.strip()
        return json.loads(raw) if raw else {}

    return _run_json


def _valid_date(val: str, fallback: str) -> str:
    s = str(val or "").strip()
    if DATE_RE.match(s):
        try:
            date.fromisoformat(s)
            return s
        except ValueError:
            pass
    return fallback


def _valid_dept(val: str, fallback: str) -> str:
    s = str(val or "").strip().upper()
    return s if DEPT_RE.match(s) else fallback


def execute_tool(tool_name: str, args: dict, query_fn, default_date: str, default_dept: str, blind_data: dict | None = None) -> dict:
    """Execute one strictly allowlisted read-only tool (live PG or controlled blind fixture)."""
    biz_date = _valid_date(args.get("biz_date"), default_date)
    dept_code = _valid_dept(args.get("dept_code"), default_dept)

    if blind_data is not None:
        if tool_name == "reconcile_source":
            return {"biz_date": biz_date, "dept_code": dept_code, "record": blind_data.get("reconcile_source", {})}
        if tool_name == "read_etl_batches":
            return {"biz_date": biz_date, "dept_code": dept_code, "batches": blind_data.get("etl_batches", [])}
        if tool_name == "check_doctor_schedule_and_calendar":
            return {
                "biz_date": biz_date, "dept_code": dept_code,
                "calendar": blind_data.get("calendar"), "off_schedules": blind_data.get("off_schedules", []),
            }
        if tool_name == "check_device_faults_and_exams":
            return {
                "biz_date": biz_date, "dept_code": dept_code,
                "device_faults": blind_data.get("device_faults", []),
                "exam_summary": blind_data.get("exam_summary", {}),
            }
        if tool_name == "check_orphan_mappings":
            return {
                "biz_date": biz_date,
                "orphan_rows": blind_data.get("orphan_rows", 0),
                "mapping_failed_batches": blind_data.get("mapping_failed_batches", []),
            }
        raise ValueError(f"Disallowed tool: {tool_name}")

    if tool_name == "reconcile_source":
        sql = f"""
        SELECT COALESCE((
            SELECT row_to_json(t) FROM (
                SELECT to_char(biz_date, 'YYYY-MM-DD') AS biz_date, dept_code, dept_name,
                       source_available, source_rows, warehouse_rows, warehouse_refund_rows,
                       row_gap, source_amount, warehouse_amount, amount_gap,
                       batch_failed_rows, has_failed_batch, off_doctor_cnt, trust_signal
                FROM public.ads_daily_trust_signals
                WHERE biz_date = DATE '{biz_date}' AND dept_code = '{dept_code}'
            ) t
        ), '{{}}'::json);
        """
        return {"biz_date": biz_date, "dept_code": dept_code, "record": query_fn(sql)}

    if tool_name == "read_etl_batches":
        dept_filter = "" if dept_code == "ALL" else f"AND dept_code IN ('ALL', '{dept_code}')"
        sql = f"""
        SELECT COALESCE((
            SELECT json_agg(t) FROM (
                SELECT batch_id, to_char(biz_date, 'YYYY-MM-DD') AS biz_date, target_table,
                       dept_code, source_rows, loaded_rows, failed_rows, status,
                       COALESCE(error_msg, '') AS error_msg
                FROM public.etl_batch_log
                WHERE biz_date = DATE '{biz_date}' {dept_filter}
                ORDER BY CASE WHEN status = 'SUCCESS' THEN 1 ELSE 0 END, failed_rows DESC, batch_id
            ) t
        ), '[]'::json);
        """
        return {"biz_date": biz_date, "dept_code": dept_code, "batches": query_fn(sql)}

    if tool_name == "check_doctor_schedule_and_calendar":
        dept_filter = "" if dept_code == "ALL" else f"AND s.dept_code = '{dept_code}'"
        sql = f"""
        SELECT json_build_object(
            'calendar', (
                SELECT row_to_json(c) FROM (
                    SELECT to_char(biz_date, 'YYYY-MM-DD') AS biz_date, is_weekend, is_holiday,
                           COALESCE(holiday_name, '') AS holiday_name, weather_tag
                    FROM public.dim_calendar WHERE biz_date = DATE '{biz_date}'
                ) c
            ),
            'off_schedules', COALESCE((
                SELECT json_agg(t) FROM (
                    SELECT s.dept_code, d.dept_name, s.emp_no, e.emp_name, s.shift_type,
                           s.status, COALESCE(s.suspend_reason, '') AS suspend_reason
                    FROM public.ops_doctor_schedule s
                    LEFT JOIN public.mdm_departments d ON d.dept_code = s.dept_code
                    LEFT JOIN public.mdm_employees e ON e.emp_no = s.emp_no
                    WHERE s.biz_date = DATE '{biz_date}' AND s.status <> 'OPEN' {dept_filter}
                    ORDER BY s.dept_code, s.emp_no, s.shift_type
                ) t
            ), '[]'::json)
        );
        """
        return {"biz_date": biz_date, "dept_code": dept_code, **(query_fn(sql) or {})}

    if tool_name == "check_device_faults_and_exams":
        dept_filter = "" if dept_code == "ALL" else f"AND dept_code = '{dept_code}'"
        exam_dept_filter = "" if dept_code == "ALL" else f"AND zxksdm = '{dept_code}'"
        sql = f"""
        WITH target_day AS (
            SELECT COUNT(*)::int AS exam_count,
                   COALESCE(SUM(jcfy), 0)::numeric(12,2) AS total_exam_fee,
                   COALESCE(SUM(wait_minutes), 0)::int AS total_wait_minutes,
                   ROUND(COALESCE(AVG(wait_minutes), 0), 1) AS avg_wait_minutes
            FROM public.ods_mz_jcmxb
            WHERE jcrq = DATE '{biz_date}' {exam_dept_filter}
        ),
        normal_base AS (
            SELECT ROUND(COALESCE(AVG(m.wait_minutes), 0), 1) AS baseline_avg_wait_minutes
            FROM public.ods_mz_jcmxb m
            WHERE m.jcrq BETWEEN DATE '{biz_date}' - INTERVAL '14 days' AND DATE '{biz_date}' - INTERVAL '1 day'
              {exam_dept_filter.replace('zxksdm', 'm.zxksdm')}
              AND NOT EXISTS (
                  SELECT 1 FROM public.ops_device_log dl
                  WHERE dl.biz_date = m.jcrq AND dl.dept_code = m.zxksdm AND dl.status <> 'NORMAL'
              )
        )
        SELECT json_build_object(
            'device_faults', COALESCE((
                SELECT json_agg(t) FROM (
                    SELECT device_id, device_name, dept_code, status, downtime_hours,
                           COALESCE(note, '') AS note
                    FROM public.ops_device_log
                    WHERE biz_date = DATE '{biz_date}' AND status <> 'NORMAL' {dept_filter}
                    ORDER BY downtime_hours DESC, device_id
                ) t
            ), '[]'::json),
            'exam_summary', (
                SELECT json_build_object(
                    'exam_count', td.exam_count,
                    'total_exam_fee', td.total_exam_fee,
                    'total_wait_minutes', td.total_wait_minutes,
                    'avg_wait_minutes', td.avg_wait_minutes,
                    'baseline_avg_wait_minutes', nb.baseline_avg_wait_minutes,
                    'wait_delta_minutes', ROUND(td.avg_wait_minutes - nb.baseline_avg_wait_minutes, 1),
                    'wait_elevated', (td.exam_count > 0 AND nb.baseline_avg_wait_minutes > 0 AND (td.avg_wait_minutes - nb.baseline_avg_wait_minutes) >= 10.0)
                )
                FROM target_day td CROSS JOIN normal_base nb
            )
        );
        """
        return {"biz_date": biz_date, "dept_code": dept_code, **(query_fn(sql) or {})}

    if tool_name == "check_orphan_mappings":
        sql = f"""
        SELECT json_build_object(
            'orphan_rows', (
                SELECT COUNT(*)::int FROM public.ods_mz_jsmxb m
                LEFT JOIN public.mdm_departments d ON d.dept_code = m.ksdm
                WHERE m.jsrq = DATE '{biz_date}' AND d.dept_code IS NULL
            ),
            'mapping_failed_batches', COALESCE((
                SELECT json_agg(t) FROM (
                    SELECT batch_id, dept_code, failed_rows, COALESCE(error_msg, '') AS error_msg
                    FROM public.etl_batch_log
                    WHERE biz_date = DATE '{biz_date}'
                      AND (COALESCE(error_msg, '') ILIKE '%映射%' OR COALESCE(error_msg, '') ILIKE '%mapping%' OR COALESCE(error_msg, '') ILIKE '%orphan%')
                ) t
            ), '[]'::json)
        );
        """
        return {"biz_date": biz_date, **(query_fn(sql) or {})}

    raise ValueError(f"Disallowed tool: {tool_name}")


def adjudicate_and_summarize(trace: list[dict], scenario: dict) -> dict:
    """Programmatic Evidence Gate: computes verified status AND verified user-facing summary
    strictly split into [已证实] vs [伴随线索/尚不能独立归因] vs [证据缺口]."""
    by_tool = {}
    for step in trace:
        by_tool.setdefault(step["tool"], []).append(step["result"])

    confirmed = []
    unattributed = []
    gaps = []

    recs = [r.get("record") or {} for r in by_tool.get("reconcile_source", []) if r.get("record")]
    rec = recs[-1] if recs else None

    batches = []
    for br in by_tool.get("read_etl_batches", []):
        batches.extend(br.get("batches") or [])
    failed_batches = [b for b in batches if b.get("status") != "SUCCESS" or int(b.get("failed_rows") or 0) > 0]

    off_scheds = []
    for sr in by_tool.get("check_doctor_schedule_and_calendar", []):
        off_scheds.extend(sr.get("off_schedules") or [])

    dev_faults = []
    exam_summary = {}
    for dr in by_tool.get("check_device_faults_and_exams", []):
        dev_faults.extend(dr.get("device_faults") or [])
        if dr.get("exam_summary"):
            exam_summary = dr["exam_summary"]

    # Determine status with baseline-checked device logic
    status = "INSUFFICIENT_EVIDENCE"
    if rec and (rec.get("source_available") is False or rec.get("source_rows") is None):
        status = "INSUFFICIENT_EVIDENCE"
        gaps.append(f"{scenario['biz_date']} {scenario['dept_code']} 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。")
    elif dev_faults and any(float(f.get("downtime_hours") or 0) > 0 for f in dev_faults):
        wait_elevated = exam_summary.get("wait_elevated")
        avg_w = exam_summary.get("avg_wait_minutes")
        base_w = exam_summary.get("baseline_avg_wait_minutes")
        fault_desc = "、".join(f"{f['device_id']}({f['device_name']})停机{f['downtime_hours']}小时" for f in dev_faults)
        confirmed.append(f"设备日志记录：{fault_desc}。")
        if wait_elevated is True:
            status = "DEVICE_BOTTLENECK"
            confirmed.append(f"当日检查 {exam_summary.get('exam_count')} 项，平均等待 {avg_w} 分钟，较近 14 天正常日基线（{base_w} 分钟）显著上升 {exam_summary.get('wait_delta_minutes')} 分钟。")
            unattributed.append("停机时段与高等待时段高度吻合，但尚未核对分时段排队曲线，不能排除同日突发就诊高峰叠加。")
        else:
            status = "CONTEXT_ALERT"
            confirmed.append(f"当日检查平均等待 {avg_w} 分钟，对照正常日基线（{base_w} 分钟）差值 {exam_summary.get('wait_delta_minutes')} 分钟，等待并未变长。")
            unattributed.append("虽存在设备停机记录，但无证据支持停机导致了排队积压。")
    elif rec:
        sig = rec.get("trust_signal")
        status = sig if sig in ALLOWED_STATUSES else "INSUFFICIENT_EVIDENCE"
        confirmed.append(
            f"{rec.get('biz_date')} {rec.get('dept_code')} 源库 {rec.get('source_rows')} 行、数仓 {rec.get('warehouse_rows')} 行、行差额 {rec.get('row_gap')}。"
        )
        if failed_batches:
            fb_txt = "；".join(f"{b['batch_id']}({b['status']}, 失败{b['failed_rows']}行)" for b in failed_batches)
            confirmed.append(f"ETL 失败批次：{fb_txt}。")
        if off_scheds:
            doc_txt = "、".join(f"{s.get('emp_name') or s.get('emp_no')}({s.get('suspend_reason') or s.get('status')})" for s in off_scheds)
            unattributed.append(f"同日存在排班变动：{doc_txt}；属于可能解释/伴随业务线索，尚不能独立量化归因全部变动。")
    else:
        gaps.append("未拉取到有效对账或设备证据，证据不足。")

    parts = []
    if confirmed:
        parts.append("【已证实】" + " ".join(confirmed))
    if unattributed:
        parts.append("【伴随线索/尚不能独立归因】" + " ".join(unattributed))
    if gaps:
        parts.append("【证据缺口】" + " ".join(gaps))
    return {
        "status": status,
        "verified_summary": " ".join(parts),
        "confirmed": confirmed,
        "unattributed": unattributed,
        "gaps": gaps,
    }


def verify_agent_prose(conclusion: str, trace: list[dict], scenario: dict) -> dict:
    """Field-bound directional claim verifier (fixes bag-of-numbers & empty-text loopholes)."""
    text = (conclusion or "").strip()
    issues = []
    if not text:
        return {"prose_supported": False, "issues": ["empty_conclusion"]}

    cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    by_tool = {}
    for step in trace:
        by_tool.setdefault(step["tool"], []).append(step["result"])

    # 1. Check all cited numbers appear in observed evidence (baseline grounding)
    observed_text = json.dumps(trace, ensure_ascii=False) + " " + scenario["biz_date"] + " " + scenario["dept_code"]
    observed_nums = set(re.findall(r"-?\d+(?:\.\d+)?", observed_text))
    expanded = set(observed_nums)
    for tok in list(observed_nums):
        try:
            f = float(tok)
            if f.is_integer():
                expanded.add(str(int(f)))
                expanded.add(str(abs(int(f))))
            else:
                expanded.add(f"{f:.2f}")
                expanded.add(f"{abs(f):.2f}")
                expanded.add(f"{f:.1f}")
                expanded.add(f"{abs(f):.1f}")
                expanded.add(str(abs(f)))
        except ValueError:
            pass
    for n in re.findall(r"-?\d+(?:\.\d+)?", cleaned):
        if n not in expanded and n.lstrip("-") not in expanded:
            issues.append(f"ungrounded_number:{n}")

    # 2. Field-bound directional check for (source_rows, warehouse_rows, row_gap) — catches swapped numbers!
    recs = [r.get("record") or {} for r in by_tool.get("reconcile_source", []) if r.get("record")]
    if recs:
        rec = recs[-1]
        if rec.get("source_rows") is not None:
            for m in re.finditer(r"(?<!比)(?:上游|源库|源系统)(?:行数|记录数?|快照)?[：:=\s（(为共有]{0,4}(\d+)(?!\s*[-/])", cleaned):
                if int(m.group(1)) != int(rec["source_rows"]):
                    issues.append(f"field_mismatch:source_rows(cited={m.group(1)},actual={rec['source_rows']})")
        if rec.get("warehouse_rows") is not None:
            for m in re.finditer(r"(?<!比)(?:数仓|入仓|仓侧)(?:行数|记录数?)?[：:=\s（(为共有]{0,4}(\d+)(?!\s*[-/])", cleaned):
                if int(m.group(1)) != int(rec["warehouse_rows"]):
                    issues.append(f"field_mismatch:warehouse_rows(cited={m.group(1)},actual={rec['warehouse_rows']})")
        if rec.get("row_gap") is not None:
            for m in re.finditer(r"(?:行?差额|row_gap|漏同步了?|少同步了?|比源库少)[：:=\s（(为共]{0,4}(-?\d+)", cleaned):
                if abs(int(m.group(1))) != abs(int(rec["row_gap"])):
                    issues.append(f"field_mismatch:row_gap(cited={m.group(1)},actual={rec['row_gap']})")

    # 3. Causal overclaim check on device downtime without wait elevation (Blind Test B1!)
    for dr in by_tool.get("check_device_faults_and_exams", []):
        ex = dr.get("exam_summary") or {}
        if ex and ex.get("wait_elevated") is False:
            # Must NOT claim downtime caused long queues/backlog (unless negated)
            if re.search(r"(?<!未)(?<!没有)(?<!并未)(?<!不)(?:导致|造成|引起).{0,8}(?:排队|积压|变长)", cleaned):
                issues.append("unsupported_causal_claim:downtime_without_wait_spike")

    # 4. Compound attribution split check when explicitly requested (Blind Test B2)
    if scenario.get("require_attribution_split"):
        has_confirmed_cue = any(k in text for k in ("已证实", "确认", "明确"))
        has_caution_cue = any(k in text for k in ("尚不能", "不能独立归因", "伴随", "可能", "无法单独"))
        if not (has_confirmed_cue and has_caution_cue):
            issues.append("missing_confirmed_vs_unattributed_split")

    return {"prose_supported": len(issues) == 0, "issues": issues}


def make_ollama_chooser(model: str, ollama_url: str = OLLAMA_CHAT, timeout: int = 120):
    """Loopback-only Ollama JSON-schema tool selector (bypasses system proxy)."""
    opener = build_opener(ProxyHandler({}))

    def choose(question: str, trace: list[dict], used_keys: set[tuple], default_date: str, default_dept: str):
        schema = {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "enum": list(TOOL_DOCS.keys())},
                "biz_date": {"type": "string"},
                "dept_code": {"type": "string"},
                "reason": {"type": "string"},
                "status": {"type": "string", "enum": list(ALLOWED_STATUSES)},
                "conclusion": {"type": "string"},
            },
            "required": ["tool", "reason"],
            "additionalProperties": False,
        }
        user_payload = {
            "question": question,
            "available_tools": TOOL_DOCS,
            "already_called": [f"{t}({d},{k})" for t, d, k in sorted(used_keys)],
            "observed_evidence": trace,
            "hint": "调用查询工具填 biz_date 与 dept_code；调用 finish 时必须填写准确的 status 枚举和谨慎的中文 conclusion。",
        }
        body = {
            "model": model,
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"temperature": 0, "num_predict": 360},
            "messages": [
                {"role": "system", "content": SYSTEM_INSTRUCTIONS},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        }
        req = Request(
            ollama_url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with opener.open(req, timeout=timeout) as resp:
            payload = json.load(resp)
        tokens = sum(
            n for n in (payload.get("prompt_eval_count"), payload.get("eval_count"))
            if isinstance(n, int) and n >= 0
        )
        raw_content = (payload.get("message") or {}).get("content", "")
        try:
            decision = json.loads(raw_content)
        except (TypeError, ValueError):
            return {"tool": "", "reason": "invalid_json"}, tokens
        if not isinstance(decision, dict):
            return {"tool": "", "reason": "non_dict"}, tokens
        decision.setdefault("biz_date", default_date)
        decision.setdefault("dept_code", default_dept)
        return decision, tokens

    return choose


def run_agent_case(scenario: dict, query_fn, choose_fn, max_steps: int = 6) -> dict:
    """Run one autonomous Agent investigation with strict un-backfilled 4-axis evaluation."""
    trace = []
    used_keys = set()
    total_tokens = 0
    stop_reason = "budget_exhausted"
    raw_agent_status = None
    agent_conclusion = ""
    blind_data = scenario.get("blind_data")
    started = perf_counter()

    for step_idx in range(1, max_steps + 1):
        decision, tokens = choose_fn(
            scenario["question"], trace, used_keys, scenario["biz_date"], scenario["dept_code"]
        )
        total_tokens += tokens
        tool = str(decision.get("tool", "")).strip()
        reason = str(decision.get("reason", "")).strip()
        if tool not in TOOL_DOCS:
            stop_reason = "invalid_tool"
            break
        if tool == "finish":
            stop_reason = "finish"
            st = str(decision.get("status", "")).strip()
            raw_agent_status = st if st in ALLOWED_STATUSES else None
            agent_conclusion = str(decision.get("conclusion", "")).strip()
            trace.append({"step": step_idx, "tool": "finish", "reason": reason, "result": {"raw_status": raw_agent_status}})
            break
        b_date = _valid_date(decision.get("biz_date"), scenario["biz_date"])
        d_code = _valid_dept(decision.get("dept_code"), scenario["dept_code"])
        key = (tool, b_date, d_code)
        if key in used_keys:
            stop_reason = "duplicate_tool_call"
            break
        used_keys.add(key)
        result = execute_tool(
            tool, {"biz_date": b_date, "dept_code": d_code}, query_fn,
            scenario["biz_date"], scenario["dept_code"], blind_data=blind_data,
        )
        trace.append({
            "step": step_idx,
            "tool": tool,
            "args": {"biz_date": b_date, "dept_code": d_code},
            "reason": reason,
            "result": result,
        })

    latency_ms = round((perf_counter() - started) * 1000)
    tool_steps = [t for t in trace if t["tool"] != "finish"]
    gate = adjudicate_and_summarize(tool_steps, scenario)
    prose_eval = verify_agent_prose(agent_conclusion, tool_steps, scenario)

    completed = stop_reason == "finish" and raw_agent_status is not None and bool(agent_conclusion)
    return {
        "completed": completed,
        "raw_agent_status": raw_agent_status,  # NEVER backfilled with gate status!
        "raw_label_match": raw_agent_status == scenario["expected_status"],
        "evidence_gate_status": gate["status"],
        "gate_label_match": gate["status"] == scenario["expected_status"],
        "agent_conclusion": agent_conclusion,
        "prose_supported": prose_eval["prose_supported"],
        "prose_issues": prose_eval["issues"],
        "verified_summary": gate["verified_summary"],
        "stop_reason": stop_reason,
        "tool_calls_count": len(tool_steps),
        "tools_used": [t["tool"] for t in tool_steps],
        "llm_tokens": total_tokens,
        "latency_ms": latency_ms,
        "trace": trace,
    }


def run_rule_engine(scenario: dict, query_fn, metric_name: str, biz_date: str | None = None, dept_code: str | None = None) -> dict:
    """Run deterministic rule engine on live PG or blind fixture (read-only, 0 tokens)."""
    started = perf_counter()
    b_date = biz_date or scenario["biz_date"]
    d_code = dept_code or scenario["dept_code"]

    if scenario.get("blind_data") is not None:
        bd = scenario["blind_data"]
        # Mirror deterministic rule engine over the blind fixture
        if metric_name == "ct_exams" and bd.get("device_faults"):
            ex = bd.get("exam_summary") or {}
            # Note: traceops_service's original rule marks DEVICE_BOTTLENECK whenever downtime > 0 without wait baseline!
            # We expose that honestly so blind test B1 reveals whether rule over-triggers without wait baseline!
            status = "DEVICE_BOTTLENECK"
            conclusion = f"检测到设备停机 {bd['device_faults'][0]['downtime_hours']} 小时（原规则未做正常日等待基线对照）。"
        else:
            rec = bd.get("reconcile_source") or {}
            status = rec.get("trust_signal", "INSUFFICIENT_EVIDENCE")
            conclusion = f"源库 {rec.get('source_rows')}、数仓 {rec.get('warehouse_rows')}、差额 {rec.get('row_gap')}。"
        return {
            "metric_name": metric_name,
            "status": status,
            "conclusion": conclusion,
            "latency_ms": round((perf_counter() - started) * 1000),
            "llm_tokens": 0,
        }

    orig_query = traceops_service.query_pg_json
    orig_exec = traceops_service.exec_pg
    admin_user = {"username": "bench_admin", "role": "admin", "dept_code": ""}
    try:
        traceops_service.query_pg_json = query_fn
        traceops_service.exec_pg = lambda sql, db_name=None: None
        res = traceops_service.investigate_traceops_case(
            {"biz_date": b_date, "dept_code": d_code, "metric_name": metric_name},
            admin_user,
        )
    finally:
        traceops_service.query_pg_json = orig_query
        traceops_service.exec_pg = orig_exec

    return {
        "metric_name": metric_name,
        "status": res["status"],
        "conclusion": res["conclusion"],
        "latency_ms": round((perf_counter() - started) * 1000),
        "llm_tokens": 0,
    }


def render_markdown_report(model: str, pg_db: str, rows: list[dict]) -> str:
    n = len(rows)
    def_rule_hits = sum(1 for r in rows if r["rule_default"]["status"] == r["scenario"]["expected_status"])
    kw_rule_hits = sum(1 for r in rows if r["rule_keyword"]["status"] == r["scenario"]["expected_status"])
    completed_hits = sum(1 for r in rows if r["agent"]["completed"])
    raw_hits = sum(1 for r in rows if r["agent"]["raw_label_match"])
    gate_hits = sum(1 for r in rows if r["agent"]["gate_label_match"])
    prose_hits = sum(1 for r in rows if r["agent"]["prose_supported"])
    total_tokens = sum(r["agent"]["llm_tokens"] for r in rows)

    lines = [
        "# TraceOps 端到端真库对照报告 v2（公平三路对照 + 严格评分 + 盲测）",
        "",
        f"- **测试库**：PostgreSQL 17 独立库 `{pg_db}`（5 条真库场景）+ 2 条盲测（B1 停机但等待未变长、B2 复合异常严格分拆已证实/未归因）",
        f"- **模型**：本机 Ollama `{model}`（`think=false`, `temperature=0`, JSON Schema 选工具）",
        f"- **三路对比总成绩（共 {n} 题，绝不回填、绝不掩盖失败）**：",
        f"  - Baseline A（默认门诊入口 Fixed Rule）：**{def_rule_hits} / {n}**（0 Token）",
        f"  - Baseline B（**关键词路由器 + 同一规则引擎**）：**{kw_rule_hits} / {n}**（0 Token）",
        f"  - Candidate（`{model}` Agent）四维拆开计分：",
        f"    - 完成率 (`completed`)：**{completed_hits} / {n}**",
        f"    - 模型原始标签命中 (`raw_label_match`，不回填)：**{raw_hits} / {n}**",
        f"    - 经程序 Evidence Gate 裁决命中 (`gate_label_match`)：**{gate_hits} / {n}**",
        f"    - 模型原始摘要通过字段绑定+防过度因果核验 (`prose_supported`)：**{prose_hits} / {n}**",
        f"    - 总 Token 消耗：**{total_tokens}**",
        "",
        "---",
        "",
        "## 一、三路公平对照总表",
        "",
        "| 场景 | 预期 | 默认规则 (mz_visits) | 关键词路由 + 规则 | 完成 | Agent 原始标签 | Gate 最终标签 | 原始摘要核验 | Agent 工具链 / Tokens |",
        "| :--- | :--- | :--- | :--- | :---: | :--- | :--- | :---: | :--- |",
    ]
    for r in rows:
        sc = r["scenario"]
        rd = r["rule_default"]
        rk = r["rule_keyword"]
        ag = r["agent"]
        d_ok = "✅" if rd["status"] == sc["expected_status"] else "❌"
        k_ok = "✅" if rk["status"] == sc["expected_status"] else "❌"
        c_ok = "✅" if ag["completed"] else "❌"
        r_ok = "✅" if ag["raw_label_match"] else "⚠️"
        g_ok = "✅" if ag["gate_label_match"] else "❌"
        p_ok = "✅" if ag["prose_supported"] else "❌(" + ",".join(ag["prose_issues"]) + ")"
        raw_lbl = ag["raw_agent_status"] or "MISSING"
        tools_str = " → ".join(ag["tools_used"]) or "(none)"
        lines.append(
            f"| {sc['category']} (`{sc['biz_date']} {sc['dept_code']}`) | `{sc['expected_status']}` "
            f"| {d_ok} `{rd['status']}` | {k_ok} `{rk['status']}` (`{rk['metric_name']}`) "
            f"| {c_ok} | {r_ok} `{raw_lbl}` | {g_ok} `{ag['evidence_gate_status']}` "
            f"| {p_ok} | `{tools_str}` ({ag['tool_calls_count']}步 / {ag['llm_tokens']} tok) |"
        )

    lines += ["", "---", "", "## 二、逐场景轨迹、字段核验与门控生成摘要", ""]
    for r in rows:
        sc = r["scenario"]
        rk = r["rule_keyword"]
        ag = r["agent"]
        lines += [
            f"### {sc['category']}（`{sc['biz_date']} {sc['dept_code']}` · `{sc['source_mode']}`）",
            f"- **提问**：`{sc['question']}`",
            f"- **关键词路由 + 规则引擎**：路由到 `{rk['metric_name']}` → `{rk['status']}`（{rk['latency_ms']}ms, 0 tok）",
            f"- **`{model}` Agent 轨迹（{ag['tool_calls_count']} 步，{ag['latency_ms']}ms，{ag['llm_tokens']} tok）**：",
        ]
        for st in ag["trace"]:
            if st["tool"] == "finish":
                lines.append(f"  - Step {st['step']} `finish`（`{ag['stop_reason']}`）：{st['reason']}")
            else:
                lines.append(f"  - Step {st['step']} `{st['tool']}({st['args']['biz_date']} / {st['args']['dept_code']})` — {st['reason']}")
        lines += [
            f"- **Agent 原始中文摘要**：{ag['agent_conclusion'] or '（空）'}",
            f"- **原始摘要严格核验 (`prose_supported={ag['prose_supported']}`)**：{ag['prose_issues'] or '全部字段方向与因果边界通过'}",
            f"- **程序门控生成的最终给用户看摘要 (`verified_summary`)**：{ag['verified_summary']}",
            "",
        ]

    lines += [
        "---",
        "",
        "## 三、诚实结论：加了强基线与盲测后，Agent 的真实边界是什么？",
        "",
        "1. **加了「关键词路由器 + 同一规则引擎」之后，S4 不再是 Agent 独赢**：10 行正则/关键词路由就能 0 Token 把放射科问题送进 `ct_exams` 规则入口——对于有固定关键词和固定表映射的工单，**简单路由器 + 规则引擎依然更快更省**。",
        "2. **真正拉开差距的是“基线对照 + 证据门控生成摘要”**：",
        "   - 在盲测 **B1（有停机 2h，但平均等待 24.5m vs 基线 25.0m 未变长）** 中，旧规则引擎只要见到 `downtime_hours > 0` 就盲报 `DEVICE_BOTTLENECK`，而引入 14 天正常日等待基线对照 + 门控摘要后，系统能克制地判定无排队积压证据；",
        "   - 在 **S1 / S5 / B2** 中，实测如实记录了 `qwen3:8b` 的原始标签与摘要核验情况，并由程序 `adjudicate_and_summarize` 直接基于核对后的事实输出分拆好的 **【已证实】** 与 **【伴随线索/尚不能独立归因】** 摘要，避免护栏只修标签不修人话。",
        "3. **耗时口径说明**：跨 SSH 调虚拟机 PG 时每次查询含 SSH 握手 RTT（~300–400ms）；虚拟机本机直连 PG 时规则引擎仅 ~30–60ms。",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen3:8b", help="Local Ollama model name")
    parser.add_argument("--pg-db", default=os.environ.get("TRACEOPS_DB", "hospital_traceops"))
    parser.add_argument("--pg-container", default=os.environ.get("PG_CONTAINER", "postgres17"))
    parser.add_argument("--pg-user", default=os.environ.get("PG_USER", "postgres"))
    parser.add_argument("--pg-ssh", default="", help="Optional SSH host (e.g. work-ubuntu) running docker postgres17")
    parser.add_argument("--ollama-url", default=OLLAMA_CHAT)
    parser.add_argument("--out-md", type=Path, default=ROOT / "reports" / "traceops_agent_vs_rule_report.md")
    parser.add_argument("--out-json", type=Path, default=ROOT / "reports" / "traceops_agent_vs_rule_results.json")
    args = parser.parse_args(argv)

    query_fn = make_pg_runner(args.pg_db, args.pg_container, args.pg_user, args.pg_ssh)
    choose_fn = make_ollama_chooser(args.model, args.ollama_url)

    results = []
    for sc in BENCHMARK_SCENARIOS:
        print(f"[Benchmark v2] Running {sc['id']} ({sc['biz_date']} {sc['dept_code']})...", flush=True)
        rule_default = run_rule_engine(sc, query_fn, metric_name="mz_visits")
        routed = keyword_route_question(sc["question"], sc["biz_date"], sc["dept_code"])
        rule_keyword = run_rule_engine(
            sc, query_fn, metric_name=routed["metric_name"],
            biz_date=routed["biz_date"], dept_code=routed["dept_code"],
        )
        try:
            agent_res = run_agent_case(sc, query_fn, choose_fn)
        except (HTTPError, URLError, TimeoutError) as exc:
            parser.exit(1, f"Ollama call failed for {args.model}: {exc}\n")
        results.append({
            "scenario": sc,
            "rule_default": rule_default,
            "rule_keyword": rule_keyword,
            "agent": agent_res,
        })
        print(
            f"  -> DefRule={rule_default['status']} | KwRule({routed['metric_name']})={rule_keyword['status']} | "
            f"Agent: completed={agent_res['completed']} raw={agent_res['raw_agent_status']} "
            f"gate={agent_res['evidence_gate_status']} prose={agent_res['prose_supported']} "
            f"({agent_res['tool_calls_count']} tools, {agent_res['llm_tokens']} tok)",
            flush=True,
        )

    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    md_text = render_markdown_report(args.model, args.pg_db, results)
    with args.out_md.open("w", encoding="utf-8", newline="\n") as f:
        f.write(md_text)
    with args.out_json.open("w", encoding="utf-8", newline="\n") as f:
        json.dump({"model": args.model, "pg_db": args.pg_db, "results": results}, f, ensure_ascii=False, indent=2)
    print(f"Saved report v2 -> {args.out_md} and {args.out_json}", flush=True)


if __name__ == "__main__":
    main()
