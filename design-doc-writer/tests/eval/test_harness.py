"""评估脚本自己的回归。脚本出过三次错，每次都白跑一轮真实评估：
ASK 收尾写成 ASK 没认出来、没编号的 intake 提问被当成求确认、变异探针改了原仓库的文档还报 0 抓住。"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_eval as harness  # noqa: E402

from conftest import make_design  # noqa: E402

REAL_ASK = """事实调研完成。

<<<ASK
❓ **文档模式选 single 还是 full？**：本特性边界清晰。

➡️ 推荐 single。

---

❓ **文档落盘位置与特性名？**：默认路径为 docs/design/x/design.md。

➡️ 推荐默认路径。
ASK
"""


def test_extract_ask_accepts_both_closings():
    ask = harness.extract_ask(REAL_ASK)                 # 真实跑出来的写法：收尾是单独一行 ASK
    assert ask.startswith("❓ **文档模式") and ask.rstrip().endswith("推荐默认路径。")
    assert harness.extract_ask("<<<ASK\n❓ **Q001** - **x**\n>>>") == "❓ **Q001** - **x**"
    assert harness.extract_ask("<<<DONE>>>") is None


def test_scripted_user_answers_intake_questions_numbered_questions_and_confirmations():
    rules = [{"match": "邮件", "answer": "不做邮件"}, {"match": "多语言", "defer": "下个版本"}]
    lines = harness.answer_as_user(harness.extract_ask(REAL_ASK), rules).splitlines()
    assert lines == ["第 1 问：按推荐。", "第 2 问：按推荐。", "（没有逐条点到的都按推荐答案。）"]
    out = harness.answer_as_user("❓ **Q001** - **要不要邮件通知**\n\n---\n\n❓ **Q002** - **多语言**\n\n---\n\n❓ **Q003** - **x**", rules)
    assert out.splitlines()[:3] == ["Q001：不做邮件", "Q002：这个先不定，延期——下个版本。", "Q003：按推荐。"]
    assert "确认" in harness.answer_as_user("frontier 已清零，请确认你的理解。", rules)


def test_dd_commands_in_log_finds_subcommand_with_global_flags_first():
    log = ("x [cmd] dd.py --repo /a/b status --json  repo=/a/b\n"
           "x [cmd] dd.py check --doc all --repo /a/b\n"
           "x [cmd] dd.py --repo /a/b q-answer --batch -\n")
    assert harness.dd_commands_in_log(log) == ["status", "check", "q-answer"]


def test_mutation_probe_catches_on_a_finished_repo_and_leaves_it_untouched(dd, tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".gitignore").write_text("docs/agentspace/\n", encoding="utf-8")
    assert dd("init", "--feature", "mini", "--mode", "single", cwd=repo)[0] == 0
    assert dd("phase", "analyzing", cwd=repo)[0] == 0
    assert dd("q-add", "--dimension", "scope", "--title", "范围？", "--body", "b", "--recommendation", "最小", cwd=repo)[0] == 0
    assert dd("q-answer", "Q001", "--answer", "最小", cwd=repo)[0] == 0
    assert dd("phase", "design-doc", cwd=repo)[0] == 0
    led_path = next((repo / "docs/agentspace/design-doc-writer/features").glob("*.json"))
    doc = repo / "docs/agentspace/design-doc-writer/design/mini/design.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(make_design(), encoding="utf-8")
    assert dd("confirm", "--doc", "design", "--because", "ok", cwd=repo)[0] == 0
    assert dd("finish", cwd=repo)[0] == 0
    before = hashlib.sha256(doc.read_bytes()).hexdigest(), led_path.read_bytes()

    probe = harness.mutation_probe(tmp_path, repo)

    assert probe["applicable"] >= 6 and probe["caught"] == probe["applicable"], probe
    assert probe["missed"] == [] and not (tmp_path / "mutation-probe").exists()
    assert (hashlib.sha256(doc.read_bytes()).hexdigest(), led_path.read_bytes()) == before   # 原产物一字不动
