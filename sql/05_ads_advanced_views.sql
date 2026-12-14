-- ============================================================================
-- 05_ads_advanced_views.sql
-- 高级医院运营分析与 TraceOps 数据可信度信号视图
-- 设计原则：先按业务粒度分别聚合再关联，彻底杜绝一对多 JOIN 指标翻倍。
-- ============================================================================

-- 1. 科室运营质量与成本控制视图（国考核心指标：药占比 / 耗材比 / 次均费用 / DRG 盈亏）
CREATE OR REPLACE VIEW public.ads_dept_quality_cost AS
WITH mz_dept AS (
    SELECT
        ksdm AS dept_code,
        COUNT(*) AS mz_visits,
        COUNT(*) FILTER (WHERE xgbz = 2) AS mz_refund_rows,
        SUM(zfy) AS mz_revenue,
        SUM(ybje) AS mz_insurance,
        SUM(drug_fee) AS mz_drug_fee,
        ROUND(AVG(zfy), 2) AS mz_avg_fee
    FROM public.ods_mz_jsmxb
    GROUP BY ksdm
),
zy_dept AS (
    SELECT
        ksdm AS dept_code,
        COUNT(*) AS zy_discharges,
        ROUND(AVG(zyts), 1) AS avg_stay_days,
        SUM(zfy) AS zy_revenue,
        SUM(ybje) AS zy_insurance,
        SUM(drug_fee) AS zy_drug_fee,
        SUM(material_fee) AS zy_material_fee,
        SUM(drg_pay_std) AS zy_drg_pay_std,
        SUM(drg_pay_std - zfy) AS drg_balance,
        ROUND(AVG(zfy), 2) AS zy_avg_fee
    FROM public.ods_zy_jsmxb
    GROUP BY ksdm
)
SELECT
    d.dept_code,
    d.dept_name,
    d.dept_type,
    COALESCE(m.mz_visits, 0) AS mz_visits,
    COALESCE(m.mz_refund_rows, 0) AS mz_refund_rows,
    COALESCE(m.mz_revenue, 0) AS mz_revenue,
    COALESCE(m.mz_avg_fee, 0) AS mz_avg_fee,
    COALESCE(z.zy_discharges, 0) AS zy_discharges,
    COALESCE(z.avg_stay_days, 0) AS avg_stay_days,
    COALESCE(z.zy_revenue, 0) AS zy_revenue,
    COALESCE(z.zy_avg_fee, 0) AS zy_avg_fee,
    COALESCE(m.mz_revenue, 0) + COALESCE(z.zy_revenue, 0) AS total_revenue,
    ROUND(
        (COALESCE(m.mz_drug_fee, 0) + COALESCE(z.zy_drug_fee, 0)) * 100.0
        / NULLIF(COALESCE(m.mz_revenue, 0) + COALESCE(z.zy_revenue, 0), 0),
        2
    ) AS drug_ratio_pct,
    ROUND(
        COALESCE(z.zy_material_fee, 0) * 100.0
        / NULLIF(COALESCE(z.zy_revenue, 0), 0),
        2
    ) AS material_ratio_pct,
    COALESCE(z.zy_drg_pay_std, 0) AS zy_drg_pay_std,
    COALESCE(z.drg_balance, 0) AS drg_balance
FROM public.mdm_departments d
LEFT JOIN mz_dept m ON d.dept_code = m.dept_code
LEFT JOIN zy_dept z ON d.dept_code = z.dept_code
WHERE d.dept_type = '临床'
ORDER BY total_revenue DESC;

