"""第十四轮 max 审查的回归测试。报的 16 条全部成立：5 条 important 里 4 条是第十三轮回修带出来的（同名类在两层时嵌套类头的父类型解析到被遮蔽的
import、初始化块里再嵌的匿名类的 toString() 染脏外层变量、带 throws 的重写 toString() 漏报、两个父类型都写限定名时拿到部分结果），1 条是门禁工具的
回归（`--only fuzz` 被空匹配守卫拦了）；另有 5 条旧缺陷（其中「无花括号 for 的 else 臂」核下来是第十二轮回修带出来的：HEAD 还报）和 6 条 nit。

三处修的时候要留着的真报（审查报告把它们归错了，我用真 SLF4J 2.0.18 试过）：数组元素里的匿名 toString()（单元素数组被摊开当参数，打印得到）、
箭头式 case 臂里的模式变量、`var v = new UserDO[]{u}`。

分组：父类型的解析（#1 #4）、类型体成员层的 toString()（#2 #3 #11）、switch 的模式变量（#6）、循环头变量与声明头的作用域（#7 #9）、
`var` 的类型推断（#8）、枚举（#10）、日志调用的识别（#15 #16）。每条都是「这次要报对的」先红、配「原来报对的情形」的守卫；
整批差异另由 tests/diff_corpus.py 拿回修前的代码逐用例核对。门禁工具的改动（#5 #12 #13 #14）在 test_fourteenth_review_gate.py。"""

from __future__ import annotations

from pathlib import Path

import pytest

from slr.dictionary import load_catalog
from slr.engine import run_scan
from slr.scanners.log_scan import load_log_config, scan_logs
from test_eighth_review import _plain_repo, _write
from test_twelfth_review import J, SENS_FIELDS, _log, _repo_with

USERDO = "package a.dto;\n\npublic class UserDO {\n" + SENS_FIELDS + "}\n"       # 敏感的 a.dto.UserDO
VIEW = {"UserDO": {"idCard"}}                                                   # 扫描器层直给「UserDO → 敏感字段」
TOSTRING = "public String toString() {\n                return password;\n            }"


def _whole(repo: Path) -> list[str]:
    """LOG_WHOLE_POJO 的符号（同名类有好几个定义时后面带着类型名，只取变量名）。"""
    return sorted(f.symbol.split(" ")[0] for f in run_scan(repo, skip_comments=True).findings if f.rule_id == "LOG_WHOLE_POJO")


def _scan(src: str) -> list[tuple[str, int, str]]:
    """→ 一段 Java 里日志扫描报的 (规则, 行, 符号)。"""
    return sorted((f.rule_id, f.line, f.symbol) for f in scan_logs("F.java", src, load_catalog(), load_log_config(), VIEW))


def _scan_view(src: str, view: dict[str, set[str]]) -> list[tuple[str, int, str]]:
    """同 _scan，整对象联动的视图自己给。"""
    return sorted((f.rule_id, f.line, f.symbol) for f in scan_logs("F.java", src, load_catalog(), load_log_config(), view))


def _line_of(src: str, needle: str) -> int:
    return next(i for i, line in enumerate(src.splitlines(), 1) if needle in line)


def _svc(body: str, members: str = "") -> str:
    return "public class Svc {\n" + members + "    void f(String password) {\n" + body + "    }\n}\n"


# ---- #1：同名类在两层时，嵌套类头的父类型解析到被遮蔽的 import ----------------------------------------------------------


def _xif_files(two_levels: bool) -> dict[str, str]:
    mid = "    public static class Mid2 {\n        public interface XIF {\n        }\n    }\n\n" if two_levels else ""
    return {
        J + "b/other/XIF.java": "package b.other;\n\npublic interface XIF {\n}\n",
        J + "a/dto/DeepVO.java": (
            "package a.dto;\n\nimport b.other.XIF;\n\npublic class DeepVO {\n    public interface XIF {\n    }\n\n" + mid
            + "    public static class Impl implements XIF {\n" + SENS_FIELDS + "    }\n}\n"),
        J + "a/dto/ChannelDO.java": "package a.dto;\n\nimport a.dto.DeepVO.XIF;\n\npublic class ChannelDO {\n    private XIF x;\n}\n",
        J + "p/Svc.java": "package p;\n\nimport a.dto.ChannelDO;\n\npublic class Svc {\n    void f(ChannelDO c) {\n" + '        log.info("c={}", c);\n' + "    }\n}\n",
    }


