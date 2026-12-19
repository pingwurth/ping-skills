"""第十二轮 max 审查的回归测试。报的 18 条全部成立：5 条 important 里 4 条是第十一轮回修带出来的
（初始化式越过匿名类体染脏外层变量、try-with-resources 丢最后一个资源、继承 / 静态导入的外层类短写法漏报、
嵌套 import 剥层落到同包的同名 POJO），第 5 条是第十一轮新增的语料夹具没钉 pytest 期望；另有 6 条旧缺陷、7 条门禁工具的 nit。
核这 18 条的时候又带出三处：第 4 条的根是索引按「简单名 + 包」并成一桶（同包的顶层类和别的类的嵌套类同名时分不开），
这次连根修；lambda 块和匿名类方法体同款；带类型的 `String[]` 局部变量不在污点规则里（那条没并进这一轮，只修再赋值右边
是数组初始化器这一层）。

分组：初始化式里的嵌套体（#1）、try-with-resources（#2）、继承和静态导入的外层类（#3）、按定义分桶的类型索引（#4 #8 #14）、
多声明符与再赋值（#9 #11）、循环头里的变量（#10）、父类型上的注解（#6）、record 类型参数上的注解（#7）、全量扫描的链接去重（#12 #15）。
每条都是「这次要报对的」先红、配「原来报对的情形」的守卫；整批差异另由 tests/diff_corpus.py 拿回修前的代码逐用例核对。
门禁工具自己的改动（#5 #13 #16 #17 #18）在 test_twelfth_review_gate.py。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from slr.dictionary import load_catalog
from slr.engine import run_scan
from slr.java_parser import _extract_parents, parse_java_source
from slr.scanners.log_scan import load_log_config, scan_logs
from test_eighth_review import _plain_repo, _write
from test_tenth_review import _rule, _scan, _tainted

REPO = Path(__file__).resolve().parents[1]
J = "src/main/java/"
LOG_U = '        log.info("u={}", u);\n'
SENS_FIELDS = "        /** 身份证号 */\n        public String idCard;\n"
ANNO_TYPE = (
    "@java.lang.annotation.Target(java.lang.annotation.ElementType.TYPE_USE)\n@interface Anno {\n    String[] value() default {};\n}\n\n")
TOP_SENS = "package a.dto;\n\npublic class UserDO {\n" + SENS_FIELDS + "}\n"                  # 顶层的 a.dto.UserDO（敏感）
TOP_CLEAN = "package a.dto;\n\npublic class UserDO {\n    public String name;\n}\n"
NESTED_CLEAN = (                                                                            # a.dto.HolderVO.Mid.UserDO（干净）
    "package a.dto;\n\npublic class HolderVO {\n    public static class Mid {\n        public static class UserDO {\n"
    "            public String name;\n        }\n    }\n}\n")
NESTED_SENS = NESTED_CLEAN.replace("            public String name;\n", SENS_FIELDS)
SHALLOW_CLEAN = (                                                                           # a.dto.HolderVO.UserDO（干净，直接嵌一层）
    "package a.dto;\n\npublic class HolderVO {\n    public static class UserDO {\n        public String name;\n    }\n}\n")


def _whole(repo: Path, **kw) -> list[str]:
    return sorted(f.symbol for f in run_scan(repo, skip_comments=True, **kw).findings if f.rule_id == "LOG_WHOLE_POJO")


def _uses(svc: str, param: str = "UserDO u") -> str:
    """Svc 打印一个参数：整对象联动的符号。"""
    return "package b;\n\n" + svc + "\npublic class Svc {\n    void f(" + param + ") {\n" + LOG_U + "    }\n}\n"


def _log(src: str) -> list[tuple[str, str]]:
    """→ 一段 Java 里日志扫描报的 (规则, 符号)。"""
    return sorted((f.rule_id, f.symbol) for f in scan_logs("F.java", src, load_catalog(), load_log_config(), {}))


def _body(inner: str) -> str:
    """Svc 的一个方法：字段 password、use()，方法体由调用方给。"""
    return f"public class Svc {{\n    String password;\n\n    void use(Object o) {{\n    }}\n\n    void f(String password) {{\n{inner}    }}\n}}\n"


def _repo_with(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = _plain_repo(tmp_path / "repo")
    for rel, text in files.items():
        _write(repo, J + rel, text)
    return repo


# ---- #1：初始化式里的嵌套体不染脏外面声明的变量 ---------------------------------------------------------------

ANON_BODY = (
    "        Object r = new Thread() {\n            public void run() {\n                int z = 1;\n                use(password);\n            }\n        };\n"
    '        log.info("r={}", r);\n')


def test_identifiers_inside_an_anonymous_class_method_do_not_taint_the_declared_variable():
    """第十一轮 #5 让初始化式读整条语句，匿名类方法体里的引用跟着进了污点分类：r 是个 Thread，打印它不会打出 password。"""
    assert _log(_body(ANON_BODY)) == []


