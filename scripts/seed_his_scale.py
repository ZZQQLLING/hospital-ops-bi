#!/usr/bin/env python3
"""
Deterministic Synthetic Hospital Data Scale Generator (Tier A / B / C).
Pure Python 3 standard library. 100% synthetic mock data.

Default Tier B (~100,000 rows / 180 days):
  - ODS Outpatient (ods_mz_jsmxb): ~60,000 rows
  - ODS Exams      (ods_mz_jcmxb): ~36,000 rows (100% linked to ods_mz_jsmxb, 0 orphans)
  - ODS Inpatient  (ods_zy_jsmxb):  ~6,500 rows
  - MDM Staff      (mdm_employees): +23 staff -> 36 total (all 11-digit phones)
  - HIS Patients   (his_patients):  +290 patients -> 300 total
  - HIS Drugs      (his_drugs):     +22 drugs -> 36 total (5 low-stock alerts)
  - HIS Ward Beds  (his_beds):      +30 beds -> 48 total (~65% occupied)
  - Active 14-day HIS workflow queues reconciled 1:1 with ODS (QC-01..04 = 0).

Usage:
  python scripts/seed_his_scale.py --scale B --out data/seed_his_tier_b.sql --summary
"""
import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
import os
import random
import sys

SCALE_PRESETS = {
    "A": {"days": 90, "mz_per_day": 150, "zy_per_day": 16, "extra_patients": 140, "active_regs": 80},
    "B": {"days": 180, "mz_per_day": 333, "zy_per_day": 36, "extra_patients": 290, "active_regs": 150},
    "C": {"days": 365, "mz_per_day": 680, "zy_per_day": 70, "extra_patients": 490, "active_regs": 220},
}

CLINICAL_DEPTS = [
    ("D01", "心内科",   "心内一病区", 90.00, 0.22, (220, 680), (6500, 18500)),
    ("D02", "呼吸内科", "呼吸一病区", 85.00, 0.20, (180, 540), (5200, 14800)),
    ("D03", "骨科",     "骨科病区",   95.00, 0.17, (240, 760), (8800, 26000)),
    ("D04", "消化内科", "消化病区",   80.00, 0.15, (160, 480), (4600, 12600)),
    ("D05", "儿科",     "儿科病区",   80.00, 0.14, (110, 340), (2800, 7800)),
    ("D06", "神经内科", "神内病区",   90.00, 0.12, (230, 690), (6800, 19200)),
]

EXAM_CATALOG = {
    "D01": [
        ("心电图+动态心电监测", 120.00, "D08", "超声科"),
        ("心脏彩超(UCG)",       240.00, "D08", "超声科"),
        ("心肌酶谱+血脂四项",   168.00, "D09", "检验科"),
        ("冠脉CTA影像检查",     420.00, "D07", "放射科"),
    ],
    "D02": [
        ("胸部低剂量CT平扫",    280.00, "D07", "放射科"),
        ("血常规+C反应蛋白",     75.00, "D09", "检验科"),
        ("肺功能通气检测",      150.00, "D09", "检验科"),
        ("胸部DR正侧位片",      110.00, "D07", "放射科"),
    ],
    "D03": [
        ("膝关节MRI磁共振",     560.00, "D07", "放射科"),
        ("腰椎CT三维重建",      360.00, "D07", "放射科"),
        ("四肢DR数字拍片",      120.00, "D07", "放射科"),
        ("骨密度+钙磷代谢",     140.00, "D09", "检验科"),
    ],
    "D04": [
        ("腹部肝胆胰脾彩超",    160.00, "D08", "超声科"),
        ("碳13呼气试验(Hp)",    180.00, "D09", "检验科"),
        ("肝肾功能生化全套",    145.00, "D09", "检验科"),
        ("上腹部增强CT",        460.00, "D07", "放射科"),
    ],
    "D05": [
        ("小儿血常规+CRP快检",   68.00, "D09", "检验科"),
        ("呼吸道病毒五联检",    135.00, "D09", "检验科"),
        ("小儿腹部肠系膜彩超",  130.00, "D08", "超声科"),
    ],
    "D06": [
        ("头颅MRI平扫+MRA",     620.00, "D07", "放射科"),
        ("头颅CT急诊平扫",      260.00, "D07", "放射科"),
        ("颈动脉血管彩超",      190.00, "D08", "超声科"),
        ("凝血四项+同型半胱",   155.00, "D09", "检验科"),
    ],
}

DEPT_DIAGNOSES = {
    "D01": ["I10.X00 原发性高血压", "I20.000 不稳定型心绞痛", "I25.100 冠状动脉粥样硬化性心脏病", "I48.900 心房颤动"],
    "D02": ["J06.900 急性上呼吸道感染", "J18.900 社区获得性肺炎", "J20.900 急性支气管炎", "J44.100 慢性阻塞性肺疾病急性加重"],
    "D03": ["M17.900 膝关节骨性关节炎", "M51.200 腰椎间盘突出症", "S82.900 小腿闭合性骨折", "M75.000 肩关节周围炎"],
    "D04": ["K21.900 胃食管反流病", "K29.300 慢性浅表性胃炎", "K25.900 胃溃疡", "K52.900 急性胃肠炎"],
    "D05": ["J03.900 小儿急性扁桃体炎", "R50.900 小儿急性发热待查", "J21.900 小儿急性毛细支气管炎"],
    "D06": ["I63.900 急性缺血性脑卒中(脑梗死)", "G43.900 偏头痛", "G45.900 短暂性脑缺血发作(TIA)"],
}

DEPT_COMPLAINTS = {
    "D01": ["阵发性胸闷3天", "血压控制不佳伴头晕", "心悸气短2日", "劳力性胸痛1周"],
    "D02": ["咳嗽咳痰伴低热4天", "反复气喘2日", "咽痛咳嗽3天", "慢阻肺症状加重"],
    "D03": ["右膝关节肿痛上下楼受限", "腰痛伴左下肢放射痛1周", "外伤致小腿肿痛", "肩关节抬举受限"],
    "D04": ["餐后上腹隐痛反酸1周", "剑突下烧灼感3天", "腹胀纳差伴嗳气", "急性腹痛腹泻1日"],
    "D05": ["发热最高39.1℃伴咳嗽2天", "咽痛拒食1日", "阵发性喘息伴低热"],
    "D06": ["左侧肢体麻木伴言语含糊", "反复搏动性偏头痛3天", "一过性头晕视物模糊"],
}

