"""Regression tests for Ops, BI exploration, and the evidence assistant."""

from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

import assistant_service
import bi_service
import ops_service


class OpsServiceTests(unittest.TestCase):
    def setUp(self):
        with ops_service._telemetry_lock:
            ops_service._hour_buckets.clear()
            ops_service._recent_requests.clear()

    def test_request_buckets_count_requests_errors_and_auth_denies(self):
        ops_service.record_request("/api/his/dashboard?x=1", 200, 12.5, "admin")
        ops_service.record_request("/api/his/patients", 401, 8.0, "guest")
        ops_service.record_request("/api/his/prescriptions", 403, 20.0, "cardio")
        hour = datetime.now().strftime("%Y-%m-%d %H:00")
        bucket = ops_service._hour_buckets[hour]
        self.assertEqual(bucket["requests"], 3)
        self.assertEqual(bucket["errors"], 2)
        self.assertEqual(bucket["auth_denies"], 2)
        self.assertEqual(ops_service._recent_requests[0]["path"], "/api/his/prescriptions")
        self.assertNotIn("?", ops_service._recent_requests[0]["path"])

    def test_ops_overview_three_roles_and_fixed_24h_shape(self):
        admin_db = {
            "db": {
                "table_count": 30, "total_rows": 100000, "active_connections": 3,
                "total_connections": 5, "max_connections": 100, "db_size_pretty": "12 MB",
            },
            "qc_total": 4, "qc_passed": 3,
            "signals_db": {"low_stock": 2, "pending_labs": 4, "critical_labs": 1, "missing_mappings": 0},
            "events": [{"event_id": 1, "event_type": "SKIN_TEST", "dept_code": "D01",
                        "summary": "皮试已核对", "is_alert": 1, "created_at": "2026-12-14 12:00:00"}],
        }
        with patch.object(ops_service, "query_pg_json", return_value=admin_db) as query:
            admin = ops_service.build_ops_overview({"role": "admin"})
            guest = ops_service.build_ops_overview({"role": "guest"})
            cardio = ops_service.build_ops_overview({"role": "dept", "dept_code": "D01"})
        self.assertEqual(len(admin["pulse_24h"]), 24)
        self.assertEqual(admin["role"], "admin")
        self.assertEqual(admin["cards"]["table_count"], 30)
        self.assertEqual(admin["cards"]["total_rows"], 100000)
        admin_sql = query.call_args_list[0].args[0]
        self.assertIn("'/row/n/text()'", admin_sql)
        self.assertRegex(admin_sql, r"query_to_xml\(format\('SELECT count\(\*\) AS n FROM ONLY %I\.%I',[^\n]+\),\s+false, true, ''\)")
        self.assertIn("active_connections", admin["resources"])
        self.assertEqual(guest["resources"]["active_connections"], 0)
        self.assertEqual(guest["resources"]["db_size_pretty"], "受限")
        self.assertEqual(cardio["role"], "dept")
        self.assertTrue(all("USD" not in str(s) for s in guest["signals"]))

    def test_public_pulse_preserves_errors_and_hides_denial_details(self):
        ops_service.record_request("/api/overview", 200, 10, "guest")
        ops_service.record_request("/api/his/patients", 403, 15, "dept")
        ops_service.record_request("/api/ops/overview", 500, 20, "admin")
        with patch.object(ops_service, "query_pg_json", return_value={"db": {"table_count": 1}}):
            for user in ({"role": "guest"}, {"role": "dept", "dept_code": "D01"}):
                with self.subTest(role=user["role"]):
                    result = ops_service.build_ops_overview(user)
                    self.assertEqual(sum(row["requests"] for row in result["pulse_24h"]), 3)
                    self.assertEqual(sum(row["errors"] for row in result["pulse_24h"]), 2)
                    self.assertEqual(sum(row["auth_denies"] for row in result["pulse_24h"]), 0)
                    self.assertEqual(result["cards"]["auth_denies_24h"], 0)