def test_identifiers_inside_a_lambda_block_do_not_taint_the_declared_variable():
    src = _body("        var r = (Runnable) () -> {\n            int z = 1;\n            use(password);\n        };\n" + '        log.info("r={}", r);\n')

    assert _log(src) == []


def test_a_json_call_inside_an_anonymous_class_body_does_not_mark_the_variable_as_json():
    src = _body(
        "        Object r = new Thread() {\n            public void run() {\n                int z = 1;\n                String j = JSON.toJSONString(this);\n            }\n        };\n"
        '        log.info("r={}", r);\n')

    assert _log(src) == []


def test_a_field_initializer_inside_an_anonymous_class_body_does_not_taint_the_variable():
    """窄形态：引用在第一个分号之前。旧正则 `[^;]+;` 停在第一个分号上，这种一直误报；字段进不了这个对象的 toString()。"""
    assert _log(_body("        Object r = new Thread() {\n            String v = password;\n        };\n" + '        log.info("r={}", r);\n')) == []


def test_a_double_brace_initializer_still_taints_the_variable():
    """守卫：`{{ put("k", password); }}` 是真脏——成员层的初始化块往对象里放了敏感值，toString() 会打出来。块里的控制流语句照样算。"""
    for init in ('            put("k", password);\n', '            if (password != null) {\n                put("k", password);\n            }\n'):
        src = _body("        var r = new java.util.HashMap<String, Object>() {{\n" + init + "        }};\n" + '        log.info("r={}", r);\n')

        assert _log(src) == [("LOG_SENSITIVE_VAR", "r<-password")]


def test_a_switch_expression_block_still_taints_the_variable():
    """守卫：switch 表达式的块和 case 的箭头块算出来的值就是这个变量的值。"""
    src = _body(
        "        int x = 1;\n        var r = switch (x) {\n            case 1 -> {\n                int z = 1;\n                yield password;\n            }\n"
        "            default -> \"\";\n        };\n" + '        log.info("r={}", r);\n')

    assert _log(src) == [("LOG_SENSITIVE_VAR", "r<-password")]


def test_an_array_initializer_still_taints_the_variable():
    assert _log(_body('        var t = new String[]{"pwd=" + password};\n' + '        log.info("t={}", t);\n')) == [
        ("LOG_SENSITIVE_VAR", "t<-password")]


# ---- #2：try-with-resources 的最后一个资源 -------------------------------------------------------------------


def _try(resources: str) -> str:
    return ("public class Svc {\n    java.io.StringReader wrap(String s) {\n        return new java.io.StringReader(s);\n    }\n\n"
            "    void f(String password) {\n        try (" + resources + ") {\n" + '            log.info("s={}", s);\n'
            + "        } catch (java.io.IOException e) {\n        }\n    }\n}\n")


def test_a_try_with_resources_declaration_is_tracked():
    """资源声明的初始化式在 `)` 处结束（try 自己的左括号在扫描起点之前）：第十一轮 #5 的扫描器把它当成落单的右括号，整条声明丢掉。"""
    assert _tainted(_try('var s = wrap("pwd=" + password)')) == ["s<-password"]
    assert _tainted(_try('var s = new java.io.StringReader("pwd=" + password)')) == ["s<-password"]


def test_the_last_resource_of_a_multi_resource_try_is_tracked():
    assert _tainted(_try('var a = wrap("x"); var s = wrap("pwd=" + password)')) == ["s<-password"]
    assert _tainted(_try('var s = wrap("pwd=" + password); var a = wrap("x")')) == ["s<-password"]


# ---- #3：继承来的成员类型、静态导入的嵌套类 -------------------------------------------------------------------


