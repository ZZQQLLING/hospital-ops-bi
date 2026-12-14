"""Exercise real HIS HTTP handlers without Docker or a database."""

from decimal import Decimal
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
import threading
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))

import auth
import his_service
from server import ADMIN_POST_ROUTES, Handler


HIS = "/api/his"
WRITE_ROUTES = (
    "/api/mdm/employees", "/api/mdm/employees/toggle", "/api/mdm/mappings",
    "/api/mdm/mappings/toggle", HIS + "/patients", HIS + "/registrations",
    HIS + "/consult", HIS + "/lab_orders", HIS + "/lab_orders/report",
    HIS + "/prescriptions", HIS + "/invoices/pay", HIS + "/invoices/refund",
    HIS + "/pharmacy/dispense", HIS + "/pharmacy/transfer", HIS + "/admissions",
    HIS + "/admissions/charge", HIS + "/admissions/discharge",
)
FIXTURE_PASSWORD = "unittest-only-login"


class HisHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.stop_server)

    @classmethod
    def stop_server(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=5)

    def setUp(self):
        accounts = {
            name: {**auth.USERS[name], "password": FIXTURE_PASSWORD}
            for name in ("admin", "cardio", "guest")
        }
        self.enterContext(patch.dict(auth.USERS, accounts, clear=True))
        self.enterContext(patch.dict(auth.SESSIONS, {}, clear=True))
        self.query = self.enterContext(patch.object(his_service, "query_pg_json"))
        self.execute = self.enterContext(patch.object(his_service, "exec_pg"))

    def request(self, method, path, payload=None, cookie=None):
        headers = {"Accept": "application/json"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if cookie is not None:
            headers["Cookie"] = cookie
        host, port = self.server.server_address
        conn = HTTPConnection(host, port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read()), response.getheader("Set-Cookie")
        finally:
            conn.close()

    def login(self, username):
        status, result, header = self.request(
            "POST", "/api/login", {"username": username, "password": FIXTURE_PASSWORD}
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["user"]["username"], username)
        cookie = SimpleCookie(header)["session_id"]
        self.assertTrue(cookie["httponly"])
        return f"session_id={cookie.value}", result["user"]

    def test_unauthenticated_requests_are_rejected_before_access(self):
        for path in ("/api/me", "/api/overview", "/api/cdr/assets", "/api/cdr/patients",
                     "/api/mdm/data", "/api/export?type=bi_daily", HIS + "/dashboard"):
            with self.subTest(method="GET", path=path):
                status, _, _ = self.request("GET", path)
                self.assertEqual(status, 401)
        for path in WRITE_ROUTES:
            with self.subTest(method="POST", path=path):
                status, _, _ = self.request("POST", path, {})
                self.assertEqual(status, 401)
        self.query.assert_not_called()
        self.execute.assert_not_called()

    def test_read_only_roles_cannot_use_his_or_mdm_write_routes(self):
        self.assertTrue(set(WRITE_ROUTES) <= ADMIN_POST_ROUTES.keys())
        for username in ("cardio", "guest"):
            cookie, _ = self.login(username)
            for path in ADMIN_POST_ROUTES:
                with self.subTest(role=username, path=path):
                    status, result, _ = self.request("POST", path, {}, cookie)
                    self.assertEqual(status, 403, result)
        self.query.assert_not_called()
        self.execute.assert_not_called()

    def test_cardio_dashboard_sql_uses_session_department(self):
        cookie, account = self.login("cardio")
        self.assertEqual((account["role"], account["dept_code"]), ("dept", "D01"))

        def project_scope(sql):
            can_edit = re.search(r"'can_edit',\s*(true|false)", sql, re.I)[1]
            locked_dept = re.search(r"'locked_dept',\s*'([^']*)'", sql)[1]
            return {"can_edit": can_edit.lower() == "true", "locked_dept": locked_dept}

        self.query.side_effect = project_scope
        status, result, _ = self.request("GET", HIS + "/dashboard?dept=D02", cookie=cookie)
        self.assertEqual(status, 200, result)
        self.assertIs(result["can_edit"], False)
        self.assertEqual(result["locked_dept"], "D01")
        self.query.assert_called_once()
        sql = self.query.call_args.args[0]
        for column in ("r.dept_code", "p.dept_code", "l.req_dept_code",
                       "i.dept_code", "b.dept_code", "a.dept_code"):
            with self.subTest(column=column):
                self.assertRegex(sql, rf"{re.escape(column)}\s*=\s*'D01'")
        patients_sql = sql.split("depts AS", 1)[0]
        for table in ("his_registrations", "his_admissions"):
            with self.subTest(patient_source=table):
                self.assertRegex(patients_sql, rf"(?is)\bEXISTS\s*\([^)]*\b{table}\b[^)]*\.hzbh\s*=\s*pt\.hzbh[^)]*\.dept_code\s*=\s*'D01'")
        self.assertNotRegex(sql, r"l\.exec_dept_code\s*=\s*'D01'")
        self.assertNotIn("'D02'", sql)

    def test_guest_dashboard_projects_masked_identifiers_and_hides_money(self):
        cookie, _ = self.login("guest")
        self.query.return_value = {}
        status, result, _ = self.request("GET", HIS + "/dashboard", cookie=cookie)
        self.assertEqual(status, 200, result)
        self.query.assert_called_once()
        sql = self.query.call_args.args[0]
        self.assertRegex(sql, r"left\(pt\.hzbh,\s*1\).+right\(pt\.hzbh,\s*2\)\s+AS hzbh")
        self.assertRegex(sql, r"left\(pt\.patient_name,\s*1\).+AS patient_name")
        self.assertRegex(sql, r"left\(pt\.phone,\s*3\).+right\(pt\.phone,\s*4\).+AS phone")
        self.assertNotRegex(sql, r"\bpt\.hzbh\s+AS\s+raw_hzbh\b")
        for field in ("reg_fee", "total_amount", "fee", "unit_price", "bed_fee_per_day",
                      "deposit_total", "incurred_fee", "insurance_pay", "self_pay"):
            with self.subTest(field=field):
                self.assertRegex(sql, rf"NULL::numeric\s+AS\s+{field}\b")
        for field in ("unit_price", "subtotal"):
            self.assertRegex(sql, rf"'{field}',\s*NULL::numeric")
        for collection in ("invoices", "deposit_logs", "transfers"):
            self.assertRegex(sql, rf"'{collection}',\s*'\[\]'::json")

    def test_admin_rejects_invalid_input_before_database_access(self):
        cookie, _ = self.login("admin")
        cases = (
            ("/patients", {"patient_name": "合成测试", "phone": "123"}, "手机号"),
            ("/registrations", {"hzbh": "PTEST01", "dept_code": "D01", "doctor_emp_no": "EMP1001",
                                "reg_fee": "-0.01"}, "挂号费"),
            ("/prescriptions", {"reg_no": "REGTEST01", "items": []}, "至少"),
            ("/pharmacy/transfer", {"drug_code": "DRG001", "transfer_type": "INVALID",
                                    "quantity": 1}, "调拨类型"),
        )
        for route, payload, message in cases:
            with self.subTest(route=route):
                status, result, _ = self.request("POST", HIS + route, payload, cookie)
                self.assertEqual(status, 400, result)
                self.assertIn(message, result["error"])
        self.query.assert_not_called()
        self.execute.assert_not_called()

    def test_admin_rejects_conflicts_without_writing(self):
        cookie, _ = self.login("admin")
        cases = (
            ("/pharmacy/dispense", {"rx_no": "RXTEST01"},
             {"rx": {"reg_no": "REGTEST01", "pay_status": "PAID", "dispense_status": "PENDING"},
              "items": [{"drug_code": "DRG001", "drug_name": "合成药品", "quantity": 2,
                         "op_pharmacy_stock": 1}]}, "库存不足"),
            ("/admissions", {"hzbh": "PTEST01", "dept_code": "D01", "doctor_emp_no": "EMP1001",
                             "bed_no": "D01-01", "deposit": "200.01"},
             {"bed_no": "D01-01", "dept_code": "D01", "status": "OCCUPIED"}, "非空闲"),
            ("/invoices/refund", {"invoice_no": "INVTEST01"},
             {"status": "PAID", "dispensed_cnt": 1}, "已发药"),
        )
        for route, payload, db_result, message in cases:
            with self.subTest(route=route):
                self.query.reset_mock()
                self.query.return_value = db_result
                status, result, _ = self.request("POST", HIS + route, payload, cookie)
                self.assertEqual(status, 400, result)
                self.assertIn(message, result["error"])
                self.query.assert_called_once()
        self.execute.assert_not_called()

    def test_admin_cannot_admit_to_a_bed_in_another_department(self):
        cookie, _ = self.login("admin")
        self.query.return_value = {"bed_no": "D01-02", "dept_code": "D01", "status": "EMPTY"}
        status, result, _ = self.request("POST", HIS + "/admissions", {
            "hzbh": "PTEST01", "dept_code": "D02", "doctor_emp_no": "EMP1004",
            "bed_no": "D01-02", "deposit": "200.01",
        }, cookie)
        self.assertEqual(status, 400, result)
        self.assertIn("科室", result["error"])
        self.query.assert_called_once()
        self.execute.assert_not_called()

    def test_dispensing_checks_the_combined_quantity_of_repeated_drug_lines(self):
        cookie, _ = self.login("admin")
        first_item = {"drug_code": "DRG001", "drug_name": "合成药品",
                      "quantity": 12, "op_pharmacy_stock": 20}
        self.query.return_value = {
            "rx": {"reg_no": "REGTEST01", "pay_status": "PAID", "dispense_status": "PENDING"},
            "items": [first_item, dict(first_item)],
        }
        status, result, _ = self.request("POST", HIS + "/pharmacy/dispense",
                                         {"rx_no": "RXTEST01"}, cookie)
        self.assertEqual(status, 400, result)
        self.assertIn("库存不足", result["error"])
        self.query.assert_called_once()
        self.execute.assert_not_called()


class InsuranceTests(unittest.TestCase):
    def test_insurance_split_conserves_every_cent(self):
        covered = {
            "01": ("12.99", "23.33", "92.26"),
            "02": ("10.20", "18.33", "72.49"),
            "03": ("0.00", "0.00", "0.00"),
        }
        for ins_type, expected_columns in covered.items():
            for amount, expected in zip(("18.55", "33.33", "131.80"), expected_columns):
                with self.subTest(ins_type=ins_type, total=amount):
                    total = Decimal(amount)
                    ins_pay, self_pay = his_service._split_insurance(total, ins_type)
                    self.assertEqual(ins_pay, Decimal(expected))
                    self.assertEqual(ins_pay + self_pay, total)
                    self.assertGreaterEqual(self_pay, Decimal("0.00"))
                    self.assertEqual(ins_pay.as_tuple().exponent, -2)
                    self.assertEqual(self_pay.as_tuple().exponent, -2)


if __name__ == "__main__":
    unittest.main()
