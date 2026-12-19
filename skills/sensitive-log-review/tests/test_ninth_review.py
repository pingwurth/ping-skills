"""第九轮 max 审查的回归测试。19 条成立（1 条不成立：`String a, @Deprecated String b;` 不是合法 Java）。

分组：同名类型的解析（#1 #2 #5 #6 #7）、字段上一行的行尾注释（#4）、注释检查与非 ASCII 路径（#3，连同 test_seventh_review /
test_eighth_review 里按旧设计写的用例一起改）、局部变量再赋值与模板分隔符（#9 #10）、页面脚本与 merge-llm（#12 #13）、
差分门禁工具（#8 #15–#20，夹具本身在 tests/diff_corpus.py）。
每条都是「这次要报对的」先红、配「原来报对的情形」的守卫；整批差异另由 tests/diff_corpus.py 拿回修前的代码逐用例核对。"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from js_harness import NODE, _STUB
from slr.engine import run_scan
from slr.java_parser import parse_java_source
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html
from test_eighth_review import _ITEM, _legacy, _meta, _plain_repo, _rule, _write

Q_SENS = "package q.dto;\n\npublic class {name} {{\n    /** 身份证号 */\n    public String idCard;\n}}\n"
Q_CLEAN = "package q.dto;\n\npublic class {name} {{\n    public String name;\n}}\n"
R_CLEAN = "package r.dto;\n\npublic class UserDO {\n    public String name;\n}\n"
LOG_U = '        log.info("u={}", u);\n'
LOG_H = '        log.info("h={}", h);\n'


def _commit(repo: Path) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "base"], check=True, capture_output=True)


def _whole(report) -> list[str]:
    return sorted(f.symbol for f in report.findings if f.rule_id == "LOG_WHOLE_POJO")


def _pojo_dir_files(body: str, pojos: dict[str, str]) -> dict[str, str]:
    return {"src/main/java/p/dto/SvcDTO.java": body, **{f"src/main/java/{path}": text for path, text in pojos.items()}}


# ---- #1 同名声明：文件级的在前、局部类的在后，不能被后写的覆盖 ------------------------------------------


def test_a_file_level_declaration_is_not_overridden_by_a_later_local_class(tmp_path: Path):
    """按花括号深度给本文件的声明分类时写成了后写覆盖：顶层类在前、方法里的同名局部类在后，整个文件生效的那条被盖成了「分不清」，
    落到并集上——打印的是本文件那个干净的顶层类，却报了别的包里同名 POJO 的敏感字段。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/SvcDTO.java", (
        "package p.dto;\n\nclass UserDO {\n    public String name;\n}\n\n"
        "public class SvcDTO {\n    void f() {\n        UserDO u = new UserDO();\n" + LOG_U + "    }\n\n"
        "    void g() {\n        class UserDO {\n        }\n    }\n}\n"))
    _write(repo, "src/main/java/q/dto/UserDO.java", Q_SENS.format(name="UserDO"))

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_a_file_level_sensitive_declaration_still_wins_over_a_later_clean_local_class(tmp_path: Path):
    """守卫：镜像方向——顶层类是敏感的，后面跟一个干净的局部类，打印顶层类的实例照样要报。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/SvcDTO.java", (
        "package p.dto;\n\nclass UserDO {\n    /** 身份证号 */\n    public String idCard;\n}\n\n"
        "public class SvcDTO {\n    void f() {\n        UserDO u = new UserDO();\n" + LOG_U + "    }\n\n"
        "    void g() {\n        class UserDO {\n            public String name;\n        }\n    }\n}\n"))
    _write(repo, "src/main/java/q/dto/UserDO.java", Q_CLEAN.format(name="UserDO"))

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserDO)"]


# ---- #2 成员类型不在本类 extends / implements 头的作用域里 ----------------------------------------------


def _implements_repo(tmp_path: Path, dto_body: str, svc_import: str = "import q.dto.UserIF;") -> Path:
    svc_body = "package s;\n\n" + svc_import + "\n\npublic class Svc {\n    void f(UserIF u) {\n" + LOG_U + "    }\n}\n"
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/PayDTO.java", dto_body)
    _write(repo, "src/main/java/q/dto/UserIF.java", "package q.dto;\n\npublic interface UserIF {\n}\n")
    _write(repo, "src/main/java/s/Svc.java", svc_body)
    return repo


def test_a_member_type_does_not_shadow_the_import_in_the_class_header(tmp_path: Path):
    """成员类型的作用域是类体，不含本类自己的 extends / implements：头里的 UserIF 是 import 的那个。把它当成本文件声明、
    整个文件都算它，实现类的敏感度就传给了自己嵌套的接口，领域接口那条线断了。"""
    repo = _implements_repo(tmp_path, (
        "package p.dto;\n\nimport q.dto.UserIF;\n\npublic class PayDTO implements UserIF {\n    /** 身份证号 */\n    public String idCard;\n\n"
        "    public interface UserIF {\n    }\n}\n"))

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserIF)"]


def test_a_nested_class_header_still_sees_the_member_types_of_its_outer_class(tmp_path: Path):
    """守卫：嵌套类声明在外层类的类体里，外层类的成员类型在它的头上照样遮蔽 import。"""
    repo = _implements_repo(tmp_path, (
        "package p.dto;\n\nimport q.dto.UserIF;\n\npublic class PayDTO {\n    public interface UserIF {\n    }\n\n"
        "    public static class Inner implements UserIF {\n        /** 身份证号 */\n        public String idCard;\n    }\n}\n"), svc_import="import p.dto.PayDTO.UserIF;")

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserIF)"]


# ---- #5 全仓只有一个同名 POJO 时，本文件声明的类型也要看 -----------------------------------------------------


def test_a_nested_type_in_a_service_file_is_not_mistaken_for_the_only_same_named_pojo(tmp_path: Path):
    """「本文件声明的类型就是自己包下的那个定义」只在同名 POJO 有好几个包时才被看到：只有一个时两条快路径直接返回，
    服务类里自己嵌的干净类被当成那个 POJO。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", (
        "package p;\n\npublic class Svc {\n    static class UserDO {\n        public String name;\n    }\n\n    void f() {\n        UserDO u = new UserDO();\n" + LOG_U + "    }\n}\n"))
    _write(repo, "src/main/java/q/dto/UserDO.java", Q_SENS.format(name="UserDO"))

    assert _whole(run_scan(repo, skip_comments=True)) == []


