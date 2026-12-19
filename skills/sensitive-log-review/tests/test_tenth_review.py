"""第十轮 max 审查的回归测试。报的 8 条全部成立：3 条是第九轮回修带出来的回归（B1 符号链接、B2 外层类限定名、M1 类型体识别），
M4 是第九轮 #9 修复没盖到的形态，M3 是既有缺陷，另 3 条是门禁语料自身的问题（夹具不是合法 Java、死代码、没有测试的规则）。

分组：换成符号链接的文件（B1）、外层类限定的类型名（B2）、implements 写全限定名（M3）、类型体的识别（M1）、
再赋值右边的括号层数（M4）、门禁工具（夹具合法性 / log_scan 随机对拍 / LOG_SYSOUT）。
每条都是「这次要报对的」先红、配「原来报对的情形」的守卫；整批差异另由 tests/diff_corpus.py 拿回修前的代码逐用例核对。
手写夹具是不是合法 Java 全量查一遍要十几秒，放在 `diff_corpus.py check` 里（diff 开跑前自动查），不进这个套件。"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from slr import git_diff
from slr.dictionary import load_catalog
from slr.engine import _collect_all_java_files, _FIELD_TYPE_RE, run_scan
from slr.java_parser import _extract_parents, mask_comments_and_literals, parse_java_source
from slr.pojo_config import is_pojo_file, load_pojo_config
from slr.scanners.log_scan import _type_body_opens, load_log_config, scan_logs
from test_eighth_review import _plain_repo, _write
from test_ninth_review import _commit

REPO = Path(__file__).resolve().parents[1]
NEED_JAVA = shutil.which("java") is None
LOG_U = '        log.info("u={}", u);\n'
LOG_H = '        log.info("h={}", h);\n'
DTO_VICTIM = "src/main/java/dto/Victim.java"


def _rule(report, rule_id: str) -> list[tuple]:
    return sorted((f.file, f.line, f.symbol) for f in report.findings if f.rule_id == rule_id)


def _log_rules(report) -> list[str]:
    return sorted(f.symbol for f in report.findings if f.rule_id.startswith("LOG_"))


def _scan(src: str, cfg: dict | None = None, added_lines=None) -> list:
    """→ 按 (规则, 行, 符号, 严重度) 排好序的命中。"""
    config = load_log_config()
    config.update(cfg or {})
    return sorted((f.rule_id, f.line, f.symbol, f.severity) for f in scan_logs("A.java", src, load_catalog(), config, {}, added_lines=added_lines))


def _tainted(src: str) -> list[str]:
    """→ 报了 LOG_SENSITIVE_VAR 的符号。"""
    return [row[2] for row in _scan(src) if row[0] == "LOG_SENSITIVE_VAR"]


def _put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _link(path: Path, target: Path) -> None:
    """path 指向 target 的符号链接（链接目标写成相对于链接所在目录的路径）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        path.unlink()
    path.symlink_to(os.path.relpath(target, path.parent))


# ---- B1：工作区里换成符号链接的文件 ----------------------------------------------------------------------

VICTIM_CLEAN = "package dto;\n\npublic class Victim {\n    private String x;\n}\n"
TARGET_UNDOCUMENTED = "package dto;\n\npublic class Target {\n    private String phone;\n    private String remark;\n}\n"
HELPER_PWD = "package svc;\n\n@lombok.Data\npublic class Victim {\n    private String pwd;\n}\n"


