"""Session authentication and RBAC user directory (backend-enforced)."""
from http.cookies import SimpleCookie
import secrets

USERS = {
    "admin": {
        "password": "admin123",
        "role": "admin",
        "display_name": "全院院长 (全知全能)",
        "dept_code": None,
        "dept_name": "全院科室",
    },
    "cardio": {
        "password": "123456",
        "role": "dept",
        "display_name": "心内科主任 (仅限心内科)",
        "dept_code": "D01",
        "dept_name": "心内科",
    },
    "guest": {
        "password": "123456",
        "role": "guest",
        "display_name": "公开访客 (仅限公开指标)",
        "dept_code": None,
        "dept_name": "全院公开视角",
    },
}

SESSIONS = {}


def authenticate(username: str, password: str):
    u = USERS.get(username)
    if not u or u["password"] != password:
        return None, None
    sid = secrets.token_hex(24)
    session = {
        "username": username,
        "role": u["role"],
        "display_name": u["display_name"],
        "dept_code": u["dept_code"],
        "dept_name": u["dept_name"],
    }
    SESSIONS[sid] = session
    return sid, session


def get_session_user(cookie_header: str):
    c = SimpleCookie()
    c.load(cookie_header or "")
    sid = c["session_id"].value if "session_id" in c else None
    return SESSIONS.get(sid) if sid else None


def clear_session(cookie_header: str):
    c = SimpleCookie()
    c.load(cookie_header or "")
    if "session_id" in c:
        SESSIONS.pop(c["session_id"].value, None)
