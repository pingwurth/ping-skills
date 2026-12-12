"""纯标准库 HTTP 冒烟执行器：安全重定向、自动登录、业务码防假绿、变量串联、LIFO 清理。"""
from __future__ import annotations

import codecs
import http.client
from http.cookiejar import CookieJar
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

from .common import (
    SmError,
    atomic_write_text,
    extract_dotted,
    now_iso,
    redact_value,
    render_template,
    values_equal_loose,
)
from .ledger import collect_secrets, evidence_dir, format_artifact_path
from .parser import HTTP_ENTRY_RE
from .safety import check_url_allowed

CAPTCHA_HINT_RE_WORDS = ("验证码", "captcha", "verifycode", "verify_code", "图形验证")


class _SafeRedirectHandler(HTTPRedirectHandler):
    """每次 3xx 重定向前强制校验目标主机位于 allow_hosts 白名单内。"""

    def __init__(self, allow_hosts: list[str]) -> None:
        super().__init__()
        self._allow_hosts = allow_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = urljoin(req.full_url, newurl)
        check_url_allowed(abs_url, self._allow_hosts)
        return super().redirect_request(req, fp, code, msg, headers, abs_url)


def _merge_cookies(cj: CookieJar, raw_set_cookies: list[str]) -> list[str]:
    """合并 CookieJar（覆盖 3xx 跳转途中 Set-Cookie）与响应头全部 Set-Cookie，按 cookie 名去重保最新。"""
    cmap: dict[str, str] = {}
    for c in cj:
        if c.name:
            cmap[c.name] = c.value or ""
    for sc in raw_set_cookies:
        pair = sc.split(";", 1)[0].strip()
        if "=" in pair:
            k, v = pair.split("=", 1)
            k = k.strip()
            if k:
                cmap[k] = v.strip()
    return [f"{k}={v}" for k, v in cmap.items()]


def _get_all_set_cookies(headers_obj: Any) -> list[str]:
    if headers_obj is None:
        return []
    if hasattr(headers_obj, "get_all"):
        return list(headers_obj.get_all("Set-Cookie") or [])
    return [v for k, v in headers_obj.items() if k.lower() == "set-cookie"]


def _decode_body(raw: bytes, headers_obj: Any) -> str:
    """按响应 Content-Type charset 解码（支持 GBK/GB18030 等），无效或缺失时回退 utf-8。"""
    charset = None
    if headers_obj is not None and hasattr(headers_obj, "get_content_charset"):
        charset = headers_obj.get_content_charset()
    if charset:
        try:
            codecs.lookup(charset)
        except LookupError:
            charset = None
    return raw.decode(charset or "utf-8", errors="replace")


def send_http(
    method: str,
    url: str,
    allow_hosts: list[str],
    headers: dict[str, str] | None = None,
    body: Any = None,
    timeout: int = 30,
) -> dict:
    """发送 HTTP 请求并返回统一结构；不因 4xx/5xx 抛异常，保留完整响应与多条/3xx 途中 Set-Cookie。"""
    check_url_allowed(url, allow_hosts)
    req_headers = dict(headers or {})
    data_bytes: bytes | None = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
        elif isinstance(body, str):
            data_bytes = body.encode("utf-8")
        else:
            data_bytes = str(body).encode("utf-8")

    req = Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    cj = CookieJar()
    opener = build_opener(_SafeRedirectHandler(allow_hosts), HTTPCookieProcessor(cj))
    t0 = time.monotonic()
    raw_set_cookies: list[str] = []
    hdr_msg: Any = None
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
            hdr_msg = resp.headers
            resp_headers = dict(resp.headers.items())
            raw_set_cookies = _get_all_set_cookies(resp.headers)
    except HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        status = e.code
        hdr_msg = e.headers
        resp_headers = dict(e.headers.items()) if e.headers else {}
        raw_set_cookies = _get_all_set_cookies(e.headers)
    except SmError:
        raise
    except (URLError, TimeoutError, OSError, http.client.HTTPException) as e:
        return {
            "ok": False,
            "network_error": str(e),
            "status": None,
            "headers": {},
            "set_cookies": [],
            "cookies": [],
            "text": "",
            "json": None,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }

    text = _decode_body(raw, hdr_msg)
    parsed_json = None
    try:
        parsed_json = json.loads(text) if text.strip() else None
    except ValueError:
        parsed_json = None
    cookies = _merge_cookies(cj, raw_set_cookies)
    return {
        "ok": True,
        "network_error": None,
        "status": status,
        "headers": resp_headers,
        "set_cookies": raw_set_cookies,
        "cookies": cookies,
        "text": text,
        "json": parsed_json,
        "duration_ms": int((time.monotonic() - t0) * 1000),
    }