BASE = ("package a.dto;\n\npublic class Base {\n    public static class Inner {\n        public static class UserDO {\n" + SENS_FIELDS
        + "        }\n    }\n}\n")


def test_a_subclass_sees_the_member_types_of_its_parent(tmp_path: Path):
    """第十一轮 #1 把外层类的短写法改成按文件解析，可见范围里只有声明 / import / 同包 / 通配：Java 还让子类看到父类型的成员类型。
    `Svc extends Base` 里写 `Inner.UserDO` 是合法的，全局的短键又已经删了——两头都拿不到。"""
    repo = _repo_with(tmp_path, {"a/dto/Base.java": BASE})
    _write(repo, J + "b/Svc.java", "package b;\n\nimport a.dto.Base;\n\npublic class Svc extends Base {\n    void f(Inner.UserDO u) {\n" + LOG_U + "    }\n}\n")

    assert _whole(repo) == ["u (UserDO)"]


def test_a_member_type_inherited_through_two_levels_is_seen(tmp_path: Path):
    repo = _repo_with(tmp_path, {
        "a/dto/Base.java": BASE,
        "b/dto/Mid.java": "package b.dto;\n\nimport a.dto.Base;\n\npublic class Mid extends Base {\n}\n",
        "b/Svc.java": "package b;\n\nimport b.dto.Mid;\n\npublic class Svc extends Mid {\n    void f(Inner.UserDO u) {\n" + LOG_U + "    }\n}\n",
    })

    assert _whole(repo) == ["u (UserDO)"]


def test_a_member_type_of_an_unrelated_class_is_not_in_scope(tmp_path: Path):
    """守卫：没继承、没 import 就看不到别的类里的嵌套类。同包另有一个同名的顶层类时不能串过去。"""
    repo = _repo_with(tmp_path, {
        "b/dto/Base.java": BASE.replace("package a.dto;", "package b.dto;"),
        "b/UserDO.java": "package b;\n\npublic class UserDO {\n    public String name;\n}\n",
        "b/Svc.java": _uses("", "Inner.UserDO u"),
    })

    assert _whole(repo) == []


def test_a_statically_imported_nested_type_is_resolved_through_its_outer_class(tmp_path: Path):
    repo = _repo_with(tmp_path, {"a/dto/Base.java": BASE})
    _write(repo, J + "b/Svc.java", _uses("import static a.dto.Base.Inner;\n", "Inner.UserDO u"))

    assert _whole(repo) == ["u (UserDO)"]


def test_a_static_wildcard_import_brings_the_member_types_of_that_class(tmp_path: Path):
    repo = _repo_with(tmp_path, {"a/dto/Base.java": BASE})
    _write(repo, J + "b/Svc.java", _uses("import static a.dto.Base.*;\n", "Inner.UserDO u"))

    assert _whole(repo) == ["u (UserDO)"]


def test_a_static_import_of_a_member_does_not_hijack_a_same_named_outer_class(tmp_path: Path):
    """守卫：`import static x.dto.Holder.MEMBER` 只带进来 MEMBER 这个名字。之后写的 `Holder.UserDO` 是另一个 import 指的那个 Holder。"""
    repo = _repo_with(tmp_path, {
        "x/dto/Holder.java": "package x.dto;\n\npublic class Holder {\n    public static final int MEMBER = 1;\n\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n",
        "y/dto/Holder.java": "package y.dto;\n\npublic class Holder {\n    public static class UserDO {\n        public String name;\n    }\n}\n",
        "b/Svc.java": _uses("import static x.dto.Holder.MEMBER;\nimport y.dto.Holder;\n", "Holder.UserDO u"),
    })

    assert _whole(repo) == []


# ---- #4 #8 #14：类型索引按定义分桶 ------------------------------------------------------------------------------


def test_an_import_of_a_nested_class_resolves_to_that_definition_only(tmp_path: Path):
    """同包另有同名的顶层 POJO：import 指向的是嵌套的那个干净类。以前索引按「简单名 + 包」并成一桶，两个定义的字段混在一起。"""
    repo = _repo_with(tmp_path, {"a/dto/UserDO.java": TOP_SENS, "a/dto/HolderVO.java": NESTED_CLEAN, "b/Svc.java": _uses("import a.dto.HolderVO.Mid.UserDO;\n")})

    assert _whole(repo) == []


