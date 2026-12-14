"""Regression tests for Copilot review findings: loopback bind, LIS/CDR RBAC, and atomic transactions."""

import http.client
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

import auth
import cdr_service
import his_service
import mdm_service
import server


class SecurityAndAtomicityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def tearDown(self):
        auth.SESSIONS.clear()

    def _request(self, method, path, body=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        set_cookie = resp.getheader("Set-Cookie")
        conn.close()
        return resp.status, json.loads(raw) if raw else None, set_cookie

    def _login(self, username, password):
        status, _, set_cookie = self._request("POST", "/api/login", {"username": username, "password": password})
        self.assertEqual(status, 200)
        return set_cookie.split(";", 1)[0]

    def test_server_binds_loopback_only_without_env_override(self):
        self.assertEqual(server.BIND_HOST, "127.0.0.1")
        src = (WEB_DIR / "server.py").read_text(encoding="utf-8")
        self.assertNotIn('os.environ.get("BIND_HOST"', src)
        self.assertNotIn("0.0.0.0", src)

    def test_cardio_lis_scope_is_strictly_req_dept_only(self):
        cookie = self._login("cardio", "123456")
        captured = []

        def fake_query(sql):
            captured.append(sql)
            return {"role": "dept", "can_edit": False, "locked_dept": "D01", "lab_orders": []}

        with patch.object(his_service, "query_pg_json", side_effect=fake_query):
            status, body, _ = self._request("GET", "/api/his/dashboard", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(len(captured), 1)
        sql = captured[0]
        self.assertIn("AND l.req_dept_code = 'D01'", sql)
        self.assertNotIn("OR l.exec_dept_code", sql)
        self.assertFalse(body["can_edit"])

    def test_cdr_guest_never_receives_raw_patient_id(self):
        cookie = self._login("guest", "123456")
        queries = []

        def fake_query(sql):
            queries.append(sql)
            if "AS raw_hzbh" in sql:
                return [{
                    "raw_hzbh": "P20260001",
                    "hzbh_display": "P***01",
                    "visit_cnt": 2,
                    "exam_cnt": 1,
                    "last_visit_date": "2026-12-09",
                    "depts": "心内科",
                    "total_fee": None,
                }]
            return [{
                "jzlsh": "HIS001",
                "visit_date": "2026-12-09",
                "ksdm": "D01",
                "ksmc": "心内科",
                "zfy": None,
                "ybje": None,
                "zfje": None,
                "exams": [],
            }]

        with patch.object(cdr_service, "query_pg_json", side_effect=fake_query):
            search_url = "/api/cdr/patients?" + urlencode({"q": "心内科"})
            status, body, _ = self._request("GET", search_url, cookie=cookie)
            token = body["selected_key"]
            timeline_url = f"/api/cdr/patients?hzbh={token}"
            repeat_status, repeat, _ = self._request("GET", timeline_url, cookie=cookie)
            with patch.object(cdr_service, "_GUEST_PATIENT_KEY", b"changed test key"):
                rotated_status, rotated, _ = self._request("GET", timeline_url, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertTrue(body["masked"])
        self.assertRegex(token, r"^PT_[0-9a-f]{64}$")
        self.assertEqual(body["selected_hzbh"], "P***01")
        self.assertIsNone(body["patients"][0]["raw_hzbh"])
        self.assertEqual((repeat_status, repeat["selected_key"]), (200, token))
        self.assertTrue(repeat["timeline"])
        self.assertEqual((rotated_status, rotated["selected_key"], rotated["timeline"]), (200, "", []))
        self.assertNotEqual(rotated["patients"][0]["patient_key"], token)
        serialized = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("P20260001", serialized)
        self.assertEqual(len(queries), 5)
        self.assertNotIn("m.hzbh ILIKE", queries[0])
        for sql in queries:
            self.assertNotIn(token, sql)

        with patch.object(cdr_service, "query_pg_json", side_effect=[
            [{"raw_hzbh": "P20260001", "hzbh_display": "P***01"}],
            RuntimeError("database query failed for P20260001"),
        ]):
            failed_status, failure, _ = self._request("GET", timeline_url, cookie=cookie)
        self.assertEqual(failed_status, 500)
        self.assertNotIn("P20260001", json.dumps(failure))

    def test_his_and_mdm_writes_commit_audit_atomically_in_single_transaction(self):
        his_src = (WEB_DIR / "his_service.py").read_text(encoding="utf-8")
        mdm_src = (WEB_DIR / "mdm_service.py").read_text(encoding="utf-8")
        self.assertNotIn("write_audit(", his_src)
        self.assertNotIn("write_audit(", mdm_src)

        exec_calls = []
        user = {"username": "admin", "role": "admin"}

        with patch.object(his_service, "exec_pg", side_effect=exec_calls.append):
            his_service.create_patient(
                {"patient_name": "测试甲", "gender": "男", "age": 40, "phone": "13900112233", "insurance_type": "01"},
                user,
            )
        self.assertEqual(len(exec_calls), 1)
        sql = exec_calls[0]
        self.assertTrue(sql.startswith("BEGIN;\n"))
        self.assertIn("INSERT INTO public.mdm_audit_log", sql)
        self.assertTrue(sql.endswith("COMMIT;"))

        exec_calls.clear()
        with patch.object(mdm_service, "exec_pg", side_effect=exec_calls.append):
            mdm_service.toggle_employee({"emp_no": "EMP1001"}, user)
        self.assertEqual(len(exec_calls), 1)
        self.assertIn("INSERT INTO public.mdm_audit_log", exec_calls[0])
        self.assertTrue(exec_calls[0].startswith("BEGIN;\n"))
        self.assertTrue(exec_calls[0].endswith("COMMIT;"))

    def test_state_transition_sql_includes_transactional_locks_and_guards(self):
        user = {"username": "admin", "role": "admin"}

        # 1. pay_outpatient_invoice
        exec_calls = []
        fake_pay_ctx = {
            "reg": {
                "reg_no": "REG001", "hzbh": "P20260001", "dept_code": "D01",
                "dept_name": "心内科", "reg_fee": "25.00", "reg_date": "2026-12-09",
                "insurance_type": "01", "status": "TO_PAY",
            },
            "already_paid": 0,
            "unpaid_rx": [{"rx_no": "RX001", "total_amount": "50.00"}],
            "unpaid_labs": [{"lab_no": "LAB001", "item_name": "血常规", "fee": "25.00", "exec_dept_code": "D09", "exec_dept_name": "检验科"}],
        }
        with patch.object(his_service, "query_pg_json", return_value=fake_pay_ctx), \
             patch.object(his_service, "exec_pg", side_effect=exec_calls.append):
            his_service.pay_outpatient_invoice({"reg_no": "REG001"}, user)
        pay_sql = exec_calls[0]
        self.assertIn("FOR UPDATE", pay_sql)
        self.assertIn("GET DIAGNOSTICS v_cnt = ROW_COUNT", pay_sql)
        self.assertIn("RAISE EXCEPTION", pay_sql)
        self.assertIn("INSERT INTO public.mdm_audit_log", pay_sql)

        # 2. dispense_prescription
        exec_calls.clear()
        fake_rx = {
            "rx": {"rx_no": "RX001", "reg_no": "REG001", "pay_status": "PAID", "dispense_status": "PENDING"},
            "items": [{"drug_code": "DRG001", "drug_name": "阿司匹林", "quantity": 2, "op_pharmacy_stock": 10}],
        }
        with patch.object(his_service, "query_pg_json", return_value=fake_rx), \
             patch.object(his_service, "exec_pg", side_effect=exec_calls.append):
            his_service.dispense_prescription({"rx_no": "RX001"}, user)
        disp_sql = exec_calls[0]
        self.assertIn("AND pay_status = 'PAID' AND dispense_status = 'PENDING'", disp_sql)
        self.assertIn("IF NOT FOUND THEN RAISE EXCEPTION", disp_sql)
        self.assertIn("INSERT INTO public.mdm_audit_log", disp_sql)


if __name__ == "__main__":
    unittest.main()
