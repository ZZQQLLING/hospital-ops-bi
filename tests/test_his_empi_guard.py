"""Tests for EMPI duplicate prevention, empty-patient deletion guard, and PG error extraction."""
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

import auth
import db
import his_service
import server


class EmpiGuardUnitTests(unittest.TestCase):
    def test_create_patient_uses_advisory_lock_dedupe_and_atomic_audit(self):
        calls = []
        admin = {"username": "admin", "role": "admin"}
        with patch.object(his_service, "exec_pg", side_effect=calls.append):
            res = his_service.create_patient(
                {
                    "patient_name": "测试患者",
                    "gender": "女",
                    "age": 31,
                    "phone": "13800138000",
                    "insurance_type": "01",
                },
                admin,
            )
        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 1)
        sql = calls[0]
        self.assertTrue(sql.startswith("BEGIN;\n"))
        self.assertTrue(sql.endswith("COMMIT;"))
        self.assertIn("pg_advisory_xact_lock", sql)
        self.assertIn("WHERE patient_name = '测试患者' AND phone = '13800138000'", sql)
        self.assertIn("已存在相同姓名与手机号的患者档案", sql)
        self.assertIn("INSERT INTO public.his_patients", sql)
        self.assertIn("id_card_mask, id_card_hash)", sql)
        self.assertIn("'3101011995****8000', NULL", sql)
        self.assertNotIn("WHERE id_card_hash", sql)
        self.assertEqual(sql.count("pg_advisory_xact_lock"), 1)
        self.assertIn("INSERT INTO public.mdm_audit_log", sql)

    def test_create_patient_hashes_masks_and_checks_card_before_name_and_phone(self):
        card = "99000020000101001X"
        digest = sha256(("empi-sim-id:" + card).encode("utf-8")).hexdigest()
        payload = {"hzbh": "PEMPITEST01", "patient_name": "合成患者", "phone": "00000000001",
                   "id_card": f"  {card.lower()}  "}
        with patch.object(his_service, "exec_pg") as execute:
            result = his_service.create_patient(payload, {"username": "admin"})
        self.assertEqual(result, {"ok": True, "hzbh": "PEMPITEST01"})
        execute.assert_called_once()
        sql = execute.call_args.args[0]
        self.assertEqual(sql.count("pg_advisory_xact_lock"), 2)
        self.assertLess(sql.index("his_patient_dedupe"), sql.index("his_patient_id_card"))
        self.assertLess(sql.index("his_patient_id_card"), sql.index("WHERE id_card_hash"))
        self.assertLess(sql.index("WHERE id_card_hash"), sql.index("WHERE patient_name"))
        self.assertIn(f"WHERE id_card_hash = '{digest}'", sql)
        self.assertIn(f"'990000********001X', '{digest}'", sql)
        self.assertIn("无论姓名或手机号是否修改均不可重复建档", sql)
        self.assertNotIn(card, sql.upper())
        audit = sql.split("INSERT INTO public.mdm_audit_log", 1)[1]
        self.assertIn("990000********001X", audit)
        self.assertNotIn(digest, audit)
        self.assertNotIn("00000000001", audit)

    def test_create_patient_rejects_invalid_card_before_database_access(self):
        base = {"patient_name": "合成患者", "phone": "00000000001"}
        for invalid in ("99000020000101001", "99000020000101001Y", "９９００００20000101001X"):
            with self.subTest(card=invalid), patch.object(his_service, "exec_pg") as execute, patch.object(
                his_service, "query_pg_json"
            ) as query:
                with self.assertRaisesRegex(ValueError, "请填写合法的18位模拟证件号"):
                    his_service.create_patient({**base, "id_card": invalid}, {"username": "admin"})
                execute.assert_not_called()
                query.assert_not_called()

    def test_delete_empty_patient_rejects_invalid_id_before_db(self):
        admin = {"username": "admin", "role": "admin"}
        with patch.object(his_service, "exec_pg") as mock_exec:
            with self.assertRaises(ValueError):
                his_service.delete_empty_patient({"hzbh": "bad id; DROP"}, admin)
        mock_exec.assert_not_called()

    def test_delete_empty_patient_locks_checks_all_eight_tables_and_audits_atomically(self):
        calls = []
        admin = {"username": "admin", "role": "admin"}
        with patch.object(his_service, "exec_pg", side_effect=calls.append):
            res = his_service.delete_empty_patient({"hzbh": "P20269999"}, admin)
        self.assertEqual(res, {"ok": True, "hzbh": "P20269999"})
        self.assertEqual(len(calls), 1)
        sql = calls[0]
        self.assertTrue(sql.startswith("BEGIN;\n"))
        self.assertTrue(sql.endswith("COMMIT;"))
        self.assertIn("FOR UPDATE", sql)
        for tbl in (
            "public.his_registrations",
            "public.his_admissions",
            "public.his_prescriptions",
            "public.his_lab_orders",
            "public.his_invoices",
            "public.his_ward_orders",
            "public.his_vital_signs",
            "public.ods_mz_jsmxb",
        ):
            self.assertIn(tbl, sql)
        self.assertIn("DELETE FROM public.his_patients WHERE hzbh = 'P20269999'", sql)
        self.assertIn("INSERT INTO public.mdm_audit_log", sql)
        self.assertIn("'DELETE_EMPTY'", sql)
        self.assertIn("INSERT INTO public.his_events", sql)
        self.assertIn("'门诊建档处已合规清理 1 条无就诊记录的空患者档案'", sql)

    def test_dashboard_projects_can_delete_only_for_admin(self):
        seen = {}
        for role, dept in (("admin", ""), ("dept", "D01"), ("guest", "")):
            captured = []
            with patch.object(his_service, "query_pg_json", side_effect=lambda s: captured.append(s) or {}):
                his_service.build_his_dashboard({"username": role, "role": role, "dept_code": dept})
            seen[role] = captured[0]
        self.assertIn("NOT EXISTS (SELECT 1 FROM public.ods_mz_jsmxb m WHERE m.hzbh = pt.hzbh)) AS can_delete", seen["admin"])
        self.assertIn("FALSE AS can_delete", seen["dept"])
        self.assertIn("FALSE AS can_delete", seen["guest"])
        for role, sql in seen.items():
            with self.subTest(role=role):
                self.assertNotIn("id_card_hash", sql)
                expression = "'******************'" if role == "guest" else "pt.id_card_mask"
                self.assertIn(expression + " AS id_card_mask", sql)

    def test_exec_pg_extracts_clean_error_without_command_leak(self):
        fake = MagicMock(
            returncode=1,
            stderr="ERROR:  已存在相同姓名与手机号的患者档案(P20260001)，请勿重复建档\nCONTEXT:  PL/pgSQL function inline_code_block line 1 at RAISE\n",
        )
        with patch.object(db.subprocess, "run", return_value=fake):
            with self.assertRaises(ValueError) as ctx:
                db.exec_pg("BEGIN; COMMIT;")
        self.assertEqual(str(ctx.exception), "已存在相同姓名与手机号的患者档案(P20260001)，请勿重复建档")
        self.assertNotIn("docker", str(ctx.exception))


