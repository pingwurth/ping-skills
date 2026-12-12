"""环境安全闸门（防打生产、Host 白名单、重定向拦截）与浏览器驱动探测。"""
from __future__ import annotations

import ipaddress
import re
import shutil
from urllib.parse import urlparse

from .common import SmError, parse_int_strict

PROD_ENV_NAMES = {"prod", "production", "prd", "live", "online", "release-prod"}
NON_PROD_HOST_HINT_RE = re.compile(r"(?:^|[.-])(test|dev|stg|staging|qa|uat|sit|pre|sandbox|local)(?:[.-]|$)", re.I)
PROD_HOST_HINT_RE = re.compile(r"(?:^|[.-])(prod|production|prd|www)(?:[.-]|$)", re.I)


def parse_host(url: str, label: str = "URL") -> tuple[str, str]:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SmError(f"{label} 非法（须为 http(s)://...）：{url}", "修正 env.json 中的 URL 后重试")
    return parsed.scheme, parsed.hostname.lower()


def is_local_or_private_host(host: str) -> bool:
    h = host.lower().strip("[]")
    if h in ("localhost", "127.0.0.1", "::1") or h.endswith(".localhost") or h.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def validate_env_config(
    env: dict,
    allow_non_local: bool = False,
    because: str | None = None,
) -> dict:
    """校验 env.json 的安全边界与必填结构，返回规范化配置。"""
    if not isinstance(env, dict):
        raise SmError("env.json 必须是 JSON 对象", "参考 references/env-template.json 修正")

    env_name = str(env.get("env_name") or "").strip()
    if not env_name:
        raise SmError("env.json 缺少 `env_name`（如 test / dev / staging）", "补充 env_name 后重试")
    if env_name.lower() in PROD_ENV_NAMES:
        raise SmError(
            f"安全拦截：禁止对生产环境 `{env_name}` 执行自动冒烟测试！",
            "切换到测试/预发环境并更换 env.json",
        )

    base_url = str(env.get("base_url") or "").strip().rstrip("/")
    api_base_url = str(env.get("api_base_url") or base_url).strip().rstrip("/")
    _, base_host = parse_host(base_url, "base_url")
    _, api_host = parse_host(api_base_url, "api_base_url")

    raw_allow = env.get("allow_hosts")
    if raw_allow is None:
        allow_hosts = sorted({base_host, api_host})
    else:
        if not isinstance(raw_allow, list) or not raw_allow:
            raise SmError("env.json 的 `allow_hosts` 必须是非空主机名数组", "修正 allow_hosts 后重试")
        allow_hosts = sorted({str(h).strip().lower() for h in raw_allow if str(h).strip()})
    if base_host not in allow_hosts or api_host not in allow_hosts:
        raise SmError(
            f"base_url({base_host}) 或 api_base_url({api_host}) 不在 allow_hosts({allow_hosts}) 内",
            "确保目标域名列入 allow_hosts 后重试",
        )

    non_local = [h for h in allow_hosts if not is_local_or_private_host(h)]
    if non_local:
        prod_like = [h for h in non_local if PROD_HOST_HINT_RE.search(h) and not NON_PROD_HOST_HINT_RE.search(h)]
        if prod_like and not allow_non_local:
            raise SmError(
                f"安全拦截：目标域名疑似生产地址 {prod_like}，默认禁止执行自动冒烟",
                "核实确为测试环境后，由用户明确同意并传 `--allow-non-local --because \"<用户原话>\"`",
            )
        if not allow_non_local:
            raise SmError(
                f"安全确认：allow_hosts 包含非本地/非私网地址 {non_local}",
                "向用户确认不是生产环境后，补 `--allow-non-local --because \"<用户原话>\"` 重跑 init",
            )
        if not (because or "").strip():
            raise SmError("--allow-non-local 必须同时提供 --because（用户确认原话）", "补充 --because 后重试")

    raw_limits = env.get("limits")
    if raw_limits is None:
        limits_in: dict = {}
    elif isinstance(raw_limits, dict):
        limits_in = raw_limits
    else:
        raise SmError(f"env.json 的 `limits` 必须是 JSON 对象（当前：{type(raw_limits).__name__}）", "修正 env.json 的 limits 字段")
    limits = {
        "max_steps_per_ui_case": parse_int_strict(
            limits_in.get("max_steps_per_ui_case", 15), "env.json limits.max_steps_per_ui_case", min_val=1
        ),
        "case_timeout_sec": parse_int_strict(
            limits_in.get("case_timeout_sec", 60), "env.json limits.case_timeout_sec", min_val=5
        ),
        "max_consecutive_infra_errors": parse_int_strict(
            limits_in.get("max_consecutive_infra_errors", 3), "env.json limits.max_consecutive_infra_errors", min_val=1
        ),
    }
    business_ok = env.get("business_ok")
    if business_ok is None:
        business_ok = {"field": "code", "equals": 0}
    elif business_ok is not False and (not isinstance(business_ok, dict) or "field" not in business_ok or "equals" not in business_ok):
        raise SmError("env.json 的 `business_ok` 须为 `{\"field\": \"code\", \"equals\": 0}` 或 `false`", "修正 env.json")

    raw_login = env.get("login")
    if raw_login is None:
        login_cfg: dict = {}
    elif isinstance(raw_login, dict):
        login_cfg = raw_login
        if "endpoint" in login_cfg and login_cfg["endpoint"] is not None and not isinstance(login_cfg["endpoint"], str):
            raise SmError("env.json 的 `login.endpoint` 必须是字符串", "修正 env.json 的 login.endpoint")
        if "headers" in login_cfg and login_cfg["headers"] is not None and not isinstance(login_cfg["headers"], dict):
            raise SmError("env.json 的 `login.headers` 必须是对象", "修正 env.json 的 login.headers")
        if (
            "browser_token_storage" in login_cfg
            and login_cfg["browser_token_storage"] is not None
            and not isinstance(login_cfg["browser_token_storage"], dict)
        ):
            raise SmError("env.json 的 `login.browser_token_storage` 必须是对象", "修正 env.json 的 login.browser_token_storage")
    else:
        raise SmError(f"env.json 的 `login` 必须是 JSON 对象（当前：{type(raw_login).__name__}）", "修正 env.json 的 login 字段")

    raw_accounts = env.get("accounts")
    if raw_accounts is None:
        accounts_cfg: dict = {}
    elif isinstance(raw_accounts, dict):
        for role_k, acc_v in raw_accounts.items():
            if not isinstance(acc_v, dict):
                raise SmError(
                    f"env.json 的 `accounts.{role_k}` 必须是 JSON 对象（当前：{type(acc_v).__name__}）",
                    "修正 env.json 的 accounts 配置",
                )
        accounts_cfg = raw_accounts
    else:
        raise SmError(f"env.json 的 `accounts` 必须是 JSON 对象（当前：{type(raw_accounts).__name__}）", "修正 env.json 的 accounts 字段")

    return {
        "env_name": env_name,
        "base_url": base_url,
        "api_base_url": api_base_url,
        "allow_hosts": allow_hosts,
        "business_ok": business_ok,
        "login": login_cfg,
        "accounts": accounts_cfg,
        "limits": limits,
    }


