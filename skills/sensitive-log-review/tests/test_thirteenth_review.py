"""第十三轮 max 审查的回归测试。报的 22 条全部成立：10 条 important 里 8 条是第十二轮回修带出来的（类头里的父类型写成外层类链时
inherited() 无限重入、匿名类重写的 toString() 被当普通方法体抹掉、多资源 try 第二个资源的作用域、同文件同名类出现在两层嵌套、
冒号式 case 块、嵌套数组初始化器的第一个元素、兄弟类的父类型拍平压过同包的外层类、裸简单名不查继承来的成员类型），另 2 条是 keep 块里
带标号的语句块、钉住的期望行丢了 severity / data_level；另有 4 条旧缺陷（匿名类成员层的块值字段初始化式、第一个声明符没有初始化式、
无花括号 for 的体是带花括号的语句、再赋值右边是非数组的花括号形态）和 8 条 nit。

分组：父类型的解析（#1 #7 #8）、同文件同名的成员类型（#4）、初始化式里的块（#2 #5 #6 #9 #11）、声明与作用域（#3 #12 #13 #16）、
再赋值的右边（#14）、成员层的方法体（#20）、死代码（#15 #21）。每条都是「这次要报对的」先红、配「原来报对的情形」的守卫；
整批差异另由 tests/diff_corpus.py 拿回修前的代码逐用例核对。门禁工具自己的改动（#10 #17 #18 #19）在 test_thirteenth_review_gate.py。"""

from __future__ import annotations

import inspect
from pathlib import Path

from slr.dictionary import load_catalog
from slr.engine import _Scope, run_scan
from slr.scanners import log_scan
from slr.scanners.log_scan import _typed_declaration_spans, load_log_config, mask_comments_and_literals, scan_logs
from test_eighth_review import _plain_repo, _write
from test_twelfth_review import J, SENS_FIELDS, _body, _log, _repo_with

LOG_I = '        log.info("i={}", i);\n'
SECRET = "package a.dto;\n\npublic class SecretVO {\n" + SENS_FIELDS + "}\n"      # 顶层的 a.dto.SecretVO（敏感）


def _whole(repo: Path) -> list[str]:
    """LOG_WHOLE_POJO 的符号。同名类有好几个定义时符号后面带着类型名（u (UserDO)），只取变量名。"""
    return sorted(f.symbol.split(" ")[0] for f in run_scan(repo, skip_comments=True).findings if f.rule_id == "LOG_WHOLE_POJO")


CASE_LABELS = ("case String s ->", "case java.lang.String s ->", "case final String s ->", "case String s:")      # 都是 javac 认的写法


def _rules(src: str) -> list[tuple[str, int, str]]:
    """→ 一段 Java 里日志扫描报的 (规则, 行, 符号)。"""
    return sorted((f.rule_id, f.line, f.symbol) for f in scan_logs("F.java", src, load_catalog(), load_log_config(), {}))


def _line_of(src: str, needle: str) -> int:
    return next(i for i, line in enumerate(src.splitlines(), 1) if needle in line)


def _sensitive_lines(src: str, *needles: str) -> list[tuple[str, int, str]]:
    """→ 这几行各自该报的那一条（都是 s<-password）。"""
    return [("LOG_SENSITIVE_VAR", _line_of(src, needle), "s<-password") for needle in needles]


# ---- #1：类头里的父类型写成外层类链，外层类只靠同包看得见 ---------------------------------------------------------

OUTER = (                                                                                    # a.dto.Outer.UserIF.Inner（敏感）
    "package a.dto;\n\npublic class Outer {\n    public interface UserIF {\n        class Inner {\n" + SENS_FIELDS +
    "        }\n    }\n}\n")
SVC_SAME_PACKAGE = "package a.dto;\n\npublic class Svc implements Outer.UserIF {\n    void f(Inner i) {\n" + LOG_I + "    }\n}\n"