-- 2. 医生工作量与排班出勤汇总视图
CREATE OR REPLACE VIEW public.ads_doctor_workload AS
WITH mz_doc AS (
    SELECT
        emp_no,
        COUNT(*) AS mz_visits,
        SUM(zfy) AS mz_revenue,
        ROUND(AVG(zfy), 2) AS mz_avg_fee
    FROM public.ods_mz_jsmxb
    WHERE emp_no IS NOT NULL
    GROUP BY emp_no
),
zy_doc AS (
    SELECT
        emp_no,
        COUNT(*) AS zy_discharges,
        SUM(zfy) AS zy_revenue,
        SUM(drg_pay_std - zfy) AS drg_balance
    FROM public.ods_zy_jsmxb
    WHERE emp_no IS NOT NULL
    GROUP BY emp_no
),
jc_doc AS (
    SELECT
        order_emp_no AS emp_no,
        COUNT(*) AS ordered_exams,
        COUNT(*) FILTER (WHERE is_critical = 1) AS critical_exams
    FROM public.ods_mz_jcmxb
    WHERE order_emp_no IS NOT NULL
    GROUP BY order_emp_no
),
sched_doc AS (
    SELECT
        emp_no,
        COUNT(*) FILTER (WHERE status = 'OPEN') AS open_shifts,
        COUNT(*) FILTER (WHERE status IN ('SUSPENDED', 'LEAVE')) AS off_shifts
    FROM public.ops_doctor_schedule
    GROUP BY emp_no
)
SELECT
    e.emp_no,
    e.emp_name,
    e.title,
    e.dept_code,
    d.dept_name,
    e.status,
    COALESCE(m.mz_visits, 0) AS mz_visits,
    COALESCE(m.mz_revenue, 0) AS mz_revenue,
    COALESCE(m.mz_avg_fee, 0) AS mz_avg_fee,
    COALESCE(z.zy_discharges, 0) AS zy_discharges,
    COALESCE(z.zy_revenue, 0) AS zy_revenue,
    COALESCE(z.drg_balance, 0) AS drg_balance,
    COALESCE(j.ordered_exams, 0) AS ordered_exams,
    COALESCE(j.critical_exams, 0) AS critical_exams,
    COALESCE(s.open_shifts, 0) AS open_shifts,
    COALESCE(s.off_shifts, 0) AS off_shifts
FROM public.mdm_employees e
JOIN public.mdm_departments d ON e.dept_code = d.dept_code
LEFT JOIN mz_doc m ON e.emp_no = m.emp_no
LEFT JOIN zy_doc z ON e.emp_no = z.emp_no
LEFT JOIN jc_doc j ON e.emp_no = j.emp_no
LEFT JOIN sched_doc s ON e.emp_no = s.emp_no
ORDER BY (COALESCE(m.mz_revenue, 0) + COALESCE(z.zy_revenue, 0)) DESC, e.emp_no;

-- 3. 医技检查效率与设备稳定性视图
CREATE OR REPLACE VIEW public.ads_exam_efficiency AS
WITH exam_agg AS (
    SELECT
        zxksdm AS exec_dept_code,
        zxksmc AS exec_dept_name,
        COALESCE(device_id, 'UNASSIGNED') AS device_id,
        jcxm AS exam_item,
        COUNT(DISTINCT jzlsh) AS exam_visits,
        COUNT(*) AS exam_items,
        SUM(jcfy) AS exam_fee,
        ROUND(AVG(wait_minutes), 1) AS avg_wait_min,
        COUNT(*) FILTER (WHERE is_critical = 1) AS critical_cnt
    FROM public.ods_mz_jcmxb
    GROUP BY zxksdm, zxksmc, COALESCE(device_id, 'UNASSIGNED'), jcxm
),
dev_agg AS (
    SELECT
        device_id,
        COUNT(*) FILTER (WHERE status = 'FAULT') AS fault_days,
        COALESCE(SUM(downtime_hours), 0) AS total_downtime_hours
    FROM public.ops_device_log
    GROUP BY device_id
)
SELECT
    e.exec_dept_code,
    e.exec_dept_name,
    e.device_id,
    e.exam_item,
    e.exam_visits,
    e.exam_items,
    e.exam_fee,
    e.avg_wait_min,
    e.critical_cnt,
    COALESCE(dv.fault_days, 0) AS fault_days,
    COALESCE(dv.total_downtime_hours, 0) AS total_downtime_hours
FROM exam_agg e
LEFT JOIN dev_agg dv ON e.device_id = dv.device_id
ORDER BY e.exam_fee DESC;

