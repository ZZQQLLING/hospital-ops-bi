import json
from pathlib import Path
from subprocess import CompletedProcess
import sys
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
import db
import traceops_service as traceops


ADMIN = {"role": "admin", "username": "admin"}
CARDIO = {"role": "dept", "username": "cardio", "dept_code": "D01"}
GUEST = {"role": "guest", "username": "guest"}
CASE = {"biz_date": "2026-11-18", "dept_code": "D01", "metric_name": "mz_visits"}


def evidence_data(signal="PIPELINE_GAP", *, masked=False):
    return {
        "comparison": {
            "trust_signal": signal, "source_available": True,
            "source_rows": 77, "warehouse_rows": 12, "row_gap": 65,
            "source_amount": None if masked else 34817.24,
            "warehouse_amount": None if masked else 6020.81,
            "amount_gap": None if masked else 28796.43,
            "warehouse_refund_rows": 0,
        },
        "batch": {
            "batch_count": 1, "failed_rows": 65, "has_failed_batch": True,
            "statuses": "PARTIAL_FAIL", "errors": None if masked else "测试内部批次错误",
        },
        "schedule": {"suspended": 0, "on_leave": 0, "off_doctor_cnt": 0},
        "calendar": {"is_holiday": False, "is_weekend": False},
        "faults": [], "orphans": 0,
    }


class DatabaseSelectionTests(unittest.TestCase):
    def test_explicit_database_does_not_change_default_for_existing_calls(self):
        with patch.object(db.subprocess, "run", return_value=CompletedProcess([], 0, '{"ok": true}', "")) as run:
            self.assertEqual(db.query_pg_json("SELECT 1"), {"ok": True})
            db.query_pg_json("SELECT 2", db_name=db.TRACEOPS_DB)
            db.exec_pg("SELECT 3", db_name=db.TRACEOPS_DB)
            db.exec_pg("SELECT 4")
        devices = []
        for call in run.call_args_list:
            cmd, = call.args
            devices.append(cmd[cmd.index("-d") + 1])
            self.assertEqual(call.kwargs["encoding"], "utf-8")
        self.assertEqual(devices, [db.PG_DB, db.TRACEOPS_DB, db.TRACEOPS_DB, db.PG_DB])


