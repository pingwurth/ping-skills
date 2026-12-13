"""真实本地 HTTP 服务端到端冒烟测试：自动登录、变量串联、防假绿、依赖级联、LIFO 清理、验证码阻塞。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from sm.cli import run_argv
from sm.ledger import evidence_dir, get_active_run, load_state, sessions_path

from mock_server import start_mock_server

HTTP_SUITE_MD = """# 角色接口冒烟 测试案例
格式版本: 1
状态: Confirmed
需规文档: docs/spec/role.md
代码范围: backend/role.py

## 测试范围与输入
- 接口冒烟集

## 需规与代码偏差仲裁
无偏差

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | 角色 CRUD 与权限 | TC-001, TC-002, TC-003, TC-004, TC-005 | 全覆盖 |

## 环境与前置约定
- 角色：`admin`、`user`（环境变量提供密码）

## 测试案例清单

### TC-001: 创建第一条角色
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/role.py:10`
- **依赖**: 无
- **入口**: `POST /api/roles`
- **步骤**:
  1. 创建角色 A

```smoke-http
{
  "body": {"name": "{{SMOKE_PREFIX}}_A", "code": "{{SMOKE_PREFIX}}_a"},
  "expect": {"http_status": 200, "business_code": 0},
  "extract": {"role_a_id": "data.id"},
  "cleanup": {"method": "DELETE", "path": "/api/roles/{{role_a_id}}"}
}
```

- **预期结果**: 返回 code==0 且拿到 id
- **清理**: DELETE /api/roles/{{role_a_id}}

### TC-002: 创建第二条角色并查询第一条（验证变量串联与 LIFO 清理）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/role.py:20`
- **依赖**: TC-001
- **入口**: `POST /api/roles`
- **步骤**:
  1. 创建角色 B

```smoke-http
{
  "body": {"name": "{{SMOKE_PREFIX}}_B", "code": "{{SMOKE_PREFIX}}_b"},
  "expect": {"http_status": 200, "business_code": 0, "json_equals": {"data.code": "{{SMOKE_PREFIX}}_b"}},
  "extract": {"role_b_id": "data.id"},
  "cleanup": {"method": "DELETE", "path": "/api/roles/{{role_b_id}}"}
}
```

- **预期结果**: 返回 code==0
- **清理**: DELETE /api/roles/{{role_b_id}}

### TC-003: 重复编码创建返回非 0 业务码
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/role.py:25`
- **依赖**: TC-001
- **入口**: `POST /api/roles`
- **步骤**:
  1. 用与 TC-001 相同的 code 提交

```smoke-http
{
  "body": {"name": "{{SMOKE_PREFIX}}_dup", "code": "{{SMOKE_PREFIX}}_a"},
  "expect": {"http_status": 200, "business_code_ne": 0, "body_contains": ["已存在"]}
}
```

- **预期结果**: 业务码非 0 且提示已存在
- **清理**: 无写入

### TC-004: 普通用户越权创建应返回 403
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: user
- **来源**: 需规#R01 | 代码:`backend/role.py:12`
- **依赖**: 无
- **入口**: `POST /api/roles`
- **步骤**:
  1. user 调用新增角色

```smoke-http
{
  "body": {"name": "{{SMOKE_PREFIX}}_u", "code": "{{SMOKE_PREFIX}}_u"},
  "expect": {"http_status": 403}
}
```

- **预期结果**: HTTP 403
- **清理**: 无写入

### TC-005: 假绿接口（HTTP 200 + code=500）必须判 FAIL
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/role.py:40`
- **依赖**: 无
- **入口**: `GET /api/false-green`
- **步骤**:
  1. 调用返回 200 但 code=500 的异常接口

```smoke-http
{
  "expect": {"http_status": 200}
}
```

- **预期结果**: 期望业务成功（将被假绿防线拦截判 FAIL）
- **清理**: 无写入