def test_a_nested_class_header_sees_the_same_name_member_declared_at_two_levels(tmp_path: Path):
    """Impl 的类头里写的 XIF 是 DeepVO 的成员（压过逐项 import）。第十三轮把这种名字挖到 narrow 之后，类头那条路跳过它落到 import 上，
    敏感度传给了错的那一个。"""
    assert _whole(_repo_with(tmp_path, _xif_files(two_levels=True))) == ["c"]


def test_guard_the_nested_class_header_when_the_member_is_declared_at_one_level(tmp_path: Path):
    assert _whole(_repo_with(tmp_path, _xif_files(two_levels=False))) == ["c"]


# ---- #2 #3 #11：类型体成员层的 toString() ------------------------------------------------------------------------


def _anon(members: str, var: str = "v") -> str:
    return _svc("        Object " + var + " = new Object() {\n" + members + "        };\n" + '        log.info("' + var + '={}", ' + var + ");\n")


def test_an_anonymous_tostring_created_inside_an_instance_initializer_does_not_taint_the_outer_variable():
    """初始化块里赋给字段的那个对象不是外面这个变量：打印外面这个对象调不到它的 toString()。"""
    for init in (
        "            Object inner2;\n            { inner2 = new Object() {\n                " + TOSTRING + "\n            }; }\n",
        "            Object inner2;\n            { if (password != null) {\n                inner2 = new Object() {\n                    " + TOSTRING + "\n                };\n            } }\n",
        "            Object inner2;\n            { Runnable r = () -> {\n                inner2 = new Object() {\n                    " + TOSTRING + "\n                };\n            }; }\n",
    ):
        assert _log(_anon(init)) == [], init


def test_guard_an_anonymous_tostring_that_is_an_array_element_still_taints_the_variable():
    """真报：SLF4J 把单元素数组摊开当参数，打印出来就是它的 toString()。"""
    src = _svc('        var v = new Object[]{ new Object() {\n            ' + TOSTRING + '\n        } };\n' + '        log.info("v={}", v);\n')

    assert _log(src) == [("LOG_SENSITIVE_VAR", "v<-password")]


def test_an_anonymous_tostring_override_with_a_throws_clause_taints_the_variable():
    """`toString() throws RuntimeException` 是合法的重写：`{` 前面是异常名，不能因此被当成别的方法体。"""
    for throws in ("RuntimeException", "java.io.UncheckedIOException, IllegalStateException"):
        members = "            public String toString() throws " + throws + " {\n                return password;\n            }\n"

        assert _log(_anon(members)) == [("LOG_SENSITIVE_VAR", "v<-password")], throws


def test_guard_another_method_with_a_throws_clause_is_still_skipped():
    assert _log(_anon("            public String render() throws RuntimeException {\n                return password;\n            }\n")) == []
    assert _log(_anon("            public String toString(int mode) throws RuntimeException {\n                return password;\n            }\n")) == []


def test_a_member_head_longer_than_the_lookback_window_is_not_mistaken_for_an_initializer_block():
    """nit：成员头超过 2 万字符（荒谬输入）时认不出是哪个成员，别赌它是初始化块。"""
    assert _log(_anon("            void big() throws " + ", ".join(["RuntimeException"] * 2600) + " {\n                String q = password;\n            }\n")) == []


def test_guard_a_long_but_normal_throws_clause_is_still_recognized():
    assert _log(_anon("            void big() throws " + ", ".join(["RuntimeException"] * 80) + " {\n                String q = password;\n            }\n")) == []


# ---- #4：两个父类型都写了限定名 ------------------------------------------------------------------------------------


def _victim_files(qualified_first: bool) -> dict[str, str]:
    outer = ("package a.dto;\n\npublic class Outer {\n    public static class UserIF {\n        public static class Sub {\n            public static class Token {\n"
             "                public static class Secret {\n" + SENS_FIELDS + "                }\n            }\n        }\n    }\n}\n")
    head = "extends Outer.UserIF implements Runnable" if qualified_first else "extends UserIF implements Runnable"
    return {
        J + "a/dto/Outer.java": outer,
        J + "a/dto2/Secret.java": "package a.dto2;\n\npublic class Secret {\n    public String name;\n}\n",
        J + "a/dto/VictimVO.java": (
            "package a.dto;\n\nimport a.dto2.Secret;\n" + ("" if qualified_first else "import a.dto.Outer.UserIF;\n") + "\npublic class VictimVO " + head
            + " {\n    public static class Mid extends Sub.Token {\n        private Secret remark;\n    }\n\n    public void run() {\n    }\n}\n"),
        J + "p/Svc.java": "package p;\n\nimport a.dto.VictimVO.Mid;\n\npublic class Svc {\n    void f(Mid m) {\n" + '        log.info("m={}", m);\n' + "    }\n}\n",
    }


