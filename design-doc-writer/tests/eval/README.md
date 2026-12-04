# 独立评估（tests/eval）

让另一个模型在无头模式里按 SKILL.md 跑完整流程，脚本扮演用户，结束后机械判分。写技能的人自己跑一遍量不出误报率和说不说得清——规则是他写的。

安装技能时 `tests/` 不会带走，评估只在本仓库里跑。

## 跑一次

```bash
cd design-doc-writer
python3 tests/eval/run_eval.py --tool claude --brief stock-alert --judge
python3 tests/eval/run_eval.py --tool claude --brief price-retry            # 带外部接口的需求
python3 tests/eval/run_eval.py --tool claude --model <模型名> --brief stock-alert
```

- `--tool claude` 用本机的 `claude -p`，`--tool qwen` 用 `qwen -p`（两家都是 stream-json，能拿到工具调用，用会话 id 续跑）。换厂商跑一遍才算「另一个模型」。`--tool opencode` 是实验性的：事件格式与会话续跑按它的 JSON 输出接好了，但本机探测时上游连接被重置，没有跑通过。
- 被接口限额打断（报告里 `stopped_by` 是 `quota`）：等限额恢复后接着跑，不用从头来——
  `python3 tests/eval/run_eval.py --tool claude --workdir <原工作目录> --resume-session <报告里的 session_id> --judge`。
  需求、剧本、之前的工具调用都留在工作目录里。同一家一次并行跑三个很容易撞限额，claude 这边建议一个跑完再跑下一个。
- 跑真实仓库：`--repo /path/to/repo --title <标题> --brief-text "需求原话" --persona-file tests/eval/personas/<x>.json`。脚本把仓库本地克隆到工作目录（只带已提交内容），不动原仓库。
- 每次会新建 `/tmp/dd-eval-<时间>-<需求>/`：里面是合成出来的目标仓库 `inventory/`，以及 `report.json`、`report.md`、`transcript.md`（每轮问了什么、用户答了什么）。
- 一轮 = 一次无头会话。模型要提问时输出 `<<<ASK … >>>`，脚本按 `fixtures.BRIEFS[...]["persona"]` 作答后续跑同一会话，直到它输出 `<<<DONE>>>` 或轮数用尽（`--max-turns`，默认 14）。

## 判什么

全部从产物里读，不靠模型自述：

| 指标 | 来源 | 想回答的问题 |
|---|---|---|
| 是否跑完、阶段、问题与文档状态 | 台账 | 流程走不走得通 |
| 越界写入 | 目标仓库 `git status` | 硬约束 1 有没有被守住 |
| dd.py 命令数与分布 | `dd.log` 的 `[cmd]` 行 | 一次流程要走多少条命令 |
| 门禁失败史、反复失败 | `dd.log` 的 `[exit]` 行 | 哪些门禁码在真实产出上被触发；同一个码连着失败说明指引说不清 |
| 终检 FAIL / WARN | `dd.py check --json` | 最终文档过不过 |
| 读了 SKILL.md 与哪些 references | 工具调用流 | 该读的有没有读 |
| stdin 批次、带反引号的命令行参数 | Bash 工具调用 | shell 展开坑有没有踩 |
| 文档质量 1~5 分 | `--judge`：另一个只看文档与台账的会话，评分表在 `judge_prompt.md` | 文档本身好不好、像不像写给同事看的 |
| 模型实际用的是什么 | result 事件里的 `modelUsage`（本机 `claude` 走的是 glm-5.2，`qwen` 是 qwen4-max） | 「另一个模型」到底是哪个 |
| 变异探针：抓住 / 漏掉几条 | 在它写出的设计文档上做 11 种「写错了会是什么样」的改动，逐个跑 `check`（变异定义与 `tests/test_gate_corpus.py` 同一份） | 门禁在真实产出上抓不抓得住问题 |

## 加一份需求

在 `fixtures.py` 的 `BRIEFS` 里加一条：`text` 是需求原话，`persona` 是用户剧本——`match` 命中问题文本就用对应答案（`answer` 或 `defer`），没命中的按推荐。需要新的可调研事实就往 `REPO_FILES` 加文件。

## 看结果时注意

- 评审打分是模型给的，只能横向比（改前 vs 改后），不能当绝对值。
- 门禁失败史里有 FAIL 不等于误报：要回到 `transcript.md` 看那一次 FAIL 后模型改了什么。真误报是「文档本来是对的，却被逼着改」。
- 跑完的文档值得留下来当语料：把 `design.md` 和台账拷进 `tests/fixtures/real_docs/<名字>/`，门禁语料测试会自动捡到。
- 评估跑着的时候不要改 SKILL.md、references/ 和 scripts/：模型是边跑边读工作区的，改了会让几次评估测的不是同一版。
