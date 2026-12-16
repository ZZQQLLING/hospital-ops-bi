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

        # Unfinished agent -> raw_agent_status MUST remain None (never backfilled!)
        seq = iter([
            ({"tool": "reconcile_source", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "check"}, 100),
            ({"tool": "reconcile_source", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "dup"}, 100),
        ])
        ag = demo.run_agent_case(s1, lambda sql: {"biz_date": "2026-11-18", "dept_code": "D01", "source_available": True, "source_rows": 77, "warehouse_rows": 12, "row_gap": 65, "trust_signal": "PIPELINE_GAP"}, lambda *a: next(seq))
        self.assertFalse(ag["completed"])
        self.assertIsNone(ag["raw_agent_status"])
        self.assertFalse(ag["raw_label_match"])


if __name__ == "__main__":
    unittest.main()