def test_a_qualified_parent_whose_qualifier_is_a_member_brought_in_by_another_qualified_parent_is_resolved(tmp_path: Path):
    """Mid 的类头里写 extends Sub.Token：Sub 是 VictimVO 从 Outer.UserIF 继承来的成员，Mid 里的裸写 Secret 是继承来的那个（压过 import）。"""
    assert _whole(_repo_with(tmp_path, _victim_files(qualified_first=True))) == ["m"]


def test_guard_the_same_when_the_first_parent_is_written_without_a_qualifier(tmp_path: Path):
    assert _whole(_repo_with(tmp_path, _victim_files(qualified_first=False))) == ["m"]


# ---- #6：switch 的模式变量 -----------------------------------------------------------------------------------------


def _switch(arms: str, members: str = "") -> str:
    return "public class Svc {\n" + members + "    void f(Object o, String password) {\n        switch (o) {\n" + arms + "        }\n    }\n}\n"


def test_a_colon_style_pattern_variable_does_not_reach_the_default_arm():
    """冒号式 case String s: 的模式变量到 default 标签为止（javap 钉过：default 臂里的 s 是同名字段），字段再赋值不跟踪。"""
    src = _switch("            case String s: break;\n            default: s = \"pwd=\" + password; log.info(\"{}\", s);\n",
                  "    private String s = \"field-safe\";\n")

    assert _scan(src) == []


def test_a_pattern_variable_reassigned_inside_its_arm_is_tracked():
    """模式变量是这个臂里的局部变量，可以再赋值；赋脏再打印是真泄漏（箭头式原先根本不记，冒号式原先作用域算到整个 switch）。"""
    arrow = _switch("            case String s -> {\n                s = \"pwd=\" + password;\n                log.info(\"{}\", s);\n            }\n            default -> {\n            }\n")
    colon = _switch("            case String s:\n                s = \"pwd=\" + password;\n                log.info(\"{}\", s);\n                break;\n            default:\n                break;\n")

    assert _scan(arrow) == [("LOG_SENSITIVE_VAR", _line_of(arrow, "log.info"), "s<-password")]
    assert _scan(colon) == [("LOG_SENSITIVE_VAR", _line_of(colon, "log.info"), "s<-password")]


def test_a_pattern_variable_is_typed_for_whole_object_detection():
    """case UserDO u -> … 打印 u：整对象联动（臂是块、是单条语句都算）。"""
    for arms in (
        "            case UserDO u -> {\n                log.info(\"u={}\", u);\n            }\n            default -> {\n            }\n",
        "            case UserDO u -> log.info(\"u={}\", u);\n            default -> {\n            }\n",
    ):
        src = _switch(arms)

        assert _scan(src) == [("LOG_WHOLE_POJO", _line_of(src, "u={}"), "u (UserDO)")], arms


def test_guard_a_colon_style_pattern_variable_covers_its_own_arm_and_the_arms_it_falls_through_to():
    same_arm = _switch("            case UserDO u:\n                log.info(\"u={}\", u);\n                break;\n            default:\n                break;\n")
    fall_through = _switch("            case UserDO u:\n            case Integer i:\n                log.info(\"u={}\", u);\n                break;\n            default:\n                break;\n")

    assert _scan(same_arm) == [("LOG_WHOLE_POJO", _line_of(same_arm, "u={}"), "u (UserDO)")]
    assert _scan(fall_through) == [("LOG_WHOLE_POJO", _line_of(fall_through, "u={}"), "u (UserDO)")]


