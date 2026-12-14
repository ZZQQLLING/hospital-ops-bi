"""Check the data generator through its CLI and independently read its seed."""

from collections import Counter, defaultdict
import csv
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "generate_hospital_data.py"
OUTPATIENT = "ods_mz_jsmxb"
EXAM = "ods_mz_jcmxb"
INPATIENT = "ods_zy_jsmxb"


def run_generator(folder, *options):
    output = folder / "data" / "hospital.sql"
    manifest = folder / "metadata" / "scenarios.json"
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "--output-sql", str(output),
         "--manifest", str(manifest), *options],
        cwd=folder.parent, encoding="utf-8", capture_output=True, check=True,
    )
    return output, manifest, result.stdout


def parse_inserts(sql):
    tables = defaultdict(list)
    for line in sql.splitlines():
        header = re.fullmatch(r"INSERT INTO public\.(\w+) \(([^)]+)\) VALUES", line)
        if header:
            table, columns = header[1], header[2].split(", ")
        elif line.startswith("("):
            tuple_text = line.partition(" ON CONFLICT ")[0]
            fields = tuple_text[1:tuple_text.rindex(")")]
            values = next(csv.reader([fields], quotechar="'", skipinitialspace=True))
            tables[table].append(dict(zip(columns, values, strict=True)))
    return tables


