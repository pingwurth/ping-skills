"""模板一致性：references/doc-templates.md 的 H2 与 dd.py MANIFEST_DEFAULTS 同文，防漂移；
骨架与完整范例（references/example.md）原样过得了自己的门禁。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import dd as ddmod
from conftest import write_doc

TEMPLATES = Path(__file__).resolve().parent.parent / "references" / "doc-templates.md"
EXAMPLE = TEMPLATES.parent / "example.md"

_SKELETON_RE = re.compile(r"^````markdown\n(.*?)^````$\n", re.M | re.S)
_H2_RE = re.compile(r"^##\s+(.+?)\s*$")


def _skeleton_h2s(text: str, h1_marker: str) -> list[str]:
    """提取指定骨架（按 H1 标志区分）围栏外的 H2 标题。

    骨架用四反引号围栏承载、内含 ```mermaid 等内层围栏——内层围栏里的
    行不算标题（与 dd.py 门禁同口径）。
    """
    h2s: list[str] = []
    for m in _SKELETON_RE.finditer(text):
        block = m.group(1)
        first = next((l for l in block.splitlines() if l.strip()), "")
        if h1_marker not in first:
            continue
        inside = False
        for line in block.splitlines():
            s = line.strip()
            if s.startswith("```"):
                inside = not inside
            elif not inside:
                hm = _H2_RE.match(line)
                if hm:
                    h2s.append(hm.group(1))
    return h2s


def test_template_skeletons_match_manifest_both_ways():
    """双向集合锁（F2）：骨架 H2 ↔ MANIFEST_DEFAULTS 一致。

    旧版单向子串锁（"## x" in text）被 H3 `### x` 满足——模板新增/重构
    章节为 H3 会静默漏出清单与门禁的约束。
    """
    text = TEMPLATES.read_text(encoding="utf-8")
    for doc_key, marker in (("analysis", "需求分析"), ("design", "详细设计")):
        skeleton = set(_skeleton_h2s(text, marker))
        manifest = {t for d, _s, t, _e in ddmod.MANIFEST_DEFAULTS if d == doc_key}
        assert skeleton == manifest, (
            f"{doc_key} 骨架与 MANIFEST_DEFAULTS 漂移："
            f"模板多出 {sorted(skeleton - manifest)} / 清单多出 {sorted(manifest - skeleton)}")


def test_manifest_titles_appear_as_real_h2_not_h3():
    """清单标题在模板中必须是真 H2（H3 不满足章节门禁的标题匹配）。"""
    text = TEMPLATES.read_text(encoding="utf-8")
    for _, _, title, _ in ddmod.MANIFEST_DEFAULTS:
        assert re.search(rf"^## {re.escape(title)}\s*$", text, re.M), \
            f"标题「{title}」未以 H2 形式出现在模板中"


def test_manifest_ids_unique_and_shapes_cover_all_sections():
    ids = [sid for _, sid, _, _ in ddmod.MANIFEST_DEFAULTS]
    assert len(ids) == len(set(ids))
    for shape, preset in ddmod.SHAPE_PRESETS.items():
        unknown = set(preset) - set(ids)
        assert not unknown, f"shape={shape} 预置引用未知章节：{unknown}"


def test_dimensions_enumeration_stable():
    """SKILL.md 命令速查中的 dimension 枚举与 dd.py 一致。"""
    skill_md = (Path(__file__).resolve().parent.parent / "SKILL.md").read_text(encoding="utf-8")
    for dim in ddmod.DIMENSIONS:
        assert f"`{dim}`" in skill_md, f"SKILL.md 缺 dimension `{dim}`"


def test_placeholder_words_absent_in_templates():
    """模板自身不含占位符禁词（避免 LLM 照抄进文档触发门禁）。

    例外是骨架刻意留的「落笔时必须替换」位：`……`、H1 的 `<特性名>`、H3 的 `<子域 N：…>`——
    门禁同样禁它们（doc-templates.md 的承诺由此兑现），照抄会被 FAIL。
    """
    text = TEMPLATES.read_text(encoding="utf-8")
    deliberate = ("……", "<特性名>", "<子域 N")
    hits = [p for p in ddmod.PLACEHOLDERS if p not in deliberate and p in text]
    assert not hits, f"模板含占位符禁词，会被照抄：{hits}"
    for p in deliberate:
        assert p.rstrip(" N") in text, f"骨架应保留刻意占位 {p}"


def _boot_single_with_adr(dd, shape: str = "api") -> None:
    """single 模式进到 design-doc：Q001 挂 ADR-0001，Q002 是设计问题（骨架索引里的两行）。"""
    assert dd("init", "--feature", "tpl", "--shape", shape, "--mode", "single")[0] == 0
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--dimension", "scope", "--title", "范围？", "--body", "b",
              "--recommendation", "最小")[0] == 0
    assert dd("q-add", "--dimension", "data-model", "--title", "独立建表？", "--body", "b",
              "--recommendation", "独立", "--stage", "design")[0] == 0
    assert dd("q-answer", "Q001", "--answer", "最小", "--adr", "--adr-slug", "async-export")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "独立")[0] == 0
    assert dd("phase", "design-doc")[0] == 0