@pytest.mark.skipif(NEED_JAVA, reason="需要真实 Checkstyle")
def test_comment_findings_of_a_replaced_symlink_are_reported_on_the_replaced_path(tmp_path: Path):
    """第九轮顺手把类型变化的文件纳入了 diff 范围，注释检查却把交给 Checkstyle 的路径解析成了符号链接指向的文件：
    Victim.java 换成了指向 Target.java 的链接，缺注释的发现全报在 Target.java 头上——那个文件根本没改。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, DTO_VICTIM, VICTIM_CLEAN)
    _write(repo, "src/main/java/dto/Target.java", TARGET_UNDOCUMENTED)
    _commit(repo)
    _link(repo / DTO_VICTIM, repo / "src/main/java/dto/Target.java")

    report = run_scan(repo, skip_comments=False)

    assert _rule(report, "POJO_MISSING_COMMENT") == [(DTO_VICTIM, 4, "line:4"), (DTO_VICTIM, 5, "line:5")]
    assert all(f.file != "src/main/java/dto/Target.java" for f in report.findings) and report.failures == []


@pytest.mark.skipif(NEED_JAVA, reason="需要真实 Checkstyle")
def test_a_symlink_pointing_outside_the_repo_does_not_put_an_absolute_path_in_the_report(tmp_path: Path):
    """同一个根因的另一半：链接指向仓库外的文件时，报告里出现的是扫描机上的绝对路径。"""
    outside = tmp_path / "outside/Victim.java"
    _put(outside, "package dto;\n\npublic class Victim {\n    private String phone;\n}\n")
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, DTO_VICTIM, VICTIM_CLEAN)
    _commit(repo)
    _link(repo / DTO_VICTIM, outside)

    report = run_scan(repo, skip_comments=False)

    assert _rule(report, "POJO_MISSING_COMMENT") == [(DTO_VICTIM, 4, "line:4")]
    assert report.failures == [] and all(f.file.startswith("src/") for f in report.findings)


@pytest.mark.skipif(NEED_JAVA, reason="需要真实 Checkstyle")
@pytest.mark.parametrize("full_scan", [False, True], ids=["diff", "full-scan"])
def test_a_pojo_path_that_now_points_into_a_non_pojo_dir_keeps_its_pojo_checks(tmp_path: Path, full_scan: bool):
    """是不是 POJO 以前按解析后的路径算：POJO 目录下的文件换成指向非 POJO 目录的链接，scanned_pojo_files=0、
    敏感字段 / 缺 toString / 缺注释整套 POJO 检查静默消失，也不留 failure。全量扫描同样：列文件时就把链接解析成了目标的路径。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, DTO_VICTIM, VICTIM_CLEAN)
    _write(repo, "src/main/java/svc/Victim.java", HELPER_PWD if full_scan else "package svc;\n\npublic class Victim {\n}\n")
    _commit(repo)
    if not full_scan:
        _write(repo, "src/main/java/svc/Victim.java", HELPER_PWD)
    _link(repo / DTO_VICTIM, repo / "src/main/java/svc/Victim.java")

    report = run_scan(repo, skip_comments=False, full_scan=full_scan)

    assert _rule(report, "FIELD_SENSITIVE") == [(DTO_VICTIM, 5, "Victim.pwd")]
    assert _rule(report, "TOSTRING_MISSING") == [(DTO_VICTIM, 4, "Victim")]
    assert _rule(report, "POJO_MISSING_COMMENT") == [(DTO_VICTIM, 5, "line:5")]
    assert report.meta.scanned_pojo_files == 1 and report.failures == []


def test_pojo_classification_follows_the_given_path_not_the_symlink_target(tmp_path: Path):
    """是不是 POJO 按给出的路径算，不解析符号链接。"""
    dirs, suffixes = load_pojo_config()
    real = "package x;\n\npublic class Real {\n}\n"
    repo = tmp_path / "repo"
    _put(repo / "src/main/java/svc/Real.java", real)
    _put(repo / "src/main/java/dto/Real.java", real)
    _put(tmp_path / "outside/Real.java", real)
    _link(repo / "src/main/java/dto/Victim.java", repo / "src/main/java/svc/Real.java")
    _link(repo / "src/main/java/svc/Link.java", repo / "src/main/java/dto/Real.java")
    _link(repo / "src/main/java/dto/Out.java", tmp_path / "outside/Real.java")
    _link(repo / "src/main/java/svc/Out.java", tmp_path / "outside/Real.java")

    assert [is_pojo_file(repo / rel, repo, dirs, suffixes) for rel in (
        "src/main/java/dto/Victim.java",      # POJO 目录下的路径，指向别的目录：是
        "src/main/java/svc/Link.java",        # 非 POJO 目录下的路径，指向 POJO 文件：不是
        "src/main/java/dto/Out.java",         # 指向仓库外：照旧按链接自己的路径算
        "src/main/java/svc/Out.java",
        "src/main/java/dto/Real.java",
    )] == [True, False, True, False, True]
    assert is_pojo_file(Path("src/main/java/dto/Real.java"), repo, dirs, suffixes)      # 相对路径（不经仓库根拼出来）照旧能算
    assert not is_pojo_file(Path("src/main/java/svc/Real.java"), repo, dirs, suffixes)


def test_full_scan_lists_a_symlinked_file_under_its_own_path(tmp_path: Path):
    """全量扫描列文件时不再解析链接：换了链接的文件归在它的路径上（和 diff 模式一致），指向仓库外的链接也列进来（内容读得到就扫），
    悬空的链接列进来由引擎记 file_missing——以前指向仓库外的被悄悄跳过。"""
    outside = tmp_path / "outside/Real.java"
    _put(outside, "package x;\n\npublic class Real {\n}\n")
    repo = _plain_repo(tmp_path / "repo")
    _put(repo / "src/main/java/svc/Real.java", "package svc;\n\npublic class Real {\n}\n")
    _link(repo / DTO_VICTIM, repo / "src/main/java/svc/Real.java")
    _link(repo / "src/main/java/dto/Out.java", outside)
    _link(repo / "src/main/java/dto/Gone.java", repo / "nowhere.java")

    assert _collect_all_java_files(repo) == [
        "src/main/java/dto/Gone.java", "src/main/java/dto/Out.java", DTO_VICTIM, "src/main/java/svc/Real.java"]
    report = run_scan(repo, skip_comments=True, full_scan=True)
    assert [(x.step, x.file) for x in report.failures] == [("file_missing", "src/main/java/dto/Gone.java")]