def _resolve_account_password(role: str, acc: dict) -> str:
    env_var = acc.get("password_env")
    if env_var:
        val = os.environ.get(str(env_var))
        if val:
            return val
        raise SmError(
            f"角色 `{role}` 需要的环境变量 `{env_var}` 未设置或为空",
            f"设置 `export {env_var}=<测试账号密码>` 后重跑 `sm.py auth`",
        )
    pwd = acc.get("password")
    if pwd:
        return str(pwd)
    raise SmError(f"角色 `{role}` 在 env.json 中未配置 `password_env` 或 `password`", "补齐测试账号配置后重试")


def login_role(role: str, env_cfg: dict) -> tuple[bool, dict, str]:
    """执行单角色自动登录，返回 (成功, session对象, 诊断消息)。"""
    accounts = env_cfg.get("accounts") or {}
    if role not in accounts:
        return False, {}, f"env.json 的 accounts 中未配置角色 `{role}`"
    acc = accounts[role]
    if not isinstance(acc, dict):
        return False, {}, f"角色 `{role}` 的配置必须是对象"

    # 支持直接给静态测试 token（token_env 或 token）
    login_cfg = env_cfg.get("login") or {}
    header_name = str(login_cfg.get("header_name") or "Authorization")
    raw_prefix = login_cfg.get("header_prefix", "Bearer ")
    header_prefix = "" if raw_prefix is None else str(raw_prefix)
    static_tok_env = acc.get("token_env")
    if static_tok_env:
        static_tok = os.environ.get(str(static_tok_env))
        if not static_tok:
            return False, {}, f"角色 `{role}` 配置了 token_env `{static_tok_env}` 但环境变量未设置或为空"
    else:
        static_tok = acc.get("token")
    if static_tok:
        return (
            True,
            {
                "role": role,
                "mode": "static_token",
                "header_name": header_name,
                "header_value": f"{header_prefix}{static_tok}",
                "token": str(static_tok),
                "browser_token_storage": login_cfg.get("browser_token_storage"),
                "authed_at": now_iso(),
            },
            "使用预设测试 token",
        )

    username = acc.get("username")
    if not username:
        return False, {}, f"角色 `{role}` 缺少 username 或 token"
    try:
        password = _resolve_account_password(role, acc)
    except SmError as e:
        return False, {}, e.message

    endpoint = str(login_cfg.get("endpoint") or "").strip()
    m = HTTP_ENTRY_RE.match(endpoint)
    if not m:
        return False, {}, f"env.json 的 login.endpoint 非法 `{endpoint}`（须为 `POST /path`）"
    method, path = m.group(1), m.group(2)
    url = env_cfg["api_base_url"] + path

    body_tpl = login_cfg.get("body_template") or {"username": "{{username}}", "password": "{{password}}"}
    extra_vars = {"username": str(username), "password": password}
    for k, v in acc.items():
        if k not in ("password", "password_env", "token", "token_env") and isinstance(v, (str, int, float, bool)):
            extra_vars[k] = str(v)
    body, missing = render_template(body_tpl, extra_vars)
    if missing:
        return False, {}, f"登录请求模板缺少变量：{', '.join(missing)}"

    timeout = int((env_cfg.get("limits") or {}).get("case_timeout_sec", 60))
    resp = send_http(method, url, env_cfg["allow_hosts"], headers=login_cfg.get("headers"), body=body, timeout=timeout)
    if not resp["ok"]:
        return False, {}, f"登录接口不可达（{url}）：{resp['network_error']}"

    low_text = resp["text"].lower()
    if any(w in low_text for w in CAPTCHA_HINT_RE_WORDS) and (
        resp["status"] >= 400 or _business_failed(resp["json"], env_cfg.get("business_ok"))
    ):
        return False, {}, f"登录被验证码拦截（ENV_BLOCKED），测试环境需关闭验证码或改用测试 token：{resp['text'][:160]}"

    if not (200 <= int(resp["status"]) < 300):
        return False, {}, f"登录返回 HTTP {resp['status']}：{resp['text'][:200]}"
    if _business_failed(resp["json"], env_cfg.get("business_ok")):
        return False, {}, f"登录返回业务错误码（HTTP {resp['status']}）：{resp['text'][:200]}"

    token_path = str(login_cfg.get("token_path") or "").strip()
    if token_path:
        found, tok = extract_dotted(resp["json"], token_path)
        if not found or not tok:
            return False, {}, f"登录响应中未找到 token_path `{token_path}`"
        return (
            True,
            {
                "role": role,
                "mode": "api_token",
                "header_name": header_name,
                "header_value": f"{header_prefix}{tok}",
                "token": str(tok),
                "browser_token_storage": login_cfg.get("browser_token_storage"),
                "authed_at": now_iso(),
            },
            f"接口自动登录成功（{resp['duration_ms']}ms）",
        )

    cookie = "; ".join(resp.get("cookies") or [])
    if cookie:
        return (
            True,
            {
                "role": role,
                "mode": "cookie",
                "header_name": "Cookie",
                "header_value": cookie,
                "cookie": cookie,
                "browser_token_storage": login_cfg.get("browser_token_storage"),
                "authed_at": now_iso(),
            },
            f"Cookie 自动登录成功（{len(resp.get('cookies') or [])} 条，{resp['duration_ms']}ms）",
        )
    return False, {}, "登录成功但既未配置 token_path 也未收到 Set-Cookie"