### TC-006: 依赖 TC-005 的下游用例应自动级联 BLOCKED
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/role.py:50`
- **依赖**: TC-005
- **入口**: `GET /api/roles/{{role_a_id}}`
- **步骤**:
  1. 若 TC-005 失败则本用例不应发出请求

```smoke-http
{
  "expect": {"http_status": 200}
}
```

- **预期结果**: 依赖失败时自动 BLOCKED
- **清理**: 无写入

## 复核记录
- 第一轮：核对通过
- 第二轮：实证通过
"""


def _write_env(path: Path, base_url: str) -> None:
    path.write_text(
        json.dumps(
            {
                "env_name": "test",
                "base_url": base_url,
                "api_base_url": base_url,
                "allow_hosts": ["127.0.0.1"],
                "business_ok": {"field": "code", "equals": 0},
                "login": {
                    "endpoint": "POST /api/auth/login",
                    "token_path": "data.accessToken",
                    "header_name": "Authorization",
                    "header_prefix": "Bearer ",
                },
                "accounts": {
                    "admin": {"username": "smoke_admin", "password_env": "TEST_SMOKE_ADMIN_PWD"},
                    "user": {"username": "smoke_user", "password_env": "TEST_SMOKE_USER_PWD"},
                },
            }
        ),
        encoding="utf-8",
    )


def _run(capsys, argv: list[str]) -> tuple[int, str]:
    code = run_argv(argv)
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert lines and lines[-1].startswith("next_step: ")
    return code, out


def test_http_e2e_auth_false_green_cascade_and_lifo_cleanup(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("TEST_SMOKE_ADMIN_PWD", "AdminPwd!123")
    monkeypatch.setenv("TEST_SMOKE_USER_PWD", "UserPwd!123")

    server, app, base = start_mock_server()
    try:
        cases = tmp_path / "cases.md"
        cases.write_text(HTTP_SUITE_MD, encoding="utf-8")
        env = tmp_path / "env.json"
        _write_env(env, base)

        code, _ = _run(capsys, ["--repo", str(tmp_path), "init", "--cases", str(cases), "--env", str(env)])
        assert code == 1

        code, out = _run(capsys, ["auth", "--repo", str(tmp_path)])
        assert code == 1
        assert "[OK] 角色 `admin`" in out and "[OK] 角色 `user`" in out

        rid = get_active_run(tmp_path)
        assert rid is not None
        if os.name == "posix":
            assert (sessions_path(tmp_path, rid).stat().st_mode & 0o777) == 0o600

        code, out = _run(capsys, ["run-http", "--repo", str(tmp_path)])
        assert code == 1

        state = load_state(tmp_path, rid)
        statuses = {c["tc_id"]: c["status"] for c in state["cases"]}
        assert statuses == {
            "TC-001": "PASS",
            "TC-002": "PASS",
            "TC-003": "PASS",
            "TC-004": "PASS",
            "TC-005": "FAIL",      # HTTP 200 + code=500 被拦截
            "TC-006": "BLOCKED",   # 依赖 TC-005 自动级联阻塞
        }
        assert "假绿" in next(c["verdict_reason"] for c in state["cases"] if c["tc_id"] == "TC-005")
        # 证据文件里真实 token 必须被脱敏
        ev_text = (evidence_dir(tmp_path, rid) / "TC-001.json").read_text(encoding="utf-8")
        assert "tok_admin_secret_999" not in ev_text
        assert "***REDACTED***" in ev_text

        # cleanup 必须按 LIFO 逆序删除（先删 B=101，再删 A=100）
        assert len(app.roles) == 2
        code, out = _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        assert code == 1
        assert "成功 2 / 失败 0" in out
        assert app.roles == {}
        assert app.delete_log == [101, 100]

        # report 因存在 FAIL/BLOCKED 退出码为 1，并包含代码溯源
        code, out = _run(capsys, ["report", "--repo", str(tmp_path)])
        assert code == 1
        rep_text = (tmp_path / load_state(tmp_path, rid)["report_file"]).read_text(encoding="utf-8")
        assert "backend/role.py:40" in rep_text
        assert "拦截假绿" in rep_text
    finally:
        server.shutdown()


def test_auth_detects_captcha_and_blocks_cleanly(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("TEST_SMOKE_ADMIN_PWD", "AdminPwd!123")
    monkeypatch.setenv("TEST_SMOKE_USER_PWD", "UserPwd!123")

    server, app, base = start_mock_server(require_captcha=True)
    try:
        cases = tmp_path / "cases.md"
        cases.write_text(HTTP_SUITE_MD, encoding="utf-8")
        env = tmp_path / "env.json"
        _write_env(env, base)

        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases), "--env", str(env)])
        code, out = _run(capsys, ["auth", "--repo", str(tmp_path)])
        assert code == 1
        assert "ENV_BLOCKED" in out
        assert "验证码" in out

        # #11: 关闭验证码后重跑 auth，所有因登录失败（含级联）而 BLOCKED 的用例复位成 PENDING
        app.require_captcha = False
        code2, out2 = _run(capsys, ["auth", "--repo", str(tmp_path)])
        assert code2 == 1
        assert "[OK] 角色 `admin`" in out2
        rid = get_active_run(tmp_path)
        assert rid is not None
        assert all(c["status"] == "PENDING" for c in load_state(tmp_path, rid)["cases"])
    finally:
        server.shutdown()


def test_auth_retry_resets_blocked_and_missing_pwd_env_keeps_other_roles(tmp_path: Path, monkeypatch, capsys):
    """#11 & #18: 某角色缺 password_env 不崩溃且已成功角色落盘；补齐后重跑 auth 复位所有 auth-BLOCKED 用例。"""
    monkeypatch.setenv("TEST_SMOKE_ADMIN_PWD", "AdminPwd!123")
    monkeypatch.delenv("TEST_SMOKE_USER_PWD", raising=False)

    server, app, base = start_mock_server()
    try:
        cases = tmp_path / "cases.md"
        cases.write_text(HTTP_SUITE_MD, encoding="utf-8")
        env = tmp_path / "env.json"
        _write_env(env, base)

        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases), "--env", str(env)])
        code, out = _run(capsys, ["auth", "--repo", str(tmp_path)])
        assert code == 1  # 不是 exit 2 崩溃！
        assert "[OK] 角色 `admin`" in out
        assert "[ENV_BLOCKED] 角色 `user`" in out

        rid = get_active_run(tmp_path)
        assert rid is not None
        sess = json.loads(sessions_path(tmp_path, rid).read_text(encoding="utf-8"))
        assert "admin" in sess  # admin 会话已保留落盘

        # 补齐 user 密码环境变量后重跑 auth -> TC-004 从 BLOCKED 复位成 PENDING
        monkeypatch.setenv("TEST_SMOKE_USER_PWD", "UserPwd!123")
        code2, _ = _run(capsys, ["auth", "--repo", str(tmp_path)])
        assert code2 == 1
        st = load_state(tmp_path, rid)
        assert all(c["status"] == "PENDING" for c in st["cases"])
        assert st["phase"] == "authed"
    finally:
        server.shutdown()


def test_multi_cookie_and_302_redirect_cookie_and_string_code_and_bare_token_and_retry_cleanup(
    tmp_path: Path, monkeypatch, capsys
):
    """#2, #3, #4, #5, #17, #23, #27: 多 Set-Cookie、302 Set-Cookie、字符串业务码/json_equals、null prefix、非法 headers 隔离、cleanup 重试。"""
    monkeypatch.setenv("TEST_MULTI_PWD", "AdminPwd!123")
    server, app, base = start_mock_server()
    try:
        # 1) 多 Set-Cookie + 302 Set-Cookie（#2 & #3）
        from sm.http_runner import login_role, send_http

        env_multi = {
            "api_base_url": base,
            "allow_hosts": ["127.0.0.1"],
            "business_ok": {"field": "code", "equals": 0},
            "login": {"endpoint": "POST /api/auth/multi-cookie-login"},
            "accounts": {"admin": {"username": "smoke_admin", "password_env": "TEST_MULTI_PWD"}},
        }
        ok1, sess1, _ = login_role("admin", env_multi)
        assert ok1 is True
        assert "JSESSIONID=abc123" in sess1["cookie"] and "XSRF-TOKEN=xyz789" in sess1["cookie"]
        r_ck = send_http("GET", f"{base}/api/cookie-protected", ["127.0.0.1"], headers={"Cookie": sess1["cookie"]})
        assert r_ck["status"] == 200

        env_redir = {**env_multi, "login": {"endpoint": "POST /api/auth/redirect-login"}}
        ok2, sess2, _ = login_role("admin", env_redir)
        assert ok2 is True
        assert "REDIR_SID=r555" in sess2["cookie"]
        r_ck2 = send_http("GET", f"{base}/api/cookie-protected", ["127.0.0.1"], headers={"Cookie": sess2["cookie"]})
        assert r_ck2["status"] == 200

        # 2) header_prefix: null -> 裸 token（#17）
        env_bare = {
            **env_multi,
            "login": {"endpoint": "POST /api/auth/login", "token_path": "data.accessToken", "header_prefix": None},
        }
        ok3, sess3, _ = login_role("admin", env_bare)
        assert ok3 is True
        assert sess3["header_value"] == "tok_admin_secret_999"
        r_bare = send_http("GET", f"{base}/api/bare-token-check", ["127.0.0.1"], headers={"Authorization": sess3["header_value"]})
        assert r_bare["status"] == 200

        # 3) 字符串业务码 "0" + json_equals "{{id}}" vs 101 + 非法 headers 隔离 + cleanup 失败重试（#4, #5, #23, #27）
        suite = """# 专项回归 测试案例
格式版本: 1
状态: Confirmed
需规文档: docs/spec/s.md
代码范围: backend/s.py

## 测试范围与输入
- 专项回归

## 需规与代码偏差仲裁
无偏差

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | 专项 | TC-001, TC-002, TC-003 | 覆盖 |

## 环境与前置约定
- 角色：`admin`

## 测试案例清单

### TC-001: 字符串业务码与数字提取（含偶发失败的清理接口）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/s.py:1`
- **依赖**: 无
- **入口**: `GET /api/string-code-ok`
- **步骤**:
  1. 请求返回 `{"code": "0", "data": {"id": 101}}`