@pytest.mark.skipif(NEED_JAVA, reason="需要真实 Checkstyle")
def test_a_non_pojo_path_pointing_to_a_pojo_file_is_not_scanned_as_a_pojo(tmp_path: Path):
    """按路径算的另一面（守卫）：非 POJO 目录下的路径换成了指向 POJO 文件的链接——这个路径不是 POJO，那个 POJO 文件自己没改就不重报存量。
    以前把链接解析成 POJO 文件，整个文件的存量发现在新路径上报了一遍，缺注释还报到那个没改的文件头上。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/Real.java", "package dto;\n\n@lombok.Data\npublic class Real {\n    private String pwd;\n}\n")
    _commit(repo)
    _link(repo / "src/main/java/svc/Link.java", repo / "src/main/java/dto/Real.java")

    report = run_scan(repo, skip_comments=False)

    assert report.findings == [] and report.failures == [] and report.meta.scanned_pojo_files == 0


@pytest.mark.skipif(NEED_JAVA, reason="需要真实 Checkstyle")
def test_a_symlink_to_a_changed_pojo_file_reports_both_paths(tmp_path: Path):
    """守卫：链接指向的 POJO 文件自己也改了——两个路径各报各的，不因为同一条发现去重掉一个。"""
    repo = _plain_repo(tmp_path / "repo")
    real = "src/main/java/dto/Real.java"
    _write(repo, DTO_VICTIM, VICTIM_CLEAN)
    _write(repo, real, "package dto;\n\npublic class Real {\n    private String remark;\n}\n")
    _commit(repo)
    _write(repo, real, "package dto;\n\n@lombok.Data\npublic class Real {\n    private String pwd;\n}\n")
    _link(repo / DTO_VICTIM, repo / real)

    report = run_scan(repo, skip_comments=False)

    assert _rule(report, "POJO_MISSING_COMMENT") == [(real, 5, "line:5"), (DTO_VICTIM, 5, "line:5")]
    assert [row[0] for row in _rule(report, "FIELD_SENSITIVE")] == [real, DTO_VICTIM]


# ---- B2：外层类限定的类型名 -----------------------------------------------------------------------------

OTHER = "package a.dto;\n\npublic class OtherDTO {\n    public static class UserDO {\n        /** 身份证号 */\n        public String idCard;\n    }\n}\n"
OTHER_DEEP = (
    "package a.dto;\n\npublic class OtherDTO {\n    public static class Mid {\n        public static class UserDO {\n        /** 身份证号 */\n        public String idCard;\n        }\n    }\n}\n")


def _whole(repo: Path) -> list[str]:
    return sorted(f.symbol for f in run_scan(repo, skip_comments=True).findings if f.rule_id == "LOG_WHOLE_POJO")


def test_an_outer_qualified_type_is_not_shadowed_by_an_import_of_an_outside_class(tmp_path: Path):
    """第九轮把逐项 import 改成了决定性的，可是限定名正则只认小写开头的包名段：`OtherDTO.UserDO` 被折成简单名 UserDO，
    撞上文件里指向仓库外的 `import com.ext.UserDO;` 就从视图里弹掉了。Java 里外层类限定的写法不受简单名 import 的遮蔽。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/a/dto/OtherDTO.java", OTHER)
    _write(repo, "src/main/java/b/Svc.java", (
        "package b;\n\nimport a.dto.OtherDTO;\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(OtherDTO.UserDO u) {\n" + LOG_U + "    }\n}\n"))

    assert _whole(repo) == ["u (UserDO)"]


@pytest.mark.parametrize("deep, imports, param", [
    (False, "import com.ext.UserDO;\n", "a.dto.OtherDTO.UserDO"),       # 包名 + 外层类：全限定
    (True, "import com.ext.UserDO;\n", "OtherDTO.Mid.UserDO"),          # 层层嵌套的外层类链
    (True, "import a.dto.OtherDTO.Mid;\nimport com.ext.UserDO;\n", "Mid.UserDO"),      # import 到链的中间一层，从那一层写起
], ids=["fully-qualified", "chain", "imported-mid"])
def test_every_legal_spelling_of_a_nested_type_resolves_to_it(tmp_path: Path, deep: bool, imports: str, param: str):
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/a/dto/OtherDTO.java", OTHER_DEEP if deep else OTHER)
    _write(repo, "src/main/java/b/Svc.java", (
        "package b;\n\nimport a.dto.OtherDTO;\n" + imports + "\npublic class Svc {\n    void f(" + param + " u) {\n" + LOG_U + "    }\n}\n"))

    assert _whole(repo) == ["u (UserDO)"]


