"""类型化领域模型: 决策产物与持久化状态。

以 dataclass 取代散落的裸 dict / 字符串键:
    - Decision 与 Route: 子命令处理器的唯一产物, 由 transitions.build_next_step
      解析为协议块
    - State: state.json 的类型化表示(to_dict/from_dict, 对缺失键容错)

嵌套结构(anchor/chain/stack/候选台账条目等)保持 JSON 形状的 dict —— 它们是数据
而非逻辑。models 位于最底层, 仅依赖标准库与 config。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from . import config

# --------------------------------------------------------------------------- #
# 枚举
# --------------------------------------------------------------------------- #
class Route(str, Enum):
    """决策产物的逻辑路由。

    RESUME 为 run_script(回到 fbf.py 路由器); 其余分别对应
    do_work / finish / ask_user / abort。
    """

    RESUME = "resume"
    DO_WORK = "do_work"
    FINISH = "finish"
    ASK_USER = "ask_user"
    ABORT = "abort"


# --------------------------------------------------------------------------- #
# 决策产物
# --------------------------------------------------------------------------- #
@dataclass
class ResumeOption:
    """ask_user 的一个选项及其恢复动作。

    script 为 scripts/ 下的入口文件名(本引擎恒为 fbf.py); params 携带完整参数。
    本引擎的每个选项都带命令, terminate 也是: 执行 answer --choice terminate 之后运行才进入
    aborted。需要用户填值时用占位符并在 note 里说明。
    """

    option: str
    label: str
    script: str = ""
    params: list = field(default_factory=list)
    note: str = ""


@dataclass
class NextCommand:
    """do_work 完成后调用方应逐字执行的提交命令。"""

    script: str
    params: list = field(default_factory=list)


@dataclass
class Decision:
    """子命令处理器的唯一产物, 纯数据。

    artifacts 每项形如 {"path": <绝对路径>, "kind": <类型>}。
    """

    status: str
    exit_code: int
    summary: str
    route: Route
    reason: str
    instructions: Optional[str] = None
    context: dict = field(default_factory=dict)
    output: Optional[str] = None
    shape: Optional[str] = None
    submit: Optional[NextCommand] = None
    question: Optional[str] = None
    resume: list = field(default_factory=list)
    deliverables: list = field(default_factory=list)
    report: Optional[str] = None      # finish 时引擎渲染的聊天用摘要(逐字透传)
    artifacts: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    route_params: list = field(default_factory=list)


# --------------------------------------------------------------------------- #
# 持久化状态(state.json)
# --------------------------------------------------------------------------- #
def _default_cursor() -> dict:
    return {
        "awaiting": "",          # 当前期待的提交种类(空 = 不期待提交)
        "item_index": 0,         # 当前相位内已完成的条目数(清单项/踩坑项/角度)
        "round": 0,              # 已执行的扫描轮数(首轮=1, 之后为补漏轮)
        "round_kind": "sweep",   # sweep | gap
        "pending_verify": [],    # 待终裁候选 [{id, lenses:[...]}]
        "verify_units": [],      # 验证任务单元 [{key, ids, lens, done, failed}]
        "dry_streak": 0,         # 连续零新增轮数
        "prompt_seq": 0,         # 已写出的提示词文件数(文件名序号)
    }


def _default_accounting() -> dict:
    return {
        "total_seen": 0, "dup_dropped": 0, "refuted": 0, "below_floor": 0,
        "unverified": 0, "kept": 0, "spawns": 0, "agents_failed": 0,
        "round_history": [],     # [{round, kind, fresh, kept_after_verify, dry}]
    }


@dataclass
class State:
    """state.json 的类型化表示。

    嵌套部分保持 dict(JSON 形状数据); from_dict 对缺失键填默认值, 并把类型
    不符的键归一为空容器, 因此可安全加载旧版本或不完整的状态文件。
    """

    schema_version: int = config.STATE_SCHEMA_VERSION
    run_id: str = ""
    created_at: str = ""
    updated_at: str = ""
    # 仓库定位 {cwd, root, slug, is_git}
    repo: dict = field(default_factory=dict)
    # 用户原始输入(函数名或 Class.method)
    target: Optional[str] = None
    # 状态机相位
    phase: str = "locate"
    cursor: dict = field(default_factory=_default_cursor)
    # 函数锚点 {input, name, qualifier, file, line, snippet, range, candidates}
    anchor: dict = field(default_factory=dict)
    # 调用链 {summary, nodes, edges, depth_limited, unresolved, files, tech}
    chain: dict = field(default_factory=dict)
    # 技术栈 {items: [{name, kind, version, usage, evidence, aliases}]}
    stack: dict = field(default_factory=dict)
    # 知识快照与提议 {checklist_sha, pitfalls_sha, proposed, selected, decision}
    knowledge: dict = field(default_factory=dict)
    # 契约简报 {file, line_count, sha256}
    brief: dict = field(default_factory=dict)
    # 候选台账 = 曾见一切(含 dup/refuted), 形状由 ledger 模块维护
    candidates: list = field(default_factory=list)
    # 覆盖记账 {"checklist": {id: {...}}, "pitfalls": {...}, "final": {angle: {...}}}
    coverage: dict = field(default_factory=dict)
    # 运行账目(报告数字的唯一事实源)
    accounting: dict = field(default_factory=_default_accounting)
    # 报告 {file, rendered_at, details}
    report: dict = field(default_factory=dict)
    # 提交幂等账本 [{seq, kind, key, sha256, applied, note}]
    submissions: list = field(default_factory=list)
    # 未决 ask_user {key, at}
    pending_question: Optional[dict] = None
    # 中断计数 {count, last_at}
    interrupted: dict = field(default_factory=dict)
    # 漂移记录 {files: [...], note}
    drift: dict = field(default_factory=dict)

    _DICT_KEYS = ("repo", "cursor", "anchor", "chain", "stack", "knowledge",
                  "brief", "coverage", "accounting", "report", "interrupted", "drift")
    _LIST_KEYS = ("candidates", "submissions")

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "repo": dict(self.repo),
            "target": self.target,
            "phase": self.phase,
            "cursor": dict(self.cursor),
            "anchor": dict(self.anchor),
            "chain": dict(self.chain),
            "stack": dict(self.stack),
            "knowledge": dict(self.knowledge),
            "brief": dict(self.brief),
            "candidates": list(self.candidates),
            "coverage": dict(self.coverage),
            "accounting": dict(self.accounting),
            "report": dict(self.report),
            "submissions": list(self.submissions),
            "pending_question": self.pending_question,
            "interrupted": dict(self.interrupted),
            "drift": dict(self.drift),
        }

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "State":
        """由 raw dict 构造; 缺失键填默认值, 类型不符的键归一为空容器。"""
        if not data:
            return cls()
        known = cls().to_dict()
        kwargs: dict = {}
        for key, default in known.items():
            if key not in data:
                continue
            value = data[key]
            if key in cls._DICT_KEYS:
                kwargs[key] = dict(value) if isinstance(value, dict) else {}
            elif key in cls._LIST_KEYS:
                kwargs[key] = list(value) if isinstance(value, list) else []
            else:
                kwargs[key] = value
        kwargs["cursor"] = _merge_cursor(kwargs.get("cursor") or {})
        kwargs["accounting"] = _merge_accounting(kwargs.get("accounting") or {})
        kwargs["phase"] = str(kwargs.get("phase") or "locate")
        return cls(**kwargs)

    @property
    def is_done(self) -> bool:
        return self.phase in ("done", "aborted")


def _merge_cursor(raw: dict) -> dict:
    """cursor 补齐缺省键(旧状态缺键时路由器免查)。"""
    merged = _default_cursor()
    merged.update(raw)
    return merged


def _merge_accounting(raw: dict) -> dict:
    merged = _default_accounting()
    merged.update(raw)
    return merged