def test_a_pattern_variable_with_a_when_guard_is_tracked():
    """`case String s when 条件 ->` / `case String s when 条件:`（合法的 Java 21）：守卫式隔在变量名和箭头 / 冒号之间，原先整条声明不记。
    独立复查报的：两棵树都漏（不是第十四轮回修带出来的），但这一轮 SKILL.md 写了「模式变量同样跟踪」。"""
    arrow = _switch('            case String s when o != null -> {\n                s = "pwd=" + password;\n                log.info("{}", s);\n            }\n            default -> {\n            }\n')
    ternary = _switch('            case String s when o != null ? password.isEmpty() : false -> {\n                s = "pwd=" + password;\n                log.info("{}", s);\n            }\n            default -> {\n            }\n')
    colon = _switch('            case String s when o != null:\n                s = "pwd=" + password;\n                log.info("{}", s);\n                break;\n            default:\n                break;\n')
    whole = _switch('            case UserDO u when o != null -> log.info("u={}", u);\n            default -> {\n            }\n')

    for src in (arrow, ternary, colon):
        assert _scan(src) == [("LOG_SENSITIVE_VAR", _line_of(src, "log.info"), "s<-password")], src
    assert _scan(whole) == [("LOG_WHOLE_POJO", _line_of(whole, "u={}"), "u (UserDO)")]


def test_guard_a_colon_style_pattern_variable_with_a_when_guard_does_not_reach_the_default_arm():
    src = _switch('            case String s when o != null: break;\n            default: s = "pwd=" + password; log.info("{}", s);\n',
                  '    private String s = "field-safe";\n')

    assert _scan(src) == []


def test_a_generic_pattern_variable_with_a_when_guard_is_typed():
    """`case BoxVO<String> b when … ->`：带守卫的这条路原先拿类型名之后的位置往回找 case，隔着泛型实参的 `>` 找不到，整条声明被放弃
    （第二次独立复查报的）。"""
    src = _switch("            case BoxVO<String> b when o != null -> log.info(\"b={}\", b);\n            default -> {\n            }\n")

    assert _scan_view(src, {"BoxVO": {"idCard"}}) == [("LOG_WHOLE_POJO", _line_of(src, "b={}"), "b (BoxVO)")]


@pytest.mark.parametrize(
    "prefix",
    ["@UA ", "@UA(\"x\") ", "@pkg.UA ", "final ", "@UA final ", "final @UA ", "@UA @UB final ", "@UA java.lang.", "final java.lang."],
)
def test_annotated_final_and_qualified_pattern_variables_are_scoped_like_a_plain_one(prefix: str):
    """`case @UA final java.lang.String s`：注解和 `final` 是变量修饰符、`java.lang.` 是限定名，都不属于简单类型名——往回找 case 时要越过它们
    （`@UA final`、`final @UA`、注解在整个限定名前面都是 javac 21 认的写法；`java.lang.@UA String` 不认）。原先越过不去：冒号式的作用域退化到整个方法块，
    default 臂里给同名字段赋值再打印被当成本地变量（P0 误报），带守卫的整条不记。第二次复查报了注解那一步，第三次报了 `@UA final` 这个残枝。"""
    colon = _switch("            case " + prefix + "String s: break;\n            default: s = \"pwd=\" + password; log.info(\"{}\", s);\n",
                    '    private String s = "field-safe";\n')
    whole = _switch("            case " + prefix.replace("java.lang.", "") + "UserDO b when o != null -> log.info(\"b={}\", b);\n            default -> {\n            }\n")

    assert _scan(colon) == []
    assert _scan(whole) == [("LOG_WHOLE_POJO", _line_of(whole, "b={}"), "b (UserDO)")]
    if "final" not in prefix:                              # final 的模式变量不能再赋值（javac 报错）：再赋值的真报只对不带 final 的写法成立
        guarded = _switch("            case " + prefix + "String s when o != null -> {\n                s = \"pwd=\" + password;\n                log.info(\"{}\", s);\n            }\n"
                          "            default -> {\n            }\n")
        assert _scan(guarded) == [("LOG_SENSITIVE_VAR", _line_of(guarded, "log.info"), "s<-password")]

# ---- #7 #9：循环头变量、声明头的作用域 ------------------------------------------------------------------------------


def _for_if_else(body: str) -> str:
    return ("public class Svc {\n    private String t = \"field-safe\";\n\n    void nop() {\n    }\n\n    void f(String password) {\n        boolean x = false;\n"
            "        for (String t = password; !x; ) " + body + '        log.info("after={}", t);\n    }\n}\n')


