"""UI 冒烟调度、脚本防假绿二次改判、UI 清理联动与连续 INFRA_ERROR 熔断测试。"""
from __future__ import annotations

import json
from pathlib import Path

from sm.cli import run_argv
from sm.ledger import get_active_run, load_state

from mock_server import start_mock_server

UI_SUITE_MD = """# UI 冒烟测试案例
格式版本: 1
状态: Confirmed
需规文档: docs/spec/ui.md
代码范围: frontend/role.vue

## 测试范围与输入
- 4 条 UI 用例用于验证防假绿、清理联动与熔断

## 需规与代码偏差仲裁
无偏差

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | UI 角色管理 | TC-001, TC-002, TC-003, TC-004 | 全覆盖 |

## 环境与前置约定
- 逻辑角色：`admin`

## 测试案例清单

### TC-001: 新增角色（带 smoke-cleanup 与防假绿核验）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/role.vue:10`
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 输入名称 `{{SMOKE_PREFIX}}_UI` 并提交
- **预期结果**:
  - 页面提示成功且接口 code==0
- **清理**: 删除新建角色

```smoke-cleanup
{
  "method": "DELETE",
  "path": "/api/roles/{{created_id}}"
}
```

### TC-002: 页面操作 2
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/role.vue:20`
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 操作 2
- **预期结果**:
  - 正常渲染
- **清理**: 无写入

### TC-003: 页面操作 3
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/role.vue:30`
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 操作 3
- **预期结果**:
  - 正常渲染
- **清理**: 无写入

### TC-004: 熔断后应被自动跳过的用例
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/role.vue:40`
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 操作 4
- **预期结果**:
  - 正常渲染
- **清理**: 无写入

## 复核记录
- 第一轮：完成
- 第二轮：完成
"""


def _run(capsys, argv: list[str]) -> tuple[int, str]:
    code = run_argv(argv)
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert lines and lines[-1].startswith("next_step: ")
    return code, out


