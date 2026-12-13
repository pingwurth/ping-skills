"""2026-12-06 第六轮 max 复审的 17 条回修，每条一个用例（编号同 docs/code-review/2026-12-06-sixth-review-max.md）。

依赖真工具的用例在工具缺失时 skip；其余在进程内直接调 sk.py 的函数，外部命令一律用假的 node / ArchUnit 输出。
"""
from __future__ import annotations

import inspect
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import sk as skm
from conftest import PLAN, RULES, SKELETON, boot, needs_checkstyle, needs_eslint, write
from test_review_fixes import _on_path

JAVA = "src/main/java/com/demo"
PASS, FAIL, SKIPPED, ERROR = skm.PASS, skm.FAIL, skm.SKIPPED, skm.ERROR
CR = "\r"          # 孤 CR：后面不跟 \n 才算（跟了就是 CRLF）


def _commit_all(repo):
    """把现在的内容提交掉：之后改文件才有「相对 HEAD 的新增行」可用。"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)


def _put(path, text):
    """按原样写盘（行尾不翻译）：造孤 CR 这类样本时，\\r 后面不能被 Python 翻译掉。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return path


# ==================== important ====================


@needs_eslint
def test_W1_lone_cr_makes_rules_gate_drop_the_line_filter_for_eslint(repo):
    """孤 CR：ESLint 的行号比 git 多一，这个文件不按行过滤——历史行上的硬发现照报，不被吞成「PASS（0 条）」。"""
    _put(repo / "src/a.ts", "// head\rX\nexport function bad(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
                            "  throw new Error('TODO')\n}\n")
    _commit_all(repo)
    _put(repo / "src/a.ts", "// head\rX\nexport function bad(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
                            "  throw new Error('TODO')\n}\n// 登记一个入口\n")
    g = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/a.ts", "action": "modify"}])
    assert g.status == FAIL and any(i.rule == "SRP-4" for i in g.items), (g.status, g.note, g.items)


@needs_checkstyle
def test_W1_lone_cr_makes_rules_gate_drop_the_line_filter_for_checkstyle(repo):
    """Checkstyle 同样把孤 CR 当换行：历史行上的 7 参数方法照报。"""
    body = "package com.x;\n\r/** A。 */\nclass A {\n\n    /** m。 */\n    void m(int a, int b, int c, int d, int e, int f, int g) {\n    }\n}\n"
    _put(repo / "src/main/java/com/x/A.java", body)
    _commit_all(repo)
    _put(repo / "src/main/java/com/x/A.java", body + "\n")
    g = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/main/java/com/x/A.java", "action": "modify"}])
    assert g.status == FAIL and any(i.rule == "SRP-4" for i in g.items), (g.status, g.note, g.items)


def test_W2_engine_line_numbers_survive_a_lone_cr(repo):
    """文件读到的是原样字节（read_text 的通用换行会把孤 \\r 翻成 \\n）：新增行上的占位符照报、TODO 照进清单。"""
    _put(repo / "src/main/java/com/x/A.java", "package com.x;\n\nclass A {\n}\n")
    _commit_all(repo)
    assert skm._added_lines(repo, "src/main/java/com/x/A.java") is None      # 没改：对照
    _put(repo / "src/main/java/com/x/A.java", "package com.x;\n\rBASE\nclass A {\n    $TYPE$ x;\n}\n")
    assert skm._added_lines(repo, "src/main/java/com/x/A.java") == {2, 4}
    g = skm.shape_gate(repo, [{"path": "src/main/java/com/x/A.java", "action": "modify"}])
    assert g.status == FAIL and [(i.rule, i.line) for i in g.items] == [("SHAPE", 4)], (g.status, g.items)
    _put(repo / "src/main/java/com/x/A.java", "package com.x;\n\rBASE\nclass A {\n    // TODO t\n}\n")
    assert skm.collect_todos(repo, [{"path": "src/main/java/com/x/A.java", "action": "modify"}]) == [
        ("src/main/java/com/x/A.java", 4, "TODO t")]


