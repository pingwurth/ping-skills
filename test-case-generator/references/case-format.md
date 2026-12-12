# `test-cases.md` 格式规约与门禁码速查

本文档是 `test-case-generator`（产出方）与 `smoke-tester`（消费方）之间的共享接口契约。

## 1. 文档骨架

```markdown
# <特性/模块名> 测试案例
格式版本: 1
状态: Draft
需规文档: <文档路径>
代码范围: <代码路径列表>

## 测试范围与输入
- 需规文档：...
- 后端代码：...
- 前端代码：...
- 范围外排除：...

## 需规与代码偏差仲裁
| 编号 | 偏差类型 | 需规表述 | 代码现实 | 建议裁决 | 裁决状态 | 最终口径 |
|---|---|---|---|---|---|---|
| D01 | 需规与代码冲突 | ... | `src/...:42` ... | 以需规为准 | 待仲裁 | - |

> 若需规与真实代码完全一致，本节直接写 `无偏差`（不放空表）。

## 需求条款追溯矩阵
| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |
|---|---|---|---|
| R01 | ... | TC-001, TC-002 | 正向主流程 + 重名校验 |

## 环境与前置约定
- 逻辑角色：`admin`（系统管理员）、`user`（普通只读成员）；凭据由本地 `env.json` / 环境变量提供，严禁明文入库。
- 数据隔离：所有写入数据统一带 `{{SMOKE_PREFIX}}` 前缀，跑完按清理规则回收。
- 不可自动化依赖：...

## 测试案例清单

### TC-001: <简短标题>
- **优先级**: P0
- **冒烟**: 是
- **执行方式**: UI
- **角色**: admin
- **来源**: 需规#R01 | 代码:`src/views/role/index.vue:18`, `src/api/role.ts:12`
- **前置条件**: `admin` 已登录测试环境
- **依赖**: 无
- **入口**: `/system/role`
- **步骤**:
  1. 打开角色管理页，点击「新增」
  2. 填写名称 `{{SMOKE_PREFIX}}_role`、编码 `{{SMOKE_PREFIX}}_code`，点击确定
- **预期结果**:
  - 页面提示创建成功，列表出现 `{{SMOKE_PREFIX}}_role`
  - 网络断言：`POST /admin-api/system/role/create` 返回 `HTTP 200` 且 `code == 0`
  - 浏览器控制台无未捕获错误
- **清理**: 通过接口删除新建角色

```smoke-cleanup
{
  "method": "DELETE",
  "path": "/admin-api/system/role/delete?id={{created_id}}"
}
```

## 复核记录
- 第一轮（需规反向追溯）：...
- 第二轮（代码实证与对抗边界）：...
```

## 2. 案例字段枚举与规则

| 字段 | 必填 | 合法值 / 格式 |
|---|---|---|
| `优先级` | 是 | `P0` / `P1` / `P2` |
| `冒烟` | 是 | `是` / `否` |
| `执行方式` | 是 | `UI`（浏览器）/ `HTTP`（接口直发）/ `MANUAL`（不可自动化，禁止标 `冒烟: 是`） |
| `角色` | 是 | 逻辑角色名（如 `admin`、`user`、`anonymous`） |
| `来源` | 是 | 需规条款号 + 仓库内真实代码文件位置（`` `path/to/file:line` ``） |
| `前置条件` | 否 | 文字说明 |
| `依赖` | 否 | `无` 或逗号分隔的 `TC-NNN`；冒烟用例只能依赖冒烟用例，不可成环 |
| `入口` | 是 | `UI`: 以 `/` 或 `http(s)://` 开头；`HTTP`: `METHOD /path`（如 `POST /api/role`） |
| `步骤` | 是 | 编号步骤列表 |
| `预期结果` | 是 | 业务/页面断言 + 网络状态与业务码断言 + 控制台无报错要求 |
| `清理` | 是 | 清理方式描述或 `无写入` |

## 3. `smoke-http` 与 `smoke-cleanup` JSON 规约