def test_a_braceless_for_whose_body_is_an_if_else_covers_the_else_arm():
    """循环体是 if (…) …; else …;：第一个分号后面还接着 else，这条语句没完。第十二轮收窄作用域时把 else 臂切到了外面（HEAD 还报）。"""
    for body in (
        "if (x) nop(); else log.info(\"else={}\", t);\n",
        "if (x) nop(); else { log.info(\"else={}\", t); }\n",
        "if (x) nop(); else if (!x) nop(); else log.info(\"else={}\", t);\n",
        "if (x) { nop(); } else log.info(\"else={}\", t);\n",
    ):
        src = _for_if_else(body)

        assert _scan(src) == [("LOG_SENSITIVE_VAR", _line_of(src, "else={}"), "t<-password")], body


def test_guard_a_braceless_for_whose_body_is_a_plain_statement_still_ends_there():
    assert _scan(_for_if_else("if (x) nop();\n")) == []


def test_a_declaration_header_that_closes_a_pair_of_parentheses_before_its_block():
    """头里先闭合一对小括号、再出现花括号（可迭代表达式带数组初始化器、参数表后面的注解带数组实参）：第一个 `)` 不是头的结尾。"""
    helpers = ("public class Svc {\n    java.util.List<UserDO> list() {\n        return null;\n    }\n\n"
               "    java.util.List<UserDO> concat(java.util.List<UserDO> a, UserDO[] b) {\n        return null;\n    }\n\n"
               "    UserDO make() {\n        return null;\n    }\n\n")
    for body, var in (
        ("    void f() {\n        for (UserDO u : concat(list(), new UserDO[]{make()})) {\n            log.info(\"u={}\", u);\n        }\n    }\n", "u"),
        ("    void f() {\n        for (UserDO u : list()) {\n            log.info(\"u={}\", u);\n        }\n    }\n", "u"),
        ("    void save(UserDO user, @java.lang.SuppressWarnings({\"y\"}) String extra) {\n        log.info(\"u={}\", user);\n    }\n", "user"),
    ):
        src = helpers + body + "}\n"

        assert _scan(src) == [("LOG_WHOLE_POJO", _line_of(src, "u={}"), var + " (UserDO)")], body


# ---- #8：var 从 new 推断类型 -------------------------------------------------------------------------------------


def test_an_array_created_with_a_size_or_an_empty_initializer_is_not_typed_as_its_element_type():
    """`var arr = new UserDO[0]`：arr 是数组，打印出来是 `[L…;@hash`（SLF4J 打 `[]`），不打元素。"""
    for stmt in ("var arr = new UserDO[0];", "var arr = new UserDO[0][0];", "var n = new UserDO[0].length;", "var arr = new UserDO[]{};"):
        var = stmt.split()[1]
        assert _scan(_svc("        " + stmt + '\n        log.info("v={}", ' + var + ");\n")) == [], stmt


def test_guard_an_array_initializer_with_elements_is_still_typed():
    """`new UserDO[]{u}`：SLF4J 会把单元素数组摊开，打印出 u。"""
    src = _svc("        UserDO u = new UserDO();\n        var v = new UserDO[]{u};\n" + '        log.info("v={}", v);\n')
    with_dim = _svc("        UserDO u = new UserDO();\n        var v = new UserDO[1]{u};\n" + '        log.info("v={}", v);\n')
    plain = _svc("        var one = new UserDO();\n" + '        log.info("one={}", one);\n')

    assert _scan(src) == [("LOG_WHOLE_POJO", _line_of(src, "v={}"), "v (UserDO)")]
    assert _scan(with_dim) == [("LOG_WHOLE_POJO", _line_of(with_dim, "v={}"), "v (UserDO)")]
    assert _scan(plain) == [("LOG_WHOLE_POJO", _line_of(plain, "one={}"), "one (UserDO)")]


def test_a_generic_pojo_created_with_var_is_typed():
    """`var b = new BoxVO<String>()` / `new BoxVO<>()`：类型名后面是 `<`。修 `new Xxx[0]` 时加的前瞻只认 `(` 和 `[…]{`，
    这两种写法从报变成不报（独立复查报的，第十四轮回修带出来的）。"""
    for stmt in ("var b = new BoxVO<String>();", "var b = new BoxVO<>();"):
        src = _svc("        " + stmt + '\n        log.info("b={}", b);\n')

        assert _scan_view(src, {"BoxVO": {"idCard"}}) == [("LOG_WHOLE_POJO", _line_of(src, "b={}"), "b (BoxVO)")], stmt


def test_guard_a_generic_container_created_with_var_is_not_typed_as_its_element_type():
    src = _svc("        var m = new java.util.HashMap<String, UserDO>();\n" + '        log.info("m={}", m);\n')

    assert _scan(src) == []