EXTRA_STAFF = [
    ("EMP1014", "沈逸尘", "男", "主治医师",   "D01", "13800131014"),
    ("EMP1015", "陆清欢", "女", "住院医师",   "D01", "13800131015"),
    ("EMP1016", "韩语嫣", "女", "护师",       "D01", "13800131016"),
    ("EMP1017", "唐子昂", "男", "副主任医师", "D02", "13800131017"),
    ("EMP1018", "宋佳音", "女", "主管护师",   "D02", "13800131018"),
    ("EMP1019", "冯柏然", "男", "住院医师",   "D02", "13800131019"),
    ("EMP1020", "彭毅峰", "男", "主治医师",   "D03", "13800131020"),
    ("EMP1021", "曹婉宁", "女", "主管护师",   "D03", "13800131021"),
    ("EMP1022", "梁峻熙", "男", "住院医师",   "D03", "13800131022"),
    ("EMP1023", "蒋明月", "女", "主任医师",   "D04", "13800131023"),
    ("EMP1024", "谢景行", "男", "副主任医师", "D04", "13800131024"),
    ("EMP1025", "罗诗涵", "女", "主管护师",   "D04", "13800131025"),
    ("EMP1026", "丁泽楷", "男", "主任医师",   "D05", "13800131026"),
    ("EMP1027", "任梓萱", "女", "主治医师",   "D05", "13800131027"),
    ("EMP1028", "姚乐怡", "女", "主管护师",   "D05", "13800131028"),
    ("EMP1029", "卢彦博", "男", "副主任医师", "D06", "13800131029"),
    ("EMP1030", "潘书瑶", "女", "主治医师",   "D06", "13800131030"),
    ("EMP1031", "戴知微", "女", "主管护师",   "D06", "13800131031"),
    ("EMP1032", "魏云帆", "男", "主治技师",   "D07", "13800131032"),
    ("EMP1033", "叶知秋", "女", "技师",       "D07", "13800131033"),
    ("EMP1034", "程书禾", "女", "主治技师",   "D08", "13800131034"),
    ("EMP1035", "方锦程", "男", "主管检验师", "D09", "13800131035"),
    ("EMP1036", "田舒窈", "女", "检验技师",   "D09", "13800131036"),
]

# Doctors per clinical department (including original 03_mdm_tables.sql active doctors)
DEPT_DOCTORS = {
    "D01": ["EMP1001", "EMP1002", "EMP1014", "EMP1015"],
    "D02": ["EMP1004", "EMP1005", "EMP1017", "EMP1019"],
    "D03": ["EMP1006", "EMP1020", "EMP1022"],
    "D04": ["EMP1008", "EMP1023", "EMP1024"],
    "D05": ["EMP1009", "EMP1026", "EMP1027"],
    "D06": ["EMP1010", "EMP1029", "EMP1030"],
}

DEPT_NURSES = {
    "D01": ["王思琪", "韩语嫣"],
    "D02": ["宋佳音"],
    "D03": ["曹婉宁"],
    "D04": ["罗诗涵"],
    "D05": ["姚乐怡"],
    "D06": ["戴知微"],
}

# 22 additional synthetic drugs (DRG015-DRG036); DRG016, DRG022, DRG031 intentionally below min_stock_alert
EXTRA_DRUGS = [
    ("DRG015", "氯吡格雷片",             "75mg*7片",    "盒", "心血管用药",       46.50, 460, 72,  95, 25, 0),
    ("DRG016", "硝苯地平控释片",         "30mg*7片",    "盒", "心血管用药",       32.40, 380, 14,  68, 25, 0),  # low op
    ("DRG017", "沙库巴曲缬沙坦钠片",     "100mg*14片",  "盒", "心血管用药",       88.00, 260, 44,  58, 15, 0),
    ("DRG018", "氨溴索口服溶液",         "100ml/瓶",    "瓶", "呼吸用药",         27.80, 410, 65,  50, 20, 0),
    ("DRG019", "孟鲁司特钠咀嚼片",       "10mg*5片",    "盒", "呼吸用药",         34.00, 320, 52,  36, 20, 0),
    ("DRG020", "注射用头孢哌酮钠舒巴坦", "1.5g/支",     "支", "抗菌药物(需皮试)", 38.60, 480, 35, 110, 25, 1),
    ("DRG021", "乙酰半胱氨酸泡腾片",     "0.6g*10片",   "盒", "呼吸用药",         29.00, 340, 48,  45, 20, 0),
    ("DRG022", "洛索洛芬钠贴剂",         "100mg*7贴",   "袋", "骨科镇痛",         58.00, 290, 11,  30, 20, 0),  # low op
    ("DRG023", "甲钴胺片",               "0.5mg*20片",  "盒", "骨科/神内营养",    26.20, 440, 78,  84, 25, 0),
    ("DRG024", "骨化三醇胶丸",           "0.25ug*10粒", "盒", "骨科用药",         44.50, 310, 42,  46, 15, 0),
    ("DRG025", "雷贝拉唑钠肠溶片",       "10mg*14片",   "盒", "消化用药",         39.80, 390, 66,  54, 20, 0),
    ("DRG026", "莫沙必利分散片",         "5mg*24片",    "盒", "消化用药",         28.40, 350, 55,  42, 20, 0),
    ("DRG027", "双歧杆菌三联活菌胶囊",   "210mg*24粒",  "盒", "消化微生态",       36.00, 280, 44,  38, 15, 0),
    ("DRG028", "蒙脱石散",               "3g*10袋",     "盒", "消化/儿科",        19.50, 520, 92,  65, 25, 0),
    ("DRG029", "小儿氨酚黄那敏颗粒",     "12袋/盒",     "盒", "儿科感冒",         16.80, 460, 80,  40, 25, 0),
    ("DRG030", "对乙酰氨基酚滴剂",       "15ml/瓶",     "瓶", "儿科退热",         21.50, 300, 54,  28, 20, 0),
    ("DRG031", "注射用青霉素钠",         "80万U/支",    "支", "抗菌药物(需皮试)",  8.50, 600, 15,  18, 25, 1),  # low op & ip
    ("DRG032", "丁苯酞软胶囊",           "0.1g*24粒",   "盒", "神经内科",        118.00, 180, 28,  42, 12, 0),
    ("DRG033", "银杏叶提取物片",         "40mg*20片",   "盒", "神经内科",         52.00, 330, 56,  60, 20, 0),
    ("DRG034", "依达拉奉注射液",         "30mg*20ml",   "支", "神经内科住院",     64.00, 240, 22,  65, 15, 0),
    ("DRG035", "葡萄糖注射液(5%)",       "500ml/袋",    "袋", "住院基础液",       13.50, 880, 55, 240, 40, 0),
    ("DRG036", "维生素C注射液",          "0.5g*10支",   "盒", "基础辅助用药",     15.00, 560, 62, 130, 25, 0),
]

