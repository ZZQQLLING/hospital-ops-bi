-- 1. 科室/组织机构主数据表
CREATE TABLE IF NOT EXISTS public.mdm_departments (
    dept_code   VARCHAR(10) PRIMARY KEY,
    dept_name   VARCHAR(50) NOT NULL,
    dept_type   VARCHAR(20) NOT NULL,
    parent_code VARCHAR(10) DEFAULT 'HOSP',
    status      SMALLINT NOT NULL DEFAULT 1, -- 1=启用 0=停用
    updated_at  TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 2. 员工/医护人员主数据表
CREATE TABLE IF NOT EXISTS public.mdm_employees (
    emp_no      VARCHAR(20) PRIMARY KEY,
    emp_name    VARCHAR(40) NOT NULL,
    gender      VARCHAR(4) NOT NULL,
    title       VARCHAR(30) NOT NULL,
    dept_code   VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    phone       VARCHAR(20) NOT NULL,
    status      SMALLINT NOT NULL DEFAULT 1, -- 1=在职 0=离职(软停用，不硬删)
    updated_at  TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 3. 标准值域字典表 (对应医院 MDM_ZYZ)
CREATE TABLE IF NOT EXISTS public.mdm_dict_values (
    dict_id     SERIAL PRIMARY KEY,
    dict_type   VARCHAR(30) NOT NULL,
    dict_type_cn VARCHAR(40) NOT NULL,
    dict_code   VARCHAR(20) NOT NULL,
    dict_name   VARCHAR(60) NOT NULL,
    status      SMALLINT NOT NULL DEFAULT 1,
    UNIQUE (dict_type, dict_code)
);

INSERT INTO public.mdm_departments (dept_code, dept_name, dept_type, status) VALUES
('D01', '心内科',   '临床', 1),
('D02', '呼吸内科', '临床', 1),
('D03', '骨科',     '临床', 1),
('D04', '消化内科', '临床', 1),
('D05', '儿科',     '临床', 1),
('D06', '神经内科', '临床', 1),
('D07', '放射科',   '医技', 1),
('D08', '超声科',   '医技', 1),
('D09', '检验科',   '医技', 1)
ON CONFLICT (dept_code) DO NOTHING;

INSERT INTO public.mdm_employees (emp_no, emp_name, gender, title, dept_code, phone, status) VALUES
('EMP1001', '张明远', '男', '主任医师',   'D01', '13800131001', 1),
('EMP1002', '李静怡', '女', '副主任医师', 'D01', '13800131002', 1),
('EMP1003', '王思琪', '女', '主管护师',   'D01', '13800131003', 1),
('EMP1004', '陈志强', '男', '主任医师',   'D02', '13800131004', 1),
('EMP1005', '赵雪梅', '女', '主治医师',   'D02', '13800131005', 1),
('EMP1006', '刘建国', '男', '主任医师',   'D03', '13800131006', 1),
('EMP1007', '周文博', '男', '副主任医师', 'D03', '13800131007', 0),
('EMP1008', '吴晓琳', '女', '主治医师',   'D04', '13800131008', 1),
('EMP1009', '孙佳宁', '女', '副主任医师', 'D05', '13800131009', 1),
('EMP1010', '郑浩然', '男', '主任医师',   'D06', '13800131010', 1),
('EMP1011', '何俊杰', '男', '主管技师',   'D07', '13800131011', 1),
('EMP1012', '林若汐', '女', '主管技师',   'D08', '13800131012', 1),
('EMP1013', '高宇航', '男', '检验技师',   'D09', '13800131013', 1)
ON CONFLICT (emp_no) DO NOTHING;

INSERT INTO public.mdm_dict_values (dict_type, dict_type_cn, dict_code, dict_name) VALUES
('INSURANCE_TYPE', '医保类型', '01', '城镇职工基本医疗保险'),
('INSURANCE_TYPE', '医保类型', '02', '城乡居民基本医疗保险'),
('INSURANCE_TYPE', '医保类型', '03', '全自费'),
('EMP_TITLE',      '医护职称', 'T01', '主任医师'),
('EMP_TITLE',      '医护职称', 'T02', '副主任医师'),
('EMP_TITLE',      '医护职称', 'T03', '主治医师'),
('EMP_TITLE',      '医护职称', 'T04', '主管护师'),
('EMP_TITLE',      '医护职称', 'T05', '主管技师'),
('XGBZ',           '修改标志', '0', '正常有效'),
('XGBZ',           '修改标志', '1', '已修改'),
('XGBZ',           '修改标志', '2', '已退费/撤销')
ON CONFLICT (dict_type, dict_code) DO NOTHING;

-- 4. 主数据变更审计日志表
CREATE TABLE IF NOT EXISTS public.mdm_audit_log (
    log_id      SERIAL PRIMARY KEY,
    operator    VARCHAR(30) NOT NULL,
    action      VARCHAR(20) NOT NULL,
    entity_type VARCHAR(30) NOT NULL,
    entity_id   VARCHAR(30) NOT NULL,
    old_value   TEXT,
    new_value   TEXT,
    created_at  TIMESTAMP NOT NULL DEFAULT NOW()
);

-- 5. 多系统编码映射对照表 (Crosswalk: HIS/LIS/PACS/EMR -> MDM标准科室)
CREATE TABLE IF NOT EXISTS public.mdm_code_mapping (
    map_id        SERIAL PRIMARY KEY,
    source_system VARCHAR(20) NOT NULL,
    source_code   VARCHAR(30) NOT NULL,
    source_name   VARCHAR(60) NOT NULL,
    target_type   VARCHAR(20) NOT NULL DEFAULT 'DEPARTMENT',
    target_code   VARCHAR(10) NOT NULL REFERENCES public.mdm_departments(dept_code),
    status        SMALLINT NOT NULL DEFAULT 1, -- 1=生效 0=停用
    updated_at    TIMESTAMP NOT NULL DEFAULT NOW(),
    UNIQUE (source_system, source_code, target_type)
);

-- 故意留空 D06(神经内科) 未做映射，用于触发“MDM 主数据质检”实时告警演示
INSERT INTO public.mdm_code_mapping (source_system, source_code, source_name, target_type, target_code, status) VALUES
('HIS',  '0101',     '心血管内科',       'DEPARTMENT', 'D01', 1),
('LIS',  'CARDIO_1', '心内一病区',       'DEPARTMENT', 'D01', 1),
('PACS', 'XNK',      '心内影像申请科',   'DEPARTMENT', 'D01', 1),
('HIS',  '0102',     '呼吸与危重症医学', 'DEPARTMENT', 'D02', 1),
('LIS',  'RESP_01',  '呼吸内科',         'DEPARTMENT', 'D02', 1),
('HIS',  '0201',     '骨伤科',           'DEPARTMENT', 'D03', 1),
('PACS', 'ORTHO_A',  '创伤骨科',         'DEPARTMENT', 'D03', 1),
('HIS',  '0104',     '消化病中心',       'DEPARTMENT', 'D04', 1),
('HIS',  '0301',     '小儿内科',         'DEPARTMENT', 'D05', 1),
('PACS', 'RAD_01',   '医学影像放射科',   'DEPARTMENT', 'D07', 1),
('PACS', 'US_01',    '彩超室',           'DEPARTMENT', 'D08', 1),
('LIS',  'LAB_CORE', '临床检验中心',     'DEPARTMENT', 'D09', 1)
ON CONFLICT (source_system, source_code, target_type) DO NOTHING;
