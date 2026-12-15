-- ============================================================================
-- 07_his_clinical_ext.sql
-- Mini HIS 临床增强扩展表 & ODS 10万级性能索引（幂等可重复执行）
-- 保持独立 his_* 命名空间，与 01/02/03/06 及 feat/rich-hospital-data-v1 零冲突。
--
-- 新增能力：
--   1. ODS 查询性能索引（支撑 Tier B ~10 万行 180 天 <80ms 响应）
--   2. 药品皮试标记与处方明细皮试核对（his_drugs / his_prescription_items 幂等加列）
--   3. 标准 ICD-10 诊断字典（his_icd_dict）
--   4. 协定处方套餐（his_rx_packages / his_rx_package_items）
--   5. 门诊已发药退药回库与财务冲正流水（his_drug_returns）
--   6. 住院医嘱与护士站待执行队列（his_ward_orders）
--   7. 住院生命体征简易三测单（his_vital_signs）
--   8. 住院转床与跨科转科记录（his_bed_transfers）
--   9. 跨部门实时联动动态事件流（his_events）
-- ============================================================================

-- 1. ODS 高频分析与患者 360 查询性能索引
CREATE INDEX IF NOT EXISTS idx_ods_mz_jsmxb_jsrq_ksdm      ON public.ods_mz_jsmxb (jsrq DESC, ksdm);
CREATE INDEX IF NOT EXISTS idx_ods_mz_jsmxb_hzbh_jsrq_desc ON public.ods_mz_jsmxb (hzbh, jsrq DESC);
CREATE INDEX IF NOT EXISTS idx_ods_mz_jcmxb_jcrq           ON public.ods_mz_jcmxb (jcrq DESC);
CREATE INDEX IF NOT EXISTS idx_ods_mz_jcmxb_jzlsh     ON public.ods_mz_jcmxb (jzlsh);
CREATE INDEX IF NOT EXISTS idx_ods_zy_jsmxb_cyrq_ksdm ON public.ods_zy_jsmxb (cyrq DESC, ksdm);

-- 2. 兼容已有表幂等加列与状态约束扩展
ALTER TABLE public.his_drugs
    ADD COLUMN IF NOT EXISTS skin_test_required SMALLINT NOT NULL DEFAULT 0;

ALTER TABLE public.his_prescription_items
    ADD COLUMN IF NOT EXISTS skin_test_required SMALLINT NOT NULL DEFAULT 0;

ALTER TABLE public.his_prescription_items
    ADD COLUMN IF NOT EXISTS skin_test_result VARCHAR(16) NOT NULL DEFAULT 'NONE';

ALTER TABLE public.his_prescriptions
    DROP CONSTRAINT IF EXISTS his_prescriptions_dispense_status_check;
ALTER TABLE public.his_prescriptions
    ADD CONSTRAINT his_prescriptions_dispense_status_check
    CHECK (dispense_status IN ('PENDING', 'DISPENSED', 'CANCELLED', 'RETURNED'));

ALTER TABLE public.his_deposit_logs
    DROP CONSTRAINT IF EXISTS his_deposit_logs_log_type_check;
ALTER TABLE public.his_deposit_logs
    ADD CONSTRAINT his_deposit_logs_log_type_check
    CHECK (log_type IN ('DEPOSIT', 'DRUG_CHARGE', 'ORDER_CHARGE', 'BED_FEE', 'SETTLE_REFUND', 'SETTLE_PAY'));

-- 3. 标准 ICD-10 常见临床诊断字典表
CREATE TABLE IF NOT EXISTS public.his_icd_dict (
    icd_code  VARCHAR(16) PRIMARY KEY,
    icd_name  VARCHAR(100) NOT NULL,
    dept_code VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    category  VARCHAR(40) NOT NULL,
    is_common SMALLINT NOT NULL DEFAULT 1
);