def test_extending_a_member_type_written_as_an_outer_chain_of_a_same_package_class_scans(tmp_path: Path):
    """类头里写 implements Outer.UserIF、Outer 没 import、只靠同包看得见：解析它时要回头问「这个文件继承了什么」，
    原先无限重入（RecursionError），整个仓扫不出来。修好后继承来的成员类型 Inner 也认得出。"""
    repo = _repo_with(tmp_path, {J + "a/dto/Outer.java": OUTER, J + "a/dto/Svc.java": SVC_SAME_PACKAGE})

    assert _whole(repo) == ["i"]


def test_guard_the_same_header_with_the_outer_class_imported(tmp_path: Path):
    """守卫：Outer 逐项 import 的写法四棵树原来就正常。"""
    repo = _repo_with(tmp_path, {
        J + "a/dto/Outer.java": OUTER,
        J + "b/Svc.java": SVC_SAME_PACKAGE.replace("package a.dto;\n\n", "package b;\n\nimport a.dto.Outer;\n\n"),
    })

    assert _whole(repo) == ["i"]


# ---- #7 #8：继承来的成员类型 -------------------------------------------------------------------------------
# 父类型是按整个文件记的（分不清是文件里哪个类型继承来的），所以继承来的同名成员类型和另外解析出来的那个取并集，不压过它、也不被它压过：
# 类体里 Java 的规则是继承成员遮蔽同包的顶层类和单类型 import（javac 钉过），取并集两边都不会漏。


def _base_with_nested(files: dict[str, str], nested: str) -> dict[str, str]:
    return {J + "a/dto/Base.java": "package a.dto;\n\npublic class Base {\n    public static class UserDO {\n" + nested + "    }\n}\n", **files}


SAME_PACKAGE_CLEAN = "package a.dto;\n\npublic class UserDO {\n    public String name;\n}\n"      # 同包的顶层 a.dto.UserDO（干净）


def test_a_bare_name_resolves_to_the_member_type_inherited_from_the_parent_same_package(tmp_path: Path):
    """Svc extends Base，Base 里嵌着敏感的 UserDO，同包另有干净的顶层 UserDO：类体里裸写的 UserDO 是继承来的那个（遮蔽同包的顶层类）。
    第十二轮把索引按定义分桶之后，裸简单名只按同包 / 通配解析，落到干净的那个上。"""
    repo = _repo_with(tmp_path, _base_with_nested({
        J + "a/dto/UserDO.java": SAME_PACKAGE_CLEAN,
        J + "a/dto/Svc.java": "package a.dto;\n\npublic class Svc extends Base {\n    void f(UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n",
    }, SENS_FIELDS))

    assert _whole(repo) == ["u"]


def test_a_bare_name_resolves_to_the_member_type_inherited_from_the_parent_wildcard_import(tmp_path: Path):
    repo = _repo_with(tmp_path, _base_with_nested({
        J + "a/dto/UserDO.java": SAME_PACKAGE_CLEAN,
        J + "b/Svc.java": "package b;\n\nimport a.dto.*;\n\npublic class Svc extends a.dto.Base {\n    void f(UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n",
    }, SENS_FIELDS))

    assert _whole(repo) == ["u"]


def test_guard_the_parent_member_type_without_a_same_name_top_level_class(tmp_path: Path):
    repo = _repo_with(tmp_path, _base_with_nested({
        J + "a/dto/Svc.java": "package a.dto;\n\npublic class Svc extends Base {\n    void f(UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n",
    }, SENS_FIELDS))

    assert _whole(repo) == ["u"]


