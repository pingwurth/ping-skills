# perf-security-review

性能 / SQL / 安全 / 变更风险专项审查技能（`scripts/psr.py`）。纯 Python 3 标准库单进程引擎，支持零 Token CI 门禁、可选 AI 语义仲裁与单文件交互 HTML 报告。

## 快速运行

```bash
# 1. 环境自检
python3 scripts/psr.py doctor -r /path/to/repo

# 2. 增量 Diff 扫描（默认对比 origin/HEAD -> main -> master 的 merge-base）
python3 scripts/psr.py scan -r /path/to/repo -o ./docs/agentspace/perf-security-review

# 3. CI 观察期（仅产出报告，不因发现阻断）
python3 scripts/psr.py scan -r /path/to/repo --fail-on "" -o ./docs/agentspace/perf-security-review

# 4. 可选 AI 语义复核闭环
python3 scripts/psr.py review-export -o ./docs/agentspace/perf-security-review
# 由 AI 阅读 llm-review-input.json 与 scripts/rules/review-rubric.md 产出 llm-result.json
python3 scripts/psr.py merge-llm --input ./docs/agentspace/perf-security-review/llm-result.json -o ./docs/agentspace/perf-security-review
```

## 项目覆写配置（`.psr.json`）

在目标仓库根目录放置 `.psr.json`（或通过 `--config` 指定）：

```json
{
  "exclude_paths": ["**/generated/**", "legacy/"],
  "disable_rules": ["SEC_MISSING_AUTH"],
  "severity_overrides": {
    "PERF_TX_REMOTE_CALL": "P1",
    "PERF_DUPLICATE_CALL": "P1"
  },
  "auth_annotations": ["CustomAuthCheck"],
  "public_path_patterns": ["/webhook/", "/open-api/"],
  "db_receivers": ["customSqlClient"],
  "rpc_receivers": ["partnerGateway"],
  "secret_whitelist": ["demo_password"],
  "allow_order_by_dollar": false
}
```

## 运行测试

```bash
cd perf-security-review
python3 -m pytest tests/ -v
```
