# sensitive-log-review (SLR v2)

面向银行/金融业 Java 项目的敏感日志审查工具（依据 JR/T 0171-2020）。

## 快速使用

```bash
# 确保 Checkstyle jar（已存在且 SHA256 校验通过则跳过；已存在但校验不过只提示；缺失则 wget → curl 下载；取不到只提示、不中断）
python3 scripts/ensure_checkstyle.py

# 增量 Diff 扫描（默认输出到 <工作空间>/docs/agentspace/sensitive-log-review/；默认排除 src/test，支持 .slr.json 覆盖）
python3 scripts/slr.py scan -r /path/to/java-repo

# 全量扫描（含 --include-tests / --config / -o 可选参数）
python3 scripts/slr.py scan -r /path/to/java-repo --full-scan

# 环境诊断
python3 scripts/slr.py doctor -r /path/to/java-repo

# 可选：导出待复核包 & 合并 LLM 复核结果（默认读写 <工作空间>/docs/agentspace/sensitive-log-review/）
python3 scripts/slr.py review-export
python3 scripts/slr.py merge-llm --input ./docs/agentspace/sensitive-log-review/llm-result.json
```

## 运行测试

```bash
cd sensitive-log-review
python3 -m pytest tests/ -q
```

详细规则、退出码契约与 LLM 复核说明见 `SKILL.md`。