def test_guard_a_var_initialized_from_a_member_of_a_new_pojo_is_not_typed_as_the_pojo():
    """`var s = new UserDO().getIdCard();`：s 是 String。`new X(…)` 后面还接着 `.` 的，类型看不出来，不按 X 算
    （第二次独立复查报的；非泛型的写法以前就这样误报，这一轮修 `new X[0]` 时把泛型的写法也带成了一样）。"""
    for stmt in ("var s = new UserDO().getIdCard();", "var s = new UserDO().idCard;", "var s = new BoxVO<String>().idCard;"):
        src = _svc("        " + stmt + '\n        log.info("s={}", s);\n')

        # 取到的 idCard 本身是敏感字段：LOG_SENSITIVE_VAR s<-idCard 照报，整对象那一条不该有
        assert [row for row in _scan_view(src, {"BoxVO": {"idCard"}, "UserDO": {"idCard"}}) if row[0] == "LOG_WHOLE_POJO"] == [], stmt


def test_guard_a_new_pojo_whose_arguments_contain_calls_and_an_anonymous_subclass_are_still_typed():
    args = _svc("        var u = new UserDO(g(\"a.b\"), 1);\n" + '        log.info("u={}", u);\n', members="    String g(String x) {\n        return x;\n    }\n\n")
    anon = _svc("        var u = new UserDO() {\n        };\n" + '        log.info("u={}", u);\n')
    nested = _svc("        var u = new BoxVO<java.util.List<String>>();\n" + '        log.info("u={}", u);\n')

    assert _scan(args) == [("LOG_WHOLE_POJO", _line_of(args, "u={}"), "u (UserDO)")]
    assert _scan(anon) == [("LOG_WHOLE_POJO", _line_of(anon, "u={}"), "u (UserDO)")]
    assert _scan_view(nested, {"BoxVO": {"idCard"}}) == [("LOG_WHOLE_POJO", _line_of(nested, "u={}"), "u (BoxVO)")]


# ---- #10：枚举 ----------------------------------------------------------------------------------------------------


def test_an_enum_with_a_sensitive_field_type_is_reported_when_printed_whole(tmp_path: Path):
    enum = ("package a.dto;\n\npublic enum Op {\n    OK(\"o\"), BAD(\"b\");\n\n    private UserDO user;\n    private final String label;\n\n"
            "    Op(String label) {\n        this.label = label;\n    }\n}\n")
    files = {J + "a/dto/UserDO.java": USERDO, J + "a/dto/Op.java": enum,
             J + "p/Svc.java": "package p;\n\nimport a.dto.Op;\n\npublic class Svc {\n    void f(Op o) {\n" + '        log.info("o={}", o);\n' + "    }\n}\n"}

    assert _whole(_repo_with(tmp_path, files)) == ["o"]


def test_enum_own_sensitive_fields_are_reported_and_enum_constants_are_not_fields(tmp_path: Path):
    enum = ("package a.dto;\n\npublic enum Op {\n    OK(\"o\"),\n    BAD(\"b\") {\n        @Override\n        public String label() {\n            return \"x\";\n        }\n    },\n"
            "    UGLY(\"u\");\n\n    private final String label;\n    private String password;\n" + SENS_FIELDS + "\n"
            "    Op(String label) {\n        this.label = label;\n    }\n\n    public String label() {\n        return label;\n    }\n}\n")
    report = run_scan(_repo_with(tmp_path, {J + "a/dto/Op.java": enum}), skip_comments=True)

    assert sorted(f.symbol for f in report.findings if f.rule_id == "FIELD_SENSITIVE") == ["Op.idCard", "Op.password"]


def test_an_enum_passes_its_sensitivity_to_the_interface_it_implements(tmp_path: Path):
    files = {
        J + "a/dto/UserDO.java": USERDO,
        J + "a/dto/UserIF.java": "package a.dto;\n\npublic interface UserIF {\n}\n",
        J + "a/dto/Op.java": "package a.dto;\n\npublic enum Op implements UserIF {\n    OK;\n" + SENS_FIELDS + "}\n",
        J + "p/Svc.java": "package p;\n\nimport a.dto.UserIF;\n\npublic class Svc {\n    void f(UserIF x) {\n" + '        log.info("x={}", x);\n' + "    }\n}\n",
    }

    assert _whole(_repo_with(tmp_path, files)) == ["x"]      # 和类一样：接口传播只带自己直接敏感的字段