class BiExploreTests(unittest.TestCase):
    def test_guest_service_decline_is_high_at_the_five_percent_threshold(self):
        for visits in (95, 96):
            with self.subTest(visits=visits), patch.object(
                bi_service, "_build_overview_raw",
                side_effect=[{"kpi": {"mz_visits": visits}}, {"kpi": {"mz_visits": 100}}],
            ):
                result = bi_service.build_overview("2026-12-09", "2026-12-09", "", {"role": "guest"})
                if visits == 95:
                    self.assertEqual([(s["code"], s["level"]) for s in result["signals"]],
                                     [("SERVICE_DECLINE", "high")])
                else:
                    self.assertEqual(result["signals"], [])

    def test_prev_daily_and_signals_are_added(self):
        current = {
            "role": "admin", "kpi": {"mz_revenue": 50, "zy_revenue": 50, "mz_visits": 100},
            "daily": [{"biz_date": "2026-12-14", "mz_revenue": 40, "zy_revenue": 50,
                       "total_insurance": 60, "mz_visits": 40}],
            "dept_rank": [{"dept_code": "D01", "dept_name": "心内科", "total_revenue": 80}],
            "low_stock_count": 2, "critical_lab_count": 1,
        }
        previous = {
            "role": "admin", "kpi": {"mz_revenue": 100, "zy_revenue": 100, "mz_visits": 150},
            "daily": [{"biz_date": "2026-12-13", "mz_revenue": 60, "zy_revenue": 70,
                       "total_insurance": 80, "mz_visits": 60}],
            "dept_rank": [{"dept_code": "D01", "dept_name": "心内科", "total_revenue": 100}],
        }
        with patch.object(bi_service, "_build_overview_raw", side_effect=[current, previous]):
            data = bi_service.build_overview("2026-12-14", "2026-12-14", "", {"role": "admin"})
        self.assertEqual(len(data["prev_daily"]), 1)
        codes = {s["code"] for s in data["signals"]}
        self.assertIn("REVENUE_DECLINE", codes)
        self.assertIn("LOW_STOCK", codes)
        self.assertIn("CRITICAL_LAB", codes)

    def test_explore_rejects_guest_finance_and_unknown_selectors(self):
        with self.assertRaisesRegex(ValueError, "访客权限仅支持非财务服务量探索"):
            bi_service.build_bi_explore("mz_revenue", "day", "2026-12-01", "2026-12-14",
                                        "", {"role": "guest"})
        with self.assertRaisesRegex(ValueError, "不支持的 BI 探索指标"):
            bi_service.build_bi_explore("mz_revenue;DROP TABLE", "day", "2026-12-01",
                                        "2026-12-14", "", {"role": "admin"})
        with self.assertRaisesRegex(ValueError, "不支持的 BI 掃索维度" if False else "不支持的 BI 探索维度"):
            bi_service.build_bi_explore("mz_visits", "dept;DROP", "2026-12-01",
                                        "2026-12-14", "", {"role": "admin"})

    def test_explore_guest_and_cardio_scope(self):
        with patch.object(bi_service, "query_pg_json", return_value={
            "rows": [{"label": "2026-12-14", "code": "2026-12-14", "value": 12, "secondary": ""}],
            "total": 12,
        }):
            guest = bi_service.build_bi_explore("mz_visits", "day", "2026-12-01",
                                                "2026-12-14", "", {"role": "guest"})
        self.assertEqual(guest["total"], 12)
        self.assertTrue(guest["metric"] == "mz_visits")

        captured = []
        with patch.object(bi_service, "query_pg_json",
                          side_effect=lambda sql: captured.append(sql) or {
                              "rows": [{"label": "心内科", "code": "D01", "value": 20, "secondary": ""}],
                              "total": 20,
                          }):
            dept = bi_service.build_bi_explore("mz_revenue", "dept", "2026-12-01",
                                               "2026-12-14", "D02",
                                               {"role": "dept", "dept_code": "D01"})
        self.assertEqual(dept["role"], "dept")
        self.assertIn("D01", captured[0])
        self.assertNotIn("D02", captured[0])