-- 4. 协定处方套餐主表与明细表
CREATE TABLE IF NOT EXISTS public.his_rx_packages (
    pkg_code    VARCHAR(20) PRIMARY KEY,
    pkg_name    VARCHAR(80) NOT NULL,
    dept_code   VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    icd_code    VARCHAR(16) REFERENCES public.his_icd_dict(icd_code),
    description VARCHAR(160) DEFAULT '',
    status      SMALLINT NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS public.his_rx_package_items (
    pkg_item_id    SERIAL PRIMARY KEY,
    pkg_code       VARCHAR(20) NOT NULL REFERENCES public.his_rx_packages(pkg_code) ON DELETE CASCADE,
    drug_code      VARCHAR(20) NOT NULL REFERENCES public.his_drugs(drug_code),
    default_qty    INT NOT NULL DEFAULT 1 CHECK (default_qty > 0),
    default_dosage VARCHAR(80) NOT NULL DEFAULT '每日1次，每次1粒',
    UNIQUE (pkg_code, drug_code)
);

-- 5. 门诊已发药退药回库与财务冲正流水表
CREATE TABLE IF NOT EXISTS public.his_drug_returns (
    return_id     SERIAL PRIMARY KEY,
    rx_no         VARCHAR(24) NOT NULL REFERENCES public.his_prescriptions(rx_no),
    invoice_no    VARCHAR(24),
    reg_no        VARCHAR(24) NOT NULL REFERENCES public.his_registrations(reg_no),
    dept_code     VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    reason        VARCHAR(160) NOT NULL,
    refund_amount NUMERIC(10,2) NOT NULL DEFAULT 0,
    status        VARCHAR(16) NOT NULL DEFAULT 'COMPLETED' CHECK (status IN ('COMPLETED')),
    operator      VARCHAR(30) NOT NULL,
    created_at    TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 6. 住院医嘱与护士站待执行队列表
CREATE TABLE IF NOT EXISTS public.his_ward_orders (
    order_id       VARCHAR(24) PRIMARY KEY,
    adm_no         VARCHAR(24) NOT NULL REFERENCES public.his_admissions(adm_no),
    hzbh           VARCHAR(20) NOT NULL REFERENCES public.his_patients(hzbh),
    dept_code      VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    order_type     VARCHAR(16) NOT NULL CHECK (order_type IN ('DRUG', 'CURE', 'LAB')),
    drug_code      VARCHAR(20) REFERENCES public.his_drugs(drug_code),
    item_name      VARCHAR(100) NOT NULL,
    quantity       INT NOT NULL DEFAULT 1 CHECK (quantity > 0),
    dosage         VARCHAR(80) DEFAULT '',
    fee            NUMERIC(10,2) NOT NULL DEFAULT 0 CHECK (fee >= 0),
    status         VARCHAR(16) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'EXECUTED', 'STOPPED')),
    doctor_emp_no  VARCHAR(20) NOT NULL REFERENCES public.mdm_employees(emp_no),
    nurse_operator VARCHAR(30) DEFAULT '',
    ordered_at     TIMESTAMP NOT NULL DEFAULT NOW(),
    executed_at    TIMESTAMP
);

-- 7. 住院生命体征（简易三测单：体温 / 血压 / 心率）
CREATE TABLE IF NOT EXISTS public.his_vital_signs (
    vital_id    SERIAL PRIMARY KEY,
    adm_no      VARCHAR(24) NOT NULL REFERENCES public.his_admissions(adm_no),
    hzbh        VARCHAR(20) NOT NULL REFERENCES public.his_patients(hzbh),
    dept_code   VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    recorded_at TIMESTAMP NOT NULL DEFAULT NOW(),
    temperature NUMERIC(4,1) NOT NULL CHECK (temperature BETWEEN 34.0 AND 43.0),
    systolic_bp INT NOT NULL CHECK (systolic_bp BETWEEN 50 AND 260),
    diastolic_bp INT NOT NULL CHECK (diastolic_bp BETWEEN 30 AND 160),
    heart_rate  INT NOT NULL CHECK (heart_rate BETWEEN 30 AND 220),
    recorder    VARCHAR(30) NOT NULL,
    note        VARCHAR(120) DEFAULT ''
);