def check_url_allowed(url: str, allow_hosts: list[str] | set[str]) -> None:
    """每次发包与 3xx 跳转前校验目标 host 落在白名单内。"""
    _, host = parse_host(url, "请求 URL")
    allowed = {h.lower() for h in allow_hosts}
    if host not in allowed:
        raise SmError(
            f"安全拦截：请求目标 `{host}` 不在 allow_hosts 白名单（{sorted(allowed)}）内",
            "检查接口路径、重定向目标或 env.json 的 allow_hosts 配置",
        )


def detect_drivers(preferred: str = "auto") -> dict:
    """探测浏览器与 HTTP 驱动可用性，兼顾 Claude / Qwen / Qoder / OpenCode。"""
    ab_path = shutil.which("agent-browser")
    if preferred not in ("auto", "agent-browser", "playwright-mcp", "none"):
        raise SmError(f"不支持的驱动选项 `{preferred}`", "可选 auto / agent-browser / playwright-mcp / none")
    hint = ""
    if preferred == "agent-browser":
        selected = "agent-browser" if ab_path else None
    elif preferred == "playwright-mcp":
        selected = "playwright-mcp"
    elif preferred == "none":
        selected = None
    else:
        selected = "agent-browser" if ab_path else None
        if selected is None:
            hint = "未检测到 agent-browser CLI；若当前宿主已配置 playwright-mcp，请显式指定 `--driver playwright-mcp`"
    return {
        "http": "stdlib-urllib",
        "agent_browser_path": ab_path,
        "preferred": preferred,
        "selected_browser": selected,
        "hint": hint,
    }