def test_a_field_typed_with_an_outer_qualified_nested_pojo_makes_the_holder_sensitive(tmp_path: Path):
    """字段传播那条路是同一个根因：HolderDTO 的字段写成 `OtherDTO.UserDO`，敏感度传不到 HolderDTO 上。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/a/dto/OtherDTO.java", OTHER)
    _write(repo, "src/main/java/b/dto/HolderDTO.java", (
        "package b.dto;\n\nimport a.dto.OtherDTO;\nimport com.ext.UserDO;\n\npublic class HolderDTO {\n    public OtherDTO.UserDO item;\n}\n"))
    _write(repo, "src/main/java/b/Svc.java", "package b;\n\nimport b.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n" + LOG_H + "    }\n}\n")

    assert _whole(repo) == ["h (HolderDTO)"]


def test_an_outer_class_name_in_a_type_is_not_taken_for_the_generic_argument(tmp_path: Path):
    """守卫：限定名放宽之前，`List<HolderDTO.UserDO>` 里的外层类 HolderDTO 被当成泛型实参里的类型——外层类自己敏感就误报。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/b/dto/HolderDTO.java", (
        "package b.dto;\n\n@lombok.Data\npublic class HolderDTO {\n    /** 身份证号 */\n    public String idCard;\n\n"
        "    public static class UserDO {\n        public String name;\n    }\n}\n"))
    _write(repo, "src/main/java/b/Svc.java", (
        "package b;\n\nimport b.dto.HolderDTO;\n\npublic class Svc {\n    void f(java.util.List<HolderDTO.UserDO> list) {\n"
        '        log.info("l={}", list);\n    }\n}\n'))

    assert _whole(repo) == []


def test_field_types_keep_the_outer_class_qualifier():
    assert _FIELD_TYPE_RE.findall("OtherDTO.UserDO") == [("OtherDTO.", "UserDO")]
    assert _FIELD_TYPE_RE.findall("Map<String, a.dto.Outer.UserDO>") == [("", "Map"), ("", "String"), ("a.dto.Outer.", "UserDO")]
    assert _FIELD_TYPE_RE.findall("Map<String, com.a.UserDO>") == [("", "Map"), ("", "String"), ("com.a.", "UserDO")]     # 包名前缀照旧


def test_a_qualified_type_lookup_matches_the_written_qualifier_exactly():
    from slr.scanners.log_scan import _qualified_fields

    by_package = {"UserDO": {"a.dto": {"idCard"}, "OtherDTO": {"idCard"}}}

    assert _qualified_fields(by_package, "UserDO", "OtherDTO") == {"idCard"}
    assert _qualified_fields(by_package, "UserDO", "a.dto") == {"idCard"}
    assert _qualified_fields({"UserDO": {"a.dto": {"idCard"}}}, "UserDO", "com.ext") is None      # 对不上：仓库外的类，不报
    assert _qualified_fields(None, "UserDO", "a.dto") is None


# ---- M3：implements 写全限定名 --------------------------------------------------------------------------


def _implements_repo(tmp_path: Path, parents: str) -> Path:
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/PayDTO.java", (
        "package p.dto;\n\npublic class PayDTO " + parents + " {\n    /** 身份证号 */\n    public String idCard;\n}\n"))
    _write(repo, "src/main/java/q/dto/UserIF.java", "package q.dto;\n\npublic interface UserIF {\n}\n")
    _write(repo, "src/main/java/s/Svc.java", "package s;\n\nimport q.dto.UserIF;\n\npublic class Svc {\n    void f(UserIF u) {\n" + LOG_U + "    }\n}\n")
    return repo


def test_a_qualified_implements_of_an_outside_interface_does_not_feed_the_same_named_repo_interface(tmp_path: Path):
    """父类型只留简单名：`implements com.ext.UserIF`（仓库外的接口）被当成仓里任意一个同名接口，实现类的敏感度传了过去，
    打印仓里那个接口的实例被误报。"""
    assert _whole(_implements_repo(tmp_path, "implements com.ext.UserIF")) == []


def test_a_qualified_implements_of_an_in_repo_interface_still_propagates(tmp_path: Path):
    """守卫：全限定名指向仓里的接口，敏感度照常传过去。"""
    assert _whole(_implements_repo(tmp_path, "implements q.dto.UserIF")) == ["u (UserIF)"]


def test_parents_keep_the_written_qualifier():
    header = " implements com.ext.UserIF, q.dto.Outer.PayIF, PlainIF "      # 类名之后、左花括号之前的那一段
    assert _extract_parents(header) == [("UserIF", "com.ext"), ("PayIF", "q.dto.Outer"), ("PlainIF", "")]
    parsed = parse_java_source("package p;\n\npublic class A extends Base implements java.io.Serializable {\n}\n")
    assert parsed[0].parents == [("Base", ""), ("Serializable", "java.io")]


def test_a_nested_class_records_its_outer_chain():
    source = (
        "package p.dto;\n\npublic class Outer {\n    public static class Mid {\n        public static class UserDO {\n            public String name;\n        }\n    }\n\n"
        "    public static class Leaf {\n    }\n}\n")
    classes = {cls.name: cls.enclosing for cls in parse_java_source(source)}

    assert classes == {"Outer": "", "Mid": "Outer", "UserDO": "Outer.Mid", "Leaf": "Outer"}


