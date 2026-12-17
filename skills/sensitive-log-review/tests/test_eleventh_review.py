"""第十一轮 max 审查的回归测试。报的 12 条全部成立：2 条 important 是第十轮回修带出来的（外层类别名登记互相覆盖、匿名类识别丢了空白容忍），
5 条旧缺陷（类头里带花括号实参的注解、泛型前有空格、多声明符、var 强转的限定名、三层链的 import），5 条门禁工具的 nit。
另外在写守卫夹具时发现同一族的一条漏报（初始化式里有花括号体的声明会吞掉后面的声明），和 #5 一起修。

分组：外层类短写法按引用文件解析（#1）、匿名类与类头的空白 / 注解（#2 #3 #4）、带初始化式的声明（#5）、var 强转与嵌套类 import（#6 #7）、
全量扫描的符号链接去重（#8）、门禁工具（#9–#12）。每条都是「这次要报对的」先红、配「原来报对的情形」的守卫；
整批差异另由 tests/diff_corpus.py 拿回修前的代码逐用例核对。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.engine as engine
from slr.java_parser import mask_comments_and_literals, parse_java_source
from slr.engine import run_scan
from test_eighth_review import _plain_repo, _write
from test_tenth_review import _link, _log_rules, _rule, _tainted

REPO = Path(__file__).resolve().parents[1]
LOG_U = '        log.info("u={}", u);\n'
LOG_H = '        log.info("h={}", h);\n'
A = "src/main/java/a/dto/"
B = "src/main/java/b/"
SENS_FIELDS = "        /** 身份证号 */\n        public String idCard;\n"
CLEAN_FIELDS = "        public String name;\n"
OTHER_SENS = "package a.dto;\n\npublic class OtherDTO {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n"
OTHER_CLEAN_B = OTHER_SENS.replace("package a.dto;", "package b.dto;").replace(SENS_FIELDS, CLEAN_FIELDS)
OTHER_SENS_Z = OTHER_SENS.replace("package a.dto;", "package z.dto;")
OTHER_DEEP = (
    "package a.dto;\n\npublic class OtherDTO {\n    public static class Mid {\n        public static class UserDO {\n" + SENS_FIELDS + "        }\n    }\n}\n")


def _whole(repo: Path, **kw) -> list[str]:
    return sorted(f.symbol for f in run_scan(repo, skip_comments=True, **kw).findings if f.rule_id == "LOG_WHOLE_POJO")


def _use_outer(import_line: str) -> str:
    return "package b;\n\n" + import_line + "\npublic class Svc {\n    void f(OtherDTO.UserDO u) {\n" + LOG_U + "    }\n}\n"


def _corpus():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import diff_corpus

    return diff_corpus


# ---- #1：外层类的短写法按引用文件自己的 import / 声明 / 包解析 ---------------------------------------------


def test_an_outer_qualified_type_is_resolved_through_the_referencing_files_import(tmp_path: Path):
    """第十轮把嵌套类按外层类链登记成了全局的查找键：两个包里各有同名的 OtherDTO 时，后登记的把先登记的盖掉——
    `OtherDTO.UserDO` 里的 OtherDTO 是个简单名，Java 里由这个文件的 import 决定它是哪一个，却看的是扫描顺序。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, A + "OtherDTO.java", OTHER_SENS)
    _write(repo, B + "dto/OtherDTO.java", OTHER_CLEAN_B)
    _write(repo, B + "Svc.java", _use_outer("import a.dto.OtherDTO;"))

    assert _whole(repo) == ["u (UserDO)"]