def test_an_import_of_a_sensitive_nested_class_next_to_a_clean_top_level_one_is_reported(tmp_path: Path):
    repo = _repo_with(tmp_path, {"a/dto/UserDO.java": TOP_CLEAN, "a/dto/HolderVO.java": NESTED_SENS, "b/Svc.java": _uses("import a.dto.HolderVO.Mid.UserDO;\n")})

    assert _whole(repo) == ["u (UserDO)"]


@pytest.mark.parametrize("spelling, imports, nested", [
    ("a.dto.HolderVO.Mid.UserDO u", "", NESTED_CLEAN),                   # 全限定
    ("HolderVO.Mid.UserDO u", "import a.dto.HolderVO;\n", NESTED_CLEAN),  # 短写法，隔了一层
    ("HolderVO.UserDO u", "import a.dto.HolderVO;\n", SHALLOW_CLEAN),     # 短写法，直接嵌一层
    ("UserDO u", "import a.dto.HolderVO.UserDO;\n", SHALLOW_CLEAN),       # 两层链的 import，写简单名
], ids=["fully-qualified", "outer-qualified", "outer-qualified-shallow", "simple-after-nested-import"])
def test_a_nested_type_next_to_a_same_named_top_level_pojo_resolves_to_its_own_definition(tmp_path: Path, spelling: str, imports: str, nested: str):
    sensitive = nested.replace("            public String name;\n", SENS_FIELDS) if nested is NESTED_CLEAN else nested.replace("        public String name;\n", SENS_FIELDS)
    for top, holder, expected in ((TOP_SENS, nested, []), (TOP_CLEAN, sensitive, ["u (UserDO)"])):
        repo = _repo_with(tmp_path / ("sensitive" if expected else "clean"), {"a/dto/UserDO.java": top, "a/dto/HolderVO.java": holder, "b/Svc.java": _uses(imports, spelling)})

        assert _whole(repo) == expected


def test_an_import_of_a_nested_class_in_an_unindexed_outer_class_does_not_fall_back_to_a_same_named_pojo(tmp_path: Path):
    """外层类没进索引（文件名带非 POJO 后缀）：import 是决定性的，不能剥掉外层类之后落到同包的同名 POJO 上。
    第十一轮为 t52 加的逐层剥在这里剥过头（HEAD 本来也错，第十轮修好，第十一轮又带回来）。"""
    repo = _repo_with(tmp_path, {
        "a/dto/HolderUtil.java": NESTED_CLEAN.replace("HolderVO", "HolderUtil"), "a/dto/UserDO.java": TOP_SENS,
        "b/Svc.java": _uses("import a.dto.HolderUtil.Mid.UserDO;\n"),
    })

    assert _whole(repo) == []


def test_an_outer_class_name_in_lower_case_is_stripped_from_the_import(tmp_path: Path):
    """#14：外层类名小写开头（合法的 Java）——以前按「段首大写」判断是不是外层类，剥不下去，简单名的引用漏报（HEAD 会报）。"""
    repo = _repo_with(tmp_path, {
        "a/dto/wrapper.java": "package a.dto;\n\npublic class wrapper {\n    public static class UserVO {\n" + SENS_FIELDS + "    }\n}\n",
        "b/Svc.java": _uses("import a.dto.wrapper.UserVO;\n", "UserVO u"),
    })

    assert _whole(repo) == ["u (UserVO)"]


# ---- #8：同包别的文件里的嵌套类名不在作用域里 -------------------------------------------------------------------


HOLDER_P = "package a.dto;\n\npublic class Holder {\n    public static class p {\n        public static class UserDO {\n            public String pwd;\n        }\n    }\n}\n"
PKG_USERDO = "package p;\n\npublic class UserDO {\n    public String name;\n}\n"
def _same_pkg(param: str) -> str:
    return "package a.dto;\n\npublic class Svc {\n    void f(" + param + ") {\n" + LOG_U + "    }\n}\n"


def test_a_nested_class_of_another_file_in_the_same_package_is_not_in_scope_by_its_simple_name(tmp_path: Path):
    """同包的 Svc 写 `p.UserDO`：p 是包名，指的是包 p 的干净类。Holder 里嵌了一个叫 p 的类，Java 里不在 Svc 的作用域内。"""
    repo = _repo_with(tmp_path, {"a/dto/Holder.java": HOLDER_P, "p/UserDO.java": PKG_USERDO, "a/dto/Svc.java": _same_pkg("p.UserDO")})

    assert _whole(repo) == []