def test_an_inherited_member_type_counts_on_top_of_the_same_package_one_even_when_it_is_the_clean_one(tmp_path: Path):
    """并集的另一头，记下来：继承来的是干净的、同包顶层的是敏感的。类体里真正用的是继承来的那个（不漏），这里照样报——
    父类型按整个文件记，分不清，宁多报不漏报。"""
    repo = _repo_with(tmp_path, _base_with_nested({
        J + "a/dto/UserDO.java": "package a.dto;\n\npublic class UserDO {\n" + SENS_FIELDS + "}\n",
        J + "a/dto/Svc.java": "package a.dto;\n\npublic class Svc extends Base {\n    void f(UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n",
    }, "        public String name;\n"))

    assert _whole(repo) == ["u"]


def test_a_field_typed_with_a_bare_name_sees_the_member_type_inherited_by_the_declaring_class(tmp_path: Path):
    """同一处另一个消费点：POJO 的字段类型。CardVO extends Base，字段写成裸的 UserDO——敏感度沿着它传到 CardVO 上。"""
    repo = _repo_with(tmp_path, _base_with_nested({
        J + "a/dto/UserDO.java": SAME_PACKAGE_CLEAN,
        J + "a/dto/CardVO.java": "package a.dto;\n\npublic class CardVO extends Base {\n    private UserDO user;\n}\n",
        J + "b/Svc.java": "package b;\n\nimport a.dto.CardVO;\n\npublic class Svc {\n    void f(CardVO c) {\n        log.info(\"c={}\", c);\n    }\n}\n",
    }, SENS_FIELDS))

    assert _whole(repo) == ["c"]


BASEVO_NVO = "package a.dto;\n\npublic class BaseVO {\n    public static class NVO {\n        public String name;\n    }\n}\n"      # a.dto.BaseVO.NVO（干净）
B_NVO_SENS = (                                                                               # b.NVO.UserDO（敏感）
    "package b;\n\npublic class NVO {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n")


def test_a_sibling_classs_parent_does_not_override_the_same_package_outer_class(tmp_path: Path):
    """Svc 里嵌了个 Inner extends BaseVO（BaseVO 里嵌着同名的 NVO）：Svc.f 写的 NVO.UserDO 是同包的 b.NVO 里的那个。
    原先父类型拍平成整个文件的继承，继承来的 NVO 压过了同包的。"""
    svc = "package b;\n\npublic class Svc {\n    static class Inner extends a.dto.BaseVO {\n    }\n\n    void f(NVO.UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n"
    repo = _repo_with(tmp_path, {J + "a/dto/BaseVO.java": BASEVO_NVO, J + "b/NVO.java": B_NVO_SENS, J + "b/Svc.java": svc})

    assert _whole(repo) == ["u"]


def test_guard_the_same_package_outer_class_without_the_sibling(tmp_path: Path):
    svc = "package b;\n\npublic class Svc {\n    void f(NVO.UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n"
    repo = _repo_with(tmp_path, {J + "a/dto/BaseVO.java": BASEVO_NVO, J + "b/NVO.java": B_NVO_SENS, J + "b/Svc.java": svc})

    assert _whole(repo) == ["u"]


# ---- #4：同文件同名类出现在两层嵌套 -----------------------------------------------------------------------------


def _top(two_levels: bool) -> str:
    """Top.UserDO 干净；两层的那种里 Top.Mid.UserDO 的字段是敏感的 SecretVO（经字段传播变脏）。"""
    if two_levels:
        return (
            "package a.dto;\n\npublic class Top {\n    public static class UserDO {\n        public String name;\n    }\n\n"
            "    public static class Mid {\n        public static class UserDO {\n            public SecretVO item;\n\n            void f(UserDO u) {\n"
            "                log.info(\"u={}\", u);\n            }\n        }\n    }\n}\n")
    return (
        "package a.dto;\n\npublic class Top {\n    public static class UserDO {\n        public SecretVO item;\n\n        void f(UserDO u) {\n"
        "        log.info(\"u={}\", u);\n    }\n}\n")