def test_an_outer_qualified_type_imported_from_a_clean_definition_is_not_reported(tmp_path: Path):
    """反方向：import 的是干净的那个，敏感的定义排在扫描序靠后的包里——不能被它顶成误报。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/z/dto/OtherDTO.java", OTHER_SENS_Z)
    _write(repo, B + "dto/OtherDTO.java", OTHER_CLEAN_B)
    _write(repo, B + "Svc.java", _use_outer("import b.dto.OtherDTO;"))

    assert _whole(repo) == []


def test_an_outer_class_named_like_a_package_does_not_shadow_the_package(tmp_path: Path):
    """外层类的名字恰好是个真实包的名字（小写的类名 p）：`p.UserDO` 是包限定的写法，不能被那个外层类的嵌套类顶掉。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, A + "Holder.java", (
        "package a.dto;\n\npublic class Holder {\n    public static class p {\n        public static class UserDO {\n" + SENS_FIELDS + "        }\n    }\n}\n"))
    _write(repo, "src/main/java/p/UserDO.java", "package p;\n\npublic class UserDO {\n    public String name;\n}\n")
    _write(repo, B + "Svc.java", "package b;\n\npublic class Svc {\n    void f(p.UserDO u) {\n" + LOG_U + "    }\n}\n")

    assert _whole(repo) == []


def test_a_package_qualified_type_of_a_sensitive_class_is_still_reported(tmp_path: Path):
    """守卫：包限定的写法照旧按包精确找。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/UserDO.java", "package p;\n\npublic class UserDO {\n" + SENS_FIELDS + "}\n")
    _write(repo, B + "Svc.java", "package b;\n\npublic class Svc {\n    void f(p.UserDO u) {\n" + LOG_U + "    }\n}\n")

    assert _whole(repo) == ["u (UserDO)"]


def _holder_repo(tmp_path: Path, import_line: str) -> Path:
    """三个包里都有 OtherDTO：a.dto 和 z.dto 的嵌套 UserDO 敏感，b.dto 的干净。HolderDTO 的字段写 `OtherDTO.UserDO`。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, A + "OtherDTO.java", OTHER_SENS)
    _write(repo, "src/main/java/z/dto/OtherDTO.java", OTHER_SENS_Z)
    _write(repo, B + "dto/OtherDTO.java", OTHER_CLEAN_B)
    _write(repo, B + "dto/HolderDTO.java", "package b.dto;\n\n" + import_line + "\npublic class HolderDTO {\n    public OtherDTO.UserDO item;\n}\n")
    _write(repo, B + "Svc.java", "package b;\n\nimport b.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n" + LOG_H + "    }\n}\n")
    return repo


@pytest.mark.parametrize("import_line, reported", [
    ("import a.dto.OtherDTO;", ["h (HolderDTO)"]), ("import z.dto.OtherDTO;", ["h (HolderDTO)"]), ("import b.dto.OtherDTO;", []),
], ids=["sensitive-a", "sensitive-z", "clean"])
def test_a_field_typed_with_an_outer_qualified_type_follows_the_files_import(tmp_path: Path, import_line: str, reported: list):
    """字段传播那条路是同一个规则：以前在包集合里取第一个碰上的，碰上哪个看集合顺序。"""
    assert _whole(_holder_repo(tmp_path, import_line)) == reported


def test_the_global_index_only_resolves_unambiguous_spellings():
    """全局索引里只留没有歧义的键：包名、「包名. 外层类链」。外层类的短写法（OtherDTO.UserDO）有好几个主人，不进全局索引。"""
    from slr.scanners.log_scan import _qualified_fields

    by_package = {"UserDO": {"a.dto": {"idCard"}, "a.dto.OtherDTO": {"idCard"}, "a.dto.OtherDTO.Mid": {"idCard"}}}

    assert _qualified_fields(by_package, "UserDO", "a.dto.OtherDTO") == {"idCard"}
    assert _qualified_fields(by_package, "UserDO", "a.dto.OtherDTO.Mid") == {"idCard"}
    assert _qualified_fields(by_package, "UserDO", "a.dto") == {"idCard"}
    assert _qualified_fields(by_package, "UserDO", "OtherDTO") is None
    assert _qualified_fields(by_package, "UserDO", "Mid") is None


def _views(monkeypatch, repo: Path) -> dict[str, dict]:
    """抓出日志扫描器拿到的视图（按文件建的那份「类名 → 敏感字段」）。"""
    seen: dict[str, dict] = {}
    real = engine.scan_logs

    def spy(rel, source, catalog, config, view, *a, **k):
        seen[rel] = view
        return real(rel, source, catalog, config, view, *a, **k)

    monkeypatch.setattr(engine, "scan_logs", spy)
    run_scan(repo, skip_comments=True)
    return seen


