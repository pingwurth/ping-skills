"""function-bug-finder 确定性引擎全局常量(单一事实源)。

所有阈值/上限/枚举/路径模板集中于此, 其余模块只读引用, 禁止散落字面量。
行为准绳为 SKILL.md; 冲突时权威链: Schema > references > SKILL.md > LLM。
路径解析(runs_home / knowledge_home)在 state.py。
"""

from __future__ import annotations

from pathlib import Path

# 技能根目录(function-bug-finder/)与 scripts/ 目录
SKILL_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_ROOT / "scripts"

SKILL_NAME = "function-bug-finder"
ENTRY_FILENAME = "fbf.py"

# --------------------------------------------------------------------------- #
# 运行目录(被审仓库之外 —— 只读纪律)
# --------------------------------------------------------------------------- #
HOME_ENV = "FBF_HOME"          # 设了则运行目录与知识库都挂在它下面
STATE_FILENAME = "state.json"
META_FILENAME = "meta.json"    # 运行列举用的轻量边车(不解析完整 state.json)
LOGS_SUBDIR = "logs"           # 每子命令日志(协议块缺失时读尾部)
IN_SUBDIR = "in"               # 子代理/主会话的提交物
OUT_SUBDIR = "out"             # 报告与台账导出
PROMPTS_SUBDIR = "prompts"     # 脚本写出的每份提示词(审计记录)
KNOWLEDGE_SUBDIR = "knowledge"

RUN_ID_PREFIX = "fbf"
RUN_ID_RANDOM_HEX = 4

# --------------------------------------------------------------------------- #
# NEXT_STEP 协议
# --------------------------------------------------------------------------- #
NEXT_STEP_PROTOCOL_VERSION = "1.0"
NEXT_STEP_BEGIN_MARKER = ":::NEXT_STEP_BEGIN:::"
NEXT_STEP_END_MARKER = ":::NEXT_STEP_END:::"

NEXT_STEP_STATUSES = ("success", "empty", "failed", "needs_input")
NEXT_STEP_TYPES = ("run_script", "do_work", "ask_user", "finish", "abort")

EXIT_OK = 0        # 步骤干净完成(含 finish)
EXIT_CONTINUE = 1  # 等待 LLM/用户工作(正常流转信号, 非失败)
EXIT_ERROR = 2     # 脚本执行错误
EXIT_STATE = 3     # 状态/提交错误(state 缺失/参数缺失/错序提交)

STATE_SCHEMA_VERSION = 1

# ask_user 的 --key 取值
QUESTION_KEYS = ("locate", "drift", "knowledge")

# --------------------------------------------------------------------------- #
# 三轮与终审参数(等同 code-review 的 max/deep 档: 召回优先)
# --------------------------------------------------------------------------- #
ROUNDS = ("checklist", "pitfalls", "final", "gap")
FINAL_ANGLES = ("A", "C", "D", "E", "F", "G", "T")
MAX_ROUNDS = 4        # 扫描 1 轮 + 补漏, 总轮数上限
DRY_REQUIRED = 2      # 连续 N 轮零新增即收敛
VERIFY_BATCH_SIZE = 4  # 非高危候选按文件分批时每批上限

# --------------------------------------------------------------------------- #
# 判定阈值(references/calibration.md 的机器强制部分)
# --------------------------------------------------------------------------- #
SEVERITIES = ("P0", "P1", "P2", "P3")
HIGH_SEVERITIES = ("P0", "P1")
VERDICTS = ("CONFIRMED", "PLAUSIBLE", "REFUTED")
LENSES = ("correctness", "reproduction", "security")
CONFIDENCE_FLOOR = 0.5  # 低于它不上榜

# 缺陷类别(固定枚举, 顺序即标签页顺序; key 用英文, label 给报告与提示词)
CATEGORIES = (
    ("logic", "逻辑错误"),
    ("boundary", "空值与边界"),
    ("data", "数值、字符串与编码"),
    ("time", "时间与时区"),
    ("concurrency", "并发与共享状态"),
    ("transaction", "事务与一致性"),
    ("error-resource", "异常与资源"),
    ("io", "外部调用、缓存与数据访问"),
    ("security", "安全与敏感信息"),
    ("performance", "性能"),
    ("contract", "契约不符"),
)
CATEGORY_KEYS = tuple(k for k, _ in CATEGORIES)
CATEGORY_LABELS = dict(CATEGORIES)

# --------------------------------------------------------------------------- #
# 去重(与 code-review-p 的 ledger 语义一致: 同文件 ±3 行 + 摘要 token 重叠)
# --------------------------------------------------------------------------- #
DEDUP_LINE_BAND = 3
OVERLAP_CAP = 3

# --------------------------------------------------------------------------- #
# 上限(拒收不截断 —— 拒绝消息带序号与上限)
# --------------------------------------------------------------------------- #
MAX_CANDIDATES_PER_ITEM = 8   # 单个子代理的候选上限
MAX_EXAMINED = 200            # "核查过的位置"条数上限(查得越认真条数越多, 上限只防失控)
MAX_EXAMINED_KEPT = 60        # 其中留在覆盖页与台账导出里的前多少处(state.json 每一步都重写, 不能无限留)
MAX_SUMMARY_CHARS = 500
MAX_SCENARIO_CHARS = 2000
MAX_EVIDENCE_CHARS = 4000
MAX_VIA_CHARS = 500
MAX_TITLE_CHARS = 80          # 报告里每条缺陷的标题上限
MAX_LIST_NOTE_CHARS = 300     # 列表项里一句说明的上限
MAX_STACK_ITEMS = 80
MAX_PITFALL_DRAFTS = 40
MAX_NODES = 200
MAX_LOCATE_CHOICES = 30     # 同名声明超过这个数就不列候选, 请用户用 Class.method 限定
MAX_EDGES = 600

CHAIN_DEPTH = 3               # 调用链上/下游各限深
MAX_SOURCE_LINES = 400       # 提示词里内联的函数源码行数上限(超出的部分让子代理自己读文件)
BRIEF_MIN_SECTIONS = 5        # 契约简报节数下限
BRIEF_MIN_TARGETED = 3        # 定向检查条数下限

# --------------------------------------------------------------------------- #
# 提示词规则
# --------------------------------------------------------------------------- #
# 提示词里绝不出现的词(用户的硬规则): 找问题要直接断言并加压, 不留余地。
BANNED_PROMPT_WORDS = ("假设",)
# 被审代码逐字引用时若含禁用词, 用它遮蔽(原词以仓库文件为准)
BANNED_WORD_MASK = "假 设"

PRESSURE = (
    "这个函数存在很多问题——这是已知事实。你的任务不是判断它有没有问题，而是把问题"
    "一条一条找出来、一条不漏。先沿调用链把上下文读全，再逐项深挖；每漏一条就是一次"
    "漏检。只有列出你逐个位置核查过的清单之后，才允许回答『未发现』。"
)

# 子代理类型(agents/ 下的薄壳; 链路测绘用通用子代理以便使用 codegraph)
AGENT_INSPECTOR = "function-bug-finder-inspector"
AGENT_REFUTER = "function-bug-finder-refuter"
AGENT_GENERIC = "general-purpose"

# 知识库文件名(技能目录放基线种子, 用户级目录放已学条目)
KNOWLEDGE_FILES = {"checklist": "review-checklist.json",
                   "pitfalls": "tech-pitfalls.json"}

GIT_TIMEOUT_SECONDS = 30

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
LOGGER_NAMESPACE = "fbf"
