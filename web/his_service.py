"""Integrated Mini HIS business workflow service (strict RBAC + live ODS sync).

Covers the complete clinical & resource lifecycle:
  1. Patient Registration & Queue (门诊挂号)
  2. Outpatient Doctor Workstation & Electronic Prescriptions (医生工作站/电子处方)
  3. LIS Lab Order & Result Feedback (检验科回传)
  4. Cashier Pricing, Invoice & Refund -> real-time sync to ods_mz_jsmxb / ods_mz_jcmxb
  5. Pharmacy Dispensing & Drug Warehouse Transfer/Procurement (药房发药 + 药库调拨)
  6. Inpatient Admission, Deposit, Bed Matrix, Charge & Discharge -> real-time sync to ods_zy_jsmxb
"""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import re
import secrets

from db import audit_sql, exec_pg, query_pg_json, sql_escape
from his_clinical_ext import event_sql

DEPT_RE = re.compile(r"^D\d{2}$")
EMP_RE = re.compile(r"^[A-Za-z0-9_-]{3,20}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,24}$")
PHONE_11_RE = re.compile(r"^[0-9]{11}$")
ID_CARD_RE = re.compile(r"[0-9]{17}[0-9X]")
INSURANCE_RATES = {
    "01": Decimal("0.70"),  # 职工医保
    "02": Decimal("0.55"),  # 居民医保
    "03": Decimal("0.00"),  # 全自费
}
TRANSFER_TYPES = {"PROCURE_IN", "TO_OP_PHARMACY", "TO_IP_PHARMACY"}