def test_the_log_view_carries_the_outer_qualified_spellings_resolved_for_the_file(tmp_path: Path, monkeypatch):
    """外层类短写法的解析在按文件建视图的那一步做掉：解析到敏感定义给它的字段，解析到干净的定义给个空集合（不退回全局索引）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, A + "OtherDTO.java", OTHER_SENS)
    _write(repo, B + "dto/OtherDTO.java", OTHER_CLEAN_B)
    _write(repo, B + "Svc.java", _use_outer("import a.dto.OtherDTO;"))
    assert _views(monkeypatch, repo)[B + "Svc.java"]["OtherDTO.UserDO"] == {"idCard"}

    repo = _plain_repo(tmp_path / "repo2")
    _write(repo, "src/main/java/z/dto/OtherDTO.java", OTHER_SENS_Z)
    _write(repo, B + "dto/OtherDTO.java", OTHER_CLEAN_B)
    _write(repo, B + "Svc.java", _use_outer("import b.dto.OtherDTO;"))
    assert _views(monkeypatch, repo)[B + "Svc.java"]["OtherDTO.UserDO"] == set()


# ---- #2 #4：匿名类的类型名和括号 / 尖括号之间可以有空白 -----------------------------------------------------

_CALL = "        @Override\n        public Object call() {\n            return null;\n        }\n"


def _anon(head: str, members: str = "") -> str:
    """匿名类的类体里，字段 msg 在方法 a 里被再赋值、在方法 b 里打印。members 追加在类体末尾（菱形匿名类要补 call()）。"""
    return ("package p;\n\npublic class Svc {\n    Object r = " + head + " {\n        private String msg;\n\n        void a(String password) {\n"
            "            msg = \"pwd=\" + password;\n        }\n\n        void b() {\n            log.info(\"{}\", msg);\n        }\n" + members + "    };\n}\n")


_DIAMOND_MEMBERS = "        @Override\n        public Object call() {\n            return null;\n        }\n"


@pytest.mark.parametrize("head, members", [
    ("new Thread ()", ""),
    ("new java.lang.Thread\n            ()", ""),
    ("new Thread ( )", ""),
    ("new java . util . concurrent . Callable<Object> ()", _CALL),      # 点号两边也有空白
], ids=["space", "newline", "spaces", "dotted-with-spaces"])
def test_an_anonymous_class_body_is_found_whatever_the_whitespace_around_the_constructor(tmp_path: Path, head: str, members: str):
    """第十轮重写匿名类的识别时丢了旧正则的 `\\s*`：`new Thread () {` 的类体认不出，字段被当局部变量，跨方法报 P0（第十轮之前不报）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", _anon(head, members))

    assert _log_rules(run_scan(repo, skip_comments=True)) == []


def test_an_anonymous_class_with_a_space_before_the_generic_is_found(tmp_path: Path):
    """泛型前有空格（`new Callable <> () {`）是同一个分支原来就有的缺口。菱形匿名类不能声明新的非 private 方法，所以这个壳里的方法是 private 的。"""
    src = _anon("new java.util.concurrent.Callable <> ()").replace("        void a(", "        private void a(").replace("        void b(", "        private void b(")
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", src.replace("        }\n    };\n}\n", "        }\n" + _DIAMOND_MEMBERS + "    };\n}\n"))

    assert _log_rules(run_scan(repo, skip_comments=True)) == []


def test_a_local_reassigned_inside_such_an_anonymous_class_is_still_tracked():
    """守卫：这种匿名类里方法内的局部变量照常跟踪。"""
    src = ("package p;\n\npublic class Svc {\n    Object r = new Thread () {\n        void a(String password) {\n            String s = \"x\";\n            s = \"pwd=\" + password;\n"
           "            log.info(\"{}\", s);\n        }\n    };\n}\n")

    assert _tainted(src) == ["s<-password"]


# ---- #3：类头里带花括号实参的注解 -----------------------------------------------------------------------


