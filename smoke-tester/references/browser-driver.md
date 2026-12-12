# 浏览器驱动执行与留证规约（`agent-browser` / `playwright-mcp`）

`sm.py next` 派发 UI 用例后，LLM 按本规约操作浏览器并生成 `<evidence-input.json>` 交回 `sm.py record`。

## 1. 驱动选择与多宿主兼容

1. **`agent-browser` CLI（优先，跨 Claude Code / Qwen / Qoder / OpenCode 通用）**：
   - 使用 `agent-browser open <url>`、`agent-browser snapshot -i`、`agent-browser fill`、`agent-browser click`、`agent-browser screenshot <path>`、`agent-browser console`、`agent-browser errors`、`agent-browser eval`。
   - 登录态注入：先打开同源根路径（`<base_url>`），用 `eval` 写入 `localStorage.setItem(key, token)`（或注入 Cookie），再跳转到用例入口 URL。
2. **`playwright-mcp`（当宿主提供 `mcp__playwright__browser_*` 工具且未装 `agent-browser` 时）**：
   - 使用 `browser_navigate`、`browser_snapshot`、`browser_click`、`browser_fill_form`、`browser_take_screenshot`、`browser_console_messages`、`browser_network_requests`、`browser_evaluate`。
3. 严禁盲猜未验证的 CSS 选择器；始终基于最新 accessibility snapshot 的元素引用交互。

## 2. 执行纪律（防跑飞与预算守卫）

- **单条用例硬上限**：严格不超过 `sm.py next` 提示的 `max_steps_per_ui_case`（默认 15 步）和 `case_timeout_sec`（默认 60 秒）。
- **同类报错不死循环**：同一个按钮点击或表单提交失败最多重试 1 次（确认非加载未完）；再次失败立刻截图、采集 console 与 network，按 `FAIL` 或 `INFRA_ERROR` 落账，严禁反复提交制造大量脏数据。
- **所有写入输入必须使用 `sm.py next` 已替换好的 `SMOKE_<run_id>` 前缀值**。
- **仅在 `allow_hosts` 域内操作**：页面若意外跳转至第三方/生产域，立刻终止并标 `BLOCKED`。

## 3. 提交给 `sm.py record` 的 `evidence` JSON 格式

```json
{
  "steps_taken": 5,
  "duration_ms": 4200,
  "screenshot": "<WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/screenshots/TC-001.png",
  "console_errors": [],
  "page_errors": [],
  "network_requests": [
    {
      "method": "POST",
      "url": "/api/roles",
      "http_status": 200,
      "business_code": 0
    }
  ],
  "created_resources": {
    "created_id": "42"
  },
  "notes": "页面弹出成功提示，刷新列表可见新角色"
}
```

- **必填项**：`screenshot`（失败/阻塞时必截，通过时推荐留最终态截图）、`console_errors`、`page_errors`、`network_requests`（记录本用例触发的关键业务接口及其 HTTP 状态和 JSON 业务码）、`notes`。
- **数据清理回传**：若新建接口返回了主键 ID（如 `data.id`），务必填入 `created_resources`（键名与 `test-cases.md` 中 `smoke-cleanup` 的 `{{created_id}}` 对齐），`sm.py record` 会自动将其压入 LIFO 清理队列。
- **敏感信息**：无需把登录 token 写进 `notes`；即便接口头里带了 token，`sm.py record` 落盘最终证据时也会自动脱敏。