@pytest.mark.parametrize("imported_sensitive", [True, False], ids=["import-sensitive", "import-clean"])
def test_a_plain_same_named_pojo_is_still_linked_when_the_file_declares_nothing(tmp_path: Path, imported_sensitive: bool):
    """守卫：文件里没有同名声明、也没有 import 时，唯一那个同名 POJO 还是算它（全仓只有一个，不会串线）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", "package p;\n\npublic class Svc {\n    void f(UserDO u) {\n" + LOG_U + "    }\n}\n")
    _write(repo, "src/main/java/q/dto/UserDO.java", (Q_SENS if imported_sensitive else Q_CLEAN).format(name="UserDO"))

    assert _whole(run_scan(repo, skip_comments=True)) == (["u (UserDO)"] if imported_sensitive else [])


# ---- #6 import / 限定名指向索引之外的类型：决定性，没有敏感字段 ---------------------------------------------

_SVC_IMPORT_EXT = "package p;\n\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(UserDO u) {\n" + LOG_U + "    }\n}\n"


def test_an_import_of_a_type_outside_the_repo_does_not_pick_up_same_named_pojos(tmp_path: Path):
    """逐项 import 指向的包里没有进索引的同名类，被当成「对不上」，接着退到同包、通配、并集——仓库外的对象背上了仓内同名 POJO 的敏感字段。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", _SVC_IMPORT_EXT)
    _write(repo, "src/main/java/q/dto/UserDO.java", Q_SENS.format(name="UserDO"))
    _write(repo, "src/main/java/r/dto/UserDO.java", R_CLEAN)

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_an_import_of_an_outside_type_wins_over_a_same_package_pojo(tmp_path: Path):
    """同包回退反过来压过了 import（JLS 6.4.1：单类型 import 遮蔽同包的类）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/q/dto/Svc.java", _SVC_IMPORT_EXT.replace("package p;", "package q.dto;"))
    _write(repo, "src/main/java/q/dto/UserDO.java", Q_SENS.format(name="UserDO"))

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_a_field_typed_with_an_outside_qualified_name_does_not_make_the_holder_sensitive(tmp_path: Path):
    """组合传递走的是同一条解析：限定名指向仓库外的类型时 hint 被丢掉，照样退到本文件的解析。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/HolderDTO.java", "package p.dto;\n\npublic class HolderDTO {\n    private com.ext.UserDO item;\n}\n")
    _write(repo, "src/main/java/p/Svc.java", "package p;\n\nimport p.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n" + LOG_H + "    }\n}\n")
    _write(repo, "src/main/java/q/dto/UserDO.java", Q_SENS.format(name="UserDO"))
    _write(repo, "src/main/java/r/dto/UserDO.java", R_CLEAN)

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_an_import_of_a_nested_pojo_still_links_it(tmp_path: Path):
    """守卫：`import q.dto.Outer.UserDO;` import 的是别的类里嵌的 POJO，它登记在自己所在的包下——现在报得对，不能因为「包对不上」把它放过。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", "package p;\n\nimport q.dto.Outer.UserDO;\n\npublic class Svc {\n    void f(UserDO u) {\n" + LOG_U + "    }\n}\n")
    _write(repo, "src/main/java/q/dto/Outer.java", (
        "package q.dto;\n\npublic class Outer {\n    public static class UserDO {\n        /** 身份证号 */\n        public String idCard;\n    }\n}\n"))

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserDO)"]


def test_a_qualified_nested_pojo_of_the_same_package_still_links_it(tmp_path: Path):
    """守卫：字段类型写 `Outer.UserDO`（Outer 是同包的顶层类，UserDO 嵌在它里面）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/q/dto/Outer.java", (
        "package q.dto;\n\npublic class Outer {\n    public static class UserDO {\n        /** 身份证号 */\n        public String idCard;\n    }\n}\n"))
    _write(repo, "src/main/java/q/dto/HolderDTO.java", "package q.dto;\n\npublic class HolderDTO {\n    private Outer.UserDO item;\n}\n")
    _write(repo, "src/main/java/s/Svc.java", "package s;\n\nimport q.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n" + LOG_H + "    }\n}\n")

    assert _whole(run_scan(repo, skip_comments=True)) == ["h (HolderDTO)"]


