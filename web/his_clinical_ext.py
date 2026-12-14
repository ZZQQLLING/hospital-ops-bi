"""Clinical extension workflows and real-time cross-department event helpers for Mini HIS.

Covers:
  - Cross-department event feed emitter (`event_sql`) — zero PII, zero exact money
  - Antibiotic skin-test recording (`record_skin_test`)
  - Dispensed outpatient drug return-to-stock + atomic financial/ODS reversal (`return_dispensed_drug`)
  - Inpatient physician orders (`create_ward_order`) & nurse station execution (`execute_ward_order`)
  - Inpatient nursing vitals / simple three-test chart (`record_vital_signs`)
  - Atomic deadlock-free inpatient bed / department transfer (`transfer_bed_or_dept`)
"""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import re
import secrets

from db import audit_sql, exec_pg, query_pg_json, sql_escape

DEPT_RE = re.compile(r"^D\d{2}$")
EMP_RE = re.compile(r"^[A-Za-z0-9_-]{3,20}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,24}$")
SKIN_TEST_RESULTS = {"NEGATIVE", "POSITIVE"}
WARD_ORDER_TYPES = {"DRUG", "CURE", "LAB"}


def _money(val) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _gen_id(prefix: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    suffix = secrets.token_hex(2).upper()
    return f"{prefix}{stamp[-8:]}{suffix}"


def _require_id(val, label: str) -> str:
    s = str(val or "").strip().upper()
    if not ID_RE.match(s):
        raise ValueError(f"非法的{label}")
    return s


def event_sql(
    event_type: str,
    source_module: str,
    target_module: str,
    dept_code: str,
    entity_id: str,
    summary: str,
    is_alert: int = 0,
) -> str:
    """Build an atomic INSERT into his_events (never include patient PII or RMB amounts)."""
    alert_val = 1 if is_alert else 0
    return (
        "INSERT INTO public.his_events "
        "(event_type, source_module, target_module, dept_code, entity_id, summary, is_alert) "
        f"VALUES ('{sql_escape(event_type)}', '{sql_escape(source_module)}', '{sql_escape(target_module)}', "
        f"'{sql_escape(dept_code)}', '{sql_escape(entity_id)}', '{sql_escape(summary)}', {alert_val});"
    )


def record_skin_test(payload: dict, user: dict):
    try:
        item_id = int(payload.get("item_id", 0))
    except Exception:
        item_id = 0
    result = str(payload.get("result", "")).strip().upper()
    if item_id <= 0 or result not in SKIN_TEST_RESULTS:
        raise ValueError("请提供合法的处方明细ID与皮试结果(NEGATIVE/POSITIVE)")

    op_esc = sql_escape(user["username"])
    is_alert = 1 if result == "POSITIVE" else 0
    target_mod = "doc" if result == "POSITIVE" else "pharm"
    evt_summary = (
        "抗菌药物皮试阳性告警，禁止发药，请医生调整处方方案"
        if result == "POSITIVE"
        else "抗菌药物皮试阴性核对通过，门诊药房可放行发药"
    )

    sql = f"""BEGIN;
DO $$
DECLARE
    v_item RECORD;
BEGIN
    SELECT it.item_id, it.rx_no, it.drug_name, it.skin_test_required, it.skin_test_result,
           p.dept_code, p.dispense_status
    INTO v_item
    FROM public.his_prescription_items it
    JOIN public.his_prescriptions p ON p.rx_no = it.rx_no
    WHERE it.item_id = {item_id}
    FOR UPDATE OF it, p;

    IF NOT FOUND THEN
        RAISE EXCEPTION '未找到对应处方药品明细: %', {item_id};
    END IF;
    IF v_item.skin_test_required <> 1 THEN
        RAISE EXCEPTION '该药品无需皮试核对: %', v_item.drug_name;
    END IF;
    IF v_item.dispense_status <> 'PENDING' THEN
        RAISE EXCEPTION '处方已发药或已取消，不可修改皮试结果';
    END IF;

    UPDATE public.his_prescription_items
    SET skin_test_result = '{result}'
    WHERE item_id = {item_id};

    INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value)
    VALUES ('{op_esc}', 'SKIN_TEST', 'HIS_RX_ITEM', '{item_id}', v_item.skin_test_result, '{result}(' || v_item.rx_no || ')');

    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
    VALUES ('SKIN_TEST', 'pharm', '{target_mod}', v_item.dept_code, v_item.rx_no, '{sql_escape(evt_summary)}', {is_alert});
END $$;
COMMIT;"""
    exec_pg(sql)
    return {"ok": True, "item_id": item_id, "result": result}


def return_dispensed_drug(payload: dict, user: dict):
    """Atomic dispensed drug return-to-stock + financial & ODS reversal preserving QC-01 & QC-03."""
    rx_no = _require_id(payload.get("rx_no"), "处方号")
    reason = str(payload.get("reason", "")).strip() or "患者申请门诊退药回库"
    if len(reason) > 150:
        raise ValueError("退药原因不可超过 150 字")

    rx_esc = sql_escape(rx_no)
    reason_esc = sql_escape(reason)
    op_esc = sql_escape(user["username"])

    sql = f"""BEGIN;
DO $$
DECLARE
    v_rx RECORD;
    v_inv RECORD;
    v_item RECORD;
    v_remaining NUMERIC(10,2);
    v_rate NUMERIC(6,4);
    v_new_yb NUMERIC(10,2);
    v_new_zf NUMERIC(10,2);
    v_has_exam BOOLEAN := FALSE;
BEGIN
    SELECT p.rx_no, p.reg_no, p.dept_code, p.total_amount, p.pay_status, p.dispense_status,
           COALESCE(p.invoice_no, '') AS invoice_no, pt.insurance_type
    INTO v_rx
    FROM public.his_prescriptions p
    JOIN public.his_patients pt ON p.hzbh = pt.hzbh
    WHERE p.rx_no = '{rx_esc}'
    FOR UPDATE OF p;

    IF NOT FOUND THEN
        RAISE EXCEPTION '未找到对应电子处方: %', '{rx_esc}';
    END IF;
    IF v_rx.pay_status <> 'PAID' OR v_rx.dispense_status <> 'DISPENSED' THEN
        RAISE EXCEPTION '仅已缴费且已发药的处方允许执行退药回库';
    END IF;

    PERFORM 1 FROM public.his_registrations WHERE reg_no = v_rx.reg_no FOR UPDATE;

    -- Return all aggregated item quantities back into outpatient pharmacy stock
    FOR v_item IN
        SELECT drug_code, SUM(quantity)::int AS qty
        FROM public.his_prescription_items
        WHERE rx_no = '{rx_esc}'
        GROUP BY drug_code
        ORDER BY drug_code
    LOOP
        UPDATE public.his_drugs
        SET op_pharmacy_stock = op_pharmacy_stock + v_item.qty,
            updated_at = NOW()
        WHERE drug_code = v_item.drug_code;
        IF NOT FOUND THEN
            RAISE EXCEPTION '退药回库失败，药品不存在: %', v_item.drug_code;
        END IF;
    END LOOP;

    UPDATE public.his_prescriptions
    SET pay_status = 'REFUNDED',
        dispense_status = 'RETURNED'
    WHERE rx_no = '{rx_esc}' AND pay_status = 'PAID' AND dispense_status = 'DISPENSED';
    IF NOT FOUND THEN
        RAISE EXCEPTION '处方状态已变更，禁止重复退药';
    END IF;

    -- Reconcile linked invoice and ODS row while preserving QC-01 (zfy=yb+zf) and QC-03 (zero orphan exams)
    IF v_rx.invoice_no <> '' THEN
        SELECT invoice_no, total_amount, status, COALESCE(ods_jzlsh, '') AS ods_jzlsh
        INTO v_inv
        FROM public.his_invoices
        WHERE invoice_no = v_rx.invoice_no
        FOR UPDATE;

        IF FOUND AND v_inv.status = 'PAID' THEN
            IF v_inv.ods_jzlsh <> '' THEN
                SELECT EXISTS (
                    SELECT 1 FROM public.ods_mz_jcmxb WHERE jzlsh = v_inv.ods_jzlsh
                ) INTO v_has_exam;
            END IF;

            v_remaining := ROUND(v_inv.total_amount - v_rx.total_amount, 2);
            IF v_remaining > 0 OR v_has_exam THEN
                v_remaining := GREATEST(0.00, v_remaining);
                v_rate := CASE v_rx.insurance_type WHEN '01' THEN 0.70 WHEN '02' THEN 0.55 ELSE 0.00 END;
                v_new_yb := ROUND(v_remaining * v_rate, 2);
                v_new_zf := ROUND(v_remaining - v_new_yb, 2);

                UPDATE public.his_invoices
                SET total_amount = v_remaining,
                    insurance_pay = v_new_yb,
                    self_pay = v_new_zf
                WHERE invoice_no = v_inv.invoice_no;

                IF v_inv.ods_jzlsh <> '' THEN
                    UPDATE public.ods_mz_jsmxb
                    SET zfy = v_remaining,
                        ybje = v_new_yb,
                        zfje = v_new_zf
                    WHERE jzlsh = v_inv.ods_jzlsh;
                END IF;
            ELSE
                UPDATE public.his_invoices
                SET status = 'REFUNDED'
                WHERE invoice_no = v_inv.invoice_no;

                IF v_inv.ods_jzlsh <> '' THEN
                    DELETE FROM public.ods_mz_jsmxb WHERE jzlsh = v_inv.ods_jzlsh;
                END IF;
            END IF;
        END IF;
    END IF;

    INSERT INTO public.his_drug_returns (rx_no, invoice_no, reg_no, dept_code, reason, refund_amount, status, operator)
    VALUES ('{rx_esc}', NULLIF(v_rx.invoice_no, ''), v_rx.reg_no, v_rx.dept_code, '{reason_esc}', v_rx.total_amount, 'COMPLETED', '{op_esc}');

    INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value)
    VALUES ('{op_esc}', 'RETURN_DRUG', 'HIS_RX', '{rx_esc}', 'DISPENSED',
            'RETURNED 回库并冲正财务 ' || v_rx.total_amount::text || ' 元 (' || '{reason_esc}' || ')');

    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
    VALUES ('DRUG_RETURN', 'pharm', 'pay', v_rx.dept_code, '{rx_esc}',
            '门诊药房完成退药回库，收费日结汇总与 ODS 营收已实时冲正', 0);
END $$;
COMMIT;"""
    exec_pg(sql)
    return {"ok": True, "rx_no": rx_no}


def create_ward_order(payload: dict, user: dict):
    adm_no = _require_id(payload.get("adm_no"), "住院号")
    order_type = str(payload.get("order_type", "DRUG")).strip().upper()
    if order_type not in WARD_ORDER_TYPES:
        raise ValueError("医嘱类型必须为 DRUG / CURE / LAB")

    try:
        qty = int(payload.get("quantity", 1))
    except Exception:
        qty = 0
    if qty <= 0 or qty > 50:
        raise ValueError("医嘱数量必须在 1~50 之间")

    dosage = str(payload.get("dosage", "")).strip() or "按病区护理规范执行"
    drug_code = ""
    item_name = str(payload.get("item_name", "")).strip()

    if order_type == "DRUG":
        drug_code = _require_id(payload.get("drug_code"), "药品编码")
        drug = query_pg_json(
            f"SELECT row_to_json(d) FROM (SELECT drug_code, drug_name, unit_price FROM public.his_drugs WHERE status = 1 AND drug_code = '{sql_escape(drug_code)}') d;"
        )
        if not drug:
            raise ValueError("未找到在用药品")
        if not item_name:
            item_name = f"{drug['drug_name']} 住院医嘱"
        fee = _money(_money(drug["unit_price"]) * qty)
    else:
        if not item_name:
            raise ValueError("请填写诊疗/检验医嘱项目名称")
        try:
            fee = _money(payload.get("fee", "0"))
        except Exception:
            raise ValueError("非法医嘱费用")
        if fee < 0:
            raise ValueError("医嘱费用不可为负")

    order_id = _gen_id("ORD")
    adm_esc = sql_escape(adm_no)
    op_esc = sql_escape(user["username"])
    drug_sql = f"'{sql_escape(drug_code)}'" if drug_code else "NULL"

    sql = f"""BEGIN;
DO $$
DECLARE
    v_adm RECORD;
BEGIN
    SELECT adm_no, hzbh, dept_code, doctor_emp_no, status
    INTO v_adm
    FROM public.his_admissions
    WHERE adm_no = '{adm_esc}' AND status = 'ADMITTED'
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION '该住院记录不存在或已出院: %', '{adm_esc}';
    END IF;

    INSERT INTO public.his_ward_orders
        (order_id, adm_no, hzbh, dept_code, order_type, drug_code, item_name, quantity, dosage, fee, status, doctor_emp_no)
    VALUES
        ('{order_id}', v_adm.adm_no, v_adm.hzbh, v_adm.dept_code, '{order_type}', {drug_sql},
         '{sql_escape(item_name)}', {qty}, '{sql_escape(dosage)}', {fee}, 'PENDING', v_adm.doctor_emp_no);

    INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value)
    VALUES ('{op_esc}', 'WARD_ORDER', 'HIS_ORD', '{order_id}', '-',
            v_adm.adm_no || ' ' || '{order_type}' || ':{sql_escape(item_name)} x{qty}({fee}元)');

    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
    VALUES ('WARD_ORDER', 'ward', 'ward', v_adm.dept_code, '{order_id}',
            '病区医生下达新住院医嘱，已推送至护士站待执行队列', 0);
END $$;
COMMIT;"""
    exec_pg(sql)
    return {"ok": True, "order_id": order_id, "fee": str(fee)}


def execute_ward_order(payload: dict, user: dict):
    order_id = _require_id(payload.get("order_id"), "医嘱号")
    nurse = str(payload.get("nurse_operator", "")).strip() or user["username"]
    ord_esc = sql_escape(order_id)
    nurse_esc = sql_escape(nurse)
    op_esc = sql_escape(user["username"])

    sql = f"""BEGIN;
DO $$
DECLARE
    v_ord RECORD;
    v_adm RECORD;
    v_drug RECORD;
    v_log_type VARCHAR(20);
BEGIN
    SELECT o.order_id, o.adm_no, o.dept_code, o.order_type, o.drug_code, o.item_name, o.quantity, o.fee, o.status
    INTO v_ord
    FROM public.his_ward_orders o
    WHERE o.order_id = '{ord_esc}'
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION '未找到对应住院医嘱: %', '{ord_esc}';
    END IF;
    IF v_ord.status <> 'PENDING' THEN
        RAISE EXCEPTION '该医嘱已执行或已停用，禁止重复执行';
    END IF;

    SELECT adm_no, status INTO v_adm
    FROM public.his_admissions
    WHERE adm_no = v_ord.adm_no AND status = 'ADMITTED'
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION '对应住院患者已出院，无法执行医嘱';
    END IF;

    IF v_ord.order_type = 'DRUG' AND v_ord.drug_code IS NOT NULL THEN
        UPDATE public.his_drugs
        SET ip_pharmacy_stock = ip_pharmacy_stock - v_ord.quantity,
            updated_at = NOW()
        WHERE drug_code = v_ord.drug_code AND ip_pharmacy_stock >= v_ord.quantity
        RETURNING drug_code, ip_pharmacy_stock, min_stock_alert INTO v_drug;

        IF NOT FOUND THEN
            RAISE EXCEPTION '住院药房库存不足，请先由药库调拨至住院药房: %', v_ord.drug_code;
        END IF;

        IF v_drug.ip_pharmacy_stock < v_drug.min_stock_alert THEN
            INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
            VALUES ('LOW_STOCK', 'ward', 'pharm', v_ord.dept_code, v_drug.drug_code,
                    '护士站执行药品医嘱后触发住院药房低库存预警，请药库补货', 1);
        END IF;
        v_log_type := 'DRUG_CHARGE';
    ELSE
        v_log_type := 'ORDER_CHARGE';
    END IF;

    UPDATE public.his_ward_orders
    SET status = 'EXECUTED',
        nurse_operator = '{nurse_esc}',
        executed_at = NOW()
    WHERE order_id = '{ord_esc}' AND status = 'PENDING';
    IF NOT FOUND THEN
        RAISE EXCEPTION '医嘱执行状态冲突: %', '{ord_esc}';
    END IF;

    UPDATE public.his_admissions
    SET incurred_fee = incurred_fee + v_ord.fee
    WHERE adm_no = v_ord.adm_no AND status = 'ADMITTED';

    INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note)
    VALUES (v_ord.adm_no, v_log_type, v_ord.fee, '{op_esc}',
            '护士站执行医嘱: ' || v_ord.item_name || ' x' || v_ord.quantity::text);

    INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value)
    VALUES ('{op_esc}', 'EXEC_ORDER', 'HIS_ORD', '{ord_esc}', 'PENDING',
            'EXECUTED by {nurse_esc} 记账' || v_ord.fee::text || '元');

    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
    VALUES ('ORDER_EXEC', 'ward', 'ward', v_ord.dept_code, '{ord_esc}',
            '护士站完成住院医嘱执行，病区费用与住院药房库存已同步更新', 0);
END $$;
COMMIT;"""
    exec_pg(sql)
    return {"ok": True, "order_id": order_id}


def record_vital_signs(payload: dict, user: dict):
    adm_no = _require_id(payload.get("adm_no"), "住院号")
    try:
        temp = Decimal(str(payload.get("temperature", ""))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        sbp = int(payload.get("systolic_bp", 0))
        dbp = int(payload.get("diastolic_bp", 0))
        hr = int(payload.get("heart_rate", 0))
    except Exception:
        raise ValueError("请输入合法的体温、收缩压、舒张压与心率数值")

    if not (Decimal("34.0") <= temp <= Decimal("43.0")):
        raise ValueError("体温须在 34.0~43.0 ℃ 之间")
    if not (50 <= sbp <= 260) or not (30 <= dbp <= 160) or dbp >= sbp:
        raise ValueError("血压数值非法（需满足收缩压 > 舒张压且在合理区间）")
    if not (30 <= hr <= 220):
        raise ValueError("心率须在 30~220 次/分 之间")

    note = str(payload.get("note", "")).strip()[:120]
    recorder = str(payload.get("recorder", "")).strip() or user["username"]
    is_alert = 1 if (temp >= Decimal("38.5") or sbp >= 160 or hr >= 110) else 0
    evt_summary = (
        "护士站三测单录入体征异常预警(高热/高血压/心动过速)，请管床医生关注"
        if is_alert
        else "护士站已录入住院生命体征三测单，趋势曲线已更新"
    )

    adm_esc = sql_escape(adm_no)
    op_esc = sql_escape(user["username"])
    rec_esc = sql_escape(recorder)
    note_esc = sql_escape(note)

    sql = f"""BEGIN;
DO $$
DECLARE
    v_adm RECORD;
BEGIN
    SELECT adm_no, hzbh, dept_code, status
    INTO v_adm
    FROM public.his_admissions
    WHERE adm_no = '{adm_esc}' AND status = 'ADMITTED'
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION '该住院记录不存在或已出院: %', '{adm_esc}';
    END IF;

    INSERT INTO public.his_vital_signs
        (adm_no, hzbh, dept_code, temperature, systolic_bp, diastolic_bp, heart_rate, recorder, note)
    VALUES
        (v_adm.adm_no, v_adm.hzbh, v_adm.dept_code, {temp}, {sbp}, {dbp}, {hr}, '{rec_esc}', '{note_esc}');

    INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value)
    VALUES ('{op_esc}', 'VITALS', 'HIS_ADM', v_adm.adm_no, '-',
            'T:{temp}℃ BP:{sbp}/{dbp} HR:{hr}');

    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
    VALUES ('VITALS_LOG', 'ward', 'ward', v_adm.dept_code, v_adm.adm_no, '{sql_escape(evt_summary)}', {is_alert});
END $$;
COMMIT;"""
    exec_pg(sql)
    return {"ok": True, "adm_no": adm_no, "is_alert": is_alert}


def transfer_bed_or_dept(payload: dict, user: dict):
    adm_no = _require_id(payload.get("adm_no"), "住院号")
    to_dept = str(payload.get("to_dept_code", "")).strip().upper()
    to_bed = _require_id(payload.get("to_bed_no"), "目标床位号")
    to_doc = str(payload.get("to_doctor_emp_no", "")).strip().upper()
    reason = str(payload.get("reason", "")).strip() or "临床病情需要转床/转科"

    if not DEPT_RE.match(to_dept):
        raise ValueError("非法目标科室编码")
    if to_doc and not EMP_RE.match(to_doc):
        raise ValueError("非法目标管床医生工号")
    if len(reason) > 150:
        raise ValueError("转床/转科原因不可超过 150 字")

    adm_esc = sql_escape(adm_no)
    to_bed_esc = sql_escape(to_bed)
    to_doc_esc = sql_escape(to_doc)
    reason_esc = sql_escape(reason)
    op_esc = sql_escape(user["username"])

    sql = f"""BEGIN;
DO $$
DECLARE
    v_adm RECORD;
    v_target_bed RECORD;
    v_next_doc VARCHAR(20);
BEGIN
    SELECT adm_no, dept_code, bed_no, doctor_emp_no, status
    INTO v_adm
    FROM public.his_admissions
    WHERE adm_no = '{adm_esc}' AND status = 'ADMITTED'
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION '未找到在院记录或患者已出院: %', '{adm_esc}';
    END IF;
    IF v_adm.bed_no = '{to_bed_esc}' THEN
        RAISE EXCEPTION '目标床位与当前床位相同，无需转床';
    END IF;

    -- Lock old and target beds in deterministic order to avoid concurrent deadlocks
    PERFORM 1 FROM public.his_beds
    WHERE bed_no IN (v_adm.bed_no, '{to_bed_esc}')
    ORDER BY bed_no
    FOR UPDATE;

    SELECT bed_no, dept_code, status
    INTO v_target_bed
    FROM public.his_beds
    WHERE bed_no = '{to_bed_esc}';

    IF NOT FOUND THEN
        RAISE EXCEPTION '未找到目标床位: %', '{to_bed_esc}';
    END IF;
    IF v_target_bed.dept_code <> '{to_dept}' THEN
        RAISE EXCEPTION '目标床位 % 属于科室 %，与目标科室 % 不一致', v_target_bed.bed_no, v_target_bed.dept_code, '{to_dept}';
    END IF;
    IF v_target_bed.status <> 'EMPTY' THEN
        RAISE EXCEPTION '目标床位 % 当前非空闲状态', v_target_bed.bed_no;
    END IF;

    IF '{to_doc_esc}' <> '' THEN
        PERFORM 1 FROM public.mdm_employees
        WHERE emp_no = '{to_doc_esc}' AND dept_code = '{to_dept}' AND status = 1;
        IF NOT FOUND THEN
            RAISE EXCEPTION '指定管床医生不属于目标科室或已停用: %', '{to_doc_esc}';
        END IF;
        v_next_doc := '{to_doc_esc}';
    ELSIF v_adm.dept_code <> '{to_dept}' THEN
        SELECT emp_no INTO v_next_doc
        FROM public.mdm_employees
        WHERE dept_code = '{to_dept}' AND status = 1
        ORDER BY emp_no
        LIMIT 1;
        IF v_next_doc IS NULL THEN
            RAISE EXCEPTION '目标科室暂无在职医生可接管: %', '{to_dept}';
        END IF;
    ELSE
        v_next_doc := v_adm.doctor_emp_no;
    END IF;

    UPDATE public.his_beds
    SET status = 'EMPTY', current_adm_no = NULL
    WHERE bed_no = v_adm.bed_no AND current_adm_no = '{adm_esc}';
    IF NOT FOUND THEN
        RAISE EXCEPTION '原床位状态异常，无法释放: %', v_adm.bed_no;
    END IF;

    UPDATE public.his_beds
    SET status = 'OCCUPIED', current_adm_no = '{adm_esc}'
    WHERE bed_no = '{to_bed_esc}' AND status = 'EMPTY';
    IF NOT FOUND THEN
        RAISE EXCEPTION '目标床位占用冲突: %', '{to_bed_esc}';
    END IF;

    UPDATE public.his_admissions
    SET dept_code = '{to_dept}',
        bed_no = '{to_bed_esc}',
        doctor_emp_no = v_next_doc
    WHERE adm_no = '{adm_esc}' AND status = 'ADMITTED';

    INSERT INTO public.his_bed_transfers (adm_no, from_dept_code, from_bed_no, to_dept_code, to_bed_no, reason, operator)
    VALUES ('{adm_esc}', v_adm.dept_code, v_adm.bed_no, '{to_dept}', '{to_bed_esc}', '{reason_esc}', '{op_esc}');

    INSERT INTO public.mdm_audit_log (operator, action, entity_type, entity_id, old_value, new_value)
    VALUES ('{op_esc}', 'BED_TRANSFER', 'HIS_ADM', '{adm_esc}',
            v_adm.dept_code || '/' || v_adm.bed_no, '{to_dept}/{to_bed_esc} ({reason_esc})');

    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
    VALUES ('BED_TRANSFER', 'ward', 'ward', '{to_dept}', '{adm_esc}',
            '在院患者完成转床/转科，原床位已释放且病区床位矩阵已实时同步', 0);
END $$;
COMMIT;"""
    exec_pg(sql)
    return {"ok": True, "adm_no": adm_no, "to_dept_code": to_dept, "to_bed_no": to_bed}