def test_ui_false_green_override_and_cleanup_and_circuit_breaker(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("TEST_UI_ADMIN_PWD", "AdminPwd!123")
    server, app, base = start_mock_server()
    try:
        # 在模拟后端里预置一条待 UI cleanup 删除的记录 id=777
        app.roles[777] = {"id": 777, "name": "ui_created", "code": "ui_created"}

        cases = tmp_path / "ui.md"
        cases.write_text(UI_SUITE_MD, encoding="utf-8")
        env = tmp_path / "env.json"
        env.write_text(
            json.dumps(
                {
                    "env_name": "test",
                    "base_url": base,
                    "api_base_url": base,
                    "allow_hosts": ["127.0.0.1"],
                    "business_ok": {"field": "code", "equals": 0},
                    "login": {
                        "endpoint": "POST /api/auth/login",
                        "token_path": "data.accessToken",
                        "header_name": "Authorization",
                        "header_prefix": "Bearer ",
                        "browser_token_storage": {"type": "localStorage", "key": "ACCESS_TOKEN"},
                    },
                    "accounts": {"admin": {"username": "smoke_admin", "password_env": "TEST_UI_ADMIN_PWD"}},
                    "limits": {"max_consecutive_infra_errors": 2},
                }
            ),
            encoding="utf-8",
        )

        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases), "--env", str(env), "--driver", "playwright-mcp"])
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        rid = get_active_run(tmp_path)
        assert rid is not None

        # next 必须把 {{SMOKE_PREFIX}} 替换成真实前缀
        code, out = _run(capsys, ["next", "--repo", str(tmp_path)])
        assert code == 1
        assert "TC-001" in out
        assert "{{SMOKE_PREFIX}}" not in out
        assert "SMOKE_" in out

        # TC-001 上报 PASS，但带 console_errors 与 business_code=500 -> 脚本必须强制改判 FAIL，且仍把 created_id=777 入清理队列
        ev1 = tmp_path / "ev1.json"
        ev1.write_text(
            json.dumps(
                {
                    "steps_taken": 3,
                    "screenshot": "docs/agentspace/smoke-tester/runs/x/screenshots/TC-001.png",
                    "console_errors": ["TypeError: cannot read properties of null"],
                    "page_errors": [],
                    "network_requests": [{"method": "POST", "url": "/api/roles", "http_status": 200, "business_code": 500}],
                    "created_resources": {"created_id": "777"},
                    "notes": "页面弹出了成功 toast",
                }
            ),
            encoding="utf-8",
        )
        code, out = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-001", "--verdict", "PASS", "--evidence", str(ev1)])
        assert code == 1
        assert "TC-001 -> FAIL" in out
        assert "防假绿改判" in out

        # 连续 2 次 INFRA_ERROR（limits 设为 2）触发熔断，TC-004 自动 BLOCKED
        ev_inf = tmp_path / "ev_inf.json"
        ev_inf.write_text(json.dumps({"notes": "浏览器超时", "console_errors": [], "page_errors": []}), encoding="utf-8")
        _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-002", "--verdict", "INFRA_ERROR", "--evidence", str(ev_inf)])
        code, out = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-003", "--verdict", "INFRA_ERROR", "--evidence", str(ev_inf)])
        assert "触发熔断" in out

        state = load_state(tmp_path, rid)
        assert state["circuit_broken"] is True
        statuses = {c["tc_id"]: c["status"] for c in state["cases"]}
        assert statuses == {"TC-001": "FAIL", "TC-002": "INFRA_ERROR", "TC-003": "INFRA_ERROR", "TC-004": "BLOCKED"}

        # cleanup 必须自动清理 UI 登记的 id=777
        code, out = _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        assert "成功 1 / 失败 0" in out
        assert 777 not in app.roles
        assert app.delete_log == [777]

        # report 包含熔断说明与防假绿详情
        code, _ = _run(capsys, ["report", "--repo", str(tmp_path)])
        assert code == 1
        rep = (tmp_path / load_state(tmp_path, rid)["report_file"]).read_text(encoding="utf-8")
        assert "已触发" in rep
        assert "防假绿改判" in rep
    finally:
        server.shutdown()


HYBRID_CHAIN_MD = """# 混合串联冒烟 测试案例
格式版本: 1
状态: Confirmed
需规文档: docs/spec/hybrid.md
代码范围: frontend/role.vue, backend/role.py

## 测试范围与输入
- UI 创建 -> 下游 HTTP 查询串联 -> 全通过退出 0

## 需规与代码偏差仲裁
无偏差

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | UI 创建后接口可查 | TC-001, TC-002 | 串联覆盖 |

## 环境与前置约定
- 逻辑角色：`admin`

## 测试案例清单

### TC-001: UI 创建角色
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/role.vue:10`
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 新建角色
- **预期结果**:
  - 成功创建并返回 id
- **清理**: 删除该角色

```smoke-cleanup
{
  "method": "DELETE",
  "path": "/api/roles/{{created_id}}"
}
```

### TC-002: 下游 HTTP 查验 UI 新建的角色
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`backend/role.py:30`
- **依赖**: TC-001
- **入口**: `GET /api/roles/{{created_id}}`
- **步骤**:
  1. 使用 TC-001 回传的 created_id 查询详情

```smoke-http
{
  "expect": {"http_status": 200, "business_code": 0, "json_equals": {"data.id": 501}}
}
```

- **预期结果**: 返回 id=501 的角色详情
- **清理**: 无写入

## 复核记录
- 第一轮：通过
- 第二轮：通过
"""