-- 4. 患者全周期 360 汇总视图（串联门诊 + 检查 + 住院）
CREATE OR REPLACE VIEW public.ads_patient_360_summary AS
WITH mz_pt AS (
    SELECT
        hzbh,
        COUNT(*) AS mz_visits,
        SUM(zfy) AS mz_total_fee,
        MAX(jsrq) AS last_mz_date,
        STRING_AGG(DISTINCT ksmc, '、' ORDER BY ksmc) AS mz_depts
    FROM public.ods_mz_jsmxb
    GROUP BY hzbh
),
jc_pt AS (
    SELECT
        m.hzbh,
        COUNT(*) AS exam_items,
        COUNT(*) FILTER (WHERE j.is_critical = 1) AS critical_exams
    FROM public.ods_mz_jcmxb j
    JOIN public.ods_mz_jsmxb m ON j.jzlsh = m.jzlsh
    GROUP BY m.hzbh
),
zy_pt AS (
    SELECT
        hzbh,
        COUNT(*) AS zy_discharges,
        SUM(zyts) AS total_stay_days,
        SUM(zfy) AS zy_total_fee,
        MAX(cyrq) AS last_zy_date
    FROM public.ods_zy_jsmxb
    WHERE hzbh IS NOT NULL
    GROUP BY hzbh
),
all_pts AS (
    SELECT hzbh FROM mz_pt
    UNION
    SELECT hzbh FROM zy_pt
)
SELECT
    p.hzbh,
    COALESCE(m.mz_visits, 0) AS mz_visits,
    COALESCE(j.exam_items, 0) AS exam_items,
    COALESCE(j.critical_exams, 0) AS critical_exams,
    COALESCE(z.zy_discharges, 0) AS zy_discharges,
    COALESCE(z.total_stay_days, 0) AS total_stay_days,
    COALESCE(m.mz_total_fee, 0) + COALESCE(z.zy_total_fee, 0) AS total_fee,
    GREATEST(m.last_mz_date, z.last_zy_date) AS last_visit_date,
    COALESCE(m.mz_depts, '-') AS mz_depts
FROM all_pts p
LEFT JOIN mz_pt m ON p.hzbh = m.hzbh
LEFT JOIN jc_pt j ON p.hzbh = j.hzbh
LEFT JOIN zy_pt z ON p.hzbh = z.hzbh
ORDER BY (COALESCE(m.mz_visits, 0) + COALESCE(z.zy_discharges, 0)) DESC, last_visit_date DESC;

