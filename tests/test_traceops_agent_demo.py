"""Unit tests for the v2 TraceOps 3-way benchmark, field-bound verifier, and strict scorecard."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import traceops_agent_demo as demo


class TraceOpsAgentDemoV2Tests(unittest.TestCase):
    def test_make_pg_runner_refuses_business_database(self):
        with self.assertRaises(ValueError):
            demo.make_pg_runner("hospital_ops")
        runner = demo.make_pg_runner("hospital_traceops")
        with self.assertRaises(ValueError):
            runner("SELECT 1;", db_name="hospital_ops")

    def test_keyword_router_routes_radiology_question_fairly_to_ct_exams(self):
        routed = demo.keyword_route_question(
            "2026-11-28 放射科(D07)这边排队特别慢、检查积压，帮我查查到底出什么事了？",
            "2026-01-01",
            "ALL",
        )
        self.assertEqual(routed, {"biz_date": "2026-11-28", "dept_code": "D07", "metric_name": "ct_exams"})

        mz = demo.keyword_route_question(
            "2026-11-18 心内科(D01)门诊量明显掉下去了",
            "2026-01-01",
            "ALL",
        )
        self.assertEqual(mz, {"biz_date": "2026-11-18", "dept_code": "D01", "metric_name": "mz_visits"})

    def test_field_bound_verifier_rejects_swapped_numbers_and_empty_text(self):
        sc = demo.BENCHMARK_SCENARIOS[0]
        trace = [
            {
                "tool": "reconcile_source",
                "result": {"record": {"source_rows": 77, "warehouse_rows": 12, "row_gap": 65}},
            }
        ]
        # Empty conclusion MUST FAIL
        empty_eval = demo.verify_agent_prose("   ", trace, sc)
        self.assertFalse(empty_eval["prose_supported"])
        self.assertIn("empty_conclusion", empty_eval["issues"])

        # Swapped numbers (source=12, warehouse=77) MUST FAIL even though 12 & 77 appear in trace!
        swapped = demo.verify_agent_prose("上游 12 条，数仓 77 条，差额 65 条。", trace, sc)
        self.assertFalse(swapped["prose_supported"])
        self.assertTrue(any("field_mismatch:source_rows" in i for i in swapped["issues"]))
        self.assertTrue(any("field_mismatch:warehouse_rows" in i for i in swapped["issues"]))

        # Accurate directional statement MUST PASS (including comparative phrasing and dept code D01)
        good = demo.verify_agent_prose("2026-11-18 D01 上游 77 条、数仓 12 条、漏同步 65 条。", trace, sc)
        self.assertTrue(good["prose_supported"])
        comparative = demo.verify_agent_prose("数仓中心内科(D01)2026-11-18的行数比源库少65行。", trace, sc)
        self.assertTrue(comparative["prose_supported"], comparative["issues"])

    def test_verifier_rejects_causal_overclaim_when_wait_not_elevated(self):
        b1 = [s for s in demo.BENCHMARK_SCENARIOS if s["id"] == "B1_blind_downtime_no_wait_spike"][0]
        trace = [
            {
                "tool": "check_device_faults_and_exams",
                "result": {
                    "device_faults": b1["blind_data"]["device_faults"],
                    "exam_summary": b1["blind_data"]["exam_summary"],
                },
            }
        ]
        overclaim = demo.verify_agent_prose("备用CT停机2小时导致排队积压变长。", trace, b1)
        self.assertFalse(overclaim["prose_supported"])
        self.assertIn("unsupported_causal_claim:downtime_without_wait_spike", overclaim["issues"])

        cautious = demo.verify_agent_prose("虽有备用CT停机2小时，但当日平均等待24.5分钟比基线25.0分钟下降0.5分钟，并未导致排队变长。", trace, b1)
        self.assertTrue(cautious["prose_supported"], cautious["issues"])

        gate = demo.adjudicate_and_summarize(trace, b1)
        self.assertEqual(gate["status"], "CONTEXT_ALERT")
        self.assertIn("等待并未变长", gate["verified_summary"])

    def test_strict_scorecard_never_backfills_missing_raw_status(self):
        sc = demo.BENCHMARK_SCENARIOS[0]
        # Agent hits budget without calling finish -> completed=False, raw_agent_status=None, raw_label_match=False!
        seq = iter([
            ({"tool": "reconcile_source", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "check"}, 100),
            ({"tool": "reconcile_source", "biz_date": "2026-11-18", "dept_code": "D01", "reason": "dup"}, 100),
        ])

        def fake_query(sql):
            return {"biz_date": "2026-11-18", "dept_code": "D01", "source_available": True, "source_rows": 77, "warehouse_rows": 12, "row_gap": 65, "trust_signal": "PIPELINE_GAP"}

        ag = demo.run_agent_case(sc, fake_query, lambda *a: next(seq))
        self.assertFalse(ag["completed"])
        self.assertIsNone(ag["raw_agent_status"])
        self.assertFalse(ag["raw_label_match"])
        self.assertTrue(ag["gate_label_match"])  # Gate still computes independently without hiding raw miss!
        self.assertFalse(ag["prose_supported"])


if __name__ == "__main__":
    unittest.main()