# ---- #7 写全限定名、包却不在仓库里 ----------------------------------------------------------------------


def test_a_qualified_type_from_a_package_outside_the_repo_is_not_a_pojo(tmp_path: Path):
    """写明了包名就以它为准：包不在索引里就是仓库外的类，不该退回本文件的视图。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", (
        "package p;\n\nimport com.a.UserDO;\n\npublic class Svc {\n    void f() {\n        com.b.UserDO u = new com.b.UserDO();\n" + LOG_U + "    }\n}\n"))
    _write(repo, "src/main/java/com/a/dto/UserDO.java", Q_SENS.format(name="UserDO"))

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_a_qualified_type_of_an_indexed_package_is_still_linked(tmp_path: Path):
    """守卫：`com.a.UserDO u`，com.a.UserDO 在仓内且敏感。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", (
        "package p;\n\nimport com.a.UserDO;\n\npublic class Svc {\n    void f() {\n        com.a.UserDO u = new com.a.UserDO();\n" + LOG_U + "    }\n}\n"))
    _write(repo, "src/main/java/com/a/dto/UserDO.java", Q_SENS.format(name="UserDO").replace("package q.dto;", "package com.a;"))

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserDO)"]


def test_a_nested_pojo_qualified_by_its_outer_class_is_still_linked(tmp_path: Path):
    """守卫：`SvcDTO.UserDO u`，外层类名以大写开头、不算包名，按本文件的视图解析。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/SvcDTO.java", (
        "package p.dto;\n\npublic class SvcDTO {\n    public static class UserDO {\n        /** 身份证号 */\n        public String idCard;\n    }\n\n"
        "    void f() {\n        SvcDTO.UserDO u = new SvcDTO.UserDO();\n" + LOG_U + "    }\n}\n"))

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserDO)"]


# ---- #4 字段上一行是「块注释收尾 + 行尾注释」-------------------------------------------------------------


def _comment(body: str) -> str:
    fields = [f for cls in parse_java_source("package dto;\n\npublic class CardDTO {\n" + body + "}\n") for f in cls.fields if f.name == "remark"]
    return fields[0].comment if fields else "<字段丢了>"


@pytest.mark.parametrize("body", [
    "    /* don't */ // 证件号\n    private String remark;\n",          # 块注释在这一行闭合，后面接行尾注释
    "    /*\n    don't */ // 证件号\n    private String remark;\n",       # 块注释从上一行开
    "    /*\n    don't */// 证件号\n    private String remark;\n",        # 收尾和行尾注释粘连
    "    /* don't */// 证件号\n    private String remark;\n",
    "    /**\n     * 说明\n     */ // 证件号\n    private String remark;\n",   # Javadoc 收尾那一行带一句行尾备注
], ids=["same-line-block", "cross-line-block", "cross-line-glued", "same-line-glued", "javadoc-close"])
def test_a_line_comment_after_a_block_comment_close_on_the_line_above_the_field_is_read(body: str):
    """向上收集只认 `//` 开头或 `*/` 结尾的行：块注释收尾那一行后面再接一句行尾注释，整行不算注释、也不算代码，谁都没读到。"""
    assert "证件号" in _comment(body)


@pytest.mark.parametrize("body", [
    "    private String x; // 证件号\n    private String remark;\n",     # 上一行是别的字段的代码，它的行尾注释不属于 remark
    "    /* don't */ // 证件号\n\n    private String remark;\n",         # 中间隔了空行
    "    /* 证件号 */ private String remark;\n",                        # 敏感词只在字段同一行的块注释里
], ids=["code-above", "blank-line-between", "same-line-block-only"])
def test_a_block_comment_line_above_does_not_loosen_what_counts_as_the_fields_comment(body: str):
    assert "证件号" not in _comment(body)


def test_the_block_text_and_the_trailing_remark_above_the_field_are_both_kept():
    assert _comment("    /** 说明 */ // 证件号\n    private String remark;\n") == "说明 证件号"


# ---- #9 局部变量的普通再赋值 -------------------------------------------------------------------------


_TAINT_RULES = ("LOG_SENSITIVE_VAR", "LOG_JSON_SERIALIZE")


def _svc(tmp_path: Path, body: str, rules: tuple = _TAINT_RULES) -> list:
    """p/Svc.java = 类头 3 行 + body；返回 (规则, 符号, 行号)，行号是文件里的行号（body 的行号 + 3）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", "package p;\n\npublic class Svc {\n" + body + "}\n")
    report = run_scan(repo, skip_comments=True)
    return sorted((f.rule_id, f.symbol, f.line) for f in report.findings if f.rule_id in rules)