def test_ui_to_http_chaining_all_pass_exit_zero_and_doctor(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("TEST_HYBRID_PWD", "AdminPwd!123")
    server, app, base = start_mock_server()
    try:
        app.roles[501] = {"id": 501, "name": "from_ui", "code": "from_ui"}
        cases = tmp_path / "hybrid.md"
        cases.write_text(HYBRID_CHAIN_MD, encoding="utf-8")
        env = tmp_path / "env.json"
        env.write_text(
            json.dumps(
                {
                    "env_name": "test",
                    "base_url": base,
                    "api_base_url": base,
                    "allow_hosts": ["127.0.0.1"],
                    "login": {"endpoint": "POST /api/auth/login", "token_path": "data.accessToken"},
                    "accounts": {"admin": {"username": "smoke_admin", "password_env": "TEST_HYBRID_PWD"}},
                }
            ),
            encoding="utf-8",
        )

        code_doc, _ = _run(capsys, ["doctor", "--repo", str(tmp_path), "--env", str(env)])
        assert code_doc == 0

        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases), "--env", str(env), "--driver", "playwright-mcp"])
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        # 先跑 UI TC-001 并回传 created_id=501
        ev = tmp_path / "ev_ok.json"
        ev.write_text(
            json.dumps(
                {
                    "steps_taken": 2,
                    "screenshot": "s.png",
                    "console_errors": [],
                    "page_errors": [],
                    "network_requests": [{"method": "POST", "url": "/api/roles", "http_status": 200, "business_code": 0}],
                    "created_resources": {"created_id": "501"},
                    "notes": "创建成功",
                }
            ),
            encoding="utf-8",
        )
        _, out_rec = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-001", "--verdict", "PASS", "--evidence", str(ev)])
        assert "sm.py run-http" in out_rec

        # 接着跑下游 HTTP TC-002
        _run(capsys, ["run-http", "--repo", str(tmp_path)])
        _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        assert 501 not in app.roles

        code_rep, _ = _run(capsys, ["report", "--repo", str(tmp_path)])
        assert code_rep == 0
        code_st, _ = _run(capsys, ["status", "--repo", str(tmp_path)])
        assert code_st == 0

        # #22: 已 done 终态禁止再跑 run-http / record 把阶段拉回 running
        code_re_http, out_re = _run(capsys, ["run-http", "--repo", str(tmp_path)])
        assert code_re_http == 2
        assert "done" in out_re
        code_re_rec, _ = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-001", "--verdict", "PASS", "--evidence", str(ev)])
        assert code_re_rec == 2
    finally:
        server.shutdown()