所有 `冒烟: 是` 且 `执行方式: HTTP` 的用例必须在块内提供一个 ` ```smoke-http ` JSON 对象，供 `sm.py run-http` 确定性执行：

```json
{
  "query": {"pageNo": "1"},
  "headers": {"X-Custom": "val"},
  "body": {"name": "{{SMOKE_PREFIX}}_dup", "code": "{{SMOKE_PREFIX}}_dup"},
  "expect": {
    "http_status": 200,
    "business_code": 0,
    "business_code_ne": null,
    "body_contains": ["成功"],
    "json_equals": {"data.status": 1}
  },
  "extract": {"role_id": "data.id"},
  "cleanup": {
    "method": "DELETE",
    "path": "/admin-api/system/role/delete?id={{role_id}}"
  }
}
```

- **模板变量**：支持 `{{SMOKE_PREFIX}}`（本次运行唯一前缀）以及上游依赖用例通过 `extract` 导出的变量（如 `{{role_id}}` 或 `{{TC-001.role_id}}`）。
- **业务码断言**：
  - 未显式写 `business_code` / `business_code_ne` 且期望 `http_status` 在 `200..299` 时，`smoke-tester` 自动套用 `env.json` 的 `business_ok`（默认 `code == 0`），直接拦截 `HTTP 200 + code != 0` 的假绿；
  - 负向用例（校验失败/越权/重名）显式写 `"business_code": 1002001` 或 `"business_code_ne": 0` 或 `"http_status": 403`。
- **`smoke-cleanup`**：UI 冒烟用例可选附带 `{"method": "DELETE", "path": "/...?id={{created_id}}"}`，UI 跑完登记提取到的 `created_id` 后，`sm.py cleanup` 按 LIFO 自动回收。

## 4. 偏差仲裁状态枚举

| 裁决状态 | 含义 | confirm 是否放行 |
|---|---|---|
| `待仲裁` | 尚未由人工拍板 | **拒绝（FAIL）** |
| `以需规为准` | 代码实现有误，用例按需规写预期（暴露产品缺陷） | 放行（须写明最终口径） |
| `以代码为准` | 需规过时或遗漏，用例按真实代码写预期 | 放行（须写明最终口径） |
| `已知缺陷暂记` | 确认存在差异但本轮暂不修复，用例按约定期望/标非冒烟 | 放行（须写明最终口径） |
| `移出范围` | 不在本轮测试范围内 | 放行（须写明最终口径） |

## 5. `tc.py check` 13 项门禁码速查

| 门禁码 | 级别 | 检查内容 |
|---|---|---|
| `fence-unclosed` | FAIL | 文档存在未闭合代码围栏 |
| `header-status` | FAIL | 头部缺少 `格式版本: 1` 或合法 `状态: Draft\|Confirmed` |
| `section-manifest` | FAIL | 6 个必备 H2 章节缺失、为空或重复出现 |
| `review-rounds` | WARN（`--strict`/confirm 为 FAIL） | 两轮复核未在台账及 `## 复核记录` 全部完成，或第二轮复核后正文已变更需重跑 `--round 2` |
| `placeholder-residue` | FAIL | 围栏外残留 `TODO/TBD/FIXME/待补充/待定/<占位/<动态/<特性名>` |
| `case-schema` | FAIL | 无用例、标题格式错、编号重复、缺必填字段、枚举非法 |
| `case-deps-dag` | FAIL | 依赖不存在、自依赖、成环、冒烟用例依赖非冒烟或 MANUAL |
| `smoke-executable` | FAIL | 冒烟标了 MANUAL、入口格式错、HTTP 冒烟缺合法 `smoke-http` 块（含 `query`/`headers` 为标量键值对象）、HTTP 误用顶层 `smoke-cleanup` 块、cleanup 格式错 |
| `evidence-files` | FAIL（缺失路径）/ WARN（未引用代码） | `来源` 中引用的代码文件路径在仓库内不存在或越界 |
| `traceability-refs` | FAIL（悬空/漏覆盖）/ WARN（孤立用例） | 追溯矩阵缺列、引用不存在的 TC、需求条款无用例且未标豁免（支持拆多表合并） |
| `conflict-resolved` | FAIL（非法状态）/ WARN→confirm FAIL（待仲裁） | 偏差表缺 `裁决状态` 列、存在非法状态、未裁决的 `待仲裁` 或空 `最终口径` |
| `no-secrets-leak` | FAIL | 全文档（含步骤与 `smoke-http` JSON）检测到真实 Bearer/API Key/私钥或明文写死密码 |
| `confirmed-drift` | FAIL | 已确认文档正文 SHA-256 与台账不一致（须先 `reopen`） |
