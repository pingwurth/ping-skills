"""门禁语料：别的模型在独立评估里真实写出的文档，以及在这些文档上的变异矩阵。

新门禁上线前的自查落在这里（评分复盘时两处误报都是上线后才发现的）：
- REAL_DOCS 上必须零 FAIL 零 WARN——真实写法不该被拦；
- 加一条门禁，就在 MUTATIONS 里加一条「真实文档上的应拦变异」，证明它抓得住。
语料原样保存自 glm-5.2 与 qwen4-max 的无头评估（tests/eval/）：有单文档模式的，也有需求分析 + 详细设计 + ADR 的。
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from dd import gates

REAL_DOCS = sorted((Path(__file__).parent / "fixtures" / "real_docs").iterdir())


def _materialize(tmp_path: Path, case: Path) -> tuple[Path, dict, str]:
    """把语料铺成一个目标仓库：台账回到「设计文档待确认」（full 模式的需求分析保持已确认，指纹按语料重算），
    设计文档状态行改回 Draft。"""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".gitignore").write_text("docs/agentspace/\n", encoding="utf-8")
    led = json.loads((case / "ledger.json").read_text(encoding="utf-8"))
    keep_confirmed = set()      # full 模式：需求分析保持已确认，设计文档回到待确认
    for key, d in led["docs"].items():
        if key == "analysis" and led.get("mode", "full") == "full" and (case / Path(d["path"]).name).is_file():
            keep_confirmed.add(key)
            continue
        d.update(status="draft", sha256=None, confirmed_at=None, because=None)
    led["phase"] = "design-doc"
    slug = led["project"]["feature"]
    art = repo / "docs" / "agentspace" / "design-doc-writer"
    (art / "features").mkdir(parents=True)
    (art / "active").write_text(slug + "\n", encoding="utf-8")
    # 台账登记的每份文档，语料目录里有就落到位（状态行改回 Draft）；ADR 原样放进台账登记的目录
    for key, d in led["docs"].items():
        src = case / Path(d["path"]).name
        if not src.is_file():
            continue
        text = src.read_text(encoding="utf-8")
        if key not in keep_confirmed:
            text = text.replace("状态: Confirmed", "状态: Draft")
        (repo / d["path"]).parent.mkdir(parents=True, exist_ok=True)
        (repo / d["path"]).write_text(text, encoding="utf-8")
        if key in keep_confirmed:
            d["sha256"] = gates._content_fingerprint(text.splitlines())
    adr_dir = repo / led.get("adrs_dir", "docs/adr")
    for src in sorted(case.glob("[0-9][0-9][0-9][0-9]-*.md")):
        adr_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, adr_dir / src.name)
    (art / "features" / f"{slug}.json").write_text(json.dumps(led, ensure_ascii=False), encoding="utf-8")
    text = (repo / led["docs"]["design"]["path"]).read_text(encoding="utf-8")
    return repo, led, text


def _enabled(led: dict, sid: str) -> bool:
    return any(s["id"] == sid and s["doc"] == "design" and s["enabled"] for s in led["manifest"]["sections"])


def _codes(env: dict, level: str | None = None) -> list[str]:
    return [i["code"] for i in env["items"] if level is None or i["level"] == level]


def _write(repo: Path, led: dict, text: str) -> None:
    p = repo / led["docs"]["design"]["path"]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _check(dd, repo: Path, led: dict, text: str) -> dict:
    _write(repo, led, text)
    code, out = dd("check", "--json", "--doc", "all", cwd=repo)
    env = json.loads(out)
    assert env["exit"] == code
    return env


# ---------- 变异：每条都是真实文档上「写错了会是什么样」 ----------


def _m_tc_dangling(text, led):
    new, n = re.subn(r"(\| TC-\d+ \|[^\n]*\|)[^|\n]+(\|\s*)$", r"\1不存在的章节\2", text, count=1, flags=re.M)
    return (new, "tc-section-dangling", "FAIL") if n else None


def _m_kafka_node(text, led):
    if not _enabled(led, "core-logic") or "Kafka" in text:
        return None
    return (text.replace("## 核心逻辑说明",
                         "## 核心逻辑说明\n\n```mermaid\nflowchart TD\n    A[服务] --> K[(Kafka)]\n```", 1),
            "net-call-unlisted", "FAIL")


def _m_skeleton(text, led):
    if not _enabled(led, "nonfunc"):
        return None
    m = re.search(r"(## 非功能性设计\n)(.*?)(?=\n## |\Z)", text, re.S)
    return (text[:m.end(1)] + "\n（容量按 QPS / 行数 / 存储增长估量级）\n\n**安全**：（鉴权 / 越权 / 敏感数据）\n"
            + text[m.end(2):], "section-skeleton", "FAIL")


def _m_drop_decision_row(text, led):
    """删掉一条决策索引行：这条问题的编号在文档里只出现这一次。"""
    for q in led["questions"]:
        if q["status"] != "answered":
            continue
        pat = rf"(?<![A-Za-z0-9]){re.escape(q['id'])}(?![A-Za-z0-9])"
        rows = [l for l in text.splitlines(keepends=True) if re.search(pat, l) and l.strip().startswith("|")]
        if len(re.findall(pat, text)) == 1 and rows:
            return (text.replace(rows[0], "", 1), "decision-coverage", "FAIL")
    return None


def _m_fabricated_row(text, led):
    if "Q999" in {q["id"] for q in led["questions"]}:
        return None
    lines = text.splitlines(keepends=True)
    idx = max(i for i, l in enumerate(lines) if l.startswith("|"))
    lines.insert(idx + 1, "| — | 编造的决策 | Q999 |\n")
    return "".join(lines), "decision-dangling", "FAIL"


def _m_placeholder(text, led):
    return text + "\n<特性名>\n", "placeholder", "FAIL"


def _m_unresolved(text, led):
    return text + "\n[未决:Q001]\n", "unresolved-marker", "FAIL"


def _m_fence(text, led):
    lines = text.splitlines(keepends=True)
    idx = max(i for i, l in enumerate(lines) if l.strip() == "```")
    del lines[idx]
    return "".join(lines), "fence-imbalance", "FAIL"


def _m_fidelity(text, led):
    """把用户改过的决策（答案 ≠ 推荐）在文档里写回推荐答案。"""
    for q in led["questions"]:
        ans, rec = q["answer"].strip(), q["recommendation"].strip()
        if q["status"] != "answered" or ans == rec or ans.startswith("按推荐"):
            continue
        norm = lambda s: {s[i:i + 2] for i in range(len(s) - 1)}  # noqa: E731
        grams = [norm(re.sub(r"[\W_]+", "", s.lower())) for s in (ans, rec)]
        if grams[0] & grams[1] and len(grams[0] & grams[1]) / len(grams[0] | grams[1]) >= 0.15:
            continue  # 答案和推荐本来就大同小异，写回推荐也看不出差别，这条变异不成立
        pat = rf"(?<![A-Za-z0-9]){re.escape(q['id'])}(?![A-Za-z0-9])"
        for line in text.splitlines(keepends=True):
            cells = line.strip().strip("|").split("|")
            if not line.strip().startswith("|") or not any(re.search(pat, c) for c in cells) or len(cells) < 3:
                continue
            # 决策文本在哪一列因表而异（决策表在编号右边第二格，索引在编号左边）：
            # 挑这一行里与答案最像的那一格，换成推荐答案
            def grams(s):
                s = re.sub(r"[\W_]+", "", s.lower())
                return {s[i:i + 2] for i in range(len(s) - 1)}
            want = grams(ans)
            at = next(k for k, c in enumerate(cells) if re.search(pat, c))
            cand = [(len(grams(c) & want), k) for k, c in enumerate(cells) if k != at]
            if not cand or max(cand)[0] == 0:
                continue
            target = cells[max(cand)[1]]
            flipped = line.replace(target, f" {rec} ", 1)
            if flipped == line:
                continue
            return (text.replace(line, flipped, 1), "decision-fidelity", "WARN")
    return None


def _m_state(text, led):
    if not ("枚举名" in text and "码值" in text):
        return None
    return (text + "\n```mermaid\nstateDiagram-v2\n    [*] --> PENDING\n    PENDING --> MYSTERY_STATE\n```\n",
            "state-code-mismatch", "WARN")


def _m_er(text, led):
    if "erDiagram" not in text or not _enabled(led, "db"):
        return None
    return (text.replace("## 数据库设计", "## 数据库设计\n\n**t_orphan_table**\n\n| 列 | 类型 |\n|---|---|\n| id | BIGINT |\n", 1),
            "er-table-missing", "WARN")


MUTATIONS = [
    ("TDD 用例指向不存在的章节", _m_tc_dangling),
    ("图里多了一个没登记的 Kafka", _m_kafka_node),
    ("章节只剩模板指引", _m_skeleton),
    ("删掉一条决策索引行", _m_drop_decision_row),
    ("编造一行没问过的决策", _m_fabricated_row),
    ("留下尖括号占位", _m_placeholder),
    ("留下未决标记", _m_unresolved),
    ("删掉一个闭合围栏", _m_fence),
    ("把用户的改推荐写回推荐答案", _m_fidelity),
    ("状态图多了一个码值表里没有的状态", _m_state),
    ("定义了一张没进 ER 图的表", _m_er),
]


@pytest.mark.parametrize("case", REAL_DOCS, ids=[c.name for c in REAL_DOCS])
def test_real_docs_from_other_models_pass_every_gate(dd, tmp_path, case):
    repo, led, text = _materialize(tmp_path, case)
    env = _check(dd, repo, led, text)
    assert env["exit"] == 0, env["human"]
    assert _codes(env, "FAIL") == [] and _codes(env, "WARN") == [], [(i["code"], i["msg"]) for i in env["items"]]


@pytest.mark.parametrize("mutation", MUTATIONS, ids=[m[0] for m in MUTATIONS])
@pytest.mark.parametrize("case", REAL_DOCS, ids=[c.name for c in REAL_DOCS])
def test_mutations_of_real_docs_are_caught(dd, tmp_path, case, mutation):
    repo, led, text = _materialize(tmp_path, case)
    hit = mutation[1](text, led)
    if hit is None:      # 这份文档没有可变异的落点（比如没有状态图）；别的语料或单元测试覆盖
        pytest.skip(f"{case.name} 不适用：{mutation[0]}")
    new_text, code, level = hit
    assert new_text != text, mutation[0]
    env = _check(dd, repo, led, new_text)
    assert code in _codes(env, level), (mutation[0], env["human"])
    assert env["exit"] == (1 if level == "FAIL" else 0), (mutation[0], env["human"])
