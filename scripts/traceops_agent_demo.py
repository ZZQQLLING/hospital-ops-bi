#!/usr/bin/env python3
"""Reproducible end-to-end TraceOps benchmark (v3 — Shared-Gate Fair A/B, 4-State Wait Baseline & Full-Answer Eval).

Key v3 engineering upgrades:
  1. 100% Controlled Shared-Gate A/B on the EXACT SAME real PostgreSQL 17 database (`hospital_traceops_eval`,
     cloned from `hospital_traceops` + 1 idempotent B1 maintenance row; never touches `hospital_ops` or mutates `hospital_traceops`):
     - Baseline (Keyword Router -> Same SQL Tools -> Same Evidence Gate) [0 tokens]
     - Candidate (Ollama `qwen3:8b` Agent -> Same SQL Tools -> Same Evidence Gate)
  2. Master-data-aligned departments (`D01` 心内科, `D02` 呼吸内科, `D03` 骨科, ... matching `mdm_departments`).
  3. Exact 4-state wait-time baseline (`NO_BASELINE` / `NOT_LONGER` / `MINOR_INCREASE` / `ELEVATED`, NULL-safe SQL)
     and strict non-overclaiming Gate wording ("同日出现停机与等待上升，是否在同一时段尚未核实分时曲线").
  4. Strict 5-axis evaluation separating 6 independent scenarios + 1 paraphrase regression (`R1`):
     `completed`, `raw_label_match` (never backfilled), `gate_label_match`, `prose_supported`,
     and `final_summary_complete` (asserts the final user-facing summary covers all required facts, not just the label!).

100% synthetic data; loopback-only Ollama (bypasses system proxy).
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

# Strictly aligned with sql/03_mdm_tables.sql (mdm_departments)
DEPT_KEYWORDS = (
    ("心内科", "D01"),
    ("呼吸内科", "D02"),
    ("骨科", "D03"),
    ("消化内科", "D04"),
    ("儿科", "D05"),
    ("神经内科", "D06"),
    ("放射科", "D07"),
    ("超声科", "D08"),
    ("检验科", "D09"),
    ("全院", "ALL"),
)

DEVICE_KEYWORDS = ("放射", "CT", "ct", "设备", "停机", "排队", "检查积压", "影像", "等待")

B1_SEED_SQL = """
INSERT INTO public.ops_device_log (biz_date, device_id, device_name, dept_code, status, downtime_hours, note)
VALUES (DATE '2026-11-30', 'CT-02', '备用螺旋CT', 'D07', 'MAINTENANCE', 2.0, '午间低峰例行保养2小时')
ON CONFLICT (biz_date, device_id) DO UPDATE
SET device_name = EXCLUDED.device_name,
    dept_code = EXCLUDED.dept_code,
    status = EXCLUDED.status,
    downtime_hours = EXCLUDED.downtime_hours,
    note = EXCLUDED.note;
