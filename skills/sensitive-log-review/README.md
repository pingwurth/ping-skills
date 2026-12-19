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

改了解析、类型解析或合并逻辑后，再跑一遍差分门禁：同一批夹具（行尾注释、类声明区 diff 窗口、同名类型、数组声明符、`merge-llm` 载荷序列、路径字节 × 区域设置、符号链接，外加按语法生成合法 Java 的两个随机对拍）在两棵代码树上各跑一遍，逐用例比对每条发现的全部字段、失败记录的原因、门禁、POJO 概览和扫描文件数，每一处差异都要能归因；有夹具在两棵树上都崩、都没跑时点名列出并以 2 退出（都没跑指缺 java 或区域设置，明确放行加 `--allow-skip`）；缺 git、工作目录建不出来、`--only` 一个用例都没匹配上时直接说明原因并以 2 退出（`--only fuzz` 只跑随机对拍，不算空匹配）。命令行子进程没产出 `findings.json` 就退出的用例记成「崩了」，同样进这条判断。约 1 分半，不进 pytest 套件。每个夹具「应该是什么」另外钉在 pytest 里（`tests/test_tenth_review.py`、`tests/test_twelfth_review_gate.py`；后者的数据段由 `tests/gen_corpus_pins.py` 按工作区的 `emit` 输出生成，每行带 severity / data_level / confidence）：夹具烂掉后两棵树同错，光靠差分比对是零信号。

```bash
python3 tests/diff_corpus.py diff --a <回修前的技能目录> --b <工作区技能目录> [--allow-skip]
python3 tests/diff_corpus.py check      # 只查手写夹具是不是合法 Java（工作区和基准提交里的都查；diff 开跑前也会查，不过就不比）
```

详细规则、退出码契约与 LLM 复核说明见 `SKILL.md`。
