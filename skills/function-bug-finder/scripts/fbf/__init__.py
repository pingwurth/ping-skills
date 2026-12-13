"""function-bug-finder 确定性引擎(fbf)内部包。

分层(单向依赖, 禁止反向):
    L0 基础    : config, words, models, logutil, protocol
    L1 基础设施: gitops, state
    L2 领域    : locate, buildfiles, chain, knowledge, ledger, prompts, submits, report
    L3 路由    : router(按 phase + cursor 派生下一步)
    L4 编排    : transitions, handlers, cli

设计约束:
    - 纯标准库, 运行期不依赖任何第三方包。
    - 被审仓库绝对只读: 一切写入只落运行目录(仓库之外)与用户级知识目录。
    - 协议驱动命令(start/resume/submit/answer)的 stdout 只允许 NEXT_STEP 协议块,
      过程日志一律写 <run-dir>/logs/; status/runs/report 直接打印, 不发协议块。
    - 提示词里绝不出现禁用词(config.BANNED_PROMPT_WORDS): 提交校验拒收,
      协议出口再扫一遍(words.py)。
"""

__all__ = ["config", "models", "logutil", "protocol"]