def test_W3_binary_diff_means_cannot_filter_not_nothing_added(repo):
    """git 把文件判成二进制（任何位置有 NUL）：diff 没有 @@。这时说不出新增行，按整文件查，不是「一行没新增」。"""
    _put(repo / "src/main/java/com/x/A.java", "package com.x;\n\nclass A {\n}\n")
    _commit_all(repo)
    _put(repo / "src/main/java/com/x/A.java", "package com.x;\n\nclass A {\n\x00    $TYPE$ x;\x00\n}\n")
    assert skm._added_lines(repo, "src/main/java/com/x/A.java") is None
    g = skm.shape_gate(repo, [{"path": "src/main/java/com/x/A.java", "action": "modify"}])
    assert g.status == FAIL and "残留模板占位符 $TYPE$" in " ".join(i.msg for i in g.items), (g.status, g.items)
    _put(repo / "src/main/java/com/x/A.java", "package com.x;\n\nclass A {\n\x00    // TODO t\n\x00\n}\n")
    assert [t[1:] for t in skm.collect_todos(repo, [{"path": "src/main/java/com/x/A.java", "action": "modify"}])] == [(4, "TODO t")]


def test_W4_declaration_line_is_where_the_name_is_not_where_the_match_starts(repo):
    """包声明上面有空行、类声明上面有旧的注解行：声明本身是这次新增的就要查（行号按包名 / 类型名所在的行算）。"""
    src = _put(repo / "src/main/java/com/x/A.java", "/* header */\n\nimport x;\n")
    _commit_all(repo)
    _put(src, "/* header */\n\npackage com.wrong.pkg;\nimport x;\n")
    g = skm.shape_gate(repo, [{"path": "src/main/java/com/x/A.java", "action": "modify"}])
    assert g.status == FAIL and "package com.wrong.pkg 与所在目录不符" in " ".join(i.msg for i in g.items), (g.status, g.items)
    cls = _put(repo / "src/main/java/com/x/B.java", "package com.x;\n\n@Deprecated\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "b"], cwd=repo, check=True)
    _put(cls, "package com.x;\n\n@Deprecated\npublic class Other {\n}\n")
    g = skm.shape_gate(repo, [{"path": "src/main/java/com/x/B.java", "action": "modify"}])
    assert g.status == FAIL and "public 类型名 Other 与文件名 B.java 不符" in " ".join(i.msg for i in g.items), (g.status, g.items)


def test_W5_matchxpath_query_is_read_from_the_item_with_rule_level_fallback(tmp_path):
    """MatchXpath 的 query / message：项上、规矩级（覆盖或底层）哪一处有都行，渲染时项上优先；
    哪一处都没有才是写错（校验时点名，渲染时 SkError，不是 KeyError）。"""
    n = [0]
    def load(content):
        n[0] += 1
        p = tmp_path / f"o{n[0]}.json"
        p.write_text(json.dumps(content), encoding="utf-8")
        return skm.load_rules(str(p))
    item = {"name": "MatchXpath", "query": "//CLASS_DEF", "message": "m"}
    cfg = skm.render_checkstyle(load({"rules": {"DIP-1": {"java": {"checkstyle": [item]}}}}), "impl")
    assert '//CLASS_DEF' in cfg and 'value="DIP-1"' in cfg                    # 底层没有规矩级 query：项上的生效、不崩
    cfg = skm.render_checkstyle(load({"rules": {"SRP-6": {"java": {"checkstyle": [dict(item, query="//MY_QUERY")]}}}}), "impl")
    assert "//MY_QUERY" in cfg and "count(METHOD_DEF)" not in cfg              # 项上的覆盖底层规矩级的
    cfg = skm.render_checkstyle(load({"rules": {"OCP-1": {"java": {"checkstyle": ["MatchXpath"]}}}}), "impl")
    assert "LITERAL_INSTANCEOF" in cfg                                         # 光写模块名：用底层规矩级的 query
    with pytest.raises(skm.SkError) as e:
        load({"rules": {"DIP-1": {"java": {"checkstyle": ["MatchXpath"]}}}})
    assert "query" in e.value.msg and "DIP-1" in e.value.msg


def test_W6_repo_relative_roots_use_forward_separators(monkeypatch):
    """--listFiles 对账算包根时与 build_module 同一口径（分隔符归一成 /）：Windows 上 `web\\app` 才对得上 `web/app`。"""
    monkeypatch.setattr(skm.os, "sep", "\\")
    assert skm._slash(Path("/r/web\\app"), Path("/r")) == "web/app" and skm._slash(Path("/r"), Path("/r")) == "."
    assert re.search(r"root = _slash\(job\.cwd, repo\)", inspect.getsource(skm.compile_gate))


def test_W7_fenced_heading_does_not_end_the_header():
    """前言里围栏块内的 `## ` 不是二级标题：围栏后的状态行照常算。"""
    s = skm._design_status
    assert s("# 设计\n\n```markdown\n## 修订记录\n```\n\n状态: Draft\n") == "Draft"
    assert s("# 设计\n\n```\n## x\n```\n\n状态: Confirmed\n") == "Confirmed"
    assert s("# 设计\n\n## 正文\n\n```markdown\n## 修订记录\n```\n\n状态: Draft\n") == "未标注"   # 真标题之后的照旧不算


def test_W8_status_line_sharing_the_h1_line_is_not_swallowed():
    """H1 只到本行为止：同一 `\\n` 行里隔着 \\r、\\f、U+2028 的状态行跑不掉。"""
    s = skm._design_status
    for sep in ("\r", "\f", "\v", "\x85", " ", " "):
        assert s("# 标题" + sep + "状态: Draft\n") == "Draft", repr(sep)
    assert s("# 标题\r状态: Draft\r") == "Draft"          # 只有 CR 的行尾
    assert s("# 标题" + "\r" + "状态: Confirmed\n") == "Confirmed"


def test_W9_ts_override_shapes_are_validated(tmp_path):
    """ts 侧覆盖的形状：eslint / skeleton_severity 要是非空字符串，opts 是列表或对象；不再渲染时裸崩。"""
    n = [0]
    def load(ts):
        n[0] += 1
        p = tmp_path / f"t{n[0]}.json"
        p.write_text(json.dumps({"rules": {"SRP-1": {"ts": ts}}}), encoding="utf-8")
        return skm.load_rules(str(p))
    for bad in ({"eslint": None}, {"eslint": 5}, {"eslint": ""}, {"opts": 7}, {"skeleton_severity": []}):
        with pytest.raises(skm.SkError) as e:
            load(bad)
        assert "SRP-1" in e.value.msg, (bad, e.value.msg)
    r = load({"opts": {"skipBlankLines": True}})
    assert "max-lines-per-function" in skm.render_eslint(r, "impl", (".",))


def test_W10_top_level_override_values_must_match_the_shape_in_rules_json(tmp_path):
    """顶层 java / ts：值要与 rules.json 里同键同类型（列表里每一项都是非空字符串）；标量不再被逐字符渲染。"""
    n = [0]
    def load(ov):
        n[0] += 1
        p = tmp_path / f"j{n[0]}.json"
        p.write_text(json.dumps(ov), encoding="utf-8")
        return skm.load_rules(str(p))
    for bad, key in (({"java": {"controller_annotations": "@RestController"}}, "controller_annotations"),
                     ({"java": {"impl_suffix": ["Impl"]}}, "impl_suffix"),
                     ({"ts": {"view_globs": "src/views/**"}}, "view_globs"),
                     ({"ts": {"view_globs": ["src/views/**", 3]}}, "view_globs"),
                     ({"java": {"impl_suffix": ""}}, "impl_suffix")):
        with pytest.raises(skm.SkError) as e:
            load(bad)
        assert key in e.value.msg, (bad, e.value.msg)
    assert load({"java": {}})["java"]["impl_suffix"] == "Impl"            # 空对象：什么都不改


def test_W11_js_plan_files_outside_the_tsconfig_program_are_not_silently_passed(repo, monkeypatch):
    """计划里的 .js 没进 tsc 程序（没开 allowJs / checkJs，或 include 外）：SKIPPED 并点名，不是干净的「通过」。"""
    write(repo, "fe/package.json", "{}")
    write(repo, "fe/tsconfig.json", json.dumps({"include": ["src/**/*"]}))
    write(repo, "fe/node_modules/vue-tsc/bin/vue-tsc.js", "")
    a = (repo / "fe/src/a.ts").resolve()
    node = write(repo, "fe/tools/node", f"#!/bin/sh\ncat <<'CANNED'\n{a}\nCANNED\nexit 0\n")
    node.chmod(0o755)
    _on_path(monkeypatch, node)
    write(repo, "fe/src/a.ts", "export const a = 1\n")
    write(repo, "fe/src/plain.js", "export const p = 1\n")
    g = skm.compile_gate(repo, RULES, ["fe/src/a.ts", "fe/src/plain.js"], None, 30)
    assert g.status == SKIPPED and "plain.js" in g.note and "allowJs" in g.note and "通过" not in g.note, g.note


def test_W12_indented_non_pretty_error_lines_match_the_plan_file(repo):
    """自定义编译命令的输出被包了一层缩进：非 pretty 形态的错误行也认，文件键不带前导空格。"""
    write(repo, "src/a.ts", "export const a = 1\n")
    errs = skm._ts_errors("  src/a.ts(3,4): error TS2322: 类型不对\n", repo, repo)
    assert [(e[0], e[1]) for e in errs] == [("src/a.ts", 3)], errs


def test_W14_dead_waivers_are_dropped_even_when_a_gate_crashes(repo, monkeypatch):
    """关卡中途抛异常：跑过的、没用上的放行不留在台账里；没轮到的关卡的放行照留（下次还要用）。"""
    def run(*args, cwd=repo):
        p = subprocess.run([sys.executable, str(skm.SKILL_HOME / "scripts" / "sk.py"), *args], cwd=str(cwd),
                          capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr
    boot(run, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    def no_space(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(skm, "arch_gate", no_space)
    args = SimpleNamespace(waive="rules,arch", because="测试", classes=None, timeout=30, reset_rounds=False, compile_cmd=None)
    with pytest.raises(OSError):
        skm.cmd_check(args, repo)
    waived = skm.load_state(repo)["waived"]
    assert waived and "rules" not in waived and "arch" in waived, waived       # 规矩跑过了（没用上）→ 不留；架构没跑到 → 留


# ==================== nit ====================


def test_W13_eslint_dependent_tests_carry_the_eslint_skip_guard():
    """要 ESLint 工具链的用例挂 needs_eslint：工具链缓存为空或钉子升级后 skip，不是硬失败。"""
    import test_review_fixes5 as m
    for name in ("test_V1a_rules_gate_recomputes_a_part_after_filtering_to_added_lines",
                 "test_V7b_rules_gate_filters_by_line_only_when_eslint_counts_lines_like_git"):
        marks = [getattr(m_, "mark", m_) for m_ in getattr(m, name).pytestmark]      # 单个装饰器留的是 Mark，多个是 MarkDecorator
        assert any(getattr(mk, "name", "") == "skipif" and "ESLint" in str(getattr(mk, "kwargs", {}).get("reason", ""))
                   for mk in marks), (name, marks)


def test_W15_pretty_matches_inside_a_non_pretty_message_are_not_extra_errors(repo):
    """非 pretty 错误的说明里引了 pretty 形状的串：只算一条。"""
    errs = skm._ts_errors("src/a.ts(3,4): error TS5: see b.ts:1:2 - error TS9: z\n", repo, repo)
    assert [(e[0], e[1]) for e in errs] == [("src/a.ts", 3)], errs


def test_W16_paths_starting_with_digits_and_a_space_are_still_errors(repo):
    """代码框行（行号栏 + 源码）不收；真叫「12 monkeys/a.ts」的文件照收（文件在盘上）。"""
    out = "12 monkeys/a.ts:3:7 - error TS2322: x\n7   throw fmt('./cfg.ts(1,2): error TS2322: y')\n"
    assert skm._ts_errors(out, repo, repo) == []                             # 盘上没有这个文件：两行都是代码框
    write(repo, "12 monkeys/a.ts", "export const a = 1\n")
    assert [(e[0], e[1]) for e in skm._ts_errors(out, repo, repo)] == [("12 monkeys/a.ts", 3)]


def test_W17_loose_status_values_outside_the_whitelist_are_still_a_status_line():
    """无冒号的状态行：加粗的键后面写什么都算（`**状态** 评审中`）；没加粗的放宽同义词（已定稿、通过评审 …）。
    散文（Status of this specification …、状态 设计如下）照旧不算。"""
    s = skm._design_status
    for line in ("状态 已定稿", "状态 通过评审", "状态 已评审通过", "**状态** 评审中", "**Status** under review", "Status 已定稿"):
        assert s("# 设计\n\n" + line + "\n") == "Draft", line
    assert s("# 设计\n\n**状态** Confirmed\n") == "Confirmed" and s("# 设计\n\n**状态** 已定稿\n") == "Draft"
    assert s("# Spec\n\nStatus of this specification: stable, see review record\n\n状态: Confirmed\n") == "Confirmed"
    assert s("# 设计\n\n状态 设计如下：三态机\n\n状态: Confirmed\n") == "Confirmed"
    assert s("# 设计\n\n状态机设计如下\n") == "未标注"
