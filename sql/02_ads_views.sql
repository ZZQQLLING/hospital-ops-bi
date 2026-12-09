-- 1. 全院每日核心运营日报视图 (先分别按日汇总再 FULL JOIN，彻底杜绝一对多金额翻倍)
CREATE OR REPLACE VIEW public.ads_daily_hospital_ops AS
WITH mz AS (
    SELECT
        jsrq AS biz_date,
        COUNT(*) AS mz_visits,
        SUM(zfy) AS mz_revenue,
        SUM(ybje) AS mz_insurance,
        SUM(zfje) AS mz_self_pay
    FROM public.ods_mz_jsmxb
    GROUP BY jsrq
),
jc AS (
    SELECT
        jcrq AS biz_date,
        COUNT(DISTINCT jzlsh) AS exam_visits,
        COUNT(*) AS exam_items,
        SUM(jcfy) AS exam_fee
    FROM public.ods_mz_jcmxb
    GROUP BY jcrq
),
zy AS (
    SELECT
        cyrq AS biz_date,
        COUNT(*) AS zy_discharges,
        ROUND(AVG(zyts), 1) AS avg_stay_days,
        SUM(zfy) AS zy_revenue,
        SUM(ybje) AS zy_insurance,
        SUM(zfje) AS zy_self_pay
    FROM public.ods_zy_jsmxb
    GROUP BY cyrq
),
all_dates AS (
    SELECT biz_date FROM mz
    UNION SELECT biz_date FROM jc
    UNION SELECT biz_date FROM zy
)
SELECT
    d.biz_date,
    COALESCE(mz.mz_visits, 0) AS mz_visits,
    COALESCE(mz.mz_revenue, 0) AS mz_revenue,
    COALESCE(mz.mz_insurance, 0) AS mz_insurance,
    COALESCE(zy.zy_discharges, 0) AS zy_discharges,
    COALESCE(zy.avg_stay_days, 0) AS avg_stay_days,
    COALESCE(zy.zy_revenue, 0) AS zy_revenue,
    COALESCE(zy.zy_insurance, 0) AS zy_insurance,
    COALESCE(mz.mz_revenue, 0) + COALESCE(zy.zy_revenue, 0) AS total_revenue,
    COALESCE(mz.mz_insurance, 0) + COALESCE(zy.zy_insurance, 0) AS total_insurance,
    ROUND(
        (COALESCE(mz.mz_insurance, 0) + COALESCE(zy.zy_insurance, 0)) * 100.0
        / NULLIF(COALESCE(mz.mz_revenue, 0) + COALESCE(zy.zy_revenue, 0), 0),
        2
    ) AS insurance_ratio_pct,
    COALESCE(jc.exam_visits, 0) AS exam_visits,
    COALESCE(jc.exam_items, 0) AS exam_items,
    COALESCE(jc.exam_fee, 0) AS exam_fee
FROM all_dates d
LEFT JOIN mz ON d.biz_date = mz.biz_date
LEFT JOIN jc ON d.biz_date = jc.biz_date
LEFT JOIN zy ON d.biz_date = zy.biz_date
ORDER BY d.biz_date;

-- 2. 各临床科室全院收入排行视图
CREATE OR REPLACE VIEW public.ads_dept_revenue_rank AS
WITH mz_dept AS (
    SELECT ksdm, ksmc, COUNT(*) AS mz_visits, SUM(zfy) AS mz_revenue, SUM(ybje) AS mz_insurance
    FROM public.ods_mz_jsmxb
    GROUP BY ksdm, ksmc
),
zy_dept AS (
    SELECT ksdm, ksmc, COUNT(*) AS zy_discharges, SUM(zfy) AS zy_revenue, SUM(ybje) AS zy_insurance
    FROM public.ods_zy_jsmxb
    GROUP BY ksdm, ksmc
)
SELECT
    COALESCE(m.ksdm, z.ksdm) AS dept_code,
    COALESCE(m.ksmc, z.ksmc) AS dept_name,
    COALESCE(m.mz_visits, 0) AS mz_visits,
    COALESCE(m.mz_revenue, 0) AS mz_revenue,
    COALESCE(z.zy_discharges, 0) AS zy_discharges,
    COALESCE(z.zy_revenue, 0) AS zy_revenue,
    COALESCE(m.mz_revenue, 0) + COALESCE(z.zy_revenue, 0) AS total_revenue,
    COALESCE(m.mz_insurance, 0) + COALESCE(z.zy_insurance, 0) AS total_insurance
FROM mz_dept m
FULL OUTER JOIN zy_dept z ON m.ksdm = z.ksdm
ORDER BY total_revenue DESC;

-- 3. 门诊检查执行科室与项目汇总视图
CREATE OR REPLACE VIEW public.ads_exam_summary AS
SELECT
    zxksdm AS exec_dept_code,
    zxksmc AS exec_dept_name,
    jcxm AS exam_item,
    COUNT(DISTINCT jzlsh) AS exam_visits,
    COUNT(*) AS exam_items,
    SUM(jcfy) AS exam_fee
FROM public.ods_mz_jcmxb
GROUP BY zxksdm, zxksmc, jcxm
ORDER BY exam_fee DESC;