def test_a_reassignment_that_masks_the_variable_clears_the_taint(tmp_path: Path):
    """再赋值 `s = MaskUtil.mask(s);` 不带类型，污点表看不见它：s 一直停在声明时那个脏的状态——技能自己的修复建议就是这么写的。"""
    assert _svc(tmp_path, "    void f(String password) {\n        String s = \"pwd=\" + password;\n        s = MaskUtil.mask(s);\n        log.info(\"{}\", s);\n    }\n") == []


def test_a_reassignment_of_a_clean_literal_clears_the_taint(tmp_path: Path):
    assert _svc(tmp_path, "    void f(String password) {\n        String s = \"pwd=\" + password;\n        s = \"safe\";\n        log.info(\"{}\", s);\n    }\n") == []


def test_a_reassignment_that_keeps_the_data_does_not_clear_the_taint(tmp_path: Path):
    """守卫：右边还引用着脏变量（trim、substring、拼接）时不能因为「换了条语句」就算干净。"""
    assert _svc(tmp_path, "    void f(String password) {\n        String s = \"pwd=\" + password;\n        s = s.trim();\n        log.info(\"{}\", s);\n    }\n") == [("LOG_SENSITIVE_VAR", "s<-password", 7)]


def test_a_reassignment_that_adds_sensitive_data_is_seen(tmp_path: Path):
    """反方向：声明时干净、后面才拼进敏感值的，以前也看不见。"""
    assert _svc(tmp_path, "    void f(String password) {\n        String s = \"x\";\n        s = \"pwd=\" + password;\n        log.info(\"{}\", s);\n    }\n") == [("LOG_SENSITIVE_VAR", "s<-password", 7)]