def test_record_guards_evidence_shape_overwrite_and_ui_allow_hosts_and_missing_cleanup_and_5xx_waiver(
    tmp_path: Path, monkeypatch, capsys
):
    """#12, #13, #15, #16, #19, #21, #31: UI 入口白名单、record 越权覆盖拦截、evidence 形状与键覆盖防护、漏采 created_id 仍入队、--expect-error-response 豁免 5xx、熔断路由。"""
    monkeypatch.setenv("TEST_GUARD_PWD", "AdminPwd!123")
    server, _, base = start_mock_server()
    try:
        md = """# UI 守卫回归 测试案例
格式版本: 1
状态: Confirmed
需规文档: docs/spec/g.md
代码范围: frontend/g.vue

## 测试范围与输入
- UI 守卫与安全回归

## 需规与代码偏差仲裁
无偏差

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | UI 守卫 | TC-001, TC-002, TC-003, TC-004 | 覆盖 |

## 环境与前置约定
- 角色：`admin`

## 测试案例清单

### TC-001: 入口指向白名单外生产域名的 UI 用例（应被 next 直接 BLOCKED）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/g.vue:1`
- **依赖**: 无
- **入口**: `https://www.example-prod.com/admin`
- **步骤**:
  1. 试图打开生产域
- **预期结果**: 应被拦截
- **清理**: 无写入

### TC-002: 带 smoke-cleanup 但故意漏回传 created_resources，且验证 500 错误页豁免
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/g.vue:2`
- **依赖**: 无
- **入口**: `/error-page`
- **步骤**:
  1. 触发 500 并展示友好提示
- **预期结果**: 友好提示可见
- **清理**: 删除记录

```smoke-cleanup
{
  "method": "DELETE",
  "path": "/api/roles/{{created_id}}"
}
```

### TC-003: 依赖 TC-002 的 HTTP 用例（用于测试 record 禁止改写 HTTP 用例）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/g.vue:3`
- **依赖**: TC-002
- **入口**: `GET /api/false-green`
- **步骤**:
  1. 跑假绿接口

```smoke-http
{
  "expect": {"http_status": 200}
}
```

- **预期结果**: 应被 run-http 判 FAIL
- **清理**: 无写入

### TC-004: 用于测试熔断后 run-http 短路与字符串 http_status 拦截
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/g.vue:4`
- **依赖**: 无
- **入口**: `/page4`
- **步骤**:
  1. 打开页面 4
- **预期结果**: 正常
- **清理**: 无写入

## 复核记录
- 第一轮：完成
- 第二轮：完成
"""
        cases = tmp_path / "guard.md"
        cases.write_text(md, encoding="utf-8")
        env = tmp_path / "env.json"
        env.write_text(
            json.dumps(
                {
                    "env_name": "test",
                    "base_url": base,
                    "api_base_url": base,
                    "allow_hosts": ["127.0.0.1"],
                    "login": {"endpoint": "POST /api/auth/login", "token_path": "data.accessToken"},
                    "accounts": {"admin": {"username": "smoke_admin", "password_env": "TEST_GUARD_PWD"}},
                    "limits": {"max_consecutive_infra_errors": 1},
                }
            ),
            encoding="utf-8",
        )

        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases), "--env", str(env), "--driver", "playwright-mcp"])
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        rid = get_active_run(tmp_path)
        assert rid is not None

        # #12: next 必须拦截 TC-001（白名单外生产域）并自动跳到 TC-002
        _, out_next = _run(capsys, ["next", "--repo", str(tmp_path)])
        assert "[BLOCKED] TC-001" in out_next
        assert "待执行 UI 用例：TC-002" in out_next

        # #15: console_errors 写成字符串必须报错拒绝
        bad_ev = tmp_path / "bad_ev.json"
        bad_ev.write_text(json.dumps({"console_errors": "无"}), encoding="utf-8")
        code_bad, _ = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-002", "--verdict", "PASS", "--evidence", str(bad_ev)])
        assert code_bad == 2

        # #31 & #16 & #21: 字符串 "500" + --expect-error-response 放行 PASS，同时漏传 created_resources 仍登记 SKIPPED_MISSING_VAR，且 evidence 里的伪造键覆盖不了脚本权威字段
        ev2 = tmp_path / "ev2.json"
        ev2.write_text(
            json.dumps(
                {
                    "console_errors": [],
                    "page_errors": [],
                    "network_requests": [{"method": "GET", "url": "/err", "http_status": "500"}],
                    "final_verdict": "FORGED",
                    "tc_id": "TC-999",
                    "notes": "500 友好页展示正常",
                }
            ),
            encoding="utf-8",
        )
        code_ok, out_ok = _run(
            capsys,
            ["record", "--repo", str(tmp_path), "--case", "TC-002", "--verdict", "PASS", "--evidence", str(ev2), "--expect-error-response"],
        )
        assert code_ok == 1
        assert "TC-002 -> PASS" in out_ok
        st = load_state(tmp_path, rid)
        # #16: 即使没传 created_resources，清理队列仍有 SKIPPED_MISSING_VAR 暴露残留
        assert any(q["tc_id"] == "TC-002" and q["status"] == "SKIPPED_MISSING_VAR" for q in st["cleanup_queue"])
        # #21: 证据文件里权威字段不可被覆盖
        saved_ev = json.loads((tmp_path / next(c["evidence_file"] for c in st["cases"] if c["tc_id"] == "TC-002")).read_text(encoding="utf-8"))
        assert saved_ev["final_verdict"] == "PASS"
        assert saved_ev["tc_id"] == "TC-002"

        # #13: 重复 record TC-002 必拒
        code_dup, _ = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-002", "--verdict", "PASS", "--evidence", str(ev2)])
        assert code_dup == 2

        # #13: record 企图落账 HTTP 用例 TC-003 必拒
        code_http_rec, _ = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-003", "--verdict", "PASS", "--evidence", str(ev2)])
        assert code_http_rec == 2

        # #19: TC-004 记 INFRA_ERROR（上限=1 触发熔断）-> next_step 路由到 cleanup 而非 run-http，且强跑 run-http 也短路到 cleanup
        ev_inf = tmp_path / "ev_inf.json"
        ev_inf.write_text(json.dumps({"console_errors": [], "page_errors": [], "notes": "crash"}), encoding="utf-8")
        _, out_cb = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-004", "--verdict", "INFRA_ERROR", "--evidence", str(ev_inf)])
        assert "sm.py cleanup" in out_cb
        _, out_skip_http = _run(capsys, ["run-http", "--repo", str(tmp_path)])
        assert "熔断" in out_skip_http and "sm.py cleanup" in out_skip_http
    finally:
        server.shutdown()


