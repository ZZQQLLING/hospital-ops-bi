-- ============================================================================
-- 06_his_tables.sql
-- 一体化 Mini HIS 核心业务表（独立 his_* 命名空间，与 01/02/03 及 rich 分支零冲突）
-- 覆盖主干流程：
--   患者建档 -> 门诊挂号 -> 医生工作站(电子处方/检验申请/住院证) -> 检验科回传
--   -> 门诊收费划价与模拟发票(实时同步 ods_mz_jsmxb/ods_mz_jcmxb)
--   -> 门诊/住院药房发药 + 药库总库存与调拨补货
--   -> 住院登记/预交押金/病房床位分配/出院结算(实时同步 ods_zy_jsmxb)
-- 100% 合成模拟数据，幂等可重复执行。
-- ============================================================================

-- 1. 患者主索引表 (EMPI)
CREATE TABLE IF NOT EXISTS public.his_patients (
    hzbh           VARCHAR(20) PRIMARY KEY,
    patient_name   VARCHAR(40) NOT NULL,
    gender         VARCHAR(4) NOT NULL CHECK (gender IN ('男', '女')),
    age            INT NOT NULL CHECK (age BETWEEN 0 AND 120),
    phone          VARCHAR(20) NOT NULL,
    insurance_type VARCHAR(10) NOT NULL DEFAULT '01', -- 01=职工医保(70%) 02=居民医保(55%) 03=全自费(0%)
    id_card_mask   VARCHAR(24) NOT NULL,
    id_card_hash   VARCHAR(64),
    created_at     TIMESTAMP NOT NULL DEFAULT NOW()
);

ALTER TABLE public.his_patients
    ADD COLUMN IF NOT EXISTS id_card_hash VARCHAR(64);

CREATE UNIQUE INDEX IF NOT EXISTS uq_his_patients_id_card_hash
    ON public.his_patients (id_card_hash)
    WHERE id_card_hash IS NOT NULL;

