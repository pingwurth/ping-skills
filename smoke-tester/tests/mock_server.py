"""进程内真实 HTTP 模拟后端（零外部依赖），用于 smoke-tester 端到端实测。"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading


class MockAppState:
    def __init__(self, require_captcha: bool = False) -> None:
        self.require_captcha = require_captcha
        self.roles: dict[int, dict] = {}
        self.next_id = 100
        self.delete_log: list[int] = []
        self.flaky_delete_calls = 0
        self.tokens = {
            "tok_admin_secret_999": "admin",
            "tok_user_secret_888": "user",
        }


def start_mock_server(require_captcha: bool = False) -> tuple[ThreadingHTTPServer, MockAppState, str]:
    app = MockAppState(require_captcha=require_captcha)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _send_json(self, status: int, payload: dict) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth_role(self) -> str | None:
            hdr = self.headers.get("Authorization", "")
            if hdr.startswith("Bearer "):
                return app.tokens.get(hdr[7:])
            return None

        def do_POST(self):
            if self.path == "/api/auth/multi-cookie-login":
                _ = self._read_json()
                raw = json.dumps({"code": 0, "msg": "ok"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Set-Cookie", "JSESSIONID=abc123; Path=/")
                self.send_header("Set-Cookie", "XSRF-TOKEN=xyz789; Path=/")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if self.path == "/api/auth/redirect-login":
                _ = self._read_json()
                self.send_response(302)
                self.send_header("Set-Cookie", "REDIR_SID=r555; Path=/")
                self.send_header("Location", "/api/home")
                self.end_headers()
                return

            if self.path == "/api/auth/login":
                body = self._read_json()
                if app.require_captcha:
                    self._send_json(200, {"code": 4001, "msg": "图形验证码不能为空(captcha required)"})
                    return
                if body.get("username") == "smoke_admin" and body.get("password") == "AdminPwd!123":
                    self._send_json(200, {"code": 0, "data": {"accessToken": "tok_admin_secret_999"}})
                    return
                if body.get("username") == "smoke_user" and body.get("password") == "UserPwd!123":
                    self._send_json(200, {"code": 0, "data": {"accessToken": "tok_user_secret_888"}})
                    return
                self._send_json(401, {"code": 401, "msg": "账号或密码错误"})
                return

            if self.path == "/api/roles":
                role = self._auth_role()
                if not role:
                    self._send_json(401, {"code": 401, "msg": "未登录"})
                    return
                if role != "admin":
                    self._send_json(403, {"code": 403, "msg": "无权限"})
                    return
                body = self._read_json()
                code_val = body.get("code", "")
                if any(r["code"] == code_val for r in app.roles.values()):
                    self._send_json(200, {"code": 1002, "msg": "角色编码已存在"})
                    return
                rid = app.next_id
                app.next_id += 1
                rec = {"id": rid, "name": body.get("name", ""), "code": code_val}
                app.roles[rid] = rec
                self._send_json(200, {"code": 0, "data": rec})
                return

            self._send_json(404, {"code": 404, "msg": "not found"})

        def do_GET(self):
            if self.path == "/api/bad-status-line":
                self.connection.sendall(b"GARBAGE_NOT_HTTP\r\n\r\n")
                self.close_connection = True
                return
            if self.path == "/api/gbk-cn":
                raw = json.dumps({"code": 1001, "msg": "用户名已存在"}, ensure_ascii=False).encode("gbk")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=GBK")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/api/gateway-502":
                self._send_json(502, {"code": 502, "msg": "bad gateway"})
                return
            if self.path == "/api/home":
                self._send_json(200, {"code": 0, "msg": "home"})
                return
            if self.path == "/api/string-code-ok":
                self._send_json(200, {"code": "0", "data": {"id": 101}})
                return
            if self.path == "/api/bare-token-check":
                if self.headers.get("Authorization") == "tok_admin_secret_999":
                    self._send_json(200, {"code": 0, "msg": "bare ok"})
                else:
                    self._send_json(401, {"code": 401, "msg": f"bad auth: {self.headers.get('Authorization')}"})
                return
            if self.path == "/api/cookie-protected":
                ck = self.headers.get("Cookie", "")
                if ("JSESSIONID=abc123" in ck and "XSRF-TOKEN=xyz789" in ck) or "REDIR_SID=r555" in ck:
                    self._send_json(200, {"code": 0, "msg": "cookie ok"})
                else:
                    self._send_json(401, {"code": 401, "msg": f"missing cookies: {ck}"})
                return
            if self.path == "/api/false-green":
                self._send_json(200, {"code": 500, "msg": "异步任务执行失败"})
                return
            if self.path == "/api/open-redirect":
                self.send_response(302)
                self.send_header("Location", "https://prod.example.com/steal")
                self.end_headers()
                return
            if self.path.startswith("/api/roles/"):
                role = self._auth_role()
                if not role:
                    self._send_json(401, {"code": 401, "msg": "未登录"})
                    return
                rid_str = self.path.rsplit("/", 1)[-1]
                if rid_str.isdigit() and int(rid_str) in app.roles:
                    self._send_json(200, {"code": 0, "data": app.roles[int(rid_str)]})
                    return
                self._send_json(404, {"code": 404, "msg": "角色不存在"})
                return
            self._send_json(404, {"code": 404, "msg": "not found"})

        def do_DELETE(self):
            if self.path.startswith("/api/flaky-delete/"):
                app.flaky_delete_calls += 1
                if app.flaky_delete_calls == 1:
                    self._send_json(502, {"code": 502, "msg": "bad gateway"})
                    return
                rid_str = self.path.rsplit("/", 1)[-1]
                if rid_str.isdigit():
                    app.roles.pop(int(rid_str), None)
                    app.delete_log.append(int(rid_str))
                self._send_json(200, {"code": 0, "msg": "deleted on retry"})
                return
            if self.path.startswith("/api/roles/"):
                role = self._auth_role()
                if role != "admin":
                    self._send_json(403, {"code": 403, "msg": "无权限"})
                    return
                rid_str = self.path.rsplit("/", 1)[-1]
                if rid_str.isdigit() and int(rid_str) in app.roles:
                    rid = int(rid_str)
                    del app.roles[rid]
                    app.delete_log.append(rid)
                    self._send_json(200, {"code": 0, "msg": "deleted"})
                    return
                self._send_json(200, {"code": 404, "msg": "目标不存在"})
                return
            self._send_json(404, {"code": 404, "msg": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, app, f"http://127.0.0.1:{port}"