def test_a_json_reassignment_is_seen(tmp_path: Path):
    assert _svc(tmp_path, "    void f(UserDO user) {\n        String s;\n        s = JSON.toJSONString(user);\n        log.info(\"{}\", s);\n    }\n") == [("LOG_JSON_SERIALIZE", "s", 7)]


def test_a_cleaning_reassignment_inside_a_conditional_block_does_not_clear_the_taint_after_it(tmp_path: Path):
    """守卫：只有 if 里才清洗，块外面打印时可能还是脏的。「变干净」只在再赋值所在的块里算数，「变脏」管到变量声明的那个作用域。"""
    body = "    void f(String password, boolean c) {\n        String s = \"pwd=\" + password;\n        if (c) {\n            s = \"safe\";\n        }\n        log.info(\"{}\", s);\n    }\n"
    assert _svc(tmp_path, body) == [("LOG_SENSITIVE_VAR", "s<-password", 9)]


def test_a_tainting_reassignment_inside_a_conditional_block_is_seen_after_it(tmp_path: Path):
    body = "    void f(String password, boolean c) {\n        String s = \"x\";\n        if (c) {\n            s = \"pwd=\" + password;\n        }\n        log.info(\"{}\", s);\n    }\n"
    assert _svc(tmp_path, body) == [("LOG_SENSITIVE_VAR", "s<-password", 9)]


def test_a_reassignment_in_one_method_does_not_taint_a_same_named_variable_in_another(tmp_path: Path):
    """守卫：再赋值的作用域取变量声明的那个——不能扩散到别的方法里的同名参数。"""
    body = (
        "    void a(String password) {\n        String s = \"x\";\n        s = \"pwd=\" + password;\n        log.info(\"{}\", s);\n    }\n\n"
        "    void b(String s) {\n        log.info(\"{}\", s);\n    }\n"
    )
    assert _svc(tmp_path, body) == [("LOG_SENSITIVE_VAR", "s<-password", 7)]


def test_assignments_that_are_not_plain_reassignments_are_ignored(tmp_path: Path):
    """守卫：`while ((line = read()) != null)`、`this.s = ...`、`s += ...`、注解参数都不是「变量 = 值;」，不能被当成再赋值。"""
    body = (
        "    void f(String password, java.util.List<String> lines) {\n"
        "        String line = \"x\";\n"
        "        java.util.Iterator<String> it = lines.iterator();\n"
        "        while ((line = it.next()) != null && !line.isEmpty()) {\n"
        "            log.info(\"line={}\", line);\n"
        "        }\n"
        "        String s = \"pwd=\" + password;\n"
        "        s += \"!\";\n"
        "        this.s = s;\n"
        "        log.info(\"{}\", s);\n"
        "        run(() -> { String q = \"x\"; q = \"pwd=\" + password; log.info(\"q={}\", q); });\n"
        "    }\n\n"
        "    private String s;\n"
        "    void run(Runnable r) {\n    }\n"
    )
    assert _svc(tmp_path, body) == [("LOG_SENSITIVE_VAR", "q<-password", 14), ("LOG_SENSITIVE_VAR", "s<-password", 13)]


