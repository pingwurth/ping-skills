# 冒烟结论四态分类与防假绿口径

冒烟报告要让研发一眼信任，**严禁把产品 Bug、环境阻塞与自动化自身故障混为一谈**。每条用例必须归入以下四态之一：

| 结论 | 含义 | 典型场景 |
|---|---|---|
| `PASS` | 真正通过 | 业务预期满足 + 关键接口 HTTP 状态与业务码符合预期 + 浏览器无未捕获 `console_errors`/`page_errors` |
| `FAIL` | **产品缺陷** | 页面正常可达且操作完整执行，但结果不符合预期、接口返回 5xx、返回 `HTTP 200 + code != 0`（非负向用例）、或页面抛出未捕获 JS 异常 |
| `BLOCKED` | **环境 / 鉴权 / 上游阻塞** | 服务连不上或网关 502/503、自动登录被验证码或账号错误拦住、上游依赖用例未通过、测试环境缺少必要基础数据、触发熔断后跳过的后续用例 |
| `INFRA_ERROR` | **自动化执行故障** | 浏览器驱动崩溃、等待元素定位持续超时、页面弹窗/复杂控件导致操作卡死并耗尽 `max_steps_per_ui_case` 步数上限 |

## 脚本防假绿二次核验（`sm.py record` 强制执行）

即便是人工/LLM 提交 `--verdict PASS`，只要 `evidence` JSON 满足下列任一条件，`sm.py record` 会直接将其改判为 `FAIL` 并写明改判原因：
1. `console_errors` 或 `page_errors` 非空（除非显式传 `--allow-console-error`）；
2. `network_requests` 中存在 `http_status >= 500`（除非该用例本身测试 5xx 错误页并显式传 `--expect-error-response`）；
3. `network_requests` 中存在 `200 <= http_status < 300` 且 `business_code != business_ok.equals`（除非该用例本身测试报错弹窗并显式传 `--expect-error-response`）。

## 连续 `INFRA_ERROR` 熔断规则

当连续出现 `limits.max_consecutive_infra_errors`（默认 3）条 `INFRA_ERROR` 时，`sm.py record` 自动判定驱动或环境前端已大面积不可用，触发熔断：
- 剩余所有 `PENDING` 的 UI 用例立即标为 `BLOCKED（触发熔断跳过）`；
- 直接路由至 `sm.py cleanup` → `sm.py report`，止损 token 与时间消耗，同时确保已创建的脏数据仍被回收。