def total(rows, column):
    return sum((Decimal(row[column]) for row in rows), Decimal("0.00"))


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        cls.sql_path, cls.manifest_path, stdout = run_generator(cls.folder / "first", "--summary")
        cls.manifest = json.loads(cls.manifest_path.read_text(encoding="utf-8"))
        cls.summary = json.loads(stdout)
        cls.sql = cls.sql_path.read_text(encoding="utf-8")
        cls.tables = parse_inserts(cls.sql)

    def test_cli_default_period_and_manifest(self):
        self.assertEqual(self.manifest, self.summary)
        self.assertEqual(self.manifest, json.loads(
            (ROOT / "scripts" / "scenarios_manifest.json").read_text(encoding="utf-8")
        ))
        self.assertEqual(self.manifest["seed"], 20261214)
        self.assertEqual(self.manifest["start_date"], "2026-09-11")
        self.assertEqual(self.manifest["end_date"], "2026-12-09")
        self.assertEqual(self.manifest["days"], 90)
        self.assertEqual(self.manifest["row_counts"], {key: len(rows) for key, rows in self.tables.items()})

    def test_determinism_and_custom_range(self):
        sql, manifest, _ = run_generator(self.folder / "second", "--seed", "20261214")
        self.assertEqual(sql.read_bytes(), self.sql_path.read_bytes())
        self.assertEqual(manifest.read_bytes(), self.manifest_path.read_bytes())
        sql, manifest, _ = run_generator(
            self.folder / "custom", "--seed", "13", "--start-date", "2026-12-07", "--days", "2"
        )
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(metadata["seed"], 13)
        self.assertEqual(metadata["end_date"], "2026-12-08")
        self.assertEqual([row["scenario"] for row in metadata["scenarios"]], ["insufficient_evidence"])
        other, _, _ = run_generator(
            self.folder / "other", "--seed", "14", "--start-date", "2026-12-07", "--days", "2"
        )
        self.assertNotEqual(sql.read_bytes(), other.read_bytes())

    def test_sql_transaction_and_repeatable_paths(self):
        self.assertIn("\nBEGIN;\n", self.sql)
        self.assertTrue(self.sql.endswith("\nCOMMIT;\n"))
        self.assertNotRegex(self.sql, r"(?im)^\s*(?:TRUNCATE|DROP)\b")
        for table in (OUTPATIENT, EXAM, INPATIENT, "etl_batch_log"):
            self.assertRegex(self.sql, rf"DELETE FROM public\.{table} WHERE \w+ LIKE 'SYN-%' AND \w+ BETWEEN '2026-09-11' AND '2026-12-09';")
        self.assertIn("ON CONFLICT (emp_no) DO NOTHING;", self.sql)
        self.assertIn("ON CONFLICT (biz_date, target_table, dept_code) DO UPDATE", self.sql)
        self.assertNotIn("INSERT INTO public.mdm_code_mapping", self.sql)
        self.assertNotIn("INSERT INTO public.mdm_departments", self.sql)

    def test_finance_relations_volume_and_phones(self):
        visits = self.tables[OUTPATIENT]
        exams = self.tables[EXAM]
        stays = self.tables[INPATIENT]
        for rows, key, low, high in ((visits, "jzlsh", 18000, 30000),
                                     (exams, "jcid", 10000, 18000),
                                     (stays, "zylsh", 2000, 3500)):
            self.assertTrue(low <= len(rows) <= high, (key, len(rows)))
            self.assertEqual(len({row[key] for row in rows}), len(rows))
        for row in visits + stays:
            self.assertEqual(Decimal(row["zfy"]), Decimal(row["ybje"]) + Decimal(row["zfje"]))
            self.assertLessEqual(Decimal(row["drug_fee"]) + Decimal(row.get("material_fee", "0")),
                                 Decimal(row["zfy"]))
        visit_ids = {row["jzlsh"] for row in visits}
        patients = {row["hzbh"] for row in visits if row["xgbz"] == "0"}
        self.assertTrue({row["jzlsh"] for row in exams} <= visit_ids)
        self.assertTrue({row["hzbh"] for row in stays} <= patients)
        mdm_sql = (ROOT / "sql" / "03_mdm_tables.sql").read_text(encoding="utf-8")
        original = re.findall(r"\('(?P<emp>EMP10\d{2})'[^\n]*,\s*'(?P<phone>\d+)',\s*[01]\)", mdm_sql)
        self.assertEqual({key for key, _ in original}, {f"EMP{i}" for i in range(1001, 1014)})
        added = [(row["emp_no"], row["phone"]) for row in self.tables["mdm_employees"]]
        self.assertTrue({key for key, _ in original}.isdisjoint(key for key, _ in added))
        for _, phone in original + added:
            self.assertRegex(phone, r"^[0-9]{11}$")

    def test_volume_tracks_weekday_weekend_and_holiday(self):
        daily = Counter(row["jsrq"] for row in self.tables[OUTPATIENT] if row["xgbz"] == "0")
        calendar = self.tables["dim_calendar"]
        self.assertEqual(len(calendar), 90)
        groups = defaultdict(list)
        for row in calendar:
            day = row["biz_date"]
            weekday = date.fromisoformat(day).isoweekday()
            self.assertEqual(int(row["day_of_week"]), weekday)
            self.assertEqual(row["is_weekend"] == "TRUE", weekday >= 6)
            category = "holiday" if row["is_holiday"] == "TRUE" else str(weekday)
            groups[category].append(daily[day])
        average = {group: sum(counts) / len(counts) for group, counts in groups.items()}
        self.assertGreater(average["1"], average["2"])
        self.assertGreater(average["1"], average["6"])
        self.assertGreater(average["1"], average["7"])
        self.assertGreater(average["3"], average["holiday"])

    def test_scenarios_match_warehouse_and_reconciliation(self):
        expected = {
            "2026-11-18": ("pipeline_gap", OUTPATIENT, "D01"),
            "2026-11-24": ("observed_decline", OUTPATIENT, "D01"),
            "2026-11-28": ("observed_decline", EXAM, "D07"),
            "2026-12-01": ("mapping_orphan", OUTPATIENT, "D06"),
            "2026-12-03": ("mixed_cause", OUTPATIENT, "D02"),
            "2026-12-05": ("metric_inflation", OUTPATIENT, "D03"),
            "2026-12-07": ("insufficient_evidence", OUTPATIENT, "ALL"),
        }
        cases = {case["date"]: case for case in self.manifest["scenarios"]}
        self.assertEqual(len(self.manifest["scenarios"]), len(expected))
        self.assertEqual(set(cases), set(expected))
        schedules = self.tables["ops_doctor_schedule"]
        for when, (name, target, dept) in expected.items():
            with self.subTest(scenario=name, day=when):
                case = cases[when]
                self.assertEqual((case["scenario"], case["target_table"], case["dept_code"]),
                                 (name, target, dept))
                date_col, dept_col, amount_col = ("jcrq", "zxksdm", "jcfy") if target == EXAM else ("jsrq", "ksdm", "zfy")
                warehouse = [row for row in self.tables[target] if row[date_col] == when
                             and (dept == "ALL" or row[dept_col] == dept)]
                self.assertEqual(case["ods_rows"], len(warehouse))
                self.assertEqual(Decimal(case["ods_amount"]), total(warehouse, amount_col))

                recon = [row for row in self.tables["source_recon_snapshot"] if
                         (row["biz_date"], row["target_table"], row["dept_code"]) == (when, target, dept)]
                self.assertEqual(len(recon), 1)
                if name == "insufficient_evidence":
                    self.assertFalse(case["source_available"])
                    self.assertEqual(set(case["unavailable_targets"]), {OUTPATIENT, EXAM, INPATIENT})
                    unavailable = [row for row in self.tables["source_recon_snapshot"] if row["biz_date"] == when]
                    self.assertEqual({row["target_table"] for row in unavailable}, {OUTPATIENT, EXAM, INPATIENT})
                    for row in unavailable:
                        self.assertEqual((row["source_available"], row["source_rows"], row["source_amount"]),
                                         ("FALSE", "NULL", "NULL"))
                    self.assertIsNone(case["source_rows"])
                    self.assertIsNone(case["source_amount"])
                    self.assertTrue(all(row["biz_date"] != when for row in self.tables["etl_batch_log"]))
                    continue

                self.assertTrue(case["source_available"])
                self.assertEqual(recon[0]["source_available"], "TRUE")
                self.assertEqual(case["source_rows"], int(recon[0]["source_rows"]))
                self.assertEqual(case["source_amount"], recon[0]["source_amount"])
                self.assertEqual(case["refund_rows"], int(recon[0]["refund_rows"]))
                self.assertEqual(Decimal(case["amount_gap"]),
                                 Decimal(case["source_amount"]) - total(warehouse, amount_col))
                batch, = (row for row in self.tables["etl_batch_log"] if
                          (row["biz_date"], row["target_table"], row["dept_code"]) == (when, target, dept))
                valid = [row for row in warehouse if row.get("xgbz") != "2"]
                self.assertEqual(case["loaded_rows"], len(valid))
                self.assertEqual(tuple(int(batch[key]) for key in ("source_rows", "loaded_rows", "failed_rows")),
                                 (case["source_rows"], case["loaded_rows"], case["missing_rows"]))
                self.assertEqual(case["missing_rows"], case["source_rows"] - len(valid))

                if name in ("pipeline_gap", "mapping_orphan", "mixed_cause"):
                    self.assertEqual(batch["status"], "PARTIAL_FAIL")
                    self.assertGreater(Decimal(case["amount_gap"]), Decimal(0))
                    self.assertEqual(case["missing_rows"], {"pipeline_gap": 65, "mapping_orphan": 13, "mixed_cause": 11}[name])
                    if name == "mapping_orphan":
                        self.assertIn("MDM_MAPPING_MISSING", batch["error_msg"])
                else:
                    self.assertEqual(batch["status"], "SUCCESS")
                    self.assertEqual(case["missing_rows"], 0)
                    self.assertEqual(Decimal(case["source_amount"]), total(valid, amount_col))

                if "baseline_source_rows" in case:
                    self.assertEqual(case["baseline_source_rows"] - case["source_rows"], case["observed_loss_rows"])
                    self.assertGreater(case["observed_loss_rows"], 0)
                if when == "2026-11-24":
                    actual = {(row["emp_no"], row["shift_type"]) for row in schedules if
                              row["biz_date"] == when and row["status"] == "SUSPENDED"}
                    self.assertEqual(actual, {(emp, shift) for emp in ("EMP1001", "EMP1002") for shift in ("AM", "PM")})
                    self.assertTrue(all(row["emp_no"] not in {"EMP1001", "EMP1002"} for row in warehouse))
                    self.assertAlmostEqual(case["observed_loss_rows"] / case["baseline_source_rows"], 0.35, delta=0.02)
                if target == EXAM:
                    fault, = (row for row in self.tables["ops_device_log"] if row["biz_date"] == when and row["device_id"] == "CT-01")
                    self.assertEqual((fault["status"], fault["downtime_hours"], fault["dept_code"]),
                                     ("FAULT", "5.0", "D07"))
                    self.assertEqual(case["downtime_hours"], fault["downtime_hours"])
                    self.assertTrue(all(row["device_id"] == case["device_id"] for row in warehouse))
                    self.assertLess(total(warehouse, amount_col), Decimal(case["baseline_amount"]) / 2)
                    self.assertEqual(sum(int(row["wait_minutes"]) for row in warehouse), case["wait_minutes_total"])
                    self.assertGreater(case["wait_minutes_total"] / len(warehouse),
                                       case["baseline_wait_minutes_total"] / case["baseline_source_rows"] + 50)
                if name == "mixed_cause":
                    leave = [row for row in schedules if row["biz_date"] == when and row["status"] == "LEAVE"]
                    self.assertEqual({(row["emp_no"], row["dept_code"]) for row in leave}, {("EMP1004", "D02")})
                    self.assertEqual(case["baseline_source_rows"], len(warehouse) + case["observed_loss_rows"] + case["missing_rows"])
                if name == "metric_inflation":
                    refunds = [row for row in warehouse if row["xgbz"] == "2"]
                    self.assertEqual(len(refunds), 9)
                    self.assertEqual(case["refund_rows"], len(refunds))
                    self.assertEqual(Decimal(case["inflated_amount"]), total(refunds, "zfy"))


if __name__ == "__main__":
    unittest.main()