def test_a_nested_class_reached_through_its_outer_class_in_the_same_package_is_reported(tmp_path: Path):
    repo = _repo_with(tmp_path, {"a/dto/Holder.java": HOLDER_P, "a/dto/Svc.java": _same_pkg("Holder.p.UserDO u")})

    assert _whole(repo) == ["u (UserDO)"]


# ---- #6 #7：类头里的注解 ----------------------------------------------------------------------------------------


def test_annotations_on_a_parent_type_do_not_hide_the_parent():
    """合法的写法：注解在简单类名前面，或者在限定名和简单类名之间。"""
    assert _extract_parents(" implements @Anno UserIF") == [("UserIF", "")]
    assert _extract_parents(" implements q.dto.@Anno UserIF") == [("UserIF", "q.dto")]
    assert _extract_parents(' implements @Anno({"x"}) UserIF, OtherIF') == [("UserIF", ""), ("OtherIF", "")]
    assert _extract_parents(' implements q.dto.@Anno({"x"}) UserIF') == [("UserIF", "q.dto")]


@pytest.mark.parametrize("header", ["implements UserIF", "implements @Anno UserIF", "implements q.dto.@Anno UserIF",
                                    'implements @Anno({"x"}) UserIF', 'implements q.dto.@Anno({"x"}) UserIF'])
def test_a_class_implementing_an_annotated_interface_passes_its_sensitivity_to_the_interface(tmp_path: Path, header: str):
    repo = _repo_with(tmp_path, {
        "q/dto/UserIF.java": "package q.dto;\n\npublic interface UserIF {\n}\n",
        "b/dto/UserVO.java": "package b.dto;\n\nimport q.dto.UserIF;\n\n" + ANNO_TYPE + "public class UserVO " + header + " {\n" + SENS_FIELDS + "}\n",
        "b/Svc.java": _uses("import q.dto.UserIF;\n", "UserIF u"),
    })

    assert _whole(repo) == ["u (UserIF)"]


@pytest.mark.parametrize("type_params", ["<T>", "<@Deprecated T>", '<@SuppressWarnings("unchecked") T>', '<@Anno({"x"}) T>'])
def test_record_components_survive_annotations_on_the_type_parameter(type_params: str):
    """组件括号以前用 find("(") 找：类型参数上带实参的注解时停在注解的括号上，组件全丢。"""
    source = "package dto;\n\n" + ANNO_TYPE + "public record R" + type_params + "(String password, String remark) {\n}\n"

    record = next(c for c in parse_java_source(source) if c.name == "R")

    assert [f.name for f in record.fields] == ["password", "remark"]


def test_a_record_with_an_annotated_type_parameter_keeps_its_fields_in_the_index(tmp_path: Path):
    repo = _repo_with(tmp_path, {"dto/R.java": "package dto;\n\n" + ANNO_TYPE + 'public record R<@SuppressWarnings("unchecked") T>(String password) {\n}\n'})
    report = run_scan(repo, skip_comments=True)

    assert _rule(report, "FIELD_SENSITIVE") == [(J + "dto/R.java", 8, "R.password")]
    assert _rule(report, "TOSTRING_MISSING") == [(J + "dto/R.java", 8, "R")]


# ---- #9 #11：多声明符、再赋值的右边 ----------------------------------------------------------------------------


def test_a_declarator_without_an_initializer_in_a_multi_declarator_statement_is_tracked():
    src = "public class Svc {\n    void f(String password) {\n        String s = \"a\", multi;\n        multi = password;\n        log.info(\"m={}\", multi);\n    }\n}\n"

    assert _tainted(src) == ["multi<-password"]


def test_declarators_after_a_bare_one_are_still_read():
    src = "public class Svc {\n    void f(String password) {\n        String a = \"x\", b, c = \"pwd=\" + password;\n        log.info(\"c={}\", c);\n    }\n}\n"

    assert _tainted(src) == ["c<-password"]


def test_a_reassignment_with_an_array_initializer_is_read():
    src = ('public class Svc {\n    void f(String password) {\n        var t = new String[]{"safe"};\n        t = new String[]{"pwd=" + password};\n'
           '        log.info("t={}", t);\n    }\n}\n')

    assert _tainted(src) == ["t<-password"]


