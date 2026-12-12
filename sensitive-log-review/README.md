# sensitive-log-review (SLR v2)

面向银行/金融业 Java 项目的敏感日志审查工具（依据 JR/T 0171-2020）。

## 快速使用

```bash
# 增量 Diff 扫描（输出 findings.json + report.html；默认排除 src/test，支持项目根 .slr.json 覆盖）
python3 scripts/slr.py scan -r /path/to/java-repo -o ./slr-out

# 全量扫描（含 --include-tests / --config 可选参数）
python3 scripts/slr.py scan -r /path/to/java-repo --full-scan -o ./slr-out

# 环境诊断
python3 scripts/slr.py doctor -r /path/to/java-repo

# 可选：导出待复核包 & 合并 LLM 复核结果
python3 scripts/slr.py review-export -o ./slr-out
python3 scripts/slr.py merge-llm --input ./llm-result.json -o ./slr-out
```

## 运行测试

```bash
cd sensitive-log-review
python3 -m pytest tests/ -q
```

详细规则、退出码契约与 LLM 复核说明见 `SKILL.md`。