```smoke-http
{
  "expect": {"http_status": 200},
  "extract": {"rid": "data.id"},
  "cleanup": {"method": "DELETE", "path": "/api/flaky-delete/{{rid}}"}
}
```

- **预期结果**: code="0" 应通过
- **清理**: DELETE /api/flaky-delete/{{rid}}

### TC-002: json_equals 模板数字字符串与 JSON 整数比对
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/s.py:2`
- **依赖**: TC-001
- **入口**: `GET /api/string-code-ok`
- **步骤**:
  1. 断言 `data.id == "{{rid}}"`

```smoke-http
{
  "expect": {"http_status": 200, "json_equals": {"data.id": "{{rid}}"}}
}
```

- **预期结果**: 101 匹配 "101"
- **清理**: 无写入

### TC-003: 非法 headers 数组不导致整批崩溃丢账
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/s.py:3`
- **依赖**: 无
- **入口**: `GET /api/string-code-ok`
- **步骤**:
  1. 误写 headers 为数组

```smoke-http
{
  "headers": ["X-Trace: 1"],
  "expect": {"http_status": 200}
}
```

- **预期结果**: 单条标 INFRA_ERROR 且不影响 TC-001/TC-002 落盘
- **清理**: 无写入

## 复核记录
- 第一轮：完成
- 第二轮：完成
"""
        cases_f = tmp_path / "special.md"
        cases_f.write_text(suite, encoding="utf-8")
        env_f = tmp_path / "env_sp.json"
        _write_env(env_f, base)
        monkeypatch.setenv("TEST_SMOKE_ADMIN_PWD", "AdminPwd!123")

        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases_f), "--env", str(env_f)])
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        code_http, _ = _run(capsys, ["run-http", "--repo", str(tmp_path)])
        assert code_http == 1
        rid = get_active_run(tmp_path)
        assert rid is not None
        st = load_state(tmp_path, rid)
        sts = {c["tc_id"]: c["status"] for c in st["cases"]}
        assert sts == {"TC-001": "PASS", "TC-002": "PASS", "TC-003": "INFRA_ERROR"}

        # cleanup 首次 502 -> CLEANUP_FAILED；二次重试成功 -> CLEANED（#27）
        _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        st1 = load_state(tmp_path, rid)
        assert st1["cleanup_queue"][0]["status"] == "CLEANUP_FAILED"
        _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        st2 = load_state(tmp_path, rid)
        assert st2["cleanup_queue"][0]["status"] == "CLEANED"
        assert 101 in app.delete_log
    finally:
        server.shutdown()


def test_http_round2_gbk_502_bad_status_missing_var_bad_json_equals_token_env_and_breaker(
    tmp_path: Path, monkeypatch, capsys
):
    """二轮复审 #3, #8, #9, #10, #12, #18, #22: BadStatusLine 兜底、GBK 解码、502 归 BLOCKED、断言缺变量归 BLOCKED、非法 json_equals 判 FAIL、unset token_env 不降级、HTTP 熔断。"""
    from sm.http_runner import login_role, send_http

    server, _, base = start_mock_server()
    try:
        # #3: BadStatusLine 必须返回 ok=False 而不是未捕获 HTTPException
        r_bad = send_http("GET", f"{base}/api/bad-status-line", ["127.0.0.1"])
        assert r_bad["ok"] is False and r_bad["network_error"]

        # #22: token_env 已配置但未设环境变量 -> 直接失败并点名 token_env，不降级走密码登录
        monkeypatch.delenv("MISSING_SMOKE_TOKEN_ENV", raising=False)
        ok_tok, _, msg_tok = login_role(
            "admin",
            {
                "api_base_url": base,
                "allow_hosts": ["127.0.0.1"],
                "login": {"endpoint": "POST /api/auth/login", "token_path": "data.accessToken"},
                "accounts": {
                    "admin": {
                        "username": "smoke_admin",
                        "password": "AdminPwd!123",
                        "token_env": "MISSING_SMOKE_TOKEN_ENV",
                    }
                },
            },
        )
        assert ok_tok is False
        assert "MISSING_SMOKE_TOKEN_ENV" in msg_tok

        # 组装一轮 HTTP 回归覆盖 #8(GBK), #12(502->BLOCKED), #9(断言缺变量->BLOCKED), #18(非法 json_equals->FAIL)
        md = """# HTTP 二轮回归 测试案例
格式版本: 1
状态: Confirmed
需规文档: docs/spec/r2.md
代码范围: backend/r2.py

## 测试范围与输入
- HTTP 二轮回归

## 需规与代码偏差仲裁
无偏差

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | 回归 | TC-001, TC-002, TC-003, TC-004 | 覆盖 |

## 环境与前置约定
- 角色：`anonymous`

## 测试案例清单

### TC-001: GBK 响应正文中文匹配
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: anonymous
- **来源**: 需规#R01 | 代码:`backend/r2.py:1`
- **依赖**: 无
- **入口**: `GET /api/gbk-cn`
- **步骤**:
  1. 请求 GBK 编码接口

```smoke-http
{
  "expect": {"http_status": 200, "business_code": 1001, "body_contains": ["用户名已存在"]}
}
```

- **预期结果**: 正确按 GBK 解码并命中中文
- **清理**: 无写入

### TC-002: 网关 502 归入 BLOCKED 而非 FAIL
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: anonymous
- **来源**: 需规#R01 | 代码:`backend/r2.py:2`
- **依赖**: 无
- **入口**: `GET /api/gateway-502`
- **步骤**:
  1. 请求返回 502 的网关故障接口

```smoke-http
{
  "expect": {"http_status": 200}
}
```

- **预期结果**: 归类为环境阻塞 BLOCKED
- **清理**: 无写入

### TC-003: expect.json_equals 引用缺失上游变量应判 BLOCKED
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: anonymous
- **来源**: 需规#R01 | 代码:`backend/r2.py:3`
- **依赖**: 无
- **入口**: `GET /api/string-code-ok`
- **步骤**:
  1. 断言引用未提取的变量

```smoke-http
{
  "expect": {"http_status": 200, "json_equals": {"data.id": "{{never_extracted}}"}}
}
```

- **预期结果**: 缺变量判 BLOCKED
- **清理**: 无写入

### TC-004: json_equals 写成列表不得静默假绿
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: anonymous
- **来源**: 需规#R01 | 代码:`backend/r2.py:4`
- **依赖**: 无
- **入口**: `GET /api/string-code-ok`
- **步骤**:
  1. 误把 json_equals 写成数组

```smoke-http
{
  "expect": {"http_status": 200, "json_equals": [{"data.id": 999}]}
}
```

- **预期结果**: 报类型错误 FAIL
- **清理**: 无写入

## 复核记录
- 第一轮：完成
- 第二轮：完成
"""
        cases_f = tmp_path / "r2.md"
        cases_f.write_text(md, encoding="utf-8")
        env_f = tmp_path / "env_r2.json"
        env_f.write_text(
            json.dumps({"env_name": "test", "base_url": base, "api_base_url": base, "allow_hosts": ["127.0.0.1"]}),
            encoding="utf-8",
        )
        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases_f), "--env", str(env_f)])
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        _run(capsys, ["run-http", "--repo", str(tmp_path)])
        rid = get_active_run(tmp_path)
        assert rid is not None
        sts = {c["tc_id"]: c["status"] for c in load_state(tmp_path, rid)["cases"]}
        assert sts == {"TC-001": "PASS", "TC-002": "BLOCKED", "TC-003": "BLOCKED", "TC-004": "FAIL"}

        # #10: 纯 HTTP 连续 INFRA_ERROR 触发熔断并跳过剩余用例
        md_brk = md.replace(
            '"expect": {"http_status": 200}',
            '"expect": {"http_status": 200}, "headers": ["bad"]',
            1,
        ).replace(
            '"expect": {"http_status": 200, "business_code": 1001, "body_contains": ["用户名已存在"]}',
            '"expect": {"http_status": 200}, "headers": ["bad"]',
            1,
        )
        cases_brk = tmp_path / "brk.md"
        cases_brk.write_text(md_brk, encoding="utf-8")
        env_brk = tmp_path / "env_brk.json"
        env_brk.write_text(
            json.dumps(
                {
                    "env_name": "test",
                    "base_url": base,
                    "api_base_url": base,
                    "allow_hosts": ["127.0.0.1"],
                    "limits": {"max_consecutive_infra_errors": 2},
                }
            ),
            encoding="utf-8",
        )
        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases_brk), "--env", str(env_brk)])
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        _run(capsys, ["run-http", "--repo", str(tmp_path)])
        rid_b = get_active_run(tmp_path)
        assert rid_b is not None
        st_b = load_state(tmp_path, rid_b)
        assert st_b["circuit_broken"] is True
        sts_b = {c["tc_id"]: c["status"] for c in st_b["cases"]}
        assert sts_b == {"TC-001": "INFRA_ERROR", "TC-002": "INFRA_ERROR", "TC-003": "BLOCKED", "TC-004": "BLOCKED"}
    finally:
        server.shutdown()