def _tostring(tmp_path: Path, tag: str, kind: str, body: str) -> list[tuple[str, int, str]]:
    """ToString 检查在 a/dto/X.java（类或枚举）上报的 (规则, 行, 符号)；tag 区分同一个测试里的两个仓库。"""
    files = {J + "a/dto/X.java": "package a.dto;\n\n" + body.replace("{K}", kind)}
    return sorted((f.rule_id, f.line, f.symbol) for f in run_scan(_repo_with(tmp_path / tag, files), skip_comments=True).findings if f.rule_id.startswith("TOSTRING"))


LOMBOK_TOSTRING = "@lombok.ToString\npublic {K} X {\n    OK;\n\n    private String password;\n}\n"
MANUAL_TOSTRING = "public {K} X {\n    OK;\n\n    private String password;\n\n    public String toString() {\n        return password;\n    }\n}\n"


def test_an_enum_with_lombok_tostring_and_a_sensitive_field_is_reported_like_a_class(tmp_path: Path):
    """Lombok 的 @ToString 标在枚举上照样生成 toString()、打印实例字段（1.18.36 + javac 21 实测输出 `X.OK(password=…)`；
    @Data / @Value 标不上，编译报错）。tostring_scan 里枚举和接口一起被跳过——#10 的第三处同款，报告只点了字段扫描和传播那两处。"""
    cls = LOMBOK_TOSTRING.replace("    OK;\n\n", "").replace("{K}", "class")
    assert _tostring(tmp_path, "class", "class", cls) == [("TOSTRING_MISSING", 4, "X")]       # 行号是类的声明行
    assert _tostring(tmp_path, "enum", "enum", LOMBOK_TOSTRING) == [("TOSTRING_MISSING", 4, "X")]


def test_an_enum_with_a_manual_tostring_that_prints_a_sensitive_field_is_reported_like_a_class(tmp_path: Path):
    cls = MANUAL_TOSTRING.replace("    OK;\n\n", "").replace("{K}", "class")
    assert _tostring(tmp_path, "class", "class", cls) == [("TOSTRING_SENSITIVE_FIELD", 3, "X.password")]
    assert _tostring(tmp_path, "enum", "enum", MANUAL_TOSTRING) == [("TOSTRING_SENSITIVE_FIELD", 3, "X.password")]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("@lombok.ToString\npublic {K} X {\n    OK;\n\n    @lombok.ToString.Exclude\n    private String password;\n}\n", id="exclude"),
        pytest.param("@lombok.ToString(of = \"other\")\npublic {K} X {\n    OK;\n\n    private String other;\n    private String password;\n}\n", id="of"),
        pytest.param(MANUAL_TOSTRING.replace("return password;", "return MaskUtil.mask(password);"), id="masked"),
        pytest.param("public {K} X {\n    OK;\n\n    private String password;\n}\n", id="no-tostring"),
    ],
)
def test_guard_enums_that_do_not_print_their_sensitive_fields(tmp_path: Path, body: str):
    assert _tostring(tmp_path, "enum", "enum", body) == []


# ---- #15 #16：日志调用的识别 --------------------------------------------------------------------------------------


def test_response_headers_are_treated_like_request_headers():
    src = ("public class Svc {\n    void f(String responseHeaders, String respHeaders, String requestHeaders, String body) {\n"
           '        log.info("headers={}, body={}", responseHeaders, body);\n        log.info("headers={}, body={}", respHeaders, body);\n'
           '        log.info("headers={}, body={}", requestHeaders, body);\n    }\n}\n')

    assert [line for rule, line, _ in _scan(src) if rule == "LOG_HTTP_PAYLOAD"] == [3, 4, 5]


def test_the_fluent_api_entered_through_at_level_is_recognized():
    src = ("public class Svc {\n    void f(String password) {\n"
           "        log.atLevel(org.slf4j.event.Level.INFO).addArgument(password).setMessage(\"pwd={}\").log();\n"
           "        log.atLevel(Level.DEBUG).setMessage(\"pwd={}\").addArgument(password).log();\n"
           "        log.atInfo().addArgument(password).setMessage(\"pwd={}\").log();\n    }\n}\n")

    assert [line for rule, line, _ in _scan(src) if rule == "LOG_SENSITIVE_VAR"] == [3, 4, 5]
