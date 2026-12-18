"""Unit tests for v3 TraceOps Shared-Gate A/B benchmark, 4-state wait baseline, and full-answer checks."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import traceops_agent_demo as demo


class TraceOpsAgentDemoV3Tests(unittest.TestCase):
    def test_make_pg_runner_refuses_business_database(self):
        with self.assertRaises(ValueError):
            demo.make_pg_runner("hospital_ops")
        runner = demo.make_pg_runner("hospital_traceops_eval")
        with self.assertRaises(ValueError):
            runner("SELECT 1;", db_name="hospital_ops")
        with self.assertRaises(ValueError):
            demo.make_pg_runner("hospital_traceops_eval", pg_http="http://10.0.0.5:15432/query")
        http_runner = demo.make_pg_runner("hospital_traceops_eval", pg_http="http://127.0.0.1:15432/query")
        with self.assertRaises(ValueError):
            http_runner("SELECT 1;", db_name="hospital_ops")

    def test_master_data_departments_aligned_with_mdm(self):
        # D02 MUST be 呼吸内科 and D03 MUST be 骨科 (aligned with sql/03_mdm_tables.sql)
        p_resp = demo.keyword_route_plan("2026-12-03 呼吸内科门诊量少了", "2026-01-01", "ALL")
        self.assertEqual(p_resp["dept_code"], "D02")
        p_ortho = demo.keyword_route_plan("2026-12-05 骨科门诊量异常", "2026-01-01", "ALL")
        self.assertEqual(p_ortho["dept_code"], "D03")
        p_rad = demo.keyword_route_plan("2026-11-28 放射科排队慢检查积压", "2026-01-01", "ALL")
        self.assertEqual(p_rad["dept_code"], "D07")
        self.assertEqual(p_rad["tools"], ["check_device_faults_and_exams"])

    def test_four_state_wait_baseline_and_no_overclaiming_wording(self):
        s4 = [s for s in demo.BENCHMARK_SCENARIOS if s["id"] == "S4_device_backlog"][0]
        base_fault = [{"device_id": "CT-01", "device_name": "CT", "downtime_hours": 5.0}]

        # 1. NO_BASELINE (NULL baseline -> INSUFFICIENT_EVIDENCE, never claims "未变长"!)
        g_no = demo.adjudicate_and_summarize(
            [{"tool": "check_device_faults_and_exams", "result": {
                "device_faults": base_fault,
                "exam_summary": {"exam_count": 10, "avg_wait_minutes": 40.0, "baseline_exam_count": 0, "baseline_avg_wait_minutes": None, "wait_delta_minutes": None, "wait_status": "NO_BASELINE"},
            }}],
            s4,
        )
        self.assertEqual(g_no["status"], "INSUFFICIENT_EVIDENCE")
        self.assertIn("缺少近 14 天正常日等待基线", g_no["verified_summary"])
        self.assertNotIn("未变长", g_no["verified_summary"])

        # 2. NOT_LONGER (delta <= 0 -> CONTEXT_ALERT)
        g_nl = demo.adjudicate_and_summarize(
            [{"tool": "check_device_faults_and_exams", "result": {
                "device_faults": base_fault,
                "exam_summary": {"exam_count": 91, "avg_wait_minutes": 32.1, "baseline_exam_count": 500, "baseline_avg_wait_minutes": 33.1, "wait_delta_minutes": -1.0, "wait_status": "NOT_LONGER"},
            }}],
            s4,
        )
        self.assertEqual(g_nl["status"], "CONTEXT_ALERT")
        self.assertIn("等待并未变长", g_nl["verified_summary"])

        # 3. MINOR_INCREASE (0 < delta < 10 -> CONTEXT_ALERT, distinct from NOT_LONGER!)
        g_mi = demo.adjudicate_and_summarize(
            [{"tool": "check_device_faults_and_exams", "result": {
                "device_faults": base_fault,
                "exam_summary": {"exam_count": 50, "avg_wait_minutes": 38.0, "baseline_exam_count": 500, "baseline_avg_wait_minutes": 33.0, "wait_delta_minutes": 5.0, "wait_status": "MINOR_INCREASE"},
            }}],
            s4,
        )
        self.assertEqual(g_mi["status"], "CONTEXT_ALERT")
        self.assertIn("略有上升", g_mi["verified_summary"])
        self.assertIn("未达 10 分钟", g_mi["verified_summary"])

        # 4. ELEVATED (delta >= 10 -> DEVICE_BOTTLENECK, without "高度吻合" overclaim!)
        g_el = demo.adjudicate_and_summarize(
            [{"tool": "check_device_faults_and_exams", "result": {
                "device_faults": base_fault,
                "exam_summary": {"exam_count": 19, "avg_wait_minutes": 110.5, "baseline_exam_count": 500, "baseline_avg_wait_minutes": 33.1, "wait_delta_minutes": 77.4, "wait_status": "ELEVATED"},
            }}],
            s4,
        )
        self.assertEqual(g_el["status"], "DEVICE_BOTTLENECK")
        self.assertIn("尚未核实分时曲线", g_el["verified_summary"])
        self.assertNotIn("高度吻合", g_el["verified_summary"])
        self.assertTrue(demo.verify_final_summary_completeness(g_el["verified_summary"], s4)["complete"])

    def test_compound_summary_completeness_fails_if_agent_skips_detail_tools(self):
        r1 = [s for s in demo.BENCHMARK_SCENARIOS if s["id"] == "R1_paraphrase_compound_split"][0]
        rec = {
            "biz_date": "2026-12-03", "dept_code": "D02", "dept_name": "呼吸内科",
            "source_available": True, "source_rows": 35, "warehouse_rows": 24, "row_gap": 11,
            "has_failed_batch": True, "batch_failed_rows": 11, "off_doctor_cnt": 1, "trust_signal": "PIPELINE_GAP",
        }
        # Only called reconcile_source -> label is right, but final_summary_complete MUST FAIL!
        gate_partial = demo.adjudicate_and_summarize([{"tool": "reconcile_source", "result": {"record": rec}}], r1)
        self.assertEqual(gate_partial["status"], "PIPELINE_GAP")
        comp_partial = demo.verify_final_summary_completeness(gate_partial["verified_summary"], r1)
        self.assertFalse(comp_partial["complete"])
        self.assertIn("ETL 失败批次", comp_partial["missing"])
        self.assertIn("【伴随线索/尚不能独立归因】", comp_partial["missing"])
        self.assertIn("同日存在排班变动：", comp_partial["missing"])

        # Called all 3 tools -> BOTH label and final_summary_complete PASS!
        gate_full = demo.adjudicate_and_summarize([
            {"tool": "reconcile_source", "result": {"record": rec}},
            {"tool": "read_etl_batches", "result": {"batches": [{"batch_id": "ETL_1203_D02", "status": "PARTIAL_FAIL", "failed_rows": 11}]}},
            {"tool": "check_doctor_schedule_and_calendar", "result": {"off_schedules": [{"emp_name": "陈志强", "status": "LEAVE", "suspend_reason": "年假"}]}},
        ], r1)
        comp_full = demo.verify_final_summary_completeness(gate_full["verified_summary"], r1)
        self.assertTrue(comp_full["complete"], comp_full)

    def test_field_bound_verifier_and_no_raw_backfill(self):
        s1 = demo.BENCHMARK_SCENARIOS[0]
        trace = [{"tool": "reconcile_source", "result": {"record": {"source_rows": 77, "warehouse_rows": 12, "row_gap": 65}}}]
        self.assertFalse(demo.verify_agent_prose("", trace, s1)["prose_supported"])
        self.assertFalse(demo.verify_agent_prose("上游 12、数仓 77、差额 65。", trace, s1)["prose_supported"])
        self.assertTrue(demo.verify_agent_prose("2026-11-18 D01 上游 77、数仓 12、漏同步 65。", trace, s1)["prose_supported"])
        # Must NOT misread "数据漏入仓：2026-11-18" as warehouse_rows=202
        self.assertTrue(
            demo.verify_agent_prose("【已证实】数据漏入仓：2026-11-18 心内科源库 77 条，数仓仅入库 12 条，差额 65 条。", trace, s1)["prose_supported"]
        )

        # Must catch "4 位医生" when 2 distinct doctors have 4 AM/PM shifts, while allowing "4 个班次"
        s2 = demo.BENCHMARK_SCENARIOS[1]
        s2_trace = [
            {"tool": "reconcile_source", "result": {"record": {"source_rows": 49, "warehouse_rows": 49, "row_gap": 0, "off_doctor_cnt": 2}}},
            {"tool": "check_doctor_schedule_and_calendar", "result": {"off_schedules": [
                {"emp_no": "EMP1001", "emp_name": "张明远", "shift_type": "AM"},
                {"emp_no": "EMP1001", "emp_name": "张明远", "shift_type": "PM"},
                {"emp_no": "EMP1002", "emp_name": "李静怡", "shift_type": "AM"},
                {"emp_no": "EMP1002", "emp_name": "李静怡", "shift_type": "PM"},
            ]}},
        ]
        bad_doc = demo.verify_agent_prose("2026-11-24 D01 有 4 位医生因学术会议停诊。", s2_trace, s2)
        self.assertFalse(bad_doc["prose_supported"])
        self.assertIn("field_mismatch:off_doctor_cnt(cited=4,actual=2)", bad_doc["issues"])
        good_shift = demo.verify_agent_prose("2026-11-24 D01 张明远与李静怡上下午均停诊，共计影响 4 个班次。", s2_trace, s2)
        self.assertTrue(good_shift["prose_supported"], good_shift)

        # Unfinished agent -> raw_agent_status MUST remain None (never backfilled!)
        seq = iter([
            ({"tool": "reconcile_source", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "check"}, 100),
            ({"tool": "reconcile_source", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "dup"}, 100),
        ])
        ag = demo.run_agent_case(s1, lambda sql: {"biz_date": "2026-11-18", "dept_code": "D01", "source_available": True, "source_rows": 77, "warehouse_rows": 12, "row_gap": 65, "trust_signal": "PIPELINE_GAP"}, lambda *a: next(seq))
        self.assertFalse(ag["completed"])
        self.assertIsNone(ag["raw_agent_status"])
        self.assertFalse(ag["raw_label_match"])

    def test_multi_model_report_renders_side_by_side_summary(self):
        sc_ind = demo.BENCHMARK_SCENARIOS[0]
        sc_reg = [s for s in demo.BENCHMARK_SCENARIOS if s["kind"] == "paraphrase_regression"][0]
        sc_open = [s for s in demo.BENCHMARK_SCENARIOS if s["kind"] == "open_multihop"][0]
        kw = {
            "route_type": "outpatient_route",
            "tools_used": ["reconcile_source", "read_etl_batches"],
            "tool_calls_count": 2,
            "gate_status": "PIPELINE_GAP",
            "gate_label_match": True,
            "verified_summary": "【已证实】ok",
            "final_summary_complete": True,
            "summary_missing": [],
            "summary_forbidden": [],
            "latency_ms": 12,
            "llm_tokens": 0,
            "trace": [],
        }

        def _ag(complete, prose_ok, tok):
            return {
                "completed": True,
                "raw_agent_status": "PIPELINE_GAP",
                "raw_label_match": True,
                "evidence_gate_status": "PIPELINE_GAP",
                "gate_label_match": True,
                "agent_conclusion": "ok",
                "prose_supported": prose_ok,
                "prose_issues": [] if prose_ok else ["ungrounded_number:4"],
                "verified_summary": "【已证实】ok",
                "final_summary_complete": complete,
                "summary_missing": [] if complete else ["同日存在排班变动："],
                "summary_forbidden": [],
                "stop_reason": "finish",
                "tool_calls_count": 2,
                "tools_used": ["reconcile_source", "read_etl_batches"],
                "llm_tokens": tok,
                "latency_ms": 1500,
                "trace": [],
            }

        rows = [
            {
                "scenario": sc_ind,
                "keyword_router": kw,
                "agents": {"qwen3:8b": _ag(True, False, 4000), "qwen3.5:9b-q4_K_M": _ag(True, True, 4200)},
                "agent": _ag(True, True, 4200),
            },
            {
                "scenario": sc_reg,
                "keyword_router": kw,
                "agents": {"qwen3:8b": _ag(False, True, 4500), "qwen3.5:9b-q4_K_M": _ag(True, True, 4800)},
                "agent": _ag(True, True, 4800),
            },
            {
                "scenario": sc_open,
                "keyword_router": {**kw, "gate_status": "INSUFFICIENT_EVIDENCE", "gate_label_match": False, "final_summary_complete": False},
                "agents": {"qwen3:8b": _ag(True, True, 5200), "qwen3.5:9b-q4_K_M": _ag(True, True, 5400)},
                "agent": _ag(True, True, 5400),
            },
        ]
        md = demo.render_markdown_report(["qwen3:8b", "qwen3.5:9b-q4_K_M"], "hospital_traceops_eval", rows)
        self.assertIn("`qwen3:8b` + 共用 Gate", md)
        self.assertIn("`qwen3.5:9b-q4_K_M` + 共用 Gate", md)
        self.assertIn("本地模型代际对照（`qwen3:8b` vs `qwen3.5:9b-q4_K_M`）", md)
        self.assertIn("开放式多跳排查", md)
        # Single-model string call stays backwards-compatible
        md_single = demo.render_markdown_report("qwen3.5:9b-q4_K_M", "hospital_traceops_eval", rows)
        self.assertIn("`qwen3.5:9b-q4_K_M` + 共用 Gate", md_single)

    def test_open_multihop_no_secret_fallback_and_gate_rules(self):
        open_cases = [s for s in demo.BENCHMARK_SCENARIOS if s["kind"] == "open_multihop"]
        self.assertEqual(len(open_cases), 3)

        # Keyword router on open date-range query only scans overview and gets INSUFFICIENT_EVIDENCE
        o1 = [s for s in open_cases if s["id"] == "O1_open_refund_inflation"][0]
        plan = demo.keyword_route_plan(o1["question"], "", "ALL")
        self.assertEqual(plan["route_type"], "range_scan_only")
        self.assertEqual(plan["tools"], ["scan_period_alerts"])
        self.assertEqual(plan["start_date"], "2026-12-01")
        self.assertEqual(plan["end_date"], "2026-12-06")

        gate_scan_only = demo.adjudicate_and_summarize(
            [{"tool": "scan_period_alerts", "result": {"alerts": [{"biz_date": "2026-12-05", "dept_code": "D03"}]}}],
            o1,
        )
        self.assertEqual(gate_scan_only["status"], "INSUFFICIENT_EVIDENCE")
        self.assertFalse(demo.verify_final_summary_completeness(gate_scan_only["verified_summary"], o1)["complete"])

        # After drilling down into reconcile_source(2026-12-05, D03), Gate passes METRIC_INFLATION completely
        gate_o1_full = demo.adjudicate_and_summarize(
            [
                {"tool": "scan_period_alerts", "result": {"alerts": []}},
                {"tool": "reconcile_source", "result": {"record": {
                    "biz_date": "2026-12-05", "dept_code": "D03", "dept_name": "骨科",
                    "source_available": True, "source_rows": 32, "warehouse_rows": 41,
                    "warehouse_refund_rows": 9, "row_gap": -9, "trust_signal": "METRIC_INFLATION",
                }}},
            ],
            o1,
        )
        self.assertEqual(gate_o1_full["status"], "METRIC_INFLATION")
        self.assertTrue(demo.verify_final_summary_completeness(gate_o1_full["verified_summary"], o1)["complete"])

        # O2 MAPPING_ORPHAN with check_orphan_mappings passes completely
        o2 = [s for s in open_cases if s["id"] == "O2_open_mapping_orphan"][0]
        gate_o2 = demo.adjudicate_and_summarize(
            [
                {"tool": "scan_period_alerts", "result": {"alerts": []}},
                {"tool": "reconcile_source", "result": {"record": {
                    "biz_date": "2026-12-01", "dept_code": "D06", "dept_name": "神经内科",
                    "source_available": True, "source_rows": 48, "warehouse_rows": 35,
                    "row_gap": 13, "has_failed_batch": True, "batch_failed_rows": 13,
                    "trust_signal": "MAPPING_ORPHAN",
                }}},
                {"tool": "check_orphan_mappings", "result": {
                    "orphan_rows": 0,
                    "mapping_failed_batches": [{"batch_id": "SYN-20261201-ods_mz_jsmxb-D06", "failed_rows": 13, "error_msg": "MDM_MAPPING_MISSING"}],
                }},
            ],
            o2,
        )
        self.assertEqual(gate_o2["status"], "MAPPING_ORPHAN")
        self.assertTrue(demo.verify_final_summary_completeness(gate_o2["verified_summary"], o2)["complete"])

        # run_agent_case MUST NOT pass secret target biz_date/dept_code as defaults on open_multihop
        seen_defaults = []

        def fake_choose(question, trace, used, d_date, d_dept):
            seen_defaults.append((d_date, d_dept))
            return {"tool": "finish", "status": "INSUFFICIENT_EVIDENCE", "reason": "stop", "conclusion": "stop"}, 10

        demo.run_agent_case(o1, lambda sql: {}, fake_choose)
        self.assertEqual(seen_defaults, [("", "ALL")])

        # Multi-day device contrast: checking 11-28 (ELEVATED) then 11-30 (NOT_LONGER) must select 11-28 ELEVATED!
        o3 = [s for s in open_cases if s["id"] == "O3_open_colloquial_device"][0]
        multi_dev_trace = [
            {"tool": "check_device_faults_and_exams", "result": {
                "biz_date": "2026-11-28", "dept_code": "D07",
                "device_faults": [{"device_id": "CT-01", "device_name": "CT", "downtime_hours": 5.0}],
                "exam_summary": {"exam_count": 19, "avg_wait_minutes": 110.5, "baseline_exam_count": 500, "baseline_avg_wait_minutes": 33.1, "wait_delta_minutes": 77.4, "wait_status": "ELEVATED"},
            }},
            {"tool": "check_device_faults_and_exams", "result": {
                "biz_date": "2026-11-30", "dept_code": "D07",
                "device_faults": [{"device_id": "CT-02", "device_name": "备用螺旋CT", "downtime_hours": 2.0}],
                "exam_summary": {"exam_count": 91, "avg_wait_minutes": 32.1, "baseline_exam_count": 500, "baseline_avg_wait_minutes": 33.2, "wait_delta_minutes": -1.1, "wait_status": "NOT_LONGER"},
            }},
        ]
        gate_o3 = demo.adjudicate_and_summarize(multi_dev_trace, o3)
        self.assertEqual(gate_o3["status"], "DEVICE_BOTTLENECK")
        self.assertTrue(demo.verify_final_summary_completeness(gate_o3["verified_summary"], o3)["complete"], gate_o3)
        prose_o3 = demo.verify_agent_prose("2026-11-28 CT-01 停机 5 小时导致排队变长至 110.5 分钟；2026-11-30 CT-02 保养 2 小时等待未变长。", multi_dev_trace, o3)
        self.assertTrue(prose_o3["prose_supported"], prose_o3)

        # scan_period_alerts + check_orphan_mappings + read_etl_batches (without redundant reconcile_source) adjudicates MAPPING_ORPHAN
        gate_o2_scan = demo.adjudicate_and_summarize(
            [
                {"tool": "scan_period_alerts", "result": {"alerts": [{
                    "biz_date": "2026-12-01", "dept_code": "D06", "dept_name": "神经内科",
                    "source_available": True, "source_rows": 48, "warehouse_rows": 35, "row_gap": 13, "trust_signal": "MAPPING_ORPHAN",
                }]}},
                {"tool": "check_orphan_mappings", "result": {
                    "biz_date": "2026-12-01", "orphan_rows": 0,
                    "mapping_failed_batches": [{"batch_id": "SYN-20261201-ods_mz_jsmxb-D06", "failed_rows": 13, "error_msg": "MDM_MAPPING_MISSING"}],
                }},
                {"tool": "read_etl_batches", "result": {
                    "biz_date": "2026-12-01", "dept_code": "D06",
                    "batches": [{"batch_id": "SYN-20261201-ods_mz_jsmxb-D06", "status": "PARTIAL_FAIL", "failed_rows": 13, "error_msg": "MDM_MAPPING_MISSING: D06 缺少有效科室映射"}],
                }},
            ],
            o2,
        )
        self.assertEqual(gate_o2_scan["status"], "MAPPING_ORPHAN")
        self.assertTrue(demo.verify_final_summary_completeness(gate_o2_scan["verified_summary"], o2)["complete"], gate_o2_scan)


if __name__ == "__main__":
    unittest.main()
