"""Unit tests for per-invoice refund isolation and lock-then-compute inpatient discharge."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

import his_service


class BillingAndDischargeTests(unittest.TestCase):
    def test_pay_outpatient_invoice_binds_invoice_no_to_paid_items(self):
        user = {"username": "admin", "role": "admin"}
        exec_calls = []
        fake_ctx = {
            "reg": {
                "reg_no": "REG100", "hzbh": "P20260001", "dept_code": "D01",
                "dept_name": "心内科", "reg_fee": "25.00", "reg_date": "2026-12-09",
                "insurance_type": "01", "status": "TO_PAY",
            },
            "already_paid": 1,  # Split billing: second invoice for the same registration
            "unpaid_rx": [{"rx_no": "RX200", "total_amount": "53.50"}],
            "unpaid_labs": [{"lab_no": "LAB200", "item_name": "心肌酶谱", "fee": "120.00", "exec_dept_code": "D09", "exec_dept_name": "检验科"}],
        }
        with patch.object(his_service, "query_pg_json", return_value=fake_ctx), \
             patch.object(his_service, "exec_pg", side_effect=exec_calls.append):
            res = his_service.pay_outpatient_invoice({"reg_no": "REG100"}, user)

        self.assertTrue(res["ok"])
        self.assertEqual(res["total_amount"], "173.50")  # Does not re-charge reg_fee on 2nd invoice
        self.assertEqual(len(exec_calls), 1)
        sql = exec_calls[0]
        inv_no = res["invoice_no"]
        self.assertIn(f"SET pay_status = 'PAID', invoice_no = '{inv_no}'", sql)
        self.assertEqual(sql.count(f"invoice_no = '{inv_no}'"), 2)  # both prescriptions and lab orders

    def test_refund_outpatient_invoice_scopes_strictly_to_selected_invoice(self):
        user = {"username": "admin", "role": "admin"}
        queries = []
        exec_calls = []

        def fake_query(sql):
            queries.append(sql)
            return {
                "invoice_no": "INV200",
                "reg_no": "REG100",
                "status": "PAID",
                "ods_jzlsh": "HIS200",
                "dispensed_cnt": 0,
            }

        with patch.object(his_service, "query_pg_json", side_effect=fake_query), \
             patch.object(his_service, "exec_pg", side_effect=exec_calls.append):
            res = his_service.refund_outpatient_invoice({"invoice_no": "INV200"}, user)

        self.assertTrue(res["ok"])
        self.assertIn("WHERE p.invoice_no = i.invoice_no AND p.dispense_status = 'DISPENSED'", queries[0])
        sql = exec_calls[0]
        self.assertIn("WHERE invoice_no = 'INV200' AND dispense_status = 'DISPENSED'", sql)
        self.assertIn("UPDATE public.his_prescriptions SET pay_status = 'REFUNDED', dispense_status = 'CANCELLED' WHERE invoice_no = 'INV200' AND pay_status = 'PAID';", sql)
        self.assertIn("UPDATE public.his_lab_orders SET pay_status = 'REFUNDED' WHERE invoice_no = 'INV200' AND pay_status = 'PAID';", sql)
        self.assertIn("DELETE FROM public.ods_mz_jcmxb WHERE jzlsh = 'HIS200';", sql)
        self.assertIn("DELETE FROM public.ods_mz_jsmxb WHERE jzlsh = 'HIS200';", sql)
        # Must preserve registration status when another PAID invoice remains under the same reg_no
        self.assertIn("WHEN EXISTS (SELECT 1 FROM public.his_invoices WHERE reg_no = 'REG100' AND status = 'PAID') THEN 'DONE'", sql)
        self.assertIn("INSERT INTO public.mdm_audit_log", sql)

    def test_discharge_locks_and_computes_latest_fees_inside_single_transaction(self):
        user = {"username": "admin", "role": "admin"}
        events = []

        def fake_exec(sql):
            events.append(("exec", sql))

        def fake_query(sql):
            events.append(("query", sql))
            return {
                "ods_zylsh": "HZY999",
                "stay_days": 3,
                "total_fee": "3270.00",
                "insurance_pay": "2289.00",
                "self_pay": "981.00",
                "settle_type": "SETTLE_REFUND",
                "settle_amount": "5519.00",
            }

        with patch.object(his_service, "exec_pg", side_effect=fake_exec), \
             patch.object(his_service, "query_pg_json", side_effect=fake_query):
            res = his_service.discharge_patient({"adm_no": "ADM2026121401"}, user)

        # Must execute the locked transactional DO block FIRST (no pre-lock read outside transaction)
        self.assertEqual([kind for kind, _ in events], ["exec", "query"])
        tx_sql = events[0][1]
        self.assertIn("FOR UPDATE OF a, b;", tx_sql)
        self.assertIn("v_bed_fee := ROUND(v_rec.bed_fee_per_day * v_rec.stay_days, 2);", tx_sql)
        self.assertIn("v_total_fee := ROUND(v_rec.incurred_fee + v_bed_fee, 2);", tx_sql)
        self.assertIn("v_self_pay := ROUND(v_total_fee - v_ins_pay, 2);", tx_sql)
        self.assertIn("v_diff := ROUND(v_rec.deposit_total - v_self_pay, 2);", tx_sql)
        self.assertIn("INSERT INTO public.ods_zy_jsmxb", tx_sql)
        self.assertIn("INSERT INTO public.mdm_audit_log", tx_sql)
        self.assertEqual(res["total_fee"], "3270.00")
        self.assertEqual(res["settle_type"], "SETTLE_REFUND")
        self.assertEqual(res["settle_amount"], "5519.00")


if __name__ == "__main__":
    unittest.main()