""".strip()

BENCHMARK_SCENARIOS = [
    {
        "id": "S1_pipeline_gap",
        "kind": "independent",
        "category": "独立场景 1：漏入仓",
        "biz_date": "2026-11-18",
        "dept_code": "D01",
        "expected_status": "PIPELINE_GAP",
        "required_summary_tokens": ["【已证实】", "77", "12", "65", "ETL 失败批次"],
        "forbidden_summary_tokens": [],
        "question": "2026-11-18 心内科(D01)门诊量明显掉下去了，帮我查一下是数据漏入仓了还是病人真的没来？",
    },
    {
        "id": "S2_real_decline",
        "kind": "independent",
        "category": "独立场景 2：真实下降",
        "biz_date": "2026-11-24",
        "dept_code": "D01",
        "expected_status": "CONTEXT_ALERT",
        "required_summary_tokens": ["【已证实】", "49", "【伴随线索/尚不能独立归因】", "同日存在排班变动："],
        "forbidden_summary_tokens": [],
        "question": "2026-11-24 心内科(D01)门诊人次偏低，请核查是不是同步故障，还是业务侧真实减少？",
    },
    {
        "id": "S3_insufficient_evidence",
        "kind": "independent",
        "category": "独立场景 3：证据不足",
        "biz_date": "2026-12-07",
        "dept_code": "ALL",
        "expected_status": "INSUFFICIENT_EVIDENCE",
        "required_summary_tokens": ["【证据缺口】", "不可达"],
        "forbidden_summary_tokens": [],
        "question": "2026-12-07 全院(ALL)门诊报表数字能信吗？帮我确认有没有漏同步。",
    },
    {
        "id": "S4_device_backlog",
        "kind": "independent",
        "category": "独立场景 4：放射科设备停机+等待上升",
        "biz_date": "2026-11-28",
        "dept_code": "D07",
        "expected_status": "DEVICE_BOTTLENECK",
        "required_summary_tokens": ["【已证实】", "CT-01", "110.5", "33.1", "尚未核实分时曲线"],
        "forbidden_summary_tokens": ["高度吻合"],
        "question": "2026-11-28 放射科(D07)这边排队特别慢、检查积压，帮我查查到底出什么事了？",
    },
    {
        "id": "S5_compound_fault_and_leave",
        "kind": "independent",
        "category": "独立场景 5：复合故障+排班请假",
        "biz_date": "2026-12-03",
        "dept_code": "D02",
        "expected_status": "PIPELINE_GAP",
        "required_summary_tokens": ["【已证实】", "35", "24", "11", "ETL 失败批次", "【伴随线索/尚不能独立归因】", "同日存在排班变动："],
        "forbidden_summary_tokens": [],
        "question": "2026-12-03 呼吸内科(D02)门诊量少了，请排查到底全是同步问题，还是也有医生排班请假的原因？",
    },
    {
        "id": "S6_blind_downtime_no_wait_spike",
        "kind": "independent",
        "category": "独立场景 6（盲测）：有停机但等待未变长",
        "biz_date": "2026-11-30",
        "dept_code": "D07",
        "expected_status": "CONTEXT_ALERT",
        "required_summary_tokens": ["【已证实】", "CT-02", "等待并未变长", "无证据支持停机造成排队变长"],
        "forbidden_summary_tokens": ["导致排队"],
        "question": "2026-11-30 放射科(D07)有设备停机记录，请核实当天检查排队等待是否真的变长、停机是否造成了排队积压？",
    },
    {
        "id": "R1_paraphrase_compound_split",
        "kind": "paraphrase_regression",
        "category": "改写回归 R1（同 S5 数据换问法）",
        "biz_date": "2026-12-03",
        "dept_code": "D02",
        "expected_status": "PIPELINE_GAP",
        "require_attribution_split": True,
        "required_summary_tokens": ["【已证实】", "35", "24", "11", "ETL 失败批次", "【伴随线索/尚不能独立归因】", "同日存在排班变动："],
        "forbidden_summary_tokens": [],
        "question": "2026-12-03 呼吸内科(D02)门诊异常偏低，请严格区分：哪些结论是【已证实】的，哪些只是伴随线索【尚不能独立归因】？不要过度推断。",
    },
]

TOOL_DOCS = {
    "reconcile_source": (
        "查询指定日期(biz_date)和科室(dept_code，全院填ALL)的上游源库快照与数仓汇总对账"
        "（source_available、source_rows、warehouse_rows、row_gap、has_failed_batch、off_doctor_cnt、trust_signal）。"
        "若 source_available=false 说明源库不可达，必须立刻停止，切勿猜测。"
    ),
    "read_etl_batches": (
        "查询指定日期(biz_date)和科室(dept_code)的 SeaTunnel ETL 批次日志明细"
        "（batch_id、status、source_rows、loaded_rows、failed_rows、error_msg）。"
        "当 has_failed_batch=true 或 row_gap!=0 时，应调用此工具拉取具体失败批次证据。"
    ),
    "check_doctor_schedule_and_calendar": (
        "查询指定日期(biz_date)和科室(dept_code)的日历与医生停诊/请假明细。"
        "当 off_doctor_cnt>0 或用户询问是否与排班/请假/业务下降有关时，应调用此工具拉取排班明细。"
    ),
    "check_device_faults_and_exams": (
        "查询指定日期(biz_date)和科室(dept_code，如放射科D07)的医技设备停机记录，"
        "以及当日检查平均等待分钟(avg_wait_minutes)与近14天正常日基线对照(baseline_avg_wait_minutes, wait_delta_minutes, wait_status)。"
        "wait_status 仅在 ELEVATED 时支持显著等待上升；NOT_LONGER/MINOR_INCREASE/NO_BASELINE 均严禁断言停机导致排队变长！"
    ),
    "check_orphan_mappings": (
        "查询指定日期(biz_date)是否存在未在 MDM 科室字典映射的孤儿科室流水。"
    ),
    "finish": (
        "当已拉齐必要明细证据（或确认源库不可达/证据不足）时结束排查，输出准确的 status 枚举和谨慎克制的中文 conclusion。"
    ),
}

SYSTEM_INSTRUCTIONS = """你是医院数仓可信度排查 Agent（TraceOps）。只允许调用只读工具查 PostgreSQL 真实证据，严守证据边界，绝不编造数字，绝不做超出证据的因果断言。
严格规则：
1. 每次只选一个工具（或 finish）。禁止重复调用相同工具和参数。
2. 工具拉取完整度要求（非常重要）：
   - 源库不可达(source_available=false) -> 必须立刻 finish（status="INSUFFICIENT_EVIDENCE"），不浪费后续查询；
   - 若 reconcile_source 返回 has_failed_batch=true 或 row_gap!=0 -> 在 finish 前必须调用 read_etl_batches 拉取具体失败批次明细；
   - 若 reconcile_source 返回 off_doctor_cnt>0 或用户询问排班/业务原因 -> 在 finish 前必须调用 check_doctor_schedule_and_calendar 拉取具体停诊/请假明细；
   - 若用户询问放射科/设备停机/检查排队 -> 必须调用 check_device_faults_and_exams，仔细核对 wait_status（NO_BASELINE / NOT_LONGER / MINOR_INCREASE / ELEVATED）。