def test_a_bare_name_declared_at_two_nesting_levels_in_one_file_takes_the_union(tmp_path: Path):
    """Top.UserDO 和 Top.Mid.UserDO 同名：Mid 里裸写的 UserDO 是里层的那个，原先按「本文件的成员类型」只落到外层干净的那个上。"""
    assert _whole(_repo_with(tmp_path, {J + "a/dto/SecretVO.java": SECRET, J + "a/dto/Top.java": _top(two_levels=True)})) == ["u"]


def test_guard_the_same_name_declared_at_one_level(tmp_path: Path):
    assert _whole(_repo_with(tmp_path, {J + "a/dto/SecretVO.java": SECRET, J + "a/dto/Top.java": _top(two_levels=False)})) == ["u"]


# ---- #2 #11：匿名类的 toString() 和成员层的字段初始化式 -----------------------------------------------------------


def _anon(members: str, var: str = "v") -> str:
    return _body("        Object " + var + ' = new Object() {\n' + members + "        };\n" + '        log.info("' + var + '={}", ' + var + ");\n")


def test_an_anonymous_class_tostring_override_taints_the_variable():
    """打印这个对象走的就是它的 toString()：重写的方法体里拼了 password，打印得出来。"""
    src = _anon("            @Override\n            public String toString() {\n                return password;\n            }\n")

    assert _log(src) == [("LOG_SENSITIVE_VAR", "v<-password")]


def test_only_a_method_actually_named_tostring_counts():
    """守卫：方法名长得像的不算，普通方法体照旧不算。"""
    for name in ("toStr", "aToString", "toStringOf", "run"):
        assert _log(_anon(f"            public String {name}() {{\n                return password;\n            }}\n")) == []


def test_a_tostring_overload_with_parameters_is_not_the_one_printing():
    """toString(int mode) 是重载：打印对象走的是无参的 toString()。只认方法名会把重载也算成打印得出来——修这一轮 #2 时带出来的误报。"""
    for params in ("int mode", "final int mode", "Object... parts"):
        assert _log(_anon(f"            public String toString({params}) {{\n                return password;\n            }}\n")) == []


def test_tostring_counts_however_far_the_parentheses_are_from_the_name():
    """名字和括号之间隔多少空白（含换行）都算重写：回看原先只有 12 个字符的窗口。"""
    for gap in ("     ", "\n            "):
        src = _anon("            public String toString" + gap + "() {\n                return password;\n            }\n")

        assert _log(src) == [("LOG_SENSITIVE_VAR", "v<-password")]


def test_a_tostring_override_on_an_object_stored_in_a_field_of_the_anonymous_class_does_not_taint():
    """再嵌一层：toString() 是字段里存的那个对象的，外面这个对象的 toString() 打不出它。"""
    src = _anon(
        "            Object inner = new Object() {\n                @Override\n                public String toString() {\n                    return password;\n                }\n            };\n")

    assert _log(src) == []


def test_a_block_valued_field_initializer_inside_an_anonymous_class_does_not_taint_the_variable():
    """字段初始化式里是 lambda 块、双花括号、switch 表达式的块、嵌套的匿名类：都是字段的值，打印外面这个对象打不出。"""
    fields = (
        "Runnable r = () -> {\n                use(password);\n            };\n",
        "java.util.Map<String, Object> m = new java.util.HashMap<String, Object>() {{\n                put(\"k\", password);\n            }};\n",
        "int x = 1;\n            String y = switch (x) {\n                case 1 -> {\n                    yield password;\n                }\n                default -> \"\";\n            };\n",
    )
    for field in fields:
        assert _log(_anon("            " + field)) == []


# ---- #5 #6 #9：初始化式里的块 ---------------------------------------------------------------------------------

def _switch(first_case: str, default_case: str) -> str:
    """String a = switch (x) { <第一个 case> <default> }; 随后打印 a。一个 switch 里冒号式和箭头式不能混用。"""
    return _body('        int x = 1;\n        String a = switch (x) {\n            ' + first_case + "            " + default_case
                 + '\n        };\n' + '        log.info("a={}", a);\n')