def test_round2_phase_traps_cleanup_headers_missing_ui_var_http0_env_drift_and_active(
    tmp_path: Path, monkeypatch, capsys
):
    """二轮复审 #1, #2, #4, #9(UI), #11, #13, #14, #20:
    report/cleanup 不锁死不倒退、非法 cleanup.headers 不崩、UI 缺变量 BLOCKED、status 含 PENDING 检查、
    next/report 检 env 漂移、http_status=0 合法并判假绿、显式 --run 不劫持 active。
    """
    monkeypatch.delenv("TEST_R2_PWD", raising=False)
    server, app, base = start_mock_server()
    try:
        md = """# 二轮状态机回归 测试案例
格式版本: 1
状态: Confirmed
需规文档: docs/spec/r2ui.md
代码范围: frontend/r2.vue

## 测试范围与输入
- 二轮状态机与 UI 边界回归

## 需规与代码偏差仲裁
无偏差

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | 回归 | TC-001, TC-002, TC-003 | 覆盖 |

## 环境与前置约定
- 角色：`admin`、`anonymous`

## 测试案例清单

### TC-001: 需登录的 UI 用例（带非法 cleanup.headers 用于验证不崩溃）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/r2.vue:1`
- **依赖**: 无
- **入口**: `/admin/page`
- **步骤**:
  1. 操作页面
- **预期结果**:
  - 成功
- **清理**: 删除

```smoke-cleanup
{
  "method": "DELETE",
  "path": "/api/roles/{{created_id}}",
  "headers": ["X-Bad: 1"]
}
```

### TC-002: 匿名 UI 用例（验证 blocked 后出阶段报告不锁死，以及 http_status=0）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: anonymous
- **来源**: 需规#R01 | 代码:`frontend/r2.vue:2`
- **依赖**: 无
- **入口**: `/public`
- **步骤**:
  1. 打开公开页
- **预期结果**:
  - 正常
- **清理**: 无写入

### TC-003: 引用缺失变量的 UI 用例（next 应直接 BLOCKED 而非发字面量）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: anonymous
- **来源**: 需规#R01 | 代码:`frontend/r2.vue:3`
- **依赖**: 无
- **入口**: `/detail/{{missing_uid}}`
- **步骤**:
  1. 查看 `{{missing_uid}}`
- **预期结果**:
  - 展示详情
- **清理**: 无写入

## 复核记录
- 第一轮：完成
- 第二轮：完成
"""
        cases = tmp_path / "r2ui.md"
        cases.write_text(md, encoding="utf-8")
        env = tmp_path / "env.json"
        env_obj = {
            "env_name": "test",
            "base_url": base,
            "api_base_url": base,
            "allow_hosts": ["127.0.0.1"],
            "login": {"endpoint": "POST /api/auth/login", "token_path": "data.accessToken"},
            "accounts": {"admin": {"username": "smoke_admin", "password_env": "TEST_R2_PWD"}},
        }
        env.write_text(json.dumps(env_obj), encoding="utf-8")

        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases), "--env", str(env), "--driver", "playwright-mcp"])
        rid_a = get_active_run(tmp_path)
        assert rid_a is not None

        # #2: init 后误跑 cleanup 必须拒绝且不锁死运行
        code_early_clean, _ = _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        assert code_early_clean == 2
        assert load_state(tmp_path, rid_a)["phase"] == "initialized"

        # #1 & #11: auth 失败(缺 pwd env) -> TC-001 BLOCKED, TC-002/003 PENDING -> 此时跑 report 产出阶段快照但不置 done
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        code_interim, out_interim = _run(capsys, ["report", "--repo", str(tmp_path)])
        assert code_interim == 1
        assert "阶段性快照" in out_interim
        assert load_state(tmp_path, rid_a)["phase"] == "blocked"
        code_st_pend, _ = _run(capsys, ["status", "--repo", str(tmp_path)])
        assert code_st_pend == 1

        # 修复密码后重跑 auth -> 全部复位为 PENDING，没有被阶段 report 锁死！
        monkeypatch.setenv("TEST_R2_PWD", "AdminPwd!123")
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        assert all(c["status"] == "PENDING" for c in load_state(tmp_path, rid_a)["cases"])

        # #14: TC-001 落账含 created_id（触发 #4 非法 cleanup.headers -> 不崩溃）与 TC-002 落账 http_status=0 判 FAIL
        ev1 = tmp_path / "ev1.json"
        ev1.write_text(
            json.dumps({"console_errors": [], "page_errors": [], "network_requests": [], "created_resources": {"created_id": "900"}}),
            encoding="utf-8",
        )
        _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-001", "--verdict", "PASS", "--evidence", str(ev1)])

        ev0 = tmp_path / "ev0.json"
        ev0.write_text(
            json.dumps({"console_errors": [], "page_errors": [], "network_requests": [{"url": "/pub", "http_status": 0}]}),
            encoding="utf-8",
        )
        code_h0, out_h0 = _run(capsys, ["record", "--repo", str(tmp_path), "--case", "TC-002", "--verdict", "PASS", "--evidence", str(ev0)])
        assert code_h0 == 1
        assert "TC-002 -> FAIL" in out_h0 and "HTTP 0" in out_h0

        # #9(UI): next 遇到 TC-003 缺变量 {{missing_uid}} -> 直接标 BLOCKED 不派发
        _, out_n3 = _run(capsys, ["next", "--repo", str(tmp_path)])
        assert "[BLOCKED] TC-003" in out_n3 and "missing_uid" in out_n3

        # #4: cleanup 遇非法 cleanup.headers 不崩 exit 2
        code_cl, _ = _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        assert code_cl == 1
        assert load_state(tmp_path, rid_a)["cleanup_queue"][0]["status"] == "SKIPPED_INVALID_SPEC"

        # 终态 report -> phase == done；之后再重跑 cleanup 不得把 done 倒退回 cleaning（#2）
        _run(capsys, ["report", "--repo", str(tmp_path)])
        assert load_state(tmp_path, rid_a)["phase"] == "done"
        _run(capsys, ["cleanup", "--repo", str(tmp_path)])
        assert load_state(tmp_path, rid_a)["phase"] == "done"

        # #20: 新建 run B 后，显式 --run <rid_a> 跑 cleanup/report 不得劫持 active 指针
        _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(cases), "--env", str(env), "--driver", "playwright-mcp"])
        rid_b = get_active_run(tmp_path)
        assert rid_b is not None and rid_b != rid_a
        _run(capsys, ["cleanup", "--repo", str(tmp_path), "--run", rid_a])
        assert get_active_run(tmp_path) == rid_b

        # #13: init 后篡改 env.json -> next 与 report 都必须拦截
        _run(capsys, ["auth", "--repo", str(tmp_path)])
        env.write_text(json.dumps({**env_obj, "business_ok": False}), encoding="utf-8")
        code_nx_drift, out_nx_drift = _run(capsys, ["next", "--repo", str(tmp_path)])
        assert code_nx_drift == 2 and "安全拦截" in out_nx_drift
        code_rp_drift, out_rp_drift = _run(capsys, ["report", "--repo", str(tmp_path)])
        assert code_rp_drift == 2 and "安全拦截" in out_rp_drift
    finally:
        server.shutdown()