-- 8. 住院转床 / 跨科转科记录表
CREATE TABLE IF NOT EXISTS public.his_bed_transfers (
    transfer_id    SERIAL PRIMARY KEY,
    adm_no         VARCHAR(24) NOT NULL REFERENCES public.his_admissions(adm_no),
    from_dept_code VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    from_bed_no    VARCHAR(20) NOT NULL REFERENCES public.his_beds(bed_no),
    to_dept_code   VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    to_bed_no      VARCHAR(20) NOT NULL REFERENCES public.his_beds(bed_no),
    reason         VARCHAR(160) NOT NULL,
    operator       VARCHAR(30) NOT NULL,
    created_at     TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 9. 跨部门实时联动动态事件表
CREATE TABLE IF NOT EXISTS public.his_events (
    event_id      SERIAL PRIMARY KEY,
    event_type    VARCHAR(30) NOT NULL,
    source_module VARCHAR(20) NOT NULL,
    target_module VARCHAR(20) NOT NULL,
    dept_code     VARCHAR(10) NOT NULL,
    entity_id     VARCHAR(30) NOT NULL,
    summary       VARCHAR(220) NOT NULL,
    is_alert      SMALLINT NOT NULL DEFAULT 0,
    created_at    TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_his_ward_orders_adm   ON public.his_ward_orders (adm_no, status);
CREATE INDEX IF NOT EXISTS idx_his_ward_orders_dept  ON public.his_ward_orders (dept_code, status);
CREATE INDEX IF NOT EXISTS idx_his_vitals_adm        ON public.his_vital_signs (adm_no, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_his_returns_dept      ON public.his_drug_returns (dept_code, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_his_bed_tf_adm        ON public.his_bed_transfers (adm_no, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_his_events_created    ON public.his_events (event_id DESC);
CREATE INDEX IF NOT EXISTS idx_his_events_dept       ON public.his_events (dept_code, event_id DESC);

-- ============================================================================
-- 预置基础字典、皮试抗菌药物、协定处方与演示护理记录（幂等）
-- ============================================================================

-- 新增 2 种需皮试抗菌药物（保留 DRG001-DRG012 原属性不变）
INSERT INTO public.his_drugs (drug_code, drug_name, spec, unit, category, unit_price, warehouse_stock, op_pharmacy_stock, ip_pharmacy_stock, min_stock_alert, skin_test_required) VALUES
('DRG013', '注射用头孢曲松钠',     '1.0g/支',    '支', '抗菌药物(需皮试)', 26.50, 420, 48, 120, 25, 1),
('DRG014', '阿莫西林克拉维酸钾片', '0.375g*12片','盒', '抗菌药物(需皮试)', 31.20, 350, 36,  70, 20, 1)
ON CONFLICT (drug_code) DO UPDATE SET skin_test_required = EXCLUDED.skin_test_required;

-- 24 条标准 ICD-10 常见临床诊断（覆盖 D01-D06）
INSERT INTO public.his_icd_dict (icd_code, icd_name, dept_code, category, is_common) VALUES
('I10.X00', '原发性高血压',           'D01', '循环系统疾病', 1),
('I20.000', '不稳定型心绞痛',         'D01', '循环系统疾病', 1),
('I25.100', '冠状动脉粥样硬化性心脏病','D01', '循环系统疾病', 1),
('I48.900', '心房颤动',               'D01', '循环系统疾病', 1),
('I50.900', '心力衰竭',               'D01', '循环系统疾病', 1),
('J06.900', '急性上呼吸道感染',       'D02', '呼吸系统疾病', 1),
('J18.900', '社区获得性肺炎',         'D02', '呼吸系统疾病', 1),
('J20.900', '急性支气管炎',           'D02', '呼吸系统疾病', 1),
('J44.100', '慢性阻塞性肺疾病急性加重','D02', '呼吸系统疾病', 1),
('J45.900', '支气管哮喘',             'D02', '呼吸系统疾病', 1),
('M17.900', '膝关节骨性关节炎',       'D03', '骨骼肌肉疾病', 1),
('M51.200', '腰椎间盘突出症',         'D03', '骨骼肌肉疾病', 1),
('S82.900', '小腿闭合性骨折',         'D03', '创伤骨科',     1),
('M75.000', '肩关节周围炎',           'D03', '骨骼肌肉疾病', 1),
('K21.900', '胃食管反流病',           'D04', '消化系统疾病', 1),
('K29.300', '慢性浅表性胃炎',         'D04', '消化系统疾病', 1),
('K25.900', '胃溃疡',                 'D04', '消化系统疾病', 1),
('K52.900', '急性胃肠炎',             'D04', '消化系统疾病', 1),
('J03.900', '小儿急性扁桃体炎',       'D05', '儿科常见病',   1),
('R50.900', '小儿急性发热待查',       'D05', '儿科常见病',   1),
('J21.900', '小儿急性毛细支气管炎',   'D05', '儿科常见病',   1),
('I63.900', '急性缺血性脑卒中(脑梗死)','D06', '神经系统疾病', 1),
('G43.900', '偏头痛',                 'D06', '神经系统疾病', 1),
('G45.900', '短暂性脑缺血发作(TIA)',  'D06', '神经系统疾病', 1)
ON CONFLICT (icd_code) DO NOTHING;

-- 6 套临床协定处方套餐（一键带入医生站）
INSERT INTO public.his_rx_packages (pkg_code, pkg_name, dept_code, icd_code, description) VALUES
('PKG_D01_CHD',  '心内科·冠心病二级预防套餐',   'D01', 'I25.100', '阿司匹林 + 阿托伐他汀 + 美托洛尔经典联合方案'),
('PKG_D02_CAP',  '呼吸科·社区肺炎抗感染套餐',   'D02', 'J18.900', '含需皮试抗菌药(头孢曲松钠) + 吸入布地奈德'),
('PKG_D03_OA',   '骨科·关节炎镇痛护软骨套餐',   'D03', 'M17.900', '塞来昔布止痛 + 氨基葡萄糖修复软骨'),
('PKG_D04_GAST', '消化科·胃炎护胃抑酸套餐',     'D04', 'K29.300', '奥美拉唑抑酸 + 铝碳酸镁护胃黏膜'),
('PKG_D05_FEV',  '儿科·急性上感退热对症套餐',   'D05', 'R50.900', '布洛芬混悬液按体重退热 + 需皮试阿莫西林克拉维酸钾'),
('PKG_D06_TIA',  '神内·脑循环改善二级预防套餐', 'D06', 'G45.900', '阿司匹林抗血小板 + 胞磷胆碱钠营养神经')
ON CONFLICT (pkg_code) DO NOTHING;

INSERT INTO public.his_rx_package_items (pkg_code, drug_code, default_qty, default_dosage) VALUES
('PKG_D01_CHD',  'DRG001', 1, '每日1次，每次1片，睡前口服'),
('PKG_D01_CHD',  'DRG002', 1, '每日1次，每次1片，晚间口服'),
('PKG_D01_CHD',  'DRG003', 1, '每日1次，每次1片，晨起口服'),
('PKG_D02_CAP',  'DRG013', 2, '皮试阴性后静脉滴注，每日1次'),
('PKG_D02_CAP',  'DRG005', 1, '每日2次，每次1揿，雾化吸入'),
('PKG_D03_OA',   'DRG006', 1, '每日2次，每次1粒，饭后口服'),
('PKG_D03_OA',   'DRG007', 2, '每日3次，每次2粒，随餐口服'),
('PKG_D04_GAST', 'DRG008', 1, '每日1次，每次1粒，早餐前30分钟'),
('PKG_D04_GAST', 'DRG009', 1, '每日3次，每次2片，餐后1小时嚼服'),
('PKG_D05_FEV',  'DRG010', 1, '体温>=38.5℃时按体重口服，间隔>=6小时'),
('PKG_D05_FEV',  'DRG014', 1, '皮试阴性后每日2次，每次半片口服'),
('PKG_D06_TIA',  'DRG001', 1, '每日1次，每次1片，餐后口服'),
('PKG_D06_TIA',  'DRG011', 2, '每日3次，每次1片，口服')
ON CONFLICT (pkg_code, drug_code) DO NOTHING;

-- 预置演示住院医嘱（开箱即可在护士站看到待执行队列）
INSERT INTO public.his_ward_orders (order_id, adm_no, hzbh, dept_code, order_type, drug_code, item_name, quantity, dosage, fee, status, doctor_emp_no)
SELECT 'ORD2026121401', 'ADM2026121401', 'P20260003', 'D01', 'DRUG', 'DRG012', '氯化钠注射液(0.9%) 静脉维持', 2, '静脉滴注 250ml q12h', 24.00, 'PENDING', 'EMP1001'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121401')
ON CONFLICT (order_id) DO NOTHING;

INSERT INTO public.his_ward_orders (order_id, adm_no, hzbh, dept_code, order_type, drug_code, item_name, quantity, dosage, fee, status, doctor_emp_no)
SELECT 'ORD2026121402', 'ADM2026121401', 'P20260003', 'D01', 'CURE', NULL, '心电监护与持续低流量吸氧(24h)', 1, '床旁持续监护', 120.00, 'PENDING', 'EMP1001'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121401')
ON CONFLICT (order_id) DO NOTHING;

INSERT INTO public.his_ward_orders (order_id, adm_no, hzbh, dept_code, order_type, drug_code, item_name, quantity, dosage, fee, status, doctor_emp_no)
SELECT 'ORD2026121403', 'ADM2026121402', 'P20260010', 'D02', 'DRUG', 'DRG013', '注射用头孢曲松钠 抗感染静滴', 2, '皮试阴性后静滴 qd', 53.00, 'PENDING', 'EMP1004'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121402')
ON CONFLICT (order_id) DO NOTHING;

-- 预置演示三测单生命体征（每位在院患者 3 次记录，开箱即显趋势曲线）
INSERT INTO public.his_vital_signs (adm_no, hzbh, dept_code, recorded_at, temperature, systolic_bp, diastolic_bp, heart_rate, recorder, note)
SELECT 'ADM2026121401', 'P20260003', 'D01', NOW() - INTERVAL '16 hours', 36.8, 146, 92, 86, '王思琪', '入院评估：血压偏高，胸闷轻度缓解'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121401')
  AND NOT EXISTS (SELECT 1 FROM public.his_vital_signs WHERE adm_no = 'ADM2026121401');

INSERT INTO public.his_vital_signs (adm_no, hzbh, dept_code, recorded_at, temperature, systolic_bp, diastolic_bp, heart_rate, recorder, note)
SELECT 'ADM2026121401', 'P20260003', 'D01', NOW() - INTERVAL '8 hours', 36.6, 138, 86, 78, '王思琪', '晨间测压平稳'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121401')
  AND (SELECT COUNT(*) FROM public.his_vital_signs WHERE adm_no = 'ADM2026121401') = 1;

INSERT INTO public.his_vital_signs (adm_no, hzbh, dept_code, recorded_at, temperature, systolic_bp, diastolic_bp, heart_rate, recorder, note)
SELECT 'ADM2026121401', 'P20260003', 'D01', NOW() - INTERVAL '1 hour', 36.5, 130, 82, 74, '王思琪', '用药后症状明显改善'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121401')
  AND (SELECT COUNT(*) FROM public.his_vital_signs WHERE adm_no = 'ADM2026121401') = 2;

INSERT INTO public.his_vital_signs (adm_no, hzbh, dept_code, recorded_at, temperature, systolic_bp, diastolic_bp, heart_rate, recorder, note)
SELECT 'ADM2026121402', 'P20260010', 'D02', NOW() - INTERVAL '12 hours', 37.9, 128, 78, 94, '陈志强', '低热伴轻度气促'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121402')
  AND NOT EXISTS (SELECT 1 FROM public.his_vital_signs WHERE adm_no = 'ADM2026121402');

INSERT INTO public.his_vital_signs (adm_no, hzbh, dept_code, recorded_at, temperature, systolic_bp, diastolic_bp, heart_rate, recorder, note)
SELECT 'ADM2026121402', 'P20260010', 'D02', NOW() - INTERVAL '2 hours', 37.1, 124, 76, 84, '陈志强', '雾化及抗感染后体温下降'
WHERE EXISTS (SELECT 1 FROM public.his_admissions WHERE adm_no = 'ADM2026121402')
  AND (SELECT COUNT(*) FROM public.his_vital_signs WHERE adm_no = 'ADM2026121402') = 1;

-- 预置初始跨部门实时联动动态（仅在事件表为空时写入，不重复）
INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
SELECT 'LAB_ORDER', 'doc', 'lab', 'D01', 'LAB2026121401', '心内科下达检验申请，等待检验科(LIS)录入回传', 0
WHERE NOT EXISTS (SELECT 1 FROM public.his_events);

INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
SELECT 'RX_CREATE', 'doc', 'pay', 'D02', 'RX2026121401', '呼吸内科签发电子处方，已推送至收费处待划价', 0
WHERE (SELECT COUNT(*) FROM public.his_events) = 1;

INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
SELECT 'PAY_SYNC', 'pay', 'pharm', 'D04', 'RX2026121402', '消化内科处方已完成收费并同步 ODS，等待门诊药房核对发药', 0
WHERE (SELECT COUNT(*) FROM public.his_events) = 2;

INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert)
SELECT 'WARD_ORDER', 'ward', 'ward', 'D01', 'ORD2026121401', '心内一病区新开住院医嘱，等待护士站执行记账', 0
WHERE (SELECT COUNT(*) FROM public.his_events) = 3;