def _business_failed(resp_json: Any, business_ok: dict | bool | None) -> bool:
    if not business_ok or not isinstance(business_ok, dict) or not isinstance(resp_json, dict):
        return False
    found, val = extract_dotted(resp_json, str(business_ok["field"]))
    return found and not values_equal_loose(val, business_ok["equals"])


def _build_url(api_base: str, path: str, query: dict | None) -> str:
    url = api_base.rstrip("/") + path
    if query:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urlencode({k: str(v) for k, v in query.items()})}"
    return url


def _auth_headers_for_role(role: str, sessions: dict) -> tuple[bool, dict[str, str], str]:
    if role.lower() in ("anonymous", "无", "guest", "none", "-"):
        return True, {}, ""
    sess = sessions.get(role)
    if not sess:
        return False, {}, f"角色 `{role}` 尚未完成登录（请先跑 `sm.py auth`）"
    return True, {sess["header_name"]: sess["header_value"]}, ""


def _validate_kv_dict(val: Any, field_name: str) -> str | None:
    if val is None:
        return None
    if not isinstance(val, dict):
        return f"smoke-http.{field_name} 必须是键值对象（当前：{type(val).__name__}）"
    for k, v in val.items():
        if not isinstance(k, str) or isinstance(v, (dict, list)):
            return f"smoke-http.{field_name} 的键须为字符串且值须为标量（键 `{k}` 非法）"
    return None