class EmpiDeleteHttpRbacTests(unittest.TestCase):
    def setUp(self):
        auth.SESSIONS.clear()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        auth.SESSIONS.clear()

    def _post(self, path, body, cookie=""):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _login(self, username, password):
        sid, _ = auth.authenticate(username, password)
        return f"session_id={sid}"

    def test_delete_route_enforces_rbac_and_returns_clean_errors(self):
        status, _ = self._post("/api/his/patients/delete", {"hzbh": "P20269999"})
        self.assertEqual(status, 401)

        cardio_cookie = self._login("cardio", "123456")
        status, _ = self._post("/api/his/patients/delete", {"hzbh": "P20269999"}, cardio_cookie)
        self.assertEqual(status, 403)

        guest_cookie = self._login("guest", "123456")
        status, _ = self._post("/api/his/patients/delete", {"hzbh": "P20269999"}, guest_cookie)
        self.assertEqual(status, 403)

        admin_cookie = self._login("admin", "admin123")
        with patch.object(his_service, "exec_pg") as mock_exec:
            status, payload = self._post("/api/his/patients/delete", {"hzbh": "P20269999"}, admin_cookie)
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"ok": True, "hzbh": "P20269999"})
            self.assertEqual(mock_exec.call_count, 1)

        with patch.object(
            his_service,
            "exec_pg",
            side_effect=ValueError("患者档案 P20260001 名下已有就诊、医嘱、发票或历史 ODS 记录，按医疗合规严禁物理删除"),
        ):
            status, payload = self._post("/api/his/patients/delete", {"hzbh": "P20260001"}, admin_cookie)
            self.assertEqual(status, 400)
            self.assertIn("严禁物理删除", payload["error"])


if __name__ == "__main__":
    unittest.main()
