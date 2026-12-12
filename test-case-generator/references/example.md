# 角色管理 测试案例
格式版本: 1
状态: Draft
需规文档: docs/spec/role-manage.md
代码范围: backend/role_controller.py, frontend/src/views/role/index.vue

## 测试范围与输入
- 需规文档：`docs/spec/role-manage.md`（角色新增、查询、禁用、删除及权限拦截规则）
- 后端代码：`backend/role_controller.py`（角色 CRUD、重名校验、内置角色删除保护、管理员权限校验）
- 前端代码：`frontend/src/views/role/index.vue`（角色列表与新增弹窗表单）
- 范围外排除：批量导入导出（二期需求，本期未实现）

## 需规与代码偏差仲裁
| 编号 | 偏差类型 | 需规表述 | 代码现实 | 建议裁决 | 裁决状态 | 最终口径 |
|---|---|---|---|---|---|---|
| D01 | 需规与代码冲突 | 角色名称上限 30 字符 | `backend/role_controller.py:28` 实际校验 `len(name) <= 50` | 以需规为准（提交缺陷） | 以需规为准 | 保持 30 字符上限口径，对应边界用例预期拦截 |
| D02 | 代码隐含约束 | 需规未提系统内置角色保护 | `backend/role_controller.py:64` 禁止删除 `code == "super_admin"` | 以代码为准 | 以代码为准 | 纳入安全保护规则并补充 HTTP 异常用例 TC-004 |

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | 管理员可通过页面新增角色并在列表可见 | TC-001 | UI 冒烟主流程，含网络业务码与控制台断言 |
| R02 | 角色编码全局唯一，重复创建返回业务错误 | TC-002, TC-003 | HTTP 创建前置 + 重名冲突校验 |
| R03 | 仅管理员可创建/删除角色，普通用户越权返回 403 | TC-004 | HTTP 越权拦截验证 |
| R04 | 禁止删除系统内置超级管理员角色 | TC-005 | 代码隐含约束补测（仲裁 D02） |
| R05 | 角色变更后异步发送审计邮件通知 | TC-006 | 依赖外部邮件服务，标 MANUAL 不入冒烟 |

## 环境与前置约定
- 逻辑角色：`admin`（系统管理员）、`user`（普通只读成员）；凭据由本地 `env.json` 与 `password_env` 环境变量提供，严禁明文密码入库。
- 数据隔离：所有新建角色名称与编码统一带 `{{SMOKE_PREFIX}}` 前缀，冒烟结束后按清理规则自动删除。
- 不可自动化依赖：审计邮件发送依赖外部 SMTP 网关，仅支持人工抽检（TC-006）。

## 测试案例清单

### TC-001: 管理员通过页面新增角色（主流程）
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`frontend/src/views/role/index.vue:12`, `backend/role_controller.py:22`
- **前置条件**: 已注入 `admin` 登录态，角色管理页可访问
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 打开 `/system/role`，点击「新增角色」按钮
  2. 输入角色名称 `{{SMOKE_PREFIX}}_UI角色`、编码 `{{SMOKE_PREFIX}}_ui_role`，点击「确定」
  3. 刷新列表，检索 `{{SMOKE_PREFIX}}_UI角色`
- **预期结果**:
  - 页面弹出成功提示，刷新后列表可见 `{{SMOKE_PREFIX}}_UI角色`
  - 网络断言：`POST /api/roles` 返回 `HTTP 200` 且 `code == 0`，响应包含 `data.id`
  - 浏览器控制台无 error 及未捕获异常
- **清理**: 通过接口删除该角色（使用采集到的 `created_id`）

```smoke-cleanup
{
  "method": "DELETE",
  "path": "/api/roles/{{created_id}}"
}
```

### TC-002: 接口创建角色并校验响应结构
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R02 | 代码:`backend/role_controller.py:22`
- **前置条件**: `admin` 已通过自动登录拿到有效 token
- **依赖**: 无
- **入口**: `POST /api/roles`
- **步骤**:
  1. 以 `admin` 身份调用 `POST /api/roles`，提交带 `{{SMOKE_PREFIX}}` 前缀的新角色
  2. 记录返回的 `data.id` 供下游用例与清理阶段使用