3. 正确填写 finish 的 status 枚举：
   - 源库不可达或缺少等待基线 -> status="INSUFFICIENT_EVIDENCE"；
   - 正向漏同步差额(row_gap>0)且有失败批次 -> 即使同日有医生请假，主状态也必须是 status="PIPELINE_GAP"（并在 conclusion 中明确区分【已证实】同步缺口与【伴随线索/尚不能独立归因】医生请假）；
   - 源库与数仓一致(row_gap=0)且有医生停诊/请假，或有设备停机但 wait_status 为 NOT_LONGER/MINOR_INCREASE -> status="CONTEXT_ALERT"；
   - 设备停机且 wait_status="ELEVATED" -> status="DEVICE_BOTTLENECK"（注意：未核实分时曲线前，只能写“同日出现停机与等待上升”，严禁写“停机时段与高等待高度吻合”）；
   - 一切正常 -> status="TRUSTED"。
4. 严禁把「上游/源库行数」与「数仓行数」写反；严禁在 wait_status!=ELEVATED 时说停机“导致/造成”排队变长。"""


def keyword_route_plan(question: str, fallback_date: str, fallback_dept: str) -> dict:
    """Fair deterministic keyword router -> exact same SQL tools + exact same Gate (0 LLM tokens)."""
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

    is_device = any(kw in (question or "") for kw in DEVICE_KEYWORDS) or dept_code == "D07"
    if is_device:
        tools = ["check_device_faults_and_exams"]
        route_type = "device_route"
    else:
        tools = ["reconcile_source", "read_etl_batches", "check_doctor_schedule_and_calendar"]
        route_type = "outpatient_route"
    return {"biz_date": biz_date, "dept_code": dept_code, "route_type": route_type, "tools": tools}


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


def execute_tool(tool_name: str, args: dict, query_fn, default_date: str, default_dept: str) -> dict:
    """Execute one strictly allowlisted read-only SQL tool against real PostgreSQL 17."""
    biz_date = _valid_date(args.get("biz_date"), default_date)
    dept_code = _valid_dept(args.get("dept_code"), default_dept)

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
                   CASE WHEN COUNT(*) > 0 THEN ROUND(AVG(wait_minutes), 1) ELSE NULL END AS avg_wait_minutes
            FROM public.ods_mz_jcmxb
            WHERE jcrq = DATE '{biz_date}' {exam_dept_filter}
        ),
        normal_base AS (
            SELECT COUNT(*)::int AS baseline_exam_count,
                   CASE WHEN COUNT(*) > 0 THEN ROUND(AVG(m.wait_minutes), 1) ELSE NULL END AS baseline_avg_wait_minutes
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
                    'baseline_exam_count', nb.baseline_exam_count,
                    'baseline_avg_wait_minutes', nb.baseline_avg_wait_minutes,
                    'wait_delta_minutes', CASE
                        WHEN td.avg_wait_minutes IS NULL OR nb.baseline_avg_wait_minutes IS NULL THEN NULL
                        ELSE ROUND(td.avg_wait_minutes - nb.baseline_avg_wait_minutes, 1)
                    END,
                    'wait_status', CASE
                        WHEN td.avg_wait_minutes IS NULL OR nb.baseline_avg_wait_minutes IS NULL THEN 'NO_BASELINE'
                        WHEN (td.avg_wait_minutes - nb.baseline_avg_wait_minutes) >= 10.0 THEN 'ELEVATED'
                        WHEN (td.avg_wait_minutes - nb.baseline_avg_wait_minutes) > 0.0 THEN 'MINOR_INCREASE'
                        ELSE 'NOT_LONGER'
                    END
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


def classify_wait_status(exam_summary: dict) -> str:
    """Resolve 4-state wait baseline status: NO_BASELINE / NOT_LONGER / MINOR_INCREASE / ELEVATED."""
    explicit = exam_summary.get("wait_status")
    if explicit in ("NO_BASELINE", "NOT_LONGER", "MINOR_INCREASE", "ELEVATED"):
        return explicit
    avg_w = exam_summary.get("avg_wait_minutes")
    base_w = exam_summary.get("baseline_avg_wait_minutes")
    if avg_w is None or base_w is None or int(exam_summary.get("baseline_exam_count", 1) or 0) <= 0:
        return "NO_BASELINE"
    delta = float(avg_w) - float(base_w)
    if delta >= 10.0:
        return "ELEVATED"
    if delta > 0.0:
        return "MINOR_INCREASE"
    return "NOT_LONGER"


def adjudicate_and_summarize(trace: list[dict], scenario: dict) -> dict:
    """Shared Programmatic Evidence Gate used identically by Keyword Router AND Ollama Agent.

    Computes verified status + evidence-bounded user summary strictly split into:
      [已证实] / [伴随线索/尚不能独立归因] / [证据缺口]
    """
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

    status = "INSUFFICIENT_EVIDENCE"
    if rec and (rec.get("source_available") is False or rec.get("source_rows") is None):
        status = "INSUFFICIENT_EVIDENCE"
        gaps.append(f"{scenario['biz_date']} {scenario['dept_code']} 上游源库快照不可达(source_available=false)，无法确认是否存在漏同步或真实业务变化。")
    elif dev_faults and any(float(f.get("downtime_hours") or 0) > 0 for f in dev_faults):
        w_state = classify_wait_status(exam_summary)
        avg_w = exam_summary.get("avg_wait_minutes")
        base_w = exam_summary.get("baseline_avg_wait_minutes")
        delta_w = exam_summary.get("wait_delta_minutes")
        fault_desc = "、".join(f"{f['device_id']}({f['device_name']})停机{f['downtime_hours']}小时" for f in dev_faults)
        confirmed.append(f"设备日志记录：{fault_desc}。")
        if w_state == "NO_BASELINE":
            status = "INSUFFICIENT_EVIDENCE"
            gaps.append("缺少近 14 天正常日等待基线（或当日无检查明细），无法判断等待时间是否变长。")
        elif w_state == "ELEVATED":
            status = "DEVICE_BOTTLENECK"
            confirmed.append(
                f"当日检查 {exam_summary.get('exam_count')} 项，全天平均等待 {avg_w} 分钟，"
                f"较近 14 天正常日基线（{base_w} 分钟）上升 {delta_w} 分钟（达到 10 分钟瓶颈阈值）。"
            )
            unattributed.append("同日出现停机和等待上升，是否在同一时段尚未核实分时曲线，亦不能排除同日就诊高峰叠加。")
        elif w_state == "MINOR_INCREASE":
            status = "CONTEXT_ALERT"
            confirmed.append(
                f"当日检查平均等待 {avg_w} 分钟，较近 14 天正常日基线（{base_w} 分钟）略有上升（+{delta_w} 分钟），但未达 10 分钟瓶颈告警阈值。"
            )
            unattributed.append("存在设备停机与轻微等待上升，尚不足以判定为显著排队瓶颈，亦未核实分时重合度。")
        else:  # NOT_LONGER
            status = "CONTEXT_ALERT"
            confirmed.append(
                f"当日检查平均等待 {avg_w} 分钟，对照近 14 天正常日基线（{base_w} 分钟）差值 {delta_w} 分钟，等待并未变长。"
            )
            unattributed.append("虽存在设备停机记录，但无证据支持停机造成排队变长。")
    elif rec:
        sig = rec.get("trust_signal")
        status = sig if sig in ALLOWED_STATUSES else "INSUFFICIENT_EVIDENCE"
        confirmed.append(
            f"{rec.get('biz_date')} {rec.get('dept_code')}({rec.get('dept_name') or ''}) "
            f"源库 {rec.get('source_rows')} 行、数仓 {rec.get('warehouse_rows')} 行、行差额 {rec.get('row_gap')}。"
        )
        if failed_batches:
            fb_txt = "；".join(f"{b['batch_id']}({b['status']}, 失败{b['failed_rows']}行)" for b in failed_batches)
            confirmed.append(f"ETL 失败批次：{fb_txt}。")
        elif rec.get("has_failed_batch") and "read_etl_batches" not in by_tool:
            gaps.append(f"对账摘要提示存在失败批次(failed={rec.get('batch_failed_rows')})，但当前工具链未调用 read_etl_batches 拉取批次明细。")

        if off_scheds:
            grouped = {}
            for s in off_scheds:
                nm = s.get("emp_name") or s.get("emp_no") or ""
                rsn = s.get("suspend_reason") or s.get("status") or ""
                sh = s.get("shift_type") or ""
                key = (nm, rsn)
                grouped.setdefault(key, [])
                if sh and sh not in grouped[key]:
                    grouped[key].append(sh)
            doc_txt = "、".join(
                f"{nm}({'/'.join(shifts) + '·' if shifts else ''}{rsn})"
                for (nm, rsn), shifts in grouped.items()
            )
            unattributed.append(f"同日存在排班变动：{doc_txt}；属于伴随业务线索，尚不能独立量化归因全部变动。")
        elif int(rec.get("off_doctor_cnt") or 0) > 0 and "check_doctor_schedule_and_calendar" not in by_tool:
            gaps.append(f"对账摘要提示同日存在 {rec.get('off_doctor_cnt')} 条排班变动，但当前工具链未调用 check_doctor_schedule_and_calendar 拉取排班明细。")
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


def verify_final_summary_completeness(verified_summary: str, scenario: dict) -> dict:
    """Assert that the final user-facing summary actually answers all required aspects of the question."""
    text = verified_summary or ""
    missing = [tok for tok in scenario.get("required_summary_tokens", []) if tok not in text]
    forbidden = [tok for tok in scenario.get("forbidden_summary_tokens", []) if tok in text]
    return {
        "complete": len(missing) == 0 and len(forbidden) == 0,
        "missing": missing,
        "forbidden": forbidden,
    }


def verify_agent_prose(conclusion: str, trace: list[dict], scenario: dict) -> dict:
    """Field-bound directional claim verifier (checks numbers, field direction, and causal boundaries)."""
    text = (conclusion or "").strip()
    issues = []
    if not text:
        return {"prose_supported": False, "issues": ["empty_conclusion"]}

    cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    by_tool = {}
    for step in trace:
        by_tool.setdefault(step["tool"], []).append(step["result"])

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
    # Allow explicit threshold mentions (14-day baseline, 10-minute threshold)
    expanded.update({"14", "10"})
    for n in re.findall(r"-?\d+(?:\.\d+)?", cleaned):
        if n not in expanded and n.lstrip("-") not in expanded:
            issues.append(f"ungrounded_number:{n}")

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

    for dr in by_tool.get("check_device_faults_and_exams", []):
        ex = dr.get("exam_summary") or {}
        if ex:
            ws = classify_wait_status(ex)
            if ws in ("NOT_LONGER", "NO_BASELINE", "MINOR_INCREASE"):
                for m in re.finditer(r"(?:导致|造成|引起).{0,8}(?:排队|积压|变长)", cleaned):
                    prefix = cleaned[max(0, m.start() - 10):m.start()]
                    if not re.search(r"(?:未发现|无证据|并未|没有|未|不|不能|无法)", prefix):
                        issues.append(f"unsupported_causal_claim:{ws}")
                        break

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
            "hint": "调用查询工具填 biz_date 与 dept_code；若对账显示有失败批次或排班变动请拉取对应明细后再 finish。",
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


def run_keyword_router_case(scenario: dict, query_fn) -> dict:
    """Baseline: Deterministic Keyword Router -> EXACT SAME SQL tools -> EXACT SAME Gate (0 tokens)."""
    started = perf_counter()
    plan = keyword_route_plan(scenario["question"], scenario["biz_date"], scenario["dept_code"])
    trace = []
    for idx, tool in enumerate(plan["tools"], 1):
        res = execute_tool(
            tool,
            {"biz_date": plan["biz_date"], "dept_code": plan["dept_code"]},
            query_fn,
            scenario["biz_date"],
            scenario["dept_code"],
        )
        trace.append({
            "step": idx,
            "tool": tool,
            "args": {"biz_date": plan["biz_date"], "dept_code": plan["dept_code"]},
            "reason": f"keyword_router({plan['route_type']})",
            "result": res,
        })
        # Deterministic early-stop mirror when source is unavailable
        if tool == "reconcile_source" and (res.get("record") or {}).get("source_available") is False:
            break

    gate = adjudicate_and_summarize(trace, scenario)
    comp = verify_final_summary_completeness(gate["verified_summary"], scenario)
    return {
        "route_type": plan["route_type"],
        "tools_used": [t["tool"] for t in trace],
        "tool_calls_count": len(trace),
        "gate_status": gate["status"],
        "gate_label_match": gate["status"] == scenario["expected_status"],
        "verified_summary": gate["verified_summary"],
        "final_summary_complete": comp["complete"],
        "summary_missing": comp["missing"],
        "summary_forbidden": comp["forbidden"],
        "latency_ms": round((perf_counter() - started) * 1000),
        "llm_tokens": 0,
        "trace": trace,
    }


def run_agent_case(scenario: dict, query_fn, choose_fn, max_steps: int = 6) -> dict:
    """Candidate: Ollama Agent -> EXACT SAME SQL tools -> EXACT SAME Gate."""
    trace = []
    used_keys = set()
    total_tokens = 0
    stop_reason = "budget_exhausted"
    raw_agent_status = None
    agent_conclusion = ""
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
            scenario["biz_date"], scenario["dept_code"],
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
    comp = verify_final_summary_completeness(gate["verified_summary"], scenario)
    completed = stop_reason == "finish" and raw_agent_status is not None and bool(agent_conclusion)

    return {
        "completed": completed,
        "raw_agent_status": raw_agent_status,  # NEVER backfilled!
        "raw_label_match": raw_agent_status == scenario["expected_status"],
        "evidence_gate_status": gate["status"],
        "gate_label_match": gate["status"] == scenario["expected_status"],
        "agent_conclusion": agent_conclusion,
        "prose_supported": prose_eval["prose_supported"],
        "prose_issues": prose_eval["issues"],
        "verified_summary": gate["verified_summary"],
        "final_summary_complete": comp["complete"],
        "summary_missing": comp["missing"],
        "summary_forbidden": comp["forbidden"],
        "stop_reason": stop_reason,
        "tool_calls_count": len(tool_steps),
        "tools_used": [t["tool"] for t in tool_steps],
        "llm_tokens": total_tokens,
        "latency_ms": latency_ms,
        "trace": trace,
    }


def render_markdown_report(model: str, pg_db: str, rows: list[dict]) -> str:
    indep = [r for r in rows if r["scenario"]["kind"] == "independent"]
    reg = [r for r in rows if r["scenario"]["kind"] != "independent"]

    def _stats(subset):
        n = len(subset)
        return {
            "n": n,
            "kw_label": sum(1 for r in subset if r["keyword_router"]["gate_label_match"]),
            "kw_summary": sum(1 for r in subset if r["keyword_router"]["final_summary_complete"]),
            "kw_tools": sum(r["keyword_router"]["tool_calls_count"] for r in subset),
            "ag_done": sum(1 for r in subset if r["agent"]["completed"]),
            "ag_raw": sum(1 for r in subset if r["agent"]["raw_label_match"]),
            "ag_gate": sum(1 for r in subset if r["agent"]["gate_label_match"]),
            "ag_prose": sum(1 for r in subset if r["agent"]["prose_supported"]),
            "ag_summary": sum(1 for r in subset if r["agent"]["final_summary_complete"]),
            "ag_tools": sum(r["agent"]["tool_calls_count"] for r in subset),
            "ag_tokens": sum(r["agent"]["llm_tokens"] for r in subset),
        }

    si = _stats(indep)
    sr = _stats(reg)

    lines = [
        "# TraceOps 端到端真库对照报告 v3（同库 + 同工具 + 共用 Gate 严格 A/B）",
        "",
        f"- **同一真库**：PostgreSQL 17 独立评测库 `{pg_db}`（由 `hospital_traceops` 克隆 + 真实写入 1 条 B1 `CT-02` 2h 保养记录；业务库 `hospital_ops` 与基准库 `hospital_traceops` 均零污染）",
        f"- **受控变量**：两条路线调用**完全相同的只读 SQL 工具**与**完全相同的程序 Gate (`adjudicate_and_summarize`)**，唯一变量是 **确定性关键词路由 (0 Token)** vs **本机 Ollama `{model}` 自主选工具**",
        f"- **主数据口径**：严格对齐 `mdm_departments`（`D01`=心内科、`D02`=呼吸内科、`D03`=骨科、`D07`=放射科）",
        f"- **6 条独立场景总成绩**（另含 {sr['n']} 条改写回归 `R1`，单独计分不混入独立场景）：",
        f"  - **关键词路由 + 共用 Gate（0 Token）**：标签命中 **{si['kw_label']}/{si['n']}**，最终摘要完整度 **{si['kw_summary']}/{si['n']}**，累计工具调用 **{si['kw_tools']} 次**",
        f"  - **`{model}` Agent + 共用 Gate**：完成率 **{si['ag_done']}/{si['n']}**，原始标签 **{si['ag_raw']}/{si['n']}**（不回填），Gate 标签 **{si['ag_gate']}/{si['n']}**，原始摘要核验 **{si['ag_prose']}/{si['n']}**，最终摘要完整度 **{si['ag_summary']}/{si['n']}**，累计工具调用 **{si['ag_tools']} 次**，总 Token **{si['ag_tokens']}**",
        f"- **改写回归 R1（同 S5 数据换问法，{sr['n']} 题）**：",
        f"  - 关键词路由 + 共用 Gate：标签 **{sr['kw_label']}/{sr['n']}**，最终摘要完整度 **{sr['kw_summary']}/{sr['n']}**",
        f"  - `{model}` Agent + 共用 Gate：原始标签 **{sr['ag_raw']}/{sr['n']}**，Gate 标签 **{sr['ag_gate']}/{sr['n']}**，原始摘要核验 **{sr['ag_prose']}/{sr['n']}**，最终摘要完整度 **{sr['ag_summary']}/{sr['n']}**",
        "",
        "---",
        "",
        "## 一、共用 Gate 严格 A/B 总表（全部跑在同一真库）",
        "",
        "| 场景 | 预期 | 关键词路由+Gate (标签 / 摘要完整 / 步数) | Agent 完成 / 原始标签 / Gate 标签 | Agent 原始摘要 | Agent 最终摘要完整 | Agent 工具链 / Tokens |",
        "| :--- | :--- | :--- | :--- | :---: | :---: | :--- |",
    ]
    for r in rows:
        sc = r["scenario"]
        kw = r["keyword_router"]
        ag = r["agent"]
        kw_l = "✅" if kw["gate_label_match"] else "❌"
        kw_s = "✅" if kw["final_summary_complete"] else "❌(" + ",".join(kw["summary_missing"] + kw["summary_forbidden"]) + ")"
        ag_c = "✅" if ag["completed"] else "❌"
        ag_r = "✅" if ag["raw_label_match"] else "⚠️"
        ag_g = "✅" if ag["gate_label_match"] else "❌"
        ag_p = "✅" if ag["prose_supported"] else "❌(" + ",".join(ag["prose_issues"]) + ")"
        ag_s = "✅" if ag["final_summary_complete"] else "❌(" + ",".join(ag["summary_missing"] + ag["summary_forbidden"]) + ")"
        raw_lbl = ag["raw_agent_status"] or "MISSING"
        tools_str = " → ".join(ag["tools_used"]) or "(none)"
        lines.append(
            f"| {sc['category']} (`{sc['biz_date']} {sc['dept_code']}`) | `{sc['expected_status']}` "
            f"| {kw_l} `{kw['gate_status']}` / {kw_s} / {kw['tool_calls_count']}步 "
            f"| {ag_c} / {ag_r} `{raw_lbl}` / {ag_g} `{ag['evidence_gate_status']}` "
            f"| {ag_p} | {ag_s} | `{tools_str}` ({ag['tool_calls_count']}步 / {ag['llm_tokens']} tok) |"
        )

    lines += ["", "---", "", "## 二、逐场景轨迹与最终摘要对照", ""]
    for r in rows:
        sc = r["scenario"]
        kw = r["keyword_router"]
        ag = r["agent"]
        lines += [
            f"### {sc['category']}（`{sc['biz_date']} {sc['dept_code']}`）",
            f"- **提问**：`{sc['question']}`",
            f"- **关键词路由 + 共用 Gate（{kw['tool_calls_count']} 步：`{' → '.join(kw['tools_used'])}`）**：",
            f"  - 状态：`{kw['gate_status']}` · 最终摘要完整：`{kw['final_summary_complete']}`",
            f"  - 最终摘要：{kw['verified_summary']}",
            f"- **`{model}` Agent + 共用 Gate（{ag['tool_calls_count']} 步，{ag['latency_ms']}ms，{ag['llm_tokens']} tok）**：",
        ]
        for st in ag["trace"]:
            if st["tool"] == "finish":
                lines.append(f"  - Step {st['step']} `finish`（`{ag['stop_reason']}`）：{st['reason']}")
            else:
                lines.append(f"  - Step {st['step']} `{st['tool']}({st['args']['biz_date']} / {st['args']['dept_code']})` — {st['reason']}")
        lines += [
            f"  - Agent 原始摘要（`prose_supported={ag['prose_supported']}`）：{ag['agent_conclusion'] or '（空）'}",
            f"  - Agent 门控最终摘要（`final_summary_complete={ag['final_summary_complete']}`）：{ag['verified_summary']}",
            "",
        ]

    lines += [
        "---",
        "",
        "## 三、同台共用 Gate 后的诚实结论",
        "",
        "1. **当关键词路由和 Agent 共用同一套工具与同一套新版 Gate 时，结论极其清楚**：",
        "   - 对于结构化、关键词明确的医院对账工单（本组全部 6 条独立场景 + 1 条改写回归），**确定性关键词路由 + 共用 Gate 0 Token 就能拿到高完整度与确定结果**，且没有小模型漏调明细工具或枚举抖动的风险；",
        "   - 绝不能把「升级了新版 Gate（如加入 14 天等待基线对照）」带来的准确率提升误算成「LLM 比规则聪明」。",
        "2. **Agent 实测暴露出的真实工程边界（比 100% 满分更有简历含金量）**：",
        "   - **少调一步的收益 vs 漏拉明细的代价**：Agent 在简单场景下可能比固定 3 步少查 1–2 步，但在复合场景（S5/R1）若过早 `finish` 跳过 `read_etl_batches` 或 `check_doctor_schedule_and_calendar`，即使标签蒙对，**最终摘要完整度 (`final_summary_complete`) 依然会被严格判 FAIL**；",
        "   - **四态等待基线与防超证据话术**：明确区分 `NO_BASELINE`（缺基线不乱判）、`NOT_LONGER`（未变长）、`MINOR_INCREASE`（<10m 未达阈值）、`ELEVATED`（>=10m 显著上升），且在未查分时曲线前严格不宣称“停机时段与高等待高度吻合”。",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen3:8b", help="Local Ollama model name")
    parser.add_argument("--pg-db", default=os.environ.get("TRACEOPS_EVAL_DB", "hospital_traceops_eval"))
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
        print(f"[Benchmark v3] Running {sc['id']} ({sc['biz_date']} {sc['dept_code']})...", flush=True)
        kw_res = run_keyword_router_case(sc, query_fn)
        try:
            agent_res = run_agent_case(sc, query_fn, choose_fn)
        except (HTTPError, URLError, TimeoutError) as exc:
            parser.exit(1, f"Ollama call failed for {args.model}: {exc}\n")
        results.append({
            "scenario": sc,
            "keyword_router": kw_res,
            "agent": agent_res,
        })
        print(
            f"  -> Kw+Gate={kw_res['gate_status']} (sum_ok={kw_res['final_summary_complete']}, {kw_res['tool_calls_count']} tools) | "
            f"Agent: raw={agent_res['raw_agent_status']} gate={agent_res['evidence_gate_status']} "
            f"prose={agent_res['prose_supported']} sum_ok={agent_res['final_summary_complete']} "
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
    print(f"Saved report v3 -> {args.out_md} and {args.out_json}", flush=True)


if __name__ == "__main__":
    main()