class AssistantTests(unittest.TestCase):
    def test_four_intents(self):
        with patch.object(assistant_service, "build_overview", return_value={
            "kpi": {"mz_visits": 100, "exam_items": 20}, "signals": []
        }), patch.object(assistant_service, "build_ops_overview", return_value={
            "db_ready": True, "cards": {"active_connections": 2, "max_connections": 100,
                                        "auth_denies_24h": 3, "avg_latency_ms": 4.5},
            "resources": {"qc_passed": 4, "qc_total": 4}, "signals": []
        }), patch.object(assistant_service, "build_his_dashboard", return_value={
            "summary": {"low_stock_drugs": 2, "pending_labs": 3, "critical_labs": 1,
                        "occupied_beds": 10, "total_beds": 48, "pending_ward_orders": 4}
        }), patch.object(assistant_service, "build_cdr_assets", return_value={
            "summary": {"qc_passed": 4, "qc_total": 4, "table_count": 30}
        }):
            revenue = assistant_service.ask_assistant("营收下降趋势", {}, {"role": "admin"})
            ops = assistant_service.ask_assistant("运维告警与安全拦截", {}, {"role": "guest"})
            clinical = assistant_service.ask_assistant("库存床位待办危急值", {},
                                                       {"role": "dept", "dept_code": "D01"})
            qc = assistant_service.ask_assistant("QC MDM质控健康", {}, {"role": "admin"})
        self.assertEqual(revenue["intent"], "revenue_trend")
        self.assertEqual(ops["intent"], "operations")
        self.assertEqual(clinical["intent"], "clinical_operations")
        self.assertIn("D01", clinical["scope_notice"])
        self.assertEqual(qc["intent"], "data_quality")

    def test_guest_assistant_never_outputs_amount_or_risk_connections(self):
        with patch.object(assistant_service, "build_overview", return_value={
            "kpi": {"mz_visits": 100, "exam_items": 20}, "signals": []
        }), patch.object(assistant_service, "build_ops_overview", return_value={
            "db_ready": True,
            "cards": {"active_connections": 0, "max_connections": 0, "recent_events_24h": 5,
                      "auth_denies_24h": 0, "avg_latency_ms": 1.0},
            "resources": {"qc_passed": 4, "qc_total": 4}, "signals": []
        }), patch.object(assistant_service, "build_his_dashboard", return_value={
            "summary": {"pending_labs": 2}
        }), patch.object(assistant_service, "build_cdr_assets", return_value={
            "summary": {"qc_passed": 4, "qc_total": 4, "table_count": 30}
        }):
            guest = assistant_service.ask_assistant("营收下降趋势", {}, {"role": "guest"})
            ops = assistant_service.ask_assistant("运维连接告警", {}, {"role": "guest"})
        serialized = str(guest) + str(ops)
        self.assertNotIn("元", serialized)
        self.assertNotIn("活跃连接", serialized)


class ServerTelemetryContractTests(unittest.TestCase):
    def test_export_csv_and_unknown_api_404_are_recorded_in_telemetry(self):
        import http.client
        import threading
        import auth
        import server

        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            recorded = []

            def spy(path, status, latency_ms, role=""):
                recorded.append((path, status, role))

            with patch.object(server, "record_request", side_effect=spy), \
                 patch.object(server, "build_export_csv", return_value=("demo.csv", b"col1\n1\n")), \
                 patch.dict(auth.SESSIONS, {"tok_test": {"username": "admin", "role": "admin", "display_name": "管理员", "dept_code": "", "dept_name": ""}}, clear=True):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/export?type=bi_daily", headers={"Cookie": "session_id=tok_test"})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 200)
                conn.close()

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/unknown_endpoint")
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 404)
                conn.close()

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/api/unknown_post", body=b"{}", headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 404)
                conn.close()

            self.assertIn(("/api/export", 200, "admin"), recorded)
            self.assertIn(("/api/unknown_endpoint", 404, ""), recorded)
            self.assertIn(("/api/unknown_post", 404, ""), recorded)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