-- 2. 药品目录与药库/药房三库存表 (物资主线核心)
CREATE TABLE IF NOT EXISTS public.his_drugs (
    drug_code         VARCHAR(20) PRIMARY KEY,
    drug_name         VARCHAR(80) NOT NULL,
    spec              VARCHAR(40) NOT NULL,
    unit              VARCHAR(16) NOT NULL,
    category          VARCHAR(30) NOT NULL,
    unit_price        NUMERIC(10,2) NOT NULL CHECK (unit_price >= 0),
    warehouse_stock   INT NOT NULL DEFAULT 0 CHECK (warehouse_stock >= 0),   -- 中心药库库存
    op_pharmacy_stock INT NOT NULL DEFAULT 0 CHECK (op_pharmacy_stock >= 0), -- 门诊药房库存
    ip_pharmacy_stock INT NOT NULL DEFAULT 0 CHECK (ip_pharmacy_stock >= 0), -- 住院药房库存
    min_stock_alert   INT NOT NULL DEFAULT 20,                               -- 药房低库存预警阈值
    status            SMALLINT NOT NULL DEFAULT 1,                           -- 1=在用 0=停用
    updated_at        TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 3. 药库入库 / 药库向药房调拨发药流水表
CREATE TABLE IF NOT EXISTS public.his_drug_transfers (
    transfer_id   SERIAL PRIMARY KEY,
    drug_code     VARCHAR(20) NOT NULL REFERENCES public.his_drugs(drug_code),
    transfer_type VARCHAR(20) NOT NULL CHECK (transfer_type IN ('PROCURE_IN', 'TO_OP_PHARMACY', 'TO_IP_PHARMACY')),
    quantity      INT NOT NULL CHECK (quantity > 0),
    operator      VARCHAR(30) NOT NULL,
    note          VARCHAR(160),
    created_at    TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 4. 门诊挂号与接诊主表
CREATE TABLE IF NOT EXISTS public.his_registrations (
    reg_no          VARCHAR(24) PRIMARY KEY,
    hzbh            VARCHAR(20) NOT NULL REFERENCES public.his_patients(hzbh),
    dept_code       VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    doctor_emp_no   VARCHAR(20) NOT NULL REFERENCES public.mdm_employees(emp_no),
    reg_date        DATE NOT NULL DEFAULT CURRENT_DATE,
    reg_fee         NUMERIC(10,2) NOT NULL DEFAULT 15.00,
    chief_complaint VARCHAR(200) DEFAULT '',
    diagnosis       VARCHAR(160) DEFAULT '',
    need_admission  SMALLINT NOT NULL DEFAULT 0, -- 1=医生已开具住院证
    status          VARCHAR(20) NOT NULL DEFAULT 'WAITING'
                    CHECK (status IN ('WAITING', 'IN_CONSULT', 'TO_PAY', 'TO_DISPENSE', 'DONE', 'ADMITTED', 'CANCELLED')),
    created_at      TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 5. 电子处方主表与明细表
CREATE TABLE IF NOT EXISTS public.his_prescriptions (
    rx_no        VARCHAR(24) PRIMARY KEY,
    reg_no       VARCHAR(24) NOT NULL REFERENCES public.his_registrations(reg_no),
    hzbh         VARCHAR(20) NOT NULL REFERENCES public.his_patients(hzbh),
    dept_code    VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    doctor_emp_no VARCHAR(20) NOT NULL REFERENCES public.mdm_employees(emp_no),
    total_amount NUMERIC(10,2) NOT NULL DEFAULT 0,
    pay_status   VARCHAR(16) NOT NULL DEFAULT 'UNPAID' CHECK (pay_status IN ('UNPAID', 'PAID', 'REFUNDED')),
    dispense_status VARCHAR(16) NOT NULL DEFAULT 'PENDING' CHECK (dispense_status IN ('PENDING', 'DISPENSED', 'CANCELLED')),
    invoice_no   VARCHAR(24),
    created_at   TIMESTAMP NOT NULL DEFAULT NOW(),
    dispensed_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.his_prescription_items (
    item_id     SERIAL PRIMARY KEY,
    rx_no       VARCHAR(24) NOT NULL REFERENCES public.his_prescriptions(rx_no) ON DELETE CASCADE,
    drug_code   VARCHAR(20) NOT NULL REFERENCES public.his_drugs(drug_code),
    drug_name   VARCHAR(80) NOT NULL,
    unit_price  NUMERIC(10,2) NOT NULL,
    quantity    INT NOT NULL CHECK (quantity > 0),
    dosage      VARCHAR(80) NOT NULL DEFAULT '每日1次，每次1粒',
    subtotal    NUMERIC(10,2) NOT NULL
);

-- 6. 检验/检查申请与 LIS 回传表
CREATE TABLE IF NOT EXISTS public.his_lab_orders (
    lab_no          VARCHAR(24) PRIMARY KEY,
    reg_no          VARCHAR(24) NOT NULL REFERENCES public.his_registrations(reg_no),
    hzbh            VARCHAR(20) NOT NULL REFERENCES public.his_patients(hzbh),
    req_dept_code   VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    exec_dept_code  VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    item_name       VARCHAR(80) NOT NULL,
    fee             NUMERIC(10,2) NOT NULL DEFAULT 0,
    pay_status      VARCHAR(16) NOT NULL DEFAULT 'UNPAID' CHECK (pay_status IN ('UNPAID', 'PAID', 'REFUNDED')),
    invoice_no      VARCHAR(24),
    lab_status      VARCHAR(16) NOT NULL DEFAULT 'ORDERED' CHECK (lab_status IN ('ORDERED', 'COMPLETED')),
    result_summary  VARCHAR(240) DEFAULT '',
    is_critical     SMALLINT NOT NULL DEFAULT 0,
    reporter        VARCHAR(30) DEFAULT '',
    ordered_at      TIMESTAMP NOT NULL DEFAULT NOW(),
    reported_at     TIMESTAMP
);

-- 7. 门诊收费与电子发票表（收费时同步写入 ods_mz_jsmxb / ods_mz_jcmxb）
CREATE TABLE IF NOT EXISTS public.his_invoices (
    invoice_no      VARCHAR(24) PRIMARY KEY,
    reg_no          VARCHAR(24) NOT NULL REFERENCES public.his_registrations(reg_no),
    hzbh            VARCHAR(20) NOT NULL REFERENCES public.his_patients(hzbh),
    dept_code       VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    total_amount    NUMERIC(10,2) NOT NULL,
    insurance_pay   NUMERIC(10,2) NOT NULL,
    self_pay        NUMERIC(10,2) NOT NULL,
    pay_method      VARCHAR(20) NOT NULL DEFAULT '医保+扫码',
    status          VARCHAR(16) NOT NULL DEFAULT 'PAID' CHECK (status IN ('PAID', 'REFUNDED')),
    cashier         VARCHAR(30) NOT NULL DEFAULT 'admin',
    ods_jzlsh       VARCHAR(24),
    created_at      TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 8. 住院病区床位表
CREATE TABLE IF NOT EXISTS public.his_beds (
    bed_no          VARCHAR(20) PRIMARY KEY,
    dept_code       VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    ward_name       VARCHAR(40) NOT NULL,
    bed_fee_per_day NUMERIC(10,2) NOT NULL DEFAULT 80.00,
    status          VARCHAR(16) NOT NULL DEFAULT 'EMPTY' CHECK (status IN ('EMPTY', 'OCCUPIED', 'MAINTENANCE')),
    current_adm_no  VARCHAR(24)
);

-- 9. 住院登记、押金与出院结算表（出院时同步写入 ods_zy_jsmxb）
CREATE TABLE IF NOT EXISTS public.his_admissions (
    adm_no          VARCHAR(24) PRIMARY KEY,
    reg_no          VARCHAR(24) REFERENCES public.his_registrations(reg_no),
    hzbh            VARCHAR(20) NOT NULL REFERENCES public.his_patients(hzbh),
    dept_code       VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    doctor_emp_no   VARCHAR(20) NOT NULL REFERENCES public.mdm_employees(emp_no),
    bed_no          VARCHAR(20) NOT NULL REFERENCES public.his_beds(bed_no),
    diagnosis       VARCHAR(160) NOT NULL,
    admit_date      DATE NOT NULL DEFAULT CURRENT_DATE,
    discharge_date  DATE,
    deposit_total   NUMERIC(12,2) NOT NULL DEFAULT 0,
    incurred_fee    NUMERIC(12,2) NOT NULL DEFAULT 0,
    insurance_pay   NUMERIC(12,2) NOT NULL DEFAULT 0,
    self_pay        NUMERIC(12,2) NOT NULL DEFAULT 0,
    status          VARCHAR(16) NOT NULL DEFAULT 'ADMITTED' CHECK (status IN ('ADMITTED', 'DISCHARGED')),
    ods_zylsh       VARCHAR(24),
    created_at      TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 10. 住院押金与记账明细流水表
CREATE TABLE IF NOT EXISTS public.his_deposit_logs (
    log_id     SERIAL PRIMARY KEY,
    adm_no     VARCHAR(24) NOT NULL REFERENCES public.his_admissions(adm_no),
    log_type   VARCHAR(20) NOT NULL CHECK (log_type IN ('DEPOSIT', 'DRUG_CHARGE', 'BED_FEE', 'SETTLE_REFUND', 'SETTLE_PAY')),
    amount     NUMERIC(12,2) NOT NULL,
    operator   VARCHAR(30) NOT NULL,
    note       VARCHAR(160),
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 兼容已建表幂等补列
ALTER TABLE public.his_prescriptions ADD COLUMN IF NOT EXISTS invoice_no VARCHAR(24);
ALTER TABLE public.his_lab_orders    ADD COLUMN IF NOT EXISTS invoice_no VARCHAR(24);

-- 高频查询索引
CREATE INDEX IF NOT EXISTS idx_his_reg_date_dept   ON public.his_registrations (reg_date DESC, dept_code);
CREATE INDEX IF NOT EXISTS idx_his_rx_reg          ON public.his_prescriptions (reg_no);
CREATE INDEX IF NOT EXISTS idx_his_rx_invoice      ON public.his_prescriptions (invoice_no);
CREATE INDEX IF NOT EXISTS idx_his_lab_reg_status  ON public.his_lab_orders (reg_no, lab_status);
CREATE INDEX IF NOT EXISTS idx_his_lab_invoice     ON public.his_lab_orders (invoice_no);
CREATE INDEX IF NOT EXISTS idx_his_inv_reg         ON public.his_invoices (reg_no);
CREATE INDEX IF NOT EXISTS idx_his_adm_dept_status ON public.his_admissions (dept_code, status);

-- ============================================================================
-- 预置 100% 合成演示数据（幂等写入，开箱即可演练全链路）
-- ============================================================================

INSERT INTO public.his_patients (hzbh, patient_name, gender, age, phone, insurance_type, id_card_mask) VALUES
('P20260001', '林志明', '男', 58, '13900110001', '01', '3101011968****1234'),
('P20260002', '周婉清', '女', 46, '13900110002', '01', '3101041980****2345'),
('P20260003', '陈思远', '男', 64, '13900110003', '02', '3201021962****3456'),
('P20260004', '吴雨桐', '女', 31, '13900110004', '01', '3301061995****4567'),
('P20260005', '赵子涵', '男', 8,  '13900110005', '02', '3101152018****5678'),
('P20260006', '孙建军', '男', 71, '13900110006', '01', '3101051955****6789'),
('P20260007', '许静雯', '女', 39, '13900110007', '03', '4401031987****7890'),
('P20260008', '黄国华', '男', 52, '13900110008', '01', '3101101974****8901'),
('P20260009', '郑欣怡', '女', 27, '13900110009', '02', '3501021999****9012'),
('P20260010', '马德胜', '男', 67, '13900110010', '01', '3101071959****0123')
ON CONFLICT (hzbh) DO NOTHING;

-- 12 种常见模拟药品（DRG001/DRG004 故意设低于预警线，开箱即可演示药库调拨补货）
INSERT INTO public.his_drugs (drug_code, drug_name, spec, unit, category, unit_price, warehouse_stock, op_pharmacy_stock, ip_pharmacy_stock, min_stock_alert) VALUES
('DRG001', '阿司匹林肠溶片',       '100mg*30片', '盒', '心血管用药', 18.50, 420, 12,  85, 25),
('DRG002', '阿托伐他汀钙片',       '20mg*14片',  '盒', '心血管用药', 42.00, 360, 68,  90, 20),
('DRG003', '美托洛尔缓释片',       '47.5mg*7片', '盒', '心血管用药', 28.60, 300, 54,  60, 20),
('DRG004', '左氧氟沙星片',         '0.5g*6片',   '盒', '呼吸抗感染', 35.80, 280, 9,   48, 20),
('DRG005', '布地奈德吸入气雾剂',   '200ug*100揿','支', '呼吸用药',   96.00, 180, 34,  42, 15),
('DRG006', '塞来昔布胶囊',         '0.2g*12粒',  '盒', '骨科镇痛',   54.50, 260, 45,  64, 20),
('DRG007', '硫酸氨基葡萄糖胶囊',   '0.25g*24粒', '盒', '骨科用药',   62.00, 220, 38,  40, 15),
('DRG008', '奥美拉唑肠溶胶囊',     '20mg*14粒',  '盒', '消化用药',   24.00, 500, 82,  75, 25),
('DRG009', '铝碳酸镁咀嚼片',       '0.5g*20片',  '盒', '消化用药',   29.50, 310, 49,  52, 20),
('DRG010', '布洛芬混悬液',         '100ml/瓶',   '瓶', '儿科退热',   22.80, 240, 40,  30, 20),
('DRG011', '胞磷胆碱钠片',         '0.2g*24片',  '盒', '神经内科',   68.00, 190, 31,  44, 15),
('DRG012', '氯化钠注射液(0.9%)',   '250ml/袋',   '袋', '住院基础液', 12.00, 900, 60, 260, 50)
ON CONFLICT (drug_code) DO NOTHING;

-- 18 张病区床位（D01-D06 各 3 张）
INSERT INTO public.his_beds (bed_no, dept_code, ward_name, bed_fee_per_day, status, current_adm_no) VALUES
('D01-01', 'D01', '心内一病区', 90.00, 'OCCUPIED', 'ADM2026121401'),
('D01-02', 'D01', '心内一病区', 90.00, 'EMPTY',    NULL),
('D01-03', 'D01', '心内一病区', 90.00, 'EMPTY',    NULL),
('D02-01', 'D02', '呼吸一病区', 85.00, 'OCCUPIED', 'ADM2026121402'),
('D02-02', 'D02', '呼吸一病区', 85.00, 'EMPTY',    NULL),
('D02-03', 'D02', '呼吸一病区', 85.00, 'EMPTY',    NULL),
('D03-01', 'D03', '骨科病区',   95.00, 'EMPTY',    NULL),
('D03-02', 'D03', '骨科病区',   95.00, 'EMPTY',    NULL),
('D03-03', 'D03', '骨科病区',   95.00, 'EMPTY',    NULL),
('D04-01', 'D04', '消化病区',   80.00, 'EMPTY',    NULL),
('D04-02', 'D04', '消化病区',   80.00, 'EMPTY',    NULL),
('D04-03', 'D04', '消化病区',   80.00, 'EMPTY',    NULL),
('D05-01', 'D05', '儿科病区',   80.00, 'EMPTY',    NULL),
('D05-02', 'D05', '儿科病区',   80.00, 'EMPTY',    NULL),
('D05-03', 'D05', '儿科病区',   80.00, 'EMPTY',    NULL),
('D06-01', 'D06', '神内病区',   90.00, 'EMPTY',    NULL),
('D06-02', 'D06', '神内病区',   90.00, 'EMPTY',    NULL),
('D06-03', 'D06', '神内病区',   90.00, 'EMPTY',    NULL)
ON CONFLICT (bed_no) DO NOTHING;

-- 预置 5 条覆盖各流转节点的门诊演示挂号单
INSERT INTO public.his_registrations (reg_no, hzbh, dept_code, doctor_emp_no, reg_date, reg_fee, chief_complaint, diagnosis, need_admission, status) VALUES
('REG2026121401', 'P20260001', 'D01', 'EMP1001', '2026-12-09', 25.00, '阵发性胸闷3天，活动后加重', '', 0, 'WAITING'),
('REG2026121402', 'P20260002', 'D01', 'EMP1002', '2026-12-09', 20.00, '心悸伴头晕2日，既往高血压史', '原发性高血压2级', 0, 'IN_CONSULT'),
('REG2026121403', 'P20260004', 'D02', 'EMP1004', '2026-12-09', 25.00, '咳嗽咳痰伴低热4天', '急性支气管炎', 0, 'TO_PAY'),
('REG2026121404', 'P20260008', 'D04', 'EMP1008', '2026-12-09', 15.00, '餐后上腹隐痛1周', '慢性浅表性胃炎', 0, 'TO_DISPENSE'),
('REG2026121405', 'P20260006', 'D01', 'EMP1001', '2026-12-09', 25.00, '反复胸痛伴下肢浮肿，建议住院系统治疗', '不稳定型心绞痛', 1, 'IN_CONSULT')
ON CONFLICT (reg_no) DO NOTHING;

-- 预置检验申请单（1 条待检验科录入回传，1 条已完成回传）
INSERT INTO public.his_lab_orders (lab_no, reg_no, hzbh, req_dept_code, exec_dept_code, item_name, fee, pay_status, lab_status, result_summary, is_critical, reporter, reported_at) VALUES
('LAB2026121401', 'REG2026121402', 'P20260002', 'D01', 'D09', '心肌酶谱 + 血脂四项', 168.00, 'UNPAID', 'ORDERED', '', 0, '', NULL),
('LAB2026121402', 'REG2026121403', 'P20260004', 'D02', 'D09', '血常规 + C反应蛋白(CRP)', 75.00, 'UNPAID', 'COMPLETED', '白细胞 11.8×10^9/L(偏高)，CRP 28.4mg/L(提示细菌感染)', 0, '高宇航', NOW())
ON CONFLICT (lab_no) DO NOTHING;

-- 预置电子处方（1 张待缴费，1 张已缴费待药房发药）
INSERT INTO public.his_prescriptions (rx_no, reg_no, hzbh, dept_code, doctor_emp_no, total_amount, pay_status, dispense_status, invoice_no) VALUES
('RX2026121401', 'REG2026121403', 'P20260004', 'D02', 'EMP1004', 131.80, 'UNPAID', 'PENDING', NULL),
('RX2026121402', 'REG2026121404', 'P20260008', 'D04', 'EMP1008', 53.50,  'PAID',   'PENDING', 'INV2026121401')
ON CONFLICT (rx_no) DO NOTHING;

UPDATE public.his_prescriptions
SET invoice_no = 'INV2026121401'
WHERE rx_no = 'RX2026121402' AND invoice_no IS NULL;

INSERT INTO public.his_prescription_items (rx_no, drug_code, drug_name, unit_price, quantity, dosage, subtotal)
SELECT 'RX2026121401', 'DRG004', '左氧氟沙星片', 35.80, 1, '每日1次，每次1片，口服', 35.80
WHERE NOT EXISTS (SELECT 1 FROM public.his_prescription_items WHERE rx_no = 'RX2026121401' AND drug_code = 'DRG004');

INSERT INTO public.his_prescription_items (rx_no, drug_code, drug_name, unit_price, quantity, dosage, subtotal)
SELECT 'RX2026121401', 'DRG005', '布地奈德吸入气雾剂', 96.00, 1, '每日2次，每次1揿，吸入', 96.00
WHERE NOT EXISTS (SELECT 1 FROM public.his_prescription_items WHERE rx_no = 'RX2026121401' AND drug_code = 'DRG005');

INSERT INTO public.his_prescription_items (rx_no, drug_code, drug_name, unit_price, quantity, dosage, subtotal)
SELECT 'RX2026121402', 'DRG008', '奥美拉唑肠溶胶囊', 24.00, 1, '每日1次，早餐前口服', 24.00
WHERE NOT EXISTS (SELECT 1 FROM public.his_prescription_items WHERE rx_no = 'RX2026121402' AND drug_code = 'DRG008');

INSERT INTO public.his_prescription_items (rx_no, drug_code, drug_name, unit_price, quantity, dosage, subtotal)
SELECT 'RX2026121402', 'DRG009', '铝碳酸镁咀嚼片', 29.50, 1, '餐后1小时嚼服，每次2片', 29.50
WHERE NOT EXISTS (SELECT 1 FROM public.his_prescription_items WHERE rx_no = 'RX2026121402' AND drug_code = 'DRG009');

-- 预置已收费发票（对应 REG2026121404）
INSERT INTO public.his_invoices (invoice_no, reg_no, hzbh, dept_code, total_amount, insurance_pay, self_pay, pay_method, status, cashier, ods_jzlsh) VALUES
('INV2026121401', 'REG2026121404', 'P20260008', 'D04', 68.50, 47.95, 20.55, '职工医保+扫码', 'PAID', 'admin', 'HIS20261214001')
ON CONFLICT (invoice_no) DO NOTHING;

-- 预置 2 位在院患者及押金流水
INSERT INTO public.his_admissions (adm_no, reg_no, hzbh, dept_code, doctor_emp_no, bed_no, diagnosis, admit_date, deposit_total, incurred_fee, status) VALUES
('ADM2026121401', NULL, 'P20260003', 'D01', 'EMP1001', 'D01-01', '冠心病·心功能III级', '2026-12-06', 6000.00, 2860.00, 'ADMITTED'),
('ADM2026121402', NULL, 'P20260010', 'D02', 'EMP1004', 'D02-01', '慢性阻塞性肺疾病急性加重', '2026-12-07', 5000.00, 1940.00, 'ADMITTED')
ON CONFLICT (adm_no) DO NOTHING;

INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note)
SELECT 'ADM2026121401', 'DEPOSIT', 6000.00, 'admin', '入院预交住院押金'
WHERE NOT EXISTS (SELECT 1 FROM public.his_deposit_logs WHERE adm_no = 'ADM2026121401' AND log_type = 'DEPOSIT');

INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note)
SELECT 'ADM2026121402', 'DEPOSIT', 5000.00, 'admin', '入院预交住院押金'
WHERE NOT EXISTS (SELECT 1 FROM public.his_deposit_logs WHERE adm_no = 'ADM2026121402' AND log_type = 'DEPOSIT');