def execute_http_case(
    case: dict,
    state: dict,
    env_cfg: dict,
    sessions: dict,
    repo: Path,
) -> dict:
    """确定性执行一条 HTTP 冒烟用例，更新提取变量、清理队列并写入脱敏证据文件。"""
    tc_id = case["tc_id"]
    spec = case.get("http_spec") or {}
    if not isinstance(spec, dict):
        return _finish_case(case, "INFRA_ERROR", "smoke-http 必须是 JSON 对象", None, state, env_cfg, sessions, repo)
    for fname in ("query", "headers"):
        err = _validate_kv_dict(spec.get(fname), fname)
        if err:
            return _finish_case(case, "INFRA_ERROR", err, None, state, env_cfg, sessions, repo)
    m = HTTP_ENTRY_RE.match(case["entry"])
    if not m:
        return _finish_case(case, "INFRA_ERROR", f"HTTP 入口格式非法：{case['entry']}", None, state, env_cfg, sessions, repo)
    method, raw_path = m.group(1), m.group(2)

    ok_auth, auth_hdrs, auth_err = _auth_headers_for_role(case["role"], sessions)
    if not ok_auth:
        return _finish_case(case, "BLOCKED", auth_err, None, state, env_cfg, sessions, repo)

    vars_map = state["vars"]
    path, miss_p = render_template(raw_path, vars_map)
    query, miss_q = render_template(spec.get("query") or {}, vars_map)
    extra_hdrs, miss_h = render_template(spec.get("headers") or {}, vars_map)
    body, miss_b = render_template(spec.get("body"), vars_map)
    all_miss = list(dict.fromkeys(miss_p + miss_q + miss_h + miss_b))
    if all_miss:
        return _finish_case(
            case,
            "BLOCKED",
            f"缺少上游变量：{', '.join(all_miss)}",
            None,
            state,
            env_cfg,
            sessions,
            repo,
        )

    headers = {**auth_hdrs, **{str(k): str(v) for k, v in extra_hdrs.items()}}
    url = _build_url(env_cfg["api_base_url"], path, query or None)
    timeout = int(state["limits"]["case_timeout_sec"])

    try:
        resp = send_http(method, url, state["allow_hosts"], headers=headers, body=body, timeout=timeout)
    except SmError as e:
        return _finish_case(case, "BLOCKED", e.message, {"url": url, "method": method}, state, env_cfg, sessions, repo)

    if not resp["ok"]:
        return _finish_case(
            case,
            "BLOCKED",
            f"目标接口不可达或超时：{resp['network_error']}",
            {"url": url, "method": method, "error": resp["network_error"]},
            state,
            env_cfg,
            sessions,
            repo,
        )

    # 先尝试提取变量并登记清理（即使后续某个非致命断言失败，已创建的脏数据也要能清理！）
    extracted: dict[str, Any] = {}
    if isinstance(spec.get("extract"), dict) and resp["json"] is not None:
        for var_name, dotted in spec["extract"].items():
            found, val = extract_dotted(resp["json"], str(dotted))
            if found and val is not None:
                extracted[var_name] = val
                state["vars"][var_name] = val
                state["vars"][f"{tc_id}.{var_name}"] = val

    cleanup_cfg = spec.get("cleanup") or case.get("cleanup_spec")
    if (
        isinstance(cleanup_cfg, dict)
        and 200 <= int(resp["status"]) < 300
        and not _business_failed(resp["json"], env_cfg.get("business_ok"))
    ):
        _enqueue_cleanup(tc_id, case["role"], cleanup_cfg, state)

    # 执行断言
    raw_expect = spec.get("expect")
    if raw_expect is not None and not isinstance(raw_expect, dict):
        return _finish_case(case, "INFRA_ERROR", "smoke-http.expect 必须是 JSON 对象", None, state, env_cfg, sessions, repo)
    expect = raw_expect or {}

    # 网关 502/503/504（且用例未显式期待该状态码）按 verdict-rules.md 归为环境阻塞 BLOCKED
    exp_status = expect.get("http_status")
    explicit_statuses: set[int] = set()
    if isinstance(exp_status, int) and not isinstance(exp_status, bool):
        explicit_statuses.add(exp_status)
    elif isinstance(exp_status, list):
        explicit_statuses.update(int(x) for x in exp_status if isinstance(x, int) and not isinstance(x, bool))

    ev_payload = {
        "tc_id": tc_id,
        "exec_mode": "HTTP",
        "at": now_iso(),
        "request": {"method": method, "url": url, "headers": headers, "body": body},
        "response": {
            "http_status": resp["status"],
            "duration_ms": resp["duration_ms"],
            "headers": resp["headers"],
            "body_json": resp["json"],
            "body_text": resp["text"][:4000],
        },
        "extracted": extracted,
        "assertion_failures": [],
    }
    case["duration_ms"] = resp["duration_ms"]
    case["extracted"] = extracted

    if resp["status"] in (502, 503, 504) and resp["status"] not in explicit_statuses:
        msg = f"环境/网关异常（HTTP {resp['status']}），非业务缺陷"
        ev_payload["assertion_failures"] = [msg]
        return _finish_case(case, "BLOCKED", msg, ev_payload, state, env_cfg, sessions, repo)

    failures, missing_exp_vars = _evaluate_http_expect(resp, expect, env_cfg.get("business_ok"), state["vars"])
    ev_payload["assertion_failures"] = failures
    if missing_exp_vars:
        msg = f"断言缺少上游变量：{', '.join(missing_exp_vars)}"
        ev_payload["assertion_failures"] = [msg] + failures
        return _finish_case(case, "BLOCKED", msg, ev_payload, state, env_cfg, sessions, repo)
    if failures:
        return _finish_case(case, "FAIL", "；".join(failures), ev_payload, state, env_cfg, sessions, repo)
    return _finish_case(case, "PASS", f"HTTP {resp['status']} 断言全过（{resp['duration_ms']}ms）", ev_payload, state, env_cfg, sessions, repo)