class TraceOpsServiceTests(unittest.TestCase):
    def setUp(self):
        read = patch.object(traceops, "query_pg_json")
        write = patch.object(traceops, "exec_pg")
        selected_db = patch.object(traceops, "TRACEOPS_DB", "traceops_test")
        self.read = read.start()
        self.write = write.start()
        selected_db.start()
        self.addCleanup(read.stop)
        self.addCleanup(write.stop)
        self.addCleanup(selected_db.stop)

    def assert_traceops_database(self, call):
        self.assertEqual(call.kwargs, {"db_name": "traceops_test"})

    def test_overview_traces_role_scope_columns_and_audit(self):
        self.read.return_value = {"signals": [], "device_faults": [], "audit_logs": []}
        admin = traceops.build_traceops_overview(ADMIN, dept="ALL", signal="PIPELINE_GAP")
        self.assertEqual(admin["db_name"], "traceops_test")
        self.assertTrue(admin["can_audit"])
        self.assertIn("ORDER BY created_at DESC, audit_id DESC LIMIT 20", self.read.call_args.args[0])
        self.assertIn("trust_signal = 'PIPELINE_GAP'", self.read.call_args.args[0])

        cardio = traceops.build_traceops_overview(CARDIO, dept="D02")
        cardio_sql = self.read.call_args.args[0]
        self.assertEqual(cardio["locked_dept"], "D01")
        self.assertFalse(cardio["can_audit"])
        self.assertIn("s.dept_code = 'D01'", cardio_sql)
        self.assertIn("d.dept_code = 'D01'", cardio_sql)
        self.assertNotIn("D02", cardio_sql)

        guest = traceops.build_traceops_overview(GUEST, signal="ALL_ALERTS")
        guest_sql = self.read.call_args.args[0]
        self.assertTrue(guest["masked"])
        self.assertFalse(guest["can_audit"])
        self.assertIn("trust_signal <> 'TRUSTED'", guest_sql)
        for field in ("source_amount", "warehouse_amount", "amount_gap", "batch_errors"):
            self.assertRegex(guest_sql, rf"NULL::(?:numeric|text) AS {field}")
        for call in self.read.call_args_list[1:]:
            self.assertNotIn("traceops_audit_log", call.args[0])
        for call in self.read.call_args_list:
            self.assert_traceops_database(call)
        self.write.assert_not_called()

    def test_cardio_investigation_locks_all_evidence_and_is_read_only(self):
        self.read.return_value = evidence_data()
        result = traceops.investigate_traceops_case({**CASE, "dept_code": "D02"}, CARDIO)
        self.assertEqual(result["dept_code"], "D01")
        sql = self.read.call_args.args[0]
        for predicate in ("dept_code = 'D01'", "d.dept_code = 'D01'", "m.ksdm = 'D01'"):
            self.assertIn(predicate, sql)
        self.assertNotIn("D02", sql)
        self.assertFalse(result["persisted_audit"])
        self.assert_traceops_database(self.read.call_args)
        self.write.assert_not_called()

    def test_guest_gets_no_amounts_or_batch_error_details_and_no_writes(self):
        self.read.return_value = evidence_data(masked=True)
        result = traceops.investigate_traceops_case(CASE, GUEST)
        self.assertFalse(result["persisted_audit"])
        for name in ("source_amount", "warehouse_amount", "amount_gap"):
            self.assertIsNone(result["metrics"][name])
        self.assertNotIn("string_agg(error_msg", self.read.call_args.args[0])
        self.assertNotIn("测试内部批次错误", json.dumps(result, ensure_ascii=False))
        self.assertIn("失败 65 行", result["evidence_chain"][1]["detail"])
        self.write.assert_not_called()

    def test_admin_persists_rule_engine_evidence_in_traceops_database(self):
        self.read.return_value = evidence_data()
        result = traceops.investigate_traceops_case(CASE, ADMIN)
        self.assertTrue(result["persisted_audit"])
        self.assertEqual(result["status"], "PIPELINE_GAP")
        self.assertEqual(result["metrics"]["row_gap"], 65)
        self.assertEqual([step["step"] for step in result["evidence_chain"]], list(range(1, 6)))
        self.write.assert_called_once()
        self.assert_traceops_database(self.write.call_args)
        sql = self.write.call_args.args[0]
        self.assertIn("INSERT INTO public.traceops_audit_log", sql)
        self.assertIn("'rule_engine'", sql)
        self.assertIn("'PIPELINE_GAP'", sql)

    def test_source_unavailable_takes_priority_over_device_and_batch_findings(self):
        data = evidence_data()
        data["comparison"].update(source_available=False, source_rows=None, row_gap=None)
        data["faults"] = [{"device_id": "CT-01", "downtime_hours": 5,
                           "exam_count": 19, "total_wait_minutes": 2099}]
        self.read.return_value = data
        result = traceops.investigate_traceops_case(CASE, CARDIO)
        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")
        self.assertIn("拒绝猜测", result["conclusion"])
        self.assertEqual(result["evidence_chain"][0]["status"], "missing")

    def test_invalid_parameters_are_rejected_before_database_access(self):
        for args in (
            {"start_date": "2026-02-29"}, {"start_date": "20261207"},
            {"start_date": "2026-12-08", "end_date": "2026-12-07"},
            {"end_date": ["2026-12-07"]}, {"dept": "D01' --"},
            {"signal": "DEVICE_BOTTLENECK"}, {"signal": ["ALL_ALERTS"]},
        ):
            with self.subTest(overview=args), self.assertRaises(ValueError):
                traceops.build_traceops_overview(ADMIN, **args)
        for payload in (
            None, {}, {**CASE, "biz_date": "2026-11-8"},
            {**CASE, "dept_code": "D01' --"}, {**CASE, "metric_name": "warehouse_amount"},
            {**CASE, "metric_name": []},
        ):
            with self.subTest(investigation=payload), self.assertRaises(ValueError):
                traceops.investigate_traceops_case(payload, ADMIN)
        self.read.assert_not_called()
        self.write.assert_not_called()

    def test_traceops_fails_closed_when_configured_with_the_business_database(self):
        with patch.object(traceops, "TRACEOPS_DB", traceops.PG_DB), self.assertRaises(RuntimeError):
            traceops.build_traceops_overview(ADMIN)
        self.read.assert_not_called()
        self.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
