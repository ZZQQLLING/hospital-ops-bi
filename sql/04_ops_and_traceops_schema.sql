-- ============================================================================
-- 04_ops_and_traceops_schema.sql
-- Hospital Ops BI + TraceOps 扩展数仓 Schema (100% 向后兼容 01/02/03 脚本)
-- 说明：
--   1. 平滑扩展现有 3 张 ODS 明细表字段，不破坏旧 SeaTunnel 脚本与旧 API 查询；
--   2. 新增业务上下文表（日历/医生排班停诊/医技设备故障日志）；
--   3. 新增数仓可信度与 TraceOps 观测元数据表（ETL批次日志/源库对账快照/排查审计）。
-- ============================================================================

-- 1. 平滑扩展现有 ODS 表字段
ALTER TABLE public.ods_mz_jsmxb
    ADD COLUMN IF NOT EXISTS emp_no     VARCHAR(20),
    ADD COLUMN IF NOT EXISTS ins_type   VARCHAR(10) NOT NULL DEFAULT '01',
    ADD COLUMN IF NOT EXISTS diag_code  VARCHAR(20),
    ADD COLUMN IF NOT EXISTS diag_name  VARCHAR(60),
    ADD COLUMN IF NOT EXISTS drug_fee   NUMERIC(10,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS visit_hour SMALLINT NOT NULL DEFAULT 9,
    ADD COLUMN IF NOT EXISTS xgbz       SMALLINT NOT NULL DEFAULT 0;

ALTER TABLE public.ods_mz_jcmxb
    ADD COLUMN IF NOT EXISTS order_emp_no VARCHAR(20),
    ADD COLUMN IF NOT EXISTS device_id    VARCHAR(20),
    ADD COLUMN IF NOT EXISTS wait_minutes INT NOT NULL DEFAULT 25,
    ADD COLUMN IF NOT EXISTS is_critical  SMALLINT NOT NULL DEFAULT 0;

ALTER TABLE public.ods_zy_jsmxb
    ADD COLUMN IF NOT EXISTS hzbh         VARCHAR(20),
    ADD COLUMN IF NOT EXISTS emp_no       VARCHAR(20),
    ADD COLUMN IF NOT EXISTS ins_type     VARCHAR(10) NOT NULL DEFAULT '01',
    ADD COLUMN IF NOT EXISTS drg_code     VARCHAR(20),
    ADD COLUMN IF NOT EXISTS drg_name     VARCHAR(60),
    ADD COLUMN IF NOT EXISTS drg_pay_std  NUMERIC(12,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS drug_fee     NUMERIC(12,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS material_fee NUMERIC(12,2) NOT NULL DEFAULT 0;

-- 2. 业务上下文与维度表
-- 2.1 日期与节假日/天气维度表
CREATE TABLE IF NOT EXISTS public.dim_calendar (
    biz_date     DATE PRIMARY KEY,
    day_of_week  SMALLINT NOT NULL CHECK (day_of_week BETWEEN 1 AND 7), -- 1=周一 ... 7=周日
    is_weekend   BOOLEAN NOT NULL DEFAULT FALSE,
    is_holiday   BOOLEAN NOT NULL DEFAULT FALSE,
    holiday_name VARCHAR(40),
    weather_tag  VARCHAR(20) NOT NULL DEFAULT '晴'
);

-- 2.2 医生每日排班与停诊记录表（关联 mdm_departments / mdm_employees）
CREATE TABLE IF NOT EXISTS public.ops_doctor_schedule (
    sched_id       SERIAL PRIMARY KEY,
    biz_date       DATE NOT NULL,
    dept_code      VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    emp_no         VARCHAR(20) NOT NULL REFERENCES public.mdm_employees(emp_no),
    shift_type     VARCHAR(16) NOT NULL CHECK (shift_type IN ('AM', 'PM')),
    status         VARCHAR(16) NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'SUSPENDED', 'LEAVE')),
    suspend_reason VARCHAR(100),
    UNIQUE (biz_date, emp_no, shift_type)
);

-- 2.3 医技设备运行与故障日志表
CREATE TABLE IF NOT EXISTS public.ops_device_log (
    log_id         SERIAL PRIMARY KEY,
    biz_date       DATE NOT NULL,
    device_id      VARCHAR(20) NOT NULL,
    device_name    VARCHAR(60) NOT NULL,
    dept_code      VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    status         VARCHAR(16) NOT NULL DEFAULT 'NORMAL' CHECK (status IN ('NORMAL', 'MAINTENANCE', 'FAULT')),
    downtime_hours NUMERIC(4,1) NOT NULL DEFAULT 0 CHECK (downtime_hours >= 0 AND downtime_hours <= 24),
    note           VARCHAR(200),
    UNIQUE (biz_date, device_id)
);

-- 3. 数仓观测与 TraceOps 可信度元数据表
-- 3.1 ETL 批次执行日志（SeaTunnel / 批量任务）
CREATE TABLE IF NOT EXISTS public.etl_batch_log (
    batch_id     VARCHAR(40) PRIMARY KEY,
    biz_date     DATE NOT NULL,
    target_table VARCHAR(50) NOT NULL,
    dept_code    VARCHAR(10) NOT NULL DEFAULT 'ALL', -- 'ALL' 或 'D01'..'D09'
    source_rows  INT NOT NULL DEFAULT 0,
    loaded_rows  INT NOT NULL DEFAULT 0,
    failed_rows  INT NOT NULL DEFAULT 0,
    status       VARCHAR(20) NOT NULL CHECK (status IN ('SUCCESS', 'PARTIAL_FAIL', 'FAILED')),
    error_msg    TEXT,
    duration_sec NUMERIC(8,2) NOT NULL DEFAULT 0,
    created_at   TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 3.2 源系统按日/科室对账快照（source_available=FALSE 时允许 source_rows/source_amount 为 NULL）
CREATE TABLE IF NOT EXISTS public.source_recon_snapshot (
    biz_date         DATE NOT NULL,
    target_table     VARCHAR(50) NOT NULL,
    dept_code        VARCHAR(10) NOT NULL,
    source_rows      INT,
    source_amount    NUMERIC(14,2),
    refund_rows      INT NOT NULL DEFAULT 0,
    source_available BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (biz_date, target_table, dept_code)
);

-- 3.3 TraceOps 排查审计日志表
CREATE TABLE IF NOT EXISTS public.traceops_audit_log (
    audit_id      SERIAL PRIMARY KEY,
    operator      VARCHAR(30) NOT NULL,
    mode          VARCHAR(20) NOT NULL, -- replay / baseline / ollama / api
    model_name    VARCHAR(60),
    biz_date      DATE,
    metric_name   VARCHAR(40),
    dept_code     VARCHAR(10),
    status        VARCHAR(40) NOT NULL,
    answer        TEXT NOT NULL,
    evidence_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    llm_tokens    INT NOT NULL DEFAULT 0,
    latency_ms    INT NOT NULL DEFAULT 0,
    created_at    TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 4. 高频查询索引（支撑 90 天万级数据快速聚合与下钻）
CREATE INDEX IF NOT EXISTS idx_ods_mz_jsmxb_jsrq_ksdm ON public.ods_mz_jsmxb (jsrq, ksdm);
CREATE INDEX IF NOT EXISTS idx_ods_mz_jsmxb_hzbh      ON public.ods_mz_jsmxb (hzbh);
CREATE INDEX IF NOT EXISTS idx_ods_mz_jsmxb_emp_no    ON public.ods_mz_jsmxb (emp_no);
CREATE INDEX IF NOT EXISTS idx_ods_mz_jcmxb_jcrq_ksdm ON public.ods_mz_jcmxb (jcrq, zxksdm);
CREATE INDEX IF NOT EXISTS idx_ods_mz_jcmxb_jzlsh     ON public.ods_mz_jcmxb (jzlsh);
CREATE INDEX IF NOT EXISTS idx_ods_zy_jsmxb_cyrq_ksdm ON public.ods_zy_jsmxb (cyrq, ksdm);
CREATE INDEX IF NOT EXISTS idx_ods_zy_jsmxb_hzbh      ON public.ods_zy_jsmxb (hzbh);
CREATE INDEX IF NOT EXISTS idx_ops_sched_date_dept    ON public.ops_doctor_schedule (biz_date, dept_code);
CREATE INDEX IF NOT EXISTS idx_ops_device_date_dept   ON public.ops_device_log (biz_date, dept_code);
CREATE INDEX IF NOT EXISTS idx_etl_batch_date_table   ON public.etl_batch_log (biz_date, target_table, dept_code);
CREATE INDEX IF NOT EXISTS idx_traceops_audit_created ON public.traceops_audit_log (created_at DESC);