def _money(val) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _split_insurance(total: Decimal, ins_type: str):
    rate = INSURANCE_RATES.get(ins_type, Decimal("0.00"))
    ins_pay = (total * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    self_pay = (total - ins_pay).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return ins_pay, self_pay


def _gen_id(prefix: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    suffix = secrets.token_hex(2).upper()
    return f"{prefix}{stamp[-8:]}{suffix}"


def _require_id(val, label: str) -> str:
    s = str(val or "").strip().upper()
    if not ID_RE.match(s):
        raise ValueError(f"非法的{label}")
    return s


def build_his_dashboard(user: dict):
    role = user["role"]
    dept = user.get("dept_code") or ""

    is_guest = role == "guest"
    is_dept = role == "dept"

    reg_scope = f"AND r.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    rx_scope = f"AND p.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    lab_scope = f"AND l.req_dept_code = '{sql_escape(dept)}'" if is_dept else ""
    inv_scope = f"AND i.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    bed_scope = f"WHERE b.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    adm_scope = f"AND a.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    doc_scope = f"AND e.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    dept_list_scope = f"AND d.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    icd_scope = f"AND ic.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    pkg_scope = f"AND pk.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    ord_scope = f"AND o.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    vital_scope = f"AND v.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    ret_scope = f"AND dr.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    evt_scope = f"AND ev.dept_code = '{sql_escape(dept)}'" if is_dept else ""
    evt_guest_filter = "AND ev.event_type NOT IN ('PAY_SYNC', 'REFUND', 'DRUG_RETURN', 'DEPOSIT')" if is_guest else ""

    hz_expr = "left(pt.hzbh, 1) || '***' || right(pt.hzbh, 2)" if is_guest else "pt.hzbh"
    raw_hz_expr = "pt.hzbh" if role == "admin" else "NULL::text"
    name_expr = "left(pt.patient_name, 1) || '**'" if is_guest else "pt.patient_name"
    phone_expr = "CASE WHEN length(pt.phone) >= 7 THEN left(pt.phone, 3) || '****' || right(pt.phone, 4) ELSE '****' END" if is_guest else "pt.phone"
    idcard_expr = "'******************'" if is_guest else "pt.id_card_mask"
    pts_scope = (
        f"WHERE (EXISTS (SELECT 1 FROM public.his_registrations r WHERE r.hzbh = pt.hzbh AND r.dept_code = '{sql_escape(dept)}') "
        f"OR EXISTS (SELECT 1 FROM public.his_admissions a WHERE a.hzbh = pt.hzbh AND a.dept_code = '{sql_escape(dept)}'))"
        if is_dept else ""
    )

    reg_fee_expr = "NULL::numeric" if is_guest else "r.reg_fee"
    rx_amt_expr = "NULL::numeric" if is_guest else "p.total_amount"
    item_price_expr = "NULL::numeric" if is_guest else "it.unit_price"
    item_sub_expr = "NULL::numeric" if is_guest else "it.subtotal"
    lab_fee_expr = "NULL::numeric" if is_guest else "l.fee"
    drug_price_expr = "NULL::numeric" if is_guest else "d.unit_price"
    bed_fee_expr = "NULL::numeric" if is_guest else "b.bed_fee_per_day"
    adm_dep_expr = "NULL::numeric" if is_guest else "a.deposit_total"
    adm_inc_expr = "NULL::numeric" if is_guest else "a.incurred_fee"
    adm_ins_expr = "NULL::numeric" if is_guest else "a.insurance_pay"
    adm_self_expr = "NULL::numeric" if is_guest else "a.self_pay"
    ord_fee_expr = "NULL::numeric" if is_guest else "o.fee"

    invoices_json = "'[]'::json" if is_guest else "COALESCE((SELECT json_agg(invs) FROM invs), '[]'::json)"
    dep_logs_json = "'[]'::json" if is_guest else "COALESCE((SELECT json_agg(dlogs) FROM dlogs), '[]'::json)"
    transfers_json = "'[]'::json" if is_guest else "COALESCE((SELECT json_agg(tfs) FROM tfs), '[]'::json)"
    drug_returns_json = "'[]'::json" if is_guest else "COALESCE((SELECT json_agg(dreturns) FROM dreturns), '[]'::json)"
    cashier_daily_json = "NULL::json" if is_guest else "(SELECT row_to_json(cdaily) FROM cdaily)"

    can_delete_expr = (
        "("
        "NOT EXISTS (SELECT 1 FROM public.his_registrations r WHERE r.hzbh = pt.hzbh) "
        "AND NOT EXISTS (SELECT 1 FROM public.his_admissions a WHERE a.hzbh = pt.hzbh) "
        "AND NOT EXISTS (SELECT 1 FROM public.his_prescriptions p WHERE p.hzbh = pt.hzbh) "
        "AND NOT EXISTS (SELECT 1 FROM public.his_lab_orders l WHERE l.hzbh = pt.hzbh) "
        "AND NOT EXISTS (SELECT 1 FROM public.his_invoices i WHERE i.hzbh = pt.hzbh) "
        "AND NOT EXISTS (SELECT 1 FROM public.his_ward_orders o WHERE o.hzbh = pt.hzbh) "
        "AND NOT EXISTS (SELECT 1 FROM public.his_vital_signs v WHERE v.hzbh = pt.hzbh) "
        "AND NOT EXISTS (SELECT 1 FROM public.ods_mz_jsmxb m WHERE m.hzbh = pt.hzbh)"
        ")"
        if role == "admin" else "FALSE"
    )

    sql = f"""
    WITH pts AS (
        SELECT
            {hz_expr} AS hzbh,
            {raw_hz_expr} AS raw_hzbh,
            {name_expr} AS patient_name,
            pt.gender,
            pt.age,
            {phone_expr} AS phone,
            pt.insurance_type,
            {idcard_expr} AS id_card_mask,
            {can_delete_expr} AS can_delete
        FROM public.his_patients pt
        {pts_scope}
        ORDER BY pt.created_at DESC, pt.hzbh
        LIMIT 50
    ),
    depts AS (
        SELECT d.dept_code, d.dept_name, d.dept_type
        FROM public.mdm_departments d
        WHERE d.status = 1 {dept_list_scope}
        ORDER BY d.dept_code
    ),
    docs AS (
        SELECT e.emp_no, e.emp_name, e.title, e.dept_code, d.dept_name
        FROM public.mdm_employees e
        JOIN public.mdm_departments d ON e.dept_code = d.dept_code
        WHERE e.status = 1 AND d.dept_type = '临床' {doc_scope}
        ORDER BY e.dept_code, e.emp_no
    ),
    regs AS (
        SELECT
            r.reg_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            pt.gender,
            pt.age,
            pt.insurance_type,
            r.dept_code,
            d.dept_name,
            r.doctor_emp_no,
            e.emp_name AS doctor_name,
            to_char(r.reg_date, 'YYYY-MM-DD') AS reg_date,
            {reg_fee_expr} AS reg_fee,
            COALESCE(r.chief_complaint, '') AS chief_complaint,
            COALESCE(r.diagnosis, '') AS diagnosis,
            r.need_admission,
            r.status,
            to_char(r.created_at, 'MM-DD HH24:MI') AS created_at
        FROM public.his_registrations r
        JOIN public.his_patients pt ON r.hzbh = pt.hzbh
        JOIN public.mdm_departments d ON r.dept_code = d.dept_code
        JOIN public.mdm_employees e ON r.doctor_emp_no = e.emp_no
        WHERE 1=1 {reg_scope}
        ORDER BY r.created_at DESC, r.reg_no DESC
        LIMIT 60
    ),
    rxs AS (
        SELECT
            p.rx_no,
            p.reg_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            p.dept_code,
            d.dept_name,
            p.doctor_emp_no,
            e.emp_name AS doctor_name,
            {rx_amt_expr} AS total_amount,
            p.pay_status,
            p.dispense_status,
            COALESCE(p.invoice_no, '') AS invoice_no,
            to_char(p.created_at, 'MM-DD HH24:MI') AS created_at,
            COALESCE((
                SELECT json_agg(json_build_object(
                    'item_id', it.item_id,
                    'drug_code', it.drug_code,
                    'drug_name', it.drug_name,
                    'unit_price', {item_price_expr},
                    'quantity', it.quantity,
                    'dosage', it.dosage,
                    'subtotal', {item_sub_expr},
                    'skin_test_required', it.skin_test_required,
                    'skin_test_result', it.skin_test_result
                ) ORDER BY it.item_id)
                FROM public.his_prescription_items it
                WHERE it.rx_no = p.rx_no
            ), '[]'::json) AS items
        FROM public.his_prescriptions p
        JOIN public.his_patients pt ON p.hzbh = pt.hzbh
        JOIN public.mdm_departments d ON p.dept_code = d.dept_code
        JOIN public.mdm_employees e ON p.doctor_emp_no = e.emp_no
        WHERE 1=1 {rx_scope}
        ORDER BY p.created_at DESC, p.rx_no DESC
        LIMIT 60
    ),
    labs AS (
        SELECT
            l.lab_no,
            l.reg_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            l.req_dept_code,
            d1.dept_name AS req_dept_name,
            l.exec_dept_code,
            d2.dept_name AS exec_dept_name,
            l.item_name,
            {lab_fee_expr} AS fee,
            l.pay_status,
            l.lab_status,
            COALESCE(l.result_summary, '') AS result_summary,
            l.is_critical,
            COALESCE(l.reporter, '') AS reporter,
            to_char(l.ordered_at, 'MM-DD HH24:MI') AS ordered_at,
            COALESCE(to_char(l.reported_at, 'MM-DD HH24:MI'), '-') AS reported_at
        FROM public.his_lab_orders l
        JOIN public.his_patients pt ON l.hzbh = pt.hzbh
        JOIN public.mdm_departments d1 ON l.req_dept_code = d1.dept_code
        JOIN public.mdm_departments d2 ON l.exec_dept_code = d2.dept_code
        WHERE 1=1 {lab_scope}
        ORDER BY CASE WHEN l.lab_status = 'ORDERED' THEN 0 ELSE 1 END, l.ordered_at DESC
        LIMIT 60
    ),
    invs AS (
        SELECT
            i.invoice_no,
            i.reg_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            i.dept_code,
            d.dept_name,
            i.total_amount,
            i.insurance_pay,
            i.self_pay,
            i.pay_method,
            i.status,
            i.cashier,
            COALESCE(i.ods_jzlsh, '') AS ods_jzlsh,
            to_char(i.created_at, 'YYYY-MM-DD HH24:MI') AS created_at
        FROM public.his_invoices i
        JOIN public.his_patients pt ON i.hzbh = pt.hzbh
        JOIN public.mdm_departments d ON i.dept_code = d.dept_code
        WHERE 1=1 {inv_scope}
        ORDER BY i.created_at DESC, i.invoice_no DESC
        LIMIT 50
    ),
    drugs AS (
        SELECT
            d.drug_code,
            d.drug_name,
            d.spec,
            d.unit,
            d.category,
            {drug_price_expr} AS unit_price,
            d.warehouse_stock,
            d.op_pharmacy_stock,
            d.ip_pharmacy_stock,
            d.min_stock_alert,
            d.skin_test_required,
            (d.op_pharmacy_stock < d.min_stock_alert OR d.ip_pharmacy_stock < d.min_stock_alert) AS low_stock_alert
        FROM public.his_drugs d
        WHERE d.status = 1
        ORDER BY (d.op_pharmacy_stock < d.min_stock_alert) DESC, d.drug_code
    ),
    tfs AS (
        SELECT
            t.transfer_id,
            t.drug_code,
            d.drug_name,
            t.transfer_type,
            t.quantity,
            t.operator,
            COALESCE(t.note, '') AS note,
            to_char(t.created_at, 'MM-DD HH24:MI') AS created_at
        FROM public.his_drug_transfers t
        JOIN public.his_drugs d ON t.drug_code = d.drug_code
        ORDER BY t.transfer_id DESC
        LIMIT 30
    ),
    beds AS (
        SELECT
            b.bed_no,
            b.dept_code,
            d.dept_name,
            b.ward_name,
            {bed_fee_expr} AS bed_fee_per_day,
            b.status,
            COALESCE(b.current_adm_no, '') AS current_adm_no
        FROM public.his_beds b
        JOIN public.mdm_departments d ON b.dept_code = d.dept_code
        {bed_scope}
        ORDER BY b.bed_no
    ),
    adms AS (
        SELECT
            a.adm_no,
            COALESCE(a.reg_no, '') AS reg_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            pt.insurance_type,
            a.dept_code,
            d.dept_name,
            a.doctor_emp_no,
            e.emp_name AS doctor_name,
            a.bed_no,
            a.diagnosis,
            to_char(a.admit_date, 'YYYY-MM-DD') AS admit_date,
            COALESCE(to_char(a.discharge_date, 'YYYY-MM-DD'), '-') AS discharge_date,
            {adm_dep_expr} AS deposit_total,
            {adm_inc_expr} AS incurred_fee,
            {adm_ins_expr} AS insurance_pay,
            {adm_self_expr} AS self_pay,
            a.status,
            COALESCE(a.ods_zylsh, '') AS ods_zylsh
        FROM public.his_admissions a
        JOIN public.his_patients pt ON a.hzbh = pt.hzbh
        JOIN public.mdm_departments d ON a.dept_code = d.dept_code
        JOIN public.mdm_employees e ON a.doctor_emp_no = e.emp_no
        WHERE 1=1 {adm_scope}
        ORDER BY CASE WHEN a.status = 'ADMITTED' THEN 0 ELSE 1 END, a.created_at DESC
        LIMIT 40
    ),
    dlogs AS (
        SELECT
            dl.log_id,
            dl.adm_no,
            dl.log_type,
            dl.amount,
            dl.operator,
            COALESCE(dl.note, '') AS note,
            to_char(dl.created_at, 'MM-DD HH24:MI') AS created_at
        FROM public.his_deposit_logs dl
        JOIN public.his_admissions a ON dl.adm_no = a.adm_no
        WHERE 1=1 {adm_scope}
        ORDER BY dl.log_id DESC
        LIMIT 30
    ),
    icds AS (
        SELECT ic.icd_code, ic.icd_name, ic.dept_code, ic.category
        FROM public.his_icd_dict ic
        WHERE ic.is_common = 1 {icd_scope}
        ORDER BY ic.dept_code, ic.icd_code
    ),
    pkgs AS (
        SELECT
            pk.pkg_code,
            pk.pkg_name,
            pk.dept_code,
            COALESCE(pk.icd_code, '') AS icd_code,
            COALESCE(pk.description, '') AS description,
            COALESCE((
                SELECT json_agg(json_build_object(
                    'drug_code', pi.drug_code,
                    'drug_name', dr.drug_name,
                    'default_qty', pi.default_qty,
                    'default_dosage', pi.default_dosage,
                    'skin_test_required', dr.skin_test_required
                ) ORDER BY pi.pkg_item_id)
                FROM public.his_rx_package_items pi
                JOIN public.his_drugs dr ON dr.drug_code = pi.drug_code
                WHERE pi.pkg_code = pk.pkg_code
            ), '[]'::json) AS items
        FROM public.his_rx_packages pk
        WHERE pk.status = 1 {pkg_scope}
        ORDER BY pk.dept_code, pk.pkg_code
    ),
    worders AS (
        SELECT
            o.order_id,
            o.adm_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            o.dept_code,
            d.dept_name,
            o.order_type,
            COALESCE(o.drug_code, '') AS drug_code,
            o.item_name,
            o.quantity,
            COALESCE(o.dosage, '') AS dosage,
            {ord_fee_expr} AS fee,
            o.status,
            e.emp_name AS doctor_name,
            COALESCE(o.nurse_operator, '') AS nurse_operator,
            to_char(o.ordered_at, 'MM-DD HH24:MI') AS ordered_at,
            COALESCE(to_char(o.executed_at, 'MM-DD HH24:MI'), '-') AS executed_at
        FROM public.his_ward_orders o
        JOIN public.his_patients pt ON o.hzbh = pt.hzbh
        JOIN public.mdm_departments d ON o.dept_code = d.dept_code
        JOIN public.mdm_employees e ON o.doctor_emp_no = e.emp_no
        WHERE 1=1 {ord_scope}
        ORDER BY CASE WHEN o.status = 'PENDING' THEN 0 ELSE 1 END, o.ordered_at DESC
        LIMIT 60
    ),
    vitals AS (
        SELECT
            v.vital_id,
            v.adm_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            v.dept_code,
            to_char(v.recorded_at, 'MM-DD HH24:MI') AS recorded_at,
            v.temperature,
            v.systolic_bp,
            v.diastolic_bp,
            v.heart_rate,
            v.recorder,
            COALESCE(v.note, '') AS note
        FROM public.his_vital_signs v
        JOIN public.his_patients pt ON v.hzbh = pt.hzbh
        WHERE 1=1 {vital_scope}
        ORDER BY v.recorded_at DESC, v.vital_id DESC
        LIMIT 120
    ),
    dreturns AS (
        SELECT
            dr.return_id,
            dr.rx_no,
            COALESCE(dr.invoice_no, '') AS invoice_no,
            dr.reg_no,
            dr.dept_code,
            d.dept_name,
            dr.reason,
            dr.refund_amount,
            dr.operator,
            to_char(dr.created_at, 'MM-DD HH24:MI') AS created_at
        FROM public.his_drug_returns dr
        JOIN public.mdm_departments d ON dr.dept_code = d.dept_code
        WHERE 1=1 {ret_scope}
        ORDER BY dr.return_id DESC
        LIMIT 30
    ),
    btransfers AS (
        SELECT
            bt.transfer_id,
            bt.adm_no,
            {hz_expr} AS hzbh,
            {name_expr} AS patient_name,
            bt.from_dept_code,
            bt.from_bed_no,
            bt.to_dept_code,
            bt.to_bed_no,
            bt.reason,
            bt.operator,
            to_char(bt.created_at, 'MM-DD HH24:MI') AS created_at
        FROM public.his_bed_transfers bt
        JOIN public.his_admissions a ON bt.adm_no = a.adm_no
        JOIN public.his_patients pt ON a.hzbh = pt.hzbh
        WHERE 1=1 {adm_scope}
        ORDER BY bt.transfer_id DESC
        LIMIT 30
    ),
    cdaily AS (
        SELECT
            to_char(CURRENT_DATE, 'YYYY-MM-DD') AS biz_date,
            COALESCE((SELECT COUNT(*) FROM public.his_invoices i WHERE i.created_at::date = CURRENT_DATE AND i.status = 'PAID' {inv_scope}), 0) AS paid_count,
            COALESCE((SELECT SUM(i.total_amount) FROM public.his_invoices i WHERE i.created_at::date = CURRENT_DATE AND i.status = 'PAID' {inv_scope}), 0) AS gross_amount,
            COALESCE((SELECT SUM(i.insurance_pay) FROM public.his_invoices i WHERE i.created_at::date = CURRENT_DATE AND i.status = 'PAID' {inv_scope}), 0) AS insurance_amount,
            COALESCE((SELECT SUM(i.self_pay) FROM public.his_invoices i WHERE i.created_at::date = CURRENT_DATE AND i.status = 'PAID' {inv_scope}), 0) AS self_pay_amount,
            COALESCE((SELECT COUNT(*) FROM public.his_invoices i WHERE i.created_at::date = CURRENT_DATE AND i.status = 'REFUNDED' {inv_scope}), 0) AS refund_count,
            COALESCE((SELECT SUM(i.total_amount) FROM public.his_invoices i WHERE i.created_at::date = CURRENT_DATE AND i.status = 'REFUNDED' {inv_scope}), 0) AS refund_amount,
            COALESCE((SELECT COUNT(*) FROM public.his_drug_returns dr WHERE dr.created_at::date = CURRENT_DATE {ret_scope}), 0) AS return_count,
            COALESCE((SELECT SUM(dr.refund_amount) FROM public.his_drug_returns dr WHERE dr.created_at::date = CURRENT_DATE {ret_scope}), 0) AS return_amount
    ),
    levents AS (
        SELECT
            ev.event_id,
            ev.event_type,
            ev.source_module,
            ev.target_module,
            ev.dept_code,
            ev.entity_id,
            ev.summary,
            ev.is_alert,
            to_char(ev.created_at, 'MM-DD HH24:MI:SS') AS created_at
        FROM public.his_events ev
        WHERE 1=1 {evt_scope} {evt_guest_filter}
        ORDER BY ev.event_id DESC
        LIMIT 20
    )
    SELECT json_build_object(
        'role', '{role}',
        'can_edit', {'true' if role == 'admin' else 'false'},
        'masked', {'true' if is_guest else 'false'},
        'locked_dept', '{sql_escape(dept)}',
        'summary', json_build_object(
            'waiting_count', (SELECT COUNT(*) FROM regs WHERE status IN ('WAITING', 'IN_CONSULT')),
            'pending_labs', (SELECT COUNT(*) FROM labs WHERE lab_status = 'ORDERED'),
            'critical_labs', (SELECT COUNT(*) FROM labs WHERE is_critical = 1),
            'to_pay_count', (SELECT COUNT(*) FROM regs WHERE status = 'TO_PAY'),
            'to_dispense_count', (SELECT COUNT(*) FROM rxs WHERE pay_status = 'PAID' AND dispense_status = 'PENDING'),
            'pending_skin_tests', (
                SELECT COUNT(*) FROM public.his_prescription_items it
                JOIN public.his_prescriptions p ON p.rx_no = it.rx_no
                WHERE p.pay_status = 'PAID' AND p.dispense_status = 'PENDING'
                  AND it.skin_test_required = 1 AND it.skin_test_result <> 'NEGATIVE' {rx_scope}
            ),
            'low_stock_drugs', (SELECT COUNT(*) FROM drugs WHERE low_stock_alert),
            'occupied_beds', (SELECT COUNT(*) FROM beds WHERE status = 'OCCUPIED'),
            'total_beds', (SELECT COUNT(*) FROM beds),
            'pending_ward_orders', (SELECT COUNT(*) FROM worders WHERE status = 'PENDING')
        ),
        'patients', COALESCE((SELECT json_agg(pts) FROM pts), '[]'::json),
        'departments', COALESCE((SELECT json_agg(depts) FROM depts), '[]'::json),
        'doctors', COALESCE((SELECT json_agg(docs) FROM docs), '[]'::json),
        'registrations', COALESCE((SELECT json_agg(regs) FROM regs), '[]'::json),
        'prescriptions', COALESCE((SELECT json_agg(rxs) FROM rxs), '[]'::json),
        'lab_orders', COALESCE((SELECT json_agg(labs) FROM labs), '[]'::json),
        'invoices', {invoices_json},
        'drugs', COALESCE((SELECT json_agg(drugs) FROM drugs), '[]'::json),
        'transfers', {transfers_json},
        'beds', COALESCE((SELECT json_agg(beds) FROM beds), '[]'::json),
        'admissions', COALESCE((SELECT json_agg(adms) FROM adms), '[]'::json),
        'deposit_logs', {dep_logs_json},
        'icd_dict', COALESCE((SELECT json_agg(icds) FROM icds), '[]'::json),
        'rx_packages', COALESCE((SELECT json_agg(pkgs) FROM pkgs), '[]'::json),
        'ward_orders', COALESCE((SELECT json_agg(worders) FROM worders), '[]'::json),
        'vitals', COALESCE((SELECT json_agg(vitals) FROM vitals), '[]'::json),
        'drug_returns', {drug_returns_json},
        'bed_transfers', COALESCE((SELECT json_agg(btransfers) FROM btransfers), '[]'::json),
        'cashier_daily_summary', {cashier_daily_json},
        'live_events', COALESCE((SELECT json_agg(levents) FROM levents), '[]'::json)
    );
    """
    return query_pg_json(sql)


def create_patient(payload: dict, user: dict):
    name = str(payload.get("patient_name", "")).strip()
    gender = str(payload.get("gender", "男")).strip()
    phone = str(payload.get("phone", "")).strip()
    ins_type = str(payload.get("insurance_type", "01")).strip()
    raw_card = payload.get("id_card")
    id_card = str(raw_card).strip().upper() if raw_card is not None else ""
    if id_card and not ID_CARD_RE.fullmatch(id_card):
        raise ValueError("请填写合法的18位模拟证件号（17位数字+数字或X）")
    try:
        age = int(payload.get("age", 30))
    except Exception:
        age = -1
    if not name or gender not in ("男", "女") or not (0 <= age <= 120) or not PHONE_11_RE.match(phone) or ins_type not in INSURANCE_RATES:
        raise ValueError("请填写合法的患者姓名、性别、年龄(0-120)、11位手机号及医保类型")
    hzbh = str(payload.get("hzbh", "")).strip().upper() or _gen_id("P")
    if not ID_RE.match(hzbh):
        raise ValueError("非法患者号")
    id_mask = f"310101{max(1920, 2026 - age)}****{phone[-4:]}"
    hash_sql = "NULL"
    card_lock = ""
    card_check = ""
    if id_card:
        if id_card in name.upper() or id_card in hzbh:
            raise ValueError("证件号只能填写在模拟证件号栏")
        id_hash = sha256(f"empi-sim-id:{id_card}".encode("utf-8")).hexdigest()
        id_mask = f"{id_card[:6]}********{id_card[-4:]}"
        hash_sql = f"'{id_hash}'"
        # Always acquire the name/phone lock first. The two-key lock uses a
        # separate namespace from the existing single-key lock.
        card_lock = f"PERFORM pg_advisory_xact_lock(hashtext('his_patient_id_card'), hashtext('{id_hash}')); "
        card_check = (
            "SELECT hzbh INTO v_dup FROM public.his_patients "
            f"WHERE id_card_hash = '{id_hash}'; "
            "IF FOUND THEN "
            "RAISE EXCEPTION '已存在相同证件号的患者档案(%)，无论姓名或手机号是否修改均不可重复建档，请直接在患者档案库核对并挂号', v_dup; "
            "END IF; "
        )
    name_esc = sql_escape(name)
    hzbh_esc = sql_escape(hzbh)
    block = (
        "DECLARE v_dup VARCHAR(20); BEGIN "
        f"PERFORM pg_advisory_xact_lock(hashtext('his_patient_dedupe:{name_esc}:{phone}')); "
        + card_lock + card_check
        + "SELECT hzbh INTO v_dup FROM public.his_patients "
        f"WHERE patient_name = '{name_esc}' AND phone = '{phone}' "
        "ORDER BY created_at ASC, hzbh ASC LIMIT 1; "
        "IF v_dup IS NOT NULL THEN "
        "RAISE EXCEPTION '已存在相同姓名与手机号的患者档案(%)，请勿重复建档，可直接在患者档案库为其挂号', v_dup; "
        "END IF; "
        "INSERT INTO public.his_patients (hzbh, patient_name, gender, age, phone, insurance_type, id_card_mask, id_card_hash) "
        f"VALUES ('{hzbh_esc}', '{name_esc}', '{gender}', {age}, '{phone}', '{ins_type}', '{id_mask}', {hash_sql}); "
        "END"
    )
    delimiter = "$$"
    while delimiter in block:
        delimiter = f"$empi_{secrets.token_hex(8)}$"
    audit_detail = f"{gender}，{age}岁，医保{ins_type}"
    if id_card:
        audit_detail += f"，证件 {id_mask}"
    sql = (
        f"BEGIN;\nDO {delimiter} {block} {delimiter};\n"
        + audit_sql(user["username"], "CREATE", "HIS_PATIENT", hzbh, "-", audit_detail) + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True, "hzbh": hzbh}


def delete_empty_patient(payload: dict, user: dict):
    hzbh = _require_id(payload.get("hzbh"), "患者号")
    hzbh_esc = sql_escape(hzbh)
    op_esc = sql_escape(user["username"])
    sql = (
        "BEGIN;\n"
        "DO $$ DECLARE v_name VARCHAR(50); v_phone VARCHAR(20); BEGIN "
        "SELECT patient_name, phone INTO v_name, v_phone "
        f"FROM public.his_patients WHERE hzbh = '{hzbh_esc}' FOR UPDATE; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '未找到患者档案: %', '{hzbh_esc}'; END IF; "
        "IF EXISTS (SELECT 1 FROM public.his_registrations WHERE hzbh = '" + hzbh_esc + "') "
        "OR EXISTS (SELECT 1 FROM public.his_admissions WHERE hzbh = '" + hzbh_esc + "') "
        "OR EXISTS (SELECT 1 FROM public.his_prescriptions WHERE hzbh = '" + hzbh_esc + "') "
        "OR EXISTS (SELECT 1 FROM public.his_lab_orders WHERE hzbh = '" + hzbh_esc + "') "
        "OR EXISTS (SELECT 1 FROM public.his_invoices WHERE hzbh = '" + hzbh_esc + "') "
        "OR EXISTS (SELECT 1 FROM public.his_ward_orders WHERE hzbh = '" + hzbh_esc + "') "
        "OR EXISTS (SELECT 1 FROM public.his_vital_signs WHERE hzbh = '" + hzbh_esc + "') "
        "OR EXISTS (SELECT 1 FROM public.ods_mz_jsmxb WHERE hzbh = '" + hzbh_esc + "') THEN "
        f"RAISE EXCEPTION '患者档案 % 名下已有就诊、医嘱、发票或历史 ODS 记录，按医疗合规严禁物理删除', '{hzbh_esc}'; "
        "END IF; "
        f"DELETE FROM public.his_patients WHERE hzbh = '{hzbh_esc}'; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '患者档案已被其他操作变更: %', '{hzbh_esc}'; END IF; "
        "INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value) "
        f"VALUES ('{op_esc}', 'DELETE_EMPTY', 'HIS_PATIENT', '{hzbh_esc}', v_name || '(' || v_phone || ',0就诊空档)', '已清理空档案'); "
        "INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert) "
        f"VALUES ('PATIENT_DELETE', 'reg', 'reg', 'ALL', '{hzbh_esc}', '门诊建档处已合规清理 1 条无就诊记录的空患者档案', 0); "
        "END $$;\n"
        "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True, "hzbh": hzbh}


def create_registration(payload: dict, user: dict):
    hzbh = _require_id(payload.get("hzbh"), "患者号")
    dept_code = str(payload.get("dept_code", "")).strip().upper()
    doctor_emp_no = str(payload.get("doctor_emp_no", "")).strip().upper()
    chief = str(payload.get("chief_complaint", "")).strip() or "常规门诊咨询"
    try:
        reg_fee = _money(payload.get("reg_fee", "20.00"))
    except Exception:
        raise ValueError("非法挂号费")
    if not DEPT_RE.match(dept_code) or not EMP_RE.match(doctor_emp_no) or reg_fee < 0:
        raise ValueError("请填写合法的科室、医生及挂号费")
    reg_no = _gen_id("REG")
    sql = (
        "BEGIN;\n"
        "INSERT INTO public.his_registrations "
        "(reg_no, hzbh, dept_code, doctor_emp_no, reg_date, reg_fee, chief_complaint, status) "
        f"VALUES ('{reg_no}', '{sql_escape(hzbh)}', '{dept_code}', '{sql_escape(doctor_emp_no)}', "
        f"CURRENT_DATE, {reg_fee}, '{sql_escape(chief)}', 'WAITING');\n"
        + audit_sql(user["username"], "REGISTER", "HIS_REG", reg_no, "-", f"{hzbh}->{dept_code}/{doctor_emp_no}") + "\n"
        + event_sql("REG_CREATE", "reg", "doc", dept_code, reg_no, f"门诊挂号完成({dept_code})，患者已进入医生站候诊队列") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True, "reg_no": reg_no}


def save_consultation(payload: dict, user: dict):
    reg_no = _require_id(payload.get("reg_no"), "挂号单号")
    chief = str(payload.get("chief_complaint", "")).strip()
    diagnosis = str(payload.get("diagnosis", "")).strip()
    need_adm = 1 if payload.get("need_admission") else 0
    if not diagnosis:
        raise ValueError("请填写临床诊断")
    evt_target = "ward" if need_adm else "doc"
    evt_msg = "医生已开具住院证，已推送至住院处待分配床位" if need_adm else "医生已更新门诊接诊诊断"
    sql = (
        "BEGIN;\n"
        "DO $$ DECLARE v_dept VARCHAR(10); BEGIN "
        "UPDATE public.his_registrations "
        f"SET chief_complaint = CASE WHEN '{sql_escape(chief)}' <> '' THEN '{sql_escape(chief)}' ELSE chief_complaint END, "
        f"    diagnosis = '{sql_escape(diagnosis)}', "
        f"    need_admission = {need_adm}, "
        "    status = CASE WHEN status = 'WAITING' THEN 'IN_CONSULT' ELSE status END, "
        "    updated_at = NOW() "
        f"WHERE reg_no = '{sql_escape(reg_no)}' RETURNING dept_code INTO v_dept; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '未找到挂号单: %', '{sql_escape(reg_no)}'; END IF; "
        "INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert) "
        f"VALUES ('CONSULT', 'doc', '{evt_target}', v_dept, '{sql_escape(reg_no)}', '{sql_escape(evt_msg)}', {need_adm}); "
        "END $$;\n"
        + audit_sql(user["username"], "CONSULT", "HIS_REG", reg_no, "-", f"诊断:{diagnosis},住院证:{need_adm}") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def create_lab_order(payload: dict, user: dict):
    reg_no = _require_id(payload.get("reg_no"), "挂号单号")
    item_name = str(payload.get("item_name", "")).strip()
    exec_dept = str(payload.get("exec_dept_code", "D09")).strip().upper()
    try:
        fee = _money(payload.get("fee", "80.00"))
    except Exception:
        raise ValueError("非法检验费用")
    if not item_name or not DEPT_RE.match(exec_dept) or fee < 0:
        raise ValueError("请填写合法的检验项目、执行科室及费用")

    reg = query_pg_json(
        f"SELECT row_to_json(r) FROM (SELECT reg_no, hzbh, dept_code FROM public.his_registrations WHERE reg_no = '{sql_escape(reg_no)}') r;"
    )
    if not reg:
        raise ValueError("未找到对应挂号单")

    lab_no = _gen_id("LAB")
    sql = (
        "BEGIN;\n"
        "INSERT INTO public.his_lab_orders "
        "(lab_no, reg_no, hzbh, req_dept_code, exec_dept_code, item_name, fee, pay_status, lab_status) "
        f"VALUES ('{lab_no}', '{sql_escape(reg_no)}', '{sql_escape(reg['hzbh'])}', '{sql_escape(reg['dept_code'])}', "
        f"'{exec_dept}', '{sql_escape(item_name)}', {fee}, 'UNPAID', 'ORDERED');\n"
        f"UPDATE public.his_registrations SET status = CASE WHEN status = 'WAITING' THEN 'IN_CONSULT' ELSE status END, updated_at = NOW() WHERE reg_no = '{sql_escape(reg_no)}';\n"
        + audit_sql(user["username"], "ORDER_LAB", "HIS_LAB", lab_no, "-", f"{reg_no}:{item_name}({fee}元)") + "\n"
        + event_sql("LAB_ORDER", "doc", "lab", reg["dept_code"], lab_no, f"临床医生下达检验/检查申请({item_name})，已发往医技科") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True, "lab_no": lab_no}


def report_lab_order(payload: dict, user: dict):
    lab_no = _require_id(payload.get("lab_no"), "检验单号")
    result_summary = str(payload.get("result_summary", "")).strip()
    is_critical = 1 if payload.get("is_critical") else 0
    reporter = str(payload.get("reporter", "")).strip() or user["username"]
    if not result_summary:
        raise ValueError("请填写检验结果与报告结论")
    evt_type = "LAB_CRITICAL" if is_critical else "LAB_REPORT"
    evt_msg = "检验科回传危急值报告，请接诊医生立即查阅处理" if is_critical else "检验科已回传化验报告，医生工作站可实时查看"
    sql = (
        "BEGIN;\n"
        "DO $$ DECLARE v_dept VARCHAR(10); BEGIN "
        "UPDATE public.his_lab_orders "
        f"SET lab_status = 'COMPLETED', result_summary = '{sql_escape(result_summary)}', "
        f"    is_critical = {is_critical}, reporter = '{sql_escape(reporter)}', reported_at = NOW() "
        f"WHERE lab_no = '{sql_escape(lab_no)}' RETURNING req_dept_code INTO v_dept; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '未找到检验单: %', '{sql_escape(lab_no)}'; END IF; "
        "INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert) "
        f"VALUES ('{evt_type}', 'lab', 'doc', v_dept, '{sql_escape(lab_no)}', '{sql_escape(evt_msg)}', {is_critical}); "
        "END $$;\n"
        + audit_sql(user["username"], "REPORT_LAB", "HIS_LAB", lab_no, "ORDERED", f"COMPLETED(危急值={is_critical})") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def create_prescription(payload: dict, user: dict):
    reg_no = _require_id(payload.get("reg_no"), "挂号单号")
    items = payload.get("items") or []
    if not isinstance(items, list) or not items:
        raise ValueError("电子处方至少需要包含 1 种药品")

    reg = query_pg_json(
        f"SELECT row_to_json(r) FROM (SELECT reg_no, hzbh, dept_code, doctor_emp_no FROM public.his_registrations WHERE reg_no = '{sql_escape(reg_no)}') r;"
    )
    if not reg:
        raise ValueError("未找到对应挂号单")

    drug_codes = []
    parsed_items = []
    for raw in items:
        code = _require_id(raw.get("drug_code"), "药品编码")
        try:
            qty = int(raw.get("quantity", 1))
        except Exception:
            qty = 0
        dosage = str(raw.get("dosage", "每日1次，每次1粒")).strip() or "遵医嘱"
        if qty <= 0 or qty > 50:
            raise ValueError("药品数量必须在 1~50 之间")
        drug_codes.append(code)
        parsed_items.append((code, qty, dosage))

    in_clause = ",".join(f"'{sql_escape(c)}'" for c in set(drug_codes))
    drug_rows = query_pg_json(
        f"SELECT COALESCE(json_agg(d), '[]'::json) FROM (SELECT drug_code, drug_name, unit_price, COALESCE(skin_test_required, 0) AS skin_test_required FROM public.his_drugs WHERE status = 1 AND drug_code IN ({in_clause})) d;"
    )
    drug_map = {r["drug_code"]: r for r in drug_rows}

    total_amt = Decimal("0.00")
    item_sqls = []
    has_skin_test = False
    rx_no = _gen_id("RX")
    for code, qty, dosage in parsed_items:
        d = drug_map.get(code)
        if not d:
            raise ValueError(f"药品不存在或已停用：{code}")
        price = _money(d["unit_price"])
        sub = _money(price * qty)
        total_amt += sub
        st_req = 1 if int(d.get("skin_test_required", 0) or 0) == 1 else 0
        st_res = "PENDING" if st_req else "NONE"
        if st_req:
            has_skin_test = True
        item_sqls.append(
            "INSERT INTO public.his_prescription_items (rx_no, drug_code, drug_name, unit_price, quantity, dosage, subtotal, skin_test_required, skin_test_result) "
            f"VALUES ('{rx_no}', '{sql_escape(code)}', '{sql_escape(d['drug_name'])}', {price}, {qty}, '{sql_escape(dosage)}', {sub}, {st_req}, '{st_res}');"
        )

    rx_evt_msg = "医生签发电子处方(含需皮试抗菌药)，已实时推送至收费处" if has_skin_test else "医生签发电子处方，已实时推送至收费处待划价"
    sql = (
        "BEGIN;\n"
        "INSERT INTO public.his_prescriptions (rx_no, reg_no, hzbh, dept_code, doctor_emp_no, total_amount, pay_status, dispense_status) "
        f"VALUES ('{rx_no}', '{sql_escape(reg_no)}', '{sql_escape(reg['hzbh'])}', '{sql_escape(reg['dept_code'])}', "
        f"'{sql_escape(reg['doctor_emp_no'])}', {total_amt}, 'UNPAID', 'PENDING');\n"
        + "\n".join(item_sqls) + "\n"
        f"UPDATE public.his_registrations SET status = 'TO_PAY', updated_at = NOW() WHERE reg_no = '{sql_escape(reg_no)}';\n"
        + audit_sql(user["username"], "PRESCRIBE", "HIS_RX", rx_no, "-", f"{reg_no} 共{len(parsed_items)}药 合计{total_amt}元") + "\n"
        + event_sql("RX_CREATE", "doc", "pay", reg["dept_code"], rx_no, rx_evt_msg, 1 if has_skin_test else 0) + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True, "rx_no": rx_no, "total_amount": str(total_amt)}


def pay_outpatient_invoice(payload: dict, user: dict):
    reg_no = _require_id(payload.get("reg_no"), "挂号单号")
    pay_method = str(payload.get("pay_method", "医保+扫码")).strip() or "医保+扫码"

    ctx = query_pg_json(f"""
        SELECT json_build_object(
            'reg', (
                SELECT row_to_json(r) FROM (
                    SELECT r.reg_no, r.hzbh, r.dept_code, d.dept_name, r.reg_fee,
                           to_char(r.reg_date, 'YYYY-MM-DD') AS reg_date,
                           pt.insurance_type, r.status
                    FROM public.his_registrations r
                    JOIN public.his_patients pt ON r.hzbh = pt.hzbh
                    JOIN public.mdm_departments d ON r.dept_code = d.dept_code
                    WHERE r.reg_no = '{sql_escape(reg_no)}'
                ) r
            ),
            'already_paid', (SELECT COUNT(*) FROM public.his_invoices WHERE reg_no = '{sql_escape(reg_no)}' AND status = 'PAID'),
            'unpaid_rx', COALESCE((
                SELECT json_agg(p) FROM (
                    SELECT rx_no, total_amount FROM public.his_prescriptions
                    WHERE reg_no = '{sql_escape(reg_no)}' AND pay_status = 'UNPAID'
                ) p
            ), '[]'::json),
            'unpaid_labs', COALESCE((
                SELECT json_agg(l) FROM (
                    SELECT l.lab_no, l.item_name, l.fee, l.exec_dept_code, d.dept_name AS exec_dept_name
                    FROM public.his_lab_orders l
                    JOIN public.mdm_departments d ON l.exec_dept_code = d.dept_code
                    WHERE l.reg_no = '{sql_escape(reg_no)}' AND l.pay_status = 'UNPAID'
                ) l
            ), '[]'::json)
        );
    """)
    reg = ctx.get("reg")
    if not reg:
        raise ValueError("未找到对应挂号单")

    unpaid_rx = ctx.get("unpaid_rx") or []
    unpaid_labs = ctx.get("unpaid_labs") or []
    include_reg_fee = ctx.get("already_paid", 0) == 0

    total = Decimal("0.00")
    if include_reg_fee:
        total += _money(reg["reg_fee"])
    for rx in unpaid_rx:
        total += _money(rx["total_amount"])
    for lb in unpaid_labs:
        total += _money(lb["fee"])

    if total <= 0:
        raise ValueError("该挂号单当前无待缴费项目")

    ins_pay, self_pay = _split_insurance(total, reg["insurance_type"])
    invoice_no = _gen_id("INV")
    ods_jzlsh = _gen_id("HIS")
    next_status = "TO_DISPENSE" if unpaid_rx else "DONE"

    rx_nos = [sql_escape(rx["rx_no"]) for rx in unpaid_rx]
    lab_nos = [sql_escape(lb["lab_no"]) for lb in unpaid_labs]

    guard_parts = [
        f"PERFORM 1 FROM public.his_registrations WHERE reg_no = '{sql_escape(reg_no)}' FOR UPDATE;",
        f"IF NOT FOUND THEN RAISE EXCEPTION '未找到对应挂号单: %', '{sql_escape(reg_no)}'; END IF;",
    ]
    if include_reg_fee:
        guard_parts.append(
            f"IF EXISTS (SELECT 1 FROM public.his_invoices WHERE reg_no = '{sql_escape(reg_no)}' AND status = 'PAID') "
            "THEN RAISE EXCEPTION '该挂号单已完成收费，禁止重复开票'; END IF;"
        )
    if rx_nos:
        rx_in = ",".join(f"'{x}'" for x in rx_nos)
        guard_parts.append(
            f"UPDATE public.his_prescriptions SET pay_status = 'PAID', invoice_no = '{invoice_no}' "
            f"WHERE reg_no = '{sql_escape(reg_no)}' AND rx_no IN ({rx_in}) AND pay_status = 'UNPAID'; "
            f"GET DIAGNOSTICS v_cnt = ROW_COUNT; "
            f"IF v_cnt <> {len(rx_nos)} THEN RAISE EXCEPTION '处方缴费状态已变更，禁止重复收费'; END IF;"
        )
    if lab_nos:
        lab_in = ",".join(f"'{x}'" for x in lab_nos)
        guard_parts.append(
            f"UPDATE public.his_lab_orders SET pay_status = 'PAID', invoice_no = '{invoice_no}' "
            f"WHERE reg_no = '{sql_escape(reg_no)}' AND lab_no IN ({lab_in}) AND pay_status = 'UNPAID'; "
            f"GET DIAGNOSTICS v_cnt = ROW_COUNT; "
            f"IF v_cnt <> {len(lab_nos)} THEN RAISE EXCEPTION '检验单缴费状态已变更，禁止重复收费'; END IF;"
        )

    lab_ods_sqls = []
    for lb in unpaid_labs:
        jcid = _gen_id("HJC")
        lab_ods_sqls.append(
            "INSERT INTO public.ods_mz_jcmxb (jcid, jzlsh, jcrq, jcxm, jcfy, zxksdm, zxksmc) "
            f"VALUES ('{jcid}', '{ods_jzlsh}', CURRENT_DATE, '{sql_escape(lb['item_name'])}', "
            f"{_money(lb['fee'])}, '{sql_escape(lb['exec_dept_code'])}', '{sql_escape(lb['exec_dept_name'])}');"
        )

    sql = (
        "BEGIN;\n"
        "DO $$ DECLARE v_cnt INT; BEGIN " + " ".join(guard_parts) + " END $$;\n"
        "INSERT INTO public.his_invoices "
        "(invoice_no, reg_no, hzbh, dept_code, total_amount, insurance_pay, self_pay, pay_method, status, cashier, ods_jzlsh) "
        f"VALUES ('{invoice_no}', '{sql_escape(reg_no)}', '{sql_escape(reg['hzbh'])}', '{sql_escape(reg['dept_code'])}', "
        f"{total}, {ins_pay}, {self_pay}, '{sql_escape(pay_method)}', 'PAID', '{sql_escape(user['username'])}', '{ods_jzlsh}');\n"
        f"UPDATE public.his_registrations SET status = '{next_status}', updated_at = NOW() WHERE reg_no = '{sql_escape(reg_no)}';\n"
        # Real-time sync into ODS so BI dashboard and CDR Patient 360 reflect the payment immediately
        "INSERT INTO public.ods_mz_jsmxb (jzlsh, jsrq, ksdm, ksmc, hzbh, zfy, ybje, zfje) "
        f"VALUES ('{ods_jzlsh}', CURRENT_DATE, '{sql_escape(reg['dept_code'])}', '{sql_escape(reg['dept_name'])}', "
        f"'{sql_escape(reg['hzbh'])}', {total}, {ins_pay}, {self_pay});\n"
        + ("\n".join(lab_ods_sqls) + "\n" if lab_ods_sqls else "")
        + audit_sql(user["username"], "PAY", "HIS_INVOICE", invoice_no, "UNPAID", f"PAID 总额{total}(医保{ins_pay}/自费{self_pay})->{ods_jzlsh}") + "\n"
        + event_sql(
            "PAY_SYNC",
            "pay",
            "pharm" if unpaid_rx else "bi",
            reg["dept_code"],
            invoice_no,
            "门诊收费完成并同步 ODS，待药房核对发药" if unpaid_rx else "门诊收费完成并实时同步 BI 营收与患者360",
        ) + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {
        "ok": True,
        "invoice_no": invoice_no,
        "ods_jzlsh": ods_jzlsh,
        "total_amount": str(total),
        "insurance_pay": str(ins_pay),
        "self_pay": str(self_pay),
    }


def refund_outpatient_invoice(payload: dict, user: dict):
    invoice_no = _require_id(payload.get("invoice_no"), "发票号")
    inv = query_pg_json(f"""
        SELECT row_to_json(x) FROM (
            SELECT i.invoice_no, i.reg_no, i.dept_code, i.status, COALESCE(i.ods_jzlsh, '') AS ods_jzlsh,
                   (SELECT COUNT(*) FROM public.his_prescriptions p
                    WHERE p.invoice_no = i.invoice_no AND p.dispense_status = 'DISPENSED') AS dispensed_cnt
            FROM public.his_invoices i
            WHERE i.invoice_no = '{sql_escape(invoice_no)}'
        ) x;
    """)
    if not inv:
        raise ValueError("未找到对应发票")
    if inv["status"] != "PAID":
        raise ValueError("该发票已退费，不可重复退费")
    if inv["dispensed_cnt"] > 0:
        raise ValueError("该发票关联处方已发药，不允许直接退费")

    ods_jzlsh = inv["ods_jzlsh"]
    reg_no_esc = sql_escape(inv["reg_no"])
    inv_no_esc = sql_escape(invoice_no)
    ods_cleanup = ""
    if ods_jzlsh:
        ods_cleanup = (
            f"DELETE FROM public.ods_mz_jcmxb WHERE jzlsh = '{sql_escape(ods_jzlsh)}';\n"
            f"DELETE FROM public.ods_mz_jsmxb WHERE jzlsh = '{sql_escape(ods_jzlsh)}';\n"
        )
    sql = (
        "BEGIN;\n"
        "DO $$ BEGIN "
        f"PERFORM 1 FROM public.his_registrations WHERE reg_no = '{reg_no_esc}' FOR UPDATE; "
        f"PERFORM 1 FROM public.his_invoices WHERE invoice_no = '{inv_no_esc}' FOR UPDATE; "
        f"IF EXISTS (SELECT 1 FROM public.his_prescriptions WHERE invoice_no = '{inv_no_esc}' AND dispense_status = 'DISPENSED') "
        "THEN RAISE EXCEPTION '该发票关联处方已发药，不允许退费'; END IF; "
        f"UPDATE public.his_invoices SET status = 'REFUNDED' WHERE invoice_no = '{inv_no_esc}' AND status = 'PAID'; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '该发票状态已变更，不可重复退费: %', '{inv_no_esc}'; END IF; "
        "END $$;\n"
        f"UPDATE public.his_prescriptions SET pay_status = 'REFUNDED', dispense_status = 'CANCELLED' WHERE invoice_no = '{inv_no_esc}' AND pay_status = 'PAID';\n"
        f"UPDATE public.his_lab_orders SET pay_status = 'REFUNDED' WHERE invoice_no = '{inv_no_esc}' AND pay_status = 'PAID';\n"
        "UPDATE public.his_registrations SET status = CASE "
        f"  WHEN EXISTS (SELECT 1 FROM public.his_prescriptions WHERE reg_no = '{reg_no_esc}' AND pay_status = 'PAID' AND dispense_status = 'PENDING') THEN 'TO_DISPENSE' "
        f"  WHEN EXISTS (SELECT 1 FROM public.his_prescriptions WHERE reg_no = '{reg_no_esc}' AND pay_status = 'UNPAID') THEN 'TO_PAY' "
        f"  WHEN EXISTS (SELECT 1 FROM public.his_invoices WHERE reg_no = '{reg_no_esc}' AND status = 'PAID') THEN 'DONE' "
        "  ELSE 'CANCELLED' END, updated_at = NOW() "
        f"WHERE reg_no = '{reg_no_esc}';\n"
        + ods_cleanup
        + audit_sql(user["username"], "REFUND", "HIS_INVOICE", invoice_no, "PAID", f"REFUNDED (按票退费,清理ODS:{ods_jzlsh})") + "\n"
        + event_sql("REFUND", "pay", "bi", inv.get("dept_code", "D01"), invoice_no, "门诊发票按票退费完成，收费日结与 ODS 明细已冲正") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def dispense_prescription(payload: dict, user: dict):
    rx_no = _require_id(payload.get("rx_no"), "处方号")
    rx = query_pg_json(f"""
        SELECT json_build_object(
            'rx', (SELECT row_to_json(p) FROM (SELECT rx_no, reg_no, dept_code, pay_status, dispense_status FROM public.his_prescriptions WHERE rx_no = '{sql_escape(rx_no)}') p),
            'items', COALESCE((
                SELECT json_agg(x) FROM (
                    SELECT it.drug_code, it.drug_name, it.quantity, d.op_pharmacy_stock,
                           COALESCE(it.skin_test_required, 0) AS skin_test_required,
                           COALESCE(it.skin_test_result, 'NONE') AS skin_test_result
                    FROM public.his_prescription_items it
                    JOIN public.his_drugs d ON it.drug_code = d.drug_code
                    WHERE it.rx_no = '{sql_escape(rx_no)}'
                ) x
            ), '[]'::json)
        );
    """)
    info = rx.get("rx")
    if not info:
        raise ValueError("未找到对应电子处方")
    if info["pay_status"] != "PAID":
        raise ValueError("患者尚未缴费，药房禁止发药")
    if info["dispense_status"] != "PENDING":
        raise ValueError("该处方已发药或已取消")

    items = rx.get("items") or []
    for it in items:
        if int(it.get("skin_test_required", 0) or 0) == 1 and str(it.get("skin_test_result", "NONE")).upper() != "NEGATIVE":
            raise ValueError(f"该处方含需皮试抗菌药物（{it['drug_name']}），皮试结果必须为阴性(NEGATIVE)方可发药")

    grouped = {}
    for it in items:
        code = it["drug_code"]
        entry = grouped.setdefault(code, {"drug_name": it["drug_name"], "stock": int(it["op_pharmacy_stock"]), "qty": 0})
        entry["qty"] += int(it["quantity"])

    dept_esc = sql_escape(info.get("dept_code", "D01"))
    deduct_sqls = []
    for code, entry in grouped.items():
        if entry["stock"] < entry["qty"]:
            raise ValueError(
                f"门诊药房库存不足：{entry['drug_name']} 需发 {entry['qty']}，仅剩 {entry['stock']}，请先从药库调拨补货"
            )
        deduct_sqls.append(
            "DO $$ DECLARE v_left INT; v_min INT; BEGIN "
            f"UPDATE public.his_drugs SET op_pharmacy_stock = op_pharmacy_stock - {entry['qty']}, updated_at = NOW() "
            f"WHERE drug_code = '{sql_escape(code)}' AND op_pharmacy_stock >= {entry['qty']} "
            "RETURNING op_pharmacy_stock, min_stock_alert INTO v_left, v_min; "
            f"IF NOT FOUND THEN RAISE EXCEPTION '门诊药房库存不足: %', '{sql_escape(code)}'; END IF; "
            "IF v_left < v_min THEN "
            "INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert) "
            f"VALUES ('LOW_STOCK', 'pharm', 'pharm', '{dept_esc}', '{sql_escape(code)}', '门诊发药触发低库存预警，请药库及时调拨补货', 1); "
            "END IF; "
            "END $$;"
        )

    sql = (
        "BEGIN;\n"
        "DO $$ BEGIN "
        f"IF EXISTS (SELECT 1 FROM public.his_prescription_items WHERE rx_no = '{sql_escape(rx_no)}' AND skin_test_required = 1 AND skin_test_result <> 'NEGATIVE') "
        "THEN RAISE EXCEPTION '该处方含未通过皮试的抗菌药物，禁止发药'; END IF; "
        f"UPDATE public.his_prescriptions SET dispense_status = 'DISPENSED', dispensed_at = NOW() "
        f"WHERE rx_no = '{sql_escape(rx_no)}' AND pay_status = 'PAID' AND dispense_status = 'PENDING'; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '处方状态已变更(未缴费或已发药)，禁止重复发药: %', '{sql_escape(rx_no)}'; END IF; "
        "END $$;\n"
        + "\n".join(deduct_sqls) + "\n"
        f"UPDATE public.his_registrations SET status = 'DONE', updated_at = NOW() WHERE reg_no = '{sql_escape(info['reg_no'])}';\n"
        + audit_sql(user["username"], "DISPENSE", "HIS_RX", rx_no, "PENDING", f"DISPENSED ({len(items)}项药品出库)") + "\n"
        + event_sql("DISPENSE", "pharm", "reg", info.get("dept_code", "D01"), rx_no, "门诊药房核对发药完成，药品库存已实时扣减") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def transfer_drug_stock(payload: dict, user: dict):
    drug_code = _require_id(payload.get("drug_code"), "药品编码")
    t_type = str(payload.get("transfer_type", "")).strip().upper()
    note = str(payload.get("note", "")).strip() or "药库常规调拨"
    try:
        qty = int(payload.get("quantity", 0))
    except Exception:
        qty = 0
    if t_type not in TRANSFER_TYPES or qty <= 0 or qty > 5000:
        raise ValueError("请填写合法的调拨类型(PROCURE_IN/TO_OP_PHARMACY/TO_IP_PHARMACY)与数量(1~5000)")

    drug = query_pg_json(
        f"SELECT row_to_json(d) FROM (SELECT drug_code, drug_name, warehouse_stock, op_pharmacy_stock, ip_pharmacy_stock FROM public.his_drugs WHERE drug_code = '{sql_escape(drug_code)}') d;"
    )
    if not drug:
        raise ValueError("未找到对应药品")
    if t_type != "PROCURE_IN" and drug["warehouse_stock"] < qty:
        raise ValueError(f"药库库存不足：{drug['drug_name']} 药库仅剩 {drug['warehouse_stock']}")

    if t_type == "PROCURE_IN":
        upd = (
            "DO $$ BEGIN "
            f"UPDATE public.his_drugs SET warehouse_stock = warehouse_stock + {qty}, updated_at = NOW() WHERE drug_code = '{sql_escape(drug_code)}'; "
            f"IF NOT FOUND THEN RAISE EXCEPTION '未找到药品: %', '{sql_escape(drug_code)}'; END IF; "
            "END $$;"
        )
    elif t_type == "TO_OP_PHARMACY":
        upd = (
            "DO $$ BEGIN "
            f"UPDATE public.his_drugs SET warehouse_stock = warehouse_stock - {qty}, op_pharmacy_stock = op_pharmacy_stock + {qty}, updated_at = NOW() "
            f"WHERE drug_code = '{sql_escape(drug_code)}' AND warehouse_stock >= {qty}; "
            f"IF NOT FOUND THEN RAISE EXCEPTION '药库库存不足: %', '{sql_escape(drug_code)}'; END IF; "
            "END $$;"
        )
    else:
        upd = (
            "DO $$ BEGIN "
            f"UPDATE public.his_drugs SET warehouse_stock = warehouse_stock - {qty}, ip_pharmacy_stock = ip_pharmacy_stock + {qty}, updated_at = NOW() "
            f"WHERE drug_code = '{sql_escape(drug_code)}' AND warehouse_stock >= {qty}; "
            f"IF NOT FOUND THEN RAISE EXCEPTION '药库库存不足: %', '{sql_escape(drug_code)}'; END IF; "
            "END $$;"
        )

    sql = (
        "BEGIN;\n"
        + upd + "\n"
        "INSERT INTO public.his_drug_transfers (drug_code, transfer_type, quantity, operator, note) "
        f"VALUES ('{sql_escape(drug_code)}', '{t_type}', {qty}, '{sql_escape(user['username'])}', '{sql_escape(note)}');\n"
        + audit_sql(user["username"], t_type, "HIS_DRUG", drug_code, f"药库{drug['warehouse_stock']}", f"{t_type} +{qty}") + "\n"
        + event_sql("DRUG_TRANSFER", "pharm", "pharm", "D01", drug_code, f"药库库存调拨({t_type})完成，全院三库存看板已同步") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True}


def admit_patient(payload: dict, user: dict):
    hzbh = _require_id(payload.get("hzbh"), "患者号")
    dept_code = str(payload.get("dept_code", "")).strip().upper()
    doctor_emp_no = str(payload.get("doctor_emp_no", "")).strip().upper()
    bed_no = _require_id(payload.get("bed_no"), "床位号")
    diagnosis = str(payload.get("diagnosis", "")).strip() or "住院观察治疗"
    reg_no = str(payload.get("reg_no", "")).strip().upper()
    try:
        deposit = _money(payload.get("deposit", "3000.00"))
    except Exception:
        raise ValueError("非法住院押金")
    if not DEPT_RE.match(dept_code) or not EMP_RE.match(doctor_emp_no) or deposit < 0:
        raise ValueError("请填写合法的科室、管床医生及预交押金")
    if reg_no and not ID_RE.match(reg_no):
        raise ValueError("非法关联挂号单号")

    bed = query_pg_json(
        f"SELECT row_to_json(b) FROM (SELECT bed_no, dept_code, status FROM public.his_beds WHERE bed_no = '{sql_escape(bed_no)}') b;"
    )
    if not bed:
        raise ValueError("未找到指定床位")
    if bed["dept_code"] != dept_code:
        raise ValueError(f"床位 {bed_no} 属于科室 {bed['dept_code']}，与入院科室 {dept_code} 不一致")
    if bed["status"] != "EMPTY":
        raise ValueError(f"床位 {bed_no} 当前非空闲状态")

    adm_no = _gen_id("ADM")
    reg_val = f"'{sql_escape(reg_no)}'" if reg_no else "NULL"
    reg_upd = f"UPDATE public.his_registrations SET status = 'ADMITTED', updated_at = NOW() WHERE reg_no = '{sql_escape(reg_no)}';\n" if reg_no else ""
    sql = (
        "BEGIN;\n"
        "DO $$ BEGIN "
        f"UPDATE public.his_beds SET status = 'OCCUPIED', current_adm_no = '{adm_no}' "
        f"WHERE bed_no = '{sql_escape(bed_no)}' AND dept_code = '{dept_code}' AND status = 'EMPTY'; "
        f"IF NOT FOUND THEN RAISE EXCEPTION '床位不可用或科室不匹配: %', '{sql_escape(bed_no)}'; END IF; "
        "END $$;\n"
        "INSERT INTO public.his_admissions "
        "(adm_no, reg_no, hzbh, dept_code, doctor_emp_no, bed_no, diagnosis, admit_date, deposit_total, incurred_fee, status) "
        f"VALUES ('{adm_no}', {reg_val}, '{sql_escape(hzbh)}', '{dept_code}', '{sql_escape(doctor_emp_no)}', "
        f"'{sql_escape(bed_no)}', '{sql_escape(diagnosis)}', CURRENT_DATE, {deposit}, 0.00, 'ADMITTED');\n"
        "INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note) "
        f"VALUES ('{adm_no}', 'DEPOSIT', {deposit}, '{sql_escape(user['username'])}', '办理入院预交住院押金');\n"
        + reg_upd
        + audit_sql(user["username"], "ADMIT", "HIS_ADM", adm_no, "EMPTY", f"{hzbh} 入住 {bed_no} 押金{deposit}") + "\n"
        + event_sql("ADMIT", "ward", "ward", dept_code, adm_no, f"住院处完成入院登记并分配床位 {bed_no}，护士站可接管护理") + "\n"
        + "COMMIT;"
    )
    exec_pg(sql)
    return {"ok": True, "adm_no": adm_no}


def admission_charge_or_deposit(payload: dict, user: dict):
    adm_no = _require_id(payload.get("adm_no"), "住院号")
    action = str(payload.get("action", "DEPOSIT")).strip().upper()
    note = str(payload.get("note", "")).strip()

    adm = query_pg_json(
        f"SELECT row_to_json(a) FROM (SELECT adm_no, status FROM public.his_admissions WHERE adm_no = '{sql_escape(adm_no)}') a;"
    )
    if not adm or adm["status"] != "ADMITTED":
        raise ValueError("该住院记录不存在或已出院")

    if action == "DEPOSIT":
        try:
            amount = _money(payload.get("amount", "0"))
        except Exception:
            raise ValueError("非法押金金额")
        if amount <= 0:
            raise ValueError("补缴押金必须大于 0")
        sql = (
            "BEGIN;\n"
            "DO $$ BEGIN "
            f"UPDATE public.his_admissions SET deposit_total = deposit_total + {amount} WHERE adm_no = '{sql_escape(adm_no)}' AND status = 'ADMITTED'; "
            f"IF NOT FOUND THEN RAISE EXCEPTION '该住院记录不存在或已出院: %', '{sql_escape(adm_no)}'; END IF; "
            "END $$;\n"
            "INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note) "
            f"VALUES ('{sql_escape(adm_no)}', 'DEPOSIT', {amount}, '{sql_escape(user['username'])}', '{sql_escape(note or '住院补缴押金')}');\n"
            + audit_sql(user["username"], "DEPOSIT", "HIS_ADM", adm_no, "-", f"补缴押金 +{amount}") + "\n"
            + "COMMIT;"
        )
        exec_pg(sql)
        return {"ok": True}

    if action == "DRUG_CHARGE":
        drug_code = _require_id(payload.get("drug_code"), "药品编码")
        try:
            qty = int(payload.get("quantity", 1))
        except Exception:
            qty = 0
        if qty <= 0 or qty > 100:
            raise ValueError("住院发药数量须在 1~100 之间")
        drug = query_pg_json(
            f"SELECT row_to_json(d) FROM (SELECT drug_code, drug_name, unit_price, ip_pharmacy_stock FROM public.his_drugs WHERE drug_code = '{sql_escape(drug_code)}') d;"
        )
        if not drug:
            raise ValueError("未找到药品")
        if drug["ip_pharmacy_stock"] < qty:
            raise ValueError(f"住院药房库存不足：{drug['drug_name']} 仅剩 {drug['ip_pharmacy_stock']}，请先由药库调拨至住院药房")
        fee = _money(_money(drug["unit_price"]) * qty)
        charge_note = note or f"住院发药 {drug['drug_name']} x{qty}"
        sql = (
            "BEGIN;\n"
            "DO $$ BEGIN "
            f"UPDATE public.his_admissions SET incurred_fee = incurred_fee + {fee} WHERE adm_no = '{sql_escape(adm_no)}' AND status = 'ADMITTED'; "
            f"IF NOT FOUND THEN RAISE EXCEPTION '该住院记录不存在或已出院: %', '{sql_escape(adm_no)}'; END IF; "
            f"UPDATE public.his_drugs SET ip_pharmacy_stock = ip_pharmacy_stock - {qty}, updated_at = NOW() WHERE drug_code = '{sql_escape(drug_code)}' AND ip_pharmacy_stock >= {qty}; "
            f"IF NOT FOUND THEN RAISE EXCEPTION '住院药房库存不足: %', '{sql_escape(drug_code)}'; END IF; "
            "END $$;\n"
            "INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note) "
            f"VALUES ('{sql_escape(adm_no)}', 'DRUG_CHARGE', {fee}, '{sql_escape(user['username'])}', '{sql_escape(charge_note)}');\n"
            + audit_sql(user["username"], "IP_DRUG", "HIS_ADM", adm_no, "-", f"{drug['drug_name']} x{qty} ({fee}元)") + "\n"
            + "COMMIT;"
        )
        exec_pg(sql)
        return {"ok": True, "charged": str(fee)}

    raise ValueError("不支持的住院账务操作")


def discharge_patient(payload: dict, user: dict):
    adm_no = _require_id(payload.get("adm_no"), "住院号")
    adm_esc = sql_escape(adm_no)
    op_esc = sql_escape(user["username"])
    ods_zylsh = _gen_id("HZY")

    # Lock admission + bed inside the same transaction BEFORE reading deposit_total & incurred_fee,
    # compute bed fee / insurance split / deposit settlement atomically, and persist logs + ODS + audit.
    sql = f"""BEGIN;
DO $$
DECLARE
    v_rec RECORD;
    v_bed_fee NUMERIC(12,2);
    v_total_fee NUMERIC(12,2);
    v_rate NUMERIC(6,4);
    v_ins_pay NUMERIC(12,2);
    v_self_pay NUMERIC(12,2);
    v_diff NUMERIC(12,2);
    v_settle_type VARCHAR(20);
    v_settle_amt NUMERIC(12,2);
    v_settle_note TEXT;
BEGIN
    SELECT a.adm_no, a.hzbh, a.dept_code, d.dept_name, a.bed_no,
           a.deposit_total, a.incurred_fee,
           b.bed_fee_per_day, pt.insurance_type,
           GREATEST(1, (CURRENT_DATE - a.admit_date))::int AS stay_days
    INTO v_rec
    FROM public.his_admissions a
    JOIN public.his_patients pt ON a.hzbh = pt.hzbh
    JOIN public.mdm_departments d ON a.dept_code = d.dept_code
    JOIN public.his_beds b ON a.bed_no = b.bed_no
    WHERE a.adm_no = '{adm_esc}' AND a.status = 'ADMITTED'
    FOR UPDATE OF a, b;

    IF NOT FOUND THEN
        RAISE EXCEPTION '未找到在院记录或该患者已办理出院结算: %', '{adm_esc}';
    END IF;

    v_bed_fee := ROUND(v_rec.bed_fee_per_day * v_rec.stay_days, 2);
    v_total_fee := ROUND(v_rec.incurred_fee + v_bed_fee, 2);
    v_rate := CASE v_rec.insurance_type WHEN '01' THEN 0.70 WHEN '02' THEN 0.55 ELSE 0.00 END;
    v_ins_pay := ROUND(v_total_fee * v_rate, 2);
    v_self_pay := ROUND(v_total_fee - v_ins_pay, 2);
    v_diff := ROUND(v_rec.deposit_total - v_self_pay, 2);
    IF v_diff >= 0 THEN
        v_settle_type := 'SETTLE_REFUND';
        v_settle_amt := v_diff;
        v_settle_note := '出院结算：退还余款 ' || v_settle_amt::text || ' 元';
    ELSE
        v_settle_type := 'SETTLE_PAY';
        v_settle_amt := ABS(v_diff);
        v_settle_note := '出院结算：补缴自费差额 ' || v_settle_amt::text || ' 元';
    END IF;

    UPDATE public.his_admissions
    SET discharge_date = CURRENT_DATE,
        incurred_fee = v_total_fee,
        insurance_pay = v_ins_pay,
        self_pay = v_self_pay,
        status = 'DISCHARGED',
        ods_zylsh = '{ods_zylsh}'
    WHERE adm_no = '{adm_esc}' AND status = 'ADMITTED';
    IF NOT FOUND THEN
        RAISE EXCEPTION '出院状态更新冲突: %', '{adm_esc}';
    END IF;

    UPDATE public.his_beds
    SET status = 'EMPTY', current_adm_no = NULL
    WHERE bed_no = v_rec.bed_no AND current_adm_no = '{adm_esc}';
    IF NOT FOUND THEN
        RAISE EXCEPTION '床位状态异常，无法释放: %', v_rec.bed_no;
    END IF;

    INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note)
    VALUES ('{adm_esc}', 'BED_FEE', v_bed_fee, '{op_esc}', '出院结算计收床位费 (' || v_rec.stay_days::text || '天)');

    INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note)
    VALUES ('{adm_esc}', v_settle_type, v_settle_amt, '{op_esc}', v_settle_note);

    INSERT INTO public.ods_zy_jsmxb (zylsh, cyrq, ksdm, ksmc, zyts, zfy, ybje, zfje)
    VALUES ('{ods_zylsh}', CURRENT_DATE, v_rec.dept_code, v_rec.dept_name,
            v_rec.stay_days, v_total_fee, v_ins_pay, v_self_pay);

    INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value)
    VALUES ('{op_esc}', 'DISCHARGE', 'HIS_ADM', '{adm_esc}', 'ADMITTED',
            'DISCHARGED 总额' || v_total_fee::text || '(医保' || v_ins_pay::text || '/自费' || v_self_pay::text || ')->{ods_zylsh}');

    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
    VALUES ('DISCHARGE_BI', 'ward', 'bi', v_rec.dept_code, '{adm_esc}',
            '住院患者完成出院结算，床位已释放并实时同步 BI 住院统计', 0);
END $$;
COMMIT;"""
    exec_pg(sql)

    settled = query_pg_json(f"""
        SELECT row_to_json(x) FROM (
            SELECT a.ods_zylsh,
                   GREATEST(1, (COALESCE(a.discharge_date, CURRENT_DATE) - a.admit_date))::int AS stay_days,
                   a.incurred_fee AS total_fee,
                   a.insurance_pay,
                   a.self_pay,
                   COALESCE((
                       SELECT dl.log_type FROM public.his_deposit_logs dl
                       WHERE dl.adm_no = a.adm_no AND dl.log_type IN ('SETTLE_REFUND', 'SETTLE_PAY')
                       ORDER BY dl.log_id DESC LIMIT 1
                   ), 'SETTLE_REFUND') AS settle_type,
                   COALESCE((
                       SELECT dl.amount FROM public.his_deposit_logs dl
                       WHERE dl.adm_no = a.adm_no AND dl.log_type IN ('SETTLE_REFUND', 'SETTLE_PAY')
                       ORDER BY dl.log_id DESC LIMIT 1
                   ), 0) AS settle_amount
            FROM public.his_admissions a
            WHERE a.adm_no = '{adm_esc}'
        ) x;
    """) or {}
    return {
        "ok": True,
        "ods_zylsh": settled.get("ods_zylsh", ods_zylsh),
        "stay_days": settled.get("stay_days", 1),
        "total_fee": str(_money(settled.get("total_fee", "0.00"))),
        "insurance_pay": str(_money(settled.get("insurance_pay", "0.00"))),
        "self_pay": str(_money(settled.get("self_pay", "0.00"))),
        "settle_type": settled.get("settle_type", "SETTLE_REFUND"),
        "settle_amount": str(_money(settled.get("settle_amount", "0.00"))),
    }