COLON_DEFAULT = 'default:\n                yield "b";'
ARROW_DEFAULT = 'default -> "b";'


def test_a_colon_style_case_block_of_a_switch_expression_taints_the_variable():
    """case 1: { yield …; }：块的前一个字符是冒号，原先落到「认不出的块」上被抹掉。"""
    src = _switch('case 1: {\n                yield "v=" + password;\n            }\n', COLON_DEFAULT)

    assert _log(src) == [("LOG_SENSITIVE_VAR", "a<-password")]


def test_a_labeled_block_inside_a_kept_block_taints_the_variable():
    """lbl: { yield …; }：带标号的语句块，执行时照样走到。"""
    src = _switch('case 1 -> {\n                lbl: {\n                    yield "v=" + password;\n                }\n            }\n', ARROW_DEFAULT)

    assert _log(src) == [("LOG_SENSITIVE_VAR", "a<-password")]


def test_the_first_element_of_a_nested_array_initializer_taints_the_variable():
    """{{"k", password}, {"z"}}：里层的左花括号紧跟在外层的左花括号后面。"""
    assert _log(_body('        var m = new String[][] {{"k", password}, {"z"}};\n' + '        log.info("m={}", m);\n')) == [
        ("LOG_SENSITIVE_VAR", "m<-password")]


def test_guard_the_second_element_of_a_nested_array_initializer():
    assert _log(_body('        var m = new String[][] {{"k"}, {"z", password}};\n' + '        log.info("m={}", m);\n')) == [
        ("LOG_SENSITIVE_VAR", "m<-password")]


# ---- #3：多资源 try --------------------------------------------------------------------------------------------


def _try(resources: str) -> str:
    return ("public class Svc {\n    private String s = \"field-safe\";\n\n    java.io.StringReader wrap(String x) {\n"
            "        return new java.io.StringReader(x);\n    }\n\n    void f(String password) {\n        try (" + resources + ") {\n"
            + '            log.info("in={}", s);\n        } catch (Exception e) {\n        }\n' + '        log.info("field={}", s);\n    }\n}\n')


def test_a_dirty_second_resource_of_a_try_with_resources_is_tainted_only_inside_the_try():
    """资源之间隔着分号，第二个资源往回找 try 的左括号被分号挡住，作用域退化到方法块：try 块之后打印同名字段也报。"""
    src = _try('var a = wrap("x"); var s = wrap("pwd=" + password)')

    assert _rules(src) == _sensitive_lines(src, "in={}")


def test_a_dirty_middle_resource_of_a_three_resource_try_is_tainted_only_inside_the_try():
    src = _try('var a = wrap("x"); var s = wrap("pwd=" + password); var z = wrap("y")')

    assert _rules(src) == _sensitive_lines(src, "in={}")


NESTED_IN_RESOURCE = (
    "public class Svc {\n    interface Fn {\n        int get();\n    }\n\n    int run(Fn f) {\n        return f.get();\n    }\n\n"
    "    java.io.Closeable wrap(Object x) {\n        return null;\n    }\n\n    private String s = \"field-safe\";\n\n"
    "    void f(String password) {\n        try (var a = wrap(")


def test_a_declaration_inside_a_body_nested_in_a_resource_does_not_make_the_same_named_field_a_local():
    """资源初始化式里的 lambda 体、匿名类体里面声明的变量是那个块自己的，不是资源，作用域不该扩到 try 块：
    try 块里再赋值的 `s` 是同名字段，照旧不跟踪（跟踪了的话这里会报 s<-password）。"""
    for nested, tail in (
        ("run(() -> {\n                String s = password;\n                return s.length();\n            })", ")"),
        ("new Object() {\n                String s = password;\n            }", ")"),
    ):
        src = (NESTED_IN_RESOURCE + nested + tail + ") {\n" + "        s = password;\n" + '        log.info("in={}", s);\n'
               "        } catch (Exception e) {\n        }\n" + '        log.info("field={}", s);\n    }\n}\n')

        assert _rules(src) == [], nested