# ---- M1：类型体的识别 ----------------------------------------------------------------------------------


def _field_class(head: str) -> str:
    """字段 msg 在方法 a 里被再赋值、在方法 b 里打印：字段的数据流跨方法，不跟踪。"""
    return ("package p;\n\npublic class Svc" + head + " {\n    private String msg;\n\n    void a(String password) {\n        msg = \"pwd=\" + password;\n    }\n\n"
            "    void b() {\n        log.info(\"{}\", msg);\n    }\n}\n")


LONG_TYPE_PARAMS = ", ".join(f"T{i} extends java.lang.Comparable<T{i}> & java.io.Serializable" for i in range(8))     # 类头 470 多个字符
ANON_MEMBERS = (
    "        private String msg;\n\n        void a(String password) {\n            msg = \"pwd=\" + password;\n        }\n\n"
        "        void b() {\n            log.info(\"{}\", msg);\n        }\n")
# 壳：类头很长的类 / 构造实参带 lambda 花括号体的匿名类 / 实参里嵌着匿名类的匿名类 / 菱形匿名类 / 枚举常量自己的类体
ENUM_BODY = (
    "package p;\n\npublic enum Op {\n    ADD {\n        private String msg;\n\n        void a(String password) {\n"
    "            msg = \"pwd=\" + password;\n        }\n\n        void b() {\n            log.info(\"{}\", msg);\n        }\n    };\n}\n")
SHELLS = [
    _field_class("<" + LONG_TYPE_PARAMS + ">"),
    "package p;\n\npublic class Svc {\n    Object r = new Thread(() -> {\n        int z = 1;\n    }) {\n" + ANON_MEMBERS + "    };\n}\n",
    (
        "package p;\n\npublic class Svc {\n    Object r = new Thread(new Runnable() {\n        @Override\n        public void run() {\n            int z = 1;\n        }\n    }) {\n"
        + ANON_MEMBERS + "    };\n}\n"),
    (
        "package p;\n\npublic class Svc {\n    Object r = new java.util.concurrent.Callable<>() {\n"
        + ANON_MEMBERS.replace("        void a(", "        private void a(").replace("        void b(", "        private void b(")
        + "        @Override\n        public Object call() {\n            return null;\n        }\n    };\n}\n"),
    ENUM_BODY,
]


@pytest.mark.parametrize("source", SHELLS, ids=["long-header", "lambda-in-ctor-args", "anonymous-in-ctor-args", "diamond-anonymous", "enum-constant-body"])
def test_a_field_reassigned_in_a_method_is_never_reported_from_another_method(tmp_path: Path, source: str):
    """第九轮加了再赋值的污点跟踪，「哪些花括号是类型体」却靠左花括号前面 400 个字符的文本猜：类头超过 400 个字符、
    匿名类的构造实参里带 lambda 花括号体，类体就认不出来——字段被当成局部变量跟踪，跨方法按文本顺序报 P0。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", source)

    assert _log_rules(run_scan(repo, skip_comments=True)) == []


def test_a_local_reassigned_inside_an_anonymous_class_is_still_tracked(tmp_path: Path):
    """守卫：类型体里方法内的局部变量照常跟踪。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", (
        "package p;\n\npublic class Svc {\n    Object r = new Thread(() -> {\n        int z = 1;\n    }) {\n        void a(String password) {\n"
        "            String s = \"x\";\n            s = \"pwd=\" + password;\n            log.info(\"{}\", s);\n        }\n    };\n}\n"))

    assert _log_rules(run_scan(repo, skip_comments=True)) == ["s<-password"]


def test_type_body_opens_are_found_from_the_declarations_not_from_the_text_before_the_brace():
    source = (
        "package p;\n\npublic class Svc {\n    int[] a = new int[] { 1 };\n    int[][] b = { { 1 } };\n\n"
        "    void f(final String password) {\n        String s = \"x\";\n        s = \"pwd=\" + password;\n        Runnable r = () -> {\n            int z = 1;\n        };\n"
        "        Object o = new Object() {\n            private String msg;\n        };\n        if (s != null) {\n            int y = 2;\n        }\n    }\n"
        "    void g(String record) {\n        if (record instanceof String) {\n            int y = 3;\n        }\n    }\n}\n")
    masked = mask_comments_and_literals(source)

    def brace_after(text: str) -> int:
        return masked.index("{", masked.index(text))

    assert _type_body_opens(masked) == {
        brace_after("public class Svc"),      # 命名类型的类体
        brace_after("new Object()"),          # 匿名类的类体
    }
    assert brace_after("new int[]") not in _type_body_opens(masked)          # 数组初始化器
    assert brace_after("int[][] b =") not in _type_body_opens(masked)        # 嵌套的数组初始化器
    assert brace_after("Runnable r = () ->") not in _type_body_opens(masked)     # lambda 体
    assert brace_after("if (s != null)") not in _type_body_opens(masked)     # 方法体里的块
    assert brace_after("if (record instanceof String)") not in _type_body_opens(masked)     # record 是个变量名


