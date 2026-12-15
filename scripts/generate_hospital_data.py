"""Generate a transactional PostgreSQL seed and its synthetic scenario manifest.

Apply sql/01 through sql/04 before loading the seed into a demo database.
The output replaces prior generated facts and batches in the requested range.
Calendar, schedules, devices, and reconciliation are updated by their natural keys.
"""

import argparse
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import random
import sys


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_START = date(2026, 9, 11)
DEFAULT_SEED = 20261214

OUTPATIENT = "ods_mz_jsmxb"
EXAM = "ods_mz_jcmxb"
INPATIENT = "ods_zy_jsmxb"
CLINICAL = {
    "D01": ("心内科", ("EMP1001", "EMP1002", "EMP2001"), 74, "I10", "高血压"),
    "D02": ("呼吸内科", ("EMP1004", "EMP1005"), 51, "J20.9", "急性支气管炎"),
    "D03": ("骨科", ("EMP1006", "EMP2003"), 47, "M54.5", "下背痛"),
    "D04": ("消化内科", ("EMP1008",), 43, "K29.7", "胃炎"),
    "D05": ("儿科", ("EMP1009",), 46, "J06.9", "急性上呼吸道感染"),
    "D06": ("神经内科", ("EMP1010",), 43, "G43.9", "偏头痛"),
}
EXAM_DEVICES = {
    "CT-01": ("D07", "放射科", "CT"),
    "US-01": ("D08", "超声科", "超声"),
    "LAB-01": ("D09", "检验科", "血常规"),
}
SCENARIOS = {
    date(2026, 11, 18): ("pipeline_gap", "D01"),
    date(2026, 11, 24): ("observed_decline", "D01"),
    date(2026, 11, 28): ("observed_decline", "D07"),
    date(2026, 12, 1): ("mapping_orphan", "D06"),
    date(2026, 12, 3): ("mixed_cause", "D02"),
    date(2026, 12, 5): ("metric_inflation", "D03"),
    date(2026, 12, 7): ("insufficient_evidence", "ALL"),
}
TABLE_COLUMNS = {
    "mdm_employees": "emp_no emp_name gender title dept_code phone status",
    "dim_calendar": "biz_date day_of_week is_weekend is_holiday holiday_name weather_tag",
    "ops_doctor_schedule": "biz_date dept_code emp_no shift_type status suspend_reason",
    "ops_device_log": "biz_date device_id device_name dept_code status downtime_hours note",
    OUTPATIENT: "jzlsh jsrq ksdm ksmc hzbh zfy ybje zfje emp_no ins_type diag_code diag_name drug_fee visit_hour xgbz",
    EXAM: "jcid jzlsh jcrq jcxm jcfy zxksdm zxksmc order_emp_no device_id wait_minutes is_critical",
    INPATIENT: "zylsh cyrq ksdm ksmc zyts zfy ybje zfje hzbh emp_no ins_type drg_code drg_name drg_pay_std drug_fee material_fee",
    "source_recon_snapshot": "biz_date target_table dept_code source_rows source_amount refund_rows source_available",
    "etl_batch_log": "batch_id biz_date target_table dept_code source_rows loaded_rows failed_rows status error_msg duration_sec created_at",
}
UPSERT_KEYS = {
    "dim_calendar": "biz_date",
    "ops_doctor_schedule": "biz_date emp_no shift_type",
    "ops_device_log": "biz_date device_id",
    "source_recon_snapshot": "biz_date target_table dept_code",
}


def money(cents):
    return Decimal(cents).scaleb(-2)


def finance(cents, insurance, rng):
    covered = 0 if insurance == "SELF" else cents * rng.randint(50, 78) // 100
    return money(cents), money(covered), money(cents - covered)


def holiday_name(day):
    if day.month == 10 and 1 <= day.day <= 7:
        return "国庆假期（模拟）"
    if (day.month, day.day) == (1, 1):
        return "元旦（模拟）"
    return None