# ---- #10 模板里的分隔符 ------------------------------------------------------------------------------


@pytest.mark.parametrize("template", ["用户密码：{}", "用户密码,{}", "用户密码，{}", "用户密码；{}", "密码, {}", "口令；{}"], ids=["colon", "comma", "fullwidth-comma", "fullwidth-semicolon", "space", "semicolon"])
def test_sensitive_template_keywords_are_recognised_before_comma_and_semicolon_placeholders(tmp_path: Path, template: str):
    assert _svc(tmp_path, f"    void f() {{\n        String val = \"x\";\n        log.info(\"{template}\", val);\n    }}\n", rules=("LOG_SENSITIVE_TEMPLATE",)) == [("LOG_SENSITIVE_TEMPLATE", "val", 6)]


@pytest.mark.parametrize("call, reported", [
    ('log.info("密码", val)', False),                   # 敏感词后面紧跟的是引号：自成一段文案，不是「关键词 + 占位符」
    ('log.info("密码错误次数：{}", val)', False),        # 既有行为：关键词和占位符之间隔着别的字
    ('log.info("是否已改密码：{}", val)', True),          # 既有行为：紧挨着就报，放宽分隔符不改变它
], ids=["keyword-as-own-argument", "words-in-between", "unchanged"])
def test_template_guards_do_not_change(tmp_path: Path, call: str, reported: bool):
    assert _svc(tmp_path, f"    void f() {{\n        String val = \"x\";\n        {call};\n    }}\n", rules=("LOG_SENSITIVE_TEMPLATE",)) == ([("LOG_SENSITIVE_TEMPLATE", "val", 6)] if reported else [])


# ---- #12 / #13 页面脚本与 merge-llm --------------------------------------------------------------------


@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
def test_legacy_checked_state_is_found_under_the_unescaped_repo_name(tmp_path: Path):
    """升级前勾选存在原始目录名下（`slr_checked_50%off`）；现在 meta.repo 是可显示名（`50%25off`），按它去找永远对不上，勾选静默丢失。"""
    finding = Finding("SLR-X1", "FIELD_SENSITIVE", "field", "P1", "C2", "", "high", "a/A.java", 3, 3, "U.pwd", "r", "f")
    html = render_html(ReportData(ScanMeta("50%25off", "main", "diff", "t", 1, 1, 0, [], "WARN", repo_key="abc123def456"), [finding]))
    harness = tmp_path / "harness.js"
    harness.write_text(
        _STUB + "const store = { 'slr_checked_50%off': '{\"SLR-X1\": true}'}; globalThis.localStorage = { getItem: k => (k in store ? store[k] : null), setItem(k, v) { store[k] = String(v); } };\n"
        + "process.stdout.write = (() => { const orig = process.stdout.write.bind(process.stdout); return (t) => { if (!String(t).startsWith('[Jul')) orig(t); }; })();\n"
        + "(function(){ try {\n" + html.split("<script>", 1)[1].rsplit("</script>", 1)[0] + "\n"
        + "process.stdout.write(JSON.stringify({ok: true, checked: state.checked['SLR-X1'] === true, migrated: store['slr_checked_abc123def456'] !== undefined}));\n"
        + "} catch (e) { process.stdout.write(JSON.stringify({ok: false, error: e.constructor.name})); } })();\n", encoding="utf-8")

    result = subprocess.run([NODE, str(harness)], capture_output=True, text=True, timeout=30)

    assert result.returncode == 0 and json.loads(result.stdout) == {"ok": True, "checked": True, "migrated": True}