def test_guard_a_dirty_first_resource_of_a_multi_resource_try():
    src = _try('var s = wrap("pwd=" + password); var a = wrap("x")')

    assert _rules(src) == _sensitive_lines(src, "in={}")


# ---- #12：第一个声明符没有初始化式 ------------------------------------------------------------------------------


def test_a_declaration_whose_first_declarator_has_no_initializer_is_still_tracked():
    assert _log(_body('        String a, b = "pwd=" + password;\n' + '        log.info("b={}", b);\n')) == [("LOG_SENSITIVE_VAR", "b<-password")]
    assert _log(_body("        String a, b;\n        b = password;\n" + '        log.info("b={}", b);\n')) == [("LOG_SENSITIVE_VAR", "b<-password")]
    assert _log(_body('        String a, b = "x", c = "pwd=" + password;\n' + '        log.info("c={}", c);\n')) == [("LOG_SENSITIVE_VAR", "c<-password")]


def test_typed_lambda_parameters_do_not_make_a_same_named_field_a_local():
    """(String s, String t) -> {…} 的参数表长得像「第一个声明符没有初始化式」：那不是声明语句，作用域不能算到外面这个块上——
    不然 lambda 之后给同名字段赋值会被当成局部变量的再赋值跟踪（字段的再赋值不跟踪）。"""
    src = ("public class Svc {\n    interface Fn {\n        int get(String x, String y);\n    }\n\n    int run(Fn f) {\n"
           "        return f.get(\"a\", \"b\");\n    }\n\n    private String s = \"field-safe\";\n\n    void f(String password) {\n"
           "        run((String s, String t) -> {\n            return s.length() + t.length();\n        });\n        s = password;\n"
           + '        log.info("s={}", s);\n    }\n}\n')

    assert _rules(src) == []
    # switch 的 case 标签里声明的模式变量（单模式才是合法 Java：一个标签里不能有两个绑定模式）不记成带初始化式的声明
    for label in CASE_LABELS:
        masked = mask_comments_and_literals("public class Svc {\n    void f(Object x) {\n        switch (x) {\n            " + label + " {\n            }\n        }\n    }\n}\n")

        assert _typed_declaration_spans(masked) == ([], []), label


def test_guard_the_declarator_without_an_initializer_stays_clean():
    assert _log(_body('        String a, b = "pwd=" + password;\n' + '        log.info("a={}", a);\n')) == []
    assert _log(_body('        String a, b = "pwd=" + password;\n        a = "x";\n' + '        log.info("a={}", a);\n')) == []


# ---- #16：裸声明符之后不再多出一条 span -------------------------------------------------------------------------


def test_a_bare_declarator_does_not_leave_a_second_span_with_the_previous_declarators_name():
    """原先裸声明符之后把前一个声明符的名字配上新的终点又记了一条，初始化式的文本是错的（`', password'`）。"""
    masked = mask_comments_and_literals('        String s = "a", password;\n')

    spans, bare = _typed_declaration_spans(masked)

    assert [name for _, name, _, _ in spans] == ["s"]
    assert [name for _, name in bare] == ["password"]


# ---- #13：无花括号 for 的体是带花括号的语句 ------------------------------------------------------------------------


def _for_body(body: str) -> str:
    return ('public class Svc {\n    private String s = "field-safe";\n\n    void f(String password) {\n'
            '        for (String s = password; s.length() > 1; s = s.substring(1)) ' + body
            + '        log.info("field={}", s);\n    }\n}\n')