DEPT_DRUG_POOL = {
    "D01": [("DRG001", "阿司匹林肠溶片", 18.50, 0), ("DRG002", "阿托伐他汀钙片", 42.00, 0), ("DRG003", "美托洛尔缓释片", 28.60, 0), ("DRG015", "氯吡格雷片", 46.50, 0), ("DRG016", "硝苯地平控释片", 32.40, 0)],
    "D02": [("DRG004", "左氧氟沙星片", 35.80, 0), ("DRG005", "布地奈德吸入气雾剂", 96.00, 0), ("DRG013", "注射用头孢曲松钠", 26.50, 1), ("DRG018", "氨溴索口服溶液", 27.80, 0)],
    "D03": [("DRG006", "塞来昔布胶囊", 54.50, 0), ("DRG007", "硫酸氨基葡萄糖胶囊", 62.00, 0), ("DRG022", "洛索洛芬钠贴剂", 58.00, 0), ("DRG023", "甲钴胺片", 26.20, 0)],
    "D04": [("DRG008", "奥美拉唑肠溶胶囊", 24.00, 0), ("DRG009", "铝碳酸镁咀嚼片", 29.50, 0), ("DRG025", "雷贝拉唑钠肠溶片", 39.80, 0), ("DRG027", "双歧杆菌三联活菌胶囊", 36.00, 0)],
    "D05": [("DRG010", "布洛芬混悬液", 22.80, 0), ("DRG014", "阿莫西林克拉维酸钾片", 31.20, 1), ("DRG028", "蒙脱石散", 19.50, 0), ("DRG029", "小儿氨酚黄那敏颗粒", 16.80, 0)],
    "D06": [("DRG011", "胞磷胆碱钠片", 68.00, 0), ("DRG032", "丁苯酞软胶囊", 118.00, 0), ("DRG033", "银杏叶提取物片", 52.00, 0), ("DRG001", "阿司匹林肠溶片", 18.50, 0)],
}

SURNAMES = list("张王李赵刘陈杨黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕")
GIVEN_M = ["伟", "强", "磊", "洋", "勇", "军", "杰", "涛", "明", "超", "浩", "宇", "博", "晨", "俊", "凯", "志远", "建华", "思源", "子墨", "景明", "文轩"]
GIVEN_F = ["芳", "娜", "敏", "静", "丽", "艳", "娟", "霞", "秀", "莹", "洁", "雪", "琳", "婷", "欣", "悦", "雨晴", "诗涵", "若彤", "婉清", "语嫣", "佳宁"]

INS_RATES = {"01": Decimal("0.70"), "02": Decimal("0.55"), "03": Decimal("0.00")}