```smoke-http
{
  "body": {
    "name": "{{SMOKE_PREFIX}}_API角色",
    "code": "{{SMOKE_PREFIX}}_api_role"
  },
  "expect": {
    "http_status": 200,
    "business_code": 0,
    "json_equals": {
      "data.code": "{{SMOKE_PREFIX}}_api_role"
    }
  },
  "extract": {
    "role_id": "data.id"
  },
  "cleanup": {
    "method": "DELETE",
    "path": "/api/roles/{{role_id}}"
  }
}
```

- **预期结果**:
  - `HTTP 200` 且业务码 `code == 0`
  - 返回 `data.id` 非空且 `data.code` 与入参一致
- **清理**: `DELETE /api/roles/{{role_id}}`

### TC-003: 重复角色编码创建应被拦截
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R02 | 代码:`backend/role_controller.py:34`
- **前置条件**: TC-002 已成功创建编码为 `{{SMOKE_PREFIX}}_api_role` 的角色
- **依赖**: TC-002
- **入口**: `POST /api/roles`
- **步骤**:
  1. 使用与 TC-002 相同的 `code` 再次调用 `POST /api/roles`

```smoke-http
{
  "body": {
    "name": "{{SMOKE_PREFIX}}_重名角色",
    "code": "{{SMOKE_PREFIX}}_api_role"
  },
  "expect": {
    "http_status": 200,
    "business_code_ne": 0,
    "body_contains": ["已存在"]
  }
}
```

- **预期结果**:
  - 返回 `HTTP 200` 但业务码非 0，且提示编码已存在
- **清理**: 无写入

### TC-004: 普通用户越权创建角色应返回 403
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: HTTP
- **角色**: user
- **来源**: 需规#R03 | 代码:`backend/role_controller.py:19`
- **前置条件**: `user` 已登录（无管理员权限）
- **依赖**: 无
- **入口**: `POST /api/roles`
- **步骤**:
  1. 使用普通成员 `user` 的鉴权头调用 `POST /api/roles`

```smoke-http
{
  "body": {
    "name": "{{SMOKE_PREFIX}}_越权角色",
    "code": "{{SMOKE_PREFIX}}_unauth"
  },
  "expect": {
    "http_status": 403
  }
}
```

- **预期结果**:
  - 接口直接返回 `HTTP 403`，不写入任何角色记录
- **清理**: 无写入

### TC-005: 禁止删除系统内置超级管理员角色
- **优先级**: P1
- **冒烟**: 否
- **执行方式**: HTTP
- **角色**: admin
- **来源**: 需规#R04 | 代码:`backend/role_controller.py:64`
- **前置条件**: 测试环境存在内置角色 `super_admin`（ID=1）
- **依赖**: 无
- **入口**: `DELETE /api/roles/1`
- **步骤**:
  1. 以 `admin` 身份请求删除内置超级管理员角色 ID=1
- **预期结果**:
  - 返回业务错误码非 0，提示「内置角色禁止删除」，数据库记录保持不变
- **清理**: 无写入

### TC-006: 角色新增后触发审计邮件通知
- **优先级**: P2
- **冒烟**: 否
- **执行方式**: MANUAL
- **角色**: admin
- **来源**: 需规#R05 | 代码:`backend/role_controller.py:41`
- **前置条件**: 测试环境已配置可用审计邮箱收件箱
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 管理员新增任意测试角色后，登录审计收件箱检查 2 分钟内是否收到通知邮件
- **预期结果**:
  - 审计邮箱收到包含操作人、角色编码与时间戳的通知邮件
- **清理**: 人工删除测试角色

## 复核记录
- 第一轮（需规反向追溯）：核对 R01~R05 全部条款，补齐普通用户越权场景（TC-004），将异步邮件通知（TC-006）明确标为 MANUAL 避免阻塞冒烟，捞出名称长度 30 vs 50 偏差（D01）。
- 第二轮（代码实证与对抗边界）：逐行核验 `backend/role_controller.py` 路由与错误码，补出内置 `super_admin` 删除保护（D02、TC-005），为 TC-002/TC-003/TC-004 补全 `smoke-http` 规约块与 `DELETE` 清理动作。