ANNO_TYPE = "@java.lang.annotation.Target(java.lang.annotation.ElementType.TYPE_USE)\n@interface Anno {\n    String[] value();\n}\n\n"


def _body_brace(source: str, name: str) -> int:
    from slr.java_parser import type_body_brace

    masked = mask_comments_and_literals(source)
    return type_body_brace(masked, masked.index(name) + len(name))


@pytest.mark.parametrize("source, name, where", [
    ('class A extends @Anno({"x"}) B {\n}', "A", "last"),              # 父类型上的注解带数组值
    ("class A<@Anno({\"x\"}) T> {\n}", "A", "last"),                    # 类型参数上
    ('class A extends @a.b.Anno(value = {"x", "y"}) B {\n}', "A", "last"),
    ("class A extends @Anno B {\n}", "A", "last"),                      # 不带实参
    ("class A extends @Anno() B {\n}", "A", "last"),                    # 空实参
    ('class A extends @Anno(\n    {"x"}\n) B {\n}', "A", "last"),         # 实参跨行
    ("record R(@Anno({\"x\"}) String a) {\n}", "R", "last"),             # record 组件上
    ("enum E { @Anno({\"x\"}) A, B;\n}", "E", "first"),                  # 枚举常量上
    ("if (record instanceof X) {\n}", "record", "first"),               # record 是个变量名：照样按位置往后找，由调用方判类头
], ids=["supertype", "type-param", "qualified", "no-args", "empty-args", "multiline", "record", "enum", "record-variable"])
def test_the_class_body_is_found_past_annotations_with_brace_arguments(source: str, name: str, where: str):
    """类头里的注解可以带数组值：那些花括号是注解实参的，不是类体。以前 `find("{")` 停在它上面。"""
    assert _body_brace(source, name) == (source.rindex("{") if where == "last" else source.index("{"))


def test_a_semicolon_before_the_brace_means_it_is_not_a_type_declaration():
    assert _body_brace("class A extends B;", "A") == -1
    assert _body_brace("class A extends @Anno({\"x\"}) B;", "A") == -1
    assert _body_brace("class A extends B", "A") == -1                  # 到头都没有