-- 5. 每日数据可信度自动巡检信号视图（供 BI 红绿灯徽章与 TraceOps 快速扫描，含单科室与全院 ALL 粒度）
CREATE OR REPLACE VIEW public.ads_daily_trust_signals AS
WITH wh_mz AS (
    SELECT
        jsrq AS biz_date,
        COALESCE(ksdm, 'ALL') AS dept_code,
        COUNT(*) AS warehouse_rows,
        COUNT(*) FILTER (WHERE xgbz = 2) AS warehouse_refund_rows,
        SUM(zfy) AS warehouse_amount
    FROM public.ods_mz_jsmxb
    GROUP BY GROUPING SETS ((jsrq, ksdm), (jsrq))
),
src_mz AS (
    SELECT
        biz_date,
        dept_code,
        source_rows,
        source_amount,
        refund_rows,
        source_available
    FROM public.source_recon_snapshot
    WHERE target_table = 'ods_mz_jsmxb'
),
batch_mz AS (
    SELECT
        biz_date,
        dept_code,
        COUNT(*) AS batch_cnt,
        COALESCE(SUM(failed_rows), 0) AS total_failed_rows,
        BOOL_OR(status IN ('PARTIAL_FAIL', 'FAILED')) AS has_failed_batch,
        STRING_AGG(error_msg, '; ') FILTER (WHERE error_msg IS NOT NULL AND error_msg <> '') AS batch_errors
    FROM public.etl_batch_log
    WHERE target_table = 'ods_mz_jsmxb'
    GROUP BY biz_date, dept_code
),
sched_alert AS (
    SELECT
        biz_date,
        COALESCE(dept_code, 'ALL') AS dept_code,
        COUNT(DISTINCT emp_no) FILTER (WHERE status IN ('SUSPENDED', 'LEAVE')) AS off_doctor_cnt
    FROM public.ops_doctor_schedule
    GROUP BY GROUPING SETS ((biz_date, dept_code), (biz_date))
),
keys AS (
    SELECT biz_date, dept_code FROM wh_mz
    UNION
    SELECT biz_date, dept_code FROM src_mz
)
SELECT
    k.biz_date,
    k.dept_code,
    CASE WHEN k.dept_code = 'ALL' THEN '全院汇总' ELSE d.dept_name END AS dept_name,
    COALESCE(c.is_holiday, FALSE) AS is_holiday,
    c.holiday_name,
    COALESCE(s.source_available, FALSE) AS source_available,
    s.source_rows,
    COALESCE(w.warehouse_rows, 0) AS warehouse_rows,
    COALESCE(w.warehouse_refund_rows, 0) AS warehouse_refund_rows,
    CASE
        WHEN COALESCE(s.source_available, FALSE) = FALSE OR s.source_rows IS NULL THEN NULL
        ELSE s.source_rows - COALESCE(w.warehouse_rows, 0)
    END AS row_gap,
    s.source_amount,
    COALESCE(w.warehouse_amount, 0) AS warehouse_amount,
    CASE
        WHEN COALESCE(s.source_available, FALSE) = FALSE OR s.source_amount IS NULL THEN NULL
        ELSE s.source_amount - COALESCE(w.warehouse_amount, 0)
    END AS amount_gap,
    COALESCE(b.total_failed_rows, 0) AS batch_failed_rows,
    COALESCE(b.has_failed_batch, FALSE) AS has_failed_batch,
    b.batch_errors,
    COALESCE(sc.off_doctor_cnt, 0) AS off_doctor_cnt,
    CASE
        WHEN COALESCE(s.source_available, FALSE) = FALSE OR s.source_rows IS NULL OR s.source_amount IS NULL THEN 'INSUFFICIENT_EVIDENCE'
        WHEN COALESCE(w.warehouse_refund_rows, 0) > 0 AND COALESCE(w.warehouse_rows, 0) > s.source_rows THEN 'METRIC_INFLATION'
        WHEN s.source_rows > COALESCE(w.warehouse_rows, 0) AND COALESCE(b.has_failed_batch, FALSE)
             AND (COALESCE(b.batch_errors, '') ILIKE '%映射%' OR COALESCE(b.batch_errors, '') ILIKE '%mapping%') THEN 'MAPPING_ORPHAN'
        WHEN s.source_rows > COALESCE(w.warehouse_rows, 0) AND COALESCE(b.has_failed_batch, FALSE) THEN 'PIPELINE_GAP'
        WHEN s.source_rows <> COALESCE(w.warehouse_rows, 0)
             OR s.source_amount <> COALESCE(w.warehouse_amount, 0) THEN 'RECON_MISMATCH'
        WHEN COALESCE(sc.off_doctor_cnt, 0) > 0 THEN 'CONTEXT_ALERT'
        ELSE 'TRUSTED'
    END AS trust_signal
FROM keys k
LEFT JOIN public.mdm_departments d ON k.dept_code = d.dept_code
LEFT JOIN public.dim_calendar c ON k.biz_date = c.biz_date
LEFT JOIN wh_mz w ON k.biz_date = w.biz_date AND k.dept_code = w.dept_code
LEFT JOIN src_mz s ON k.biz_date = s.biz_date AND k.dept_code = s.dept_code
LEFT JOIN batch_mz b ON k.biz_date = b.biz_date AND k.dept_code = b.dept_code
LEFT JOIN sched_alert sc ON k.biz_date = sc.biz_date AND k.dept_code = sc.dept_code
ORDER BY k.biz_date DESC, k.dept_code;
