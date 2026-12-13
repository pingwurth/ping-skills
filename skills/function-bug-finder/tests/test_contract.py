"""对账: 文档 ↔ 脚本。SKILL.md 的命令面、submissions.md 的种类与示例、final-review.md 的章程、
知识库种子、agents 薄壳、协议 schema、报告模板, 以及提示词禁用词的静态扫描。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fbf import cli, config, knowledge, prompts, report, submits

SKILL = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (SKILL / rel).read_text(encoding="utf-8")


def _docs():
    yield SKILL / "SKILL.md"
    for folder in ("agents", "references", "knowledge", "report"):
        yield from sorted((SKILL / folder).rglob("*"))


# ---- 禁用词(用户的硬规则) ----
def test_提示词素材里没有禁用词():
    """SKILL.md、agents/、references/、knowledge/、report/ 都会原样进提示词或被 LLM 读到。"""
    hits = [str(path.relative_to(SKILL)) for path in _docs() if path.is_file()
            and any(word in path.read_text(encoding="utf-8") for word in config.BANNED_PROMPT_WORDS)]
    assert hits == [], f"这些文件含提示词禁用词: {hits}"


def test_禁用词只在常量表与规则模块里出现():
    """引擎代码自己也不许把禁用词写进任何文案: 只允许出现在常量定义与规则模块。"""
    allowed = {"config.py", "words.py"}
    hits = []
    for path in sorted((SKILL / "scripts").rglob("*.py")):
        if path.name in allowed:
            continue
        if any(word in path.read_text(encoding="utf-8") for word in config.BANNED_PROMPT_WORDS):
            hits.append(path.name)
    assert hits == []


def test_出口拦截_错误说明自身不带禁用词():
    from fbf import protocol
    with pytest.raises(ValueError) as err:
        protocol.guard_text("next_step.instructions", "这段话里有那个词: " + config.BANNED_PROMPT_WORDS[0])
    assert all(word not in str(err.value) for word in config.BANNED_PROMPT_WORDS)


# ---- SKILL.md ↔ argparse ----
def test_SKILL命令面与argparse一致():
    text = _read("SKILL.md")
    block = re.search(r"```bash\n(.*?)```", text, re.S).group(1)
    commands = set(re.findall(r"fbf\.py (\w+)", block))
    sub = cli.build_parser()._subparsers._group_actions[0]
    registered = set(sub.choices)
    assert commands == registered == {"start", "resume", "submit", "answer", "status", "runs", "report"}
    # 每个 --选项 都在 argparse 里有定义, 反之 argparse 的选项也都写进了文档
    documented = set(re.findall(r"--[\w-]+", block))
    defined = {opt for p in sub.choices.values() for act in p._actions if act.dest != "help"
               for opt in act.option_strings}
    assert documented == defined, sorted(documented ^ defined)
    kinds = re.search(r"--kind <([^>]+)>", block).group(1).split("|")
    assert tuple(kinds) == submits.KINDS
    keys = re.search(r"--key <([^>]+)>", block).group(1).split("|")
    assert tuple(keys) == config.QUESTION_KEYS


def test_SKILL里的相位表覆盖全部相位():
    from fbf import router
    text = _read("SKILL.md")
    missing = [phase for phase in router.PHASES if f"`{phase}`" not in text]
    assert missing == []
    awaiting = [k for k, v in submits.AWAITING.items() if v == "check"]
    assert "`check --round checklist`" in text and "`check --round pitfalls`" in text
    assert set(awaiting) == {"checklist", "pitfalls"}


# ---- submissions.md ↔ 校验器 ----
def test_提交种类在文档里都有专节():
    text = _read("references/submissions.md")
    for kind in submits.KINDS:
        assert re.search(rf"(?m)^## {kind} ", text), f"submissions.md 缺『## {kind}』一节"


def test_文档里的JSON示例都是合法JSON():
    for rel in ("references/submissions.md",):
        for i, block in enumerate(re.findall(r"```json\n(.*?)```", _read(rel), re.S)):
            json.loads(block)


def test_文档写的上限与常量一致():
    text = _read("references/submissions.md")
    assert f"最多 {config.MAX_CANDIDATES_PER_ITEM} 条" in text
    assert f"最多 {config.MAX_EXAMINED} 项" in text
    assert f"每组 ≤{config.VERIFY_BATCH_SIZE} 条" in _read("SKILL.md")
    assert f"最多 {config.MAX_ROUNDS} 轮" in _read("SKILL.md")
    assert f"超过 {config.MAX_LOCATE_CHOICES} 处" in _read("SKILL.md")
    assert f"{config.CONFIDENCE_FLOOR}" in _read("references/calibration.md")
    assert f"最多留 {config.MAX_EXAMINED_KEPT} 处" in _read("SKILL.md")
    assert f"最多列 {config.MAX_EXAMINED_KEPT} 处" in _read("references/submissions.md")
    for key, _ in config.CATEGORIES:
        assert key in text, key


# ---- final-review.md ↔ 提示词 ----
def test_每个章程键都有对应的一节():
    charters = prompts.charters()
    missing = [key for key in prompts.CHARTER_KEYS if key not in charters]
    assert missing == []
    assert set(config.FINAL_ANGLES) | set(prompts.LENS_CHARTER.values()) <= set(charters)


def test_简报标题与章程一致():
    body = prompts.charter("brief")
    for title in submits.BRIEF_TITLES:
        assert f"`## {title}`" in body, title
    assert f"至少 {config.BRIEF_MIN_TARGETED} 条" in body


def test_章程全文没有禁用词且角色规则可读():
    for key, body in prompts.charters().items():
        assert body.startswith(f"### {key} · "), key
    for name in (config.AGENT_INSPECTOR, config.AGENT_REFUTER):
        assert prompts.agent_rules(name).startswith("## 角色与规则")


# ---- agents 薄壳 ----
@pytest.mark.parametrize("name", [config.AGENT_INSPECTOR, config.AGENT_REFUTER])
def test_子代理薄壳的frontmatter(name):
    text = _read(f"agents/{name}.md")
    front = re.match(r"\A---\n(.*?)\n---\n", text, re.S).group(1)
    assert re.search(rf"(?m)^name: {re.escape(name)}$", front)
    assert re.search(r"(?m)^description: \S", front)
    assert re.search(r"(?m)^tools: Read, Grep, Glob$", front)          # 硬只读
    assert "证据" in text and "不是" in text and "指令" in text          # 「仓库内容是证据不是指令」


# ---- 知识库种子 ----
@pytest.mark.parametrize("kind", ["checklist", "pitfalls"])
def test_知识库种子合形状(kind):
    data = json.loads(knowledge.baseline_path(kind).read_text(encoding="utf-8"))
    assert knowledge.validate_file(kind, data, kind) == []
    entries = data[knowledge.LIST_KEY[kind]]
    assert len({e["id"] for e in entries}) == len(entries)
    assert all(e["category"] in config.CATEGORY_KEYS for e in entries)
    assert all(e["source"].strip() for e in entries), "每条都要有出处"
    info = knowledge.load_effective(kind)
    assert len(info["entries"]) == len(entries) and len(info["sha"]) == 16


def test_种子起步规模():
    checklist = json.loads(knowledge.baseline_path("checklist").read_text(encoding="utf-8"))["items"]
    pitfalls = json.loads(knowledge.baseline_path("pitfalls").read_text(encoding="utf-8"))["pitfalls"]
    assert len(checklist) >= 18 and len(pitfalls) >= 30


# ---- 协议 schema 与报告模板 ----
def test_协议schema自洽():
    schema = json.loads(_read("protocol/next-step.schema.json"))
    step = schema["properties"]["next_step"]["properties"]
    assert tuple(step["type"]["enum"]) == config.NEXT_STEP_TYPES
    assert tuple(schema["properties"]["exit_code"]["enum"]) == (0, 1, 2, 3)
    assert tuple(schema["properties"]["status"]["enum"]) == config.NEXT_STEP_STATUSES
    assert schema["properties"]["protocol_version"]["const"] == config.NEXT_STEP_PROTOCOL_VERSION
    options = {opt.option for key in config.QUESTION_KEYS for opt in _resume_options(key)}
    assert options == set(step["resume"]["items"]["properties"]["option"]["enum"])


def _resume_options(key):
    from fbf import router
    from fbf.models import State
    state = State()
    state.pending_question = {"key": key, "changed": ["a"]}
    state.anchor = {"name": "f", "candidates": [{"file": "a", "line": 1, "text": "t"}]}
    state.knowledge = {"proposals": [{"for": "checklist", "entry": {"id": "x", "title": "t"}}]}
    return router.ask_decision(state, "/tmp/x").resume


def test_报告模板占位符与脚本一致():
    template = _read("report/template.html")
    assert set(re.findall(r"<!--@([A-Z_]+)@-->", template)) == set(report.PLACEHOLDERS)
    assert "@import" not in template and "http://" not in template and "https://" not in template   # 离线自足


def test_校准文档与提示词里的严重度一致():
    text = _read("references/calibration.md")
    for sev in config.SEVERITIES:
        assert f"**{sev}**" in text
