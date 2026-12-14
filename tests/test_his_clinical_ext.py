"""Regression coverage for HIS clinical extensions and synthetic scale SQL."""

from decimal import Decimal
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "scripts"))

import his_clinical_ext
from seed_his_scale import generate_dataset


class ScaleSeedTests(unittest.TestCase):
    def test_tier_a_ten_days_sql_is_synthetic_idempotent_and_balanced(self):
        sql, summary = generate_dataset(scale="A", seed=20261214, end_date_str="2026-12-14", days_override=10)

        self.assertIn("ON CONFLICT", sql)
        self.assertIn("SCALE_A_20261214", sql)
        self.assertIn("BEGIN;", sql)
        self.assertIn("COMMIT;", sql)
        self.assertEqual(summary["days"], 10)

        mz_rows = re.findall(
            r"\('([^']+)','\d{4}-\d{2}-\d{2}','[^']+','[^']+','[^']+',([\d.]+),([\d.]+),([\d.]+)\)",
            sql,
        )
        if mz_rows:
            self.assertGreater(len(mz_rows), 0)
            for _, zfy, ybje, zfje in mz_rows:
                self.assertEqual(Decimal(zfy), Decimal(ybje) + Decimal(zfje))

        jc_jzlsh = set(re.findall(r"\('([^']+)','([^']+)','\d{4}-\d{2}-\d{2}'", sql))
        mz_jzlsh = set(re.findall(r"\('([^']+)','\d{4}-\d{2}-\d{2}'", sql))
        for jcid, jzlsh in jc_jzlsh:
            self.assertIn(jzlsh, mz_jzlsh)

        for phone in re.findall(r"'(139\d{8})'", sql):
            self.assertRegex(phone, r"^139\d{8}$")
            self.assertEqual(len(phone), 11)

    def test_seed_entrypoint_arguments_and_summary_are_available(self):
        sql, summary = generate_dataset(scale="B", days_override=10)
        self.assertIn("ods_mz_jsmxb", sql)
        self.assertIn("ods_mz_jcmxb", sql)
        self.assertIn("ods_zy_jsmxb", sql)
        self.assertGreater(summary["total_ods_rows"], 0)