@pytest.mark.parametrize("header", [" extends @Anno({\"x\"}) Object", "<@Anno({\"x\"}) T>"], ids=["supertype", "type-param"])
def test_fields_of_a_class_with_a_brace_annotated_header_are_scanned(tmp_path: Path, header: str):
    """同一个根因在解析器里更重：类体的位置错了，整个类的字段都不进 POJO 扫描，敏感字段静默漏掉。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\n" + ANNO_TYPE + "@lombok.Data\npublic class CardDTO" + header + " {\n    private String pwd;\n}\n")

    report = run_scan(repo, skip_comments=True)

    assert _rule(report, "FIELD_SENSITIVE") == [("src/main/java/dto/CardDTO.java", 10, "CardDTO.pwd")]
    assert _rule(report, "TOSTRING_MISSING") == [("src/main/java/dto/CardDTO.java", 9, "CardDTO")]


def test_record_components_with_a_brace_annotation_were_always_parsed():
    """守卫：record 组件上的同类注解本来就认得。"""
    classes = parse_java_source("package dto;\n\n" + ANNO_TYPE + "public record R(@Anno({\"x\"}) String password, String remark) {\n}\n")
    record = next(c for c in classes if c.name == "R")

    assert [(f.name, f.type_name) for f in record.fields] == [("password", "String"), ("remark", "String")]


@pytest.mark.parametrize("header", [" extends @Anno({\"x\"}) Object", "<@Anno({\"x\"}) T>"], ids=["supertype", "type-param"])
def test_a_field_reassigned_in_a_class_with_a_brace_annotated_header_is_not_reported(tmp_path: Path, header: str):
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/Svc.java", (
        "package p;\n\n" + ANNO_TYPE + "public class Svc" + header + " {\n    private String msg;\n\n    void a(String password) {\n        msg = \"pwd=\" + password;\n    }\n\n"
        "    void b() {\n        log.info(\"{}\", msg);\n    }\n}\n"))

    assert _log_rules(run_scan(repo, skip_comments=True)) == []


# ---- #5：带初始化式的声明 --------------------------------------------------------------------------------


def test_each_declarator_of_a_multi_declarator_declaration_is_tracked_on_its_own():
    """`String s = "x", t = "pwd=" + password;`：以前整段都算 s 的初始化式（干净的 s 被报），t 的那一段又被当成再赋值排除掉（真脏的 t 漏了）。"""
    src = "class A {\n    void f(String password) {\n        String s = \"x\", t = \"pwd=\" + password;\n        log.info(\"s={}\", s);\n        log.info(\"t={}\", t);\n    }\n}\n"
    mirror = src.replace('String s = "x", t = "pwd=" + password;', 'final Object s = "pwd=" + password, t = "x";')

    assert _tainted(src) == ["t<-password"]
    assert _tainted(mirror) == ["s<-password"]


def test_a_declaration_after_an_initializer_with_a_brace_body_is_not_swallowed():
    """初始化式里有花括号体（匿名类）时，`[^;]+` 停在体内第一个分号上：同一条语句里后面的声明被整段吞掉，再也不被匹配到，污点丢失。"""
    src = ("package p;\n\npublic class Svc {\n    Object r = new Thread() {\n        void a(String password) {\n            String s = \"x\";\n            s = \"pwd=\" + password;\n"
           "            log.info(\"{}\", s);\n        }\n    };\n}\n")

    assert _tainted(src) == ["s<-password"]


def test_a_declaration_in_a_for_header_ends_at_its_own_semicolon():
    """守卫：for 头里的声明在括号里，初始化式照样到它自己的分号为止——不能把循环体也算进去（循环体里用到的敏感变量会染脏它）。"""
    src = ("class A {\n    void f(String password, java.util.Iterator<String> it) {\n        for (String s = it.next(); s != null; s = it.next()) {\n"
           "            log.info(\"{}\", password);\n        }\n        log.info(\"s={}\", s);\n    }\n}\n")

    assert _tainted(src) == ["password"]          # 只有直接打印 password 的那一条；循环变量 s 不算脏


def test_a_comparison_in_one_declarator_does_not_hide_the_next_one():
    """`String s = n < 2 ? "x" : "y", t = password.toString();`：第一个声明符里有比较运算，尖括号没闭合——逗号后面先遇到 `=`，是比较不是泛型。"""
    src = ("class A {\n    void f(String password, int n) {\n        Object a = n >> 1, b = \"pwd=\" + password;\n"
           "        String s = n < 2 ? \"x\" : \"y\", t = password.toString();\n        log.info(\"b={}\", b);\n        log.info(\"t={}\", t);\n    }\n}\n")

    assert _tainted(src) == ["b<-password", "t<-password"]


def test_a_comma_inside_generic_arguments_is_not_a_declarator_separator():
    """守卫：泛型实参里的逗号不拆声明符。"""
    src = ("class A {\n    void f(String password) {\n        Object o = new java.util.HashMap<String, Integer>(java.util.Map.of(\"k\", 1));\n"
           "        String s = o.toString() + password;\n        log.info(\"s={}\", s);\n    }\n}\n")

    assert _tainted(src) == ["s<-password"]


def test_a_lambda_initializer_does_not_hide_the_declarations_inside_it():
    """守卫：lambda 体里的声明照常跟踪。"""
    src = ("class A {\n    void f(String password) {\n        Runnable q = () -> {\n            String t = \"y\";\n            t = \"pwd=\" + password;\n            log.info(\"{}\", t);\n        };\n    }\n}\n")

    assert _tainted(src) == ["t<-password"]


def test_typed_declarations_are_split_at_top_level_commas():
    from slr.scanners.log_scan import _typed_declarations

    masked = mask_comments_and_literals(
        "        String s = a + b, t = foo(x, y), u = new java.util.ArrayList<String>();\n        final Object o = { 1, 2 };\n"
        "        var v = () -> { int z = 1; return \"x\"; };\n        int notTracked = 1;\n")
    decls = _typed_declarations(masked)

    assert [(name, rhs) for _, name, rhs in decls] == [
        ("s", "a + b"), ("t", "foo(x, y)"), ("u", "new java.util.ArrayList<String>()"), ("o", "{ 1, 2 }"), ("v", '() -> { int z = 1; return    ; }')]      # 字面量掩码成 3 个空格
    assert [pos for pos, name, _ in decls] == [masked.index(name + " =") for name in ("s", "t", "u", "o", "v")]


# ---- #6 #7：var 强转的限定名、嵌套了三层的 import ---------------------------------------------------------


@pytest.mark.parametrize("imports, cast", [
    ("import a.dto.OtherDTO;\n", "OtherDTO.Mid.UserDO"),
    ("", "a.dto.OtherDTO.Mid.UserDO"),
    ("import a.dto.OtherDTO.Mid;\n", "Mid.UserDO"),
], ids=["outer-qualified", "fully-qualified", "imported-mid"])
def test_var_takes_its_type_from_a_cast_with_a_nested_type_name(tmp_path: Path, imports: str, cast: str):
    """强转那一支的限定段只认小写开头：第十轮放宽了三个限定名正则，漏了这一处。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, A + "OtherDTO.java", OTHER_DEEP)
    _write(repo, B + "Svc.java", "package b;\n\n" + imports + "\npublic class Svc {\n    void f(Object o) {\n        var u = (" + cast + ") o;\n" + LOG_U + "    }\n}\n")

    assert _whole(repo) == ["u (UserDO)"]