# ---- M4：再赋值右边的括号层数 ----------------------------------------------------------------------------


CALLS = "package p;\n\npublic class Svc {\n    String foo(String s) {\n        return s;\n    }\n\n    String bar(String s) {\n        return s;\n    }\n\n"


def _reassign_src(rhs: str, prefix: str = CALLS) -> str:
    return prefix + "    void f(String password) {\n        String s = \"x\";\n        s = " + rhs + ";\n        log.info(\"{}\", s);\n    }\n}\n"


@pytest.mark.parametrize("rhs", [
    "foo(bar(String.valueOf(password)))",
    "\"pwd=\" + String.valueOf(foo(bar(String.valueOf(password))))",
], ids=["three-levels", "four-levels"])
def test_a_reassignment_rhs_is_read_however_deeply_the_parentheses_nest(rhs: str):
    """再赋值的右边原先由正则读，括号只配平两层：`foo(bar(baz(password)))` 这样的右边整条读不出来，污点就丢了。"""
    assert _tainted(_reassign_src(rhs)) == ["s<-password"]


def test_a_reassignment_rhs_with_a_lambda_argument_is_read():
    """守卫：实参里的 lambda 自带花括号体，括号配平着读，不算语句被花括号打断（原来就认）。"""
    prefix = CALLS + "    String wrap(java.util.function.Supplier<String> s) {\n        return s.get();\n    }\n\n"
    assert _tainted(_reassign_src("wrap(() -> {\n            return password;\n        })", prefix)) == ["s<-password"]


def test_a_masking_call_around_a_deep_rhs_still_clears_the_taint():
    """守卫：括号再深，最外层是脱敏调用就是干净的。"""
    assert _tainted(_reassign_src("String.valueOf(MaskUtil.mask(foo(bar(String.valueOf(password)))))")) == []


def test_reassignment_rhs_reading_stops_at_the_statement_end():
    from slr.scanners.log_scan import _reassignment_rhs

    masked = mask_comments_and_literals(
        "        s = foo(bar(password));\n        while ((t = it.next()) != null) {\n            int q = 1;\n        }\n"
        "        for (u = 1, v = password; u < 1; u++) {\n        }\n        w = switch (k) {\n            case 1 -> {\n"
        "                yield 1;\n            }\n            default -> 0;\n        };\n        g = new java.util.HashMap<String, Object>();\n"
        "        x = wrap((y) -> {\n            return 1;\n        });\n        z = foo(1")

    def rhs_after(text: str) -> str | None:
        return _reassignment_rhs(masked, masked.index(text) + len(text))

    assert rhs_after("s =") == " foo(bar(password))"
    assert rhs_after("u =") == " 1"                 # for 初始化里的下一项不算这条的右边
    assert rhs_after("v =") == " password"
    assert rhs_after("x =") == " wrap((y) -> {\n            return 1;\n        })"
    assert rhs_after("t =") is None                 # 条件里的赋值：多出来的右括号
    assert rhs_after("w =") == " switch (k) {\n            case 1 -> {\n                yield 1;\n            }\n            default -> 0;\n        }"
    assert rhs_after("g =") == " new java.util.HashMap<String, Object>()"      # 泛型实参里的逗号不是语句的结束（第十三轮 #14）
    assert rhs_after("z =") is None                 # 到头没配平
    src = "class A {\n    void f(String password, int i) {\n        String s = \"x\";\n        for (i = 0, s = \"pwd=\" + password; i < 1; i++) {\n"
    src += "            log.info(\"{}\", s);\n        }\n    }\n}\n"
    assert _tainted(src) == ["s<-password"]


# ---- 门禁工具：夹具合法性、log_scan 随机对拍 --------------------------------------------------------------


def _corpus():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import diff_corpus

    return diff_corpus


@pytest.mark.skipif(shutil.which("javac") is None, reason="需要 javac")
def test_the_checker_reports_a_group_that_does_not_compile_and_passes_one_that_does():
    """手写夹具必须是合法 Java：真值是按「合法 Java 会怎样」写下来的，夹具本身编译不过，断言对了也不说明扫描器对。
    这一遍就抓到了自己刚写的夹具——菱形匿名类里声明了新的非 private 方法（JLS 9.5.1）。"""
    dc = _corpus()
    ok = {"src/dto/CardDTO.java": "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String pwd;\n}\n",
          "src/p/Svc.java": "package p;\n\npublic class Svc {\n    void f(String password) {\n        log.info(\"p={}\", password);\n    }\n}\n"}
    bad = {"src/dto/CardDTO.java": "package dto;\n\npublic class CardDTO {\n    private java.util.List<String>[] cache = new java.util.List<String>[1];\n}\n"}

    assert dc.javac_errors([ok]) == {}
    assert list(dc.javac_errors([ok, bad])) == [1]


