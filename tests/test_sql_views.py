"""Verify SQL schema/view contracts and trust-signal reconciliation edge cases."""

from decimal import Decimal
from pathlib import Path
import re
import sqlite3
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_04 = (ROOT / "sql" / "04_ops_and_traceops_schema.sql").read_text(encoding="utf-8")
VIEWS_05 = (ROOT / "sql" / "05_ads_advanced_views.sql").read_text(encoding="utf-8")


def extract_view_sql(sql_text: str, view_name: str) -> str:
    pattern = rf"CREATE OR REPLACE VIEW public\.{re.escape(view_name)} AS(.*?);\s*(?:\r?\n|$)"
    match = re.search(pattern, sql_text, flags=re.DOTALL)
    if not match:
        raise AssertionError(f"View public.{view_name} not found")
    return match.group(1)


class SqlViewContractTests(unittest.TestCase):
    def test_trust_signals_view_exposes_and_checks_amount_mismatch(self):
        view_sql = extract_view_sql(VIEWS_05, "ads_daily_trust_signals")
        self.assertIn("GROUP BY GROUPING SETS ((jsrq, ksdm), (jsrq))", view_sql)
        self.assertIn("s.source_amount", view_sql)
        self.assertIn("COALESCE(w.warehouse_amount, 0) AS warehouse_amount", view_sql)
        self.assertIn("END AS amount_gap", view_sql)
        self.assertIn("s.source_rows IS NULL OR s.source_amount IS NULL THEN 'INSUFFICIENT_EVIDENCE'", view_sql)
        self.assertRegex(
            view_sql,
            r"s\.source_amount <> COALESCE\(w\.warehouse_amount, 0\)",
        )
        self.assertIn("'MAPPING_ORPHAN'", view_sql)

    def test_schema_04_allows_null_source_metrics_when_unavailable(self):
        match = re.search(
            r"CREATE TABLE IF NOT EXISTS public\.source_recon_snapshot \((.*?)\);",
            SCHEMA_04,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(match)
        body = match.group(1)
        self.assertNotRegex(body, r"source_rows\s+INT\s+NOT NULL")
        self.assertNotRegex(body, r"source_amount\s+NUMERIC\(14,2\)\s+NOT NULL")

    def test_same_rows_different_amount_triggers_recon_mismatch(self):
        """Mirror ads_daily_trust_signals CASE logic in SQLite to guard equal-rows/amount-drift."""
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(
            """
            CREATE TABLE ods_mz_jsmxb (
                jzlsh TEXT PRIMARY KEY,
                jsrq TEXT NOT NULL,
                ksdm TEXT NOT NULL,
                zfy REAL NOT NULL,
                xgbz INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE source_recon_snapshot (
                biz_date TEXT NOT NULL,
                target_table TEXT NOT NULL,
                dept_code TEXT NOT NULL,
                source_rows INTEGER,
                source_amount REAL,
                refund_rows INTEGER NOT NULL DEFAULT 0,
                source_available INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE etl_batch_log (
                batch_id TEXT PRIMARY KEY,
                biz_date TEXT NOT NULL,
                target_table TEXT NOT NULL,
                dept_code TEXT NOT NULL,
                failed_rows INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                error_msg TEXT
            );
            CREATE TABLE ops_doctor_schedule (
                biz_date TEXT NOT NULL,
                dept_code TEXT NOT NULL,
                emp_no TEXT NOT NULL,
                status TEXT NOT NULL
            );
            """
        )
        # 2026-12-08: same rows (2 vs 2), zero refund/failed, amount differs (300 vs 250) -> RECON_MISMATCH.
        # 2026-12-09: same rows (1 vs 1), same amount (120 vs 120) -> TRUSTED.
        # 2026-12-10: source_available=1, same rows (1 vs 1), source_amount IS NULL -> INSUFFICIENT_EVIDENCE.
        conn.executemany(
            "INSERT INTO ods_mz_jsmxb (jzlsh, jsrq, ksdm, zfy, xgbz) VALUES (?, ?, ?, ?, ?)",
            [
                ("J1", "2026-12-08", "D01", 100.00, 0),
                ("J2", "2026-12-08", "D01", 150.00, 0),
                ("J3", "2026-12-09", "D01", 120.00, 0),
                ("J4", "2026-12-10", "D01", 88.00, 0),
            ],
        )
        conn.executemany(
            "INSERT INTO source_recon_snapshot VALUES (?, 'ods_mz_jsmxb', ?, ?, ?, 0, 1)",
            [
                ("2026-12-08", "D01", 2, 300.00),
                ("2026-12-08", "ALL", 2, 300.00),
                ("2026-12-09", "D01", 1, 120.00),
                ("2026-12-09", "ALL", 1, 120.00),
                ("2026-12-10", "D01", 1, None),
                ("2026-12-10", "ALL", 1, None),
            ],
        )
        conn.executemany(
            "INSERT INTO etl_batch_log VALUES (?, ?, 'ods_mz_jsmxb', ?, 0, 'SUCCESS', NULL)",
            [
                ("B1", "2026-12-08", "D01"),
                ("B2", "2026-12-08", "ALL"),
                ("B3", "2026-12-09", "D01"),
                ("B4", "2026-12-09", "ALL"),
                ("B5", "2026-12-10", "D01"),
                ("B6", "2026-12-10", "ALL"),
            ],
        )

        rows = conn.execute(
            """
            WITH wh_mz AS (
                SELECT jsrq AS biz_date, ksdm AS dept_code,
                       COUNT(*) AS warehouse_rows,
                       SUM(CASE WHEN xgbz = 2 THEN 1 ELSE 0 END) AS warehouse_refund_rows,
                       ROUND(SUM(zfy), 2) AS warehouse_amount
                FROM ods_mz_jsmxb
                GROUP BY jsrq, ksdm
                UNION ALL
                SELECT jsrq AS biz_date, 'ALL' AS dept_code,
                       COUNT(*) AS warehouse_rows,
                       SUM(CASE WHEN xgbz = 2 THEN 1 ELSE 0 END) AS warehouse_refund_rows,
                       ROUND(SUM(zfy), 2) AS warehouse_amount
                FROM ods_mz_jsmxb
                GROUP BY jsrq
            ),
            src_mz AS (
                SELECT biz_date, dept_code, source_rows, source_amount, source_available
                FROM source_recon_snapshot
                WHERE target_table = 'ods_mz_jsmxb'
            ),
            batch_mz AS (
                SELECT biz_date, dept_code,
                       MAX(CASE WHEN status IN ('PARTIAL_FAIL', 'FAILED') THEN 1 ELSE 0 END) AS has_failed_batch,
                       GROUP_CONCAT(error_msg, '; ') AS batch_errors
                FROM etl_batch_log
                WHERE target_table = 'ods_mz_jsmxb'
                GROUP BY biz_date, dept_code
            )
            SELECT
                s.biz_date,
                s.dept_code,
                s.source_rows - COALESCE(w.warehouse_rows, 0) AS row_gap,
                CASE
                    WHEN COALESCE(s.source_available, 0) = 0 OR s.source_amount IS NULL THEN NULL
                    ELSE ROUND(s.source_amount - COALESCE(w.warehouse_amount, 0), 2)
                END AS amount_gap,
                CASE
                    WHEN COALESCE(s.source_available, 0) = 0 OR s.source_rows IS NULL OR s.source_amount IS NULL THEN 'INSUFFICIENT_EVIDENCE'
                    WHEN COALESCE(w.warehouse_refund_rows, 0) > 0 AND COALESCE(w.warehouse_rows, 0) > s.source_rows THEN 'METRIC_INFLATION'
                    WHEN s.source_rows > COALESCE(w.warehouse_rows, 0) AND COALESCE(b.has_failed_batch, 0) = 1
                         AND (LOWER(COALESCE(b.batch_errors, '')) LIKE '%mapping%' OR COALESCE(b.batch_errors, '') LIKE '%映射%') THEN 'MAPPING_ORPHAN'
                    WHEN s.source_rows > COALESCE(w.warehouse_rows, 0) AND COALESCE(b.has_failed_batch, 0) = 1 THEN 'PIPELINE_GAP'
                    WHEN s.source_rows <> COALESCE(w.warehouse_rows, 0)
                         OR s.source_amount <> COALESCE(w.warehouse_amount, 0) THEN 'RECON_MISMATCH'
                    ELSE 'TRUSTED'
                END AS trust_signal
            FROM src_mz s
            LEFT JOIN wh_mz w ON s.biz_date = w.biz_date AND s.dept_code = w.dept_code
            LEFT JOIN batch_mz b ON s.biz_date = b.biz_date AND s.dept_code = b.dept_code
            ORDER BY s.biz_date, s.dept_code
            """
        ).fetchall()

        result = {
            (d, dept): (row_gap, None if amount_gap is None else Decimal(str(amount_gap)), sig)
            for d, dept, row_gap, amount_gap, sig in rows
        }
        self.assertEqual(result[("2026-12-08", "D01")], (0, Decimal("50.0"), "RECON_MISMATCH"))
        self.assertEqual(result[("2026-12-08", "ALL")], (0, Decimal("50.0"), "RECON_MISMATCH"))
        self.assertEqual(result[("2026-12-09", "D01")], (0, Decimal("0.0"), "TRUSTED"))
        self.assertEqual(result[("2026-12-09", "ALL")], (0, Decimal("0.0"), "TRUSTED"))
        self.assertEqual(result[("2026-12-10", "D01")], (0, None, "INSUFFICIENT_EVIDENCE"))
        self.assertEqual(result[("2026-12-10", "ALL")], (0, None, "INSUFFICIENT_EVIDENCE"))


if __name__ == "__main__":
    unittest.main()