def test_a_braceless_for_whose_body_is_a_braced_statement_ends_the_scope_after_that_statement():
    """循环体是 `if (…) { … }` 这种带花括号的单条语句：原先读到左花括号就断了、退回方法块，循环之后打印同名字段也报。"""
    bodies = (
        'if (s.length() > 0) {\n            log.info("in={}", s);\n        }\n',
        'if (s.length() > 0) {\n            log.info("in={}", s);\n        } else {\n            int z = 1;\n        }\n',
        'lbl: {\n            log.info("in={}", s);\n        }\n',
        'synchronized (this) {\n            log.info("in={}", s);\n        }\n',
        'try {\n            log.info("in={}", s);\n        } catch (Exception e) {\n        } finally {\n            int z = 1;\n        }\n',
    )
    for body in bodies:
        src = _for_body(body)

        assert _rules(src) == _sensitive_lines(src, "in={}"), body


# ---- #14：再赋值的右边是非数组的花括号形态 -------------------------------------------------------------------------


def test_a_reassignment_whose_rhs_is_a_switch_expression_or_a_double_brace_initializer_is_read():
    """switch 表达式的块、双花括号初始化块：花括号配平着读，口径和带初始化式的声明一样。"""
    switch = ('        int x = 1;\n        String s = "x";\n        s = switch (x) {\n            case 1 -> {\n                yield password;\n            }\n'
              '            default -> "";\n        };\n' + '        log.info("s={}", s);\n')
    braces = ('        java.util.Map<String, Object> s;\n        s = new java.util.HashMap<String, Object>() {{\n'
              '            put("k", password);\n        }};\n' + '        log.info("s={}", s);\n')

    assert _log(_body(switch)) == [("LOG_SENSITIVE_VAR", "s<-password")]
    assert _log(_body(braces)) == [("LOG_SENSITIVE_VAR", "s<-password")]


def test_guard_a_reassignment_whose_rhs_is_an_anonymous_class_or_a_whole_lambda_does_not_taint():
    anon = ("        Object s = \"x\";\n        s = new Object() {\n            void m() {\n                use(password);\n            }\n        };\n"
            + '        log.info("s={}", s);\n')
    lam = ("        Object s = \"x\";\n        s = (Runnable) () -> {\n            int z = 1;\n            use(password);\n        };\n"
           + '        log.info("s={}", s);\n')

    assert _log(_body(anon)) == []
    assert _log(_body(lam)) == []


# ---- #20：成员层方法头的 throws 很长 ----------------------------------------------------------------------------


LONG_THROWS = "package p;\n\npublic class Svc {\n" + "".join(f"    static class Failure{i:08d} extends Exception {{\n    }}\n" for i in range(40)) + (
    "    void f(String password) {\n        Object v = new Object() {\n            void m() throws "
    + ", ".join(f"Failure{i:08d}" for i in range(40))
    + " {\n                String z = password;\n            }\n        };\n" + '        log.info("v={}", v);\n    }\n}\n')


def test_a_long_throws_clause_still_means_a_method_body():
    """throws 列了四十个异常（约 680 字符）：回看的窗口原先只有 300 字符，够不着 throws，方法体被当成初始化块。"""
    assert _log(LONG_THROWS) == []


def test_guard_a_short_throws_clause():
    assert _log(_anon("            void m() throws java.io.IOException {\n                use(password);\n            }\n")) == []


# ---- #15 #21：死代码 ------------------------------------------------------------------------------------------


def test_the_unused_type_chain_regex_is_gone():
    """限定名组本来就收任意大小写的段，_TYPE_CHAIN_RE 和 _QUALIFIED_TYPE_RE 在六种拼写上结果逐一相同。"""
    assert not hasattr(log_scan, "_TYPE_CHAIN_RE")


def test_scope_keeps_only_what_is_read():
    """interfaces / impls / field_types / index 四个属性只有赋值处。"""
    scope = _Scope(pojo_defs={}, top_keys={}, class_ctx={}, supers={})

    assert list(inspect.signature(_Scope.__init__).parameters)[1:] == ["pojo_defs", "top_keys", "class_ctx", "supers"]      # 去掉 self
    assert not {"interfaces", "impls", "field_types", "index"} & set(vars(scope))