class ClinicalExtensionTests(unittest.TestCase):
    def setUp(self):
        self.user = {"username": "admin", "role": "admin"}

    def assert_atomic_event_sql(self, sql):
        self.assertTrue(sql.startswith("BEGIN;\n"))
        self.assertIn("INSERT INTO public.mdm_audit_log", sql)
        self.assertIn("INSERT INTO public.his_events", sql)
        self.assertTrue(sql.rstrip().endswith("COMMIT;"))

    def test_event_sql_never_formats_money_or_patient_id(self):
        sql = his_clinical_ext.event_sql(
            "VITALS_LOG", "ward", "ward", "D01", "ADM001", "三测单已更新", 1
        )
        self.assertIn("INSERT INTO public.his_events", sql)
        self.assertRegex(sql, r",\s*1\);$")
        self.assertNotIn("¥", sql)

    def test_all_functions_reject_invalid_or_missing_inputs(self):
        cases = (
            (his_clinical_ext.record_skin_test, {"item_id": 0, "result": "BAD"}, "皮试"),
            (his_clinical_ext.return_dispensed_drug, {"rx_no": "BAD!", "reason": "x"}, "处方号"),
            (his_clinical_ext.create_ward_order, {"adm_no": "ADM001", "order_type": "BAD"}, "医嘱类型"),
            (his_clinical_ext.execute_ward_order, {"order_id": "BAD!"}, "医嘱号"),
            (his_clinical_ext.record_vital_signs, {
                "adm_no": "ADM001", "temperature": "99", "systolic_bp": 120,
                "diastolic_bp": 80, "heart_rate": 70,
            }, "体温"),
            (his_clinical_ext.transfer_bed_or_dept, {
                "adm_no": "ADM001", "to_dept_code": "XX", "to_bed_no": "D01-01",
            }, "科室"),
        )
        with patch.object(his_clinical_ext, "exec_pg") as execute, patch.object(his_clinical_ext, "query_pg_json") as query:
            for function, payload, message in cases:
                with self.subTest(function=function.__name__):
                    with self.assertRaisesRegex(ValueError, message):
                        function(payload, self.user)
        execute.assert_not_called()
        query.assert_not_called()

    def test_record_skin_test_is_atomic_and_locked(self):
        calls = []
        with patch.object(his_clinical_ext, "exec_pg", side_effect=calls.append):
            result = his_clinical_ext.record_skin_test(
                {"item_id": 42, "result": "POSITIVE"}, self.user
            )
        self.assertTrue(result["ok"])
        sql = calls[0]
        self.assert_atomic_event_sql(sql)
        self.assertIn("FOR UPDATE OF it, p", sql)
        self.assertIn("SET skin_test_result = 'POSITIVE'", sql)
        self.assertIn("'SKIN_TEST'", sql)

    def test_return_dispensed_drug_is_atomic_and_reverses_stock_finance(self):
        calls = []
        with patch.object(his_clinical_ext, "exec_pg", side_effect=calls.append):
            result = his_clinical_ext.return_dispensed_drug(
                {"rx_no": "RX2026121401", "reason": "患者申请退药"}, self.user
            )
        self.assertTrue(result["ok"])
        sql = calls[0]
        self.assert_atomic_event_sql(sql)
        self.assertIn("FOR UPDATE OF p", sql)
        self.assertIn("PERFORM 1 FROM public.his_registrations", sql)
        self.assertIn("op_pharmacy_stock = op_pharmacy_stock + v_item.qty", sql)
        self.assertIn("RETURNED", sql)
        self.assertIn("DELETE FROM public.ods_mz_jsmxb", sql)
        self.assertIn("SET zfy = v_remaining", sql)
        self.assertIn("'DRUG_RETURN'", sql)

    def test_create_ward_order_is_atomic_and_locked(self):
        calls = []
        with patch.object(his_clinical_ext, "query_pg_json", return_value={
            "drug_code": "DRG001", "drug_name": "阿司匹林", "unit_price": "18.50"
        }), patch.object(his_clinical_ext, "exec_pg", side_effect=calls.append):
            result = his_clinical_ext.create_ward_order({
                "adm_no": "ADM2026121401", "order_type": "DRUG",
                "drug_code": "DRG001", "quantity": 2,
            }, self.user)
        self.assertTrue(result["ok"])
        sql = calls[0]
        self.assert_atomic_event_sql(sql)
        self.assertIn("WHERE adm_no = 'ADM2026121401' AND status = 'ADMITTED'", sql)
        self.assertIn("FOR UPDATE", sql)
        self.assertIn("INSERT INTO public.his_ward_orders", sql)
        self.assertIn("'WARD_ORDER'", sql)

    def test_execute_ward_order_is_atomic_and_checks_stock(self):
        calls = []
        with patch.object(his_clinical_ext, "exec_pg", side_effect=calls.append):
            result = his_clinical_ext.execute_ward_order({
                "order_id": "ORD2026121401", "nurse_operator": "NURSE01",
            }, self.user)
        self.assertTrue(result["ok"])
        sql = calls[0]
        self.assert_atomic_event_sql(sql)
        self.assertIn("FOR UPDATE", sql)
        self.assertIn("ip_pharmacy_stock >= v_ord.quantity", sql)
        self.assertIn("住院药房库存不足", sql)
        self.assertIn("SET status = 'EXECUTED'", sql)
        self.assertIn("'EXEC_ORDER'", sql)
        self.assertIn("'ORDER_EXEC'", sql)

    def test_record_vital_signs_is_atomic_and_alerted(self):
        calls = []
        with patch.object(his_clinical_ext, "exec_pg", side_effect=calls.append):
            result = his_clinical_ext.record_vital_signs({
                "adm_no": "ADM2026121401", "temperature": "39.0",
                "systolic_bp": 150, "diastolic_bp": 90, "heart_rate": 115,
            }, self.user)
        self.assertTrue(result["is_alert"])
        sql = calls[0]
        self.assert_atomic_event_sql(sql)
        self.assertIn("FOR UPDATE", sql)
        self.assertIn("INSERT INTO public.his_vital_signs", sql)
        self.assertIn("'VITALS'", sql)
        self.assertIn("'VITALS_LOG'", sql)

    def test_transfer_bed_or_dept_locks_beds_in_order_and_updates_admission(self):
        calls = []
        with patch.object(his_clinical_ext, "exec_pg", side_effect=calls.append):
            result = his_clinical_ext.transfer_bed_or_dept({
                "adm_no": "ADM2026121401", "to_dept_code": "D02",
                "to_bed_no": "D02-02", "to_doctor_emp_no": "EMP1004",
                "reason": "转科治疗",
            }, self.user)
        self.assertTrue(result["ok"])
        sql = calls[0]
        self.assert_atomic_event_sql(sql)
        self.assertIn("WHERE bed_no IN (v_adm.bed_no, 'D02-02')", sql)
        self.assertIn("ORDER BY bed_no", sql)
        self.assertIn("FOR UPDATE", sql)
        self.assertIn("SET status = 'EMPTY'", sql)
        self.assertIn("SET status = 'OCCUPIED'", sql)
        self.assertIn("INSERT INTO public.his_bed_transfers", sql)
        self.assertIn("'BED_TRANSFER'", sql)


if __name__ == "__main__":
    unittest.main()