def _evaluate_http_expect(
    resp: dict,
    expect: dict,
    business_ok: dict | bool | None,
    vars_map: dict,
) -> tuple[list[str], list[str]]:
    failures: list[str] = []
    missing_vars: list[str] = []
    status = int(resp["status"])
    exp_status = expect.get("http_status")
    expect_is_2xx = True
    if exp_status is None:
        if not (200 <= status < 300):
            failures.append(f"期望 HTTP 2xx，实际 {status}")
    elif isinstance(exp_status, list):
        expect_is_2xx = all(200 <= int(x) < 300 for x in exp_status)
        if status not in [int(x) for x in exp_status]:
            failures.append(f"期望 HTTP {exp_status}，实际 {status}")
    else:
        expect_is_2xx = 200 <= int(exp_status) < 300
        if status != int(exp_status):
            failures.append(f"期望 HTTP {exp_status}，实际 {status}")

    # 业务码断言（防 HTTP 200 + code != 0 假绿，支持数字与数字字符串等价比较）
    b_field = str(business_ok["field"]) if isinstance(business_ok, dict) else "code"
    if "business_code" in expect and expect["business_code"] is not None:
        found, actual = extract_dotted(resp["json"], b_field)
        if not found or not values_equal_loose(actual, expect["business_code"]):
            failures.append(f"期望业务码 {b_field}=={expect['business_code']}，实际 {actual if found else '<缺失>'}")
    elif "business_code_ne" in expect and expect["business_code_ne"] is not None:
        found, actual = extract_dotted(resp["json"], b_field)
        if not found or values_equal_loose(actual, expect["business_code_ne"]):
            failures.append(f"期望业务码 {b_field}!={expect['business_code_ne']}，实际 {actual if found else '<缺失>'}")
    elif expect_is_2xx and isinstance(business_ok, dict) and isinstance(resp["json"], dict):
        found, actual = extract_dotted(resp["json"], b_field)
        if found and not values_equal_loose(actual, business_ok["equals"]):
            failures.append(
                f"拦截假绿：HTTP {status} 但业务码 {b_field}={actual}（期望 {business_ok['equals']}）"
            )

    bc = expect.get("body_contains")
    if bc is not None:
        needles = [bc] if isinstance(bc, str) else list(bc)
        for n in needles:
            rendered_n, miss = render_template(str(n), vars_map)
            for mv in miss:
                if mv not in missing_vars:
                    missing_vars.append(mv)
            if not miss and rendered_n not in resp["text"]:
                failures.append(f"响应正文未包含 `{rendered_n}`")

    je = expect.get("json_equals")
    if je is not None:
        if not isinstance(je, dict):
            failures.append(f"smoke-http.expect.json_equals 必须是对象（当前：{type(je).__name__}）")
        else:
            for dotted, raw_expected in je.items():
                expected_val, miss = render_template(raw_expected, vars_map)
                for mv in miss:
                    if mv not in missing_vars:
                        missing_vars.append(mv)
                if miss:
                    continue
                found, actual = extract_dotted(resp["json"], str(dotted))
                if not found or not values_equal_loose(actual, expected_val):
                    failures.append(f"字段 {dotted} 期望 `{expected_val}`，实际 `{actual if found else '<缺失>'}`")
    return failures, missing_vars