def test_a_c_style_array_declarator_in_a_multi_declarator_statement_is_tracked():
    src = ('public class Svc {\n    void f(String password) {\n        String s = "x", t[] = {"safe"};\n        t = new String[]{"pwd=" + password};\n'
           '        log.info("t={}", t);\n    }\n}\n')

    assert _tainted(src) == ["t<-password"]


# ---- #10：循环头里声明的变量 -------------------------------------------------------------------------------------


FOR_SVC = ("public class Svc {{\n    private String s = \"field-safe\";\n\n    void f(String password) {{\n        for ({}) {{\n"
           "            log.info(\"in={{}}\", s);\n        }}\n        log.info(\"field={{}}\", s);\n    }}\n}}\n")


def test_a_variable_declared_in_a_for_header_is_tainted_only_inside_the_loop():
    """for 头里声明的 s 只在循环里有作用域：循环之后打印的是同名字段。以前污点管到方法结尾，第 8 行也报。"""
    src = FOR_SVC.format("String s = password; s.length() > 1; s = s.substring(1)")

    assert [(row[1], row[2]) for row in _scan(src)] == [(6, "s<-password")]


def test_a_for_header_variable_in_a_loop_without_braces_is_tainted_only_in_the_loop():
    src = ("public class Svc {\n    private String s = \"field-safe\";\n\n    void f(String password) {\n"
           "        for (String s = password; s.length() > 1; s = s.substring(1)) log.info(\"in={}\", s);\n"
           "        log.info(\"field={}\", s);\n    }\n}\n")

    assert [(row[1], row[2]) for row in _scan(src)] == [(5, "s<-password")]


# ---- #12 #15：全量扫描的链接去重 ---------------------------------------------------------------------------------


def test_two_dangling_symlinks_to_the_same_missing_target_are_each_reported(tmp_path: Path):
    repo = _plain_repo(tmp_path / "repo")
    for rel in ("l1/A.java", "l2/B.java"):
        path = repo / rel
        path.parent.mkdir(parents=True)
        path.symlink_to("../missing/X.java")
    report = run_scan(repo, full_scan=True, skip_comments=True)

    assert sorted((f.step, f.file) for f in report.failures) == [("file_missing", "l1/A.java"), ("file_missing", "l2/B.java")]
    assert report.meta.scanned_java_files == 2


def test_a_hard_link_is_scanned_once_in_a_full_scan(tmp_path: Path):
    repo = _repo_with(tmp_path, {"dto/UserVO.java": "package dto;\n\npublic class UserVO {\n    public String password;\n}\n"})
    os.link(repo / (J + "dto/UserVO.java"), repo / (J + "dto/UserVOHard.java"))
    report = run_scan(repo, full_scan=True, skip_comments=True)

    assert [f.file for f in report.findings if f.rule_id == "FIELD_SENSITIVE"] == [J + "dto/UserVO.java"]
    assert report.meta.scanned_java_files == 1


def test_a_lambda_invoked_in_place_still_taints_the_variable():
    """守卫：lambda 的体只在「整个初始化式就是这条 lambda」时才不算——外面还接着调用，结果就是它的返回值。"""
    src = _body("        var s = ((java.util.function.Supplier<String>) () -> {\n            return password;\n        }).get();\n"
                '        log.info("s={}", s);\n')

    assert _log(src) == [("LOG_SENSITIVE_VAR", "s<-password")]


def test_a_reassignment_rhs_reads_nested_braces_inside_an_array_initializer():
    """数组初始化器里嵌着括号里的 lambda 体：花括号要照常配平，不然 lambda 的右花括号会被当成初始化器的结尾。"""
    src = _body('        var t = new String[]{"safe"};\n        t = new String[]{String.valueOf((java.util.function.Supplier<String>) () -> {\n'
                '            return password;\n        })};\n' + '        log.info("t={}", t);\n')

    assert _log(src) == [("LOG_SENSITIVE_VAR", "t<-password")]


def test_a_reassignment_whose_rhs_is_a_lambda_does_not_taint_either():
    """再赋值和带初始化式的声明同一个口径：整个右边就是一条 lambda 时，它的体不算；lambda 当实参传进去（l26）照旧算。"""
    src = _body("        Object s = \"x\";\n        s = (Runnable) () -> {\n            int z = 1;\n            use(password);\n        };\n"
                '        log.info("s={}", s);\n')

    assert _log(src) == []