@pytest.mark.skipif(shutil.which("javac") is None, reason="需要 javac")
def test_generated_taint_fuzz_sources_are_valid_java():
    assert _corpus().fuzz_taint_errors(800) == []


def test_the_taint_fuzz_matches_its_own_truth():
    """按语法生成的「声明 → 一串再赋值 → 打印」和它应当报的变量对得上：回修前的代码树 800 份里 441 份对不上。"""
    from slr.scanners.log_scan import load_log_config, scan_logs

    catalog = load_catalog()
    cfg = load_log_config()
    sources = _corpus().fuzz_taint(800)
    assert len(sources) == 800                  # 生成器退化成空的话下面恒真
    bad = [
        (i, sorted(expected), sorted(got)) for i, (src, expected) in enumerate(sources)
        if (got := {f.symbol for f in scan_logs("F.java", src, catalog, cfg, {}) if f.rule_id == "LOG_SENSITIVE_VAR"}) != expected
    ]

    assert bad == []


def test_the_gate_refuses_to_compare_on_an_invalid_corpus(monkeypatch, capsys, tmp_path):
    dc = _corpus()
    monkeypatch.setattr(dc, "invalid_fixtures", lambda work: [["c99_x", "CardDTO.java:5: error: 不是合法 Java"]])
    monkeypatch.setattr(sys, "argv", ["diff_corpus.py", "diff", "--a", "a", "--b", "b", "--work", str(tmp_path)])

    assert dc.main() == 2
    assert "c99_x" in capsys.readouterr().out


# 这批新夹具在当前代码树上的结果（门禁比对的是两棵树的差，这里把「应该是什么」钉下来）。p 开头的要跑真 Checkstyle
_NEW_CASES = [
    ("p13_symlink_to_unchanged_sibling", [
        ["FIELD_SENSITIVE", "src/main/java/dto/Victim.java", 4], ["POJO_MISSING_COMMENT", DTO_VICTIM, 4], ["POJO_MISSING_COMMENT", DTO_VICTIM, 5]]),
    ("p14_symlink_to_file_outside_repo", [["FIELD_SENSITIVE", DTO_VICTIM, 4], ["POJO_MISSING_COMMENT", DTO_VICTIM, 4]]),
    ("p15_pojo_path_symlink_into_non_pojo_dir", [["FIELD_SENSITIVE", DTO_VICTIM, 5], ["POJO_MISSING_COMMENT", DTO_VICTIM, 5], ["TOSTRING_MISSING", DTO_VICTIM, 4]]),
    ("p16_full_scan_pojo_path_symlink_into_non_pojo_dir", [["FIELD_SENSITIVE", DTO_VICTIM, 5], ["POJO_MISSING_COMMENT", DTO_VICTIM, 5], ["TOSTRING_MISSING", DTO_VICTIM, 4]]),
    ("p17_symlink_to_changed_pojo_file", sorted([
        ["FIELD_SENSITIVE", "src/main/java/dto/Real.java", 5], ["FIELD_SENSITIVE", DTO_VICTIM, 5], ["POJO_MISSING_COMMENT", "src/main/java/dto/Real.java", 5],
        ["POJO_MISSING_COMMENT", DTO_VICTIM, 5], ["TOSTRING_MISSING", "src/main/java/dto/Real.java", 4], ["TOSTRING_MISSING", DTO_VICTIM, 4]])),
    ("p18_non_pojo_path_symlink_to_pojo_file", []),
    ("t35_outer_qualified_type_with_outside_import", [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8]]),
    ("t36_fully_qualified_nested_type", [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7]]),
    ("t37_field_typed_outer_qualified_with_outside_import", [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7]]),
    ("t38_nested_of_nested_outer_qualified", [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8]]),
    ("t43_nested_imported_mid_chain", [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8]]),
    ("t44_nested_interface_qualified_by_outer_class", [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 9], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7]]),
    ("t39_guard_clean_nested_of_sensitive_outer", [["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 6], ["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 9],
                                                   ["TOSTRING_MISSING", "src/main/java/b/dto/HolderDTO.java", 4]]),
    ("t40_guard_list_of_clean_nested_of_sensitive_outer", [["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 6], ["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 9],
                                                           ["TOSTRING_MISSING", "src/main/java/b/dto/HolderDTO.java", 4]]),
    ("t41_implements_qualified_outside_interface", [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 5]]),
    ("t42_guard_implements_qualified_indexed_interface", [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 5], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7]]),
    ("l18_field_reassigned_in_class_with_long_header", []),
    ("l19_field_reassigned_in_anonymous_class_with_lambda_in_ctor_args", []),
    ("l20_field_reassigned_in_diamond_anonymous_class", []),
    # l21：外层匿名类的字段 msg 不报（本意）；实参里那个匿名类的方法内，局部变量 s 的再赋值要报——第十一轮之前这里是 []，
    # 是「Object r = ... 的初始化式读到体内第一个分号、把后面的声明吞掉」造成的漏报
    ("l21_field_reassigned_in_anonymous_nested_in_ctor_args", [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11]]),
    ("l22_guard_local_reassigned_inside_anonymous_class", [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10]]),
    ("l23_reassignment_rhs_three_paren_levels", [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 19]]),
    ("l24_reassignment_rhs_four_paren_levels", [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 19]]),
    ("l25_guard_deep_rhs_masked_outermost", []),
    ("l26_reassignment_rhs_lambda_in_arguments", [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 13]]),
    ("l27_field_reassigned_in_enum_constant_body", []),
    ("l28_guard_local_in_enum_constant_body_method", [["LOG_SENSITIVE_VAR", "src/main/java/p/Op.java", 8]]),
    ("l29_guard_local_in_lambda_in_enum_constant_args", [["LOG_SENSITIVE_VAR", "src/main/java/p/Op.java", 8]]),
]