@pytest.mark.parametrize("shape", ["web", "api", "backend", "library"])
def test_design_skeleton_passes_its_own_gate(dd, repo, shape):
    """doc-templates.md 的设计骨架原样就是一份合法文档：任何 shape 下都零 FAIL、零 WARN。
    只做骨架自己声明的替换——H1 的 `<特性名>` 与 H3 的 `<子域 N：如 …>`。
    改骨架的示例行（比如动了网络调用清单）而没同步图，这里会先红。"""
    skeleton = next(b for b in _SKELETON_RE.findall(TEMPLATES.read_text(encoding="utf-8"))
                    if "详细设计" in b.splitlines()[0])
    skeleton = re.sub(r"### <子域 \d：如 (.+)>", r"### \1", skeleton).replace("<特性名>", "订单导出")
    _boot_single_with_adr(dd, shape)
    adr_dir = repo / "docs" / "agentspace" / "design-doc-writer" / "adr"
    adr_dir.mkdir(parents=True, exist_ok=True)
    (adr_dir / "0001-async-export.md").write_text("# 导出走异步任务\n\n一段说明。\n",
                                                  encoding="utf-8")
    write_doc(repo, skeleton, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "[WARN]" not in out, out


def test_example_docs_pass_gates_end_to_end(dd, repo, tmp_path):
    """references/example.md 的两份文档 + ADR 走完 full 模式全流程：零 FAIL、零 WARN。"""
    analysis_doc, design_doc, adr_doc = _SKELETON_RE.findall(EXAMPLE.read_text(encoding="utf-8"))
    qs = tmp_path / "questions.json"
    qs.write_text(json.dumps([
        {"dimension": "technical", "title": "同步导出还是异步任务", "body": "b", "recommendation": "异步任务"},
        {"dimension": "scope", "title": "本期支持哪些格式", "body": "b", "recommendation": "仅 CSV"},
        {"dimension": "scope", "title": "Excel / PDF 要不要做", "body": "b", "recommendation": "裁出本期"},
        {"dimension": "edge", "title": "导出文件保留多久", "body": "b", "recommendation": "24 小时"},
        {"dimension": "technical", "title": "任务领取复用 JobRunner 还是新队列", "body": "b",
         "recommendation": "复用", "stage": "design"},
        {"dimension": "data-model", "title": "任务表独立还是复用通用任务表", "body": "b",
         "recommendation": "独立建表", "stage": "design"},
    ], ensure_ascii=False), encoding="utf-8")
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(
        [{"id": "Q001", "answer": "异步任务", "adr": True, "adr_slug": "async-export"}]
        + [{"id": f"Q00{i}", "answer": "按推荐"} for i in range(2, 7)]), encoding="utf-8")
    assert dd("init", "--feature", "order-export", "--shape", "api")[0] == 0
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--batch", qs)[0] == 0
    assert dd("q-answer", "--batch", answers)[0] == 0
    adr_dir = repo / "docs" / "agentspace" / "design-doc-writer" / "adr"
    adr_dir.mkdir(parents=True, exist_ok=True)
    (adr_dir / "0001-async-export.md").write_text(adr_doc, encoding="utf-8")
    assert dd("phase", "analysis-doc")[0] == 0
    write_doc(repo, analysis_doc)
    code, out = dd("check", "--doc", "analysis")
    assert code == 0 and "[WARN]" not in out, out
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    assert dd("phase", "design-grilling")[0] == 0
    assert dd("phase", "design-doc")[0] == 0
    write_doc(repo, design_doc, analysis=False)
    code, out = dd("check", "--doc", "all")
    assert code == 0 and "[WARN]" not in out, out
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    assert dd("finish")[0] == 0


def test_every_gate_code_is_documented_in_quick_reference():
    """脚本里出现的每个门禁码都要在 doc-templates.md 的「check 门禁码速查」里有解释（防两处漂移）。"""
    import ast

    pkg = Path(ddmod.__file__).parent
    codes: set[str] = set()
    for mod in pkg.glob("*.py"):
        for node in ast.walk(ast.parse(mod.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Item"
                    and node.args and len(node.args) >= 2):
                level, code = node.args[0], node.args[1]   # 只锁 FAIL / WARN；PASS 码是给结论用的
                if (isinstance(level, ast.Constant) and level.value in ("FAIL", "WARN")
                        and isinstance(code, ast.Constant)):
                    codes.add(code.value)
    assert len(codes) >= 25
    table = TEMPLATES.read_text(encoding="utf-8").split("## check 门禁码速查", 1)[1]
    for code in sorted(codes):
        assert f"`{code}`" in table, f"门禁码 {code} 没写进速查表"