def _enqueue_cleanup(tc_id: str, role: str, cleanup_spec: dict, state: dict) -> bool:
    method = str(cleanup_spec.get("method") or "").upper()
    raw_path = str(cleanup_spec.get("path") or "")
    if not method or not raw_path.startswith("/"):
        return False
    raw_hdrs = cleanup_spec.get("headers")
    hdr_err = _validate_kv_dict(raw_hdrs, "cleanup.headers")
    if hdr_err:
        for existing in state["cleanup_queue"]:
            if existing["tc_id"] == tc_id and existing["method"] == method and existing["path"] == raw_path:
                return False
        state["cleanup_queue"].append(
            {
                "tc_id": tc_id,
                "role": str(cleanup_spec.get("role") or role),
                "method": method,
                "path": raw_path,
                "body": cleanup_spec.get("body"),
                "headers": {},
                "status": "SKIPPED_INVALID_SPEC",
                "detail": hdr_err,
            }
        )
        return False
    path, miss_p = render_template(raw_path, state["vars"])
    body, miss_b = render_template(cleanup_spec.get("body"), state["vars"])
    headers, miss_h = render_template(raw_hdrs or {}, state["vars"])
    target_path = raw_path if (miss_p or miss_b or miss_h) else path
    # 按 (tc_id, method, path) 去重，避免重复入队引发 404 CLEANUP_FAILED
    for existing in state["cleanup_queue"]:
        if existing["tc_id"] == tc_id and existing["method"] == method and existing["path"] == target_path:
            return existing["status"] == "PENDING"
    if miss_p or miss_b or miss_h:
        state["cleanup_queue"].append(
            {
                "tc_id": tc_id,
                "role": str(cleanup_spec.get("role") or role),
                "method": method,
                "path": raw_path,
                "body": cleanup_spec.get("body"),
                "headers": raw_hdrs or {},
                "status": "SKIPPED_MISSING_VAR",
                "detail": f"缺少清理变量：{', '.join(dict.fromkeys(miss_p + miss_b + miss_h))}",
            }
        )
        return False
    state["cleanup_queue"].append(
        {
            "tc_id": tc_id,
            "role": str(cleanup_spec.get("role") or role),
            "method": method,
            "path": path,
            "body": body,
            "headers": headers,
            "status": "PENDING",
            "detail": "",
        }
    )
    return True


def _finish_case(
    case: dict,
    verdict: str,
    reason: str,
    ev_payload: dict | None,
    state: dict,
    env_cfg: dict,
    sessions: dict,
    repo: Path,
) -> dict:
    case["status"] = verdict
    case["verdict_reason"] = reason
    if ev_payload is not None:
        secrets = collect_secrets(env_cfg, sessions)
        safe_ev = redact_value(ev_payload, secrets)
        ev_file = evidence_dir(repo, state["run_id"]) / f"{case['tc_id']}.json"
        atomic_write_text(ev_file, json.dumps(safe_ev, ensure_ascii=False, indent=2) + "\n")
        case["evidence_file"] = format_artifact_path(ev_file, repo)
    return case


def run_cleanup_queue(state: dict, env_cfg: dict, sessions: dict) -> dict:
    """按 LIFO 逆序执行全部待清理接口，记录每条清理结果。"""
    cleaned = 0
    failed = 0
    skipped = 0
    timeout = int(state["limits"]["case_timeout_sec"])
    for item in reversed(state["cleanup_queue"]):
        if item["status"] == "CLEANED":
            cleaned += 1
            continue
        if item["status"] not in ("PENDING", "CLEANUP_FAILED"):
            skipped += 1
            continue
        ok_auth, auth_hdrs, auth_err = _auth_headers_for_role(item["role"], sessions)
        if not ok_auth:
            item["status"] = "CLEANUP_FAILED"
            item["detail"] = auth_err
            failed += 1
            continue
        raw_item_hdrs = item.get("headers")
        if raw_item_hdrs is not None and not isinstance(raw_item_hdrs, dict):
            item["status"] = "CLEANUP_FAILED"
            item["detail"] = f"cleanup.headers 必须是键值对象（当前：{type(raw_item_hdrs).__name__}）"
            failed += 1
            continue
        url = _build_url(env_cfg["api_base_url"], item["path"], None)
        headers = {**auth_hdrs, **{str(k): str(v) for k, v in (raw_item_hdrs or {}).items()}}
        try:
            resp = send_http(item["method"], url, state["allow_hosts"], headers=headers, body=item.get("body"), timeout=timeout)
        except SmError as e:
            item["status"] = "CLEANUP_FAILED"
            item["detail"] = e.message
            failed += 1
            continue
        except Exception as e:
            item["status"] = "CLEANUP_FAILED"
            item["detail"] = f"清理异常：{e}"
            failed += 1
            continue
        if not resp["ok"]:
            item["status"] = "CLEANUP_FAILED"
            item["detail"] = f"网络异常：{resp['network_error']}"
            failed += 1
        elif 200 <= int(resp["status"]) < 300 and not _business_failed(resp["json"], env_cfg.get("business_ok")):
            item["status"] = "CLEANED"
            item["detail"] = f"HTTP {resp['status']}（{resp['duration_ms']}ms）"
            cleaned += 1
        else:
            item["status"] = "CLEANUP_FAILED"
            item["detail"] = f"HTTP {resp['status']}：{resp['text'][:200]}"
            failed += 1
    return {"cleaned": cleaned, "failed": failed, "skipped": skipped, "total": len(state["cleanup_queue"])}