@pytest.mark.parametrize("name, expected", _NEW_CASES, ids=[name for name, _ in _NEW_CASES])
def test_the_corpus_fixtures_for_the_new_shapes_behave_as_intended(tmp_path: Path, name: str, expected: list):
    if name.startswith("p1") and NEED_JAVA:
        pytest.skip("需要真实 Checkstyle")
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == name)

    result = dc.scan_inproc(REPO, case, dc.build(case, tmp_path))

    # 比对载荷从第十二轮起是每条发现的全部字段（JSON 串），这里只看规则 / 文件 / 行
    rows = [(f["rule_id"], f["file"], f["line"]) for f in map(json.loads, result["findings"])]
    assert result["failures"] == [] and sorted(rows) == sorted(map(tuple, expected))


# ---- LOG_SYSOUT / LOG_STACK_TRACE：以前全仓没有测试 ------------------------------------------------------


SRC = (
    "class A {\n    void f(Exception e) {\n        System.out.println(\"a\");\n        System.err.print(e);\n        e.printStackTrace();\n"
    "        // System.out.println(\"commented\");\n        String s = \"printStackTrace(\";\n    }\n}\n")
ON = {"detect_system_out": True, "detect_print_stack_trace": True}


def test_system_out_and_print_stack_trace_rules_are_off_by_default():
    assert _scan(SRC) == []


def test_system_out_and_print_stack_trace_rules_report_once_enabled():
    assert [(r[0], r[1], r[3]) for r in _scan(SRC, ON)] == [
        ("LOG_STACK_TRACE", 5, "P2"), ("LOG_SYSOUT", 3, "P2"), ("LOG_SYSOUT", 4, "P2")]
    assert _scan(SRC, ON)[0] == ("LOG_STACK_TRACE", 5, "printStackTrace", "P2")
    assert [r[0] for r in _scan(SRC, {"detect_system_out": True})] == ["LOG_SYSOUT", "LOG_SYSOUT"]
    assert [r[0] for r in _scan(SRC, {"detect_print_stack_trace": True})] == ["LOG_STACK_TRACE"]
    assert [r[0] for r in _scan(SRC, ON, added_lines={5})] == ["LOG_STACK_TRACE"]     # 只看新增行


def test_project_config_can_turn_the_rules_on(tmp_path: Path):
    """.slr.json 里打开这两个开关：整条链路走通，P2 不挡门禁（WARN）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, ".slr.json", '{"detect_system_out": true, "detect_print_stack_trace": true}\n')
    svc = "src/main/java/svc/A.java"
    _write(repo, svc, "package svc;\n\nclass A {\n    void f(Exception e) {\n        System.out.println(e);\n        e.printStackTrace();\n    }\n}\n")

    report = run_scan(repo, skip_comments=True)

    assert _rule(report, "LOG_SYSOUT") == [(svc, 5, "System.out")]
    assert _rule(report, "LOG_STACK_TRACE") == [(svc, 6, "printStackTrace")]
    assert report.meta.gate_status == "WARN" and "detect_print_stack_trace" in report.meta.config_note


def test_the_dead_helper_is_gone():
    """has_undecodable_bytes 的调用方第九轮就删了，函数留了下来。"""
    assert not hasattr(git_diff, "has_undecodable_bytes")


def test_an_annotated_supertype_in_the_class_header_does_not_hide_the_class_body():
    """类头里父类型上的注解带参数（括号、等号）：那还是类头，字段不能因此被当成局部变量。"""
    source = (
        "package p;\n\n@java.lang.annotation.Target(java.lang.annotation.ElementType.TYPE_USE)\n@interface Tag {\n    int value() default 0;\n}\n\n"
        "public class Svc extends @Tag(1) Object {\n    private String msg;\n\n"
        "    void a(String password) {\n        msg = \"pwd=\" + password;\n    }\n\n    void b() {\n        log.info(\"{}\", msg);\n    }\n}\n")
    masked = mask_comments_and_literals(source)

    assert masked.index("{", masked.index("Object")) in _type_body_opens(masked)
    assert _tainted(source) == []