def test_a_deeply_nested_imported_class_can_be_used_by_its_simple_name(tmp_path: Path):
    """`import a.dto.OtherDTO.Mid.UserDO;` 之后写简单名：import 的候选只回退一层，够不到定义所在的包，被当成仓库外的类。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, A + "OtherDTO.java", OTHER_DEEP)
    _write(repo, B + "Svc.java", (
        "package b;\n\nimport a.dto.OtherDTO.Mid.UserDO;\n\npublic class Svc {\n    void f(java.util.List<UserDO> list) {\n        log.info(\"l={}\", list);\n    }\n}\n"))

    assert _whole(repo) == ["list (UserDO)"]


def test_an_import_of_an_outside_nested_class_is_still_decisive(tmp_path: Path):
    """守卫：逐层剥外层类只是多几个候选，剥到最后还是不在索引里就是仓库外的类。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/q/dto/UserDO.java", "package q.dto;\n\npublic class UserDO {\n" + SENS_FIELDS + "}\n")
    _write(repo, B + "Svc.java", "package b;\n\nimport com.ext.Outer.Mid.UserDO;\n\npublic class Svc {\n    void f(UserDO u) {\n" + LOG_U + "    }\n}\n")

    assert _whole(repo) == []


# ---- #8：全量扫描下链接和目标在同一个仓里 ---------------------------------------------------------------


def test_a_symlink_and_its_target_in_the_same_repo_are_scanned_once(tmp_path: Path):
    """全量扫描不再解析链接之后，指向仓内文件的链接和它的目标是同一份源码，被按两条路径各扫一遍：同一个问题报两次、文件数多计。
    留哪条路径：按路径算得上 POJO 的那条（POJO 检查只在它上面有）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/svc/Victim.java", "package svc;\n\npublic class Victim {\n    void f(String password) {\n        log.info(\"pwd={}\", password);\n    }\n}\n")
    _write(repo, "src/main/java/dto/Victim.java", "package dto;\n\npublic class Victim {\n}\n")
    _link(repo / "src/main/java/dto/Victim.java", repo / "src/main/java/svc/Victim.java")

    report = run_scan(repo, skip_comments=False, full_scan=True)

    assert _rule(report, "LOG_SENSITIVE_VAR") == [("src/main/java/dto/Victim.java", 5, "password")]
    assert report.meta.scanned_java_files == 1 and report.failures == []


def test_a_non_pojo_link_to_a_pojo_file_keeps_the_pojo_files_own_path(tmp_path: Path):
    """守卫：反过来的链接（非 POJO 目录下的路径指向 POJO 文件）留 POJO 文件自己的路径，POJO 检查不能丢。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/Real.java", "package dto;\n\n@lombok.Data\npublic class Real {\n    private String pwd;\n}\n")
    _link(repo / "src/main/java/svc/Link.java", repo / "src/main/java/dto/Real.java")

    report = run_scan(repo, skip_comments=False, full_scan=True)

    assert _rule(report, "FIELD_SENSITIVE") == [("src/main/java/dto/Real.java", 5, "Real.pwd")] and report.meta.scanned_java_files == 1


