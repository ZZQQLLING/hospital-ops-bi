"""Unit tests for the reproducible TraceOps Rule-vs-Agent benchmark script."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import traceops_agent_demo as demo


class TraceOpsAgentDemoTests(unittest.TestCase):
    def test_make_pg_runner_refuses_business_database(self):
        with self.assertRaises(ValueError):
            demo.make_pg_runner("hospital_ops")
        runner = demo.make_pg_runner("hospital_traceops")
        with self.assertRaises(ValueError):
            runner("SELECT 1;", db_name="hospital_ops")

    def test_execute_tool_rejects_unknown_tool_and_validates_inputs(self):
        captured = []

        def fake_query(sql):
            captured.append(sql)
            return {}

        with self.assertRaises(ValueError):
            demo.execute_tool("drop_all_tables", {}, fake_query, "2026-11-18", "D01")

        # Malicious date/dept fall back safely to scenario defaults
        demo.execute_tool(
            "reconcile_source",
            {"biz_date": "2026-11-18'; DROP TABLE x;--", "dept_code": "D01 OR 1=1"},
            fake_query,
            "2026-11-18",
            "D01",
        )
        self.assertEqual(len(captured), 1)
        self.assertIn("DATE '2026-11-18'", captured[0])
        self.assertIn("dept_code = 'D01'", captured[0])
        self.assertNotIn("DROP", captured[0])

    def test_numeric_grounding_verifier_detects_hallucinated_numbers(self):
        trace = [
            {
                "tool": "reconcile_source",
                "result": {"record": {"source_rows": 77, "warehouse_rows": 12, "row_gap": 65, "amount_gap": 28796.43}},
            }
        ]
        ok = demo.verify_numeric_grounding("2026-11-18 上游 77、数仓 12、差额 65（金额差 28,796.43）。", trace, "2026-11-18")
        self.assertTrue(ok["grounded"])
        self.assertEqual(ok["ungrounded_numbers"], [])

        bad = demo.verify_numeric_grounding("上游 77、数仓 12、漏同步 999 条。", trace, "2026-11-18")
        self.assertFalse(bad["grounded"])
        self.assertEqual(bad["ungrounded_numbers"], ["999"])

    def test_evidence_gate_enforces_insufficient_evidence_and_device_bottleneck(self):
        self.assertEqual(
            demo.adjudicate_from_trace(
                [{"tool": "reconcile_source", "result": {"record": {"source_available": False, "source_rows": None}}}],
                "12月7日能信吗",
            ),
            "INSUFFICIENT_EVIDENCE",
        )
        self.assertEqual(
            demo.adjudicate_from_trace(
                [{"tool": "check_device_faults_and_exams", "result": {"device_faults": [{"downtime_hours": 5.0}]}}],
                "放射科排队慢",
            ),
            "DEVICE_BOTTLENECK",
        )

    def test_run_agent_case_loop_stops_on_finish_and_renders_report(self):
        scenario = demo.BENCHMARK_SCENARIOS[0]
        seq = iter([
            ({"tool": "reconcile_source", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "先核对源库与数仓行数"}, 120),
            ({"tool": "read_etl_batches", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "核实ETL批次失败日志"}, 130),
            ({"tool": "finish", "status": "PIPELINE_GAP", "reason": "证据充分", "conclusion": "上游77条，数仓12条，漏同步65条。"}, 90),
        ])

        def fake_query(sql):
            if "ads_daily_trust_signals" in sql:
                return {"biz_date": "2026-11-18", "dept_code": "D01", "source_available": True, "source_rows": 77, "warehouse_rows": 12, "row_gap": 65, "trust_signal": "PIPELINE_GAP"}
            return [{"batch_id": "B01", "failed_rows": 65, "status": "PARTIAL_FAIL"}]

        ag = demo.run_agent_case(scenario, fake_query, lambda *a: next(seq))
        self.assertEqual(ag["agent_status"], "PIPELINE_GAP")
        self.assertEqual(ag["evidence_gate_status"], "PIPELINE_GAP")
        self.assertEqual(ag["tool_calls_count"], 2)
        self.assertEqual(ag["llm_tokens"], 340)
        self.assertTrue(ag["numeric_grounding"]["grounded"])

        md = demo.render_markdown_report(
            "qwen3:8b",
            "hospital_traceops",
            [{"scenario": scenario, "rule": {"status": "PIPELINE_GAP", "conclusion": "ok", "latency_ms": 20}, "agent": ag}],
        )
        self.assertIn("什么时候该用 Agent，什么时候不该用", md)
        self.assertIn("PIPELINE_GAP", md)


if __name__ == "__main__":
    unittest.main()
