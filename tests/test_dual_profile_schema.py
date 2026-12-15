import re
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = (
    "01_ods_tables.sql",
    "02_ads_views.sql",
    "03_mdm_tables.sql",
    "04_ops_and_traceops_schema.sql",
    "05_ads_advanced_views.sql",
    "06_his_tables.sql",
    "07_his_clinical_ext.sql",
)

DDL = re.compile(
    r"\b(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW|(?:UNIQUE\s+)?INDEX)"
    r"|ADD\s+COLUMN)\s+(?:IF\s+NOT\s+EXISTS\s+)?[\w.]+",
    re.IGNORECASE,
)


class DualProfileSchemaTests(unittest.TestCase):
    def test_migration_order_and_key_objects(self):
        paths = sorted((ROOT / "sql").glob("[0-9][0-9]_*.sql"))
        required = (
            ("ods_mz_jsmxb", "ods_mz_jcmxb", "ods_zy_jsmxb"),
            ("ads_daily_hospital_ops", "ads_dept_revenue_rank", "ads_exam_summary"),
            ("mdm_departments", "mdm_code_mapping", "mdm_audit_log"),
            ("dim_calendar", "ops_doctor_schedule", "ops_device_log", "etl_batch_log",
             "source_recon_snapshot", "traceops_audit_log", "idx_etl_batch_date_table"),
            ("ads_daily_trust_signals", "ads_patient_360_summary"),
            ("his_patients", "his_invoices", "his_admissions", "uq_his_patients_id_card_hash"),
            ("his_events", "his_ward_orders", "idx_his_events_dept"),
        )
        self.assertEqual(tuple(path.name for path in paths), MIGRATIONS)
        for path, expected in zip(paths, required):
            with self.subTest(migration=path.name):
                source = path.read_text(encoding="utf-8")
                source = re.sub(r"/\*.*?\*/|--[^\n]*", "", source, flags=re.DOTALL)
                definitions = [" ".join(match.upper().split()) for match in DDL.findall(source)]
                created = set()
                for definition in definitions:
                    clause, identifier = definition.rsplit(" ", 1)
                    if clause.endswith("VIEW"):
                        self.assertEqual(clause, "CREATE OR REPLACE VIEW")
                    else:
                        self.assertTrue(clause.endswith(" IF NOT EXISTS"), definition)
                    if clause.startswith("CREATE "):
                        created.add(identifier.removeprefix("PUBLIC.").lower())
                self.assertLessEqual(set(expected), created)
                if path.name == "06_his_tables.sql":
                    self.assertRegex(
                        source,
                        r"(?is)CREATE UNIQUE INDEX IF NOT EXISTS uq_his_patients_id_card_hash"
                        r"\s+ON\s+public\.his_patients\s*\(id_card_hash\)"
                        r"\s+WHERE\s+id_card_hash IS NOT NULL",
                    )

    def test_seed_entrypoints(self):
        cases = {
            "seed_his_scale.py": ("--scale", "--days", "--out"),
            "generate_hospital_data.py": ("--days", "--output-sql", "--manifest"),
        }
        for script, flags in cases.items():
            with self.subTest(script=script):
                help_result = subprocess.run(
                    [sys.executable, "-X", "utf8", str(ROOT / "scripts" / script), "--help"],
                    cwd=ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    timeout=15,
                    check=True,
                )
                for flag in flags:
                    self.assertRegex(help_result.stdout, rf"(?<!\S){re.escape(flag)}(?=\s|[=,\]])")

    def test_readme_documents_separate_databases(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        section = re.search(r"(?ms)^## 双数据库 Profile 隔离规范.*?(?=^## |\Z)", readme)
        self.assertIsNotNone(section)
        profile_text = section.group()
        for profile, database, script in (
            ("A", "hospital_ops", "seed_his_scale.py"),
            ("B", "hospital_traceops", "generate_hospital_data.py"),
        ):
            with self.subTest(profile=profile):
                self.assertRegex(
                    profile_text,
                    rf"(?m)^\|[^|\n]*Profile {profile}[^|\n]*\|\s*`{database}`\s*\|[^|\n]*"
                    rf"\|\s*`scripts/{re.escape(script)}`\s*\|",
                )
        self.assertIn("严禁将两套种子灌进同一个数据库", profile_text)
        quick_start = re.search(r"(?ms)^## 快速启动$.*?(?=^## |\Z)", readme)
        self.assertIsNotNone(quick_start)
        documented = re.findall(r"`sql/([0-9]{2}_\w+\.sql)`", quick_start.group())
        self.assertEqual(tuple(documented), MIGRATIONS)


if __name__ == "__main__":
    unittest.main()