# ---- #9–#12：门禁工具 ------------------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("javac") is None, reason="需要 javac")
def test_the_fixture_check_also_compiles_the_base_files(monkeypatch, tmp_path: Path):
    """被符号链接顶掉的基准文件按目标取了键，内容从来没人编译过。现在基准提交里的文件单独编一组。"""
    dc = _corpus()
    original = dc.corpus
    replaced = dc.Case(
        "x_replaced_by_link", {"src/main/java/svc/Real.java": "package svc;\n\npublic class Real {\n}\n"},
        base={"README.md": "x\n", "src/main/java/dto/Victim.java": "package dto;\n\npublic class Victim {\n    private String x\n}\n"},     # 缺分号
        links=(("src/main/java/dto/Victim.java", "../svc/Real.java"),))
    monkeypatch.setattr(dc, "corpus", lambda: [replaced, next(c for c in original() if c.name == "c01_plain")])

    assert [row[0] for row in dc.invalid_fixtures(tmp_path)] == ["x_replaced_by_link（基准）"]


def test_the_gate_compares_pojo_summaries_too(capsys, tmp_path: Path):
    """门禁只比发现 / 失败 / 门禁，报告的 POJO 概览（pojo_summaries）不在比对范围。"""
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == "c01_plain")

    result = dc.scan_inproc(REPO, case, dc.build(case, tmp_path))

    assert result["pojo_summaries"] and dc.show_diff({"c": {"pojo_summaries": result["pojo_summaries"]}}, {"c": {"pojo_summaries": []}}) == 1
    assert "pojo_summaries" in capsys.readouterr().out


@pytest.mark.skipif(shutil.which("javac") is None, reason="需要 javac")
def test_a_broken_stub_is_reported_as_a_broken_stub(monkeypatch):
    """桩源码自己编译不过时，用到它的夹具会被整体判成非法 Java，报错还指向各个夹具。"""
    dc = _corpus()
    monkeypatch.setitem(dc._EVERY_PACKAGE_STUBS, "Logs", "public class Logs {\n    oops\n")

    with pytest.raises(RuntimeError, match="桩"):
        dc.javac_errors([{"p/Svc.java": "package p;\n\npublic class Svc {\n}\n"}])


def test_the_gate_names_the_cases_that_neither_tree_could_run(monkeypatch, capsys, tmp_path: Path):
    """两棵树上抛同样异常的夹具结果相同，门禁当作无差异——这个形态什么都没验证，也不留痕。"""
    dc = _corpus()
    monkeypatch.setattr(dc, "invalid_fixtures", lambda work: [])
    monkeypatch.setattr(sys, "argv", ["diff_corpus.py", "diff", "--a", "a", "--b", "b", "--work", str(tmp_path)])
    payload = json.dumps({
        "x_crashed_on_both": {"crashed": "ValueError: boom"},
        "y_skipped_on_both": {"skipped": "缺 java 或区域设置 C.UTF-8"},
        "z_fine": {"findings": [], "failures": [], "gate": "PASS"},
    })
    monkeypatch.setattr(dc.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout=payload, stderr=""))

    assert dc.main() == 2
    out = capsys.readouterr().out
    assert "x_crashed_on_both" in out and "y_skipped_on_both" in out and "z_fine" not in out


def test_a_reproducible_crash_on_one_tree_only_still_shows_up_as_a_difference(capsys):
    """守卫：只有一棵树崩了的夹具照旧算差异。"""
    dc = _corpus()

    assert dc.show_diff({"c": {"crashed": "ValueError: boom"}}, {"c": {"findings": [], "failures": [], "gate": "PASS"}}) == 1
    assert "crashed" in capsys.readouterr().out
