#!/usr/bin/env python3
"""
Integrated Mini Hospital Operations, HIS, CDR & MDM Platform Backend
(Backend-Enforced RBAC, Pure Python Standard Library)

Roles:
  - admin  (admin / admin123):  Full hospital BI + CDR + MDM + HIS read/write
  - cardio (cardio / 123456):   Locked to D01 (心内科) across BI/CDR/MDM/HIS (read-only)
  - guest  (guest / 123456):    Public non-financial BI + masked views (read-only)
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import time
from urllib.parse import parse_qs, urlparse

WEB_DIR = os.path.dirname(os.path.abspath(__file__))
if WEB_DIR not in sys.path:
    sys.path.insert(0, WEB_DIR)

from assistant_service import ask_assistant
from auth import authenticate, clear_session, get_session_user
from bi_service import build_bi_explore, build_export_csv, build_overview, default_end_date
from cdr_service import build_cdr_assets, build_cdr_patients
from his_clinical_ext import (
    create_ward_order,
    execute_ward_order,
    record_skin_test,
    record_vital_signs,
    return_dispensed_drug,
    transfer_bed_or_dept,
)
from his_service import (
    admission_charge_or_deposit,
    admit_patient,
    build_his_dashboard,
    create_lab_order,
    create_patient,
    create_prescription,
    create_registration,
    delete_empty_patient,
    discharge_patient,
    dispense_prescription,
    pay_outpatient_invoice,
    refund_outpatient_invoice,
    report_lab_order,
    save_consultation,
    transfer_drug_stock,
)
from mdm_service import (
    build_mdm_data,
    create_employee,
    create_mapping,
    toggle_employee,
    toggle_mapping,
)
from ops_service import build_ops_overview, record_request
from traceops_service import build_traceops_overview, investigate_traceops_case

ADMIN_POST_ROUTES = {
    "/api/mdm/employees": create_employee,
    "/api/mdm/employees/toggle": toggle_employee,
    "/api/mdm/mappings": create_mapping,
    "/api/mdm/mappings/toggle": toggle_mapping,
    "/api/his/patients": create_patient,
    "/api/his/patients/delete": delete_empty_patient,
    "/api/his/registrations": create_registration,
    "/api/his/consult": save_consultation,
    "/api/his/lab_orders": create_lab_order,
    "/api/his/lab_orders/report": report_lab_order,
    "/api/his/prescriptions": create_prescription,
    "/api/his/invoices/pay": pay_outpatient_invoice,
    "/api/his/invoices/refund": refund_outpatient_invoice,
    "/api/his/pharmacy/dispense": dispense_prescription,
    "/api/his/pharmacy/skin_test": record_skin_test,
    "/api/his/pharmacy/return_drug": return_dispensed_drug,
    "/api/his/pharmacy/transfer": transfer_drug_stock,
    "/api/his/admissions": admit_patient,
    "/api/his/admissions/charge": admission_charge_or_deposit,
    "/api/his/admissions/discharge": discharge_patient,
    "/api/his/ward/orders": create_ward_order,
    "/api/his/ward/orders/execute": execute_ward_order,
    "/api/his/ward/vitals": record_vital_signs,
    "/api/his/ward/transfer": transfer_bed_or_dept,
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _current_user(self):
        return get_session_user(self.headers.get("Cookie", ""))

    def _record_api_telemetry(self, status):
        if getattr(self, "_telemetry_recorded", False):
            return
        req_path = getattr(self, "_req_path", "")
        if req_path.startswith("/api/"):
            self._telemetry_recorded = True
            start_ts = getattr(self, "_req_start", None)
            latency_ms = round((time.perf_counter() - start_ts) * 1000.0, 2) if start_ts is not None else 0.0
            role = getattr(self, "_req_role", "")
            try:
                record_request(req_path, status, latency_ms, role)
            except Exception:
                pass

    def send_error(self, code, message=None, explain=None):
        self._record_api_telemetry(code)
        super().send_error(code, message, explain)

    def _send_json(self, data, status=200, extra_headers=None):
        self._record_api_telemetry(status)
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _require_user(self):
        user = self._current_user()
        if not user:
            self._send_json({"error": "请先登录"}, 401)
            return None
        self._req_role = user.get("role", "")
        return user

    def do_GET(self):
        self._req_start = time.perf_counter()
        self._req_role = ""
        self._telemetry_recorded = False
        parsed = urlparse(self.path)
        self._req_path = parsed.path
        if parsed.path in ("/", "/index.html"):
            with open(os.path.join(WEB_DIR, "index.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/me":
            user = self._current_user()
            if not user:
                self._send_json({"authenticated": False}, 401)
                return
            self._send_json({
                "authenticated": True,
                "username": user["username"],
                "role": user["role"],
                "display_name": user["display_name"],
                "dept_code": user["dept_code"],
                "dept_name": user["dept_name"],
            })
        elif parsed.path == "/api/overview":
            user = self._require_user()
            if not user:
                return
            qs = parse_qs(parsed.query)
            start_date = qs.get("start", ["2026-11-10"])[0]
            end_date = qs.get("end", [default_end_date()])[0]
            dept = qs.get("dept", [""])[0]
            try:
                self._send_json(build_overview(start_date, end_date, dept, user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/bi/explore":
            user = self._require_user()
            if not user:
                return
            qs = parse_qs(parsed.query)
            metric = qs.get("metric", ["mz_visits"])[0]
            dim = qs.get("dim", ["day"])[0]
            start_date = qs.get("start", ["2026-11-15"])[0]
            end_date = qs.get("end", [default_end_date()])[0]
            dept = qs.get("dept", [""])[0]
            try:
                self._send_json(build_bi_explore(metric, dim, start_date, end_date, dept, user))
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/ops/overview":
            user = self._require_user()
            if not user:
                return
            try:
                self._send_json(build_ops_overview(user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/traceops/overview":
            user = self._require_user()
            if not user:
                return
            qs = parse_qs(parsed.query)
            start_date = qs.get("start", [""])[0]
            end_date = qs.get("end", [""])[0]
            dept = qs.get("dept", [""])[0]
            signal = qs.get("signal", [""])[0]
            try:
                self._send_json(build_traceops_overview(user, start_date, end_date, dept, signal))
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/cdr/assets":
            user = self._require_user()
            if not user:
                return
            try:
                self._send_json(build_cdr_assets(user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/cdr/patients":
            user = self._require_user()
            if not user:
                return
            qs = parse_qs(parsed.query)
            q = qs.get("q", [""])[0]
            hzbh = qs.get("hzbh", [""])[0]
            try:
                self._send_json(build_cdr_patients(q, hzbh, user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/mdm/data":
            user = self._require_user()
            if not user:
                return
            qs = parse_qs(parsed.query)
            q = qs.get("q", [""])[0]
            try:
                self._send_json(build_mdm_data(q, user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/his/dashboard":
            user = self._require_user()
            if not user:
                return
            try:
                self._send_json(build_his_dashboard(user))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif parsed.path == "/api/export":
            user = self._require_user()
            if not user:
                return
            qs = parse_qs(parsed.query)
            export_type = qs.get("type", [""])[0]
            try:
                filename, content = build_export_csv(export_type, qs, user, build_cdr_patients, build_mdm_data)
                if not filename:
                    self._send_json({"error": "不支持的导出类型"}, 400)
                    return
                self._record_api_telemetry(200)
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        else:
            self.send_error(404)

    def do_POST(self):
        self._req_start = time.perf_counter()
        self._req_role = ""
        self._telemetry_recorded = False
        parsed = urlparse(self.path)
        self._req_path = parsed.path
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}

        if parsed.path == "/api/login":
            username = str(payload.get("username", "")).strip()
            password = str(payload.get("password", ""))
            sid, session = authenticate(username, password)
            if not sid:
                self._send_json({"error": "账号或密码错误"}, 401)
                return
            self._req_role = session.get("role", "")
            self._send_json(
                {"ok": True, "user": session},
                200,
                [("Set-Cookie", f"session_id={sid}; Path=/; HttpOnly; SameSite=Lax")],
            )
            return

        if parsed.path == "/api/logout":
            clear_session(self.headers.get("Cookie", ""))
            self._send_json(
                {"ok": True},
                200,
                [("Set-Cookie", "session_id=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")],
            )
            return

        if parsed.path == "/api/assistant/ask":
            user = self._require_user()
            if not user:
                return
            question = str(payload.get("question", "")).strip()
            context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
            try:
                self._send_json(ask_assistant(question, context, user))
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
            return

        if parsed.path == "/api/traceops/investigate":
            user = self._require_user()
            if not user:
                return
            try:
                self._send_json(investigate_traceops_case(payload, user))
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
            return

        handler_fn = ADMIN_POST_ROUTES.get(parsed.path)
        if not handler_fn:
            self.send_error(404)
            return

        user = self._require_user()
        if not user:
            return
        if user["role"] != "admin":
            self._send_json({"error": "权限不足：仅全院管理员可执行写操作"}, 403)
            return

        try:
            self._send_json(handler_fn(payload, user))
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
        except Exception as e:
            self._send_json({"error": str(e)}, 400)


BIND_HOST = "127.0.0.1"


if __name__ == "__main__":
    port = int(os.environ.get("BIND_PORT", "8000"))
    srv = ThreadingHTTPServer((BIND_HOST, port), Handler)
    print(f"Integrated Hospital Ops + HIS + CDR + MDM Platform listening on http://{BIND_HOST}:{port}", flush=True)
    srv.serve_forever()