def _q2(val) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _split_ins(total: Decimal, ins_type: str):
    rate = INS_RATES.get(ins_type, Decimal("0.00"))
    yb = (total * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    zf = (total - yb).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return yb, zf


def _esc(s: str) -> str:
    return str(s).replace("'", "''")


def _chunked_insert(out_lines, table: str, cols: str, rows: list, conflict: str, chunk_size: int = 500):
    for i in range(0, len(rows), chunk_size):
        chunk = rows[i:i + chunk_size]
        out_lines.append(f"INSERT INTO {table} ({cols}) VALUES")
        out_lines.append(",\n".join(chunk))
        out_lines.append(f"ON CONFLICT {conflict} DO NOTHING;\n")


def generate_dataset(scale: str = "B", seed: int = 20261214, end_date_str: str = "2026-12-14", days_override: int = 0):
    if scale not in SCALE_PRESETS:
        raise ValueError(f"Unsupported scale: {scale}")
    cfg = dict(SCALE_PRESETS[scale])
    if days_override and days_override > 0:
        cfg["days"] = days_override

    rng = random.Random(seed)
    end_dt = date.fromisoformat(end_date_str)
    start_dt = end_dt - timedelta(days=cfg["days"] - 1)

    # 1. Patients: keep P20260001-P20260010 + generate extra_patients
    patients = []
    # Reference existing 10 patients (not re-inserted with new names; ON CONFLICT DO NOTHING)
    existing_pts = [
        ("P20260001", "林志明", "男", 58, "13900110001", "01"),
        ("P20260002", "周婉清", "女", 46, "13900110002", "01"),
        ("P20260003", "陈思远", "男", 64, "13900110003", "02"),
        ("P20260004", "吴雨桐", "女", 31, "13900110004", "01"),
        ("P20260005", "赵子涵", "男", 8,  "13900110005", "02"),
        ("P20260006", "孙建军", "男", 71, "13900110006", "01"),
        ("P20260007", "许静雯", "女", 39, "13900110007", "03"),
        ("P20260008", "黄国华", "男", 52, "13900110008", "01"),
        ("P20260009", "郑欣怡", "女", 27, "13900110009", "02"),
        ("P20260010", "马德胜", "男", 67, "13900110010", "01"),
    ]
    all_pts = list(existing_pts)
    for idx in range(11, 11 + cfg["extra_patients"]):
        hzbh = f"P2026{idx:04d}"
        gender = rng.choice(["男", "女"])
        surname = rng.choice(SURNAMES)
        given = rng.choice(GIVEN_M if gender == "男" else GIVEN_F)
        name = surname + given
        age = rng.choices(
            [rng.randint(2, 14), rng.randint(18, 45), rng.randint(46, 68), rng.randint(69, 86)],
            weights=[0.14, 0.30, 0.36, 0.20],
        )[0]
        phone = f"139{idx:08d}"
        ins = rng.choices(["01", "02", "03"], weights=[0.58, 0.28, 0.14])[0]
        birth_year = max(1935, 2026 - age)
        id_mask = f"310101{birth_year}****{phone[-4:]}"
        patients.append((hzbh, name, gender, age, phone, ins, id_mask))
        all_pts.append((hzbh, name, gender, age, phone, ins))

    pt_map = {p[0]: p for p in all_pts}
    dept_weights = [d[4] for d in CLINICAL_DEPTS]

    # 2. Historical ODS Outpatient + Exams + Inpatient over cfg["days"]
    ods_mz_rows = []
    ods_jc_rows = []
    ods_zy_rows = []

    mz_seq = 1
    jc_seq = 1
    zy_seq = 1

    for offset in range(cfg["days"]):
        cur = start_dt + timedelta(days=offset)
        wd = cur.weekday()
        # Weekday curve: Mon peak, weekend lower, slight upward growth over 180d
        wd_mult = [1.16, 1.08, 1.05, 1.02, 0.98, 0.74, 0.65][wd]
        growth = 0.92 + 0.16 * (offset / max(1, cfg["days"] - 1))
        noise = rng.uniform(0.92, 1.08)

        n_mz = max(20, int(round(cfg["mz_per_day"] * wd_mult * growth * noise)))
        n_zy = max(4, int(round(cfg["zy_per_day"] * (0.85 if wd >= 5 else 1.06) * growth * noise)))

        cur_str = cur.isoformat()
        cur_ymd = cur.strftime("%Y%m%d")

        for _ in range(n_mz):
            dept_code, dept_name, _, _, _, (mz_lo, mz_hi), _ = rng.choices(CLINICAL_DEPTS, weights=dept_weights)[0]
            pt = rng.choice(all_pts)
            jzlsh = f"SBMZ{cur_ymd}{mz_seq:06d}"
            mz_seq += 1

            base_fee = _q2(rng.uniform(mz_lo, mz_hi))
            exam_fee_sum = Decimal("0.00")

            # ~54% of visits have 1-2 exams/labs -> ~60% ratio overall
            if rng.random() < 0.52:
                n_exams = 2 if rng.random() < 0.16 else 1
                chosen = rng.sample(EXAM_CATALOG[dept_code], k=min(n_exams, len(EXAM_CATALOG[dept_code])))
                for jcxm, jcfy_f, zxksdm, zxksmc in chosen:
                    jcfy = _q2(jcfy_f)
                    jcid = f"SBJC{cur_ymd}{jc_seq:06d}"
                    jc_seq += 1
                    exam_fee_sum += jcfy
                    ods_jc_rows.append(
                        f"('{jcid}','{jzlsh}','{cur_str}','{_esc(jcxm)}',{jcfy},'{zxksdm}','{_esc(zxksmc)}')"
                    )

            zfy = _q2(base_fee + exam_fee_sum)
            yb, zf = _split_ins(zfy, pt[5])
            ods_mz_rows.append(
                f"('{jzlsh}','{cur_str}','{dept_code}','{_esc(dept_name)}','{pt[0]}',{zfy},{yb},{zf})"
            )

        for _ in range(n_zy):
            dept_code, dept_name, _, _, _, _, (zy_lo, zy_hi) = rng.choices(CLINICAL_DEPTS, weights=dept_weights)[0]
            zylsh = f"SBZY{cur_ymd}{zy_seq:06d}"
            zy_seq += 1
            zyts = rng.randint(3, 15) if dept_code != "D05" else rng.randint(2, 8)
            zfy = _q2(rng.uniform(zy_lo, zy_hi) * (0.75 + zyts * 0.04))
            ins = rng.choices(["01", "02", "03"], weights=[0.60, 0.30, 0.10])[0]
            yb, zf = _split_ins(zfy, ins)
            ods_zy_rows.append(
                f"('{zylsh}','{cur_str}','{dept_code}','{_esc(dept_name)}',{zyts},{zfy},{yb},{zf})"
            )

    # 3. Ward beds (+30 beds -> 48 total; occupy ~30 of them for ~67% total occupancy with existing 2)
    extra_beds = []
    adms_rows = []
    ward_order_rows = []
    vital_rows = []
    bed_tf_rows = []
    dep_log_rows = []
    event_rows = []

    adm_seq = 1
    ord_seq = 1
    admitted_pool = []

    for dept_code, dept_name, ward_name, bed_fee, _, _, _ in CLINICAL_DEPTS:
        for num in range(4, 9):  # beds 04..08
            bed_no = f"{dept_code}-{num:02d}"
            # Occupy 04, 05, 06 (and 07 on D01/D02/D03) -> ~21 new occupied + 2 original + some on 02/03 = ~30 occupied total
            occupy = num in (4, 5, 6) or (num == 7 and dept_code in ("D01", "D02", "D03"))
            if occupy:
                adm_no = f"SBAD{end_dt.strftime('%Y%m%d')}{adm_seq:03d}"
                adm_seq += 1
                extra_beds.append(
                    f"('{bed_no}','{dept_code}','{_esc(ward_name)}',{_q2(bed_fee)},'OCCUPIED','{adm_no}')"
                )
                pt = rng.choice(all_pts[10:])
                doc = rng.choice(DEPT_DOCTORS[dept_code])
                diag = rng.choice(DEPT_DIAGNOSES[dept_code])
                admit_d = end_dt - timedelta(days=rng.randint(1, 7))
                dep = _q2(rng.choice([4000, 5000, 6000, 8000, 10000]))
                inc = _q2(rng.uniform(800, float(dep) * 0.65))
                adms_rows.append(
                    f"('{adm_no}',NULL,'{pt[0]}','{dept_code}','{doc}','{bed_no}','{_esc(diag)}','{admit_d.isoformat()}',NULL,{dep},{inc},0.00,0.00,'ADMITTED',NULL)"
                )
                dep_log_rows.append(
                    f"('{adm_no}','DEPOSIT',{dep},'admin','入院预交住院押金')"
                )
                admitted_pool.append((adm_no, pt[0], dept_code, dept_name, doc, bed_no))

                # 1-2 ward orders per admitted patient (mix of PENDING and EXECUTED)
                nurse = rng.choice(DEPT_NURSES[dept_code])
                order_id = f"SBOR{end_dt.strftime('%Y%m%d')}{ord_seq:04d}"
                ord_seq += 1
                o_status = "PENDING" if ord_seq % 2 == 0 else "EXECUTED"
                o_type = "DRUG" if ord_seq % 3 != 0 else "CURE"
                if o_type == "DRUG":
                    d_code, d_name, d_price, _ = rng.choice(DEPT_DRUG_POOL[dept_code])
                    qty = rng.randint(1, 3)
                    o_fee = _q2(Decimal(str(d_price)) * qty)
                    d_sql = f"'{d_code}'"
                    item_n = f"{d_name} 住院医嘱用药"
                    dosage = "每日2次，按住院医嘱执行"
                else:
                    d_sql = "NULL"
                    qty = 1
                    o_fee = _q2(rng.choice([60, 80, 120, 150]))
                    item_n = rng.choice(["一级护理与心电监测", "雾化吸入治疗", "静脉输液维护与换药", "康复理疗干预"])
                    dosage = "床旁执行"
                exec_at = "NOW() - INTERVAL '2 hours'" if o_status == "EXECUTED" else "NULL"
                nurse_op = nurse if o_status == "EXECUTED" else ""
                ward_order_rows.append(
                    f"('{order_id}','{adm_no}','{pt[0]}','{dept_code}','{o_type}',{d_sql},'{_esc(item_n)}',{qty},'{_esc(dosage)}',{o_fee},'{o_status}','{doc}','{_esc(nurse_op)}',NOW() - INTERVAL '{rng.randint(3, 18)} hours',{exec_at})"
                )

                # 3 vitals timepoints per admitted patient
                base_temp = round(rng.uniform(36.3, 37.6), 1)
                base_sbp = rng.randint(114, 148)
                base_dbp = rng.randint(68, 92)
                base_hr = rng.randint(66, 96)
                for h_back, delta_t in [(18, 0.3), (10, 0.1), (2, -0.1)]:
                    t_val = round(min(40.2, max(35.8, base_temp + delta_t + rng.uniform(-0.1, 0.1))), 1)
                    sbp = max(90, min(195, base_sbp + rng.randint(-6, 6)))
                    dbp = max(55, min(115, base_dbp + rng.randint(-4, 4)))
                    hr = max(52, min(130, base_hr + rng.randint(-6, 6)))
                    note = "体温平稳，生命体征正常" if t_val < 37.3 else "低热观察，已通知管床医生"
                    vital_rows.append(
                        f"('{adm_no}','{pt[0]}','{dept_code}',NOW() - INTERVAL '{h_back} hours',{t_val:.1f},{sbp},{dbp},{hr},'{_esc(nurse)}','{_esc(note)}')"
                    )
            else:
                extra_beds.append(
                    f"('{bed_no}','{dept_code}','{_esc(ward_name)}',{_q2(bed_fee)},'EMPTY',NULL)"
                )

    # Also create 12 recently DISCHARGED HIS admissions (reconciled 1:1 with ods_zy_jsmxb!)
    for i in range(12):
        dept_code, dept_name, _, bed_fee, _, _, (zy_lo, zy_hi) = CLINICAL_DEPTS[i % len(CLINICAL_DEPTS)]
        adm_no = f"SBAD{end_dt.strftime('%Y%m%d')}D{i + 1:02d}"
        zylsh = f"SBHZY{end_dt.strftime('%Y%m%d')}{i + 1:03d}"
        pt = rng.choice(all_pts[10:])
        doc = rng.choice(DEPT_DOCTORS[dept_code])
        bed_no = f"{dept_code}-08"
        diag = rng.choice(DEPT_DIAGNOSES[dept_code])
        stay = rng.randint(4, 10)
        dis_dt = end_dt - timedelta(days=rng.randint(0, 6))
        adm_dt = dis_dt - timedelta(days=stay)
        total_fee = _q2(rng.uniform(zy_lo * 0.7, zy_hi * 0.8))
        yb, zf = _split_ins(total_fee, pt[5])
        dep = _q2(max(float(zf) + 500, 4000.0))
        adms_rows.append(
            f"('{adm_no}',NULL,'{pt[0]}','{dept_code}','{doc}','{bed_no}','{_esc(diag)}','{adm_dt.isoformat()}','{dis_dt.isoformat()}',{dep},{total_fee},{yb},{zf},'DISCHARGED','{zylsh}')"
        )
        ods_zy_rows.append(
            f"('{zylsh}','{dis_dt.isoformat()}','{dept_code}','{_esc(dept_name)}',{stay},{total_fee},{yb},{zf})"
        )

    # Sample bed transfer logs (6 records referencing admitted patients)
    for idx in range(min(6, len(admitted_pool))):
        adm_no, _, d_code, _, _, cur_bed = admitted_pool[idx]
        alt_bed = f"{d_code}-08"
        bed_tf_rows.append(
            f"('{adm_no}','{d_code}','{alt_bed}','{d_code}','{cur_bed}','病情评估调整监护床位','admin',NOW() - INTERVAL '{idx + 1} days')"
        )

    # 4. Active 14-day HIS outpatient registrations, prescriptions, labs, invoices (1:1 synced to ODS)
    reg_rows = []
    rx_rows = []
    rx_item_rows = []
    lab_rows = []
    inv_rows = []
    ret_rows = []
    tf_rows = []

    active_n = cfg["active_regs"]
    for i in range(1, active_n + 1):
        day_back = rng.randint(0, 13) if i > 24 else 0  # Ensure >=24 records on end_date for daily summary & live queue
        biz_d = end_dt - timedelta(days=day_back)
        biz_str = biz_d.isoformat()
        dept_code, dept_name, _, _, _, _, _ = rng.choices(CLINICAL_DEPTS, weights=dept_weights)[0]
        pt = rng.choice(all_pts[10:])
        doc = rng.choice(DEPT_DOCTORS[dept_code])
        chief = rng.choice(DEPT_COMPLAINTS[dept_code])
        diag = rng.choice(DEPT_DIAGNOSES[dept_code])
        reg_fee = _q2(rng.choice([15.00, 20.00, 25.00, 30.00]))
        reg_no = f"SBRG{end_dt.strftime('%Y%m%d')}{i:04d}"

        # Status distribution for lively queues
        if i <= 10:
            status = "WAITING"
        elif i <= 20:
            status = "IN_CONSULT"
        elif i <= 34:
            status = "TO_PAY"
        elif i <= 48:
            status = "TO_DISPENSE"
        else:
            status = "DONE"

        need_adm = 1 if (status == "IN_CONSULT" and i % 4 == 0) else 0
        diag_val = "" if status == "WAITING" else diag
        reg_rows.append(
            f"('{reg_no}','{pt[0]}','{dept_code}','{doc}','{biz_str}',{reg_fee},'{_esc(chief)}','{_esc(diag_val)}',{need_adm},'{status}',NOW() - INTERVAL '{day_back * 24 + (i % 9)} hours',NOW() - INTERVAL '{day_back * 24} hours')"
        )

        # Lab order for ~55% of non-waiting regs
        lab_fee_for_inv = Decimal("0.00")
        lab_item_for_inv = None
        if status != "WAITING" and rng.random() < 0.55:
            lab_no = f"SBLB{end_dt.strftime('%Y%m%d')}{i:04d}"
            jcxm, jcfy_f, zxksdm, zxksmc = rng.choice(EXAM_CATALOG[dept_code])
            jcfy = _q2(jcfy_f)
            l_pay = "PAID" if status in ("TO_DISPENSE", "DONE") else "UNPAID"
            inv_no_ref = f"SBIN{end_dt.strftime('%Y%m%d')}{i:04d}" if l_pay == "PAID" else None
            l_stat = "ORDERED" if (status in ("IN_CONSULT", "TO_PAY") and i % 2 == 0) else "COMPLETED"
            is_crit = 1 if (l_stat == "COMPLETED" and i in (12, 23, 35)) else 0
            res_txt = ""
            rep_name = ""
            rep_at = "NULL"
            if l_stat == "COMPLETED":
                res_txt = "肌钙蛋白I 0.52 ng/mL(危急值)，建议立即心内评估" if is_crit else "检验指标已复核回传，基本符合临床诊断"
                rep_name = "高宇航"
                rep_at = f"NOW() - INTERVAL '{day_back * 24} hours'"
            inv_sql = f"'{inv_no_ref}'" if inv_no_ref else "NULL"
            lab_rows.append(
                f"('{lab_no}','{reg_no}','{pt[0]}','{dept_code}','{zxksdm}','{_esc(jcxm)}',{jcfy},'{l_pay}',{inv_sql},'{l_stat}','{_esc(res_txt)}',{is_crit},'{rep_name}',NOW() - INTERVAL '{day_back * 24 + 2} hours',{rep_at})"
            )
            if l_pay == "PAID":
                lab_fee_for_inv = jcfy
                lab_item_for_inv = (jcxm, jcfy, zxksdm, zxksmc)

        # Prescription for TO_PAY / TO_DISPENSE / DONE (~75% of all regs)
        rx_total = Decimal("0.00")
        if status in ("TO_PAY", "TO_DISPENSE", "DONE"):
            rx_no = f"SBRX{end_dt.strftime('%Y%m%d')}{i:04d}"
            pool = DEPT_DRUG_POOL[dept_code]
            chosen_drugs = rng.sample(pool, k=min(2, len(pool)))
            for d_code, d_name, d_price_f, skin_req in chosen_drugs:
                d_price = _q2(d_price_f)
                qty = rng.randint(1, 2)
                sub = _q2(d_price * qty)
                rx_total += sub
                if skin_req:
                    st_res = "PENDING" if status == "TO_DISPENSE" else ("NEGATIVE" if status == "DONE" else "PENDING")
                else:
                    st_res = "NONE"
                rx_item_rows.append(
                    f"('{rx_no}','{d_code}','{_esc(d_name)}',{d_price},{qty},'每日1次，按医嘱规范用药',{sub},{skin_req},'{st_res}')"
                )

            p_pay = "PAID" if status in ("TO_DISPENSE", "DONE") else "UNPAID"
            p_disp = "DISPENSED" if status == "DONE" else "PENDING"
            inv_no_ref = f"SBIN{end_dt.strftime('%Y%m%d')}{i:04d}" if p_pay == "PAID" else None
            inv_sql = f"'{inv_no_ref}'" if inv_no_ref else "NULL"
            disp_at = f"NOW() - INTERVAL '{day_back * 24} hours'" if p_disp == "DISPENSED" else "NULL"
            rx_rows.append(
                f"('{rx_no}','{reg_no}','{pt[0]}','{dept_code}','{doc}',{rx_total},'{p_pay}','{p_disp}',{inv_sql},NOW() - INTERVAL '{day_back * 24 + 1} hours',{disp_at})"
            )

            # Invoice + 1:1 synced ODS rows for PAID visits
            if p_pay == "PAID":
                inv_no = inv_no_ref
                ods_jzlsh = f"SBH{end_dt.strftime('%Y%m%d')}{i:05d}"
                inv_total = _q2(reg_fee + rx_total + lab_fee_for_inv)
                yb, zf = _split_ins(inv_total, pt[5])
                inv_created = "NOW() - INTERVAL '1 hour'" if day_back == 0 else f"NOW() - INTERVAL '{day_back * 24} hours'"
                inv_rows.append(
                    f"('{inv_no}','{reg_no}','{pt[0]}','{dept_code}',{inv_total},{yb},{zf},'医保+扫码','PAID','admin','{ods_jzlsh}',{inv_created})"
                )
                ods_mz_rows.append(
                    f"('{ods_jzlsh}','{biz_str}','{dept_code}','{_esc(dept_name)}','{pt[0]}',{inv_total},{yb},{zf})"
                )
                if lab_item_for_inv:
                    jcxm, jcfy, zxksdm, zxksmc = lab_item_for_inv
                    jcid = f"SBHJ{end_dt.strftime('%Y%m%d')}{i:04d}"
                    ods_jc_rows.append(
                        f"('{jcid}','{ods_jzlsh}','{biz_str}','{_esc(jcxm)}',{jcfy},'{zxksdm}','{_esc(zxksmc)}')"
                    )

    # Sample drug transfers (36 rows)
    all_drug_codes = [f"DRG{k:03d}" for k in range(1, 37)]
    for t_i in range(36):
        dc = all_drug_codes[t_i]
        tt = ["PROCURE_IN", "TO_OP_PHARMACY", "TO_IP_PHARMACY"][t_i % 3]
        qty = rng.choice([40, 60, 80, 100, 120])
        note = "周期采购入库" if tt == "PROCURE_IN" else "药库常规调拨补货"
        tf_rows.append(
            f"('{dc}','{tt}',{qty},'admin','{note}',NOW() - INTERVAL '{(t_i % 12) + 1} hours')"
        )

    # Sample cross-department events (18 operational events, zero PII/money)
    event_templates = [
        ("REG_CREATE",   "reg",   "doc",   "D01", "SBRG", "心内科新挂号进入候诊队列，等待医生接诊", 0),
        ("LAB_CRITICAL", "lab",   "doc",   "D01", "SBLB", "检验科回传心内科危急值报告，请医生优先处理", 1),
        ("RX_CREATE",    "doc",   "pay",   "D02", "SBRX", "呼吸内科签发电子处方(含皮试抗菌药)，已推送收费处", 0),
        ("PAY_SYNC",     "pay",   "pharm", "D04", "SBIN", "消化内科门诊收费完成并同步 ODS，待药房核对发药", 0),
        ("LOW_STOCK",    "pharm", "pharm", "D01", "DRG016", "门诊药房触发低库存预警，建议药库及时调拨补货", 1),
        ("WARD_ORDER",   "ward",  "ward",  "D01", "SBOR", "心内一病区新开住院医嘱，已推送至护士站待执行队列", 0),
        ("BED_TRANSFER", "ward",  "ward",  "D02", "SBAD", "呼吸一病区完成在院患者床位调整，床位矩阵已实时同步", 0),
        ("DISCHARGE_BI", "ward",  "bi",    "D03", "SBAD", "骨科病区完成出院结算并实时写入 BI 住院明细", 0),
    ]
    for e_i, (et, sm, tm, dc, eid, summ, alert) in enumerate(event_templates):
        event_rows.append(
            f"('{et}','{sm}','{tm}','{dc}','{eid}{e_i + 1:02d}','{_esc(summ)}',{alert},NOW() - INTERVAL '{(len(event_templates) - e_i) * 12} minutes')"
        )

    # Assemble SQL script
    lines = [
        "-- ============================================================================",
        f"-- Synthetic Hospital Scale Seed (Tier {scale}, seed={seed}, days={cfg['days']}, end={end_date_str})",
        "-- 100% synthetic mock data. Idempotent via ON CONFLICT DO NOTHING & seed marker.",
        "-- ============================================================================",
        "BEGIN;\n",
    ]

    # Staff
    staff_sql = [
        f"('{eno}','{_esc(en)}','{g}','{_esc(title)}','{dc}','{ph}',1)"
        for eno, en, g, title, dc, ph in EXTRA_STAFF
    ]
    _chunked_insert(lines, "public.mdm_employees", "emp_no, emp_name, gender, title, dept_code, phone, status", staff_sql, "(emp_no)")

    # Patients
    pt_sql = [
        f"('{hz}','{_esc(nm)}','{g}',{age},'{ph}','{ins}','{idm}')"
        for hz, nm, g, age, ph, ins, idm in patients
    ]
    _chunked_insert(lines, "public.his_patients", "hzbh, patient_name, gender, age, phone, insurance_type, id_card_mask", pt_sql, "(hzbh)")

    # Drugs
    drug_sql = [
        f"('{dc}','{_esc(dn)}','{_esc(sp)}','{_esc(un)}','{_esc(cat)}',{_q2(pr)},{ws},{ops},{ips},{ma},{st})"
        for dc, dn, sp, un, cat, pr, ws, ops, ips, ma, st in EXTRA_DRUGS
    ]
    _chunked_insert(
        lines,
        "public.his_drugs",
        "drug_code, drug_name, spec, unit, category, unit_price, warehouse_stock, op_pharmacy_stock, ip_pharmacy_stock, min_stock_alert, skin_test_required",
        drug_sql,
        "(drug_code)",
    )

    # Beds
    _chunked_insert(lines, "public.his_beds", "bed_no, dept_code, ward_name, bed_fee_per_day, status, current_adm_no", extra_beds, "(bed_no)")

    # Registrations
    _chunked_insert(
        lines,
        "public.his_registrations",
        "reg_no, hzbh, dept_code, doctor_emp_no, reg_date, reg_fee, chief_complaint, diagnosis, need_admission, status, created_at, updated_at",
        reg_rows,
        "(reg_no)",
    )

    # Prescriptions
    _chunked_insert(
        lines,
        "public.his_prescriptions",
        "rx_no, reg_no, hzbh, dept_code, doctor_emp_no, total_amount, pay_status, dispense_status, invoice_no, created_at, dispensed_at",
        rx_rows,
        "(rx_no)",
    )

    # Lab Orders
    _chunked_insert(
        lines,
        "public.his_lab_orders",
        "lab_no, reg_no, hzbh, req_dept_code, exec_dept_code, item_name, fee, pay_status, invoice_no, lab_status, result_summary, is_critical, reporter, ordered_at, reported_at",
        lab_rows,
        "(lab_no)",
    )

    # Invoices
    _chunked_insert(
        lines,
        "public.his_invoices",
        "invoice_no, reg_no, hzbh, dept_code, total_amount, insurance_pay, self_pay, pay_method, status, cashier, ods_jzlsh, created_at",
        inv_rows,
        "(invoice_no)",
    )

    # Admissions
    _chunked_insert(
        lines,
        "public.his_admissions",
        "adm_no, reg_no, hzbh, dept_code, doctor_emp_no, bed_no, diagnosis, admit_date, discharge_date, deposit_total, incurred_fee, insurance_pay, self_pay, status, ods_zylsh",
        adms_rows,
        "(adm_no)",
    )

    # Ward Orders
    _chunked_insert(
        lines,
        "public.his_ward_orders",
        "order_id, adm_no, hzbh, dept_code, order_type, drug_code, item_name, quantity, dosage, fee, status, doctor_emp_no, nurse_operator, ordered_at, executed_at",
        ward_order_rows,
        "(order_id)",
    )

    # ODS Outpatient, Exams, Inpatient (chunked 500 rows)
    _chunked_insert(lines, "public.ods_mz_jsmxb", "jzlsh, jsrq, ksdm, ksmc, hzbh, zfy, ybje, zfje", ods_mz_rows, "(jzlsh)")
    _chunked_insert(lines, "public.ods_mz_jcmxb", "jcid, jzlsh, jcrq, jcxm, jcfy, zxksdm, zxksmc", ods_jc_rows, "(jcid)")
    _chunked_insert(lines, "public.ods_zy_jsmxb", "zylsh, cyrq, ksdm, ksmc, zyts, zfy, ybje, zfje", ods_zy_rows, "(zylsh)")

    # Idempotent guard for SERIAL-PK tables (items, transfers, deposit logs, vitals, bed transfers, events)
    seed_marker = f"SCALE_{scale}_{seed}"
    lines.append("DO $$ BEGIN")
    lines.append(f"  IF NOT EXISTS (SELECT 1 FROM public.his_events WHERE entity_id = '{seed_marker}') THEN")
    if rx_item_rows:
        lines.append("    INSERT INTO public.his_prescription_items (rx_no, drug_code, drug_name, unit_price, quantity, dosage, subtotal, skin_test_required, skin_test_result) VALUES")
        lines.append("    " + ",\n    ".join(rx_item_rows) + ";")
    if tf_rows:
        lines.append("    INSERT INTO public.his_drug_transfers (drug_code, transfer_type, quantity, operator, note, created_at) VALUES")
        lines.append("    " + ",\n    ".join(tf_rows) + ";")
    if dep_log_rows:
        lines.append("    INSERT INTO public.his_deposit_logs (adm_no, log_type, amount, operator, note) VALUES")
        lines.append("    " + ",\n    ".join(dep_log_rows) + ";")
    if vital_rows:
        lines.append("    INSERT INTO public.his_vital_signs (adm_no, hzbh, dept_code, recorded_at, temperature, systolic_bp, diastolic_bp, heart_rate, recorder, note) VALUES")
        lines.append("    " + ",\n    ".join(vital_rows) + ";")
    if bed_tf_rows:
        lines.append("    INSERT INTO public.his_bed_transfers (adm_no, from_dept_code, from_bed_no, to_dept_code, to_bed_no, reason, operator, created_at) VALUES")
        lines.append("    " + ",\n    ".join(bed_tf_rows) + ";")
    if event_rows:
        lines.append("    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert, created_at) VALUES")
        lines.append("    " + ",\n    ".join(event_rows) + ";")
    lines.append(
        f"    INSERT INTO public.his_events (event_type, source_module, target_module, dept_code, entity_id, summary, is_alert) "
        f"VALUES ('SCALE_SEED', 'bi', 'his', 'D01', '{seed_marker}', 'Tier {scale} 合成教学数据集加载完成（{cfg['days']}天全院仿真业务）', 0);"
    )
    lines.append("  END IF;")
    lines.append("END $$;\n")
    lines.append("COMMIT;\n")

    summary = {
        "scale": scale,
        "seed": seed,
        "days": cfg["days"],
        "date_range": [start_dt.isoformat(), end_dt.isoformat()],
        "ods_mz_jsmxb": len(ods_mz_rows),
        "ods_mz_jcmxb": len(ods_jc_rows),
        "ods_zy_jsmxb": len(ods_zy_rows),
        "extra_employees": len(EXTRA_STAFF),
        "extra_patients": len(patients),
        "extra_drugs": len(EXTRA_DRUGS),
        "extra_beds": len(extra_beds),
        "his_registrations": len(reg_rows),
        "his_prescriptions": len(rx_rows),
        "his_prescription_items": len(rx_item_rows),
        "his_lab_orders": len(lab_rows),
        "his_invoices": len(inv_rows),
        "his_admissions": len(adms_rows),
        "his_ward_orders": len(ward_order_rows),
        "his_vital_signs": len(vital_rows),
        "his_bed_transfers": len(bed_tf_rows),
        "total_ods_rows": len(ods_mz_rows) + len(ods_jc_rows) + len(ods_zy_rows),
    }
    return "\n".join(lines), summary


def main():
    parser = argparse.ArgumentParser(description="Generate synthetic hospital scale SQL seed.")
    parser.add_argument("--scale", choices=["A", "B", "C"], default="B", help="Data scale tier (default: B ~100k rows)")
    parser.add_argument("--days", type=int, default=0, help="Override number of days")
    parser.add_argument("--seed", type=int, default=20261214, help="Random seed")
    parser.add_argument("--end-date", default="2026-12-14", help="End date YYYY-MM-DD")
    parser.add_argument("--out", default="", help="Output SQL path (e.g. data/seed_his_tier_b.sql)")
    parser.add_argument("--summary", action="store_true", help="Print JSON summary")
    args = parser.parse_args()

    sql_text, summary = generate_dataset(
        scale=args.scale,
        seed=args.seed,
        end_date_str=args.end_date,
        days_override=args.days,
    )
    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(sql_text)
        summary["output_path"] = args.out
        summary["output_bytes"] = len(sql_text.encode("utf-8"))

    if args.summary or not args.out:
        print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
