"""Platform HTTP contracts with real handlers and a read-only DB fixture."""

from collections import Counter
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "web") not in sys.path:
    sys.path.insert(0, str(ROOT / "web"))

import auth
import bi_service
import db
import ops_service
import server

RANGE = {"start": "2026-12-03", "end": "2026-12-09"}
PASSWORD = "platform-unittest-fixture"
OPS_CARDS = {
    "table_count", "total_rows", "active_connections", "max_connections",
    "recent_events_24h", "risk_signals_count", "auth_denies_24h", "avg_latency_ms",
}
PAGE_IDS = {
    "pageBi", "pageHis", "pageCdr", "pageMdm", "pageOps", "pageTraceops",
    "biExplorePane", "biSignalsBar", "chartOpsPulse", "chartTraceopsTimeline", "aiDrawer",
}


class PlatformMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = Counter()
        self.scripts = []
        self.inline_script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids[attrs["id"]] += 1
        if tag == "script" and "src" not in attrs:
            self.inline_script = True
            self.scripts.append("")

    def handle_data(self, data):
        if self.inline_script:
            self.scripts[-1] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.inline_script = False


class PlatformHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.addClassCleanup(cls.httpd.server_close)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.stop_http)

    @classmethod
    def stop_http(cls):
        cls.httpd.shutdown()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.enterContext(patch.dict(auth.SESSIONS, {}, clear=True))
        accounts = {name: {**user, "password": PASSWORD} for name, user in auth.USERS.items()}
        self.enterContext(patch.dict(auth.USERS, accounts, clear=True))
        self.read = Mock(side_effect=self.fixture_query)
        self.write = Mock(side_effect=AssertionError("Contract tests forbid database writes"))
        for module in (db, bi_service, ops_service):
            self.enterContext(patch.object(module, "query_pg_json", self.read))
        self.enterContext(patch.object(db, "exec_pg", self.write))
        assistant = sys.modules.get("assistant_service")
        if assistant and hasattr(assistant, "query_pg_json"):
            self.enterContext(patch.object(assistant, "query_pg_json", self.read))
        self.addCleanup(self.write.assert_not_called)

    @staticmethod
    def fixture_query(sql):
        if "AS max_connections" in sql:
            return {
                "db": {"table_count": 18, "total_rows": 99, "active_connections": 2,
                       "total_connections": 4, "max_connections": 100, "db_size_pretty": "8 MB"},
                "qc_total": 4, "qc_passed": 4,
                "signals_db": {"pending_labs": 2},
                "event_count": 1,
                "events": [{"event_type": "LAB_ORDER", "dept_code": "D01", "is_alert": 1}],
            }
        if "json_agg" in sql and "'rows'" in sql:
            return {"rows": [{"label": "心内科", "code": "D01", "value": 7, "secondary": 0}], "total": 7}
        if "'kpi'" in sql:
            guest = "'role', 'guest'" in sql
            counts = {"mz_visits": 7, "exam_visits": 5, "exam_items": 9}
            kpi = counts if guest else {
                **counts, "mz_revenue": 700, "zy_revenue": 100, "mz_insurance": 400,
                "zy_insurance": 40, "exam_fee": 80, "avg_stay_days": 3,
            }
            return {"role": "guest" if guest else "dept" if "= 'D01'" in sql else "admin",
                    "kpi": kpi, "daily": [], "dept_rank": [], "exam_items": [], "depts": []}
        return {}

    def request(self, method, path, payload=None, cookie=None):
        conn = HTTPConnection(*self.httpd.server_address, timeout=5)
        headers = {"Cookie": cookie} if cookie else {}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            text = response.read().decode("utf-8")
            content = json.loads(text) if response.getheader("Content-Type", "").startswith("application/json") else text
            return response.status, content, response.getheader("Set-Cookie")
        finally:
            conn.close()

    def login(self, account):
        status, content, header = self.request("POST", "/api/login", {"username": account, "password": PASSWORD})
        self.assertEqual(status, 200, content)
        return f"session_id={SimpleCookie(header)['session_id'].value}"

    def explore(self, metric, dim, cookie, dept=""):
        params = urlencode({**RANGE, "metric": metric, "dim": dim, "dept": dept})
        return self.request("GET", "/api/bi/explore?" + params, cookie=cookie)

    def test_new_routes_require_authentication(self):
        for method, path in (("GET", "/api/ops/overview"), ("GET", "/api/bi/explore"),
                             ("POST", "/api/assistant/ask"), ("GET", "/api/traceops/overview"),
                             ("POST", "/api/traceops/investigate")):
            with self.subTest(path=path):
                status, body, _ = self.request(method, path, {} if method == "POST" else None)
                self.assertEqual(status, 401, body)
        self.read.assert_not_called()

    def test_ops_cards_and_telemetry_count_real_http_denials(self):
        admin = self.login("admin")
        cardio = self.login("cardio")
        telemetry_updated = threading.Event()

        def track(path, status, latency_ms, role=""):
            record(path, status, latency_ms, role)
            if status in (401, 403):
                telemetry_updated.set()

        record = ops_service.record_request
        with patch.object(ops_service, "record_request", track), patch.object(server, "record_request", track, create=True):
            status, first, _ = self.request("GET", "/api/ops/overview", cookie=admin)
            self.assertEqual(status, 200, first)
            for method, path, code, cookie in (
                ("GET", "/api/ops/overview", 401, None),
                ("POST", "/api/his/patients", 403, cardio),
            ):
                telemetry_updated.clear()
                status, body, _ = self.request(method, path, {} if method == "POST" else None, cookie)
                self.assertEqual(status, code, body)
                self.assertTrue(telemetry_updated.wait(timeout=2), "Handler did not record HTTP denial")
            status, latest, _ = self.request("GET", "/api/ops/overview", cookie=admin)
        self.assertEqual(status, 200, latest)
        self.assertEqual(latest["role"], "admin")
        self.assertIs(latest["db_ready"], True)
        self.assertTrue(latest["server_time"])
        self.assertTrue(OPS_CARDS <= latest["cards"].keys())
        self.assertTrue({"resources", "recent_his_events", "signals"} <= latest.keys())
        self.assertEqual(len(latest["pulse_24h"]), 24)
        self.assertEqual(latest["cards"]["auth_denies_24h"] - first["cards"]["auth_denies_24h"], 2)
        self.assertEqual(latest["cards"]["auth_denies_24h"], sum(row["auth_denies"] for row in latest["pulse_24h"]))

    def test_ops_reports_database_failure_as_http_500(self):
        admin = self.login("admin")
        self.read.side_effect = RuntimeError("Synthetic database connection failure")
        status, body, _ = self.request("GET", "/api/ops/overview", cookie=admin)
        self.assertEqual(status, 500, body)
        self.assertEqual(body, {"error": "Synthetic database connection failure"})

    def test_explore_uses_role_allowlists_and_rejects_unknown_selectors(self):
        guest = self.login("guest")
        admin = self.login("admin")
        self.read.reset_mock()
        for metric, dim, cookie in (("mz_revenue", "day", guest), ("total_insurance", "week", guest),
                                    ("unknown_metric", "day", admin), ("mz_visits", "unknown_dim", admin)):
            with self.subTest(metric=metric, dim=dim):
                status, body, _ = self.explore(metric, dim, cookie)
                self.assertEqual(status, 400, body)
        self.read.assert_not_called()
        for metric, dim, cookie, currency in (
            ("mz_visits", "day", guest, False), ("exam_items", "week", guest, False),
            ("exam_visits", "exam", guest, False), ("total_revenue", "dept", admin, True),
        ):
            with self.subTest(metric=metric, dim=dim):
                status, body, _ = self.explore(metric, dim, cookie)
                self.assertEqual(status, 200, body)
                self.assertEqual((body["metric"], body["dim"], body["is_currency"]), (metric, dim, currency))
                self.assertTrue({"metric_label", "dim_label", "rows", "total"} <= body.keys())
                self.assertTrue({"label", "code", "value", "secondary"} <= body["rows"][0].keys())

    def test_explore_department_account_uses_session_scope(self):
        cardio = self.login("cardio")
        self.read.reset_mock()
        status, body, _ = self.explore("mz_revenue", "dept", cardio, dept="D02")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["role"], "dept")
        self.assertEqual({row["code"] for row in body["rows"]}, {"D01"})
        sql = "\n".join(call.args[0] for call in self.read.call_args_list)
        self.assertIn("'D01'", sql)
        self.assertNotIn("'D02'", sql)

    def test_assistant_returns_scoped_read_only_evidence(self):
        for account, role in (("admin", "admin"), ("cardio", "dept"), ("guest", "guest")):
            with self.subTest(account=account):
                cookie = self.login(account)
                self.read.reset_mock()
                status, body, _ = self.request("POST", "/api/assistant/ask", {
                    "question": "分析门诊服务量波动",
                    "context": {**RANGE, "dept": "D02"},
                }, cookie)
                self.assertEqual(status, 200, body)
                self.assertIs(body["ok"], True)
                self.assertEqual(body["role"], role)
                self.assertTrue(all(body.get(k) for k in ("scope_notice", "intent", "summary", "evidence")))
                self.assertIsInstance(body["actions"], list)
                for row in body["evidence"]:
                    self.assertTrue({"label", "value", "note"} <= row.keys())
                sql = "\n".join(call.args[0] for call in self.read.call_args_list)
                self.assertTrue(sql, "The response should be based on a database read")
                if role == "dept":
                    self.assertIn("'D01'", sql)
                    self.assertNotIn("'D02'", sql)
                if role == "guest":
                    self.assertNotRegex(sql, r"(?i)\b(sum\(zfy\)|sum\(ybje\))")
                    self.assertNotRegex(json.dumps(body, ensure_ascii=False), r"[¥￥]|PTEST\d+")

    def test_homepage_exposes_platform_widgets(self):
        status, html, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        markup = PlatformMarkup()
        markup.feed(html)
        for element_id in sorted(PAGE_IDS):
            with self.subTest(element_id=element_id):
                self.assertEqual(markup.ids[element_id], 1)

    @unittest.skipUnless(shutil.which("node"), "Node is optional for inline JavaScript syntax validation")
    def test_inline_javascript_parses(self):
        markup = PlatformMarkup()
        markup.feed((ROOT / "web" / "index.html").read_text(encoding="utf-8"))
        self.assertTrue(any(script.strip() for script in markup.scripts))
        for i, script in enumerate(markup.scripts):
            with self.subTest(script=i):
                result = subprocess.run(["node", "--check", "-"], input=script,
                                        encoding="utf-8", capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