@pytest.mark.parametrize("raw", ["..", "../infra/Secrets.java", "./../x.java"], ids=["dot-dot", "parent-dir", "dot-slash-parent"])
def test_a_path_that_still_climbs_out_of_the_repo_is_rejected(tmp_path: Path, raw: str, capsys):
    """只拦了 `a/..` 折叠成 `.` 的拼法；`..`、`../x.java` 原样入库——垃圾卡片，还把扫描机的同级目录名带进可分享的报告。"""
    from slr.llm_bridge import merge_llm_results

    merged, _, added = merge_llm_results(ReportData(_meta(tmp_path), []), {"new_findings": [dict(_ITEM, file=raw)]})

    assert (added, [f.file for f in merged.findings if f.source == "llm"]) == (0, [])
    assert "格式不完整" in capsys.readouterr().err


@pytest.mark.parametrize("raw, stored", [("src/main/java/svc/New.java", "src/main/java/svc/New.java"), ("a/../src/main/java/svc/New.java", "src/main/java/svc/New.java"),
                                         ("/etc/New.java", "/etc/New.java"), ("C:\\work\\New.java", "C:/work/New.java")], ids=["plain", "folded", "absolute-outside", "windows-outside"])
def test_paths_inside_the_repo_and_absolute_paths_outside_it_are_still_accepted(tmp_path: Path, raw: str, stored: str):
    """守卫：仓库内的相对路径照常归一；仓库外的绝对路径不替 LLM 改写（m10 的契约）。"""
    from slr.llm_bridge import merge_llm_results

    merged, _, added = merge_llm_results(ReportData(_meta(tmp_path), []), {"new_findings": [dict(_ITEM, file=raw, symbol="X.y")]})

    assert (added, [f.file for f in merged.findings if f.source == "llm"]) == (1, [stored])


def test_a_legacy_finding_reached_by_location_is_upgraded_by_a_more_severe_re_report(tmp_path: Path):
    """守卫（门禁缺这个夹具，这里钉住）：旧产物的发现按归一后的位置被认出来，更严重的重报采纳更高级别。"""
    from slr.llm_bridge import merge_llm_results
    from slr.models import make_finding_id

    old = ReportData(_meta(tmp_path), [_legacy("./src/main/java/svc/New.java", "P2")])

    merged, _, added = merge_llm_results(copy.deepcopy(old), {"new_findings": [dict(_ITEM, severity="P0", data_level="C3", reason="核实")]})

    assert (added, [(f.file, f.severity, f.data_level) for f in merged.findings]) == (
        0, [("src/main/java/svc/New.java", "P0", "C3")])
    assert merged.findings[0].id == make_finding_id("LLM_SEMANTIC", "./src/main/java/svc/New.java", 7, "New.card")      # id 不变


def test_known_ids_is_gone():
    """只写不读的变量：以后有人把它当成生效的去重，会把按位置去重的那条路重新堵上。"""
    source = Path(__file__).resolve().parents[1].joinpath("scripts/slr/llm_bridge.py").read_text(encoding="utf-8")

    assert "known_ids" not in source


# ---- 差分门禁工具本身（#8 #17 #20）----------------------------------------------------------------------


def _corpus():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import diff_corpus

    return diff_corpus


@pytest.mark.skipif(shutil.which("javac") is None, reason="需要 javac 验证生成的源码")
def test_generated_fuzz_sources_are_valid_java():
    """随机对拍的真值由构造给出，构造出来的东西自己得是合法 Java：上一版在分行分支里留了一段没闭合的块注释，
    1500 份里约 80 份 javac 直接拒，全落进「已知缺口」的计数里，计数从此分不清真假。"""
    dc = _corpus()

    assert dc.fuzz_invalid_sources(dc.fuzz_sources(1500)) == []