def record_observation(tables, day, target, dept, source, loaded, refund_rows,
                       problem=None, unavailable=False):
    # Batch counts use the valid source population. Refunds loaded in error are
    # counted separately in the reconciliation snapshot and raw ODS totals.
    source_rows = len(source)
    source_amount = sum(source, Decimal("0.00"))
    tables["source_recon_snapshot"].append((
        day, target, dept, None if unavailable else source_rows,
        None if unavailable else source_amount, refund_rows, not unavailable,
    ))
    if not unavailable:
        failed_rows = source_rows - loaded
        tables["etl_batch_log"].append((
            f"SYN-{day:%Y%m%d}-{target}-{dept}", day, target, dept,
            source_rows, loaded, failed_rows, "PARTIAL_FAIL" if failed_rows else "SUCCESS",
            problem, Decimal("1.00") + Decimal(source_rows).scaleb(-2),
            f"{day.isoformat()} 23:45:00",
        ))
    return {
        "source_rows": None if unavailable else source_rows,
        "source_amount": None if unavailable else str(source_amount),
        "loaded_rows": loaded,
        "refund_rows": refund_rows,
        "source_available": not unavailable,
    }


def generate(seed, start, days):
    rng = random.Random(seed)
    tables = {name: [] for name in TABLE_COLUMNS}
    tables["mdm_employees"].extend([
        ("EMP2001", "模拟医师甲", "女", "主治医师", "D01", "00000002001", 1),
        ("EMP2003", "模拟医师乙", "男", "主治医师", "D03", "00000002003", 1),
    ])
    scenario_results = []
    patient_pool = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        scenario, scenario_dept = SCENARIOS.get(day, (None, None))
        holiday = holiday_name(day)
        weekday = day.isoweekday()
        profile = (118, 106, 104, 100, 102, 67, 60)[weekday - 1]
        if holiday:
            profile = profile * 65 // 100
        tables["dim_calendar"].append((
            day, weekday, weekday >= 6, bool(holiday), holiday,
            rng.choice(("晴", "多云", "阴", "小雨")),
        ))
        active = plan_operations(tables, day, scenario, scenario_dept)
        results = {}
        outpatient_by_dept = {}
        source_by_target = defaultdict(dict)
        loaded_by_target = defaultdict(dict)
        refunds = defaultdict(int)
        errors = {}

        for dept, (name, _, base, diagnosis, diagnosis_name) in CLINICAL.items():
            baseline = max(1, base * profile // 100 + rng.randint(-5, 5))
            count = baseline
            if dept == scenario_dept and scenario in ("observed_decline", "mixed_cause"):
                percent = 65 if scenario == "observed_decline" else 76
                count = max(1, (baseline * percent + 50) // 100)
                results.update(baseline_source_rows=baseline, observed_loss_rows=baseline - count)
            rows = []
            for index in range(count):
                patient = f"SYN-P{rng.randrange(7500):05d}"
                insurance = rng.choice(("UEBMI", "URRBMI", "SELF"))
                total = rng.randint(7000, 89000)
                hour = rng.choice((8, 9, 10, 10, 11, 14, 15, 15, 16, 17))
                rows.append((
                    f"SYN-M{day:%Y%m%d}{dept}{index:03d}", day, dept, name, patient,
                    *finance(total, insurance, rng), rng.choice(active[dept]), insurance,
                    diagnosis, diagnosis_name, money(total * rng.randint(10, 45) // 100), hour, 0,
                ))
            source_by_target[OUTPATIENT][dept] = [row[5] for row in rows]
            if dept == scenario_dept and scenario in ("pipeline_gap", "mapping_orphan", "mixed_cause"):
                missing = {"pipeline_gap": 65, "mapping_orphan": 13, "mixed_cause": 11}[scenario]
                rows = rows[:max(1, len(rows) - missing)]
                errors[dept] = {
                    "pipeline_gap": "门诊结算批次漏同步",
                    "mapping_orphan": "MDM_MAPPING_MISSING: D06 缺少有效科室映射",
                    "mixed_cause": "门诊结算批次部分传输失败",
                }[scenario]
            if dept == scenario_dept and scenario == "metric_inflation":
                for index, row in enumerate(rows[:9]):
                    rows.append((f"SYN-R{day:%Y%m%d}{dept}{index:03d}", *row[1:-1], 2))
                refunds[dept] = sum(row[-1] == 2 for row in rows)
                errors[dept] = "已退费记录进入数仓，实载金额高于有效源账口径"
            outpatient_by_dept[dept] = rows
            tables[OUTPATIENT].extend(rows)
            loaded_by_target[OUTPATIENT][dept] = [row[5] for row in rows if row[-1] == 0]
            patient_pool.extend(row[4] for row in rows if row[-1] == 0)

        exam_candidates = [
            row for rows in outpatient_by_dept.values() for row in rows
            if row[-1] == 0 and rng.randrange(100) < 60
        ]
        exam_rows, exam_results = make_exams(day, scenario, scenario_dept, exam_candidates, rng)
        results.update(exam_results)
        tables[EXAM].extend(exam_rows)
        for dept, _, _ in EXAM_DEVICES.values():
            amounts = [row[4] for row in exam_rows if row[5] == dept]
            source_by_target[EXAM][dept] = loaded_by_target[EXAM][dept] = amounts

        for dept, (name, _, base, diagnosis, diagnosis_name) in CLINICAL.items():
            stays = []
            for index in range(max(1, base * profile // 900 + rng.randint(-1, 2))):
                insurance = rng.choice(("UEBMI", "URRBMI", "SELF"))
                standard = rng.randint(300000, 1500000)
                total = standard * rng.randint(72, 126) // 100
                stays.append((
                    f"SYN-Z{day:%Y%m%d}{dept}{index:03d}", day, dept, name,
                    rng.randint(2, 18), *finance(total, insurance, rng),
                    rng.choice(patient_pool), rng.choice(active[dept]), insurance,
                    f"DRG-{diagnosis}", f"{diagnosis_name}住院组", money(standard),
                    money(total * rng.randint(12, 30) // 100),
                    money(total * rng.randint(5, 40) // 100),
                ))
            tables[INPATIENT].extend(stays)
            amounts = [row[5] for row in stays]
            source_by_target[INPATIENT][dept] = loaded_by_target[INPATIENT][dept] = amounts

        observations = {}
        for target, groups in source_by_target.items():
            loaded = loaded_by_target[target]
            groups["ALL"] = [amount for amounts in groups.values() for amount in amounts]
            loaded["ALL"] = [amount for dept, amounts in loaded.items() if dept != "ALL" for amount in amounts]
            for dept, source in groups.items():
                error, refund_count = None, 0
                if target == OUTPATIENT:
                    error = errors.get(scenario_dept if dept == "ALL" else dept)
                    refund_count = sum(refunds.values()) if dept == "ALL" else refunds[dept]
                observations[target, dept] = record_observation(
                    tables, day, target, dept, source, len(loaded[dept]), refund_count,
                    error, scenario == "insufficient_evidence",
                )

        if scenario:
            target = EXAM if scenario_dept == "D07" else OUTPATIENT
            results.update(observations[target, scenario_dept])
            if target == EXAM:
                ods_amounts = [row[4] for row in exam_rows if row[5] == scenario_dept]
            elif scenario_dept == "ALL":
                ods_amounts = [row[5] for rows in outpatient_by_dept.values() for row in rows]
            else:
                ods_amounts = [row[5] for row in outpatient_by_dept[scenario_dept]]
            ods_amount = sum(ods_amounts, Decimal("0.00"))
            results.update(ods_rows=len(ods_amounts), ods_amount=str(ods_amount))
            if results["source_available"]:
                results["missing_rows"] = results["source_rows"] - results["loaded_rows"]
                results["amount_gap"] = str(Decimal(results["source_amount"]) - ods_amount)
            if scenario == "metric_inflation":
                results["inflated_amount"] = str(ods_amount - Decimal(results["source_amount"]))
            if scenario == "insufficient_evidence":
                results["unavailable_targets"] = [OUTPATIENT, EXAM, INPATIENT]
            scenario_results.append({"date": day.isoformat(), "scenario": scenario,
                                     "dept_code": scenario_dept, "target_table": target, **results})

    manifest = {
        "schema_version": 1,
        "seed": seed,
        "start_date": start.isoformat(),
        "end_date": (start + timedelta(days=days - 1)).isoformat(),
        "days": days,
        "row_counts": {table: len(rows) for table, rows in tables.items()},
        "scenarios": scenario_results,
    }
    return tables, manifest


def plan_operations(tables, day, scenario, dept_affected):
    active = {}
    for dept, (_, doctors, *_) in CLINICAL.items():
        active[dept] = []
        for doctor in doctors:
            status, reason = "OPEN", None
            if scenario == "observed_decline" and dept_affected == dept and doctor in ("EMP1001", "EMP1002"):
                status, reason = "SUSPENDED", "学术会议停诊"
            if scenario == "mixed_cause" and doctor == "EMP1004":
                status, reason = "LEAVE", "医生请假"
            if status == "OPEN":
                active[dept].append(doctor)
            for shift in ("AM", "PM"):
                tables["ops_doctor_schedule"].append((day, dept, doctor, shift, status, reason))

    for device, (dept, _, name) in EXAM_DEVICES.items():
        fault = scenario == "observed_decline" and dept_affected == dept
        tables["ops_device_log"].append((
            day, device, name, dept, "FAULT" if fault else "NORMAL",
            Decimal("5.0") if fault else Decimal("0.0"), "CT 设备故障" if fault else None,
        ))
    return active


def make_exams(day, scenario, dept_affected, candidates, rng):
    rows = []
    for index, visit in enumerate(candidates):
        device = rng.choice(("CT-01", "CT-01", "US-01", "LAB-01", "LAB-01"))
        dept, name, exam = EXAM_DEVICES[device]
        low, high = {"CT-01": (21000, 73000), "US-01": (9000, 27000), "LAB-01": (2500, 10000)}[device]
        rows.append((
            f"SYN-J{day:%Y%m%d}{index:05d}", visit[0], day, exam,
            money(rng.randint(low, high)), dept, name, visit[8], device,
            rng.randint(12, 54), int(rng.randrange(40) == 0),
        ))
    if scenario != "observed_decline" or dept_affected != "D07":
        return rows, {}

    ct = [row for row in rows if row[8] == "CT-01"]
    retained = {row[0] for row in ct[:max(1, len(ct) * 38 // 100)]}
    affected = [(*row[:9], row[9] + 75, row[10]) for row in ct if row[0] in retained]
    return [row for row in rows if row[8] != "CT-01"] + affected, {
        "device_id": "CT-01",
        "downtime_hours": "5.0",
        "baseline_source_rows": len(ct),
        "observed_loss_rows": len(ct) - len(affected),
        "baseline_amount": str(sum((row[4] for row in ct), Decimal("0.00"))),
        "baseline_wait_minutes_total": sum(row[9] for row in ct),
        "wait_minutes_total": sum(row[9] for row in affected),
    }


def sql_literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, Decimal)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def write_sql(path, tables, manifest):
    start = sql_literal(manifest["start_date"])
    end = sql_literal(manifest["end_date"])
    with path.open("w", encoding="utf-8", newline="\n") as output:
        output.write("-- Synthetic hospital demo data. Apply SQL migrations 01 through 04 first.\nBEGIN;\n")
        output.write("SET LOCAL standard_conforming_strings = on;\n")
        for table, key, day_column in (
            (EXAM, "jcid", "jcrq"), (INPATIENT, "zylsh", "cyrq"),
            (OUTPATIENT, "jzlsh", "jsrq"), ("etl_batch_log", "batch_id", "biz_date"),
        ):
            output.write(f"DELETE FROM public.{table} WHERE {key} LIKE 'SYN-%' AND {day_column} BETWEEN {start} AND {end};\n")
        for table, rows in tables.items():
            columns = TABLE_COLUMNS[table].split()
            suffix = ";\n"
            if table == "mdm_employees":
                suffix = " ON CONFLICT (emp_no) DO NOTHING;\n"
            elif table in UPSERT_KEYS:
                keys = UPSERT_KEYS[table].split()
                updates = ", ".join(f"{col} = EXCLUDED.{col}" for col in columns if col not in keys)
                suffix = f" ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {updates};\n"
            for index in range(0, len(rows), 500):
                values = (", ".join(map(sql_literal, row)) for row in rows[index:index + 500])
                output.write(f"INSERT INTO public.{table} ({', '.join(columns)}) VALUES\n(")
                output.write("),\n(".join(values))
                output.write(")" + suffix)
        output.write("COMMIT;\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", default=DEFAULT_SEED, type=int)
    parser.add_argument("--start-date", default=DEFAULT_START, type=date.fromisoformat)
    parser.add_argument("--days", default=90, type=int)
    parser.add_argument("--output-sql", default=ROOT / "data" / "seed_90d_hospital.sql", type=Path)
    parser.add_argument("--manifest", default=ROOT / "scripts" / "scenarios_manifest.json", type=Path)
    parser.add_argument("--summary", action="store_true", help="print generated counts and scenario statistics")
    args = parser.parse_args(argv)
    if args.days < 1 or args.days - 1 > (date.max - args.start_date).days:
        parser.error("--days must be positive and fit within the supported date range")
    if args.output_sql.resolve() == args.manifest.resolve():
        parser.error("--output-sql and --manifest must refer to different files")
    tables, manifest = generate(args.seed, args.start_date, args.days)
    args.output_sql.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    write_sql(args.output_sql, tables, manifest)
    summary = json.dumps(manifest, ensure_ascii=False, indent=2)
    with args.manifest.open("w", encoding="utf-8", newline="\n") as mf:
        mf.write(summary + "\n")
    if args.summary:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(summary)


if __name__ == "__main__":
    main()