def test_run_cli_does_not_let_the_child_write_bytecode_into_the_scanned_tree(tmp_path: Path, monkeypatch):
    """路径字节 × 区域设置的用例走命令行子进程：它剥掉了 PYTHON* 环境变量，父进程的 -B / PYTHONDONTWRITEBYTECODE 管不到它，
    被扫描的代码树（多半是只读的对照副本）里被写进 __pycache__。"""
    dc = _corpus()
    seen: dict = {}

    def fake_run(args, **kw):
        seen["env"] = kw["env"]
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(dc.shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(dc.subprocess, "run", fake_run)

    dc.run_cli(tmp_path / "tree", dc.Case("x", locale="C.UTF-8"), tmp_path / "repo", tmp_path)

    assert seen["env"]["PYTHONDONTWRITEBYTECODE"] == "1"


def test_show_diff_reports_a_row_recorded_twice_on_one_side(capsys):
    """按集合做差，一棵树把同一条失败记了两次、另一棵记一次，算出来没有差别：用例数变了却打不出明细。"""
    dc = _corpus()
    one = [["comment_scan", "f", False]]

    assert dc.show_diff({"x": {"failures": one}}, {"x": {"failures": one + one}}) == 1
    assert "只在 B" in capsys.readouterr().out


def test_a_tracked_file_replaced_by_a_dangling_symlink_is_recorded_when_it_is_in_the_diff(tmp_path: Path):
    """p11 以前的写法（符号链接提交进基准、工作区不动）不在 diff 窗口里，三棵树全空，是个空用例。"""
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == "p11_tracked_file_replaced_by_dangling_symlink")

    result = dc.scan_inproc(Path(__file__).resolve().parents[1], case, dc.build(case, tmp_path))

    assert result["findings"] == [] and [(f["step"], f["file"]) for f in map(json.loads, result["failures"])] == [("file_missing", "src/main/java/dto/X.java")]


def test_a_tracked_file_replaced_by_a_symlink_to_a_real_file_is_scanned_as_a_whole_file(tmp_path: Path):
    """同一个改动的另一半：换成的符号链接指向真实文件。类型变化以前不在 diff 范围里（`--diff-filter=ACMR` 没有它），这个文件被无声放过。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/X.java", "package dto;\n\npublic class X {\n    private String remark;\n}\n")
    _write(repo, "src/main/java/dto/Y.java", "package dto;\n\n@lombok.Data\npublic class Y {\n    private String pwd;\n}\n")
    _commit(repo)
    (repo / "src/main/java/dto/X.java").unlink()
    (repo / "src/main/java/dto/X.java").symlink_to("Y.java")

    report = run_scan(repo, skip_comments=True)

    assert sorted(f.rule_id for f in report.findings) == ["FIELD_SENSITIVE", "TOSTRING_MISSING"] and report.failures == []


def test_the_full_scan_fixture_sees_unchanged_files(tmp_path: Path):
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == "p12_full_scan_covers_unchanged_files")

    result = dc.scan_inproc(Path(__file__).resolve().parents[1], case, dc.build(case, tmp_path))

    assert [f["rule_id"] for f in map(json.loads, result["findings"])] == ["LOG_SENSITIVE_VAR"]


def test_a_merge_without_the_repo_path_finds_the_repo_from_the_report(tmp_path: Path):
    """merge-llm 独立进程不一定拿到仓库路径：从报告的 repo_root 找回去那条路以前没有夹具。"""
    from slr.llm_bridge import merge_llm_results

    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", "package p;\n\npublic class Svc {\n    void f(String password) {\n        log.info(\"pwd={}\", password);\n    }\n}\n")
    report = run_scan(repo, skip_comments=True)
    assert report.meta.repo_root and report.meta.repo_key

    merged, _, added = merge_llm_results(copy.deepcopy(report), {"new_findings": [dict(_ITEM, file=str(repo / "src/main/java/svc/New.java"))]})

    assert (added, [f.file for f in merged.findings if f.source == "llm"]) == (1, ["src/main/java/svc/New.java"])
