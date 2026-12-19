#!/usr/bin/env python3
"""差分语料门禁：同一批夹具分别在两棵代码树上跑，逐条比对发现、失败记录和门禁——每一处差异都要能归因
（要么是这次有意修的行为，要么是回归）。「对拍真实仓库零差异」拦不住走不到的路径，这个语料专门补那些路径。

用法（在技能目录下）：
    python3 tests/diff_corpus.py diff --a <回修前的技能目录> --b <工作区技能目录> [--work DIR] [--only 子串] [--allow-skip]
        # 比对发现、失败记录、门禁、POJO 概览、文件数；有夹具在两棵树上都崩、都没跑时以 2 退出（那种夹具什么都没验证；
        # 「都没跑」是缺 java 或区域设置，明确放行用 --allow-skip）
    python3 tests/diff_corpus.py emit --tree <技能目录> [--work DIR] [--only 子串]      # 打出某棵树的全部结果（diff 内部用）
    python3 tests/diff_corpus.py check [--work DIR]                                     # 手写夹具是不是合法 Java（diff 开跑前也查）

夹具是确定性的：每次按固定内容重建小 git 仓库，扫描走进程内的 run_scan；路径字节 × 区域设置的用例走命令行子进程
（需要 java 和对应区域设置，缺了就记 skipped）。这个脚本不进 pytest 套件：要两棵树、要跑一两分钟。
另外带两个按语法生成合法 Java 的随机对拍（fuzz_*），真值由构造直接给出，输出和真值不一致的个数：
字段行尾注释（java_parser）、局部变量再赋值的污点（log_scan）。"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

B = chr(92)
Q = chr(34)
FUZZ_SEED = 20261217


@dataclass
class Case:
    name: str
    files: dict[str, str] = field(default_factory=dict)       # 工作区里的文件：相对路径 → 内容（未跟踪或有改动）
    base: dict[str, str] | None = None                        # 基准提交里的文件；None = 只有 README
    base_links: tuple[tuple[str, str], ...] = ()              # 基准提交里的符号链接：(路径, 目标)
    links: tuple[tuple[str, str], ...] = ()                   # 工作区里的符号链接
    skip_comments: bool = True
    full_scan: bool = False
    locale: str | None = None                                 # 给了就走命令行子进程，并设 LANG / LC_ALL
    merges: list[dict] | None = None                          # 依次合并的 LLM 载荷
    merge_without_repo: bool = False                           # 合并时不传仓库路径：走「从报告的 repo_root 找回仓库」那条路
    repo_dir: str = ""                                        # 仓库目录名（默认用例名）；可以带非 UTF-8 字节
    outside: dict[str, str] = field(default_factory=dict)     # 仓库外的文件：指向仓库外的符号链接用（链接目标里写 {out}）


# ---- Java 片段 ---------------------------------------------------------------------------

LOG = '        log.info("{} | {}", a, b);\n'
LOG_H = '        log.info("h={}", h);\n'
LOG_U = '        log.info("u={}", u);\n'                                   # 打印局部变量 u（LOG 打印的是参数 a、b，用在 svc() 生成的 方法体里）


def pojo(body: str, imports: str = "", annotations: str = "@lombok.Data\n") -> str:
    return f"package dto;\n\n{imports}{annotations}public class CardDTO {{\n{body}}}\n"


def svc(pkg: str, imports: str = "", params: str = "", body: str | None = None, name: str = "Svc") -> str:
    """没给方法体就按参数名逐个打印（a=1、b=2 这样的多参数也是）。"""
    if body is None:
        names = [part.strip().split()[-1] for part in params.split(",") if part.strip()]
        body = "".join('        log.info("' + n + '={}", ' + n + ');\n' for n in names)
    return f"package {pkg};\n\n{imports}public class {name} {{\n    void f({params}) {{\n{body}    }}\n}}\n"


def userdo(pkg: str, sensitive: bool) -> str:
    fields = "    /** 身份证号 */\n    public String idCard;\n" if sensitive else "    public String name;\n"
    return f"package {pkg};\n\npublic class UserDO {{\n{fields}}}\n"


NESTED = (
    "package {pkg};\n\n{imports}public class SvcDTO {{\n    public static class UserDO {{\n{nested}    }}\n\n"
    "    void f(UserDO u) {{\n        log.info(\"u={{}}\", u);\n    }}\n}}\n"
)
SENS_FIELDS = "        /** 身份证号 */\n        public String idCard;\n"
CLEAN_FIELDS = "        public String name;\n"
P = "src/main/java/p/"
CARD_MISSING = "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String pwd;\n}\n"          # pwd：P0 字段 + 缺注释
CN_MISSING = "package 用户模块;\n\npublic class CnUserDO {\n    private String remark;\n}\n"            # 只有缺注释


def ccase(name: str, body: str) -> Case:
    """一个新 POJO 文件；关心的是字段行尾注释读没读到（读到了才可能有 FIELD_COMMENT_SENSITIVE）。"""
    return Case(name, {"src/main/java/dto/CardDTO.java": pojo(body)})


def tcase(name: str, files: dict[str, str]) -> Case:
    return Case(name, files)


def hcase(name: str, base: str, variant: str, rel: str = "src/main/java/dto/CardDTO.java") -> Case:
    return Case(name, {rel: variant}, base={rel: base})


BASE_CLASS = "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String password;\n}\n"
BASE_RECORD = "package dto;\n\npublic record R(String password) {\n}\n"


def nf(file_: str, line: int, symbol: str, severity: str = "P2", **extra) -> dict:
    return {"file": file_, "line": line, "symbol": symbol, "severity": severity, "reason": "探针", **extra}


def verdict(fid: str, kind: str, **extra) -> dict:
    return {"verdicts": [{"id": fid, "verdict": kind, **extra}]}


def corpus() -> list[Case]:
    cases: list[Case] = []
    # C：行尾注释与字面量（多行块注释从上一行开、在同一行闭合是最容易漏的）
    cases += [
        ccase("c01_plain", "    private String remark; // 银行卡号\n"),
        ccase("c02_javadoc_only", "    /** 银行卡号 */\n    private String remark;\n"),
        ccase("c03_slash_in_literal", '    private String lit = "//银行卡号";\n'),
        ccase("c04_open_string_semicolon_next_line", '    private String remark = "//密码"\n        ;\n'),
        ccase("c05_block_comment_quote", '    private String remark; /* 卡号" */ // 银行卡号\n'),
        ccase("c06_text_block_quote_on_closing_line", '    private String tpl = """\n        "quoted" text\n        """; // 密码\n    private String remark;\n'),   # 文本块的起始定界符后必须换行：单行文本块不是合法 Java
        ccase("c07_char_literals", "    private char[] seps = {'" + B + "'', '\"'}; // 支付密码\n"),
        ccase("c08_escaped_quote", '    private String s = "a' + B + '"//b"; // 支付密码\n    private String remark;\n'),
        ccase("c09_slash_star_in_string", '    private String u = "/*"; // 支付密码\n    private String remark;\n'),
        ccase("c10_slash_slash_in_char", "    private char v = '/'; // 支付密码\n    private String remark;\n"),
        ccase("c11_multiline_block_apostrophe", "    /*\n    don't ever log it */ private String remark; // 证件号\n"),
        ccase("c12_multiline_block_plain", "    /*\n    do not ever log it */ private String remark; // 证件号\n"),
        ccase("c13_multiline_block_quote", '    /*\n    say "hi" */ private String remark; // 证件号\n'),
        ccase("c14_multiline_block_then_same_line_block", "    /*\n    it's */ private String a; /* don't */ private String b; // 证件号\n"),
        ccase("c15_block_open_on_field_line", "    private String x; /* open // 银行卡号\n    */\n    private String remark;\n"),
        ccase("c16_block_closed_then_comment", "    private String x; /* // */ // 银行卡号\n"),
        ccase("c17_comment_right_after_quote", '    private String s = "a";// 银行卡号\n    private String remark;\n'),
        ccase("c18_division_then_comment", "    private int d = 4 / // 银行卡号\n        2;\n    private String remark;\n"),
        ccase("c19_triple_slash", "    private String x; /// 银行卡号\n"),
        ccase("c20_string_apostrophe_before_comment", '    private String s = "it\'s"; // 支付密码\n    private String remark;\n'),
        ccase("c21_javadoc_apostrophe_above", "/** don't */\n    private String remark; // 证件号\n"),
        ccase("c22_escaped_backslash_quote", '    private String p = "C:' + B + B + '"; // 密码\n    private String remark;\n'),
        ccase("c23_adjacent_literals", '    private String s = "" + "" + "//x"; // 银行卡号\n'),
        ccase("c24_generic_field", "    private java.util.Map<String, java.util.List<String>> cache = new java.util.HashMap<>(); // 密码\n"),
        ccase("c25_comment_with_url", "    private String x; // 见 http://x // 密码\n"),
        ccase("c26_slash_in_multiline_block", "    /*\n // 证件号\n */\n    private String idNo;\n"),   # idNo 是敏感名：报的是 FIELD_SENSITIVE，这条守的是「块注释里的 // 不被当成行尾注释」
        ccase("c27_escaped_char_quote", "    private char q = '" + B + Q + "'; // 支付密码\n"),
        ccase("c28_text_block_field_then_comment", '    private String t = """\n        line "\n        """;\n    private String remark; // 银行卡号\n'),
        ccase("c29_annotation_string_then_comment", '    @SuppressWarnings("//x") private String x = "//"; // 银行卡号\n'),
        ccase("c30_multi_declarator_comment", "    private String a, b; // 银行卡号\n"),
        # 块注释的收尾紧挨着行尾注释（*///）：find("//") 先撞上的是「块注释的收尾斜杠 + 行尾注释的第一个斜杠」，不能因此跳过真正的行尾注释
        ccase("c31_glued_close_then_comment", "    private String remark; /* a */// 证件号\n"),
        ccase("c32_glued_double_star", "    private String remark; /* a **/// 证件号\n"),
        ccase("c33_glued_empty_block", "    private String remark; /**/// 证件号\n"),
        ccase("c34_glued_block_apostrophe", "    private String remark; /* don't */// 证件号\n"),
        ccase("c35_glued_no_space_before_block", "    private String remark;/* a */// 证件号\n"),
        ccase("c36_glued_cross_line_close_code_block", "    /*\n    don't */ private String remark; /* x */// 证件号\n"),
        ccase("c37_glued_javadoc_close", "    private String remark; /** doc */// 证件号\n"),
        ccase("c38_glued_then_second_slash_pair", "    private String remark; /* a */// // 证件号\n"),
        ccase("c39_guard_sensitive_only_in_block", "    private String remark; /* 证件号 */// 说明\n"),
        ccase("c40_cross_line_close_glued_comment_above_field", "    /*\n    don't */// 证件号\n    private String remark;\n"),
        # 字段上一行：块注释收尾那一行还接着一句行尾注释（以前只认 // 开头或 */ 结尾的行，这种两头都不算）
        ccase("c41_block_close_then_remark_above", "    /* don't */ // 证件号\n    private String remark;\n"),
        ccase("c42_cross_line_block_close_then_remark_above", "    /*\n    don't */ // 证件号\n    private String remark;\n"),
        ccase("c43_same_line_glued_above", "    /* don't */// 证件号\n    private String remark;\n"),
        ccase("c44_javadoc_close_with_remark_above", "    /**\n     * 说明\n     */ // 证件号\n    private String remark;\n"),
        ccase("c45_guard_blank_line_after_remark", "    /* don't */ // 证件号\n\n    private String remark;\n"),
        ccase("c46_guard_code_line_above", "    private String x; // 证件号\n    private String remark;\n"),
    ]
    # 第十一轮：类头里的注解带花括号实参（数组值）。以前找类体的 `{` 停在注解上，整个类的字段都不进 POJO 扫描
    anno_type = "@java.lang.annotation.Target(java.lang.annotation.ElementType.TYPE_USE)\n@interface Anno {\n    String[] value();\n}\n\n"
    cases += [
        Case("c47_header_annotation_with_brace_args", {"src/main/java/dto/CardDTO.java": (
            "package dto;\n\n" + anno_type + "@lombok.Data\npublic class CardDTO extends @Anno({\"x\"}) Object {\n    private String pwd;\n}\n")}),
        Case("c48_type_param_annotation_with_brace_args", {"src/main/java/dto/CardDTO.java": (
            "package dto;\n\n" + anno_type + "@lombok.Data\npublic class CardDTO<@Anno({\"x\"}) T> {\n    private String pwd;\n}\n")}),
        # 对照：record 组件上的同类注解本来就认得
        Case("c49_guard_record_component_annotation_with_brace_args", {"src/main/java/dto/R.java": (
            "package dto;\n\n" + anno_type + "public record R(@Anno({\"x\"}) String password, String remark) {\n}\n")}),
    ]
    # H：类声明区的 diff 窗口
    head = "package dto;\n\n"
    cls = "@lombok.Data\npublic class CardDTO {\n    private String password;\n}\n"
    rec = "public record R(String password) {\n}\n"
    cases += [
        hcase("h01_blank_line_above_class", BASE_CLASS, head + "\n" + cls),
        hcase("h02_javadoc_above_class", BASE_CLASS, head + "/** brand new doc */\n" + cls),
        hcase("h03_line_comment_above_class", BASE_CLASS, head + "// brand new\n" + cls),
        hcase("h04_multiline_javadoc_above_class", BASE_CLASS, head + "/**\n * brand\n * new\n */\n" + cls),
        hcase("h05_field_line_changed", BASE_CLASS, head + "@lombok.Data\npublic class CardDTO {\n    private String password; // changed\n}\n"),
        hcase("h06_comment_blank_class", BASE_CLASS, head + "/** doc */\n\n" + cls),
        hcase("h07_other_class_glued_above", BASE_CLASS, head + "class Other {\n}\n" + cls),
        hcase("h08_javadoc_between_annotation_and_class", BASE_CLASS, head + "@lombok.Data\n/** doc */\npublic class CardDTO {\n    private String password;\n}\n"),
        hcase("h09_blank_line_above_record", BASE_RECORD, head + "\n" + rec, "src/main/java/dto/R.java"),
        hcase("h10_javadoc_above_record", BASE_RECORD, head + "/** brand new doc */\n" + rec, "src/main/java/dto/R.java"),
        hcase("h11_line_comment_above_record", BASE_RECORD, head + "// brand new\n" + rec, "src/main/java/dto/R.java"),
    ]
    # T：同名类型的解析优先级
    cases += [
        tcase("t01_import_sensitive_own_clean", {P + "Svc.java": svc("p", "import q.UserDO;\n", "UserDO u"), P + "UserDO.java": userdo("p", False), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t02_import_clean_own_sensitive", {P + "Svc.java": svc("p", "import q.UserDO;\n", "UserDO u"), P + "UserDO.java": userdo("p", True), "src/main/java/q/UserDO.java": userdo("q", False)}),
        tcase("t03_own_sensitive_no_import", {P + "Svc.java": svc("p", "", "UserDO u"), P + "UserDO.java": userdo("p", True)}),
        tcase("t04_wildcard_sensitive_own_clean", {P + "Svc.java": svc("p", "import q.*;\n", "UserDO u"), P + "UserDO.java": userdo("p", False), "src/main/java/q/UserDO.java": userdo("q", True)}),
        # 嵌套类写在 POJO 文件里才进索引：本文件声明的类型应压过 import（t05 / t06）；别的文件里的嵌套类不压过 import（t07 / t07b）
        tcase("t05_nested_sensitive_import_clean", {"src/main/java/p/dto/SvcDTO.java": NESTED.format(pkg="p.dto", imports="import q.UserDO;\n", nested=SENS_FIELDS), "src/main/java/q/UserDO.java": userdo("q", False)}),
        tcase("t06_nested_clean_import_sensitive", {"src/main/java/p/dto/SvcDTO.java": NESTED.format(pkg="p.dto", imports="import q.UserDO;\n", nested=CLEAN_FIELDS), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t07_nested_in_other_file_import_sensitive", {
            "src/main/java/p/dto/OtherDTO.java": "package p.dto;\n\npublic class OtherDTO {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n",
            "src/main/java/p/dto/SvcDTO.java": svc("p.dto", "import q.UserDO;\n", "UserDO u", name="SvcDTO"), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t07b_nested_in_other_file_import_clean", {
            "src/main/java/p/dto/OtherDTO.java": "package p.dto;\n\npublic class OtherDTO {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n",
            "src/main/java/p/dto/SvcDTO.java": svc("p.dto", "import q.UserDO;\n", "UserDO u", name="SvcDTO"), "src/main/java/q/UserDO.java": userdo("q", False)}),
        tcase("t08_qualified_names_import_clean_own_sensitive", {P + "Svc.java": svc("p", "import q.UserDO;\n", "q.UserDO a, p.UserDO b"), P + "UserDO.java": userdo("p", True), "src/main/java/q/UserDO.java": userdo("q", False)}),
        tcase("t09_qualified_names_import_sensitive_own_clean", {P + "Svc.java": svc("p", "import q.UserDO;\n", "q.UserDO a, p.UserDO b"), P + "UserDO.java": userdo("p", False), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t10_var_new_qualified", {P + "Svc.java": svc("p", "import q.UserDO;\n", "", '        var a = new q.UserDO();\n        var b = new p.UserDO();\n' + LOG), P + "UserDO.java": userdo("p", False), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t11_cast_qualified", {P + "Svc.java": svc("p", "import q.UserDO;\n", "Object o", '        var a = (q.UserDO) o;\n        var b = (p.UserDO) o;\n' + LOG), P + "UserDO.java": userdo("p", False), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t12_holder_fields_qualified", {
            "src/main/java/p/dto/HolderDTO.java": "package p.dto;\n\npublic class HolderDTO {\n    private q.UserDO a;\n    private p.UserDO b;\n}\n",
            P + "Svc.java": svc("p", "import p.dto.HolderDTO;\n", "HolderDTO h", '        log.info("h={}", h);\n'), P + "UserDO.java": userdo("p", False), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t13_wildcard_clean_own_sensitive", {P + "Svc.java": svc("p", "import q.*;\n", "UserDO u"), P + "UserDO.java": userdo("p", True), "src/main/java/q/UserDO.java": userdo("q", False)}),
        tcase("t14_wildcard_only_sensitive", {P + "Svc.java": svc("p", "import q.*;\n", "UserDO u"), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t15_wildcard_only_clean", {P + "Svc.java": svc("p", "import q.*;\n", "UserDO u"), "src/main/java/q/UserDO.java": userdo("q", False)}),
    ]
    # 本文件声明的类型作用域盖不到整个文件时（局部类 / 嵌套类的成员 / 别的顶层类的成员）：作用域外不再被它遮蔽，分不清用的是哪一处就取并集
    use = "    void f() {\n        UserDO u = new UserDO();\n        log.info(\"u={}\", u);\n    }\n"
    local_clean = "    void g() {\n        class UserDO {\n            public String name;\n        }\n    }\n"
    cases += [
        # 第九轮：同名的文件级声明在前、局部类在后（不能被后写的盖成「分不清」）；类头里看不到本类自己的成员类型；
        # 全仓只有一个同名 POJO 时本文件声明 / import 也要看；import、限定名指向索引之外的类型是决定性的
        tcase("t22_toplevel_first_local_later_clean", {
            "src/main/java/p/dto/SvcDTO.java": "package p.dto;\n\nclass UserDO {\n    public String name;\n}\n\npublic class SvcDTO {\n    void f() {\n        UserDO u = new UserDO();\n"
            + LOG_U + "    }\n\n    void g() {\n        class UserDO {\n        }\n    }\n}\n", "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("t23_toplevel_first_local_later_sensitive", {
            "src/main/java/p/dto/SvcDTO.java": "package p.dto;\n\nclass UserDO {\n    /** 身份证号 */\n    public String idCard;\n}\n\npublic class SvcDTO {\n    void f() {\n        UserDO u = new UserDO();\n"
            + LOG_U + "    }\n\n    void g() {\n        class UserDO {\n            public String name;\n        }\n    }\n}\n", "src/main/java/q/dto/UserDO.java": userdo("q.dto", False)}),
        tcase("t24_member_interface_not_in_own_header", {
            "src/main/java/p/dto/PayDTO.java": "package p.dto;\n\nimport q.dto.UserIF;\n\npublic class PayDTO implements UserIF {\n    /** 身份证号 */\n    public String idCard;\n\n    public interface UserIF {\n    }\n}\n",
            "src/main/java/q/dto/UserIF.java": "package q.dto;\n\npublic interface UserIF {\n}\n",
            "src/main/java/s/Svc.java": "package s;\n\nimport q.dto.UserIF;\n\npublic class Svc {\n    void f(UserIF u) {\n" + LOG_U + "    }\n}\n"}),
        tcase("t25_nested_class_header_sees_outer_members", {
            "src/main/java/p/dto/PayDTO.java": "package p.dto;\n\nimport q.dto.UserIF;\n\npublic class PayDTO {\n    public interface UserIF {\n    }\n\n"
            "    public static class Inner implements UserIF {\n        /** 身份证号 */\n        public String idCard;\n    }\n}\n",
            "src/main/java/q/dto/UserIF.java": "package q.dto;\n\npublic interface UserIF {\n}\n",        # 被 import 的那个接口：以前这个文件只在 t24 的仓库里有
            "src/main/java/s/Svc.java": "package s;\n\nimport p.dto.PayDTO.UserIF;\n\npublic class Svc {\n    void f(UserIF u) {\n" + LOG_U + "    }\n}\n"}),
        tcase("t26_service_nested_clean_single_pojo", {P + "Svc.java": "package p;\n\npublic class Svc {\n    static class UserDO {\n        public String name;\n    }\n\n    void f() {\n        UserDO u = new UserDO();\n"
            + LOG_U + "    }\n}\n", "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("t27_import_outside_two_indexed", {P + "Svc.java": "package p;\n\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(UserDO u) {\n" + LOG_U + "    }\n}\n",
            "src/main/java/q/dto/UserDO.java": userdo("q.dto", True), "src/main/java/r/dto/UserDO.java": userdo("r.dto", False)}),
        tcase("t28_import_outside_same_package_pojo", {"src/main/java/q/dto/Svc.java": "package q.dto;\n\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(UserDO u) {\n" + LOG_U + "    }\n}\n",
            "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("t29_field_typed_outside_qualified_name", {
            "src/main/java/p/dto/HolderDTO.java": "package p.dto;\n\npublic class HolderDTO {\n    private com.ext.UserDO item;\n}\n",
            P + "Svc.java": svc("p", "import p.dto.HolderDTO;\n", "HolderDTO h", '        log.info("h={}", h);\n'), "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("t30_import_nested_pojo", {P + "Svc.java": "package p;\n\nimport q.dto.Outer.UserDO;\n\npublic class Svc {\n    void f(UserDO u) {\n" + LOG_U + "    }\n}\n",
            "src/main/java/q/dto/Outer.java": "package q.dto;\n\npublic class Outer {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n"}),
        tcase("t31_field_typed_nested_of_same_package", {
            "src/main/java/q/dto/Outer.java": "package q.dto;\n\npublic class Outer {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n",
            "src/main/java/q/dto/HolderDTO.java": "package q.dto;\n\npublic class HolderDTO {\n    private Outer.UserDO item;\n}\n",
            "src/main/java/s/Svc.java": "package s;\n\nimport q.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n        log.info(\"h={}\", h);\n    }\n}\n"}),
        tcase("t32_qualified_type_from_outside_package", {P + "Svc.java": "package p;\n\nimport com.a.UserDO;\n\npublic class Svc {\n    void f() {\n        com.b.UserDO u = new com.b.UserDO();\n"
            + LOG_U + "    }\n}\n", "src/main/java/com/a/dto/UserDO.java": userdo("com.a", True)}),
        tcase("t33_qualified_type_of_indexed_package", {P + "Svc.java": "package p;\n\nimport com.a.UserDO;\n\npublic class Svc {\n    void f() {\n        com.a.UserDO u = new com.a.UserDO();\n"
            + LOG_U + "    }\n}\n", "src/main/java/com/a/dto/UserDO.java": userdo("com.a", True)}),
        tcase("t34_nested_pojo_qualified_by_outer_class", {"src/main/java/p/dto/SvcDTO.java": "package p.dto;\n\npublic class SvcDTO {\n    public static class UserDO {\n" + SENS_FIELDS
            + "    }\n\n    void f() {\n        SvcDTO.UserDO u = new SvcDTO.UserDO();\n" + LOG_U + "    }\n}\n"}),
    ]
    # 第十轮：外层类限定的类型名（OtherDTO.UserDO）。Java 里它不受简单名的 import 遮蔽：写的是哪个类就是哪个类，
    # 文件里另有一条指向仓库外的 `import com.ext.UserDO;` 也不能把它压掉
    other_nested = "package a.dto;\n\npublic class OtherDTO {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n"
    other_deep = "package a.dto;\n\npublic class OtherDTO {\n    public static class Mid {\n        public static class UserDO {\n" + SENS_FIELDS + "        }\n    }\n}\n"
    cases += [
        tcase("t35_outer_qualified_type_with_outside_import", {"src/main/java/a/dto/OtherDTO.java": other_nested, "src/main/java/b/Svc.java": (
            "package b;\n\nimport a.dto.OtherDTO;\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(OtherDTO.UserDO u) {\n" + LOG_U + "    }\n}\n")}),
        tcase("t36_fully_qualified_nested_type", {"src/main/java/a/dto/OtherDTO.java": other_nested, "src/main/java/b/Svc.java": (
            "package b;\n\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(a.dto.OtherDTO.UserDO u) {\n" + LOG_U + "    }\n}\n")}),
        tcase("t37_field_typed_outer_qualified_with_outside_import", {
            "src/main/java/a/dto/OtherDTO.java": other_nested,
            "src/main/java/b/dto/HolderDTO.java": "package b.dto;\n\nimport a.dto.OtherDTO;\nimport com.ext.UserDO;\n\npublic class HolderDTO {\n    public OtherDTO.UserDO item;\n}\n",
            "src/main/java/b/Svc.java": "package b;\n\nimport b.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n" + LOG_H + "    }\n}\n"}),
        tcase("t38_nested_of_nested_outer_qualified", {"src/main/java/a/dto/OtherDTO.java": other_deep, "src/main/java/b/Svc.java": (
            "package b;\n\nimport a.dto.OtherDTO;\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(OtherDTO.Mid.UserDO u) {\n" + LOG_U + "    }\n}\n")}),
        # 对照：外层类自己敏感、嵌套的类干净——打印嵌套类的实例不报；外层类名只是限定名的一部分，不能当成泛型实参里的类型
        # 嵌套的接口也一样：实现类的敏感度传给它，打印时写 `OtherDTO.UserIF`
        tcase("t44_nested_interface_qualified_by_outer_class", {
            "src/main/java/a/dto/OtherDTO.java": "package a.dto;\n\npublic class OtherDTO {\n    public interface UserIF {\n    }\n\n"
            "    public static class Impl implements UserIF {\n        /** 身份证号 */\n        public String idCard;\n    }\n}\n",
            "src/main/java/b/Svc.java": "package b;\n\nimport a.dto.OtherDTO;\n\npublic class Svc {\n    void f(OtherDTO.UserIF u) {\n" + LOG_U + "    }\n}\n"}),
        # import 到链的中间一层：从那一层写起
        tcase("t43_nested_imported_mid_chain", {"src/main/java/a/dto/OtherDTO.java": other_deep, "src/main/java/b/Svc.java": (
            "package b;\n\nimport a.dto.OtherDTO.Mid;\nimport com.ext.UserDO;\n\npublic class Svc {\n    void f(Mid.UserDO u) {\n" + LOG_U + "    }\n}\n")}),
        tcase("t39_guard_clean_nested_of_sensitive_outer", {
            "src/main/java/b/dto/HolderDTO.java": "package b.dto;\n\n@lombok.Data\npublic class HolderDTO {\n    /** 身份证号 */\n    public String idCard;\n\n    public static class UserDO {\n        public String name;\n    }\n}\n",
            "src/main/java/b/Svc.java": "package b;\n\nimport b.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO.UserDO u) {\n" + LOG_U + "    }\n}\n"}),
        tcase("t40_guard_list_of_clean_nested_of_sensitive_outer", {
            "src/main/java/b/dto/HolderDTO.java": "package b.dto;\n\n@lombok.Data\npublic class HolderDTO {\n    /** 身份证号 */\n    public String idCard;\n\n    public static class UserDO {\n        public String name;\n    }\n}\n",
            "src/main/java/b/Svc.java": "package b;\n\nimport b.dto.HolderDTO;\n\npublic class Svc {\n    void f(java.util.List<HolderDTO.UserDO> list) {\n        log.info(\"l={}\", list);\n    }\n}\n"}),
    ]
    # 第十一轮：两个包里各有同名的外层类。`OtherDTO.UserDO` 里的 OtherDTO 是个简单名，按这个文件自己的 import 认它指的是哪一个
    other_clean_b = other_nested.replace("package a.dto;", "package b.dto;").replace(SENS_FIELDS, CLEAN_FIELDS)
    other_sens_z = other_nested.replace("package a.dto;", "package z.dto;")

    def use_outer(import_line: str) -> str:
        return "package b;\n\n" + import_line + "\npublic class Svc {\n    void f(OtherDTO.UserDO u) {\n" + LOG_U + "    }\n}\n"

    def use_holder(import_line: str) -> str:
        return "package b.dto;\n\n" + import_line + "\npublic class HolderDTO {\n    public OtherDTO.UserDO item;\n}\n"

    log_holder = "package b;\n\nimport b.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n" + LOG_H + "    }\n}\n"
    cases += [
        tcase("t45_same_named_outer_import_sensitive", {"src/main/java/a/dto/OtherDTO.java": other_nested, "src/main/java/b/dto/OtherDTO.java": other_clean_b,
                                                        "src/main/java/b/Svc.java": use_outer("import a.dto.OtherDTO;")}),
        # 对照：import 的是干净的那个——敏感的定义排在扫描序靠后的包里也不报
        tcase("t46_guard_same_named_outer_import_clean", {"src/main/java/z/dto/OtherDTO.java": other_sens_z, "src/main/java/b/dto/OtherDTO.java": other_clean_b,
                                                          "src/main/java/b/Svc.java": use_outer("import b.dto.OtherDTO;")}),
        # 对照：外层类名和真实包同名（小写的类名 p）——p.UserDO 是包限定的写法，不能被那个外层类的嵌套类顶掉
        tcase("t47_guard_outer_class_named_like_a_package", {
            "src/main/java/a/dto/Holder.java": "package a.dto;\n\npublic class Holder {\n    public static class p {\n        public static class UserDO {\n" + SENS_FIELDS + "        }\n    }\n}\n",
            "src/main/java/p/UserDO.java": userdo("p", False),
            "src/main/java/b/Svc.java": "package b;\n\npublic class Svc {\n    void f(p.UserDO u) {\n" + LOG_U + "    }\n}\n"}),
        # 字段传播那条路是同一个规则
        tcase("t48_field_same_named_outer_import_sensitive", {"src/main/java/a/dto/OtherDTO.java": other_nested, "src/main/java/b/dto/OtherDTO.java": other_clean_b,
                                                             "src/main/java/b/dto/HolderDTO.java": use_holder("import a.dto.OtherDTO;"), "src/main/java/b/Svc.java": log_holder}),
        tcase("t49_guard_field_same_named_outer_import_clean", {"src/main/java/z/dto/OtherDTO.java": other_sens_z, "src/main/java/b/dto/OtherDTO.java": other_clean_b,
                                                               "src/main/java/b/dto/HolderDTO.java": use_holder("import b.dto.OtherDTO;"), "src/main/java/b/Svc.java": log_holder}),
        # var 从强转推断类型：限定名里带外层类
        tcase("t50_var_cast_outer_qualified", {"src/main/java/a/dto/OtherDTO.java": other_deep, "src/main/java/b/Svc.java": (
            "package b;\n\nimport a.dto.OtherDTO;\n\npublic class Svc {\n    void f(Object o) {\n        var u = (OtherDTO.Mid.UserDO) o;\n" + LOG_U + "    }\n}\n")}),
        tcase("t51_var_cast_fully_qualified_nested", {"src/main/java/a/dto/OtherDTO.java": other_deep, "src/main/java/b/Svc.java": (
            "package b;\n\npublic class Svc {\n    void f(Object o) {\n        var u = (a.dto.OtherDTO.Mid.UserDO) o;\n" + LOG_U + "    }\n}\n")}),
        # import 嵌套了三层链的类之后写简单名
        tcase("t52_three_level_chain_import_simple_name", {"src/main/java/a/dto/OtherDTO.java": other_deep, "src/main/java/b/Svc.java": (
            "package b;\n\nimport a.dto.OtherDTO.Mid.UserDO;\n\npublic class Svc {\n    void f(java.util.List<UserDO> list) {\n        log.info(\"l={}\", list);\n    }\n}\n")}),
    ]
    # 第十二轮：类型索引按定义分桶（同一个包里的顶层类和别的类里的嵌套类可以同名）；子类 / 静态导入 / 通配 import 带进来的成员类型
    top_sens = "package a.dto;\n\npublic class UserDO {\n" + SENS_FIELDS + "}\n"
    top_clean = "package a.dto;\n\npublic class UserDO {\n    public String name;\n}\n"
    deep_clean = "package a.dto;\n\npublic class HolderVO {\n    public static class Mid {\n        public static class UserDO {\n" + CLEAN_FIELDS + "        }\n    }\n}\n"
    deep_sens = deep_clean.replace(CLEAN_FIELDS, SENS_FIELDS)
    holder_vo = "package a.dto;\n\npublic class HolderVO {\n    public static class UserDO {\n%s    }\n}\n"       # 直接嵌一层，%s 处是字段
    base_inner = "package a.dto;\n\npublic class Base {\n    public static class Inner {\n        public static class UserDO {\n" + SENS_FIELDS + "        }\n    }\n}\n"
    holder_p = "package a.dto;\n\npublic class Holder {\n    public static class p {\n        public static class UserDO {\n            public String pwd;\n        }\n    }\n}\n"

    def svc_b(imports: str, param: str = "UserDO u", extends: str = "") -> str:
        """包 b 的 Svc，打印一个参数；imports 是 import 那一段（每行自带换行）。"""
        return ("package b;\n\n" + imports + "\npublic class Svc" + (f" {extends}" if extends else "") + " {\n    void f(" + param + ") {\n"
                + LOG_U + "    }\n}\n")

    def svc_a(param: str) -> str:
        """包 a.dto 的 Svc，打印一个参数。"""
        return "package a.dto;\n\npublic class Svc {\n    void f(" + param + ") {\n" + LOG_U + "    }\n}\n"

    holder_dto = "package b.dto;\n\nimport a.dto.HolderVO;\n\npublic class HolderDTO {\n    public HolderVO.UserDO item;\n}\n"
    cases += [
        # 子类看得到父类型里的成员类型；隔两层也看得到
        tcase("t55_subclass_sees_inherited_member_type", {
            "src/main/java/b/Svc.java": svc_b("import a.dto.Base;\n", "Inner.UserDO u", "extends Base"), "src/main/java/a/dto/Base.java": base_inner}),
        tcase("t56_member_type_inherited_through_two_levels", {
            "src/main/java/b/Svc.java": svc_b("import b.dto.Mid;\n", "Inner.UserDO u", "extends Mid"), "src/main/java/a/dto/Base.java": base_inner,
            "src/main/java/b/dto/Mid.java": "package b.dto;\n\nimport a.dto.Base;\n\npublic class Mid extends Base {\n}\n"}),
        # 对照：同包有个顶层的 Inner（没进索引），Inner.UserDO 指的是它里面的，不是别的类里同名的嵌套类
        tcase("t57_guard_same_named_top_level_class_shadows_the_nested_one", {
            "src/main/java/b/Svc.java": svc_b("", "Inner.UserDO u"), "src/main/java/b/dto/Base.java": base_inner.replace("package a.dto;", "package b.dto;"),
            "src/main/java/b/Inner.java": "package b;\n\npublic class Inner {\n    public static class UserDO {\n        public String name;\n    }\n}\n"}),
        # 静态导入：import static a.dto.Base.Inner、import static a.dto.Base.*；通配 import 一个类的嵌套类
        tcase("t58_static_import_of_nested_type", {"src/main/java/b/Svc.java": svc_b("import static a.dto.Base.Inner;\n", "Inner.UserDO u"), "src/main/java/a/dto/Base.java": base_inner}),
        tcase("t59_static_wildcard_import", {"src/main/java/b/Svc.java": svc_b("import static a.dto.Base.*;\n", "Inner.UserDO u"), "src/main/java/a/dto/Base.java": base_inner}),
        tcase("t60_wildcard_import_of_nested_types", {"src/main/java/b/Svc.java": svc_b("import a.dto.Base.*;\n", "Inner.UserDO u"), "src/main/java/a/dto/Base.java": base_inner}),
        # 对照：静态导入只带进来那一个名字，Holder.UserDO 还是另一个 import 指的那个 Holder 里的（干净）
        tcase("t61_guard_static_import_of_a_member_does_not_hijack_the_outer_class", {
            "src/main/java/b/Svc.java": svc_b("import static x.dto.Holder.MEMBER;\nimport y.dto.Holder;\n", "Holder.UserDO u"),
            "src/main/java/x/dto/Holder.java": "package x.dto;\n\npublic class Holder {\n    public static final int MEMBER = 1;\n\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n",
            "src/main/java/y/dto/Holder.java": holder_vo.replace("HolderVO", "Holder").replace("package a.dto;", "package y.dto;") % CLEAN_FIELDS}),
        # 同包另有同名的顶层 POJO：写的是嵌套的那个（干净 / 敏感）就按嵌套的那个算，四种写法都一样
        tcase("t62_nested_import_next_to_same_named_top_level_pojo", {
            "src/main/java/b/Svc.java": svc_b("import a.dto.HolderVO.Mid.UserDO;\n"), "src/main/java/a/dto/UserDO.java": top_sens,
            "src/main/java/a/dto/HolderVO.java": deep_clean}),
        tcase("t63_guard_sensitive_nested_import_next_to_same_named_top_level_pojo", {
            "src/main/java/b/Svc.java": svc_b("import a.dto.HolderVO.Mid.UserDO;\n"), "src/main/java/a/dto/UserDO.java": top_clean,
            "src/main/java/a/dto/HolderVO.java": deep_sens}),
        tcase("t64_fully_qualified_nested_next_to_same_named_top_level_pojo", {
            "src/main/java/b/Svc.java": svc_b("", "a.dto.HolderVO.Mid.UserDO u"), "src/main/java/a/dto/UserDO.java": top_sens,
            "src/main/java/a/dto/HolderVO.java": deep_clean}),
        tcase("t65_outer_qualified_nested_next_to_same_named_top_level_pojo", {
            "src/main/java/b/Svc.java": svc_b("import a.dto.HolderVO;\n", "HolderVO.UserDO u"), "src/main/java/a/dto/UserDO.java": top_sens,
            "src/main/java/a/dto/HolderVO.java": holder_vo % CLEAN_FIELDS}),
        tcase("t66_guard_outer_qualified_sensitive_nested_next_to_same_named_top_level_pojo", {
            "src/main/java/b/Svc.java": svc_b("import a.dto.HolderVO;\n", "HolderVO.UserDO u"), "src/main/java/a/dto/UserDO.java": top_clean,
            "src/main/java/a/dto/HolderVO.java": holder_vo % SENS_FIELDS}),
        # 外层类没进索引（文件名带非 POJO 后缀）：import 是决定性的，不能剥掉外层类落到同包的同名 POJO 上
        tcase("t67_import_of_nested_class_in_unindexed_outer_class", {
            "src/main/java/b/Svc.java": svc_b("import a.dto.HolderUtil.Mid.UserDO;\n"),
            "src/main/java/a/dto/HolderUtil.java": deep_clean.replace("HolderVO", "HolderUtil"), "src/main/java/a/dto/UserDO.java": top_sens}),
        # 外层类名小写开头（合法的 Java）：以前按「段首大写」剥不动
        tcase("t68_outer_class_name_in_lower_case", {
            "src/main/java/b/Svc.java": svc_b("import a.dto.wrapper.UserVO;\n", "UserVO u"),
            "src/main/java/a/dto/wrapper.java": "package a.dto;\n\npublic class wrapper {\n    public static class UserVO {\n" + SENS_FIELDS + "    }\n}\n"}),
        # 同包别的文件里的嵌套类名撞上真实包名：p.UserDO 是包限定的写法；写了外层类才是那个嵌套类
        tcase("t69_same_package_nested_class_named_like_a_package", {
            "src/main/java/a/dto/Svc.java": svc_a("p.UserDO u"), "src/main/java/a/dto/Holder.java": holder_p, "src/main/java/p/UserDO.java": userdo("p", False)}),
        tcase("t70_guard_same_package_outer_qualified_nested_class", {"src/main/java/a/dto/Svc.java": svc_a("Holder.p.UserDO u"), "src/main/java/a/dto/Holder.java": holder_p}),
        # 字段传播那条路是同一个规则：字段类型写的是嵌套的那个，同包的同名顶层 POJO 不掺进来
        tcase("t71_field_typed_nested_next_to_same_named_top_level_pojo", {
            "src/main/java/a/dto/UserDO.java": top_sens, "src/main/java/a/dto/HolderVO.java": holder_vo % CLEAN_FIELDS,
            "src/main/java/b/dto/HolderDTO.java": holder_dto, "src/main/java/b/Svc.java": log_holder}),
        tcase("t72_guard_field_typed_sensitive_nested_next_to_same_named_top_level_pojo", {
            "src/main/java/a/dto/UserDO.java": top_clean, "src/main/java/a/dto/HolderVO.java": holder_vo % SENS_FIELDS,
            "src/main/java/b/dto/HolderDTO.java": holder_dto, "src/main/java/b/Svc.java": log_holder}),
        # var 从强转推断类型时，限定链指向仓库外：不报（t50–t52 的反向守卫）
        tcase("t73_guard_cast_to_outside_qualified_chain", {
            "src/main/java/a/dto/OtherDTO.java": other_deep, "src/main/java/b/Svc.java": (
                "package b;\n\npublic class Svc {\n    void f(Object o) {\n        var u = (com.ext.OtherDTO.Mid.UserDO) o;\n" + LOG_U + "    }\n}\n")}),
    ]
    # 第十轮：implements / extends 写全限定名，指向仓库外的接口——仓里有同名接口也不能把敏感度传过去
    pay_if = "package q.dto;\n\npublic interface UserIF {\n}\n"
    svc_if = "package s;\n\nimport q.dto.UserIF;\n\npublic class Svc {\n    void f(UserIF u) {\n" + LOG_U + "    }\n}\n"
    anno_with_default = anno_type.replace("    String[] value();", "    String[] value() default {};")     # 当标记注解用（不带实参）得有默认值
    cases += [
        tcase("t41_implements_qualified_outside_interface", {
            "src/main/java/p/dto/PayDTO.java": "package p.dto;\n\npublic class PayDTO implements com.ext.UserIF {\n    /** 身份证号 */\n    public String idCard;\n}\n",
            "src/main/java/q/dto/UserIF.java": pay_if, "src/main/java/s/Svc.java": svc_if}),
        # 对照：全限定名指向仓里的接口，敏感度照常传过去
        tcase("t42_guard_implements_qualified_indexed_interface", {
            "src/main/java/p/dto/PayDTO.java": "package p.dto;\n\npublic class PayDTO implements q.dto.UserIF {\n    /** 身份证号 */\n    public String idCard;\n}\n",
            "src/main/java/q/dto/UserIF.java": pay_if, "src/main/java/s/Svc.java": svc_if}),
        # 第十二轮：父类型上带注解——以前父类型整段读错，接口的敏感度传不过去。
        # 合法的写法只有两种：注解在简单类名前面（implements @Anno UserIF），或者在限定名和简单类名之间（implements q.dto.@Anno UserIF）；
        # 注解写在限定名前面（implements @Anno q.dto.UserIF）javac 不认（它把 @Anno 后面的第一段当成类型名）
        tcase("t74_class_implementing_annotated_interface", {
            "src/main/java/p/dto/PayDTO.java": "package p.dto;\n\nimport q.dto.UserIF;\n\n" + anno_with_default + "public class PayDTO implements @Anno UserIF {\n    /** 身份证号 */\n    public String idCard;\n}\n",
            "src/main/java/q/dto/UserIF.java": pay_if, "src/main/java/s/Svc.java": svc_if}),
        tcase("t75_class_implementing_qualified_interface_annotated_before_the_simple_name", {
            "src/main/java/p/dto/PayDTO.java": "package p.dto;\n\nimport q.dto.UserIF;\n\n" + anno_with_default + 'public class PayDTO implements q.dto.@Anno({"x"}) UserIF {\n    /** 身份证号 */\n    public String idCard;\n}\n',
            "src/main/java/q/dto/UserIF.java": pay_if, "src/main/java/s/Svc.java": svc_if}),
        tcase("t76_class_implementing_interface_annotated_with_brace_args", {
            "src/main/java/p/dto/PayDTO.java": "package p.dto;\n\nimport q.dto.UserIF;\n\n" + anno_with_default + 'public class PayDTO implements @Anno({"x"}) UserIF {\n    /** 身份证号 */\n    public String idCard;\n}\n',
            "src/main/java/q/dto/UserIF.java": pay_if, "src/main/java/s/Svc.java": svc_if}),
    ]
    cases += [
        tcase("t16_local_class_other_method_import_sensitive", {"src/main/java/p/dto/SvcDTO.java": "package p.dto;\n\nimport q.UserDO;\n\npublic class SvcDTO {\n" + local_clean + use + "}\n", "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t17_local_class_same_method_local_sensitive", {"src/main/java/p/dto/SvcDTO.java": "package p.dto;\n\nimport q.UserDO;\n\npublic class SvcDTO {\n    void f() {\n        class UserDO {\n            /** 身份证号 */\n            public String idCard;\n        }\n" + use[len("    void f() {\n"):-len("    }\n")].replace("        UserDO", "        UserDO", 1) + "    }\n}\n", "src/main/java/q/UserDO.java": userdo("q", False)}),
        tcase("t18_member_of_nested_sibling_uses_import", {"src/main/java/p/dto/SvcDTO.java": (
            "package p.dto;\n\nimport q.UserDO;\n\npublic class SvcDTO {\n    static class B {\n        static class UserDO {\n            public String name;\n        }\n    }\n\n"
            "    static class A {\n" + use + "    }\n}\n"), "src/main/java/q/UserDO.java": userdo("q", True)}),
        tcase("t19_member_of_second_toplevel_import_sensitive", {"src/main/java/p/dto/SvcDTO.java": "package p.dto;\n\nimport q.UserDO;\n\npublic class SvcDTO {\n" + use + "}\n\nclass Holder {\n    static class UserDO {\n        public String name;\n    }\n}\n", "src/main/java/q/UserDO.java": userdo("q", True)}),
        # 服务类里自己嵌的 UserDO 不是任何一处同名的 POJO
        tcase("t20_service_nested_clean_import_clean_other_sensitive", {P + "Svc.java": "package p;\n\nimport q.UserDO;\n\npublic class Svc {\n    static class UserDO {\n        public String name;\n    }\n\n" + use + "}\n", "src/main/java/q/UserDO.java": userdo("q", False), "src/main/java/r/UserDO.java": userdo("r", True)}),
        tcase("t21_field_type_shadowed_only_in_method", {
            "src/main/java/p/dto/HolderDTO.java": "package p.dto;\n\nimport q.UserDO;\n\npublic class HolderDTO {\n" + local_clean + "    private UserDO item;\n}\n",
            P + "Svc.java": svc("p", "import p.dto.HolderDTO;\n", "HolderDTO h", '        log.info("h={}", h);\n'), "src/main/java/q/UserDO.java": userdo("q", True)}),
    ]
    # A：数组声明符的各种写法（idCard / idCardNo 敏感，name 不敏感）。参数化类型的数组只能声明、不能 new，所以写全限定名、不带 import
    decls = ["String idCard[]", "String idCard []", "String idCard [][]", "String idCard [] []", "String name, idCardNo", "String name, idCardNo []",
             "String name, idCardNo [ ]", "String idCardNo [], name", "String idCardNo [ ], name", "java.util.List<String>[] idCard", "java.util.List<String> idCard[][]"]
    cases += [ccase(f"a{i:02d}", f"    private {d};\n") for i, d in enumerate(decls, 1)]
    # L / R：日志扫描与记录类的守卫（这次不该有任何变化）
    # 第十轮：类型体的识别不再看左花括号前面的一小段文本——类头再长、匿名类的构造实参里带 lambda 花括号体，字段也还是字段
    def field_class(head: str) -> str:
        """字段 msg 在方法 a 里被再赋值、在方法 b 里打印：字段的数据流跨方法，不跟踪。"""
        return ("package p;\n\npublic class Svc" + head + " {\n    private String msg;\n\n    void a(String password) {\n        msg = \"pwd=\" + password;\n    }\n\n"
                "    void b() {\n        log.info(\"{}\", msg);\n    }\n}\n")

    long_type_params = ", ".join(f"T{i} extends java.lang.Comparable<T{i}> & java.io.Serializable" for i in range(8))     # 类头 470 多个字符
    anon_members = (
        "        private String msg;\n\n        void a(String password) {\n            msg = \"pwd=\" + password;\n        }\n\n"
        "        void b() {\n            log.info(\"{}\", msg);\n        }\n")
    # 菱形匿名类不能声明新的非 private 方法（JLS 9.5.1）：这个壳里的两个方法得是 private 的
    anon_members_private = anon_members.replace("        void a(", "        private void a(").replace("        void b(", "        private void b(")
    calls = "package p;\n\npublic class Svc {\n    String foo(String s) {\n        return s;\n    }\n\n    String bar(String s) {\n        return s;\n    }\n\n"

    def anon_field(head: str, members: str = anon_members) -> str:
        """匿名类的类体里，字段 msg 在方法 a 里被再赋值、在方法 b 里打印：字段不跟踪。"""
        return "package p;\n\npublic class Svc {\n    Object r = " + head + " {\n" + members + "    };\n}\n"

    def anno_class(head: str) -> str:
        """类头里带花括号实参的注解的类，注解类型声明在同一个文件里。"""
        return field_class(head).replace("package p;\n\n", "package p;\n\n" + anno_type)
    # ---- 第十二轮（L）的辅助函数 ----
    def try_res(resources: str, body: str = 'log.info("s={}", s);\n') -> str:
        # try-with-resources 的最后一个资源：初始化式在 try 自己的右括号处结束，以前当成落单的右括号、整条声明丢掉
        return ("package p;\n\npublic class Svc {\n    java.io.StringReader wrap(String s) {\n        return new java.io.StringReader(s);\n    }\n\n"
                "    void f(String password) {\n        try (" + resources + ") {\n            " + body + "        } catch (Exception e) {\n        }\n    }\n}\n")

    def anon_init(decl: str, init: str) -> str:
        # 匿名类 / lambda 的体里的引用不染脏外面声明的变量（打印这个对象打不出它们）；成员层的初始化块（双花括号）是真脏
        return ("package p;\n\npublic class Svc {\n    String password;\n\n    void use(Object o) {\n    }\n\n    void f(String password) {\n        " + decl
                + " = " + init + ";\n        log.info(\"v={}\", v);\n    }\n}\n")

    cases += [
        tcase("l01_sensitive_var", {P + "Svc.java": svc("p", "", "String password", '        log.info("pwd={}", password);\n')}),
        tcase("l02_masked_call", {P + "Svc.java": svc("p", "", "String password", '        log.info("{}", DesensitizeUtil.mask(password));\n')}),
        tcase("l03_whole_pojo", {P + "Svc.java": svc("p", "", "UserDO u"), P + "UserDO.java": userdo("p", True)}),
        tcase("l04_json_serialize", {P + "Svc.java": svc("p", "", "UserDO u", '        log.info("{}", JSON.toJSONString(u));\n'), P + "UserDO.java": userdo("p", True)}),
        tcase("l05_taint_via_local", {P + "Svc.java": svc("p", "", "String password", '        String msg = "pwd=" + password;\n        log.info("{}", msg);\n')}),
        tcase("l06_safe_wrapper", {P + "Svc.java": svc("p", "", "String password", '        log.info("{}", StringUtils.isEmpty(password));\n')}),
        ccase("l07_tostring_missing", "    private String password;\n"),
    # 第九轮：局部变量的普通再赋值；模板里敏感词后面的逗号 / 分号
    tcase("l08_reassign_masks_clears_taint", {P + "Svc.java": "package p;\n\npublic class Svc {\n    void f(String password) {\n        String s = \"pwd=\" + password;\n        s = MaskUtil.mask(s);\n        log.info(\"{}\", s);\n    }\n}\n"}),
    tcase("l09_reassign_adds_sensitive_data", {P + "Svc.java": "package p;\n\npublic class Svc {\n    void f(String password) {\n        String s = \"x\";\n        s = \"pwd=\" + password;\n        log.info(\"{}\", s);\n    }\n}\n"}),
    tcase("l10_reassign_keeps_tainted_data", {P + "Svc.java": "package p;\n\npublic class Svc {\n    void f(String password) {\n        String s = \"pwd=\" + password;\n        s = s.trim();\n        log.info(\"{}\", s);\n    }\n}\n"}),
    tcase("l11_reassign_declared_json", {P + "Svc.java": "package p;\n\npublic class Svc {\n    void f(Object user) {\n        String s;\n        s = JSON.toJSONString(user);\n        log.info(\"{}\", s);\n    }\n}\n"}),
    tcase("l12_assignment_inside_while_condition", {P + "Svc.java": "package p;\n\npublic class Svc {\n    void f(java.util.List<String> lines) {\n        String line = \"x\";\n        java.util.Iterator<String> it = lines.iterator();\n"
        "        while ((line = it.next()) != null && !line.isEmpty()) {\n            log.info(\"line={}\", line);\n        }\n    }\n}\n"}),
    tcase("l13_reassign_in_one_method_only", {P + "Svc.java": "package p;\n\npublic class Svc {\n    void a(String password) {\n        String s = \"x\";\n        s = \"pwd=\" + password;\n        log.info(\"{}\", s);\n    }\n\n"
        "    void b(String s) {\n        log.info(\"{}\", s);\n    }\n}\n"}),
    tcase("l14_template_fullwidth_comma", {P + "Svc.java": svc("p", "", "String val", '        val = "x";\n        log.info("用户密码，{}", val);\n')}),
    tcase("l15_template_halfwidth_comma", {P + "Svc.java": svc("p", "", "String val", '        val = "x";\n        log.info("用户密码,{}", val);\n')}),
    tcase("l16_template_fullwidth_semicolon", {P + "Svc.java": svc("p", "", "String val", '        val = "x";\n        log.info("口令；{}", val);\n')}),
    tcase("l17_guard_keyword_as_own_argument", {P + "Svc.java": svc("p", "", "String val", '        val = "x";\n        log.info("密码", val);\n')}),
        tcase("l18_field_reassigned_in_class_with_long_header", {P + "Svc.java": field_class("<" + long_type_params + ">")}),
        tcase("l19_field_reassigned_in_anonymous_class_with_lambda_in_ctor_args", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    Object r = new Thread(() -> {\n        int z = 1;\n    }) {\n" + anon_members + "    };\n}\n")}),
        tcase("l20_field_reassigned_in_diamond_anonymous_class", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    Object r = new java.util.concurrent.Callable<>() {\n" + anon_members_private
            + "        @Override\n        public Object call() {\n            return null;\n        }\n    };\n}\n")}),
        tcase("l21_field_reassigned_in_anonymous_nested_in_ctor_args", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    private String password;\n\n    Object r = new Thread(new Runnable() {\n        @Override\n        public void run() {\n"
            "            String s = \"x\";\n            s = \"pwd=\" + password;\n            log.info(\"{}\", s);\n        }\n    }) {\n" + anon_members + "    };\n}\n")}),
        # 对照：匿名类里方法内的局部变量照常跟踪
        tcase("l22_guard_local_reassigned_inside_anonymous_class", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    Object r = new Thread(() -> {\n        int z = 1;\n    }) {\n        void a(String password) {\n"
            "            String s = \"x\";\n            s = \"pwd=\" + password;\n            log.info(\"{}\", s);\n        }\n    };\n}\n")}),
        # 再赋值右边的括号层数不限
        tcase("l23_reassignment_rhs_three_paren_levels", {P + "Svc.java": (
            calls + "    String baz(String s) {\n        return s;\n    }\n\n    void f(String password) {\n        String s = \"x\";\n"
            "        s = \"pwd=\" + String.valueOf(foo(bar(baz(password))));\n        log.info(\"{}\", s);\n    }\n}\n")}),
        tcase("l24_reassignment_rhs_four_paren_levels", {P + "Svc.java": (
            calls + "    String baz(String s) {\n        return s;\n    }\n\n    void f(String password) {\n        String s = \"x\";\n"
            "        s = \"pwd=\" + String.valueOf(foo(bar(baz(String.valueOf(password)))));\n        log.info(\"{}\", s);\n    }\n}\n")}),
        # 对照：括号再深，最外层是脱敏调用就是干净的
        tcase("l25_guard_deep_rhs_masked_outermost", {P + "Svc.java": (
            calls + "    String baz(String s) {\n        return s;\n    }\n\n    void f(String password) {\n        String s = \"x\";\n"
            "        s = String.valueOf(MaskUtil.mask(foo(bar(baz(password)))));\n        log.info(\"{}\", s);\n    }\n}\n")}),
        # 枚举常量自己的类体也是类型体：里面的字段不跟踪；常量体里方法内的局部变量、常量实参里 lambda 体的局部变量照常跟踪
        tcase("l27_field_reassigned_in_enum_constant_body", {P + "Op.java": (
            "package p;\n\npublic enum Op {\n    ADD {\n        private String msg;\n\n        void a(String password) {\n"
            "            msg = \"pwd=\" + password;\n        }\n\n        void b() {\n            log.info(\"{}\", msg);\n        }\n    };\n}\n")}),
        tcase("l28_guard_local_in_enum_constant_body_method", {P + "Op.java": (
            "package p;\n\npublic enum Op {\n    ADD {\n        void a(String password) {\n            String s = \"x\";\n            s = \"pwd=\" + password;\n"
            "            log.info(\"{}\", s);\n        }\n    };\n}\n")}),
        tcase("l29_guard_local_in_lambda_in_enum_constant_args", {P + "Op.java": (
            "package p;\n\npublic enum Op {\n    ADD(() -> {\n        String password = \"p\";\n        String s = \"x\";\n        s = \"pwd=\" + password;\n"
            "        log.info(\"{}\", s);\n    }) {\n    };\n\n    Op(Runnable r) {\n    }\n}\n")}),
        # 类型名和构造实参括号、泛型的尖括号之间可以有空白和换行（旧正则容得下，第十轮重写时丢了）
        tcase("l30_anonymous_space_before_ctor_paren", {P + "Svc.java": anon_field("new Thread ()")}),
        tcase("l31_anonymous_newline_before_ctor_paren", {P + "Svc.java": anon_field("new java.lang.Thread\n            ()")}),
        tcase("l32_anonymous_space_before_generic", {P + "Svc.java": anon_field(
            "new java.util.concurrent.Callable <> ()", anon_members_private + "        @Override\n        public Object call() {\n            return null;\n        }\n")}),
        # 对照：这种匿名类里方法内的局部变量照常跟踪
        tcase("l33_guard_local_in_anonymous_with_space", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    Object r = new Thread () {\n        void a(String password) {\n            String s = \"x\";\n            s = \"pwd=\" + password;\n"
            "            log.info(\"{}\", s);\n        }\n    };\n}\n")}),
        # 类头里的注解带花括号实参：找类体不能停在这个花括号上
        tcase("l34_header_annotation_with_brace_args", {P + "Svc.java": anno_class(" extends @Anno({\"x\"}) Object")}),
        tcase("l35_type_param_annotation_with_brace_args", {P + "Svc.java": anno_class("<@Anno({\"x\"}) T>")}),
        # 多声明符的声明每一段各算一条：干净的 s 不报、真脏的 t 要报
        tcase("l36_multi_declarator_second_is_tainted", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        String s = \"x\", t = \"pwd=\" + password;\n        log.info(\"s={}\", s);\n"
            "        log.info(\"t={}\", t);\n    }\n}\n")}),
        tcase("l37_guard_multi_declarator_first_is_tainted", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        final String s = \"pwd=\" + password, t = \"x\";\n        log.info(\"s={}\", s);\n"
            "        log.info(\"t={}\", t);\n    }\n}\n")}),
        # 实参里的 lambda 自带花括号体：括号配平着读，不算语句被花括号打断
        tcase("l26_reassignment_rhs_lambda_in_arguments", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    String wrap(java.util.function.Supplier<String> s) {\n        return s.get();\n    }\n\n"
            "    void f(String password) {\n        String s = \"x\";\n        s = wrap(() -> {\n            return password;\n        });\n        log.info(\"{}\", s);\n    }\n}\n")}),
        # ---- 第十二轮 ----
        tcase("l38_try_with_resources_last_resource", {P + "Svc.java": try_res('var s = wrap("pwd=" + password)')}),
        tcase("l39_try_with_resources_last_of_several_resources", {P + "Svc.java": try_res('var a = wrap("x"); var s = wrap("pwd=" + password)')}),
        # 对照：带污点的是第一个资源
        tcase("l40_guard_try_with_resources_first_resource", {P + "Svc.java": try_res(
            'var s = wrap("pwd=" + password); var a = wrap("x")', 'log.info("a={}", a);\n            log.info("s={}", s);\n')}),
        tcase("l41_anonymous_method_body_does_not_taint_the_variable", {P + "Svc.java": anon_init("Object v", (
            "new Thread() {\n            public void run() {\n                int z = 1;\n                use(password);\n            }\n        }"))}),
        tcase("l42_lambda_block_as_whole_initializer_does_not_taint_the_variable", {P + "Svc.java": anon_init("var v", (
            "(Runnable) () -> {\n            int z = 1;\n            use(password);\n        }"))}),
        tcase("l43_guard_double_brace_initializer_taints_the_variable", {P + "Svc.java": anon_init("var v", (
            'new java.util.HashMap<String, Object>() {{\n            put("k", password);\n        }}'))}),
        tcase("l44_guard_lambda_invoked_in_place_taints_the_variable", {P + "Svc.java": anon_init("var v", (
            "((java.util.function.Supplier<String>) () -> {\n            return password;\n        }).get()"))}),
        tcase("l45_guard_switch_expression_block_taints_the_variable", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        int x = 1;\n        var v = switch (x) {\n            case 1 -> {\n"
            "                int z = 1;\n                yield password;\n            }\n            default -> \"\";\n        };\n" + '        log.info("v={}", v);\n' + "    }\n}\n")}),
        # 窄形态：引用在第一个分号之前，正则 `[^;]+;` 的时代就一直误报
        tcase("l46_field_initializer_in_anonymous_body_does_not_taint_the_variable", {P + "Svc.java": anon_init("Object v", (
            "new Thread() {\n            String name = password;\n        }"))}),
        tcase("l47_anonymous_json_call_does_not_mark_the_variable", {P + "Svc.java": anon_init("Object v", (
            "new Thread() {\n            public void run() {\n                int z = 1;\n                String j = JSON.toJSONString(this);\n            }\n        }"))}),
        # 多声明符里没有初始化式的那一截、以及它后面的声明符
        tcase("l48_bare_declarator_in_multi_declarator_statement", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        String s = \"a\", multi;\n        multi = password;\n"
            '        log.info("m={}", multi);\n    }\n}\n')}),
        tcase("l49_declarators_after_a_bare_one", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        String a = \"x\", b, c = \"pwd=\" + password;\n"
            '        log.info("c={}", c);\n    }\n}\n')}),
        # for 头里声明的变量只管到循环结束：循环之后打印的是同名字段
        tcase("l50_for_header_variable_is_tainted_only_inside_the_loop", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    void f(String password) {\n"
            "        for (String s = password; s.length() > 1; s = s.substring(1)) {\n            log.info(\"in={}\", s);\n        }\n"
            '        log.info("field={}", s);\n    }\n}\n')}),
        tcase("l51_guard_taint_inside_the_loop_body", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    void f(String password) {\n"
            "        for (int i = 0; i < 1; i++) {\n            String t = \"pwd=\" + password;\n            log.info(\"t={}\", t);\n        }\n"
            '        log.info("s={}", s);\n    }\n}\n')}),
        # 再赋值的右边是数组初始化器；多声明符里的 C 风格数组声明符
        tcase("l52_reassignment_rhs_array_initializer", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        var t = new String[]{\"safe\"};\n"
            '        t = new String[]{"pwd=" + password};\n        log.info("t={}", t);\n    }\n}\n')}),
        tcase("l53_c_style_array_declarator_in_multi_declarator_statement", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        String s = \"x\", t[] = {\"safe\"};\n"
            '        t = new String[]{"pwd=" + password};\n        log.info("t={}", t);\n    }\n}\n')}),
        # 反向守卫：类头带花括号实参注解的类，局部变量照常跟踪（找类体时跳过注解，不能把真类体也跳过去）
        tcase("l54_guard_local_in_class_with_header_annotation_brace_args", {P + "Svc.java": (
            "package p;\n\n" + anno_type + "public class Svc extends @Anno({\"x\"}) Object {\n    void f(String password) {\n"
            '        String s = "pwd=" + password;\n        log.info("s={}", s);\n    }\n}\n')}),
        tcase("l55_guard_local_in_class_with_type_parameter_annotation", {P + "Svc.java": (
            "package p;\n\n" + anno_type + "public class Svc<@Anno({\"x\"}) T> {\n    void f(String password) {\n"
            '        String s = "pwd=" + password;\n        log.info("s={}", s);\n    }\n}\n')}),
        ccase("r01_record_annotated_generic", ""),  # 占位，下面替换
    ]
    cases[-1] = Case("r01_record_annotated_generic", {"src/main/java/dto/R.java": (
        "package dto;\n\nimport javax.validation.constraints.Size;\n\npublic record R(java.util.Map<String, @Size(max = 8) String> cache, String password) {\n}\n")})
    # 第十二轮：record 的类型参数上带实参的注解——组件括号以前用 find("(") 找，停在注解的括号上，组件全丢
    cases.append(Case("r02_record_type_parameter_annotated_with_arguments", {"src/main/java/dto/R.java": (
        "package dto;\n\n" + anno_type + 'public record R<@Anno({"x"}) T>(String password, String remark) {\n}\n')}))
    # ---- 第十三轮：初始化式里的块、声明与作用域（L）；继承来的成员类型、同文件同名的成员类型（T）--------------------------
    # 多资源 try：资源之间隔着分号，第二个（中间的）资源的作用域同样只到 try 块结束；块之后打印同名字段不报
    def try_stmt(resources: str) -> str:
        return ("package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    java.io.StringReader wrap(String x) {\n"
                "        return new java.io.StringReader(x);\n    }\n\n    void f(String password) {\n        try (" + resources + ") {\n"
                + '            log.info("in={}", s);\n        } catch (Exception e) {\n        }\n' + '        log.info("field={}", s);\n    }\n}\n')

    def switch_stmt(first_case: str, default_case: str) -> str:
        """String a = switch (x) { <第一个 case>  <default> }; 随后打印 a。一个 switch 里冒号式和箭头式不能混用。"""
        return ("package p;\n\npublic class Svc {\n    void f(String password) {\n        int x = 1;\n        String a = switch (x) {\n            "
                + first_case + "            " + default_case + "\n        };\n" + '        log.info("a={}", a);\n    }\n}\n')

    cases += [
        tcase("l56_try_second_resource_dirty_only_inside_the_try", {P + "Svc.java": try_stmt('var a = wrap("x"); var s = wrap("pwd=" + password)')}),
        tcase("l57_try_middle_resource_of_three_dirty_only_inside_the_try", {P + "Svc.java": try_stmt(
            'var a = wrap("x"); var s = wrap("pwd=" + password); var z = wrap("y")')}),
        # 匿名类重写的 toString()：打印这个对象走的就是它
        tcase("l58_anonymous_tostring_override_taints_the_variable", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n            @Override\n"
            "            public String toString() {\n                return password;\n            }\n        };\n" + '        log.info("v={}", v);\n    }\n}\n')}),
        # 匿名类成员层的字段初始化式（lambda 块、双花括号、switch 表达式的块、再嵌一层匿名类）：打印外面这个对象打不出
        tcase("l59_guard_lambda_field_in_anonymous_class_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n"
            "            Runnable r = () -> {\n                String z = password;\n            };\n        };\n" + '        log.info("v={}", v);\n    }\n}\n')}),
        tcase("l60_guard_double_brace_field_in_anonymous_class_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n"
            "            java.util.Map<String, Object> m = new java.util.HashMap<String, Object>() {{\n"
            "                put(\"k\", password);\n            }};\n        };\n" + '        log.info("v={}", v);\n    }\n}\n')}),
        tcase("l61_guard_switch_expression_field_in_anonymous_class_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n            int x = 1;\n"
            "            String y = switch (x) {\n                case 1 -> {\n                    yield password;\n                }\n                default -> \"\";\n            };\n        };\n"
            + '        log.info("v={}", v);\n    }\n}\n')}),
        tcase("l62_guard_anonymous_tostring_stored_in_a_field_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n            Object inner = new Object() {\n"
            "                @Override\n                public String toString() {\n                    return password;\n                }\n            };\n        };\n"
            + '        log.info("v={}", v);\n    }\n}\n')}),
        # 第一个声明符没有初始化式
        tcase("l63_first_declarator_bare_second_initialized", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        String a, b = \"pwd=\" + password;\n"
            '        log.info("b={}", b);\n    }\n}\n')}),
        tcase("l64_first_declarator_bare_then_reassigned", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        String a, b;\n        b = password;\n"
            '        log.info("b={}", b);\n    }\n}\n')}),
        # 守卫：裸声明符之后不再多出一条 span（第十二轮多出来的那条初始化式是 ", phone"，只是账面错了，结果没变）
        tcase("l65_guard_bare_declarator_named_like_a_sensitive_field_does_not_taint_the_previous_one", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        String s = \"a\", phone;\n"
            '        log.info("s={}", s);\n    }\n}\n')}),
        # switch 表达式：冒号式 case 的块、带标号的语句块
        tcase("l66_colon_style_case_block_of_switch_expression", {P + "Svc.java": switch_stmt(
            'case 1: {\n                yield "v=" + password;\n            }\n', 'default:\n                yield "b";')}),
        tcase("l67_labeled_block_inside_a_case_block_of_switch_expression", {P + "Svc.java": switch_stmt(
            'case 1 -> {\n                lbl: {\n                    yield "v=" + password;\n                }\n            }\n', 'default -> "b";')}),
        # 嵌套数组初始化器的第一个元素紧跟在外层的左花括号后面
        tcase("l68_first_element_of_nested_array_initializer", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        var m = new String[][]{{\"k\", password}, {\"z\"}};\n"
            '        log.info("m={}", m);\n    }\n}\n')}),
        # 无花括号 for 的体是带花括号的语句：污点只到那条语句结束
        tcase("l69_braceless_for_with_a_braced_if_body", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    void f(String password) {\n"
            "        for (String s = password; s.length() > 1; s = s.substring(1)) if (s.length() > 0) {\n"
            "            log.info(\"in={}\", s);\n        }\n" + '        log.info("field={}", s);\n    }\n}\n')}),
        tcase("l70_braceless_for_with_a_braced_if_else_body", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    void f(String password) {\n"
            "        for (String s = password; s.length() > 1; s = s.substring(1)) if (s.length() > 0) {\n"
            "            log.info(\"in={}\", s);\n        } else {\n            int z = 1;\n        }\n" + '        log.info("field={}", s);\n    }\n}\n')}),
        # 再赋值的右边是非数组的花括号形态
        tcase("l71_reassignment_rhs_switch_expression", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        int x = 1;\n        String s = \"x\";\n"
            "        s = switch (x) {\n            case 1 -> {\n                yield password;\n            }\n            default -> \"\";\n        };\n"
            '        log.info("s={}", s);\n    }\n}\n')}),
        tcase("l72_reassignment_rhs_double_brace_initializer", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        java.util.Map<String, Object> s;\n"
            "        s = new java.util.HashMap<String, Object>() {{\n            put(\"k\", password);\n        }};\n"
            '        log.info("s={}", s);\n    }\n}\n')}),
        tcase("l73_guard_reassignment_rhs_anonymous_class_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object s = \"x\";\n        s = new Object() {\n"
            "            void m() {\n                String z = password;\n            }\n        };\n" + '        log.info("s={}", s);\n    }\n}\n')}),
        # 匿名类方法头的 throws 列表很长（四十个异常名，约 680 字符）
        tcase("l74_long_throws_clause_in_anonymous_method", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n" + "".join(f"    static class Failure{i:08d} extends Exception {{\n    }}\n" for i in range(40))
            + "    void f(String password) {\n        Object v = new Object() {\n            void m() throws "
            + ", ".join(f"Failure{i:08d}" for i in range(40))
            + " {\n                String z = password;\n            }\n        };\n" + '        log.info("v={}", v);\n    }\n}\n')}),
        # 守卫：资源初始化式里的 lambda 体、匿名类体里面声明的同名变量是那个块自己的，不是资源——try 块里再赋值的 s 是字段，照旧不跟踪
        tcase("l75_guard_declaration_inside_a_body_nested_in_a_resource_is_not_a_resource", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    interface Fn {\n        int get();\n    }\n\n    int run(Fn f) {\n        return f.get();\n    }\n\n"
            "    java.io.Closeable wrap(Object x) {\n        return null;\n    }\n\n    private String s = \"field-safe\";\n\n"
            "    void f(String password) {\n        try (var a = wrap(run(() -> {\n            String s = password;\n            return s.length();\n        }))) {\n"
            "            s = password;\n" + '            log.info("in={}", s);\n' + "        } catch (Exception e) {\n        }\n"
            '        log.info("field={}", s);\n    }\n}\n')}),
        # 守卫：带类型的 lambda 参数表长得像「第一个声明符没有初始化式」，它不是声明语句——lambda 之后给同名字段赋值照旧不跟踪
        tcase("l76_guard_typed_lambda_parameters_do_not_make_a_same_named_field_a_local", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    interface Fn {\n        int get(String x, String y);\n    }\n\n"
            "    int run(Fn f) {\n        return f.get(\"a\", \"b\");\n    }\n\n    private String s = \"field-safe\";\n\n"
            "    void f(String password) {\n        run((String s, String t) -> {\n            return s.length() + t.length();\n        });\n"
            "        s = password;\n" + '        log.info("s={}", s);\n    }\n}\n')}),
        # 对抗复查（第十三轮回修之后）：toString 带参的重载不是重写，打印对象不会调它；名字和括号之间隔着空白也算重写
        tcase("l77_guard_anonymous_tostring_overload_with_parameters_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n"
            "            public String toString(int mode) {\n                return password;\n            }\n        };\n"
            + '        log.info("v={}", v);\n    }\n}\n')}),
        tcase("l78_anonymous_tostring_with_whitespace_before_the_parentheses", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n"
            "            @Override\n            public String toString     () {\n                return password;\n            }\n        };\n"
            + '        log.info("v={}", v);\n    }\n}\n')}),
    ]
    # 继承来的成员类型、同文件同名的成员类型（T）
    base_nested = "package a.dto;\n\npublic class Base {\n    public static class UserDO {\n%s    }\n}\n"
    top_clean = "package a.dto;\n\npublic class UserDO {\n    public String name;\n}\n"
    uses_userdo = "    void f(UserDO u) {\n" + LOG_U + "    }\n"
    cases += [
        # 同一个简单名在这个文件的几层里各声明了一次：Top.UserDO 干净，Top.Mid.UserDO 的字段是敏感的 SecretVO
        tcase("t77_same_name_member_declared_at_two_nesting_levels", {
            "src/main/java/a/dto/SecretVO.java": "package a.dto;\n\npublic class SecretVO {\n" + SENS_FIELDS + "}\n",
            "src/main/java/a/dto/Top.java": (
                "package a.dto;\n\npublic class Top {\n    public static class UserDO {\n        public String name;\n    }\n\n"
                "    public static class Mid {\n        public static class UserDO {\n            public SecretVO item;\n\n            void f(UserDO u) {\n"
                + LOG_U + "            }\n        }\n    }\n}\n"),
        }),
        # 类头里的父类型写成外层类链，外层类只靠同包看得见：原先解析它时无限重入，整个仓扫不出来
        tcase("t78_header_implements_member_of_same_package_outer_class", {
            "src/main/java/a/dto/Outer.java": "package a.dto;\n\npublic class Outer {\n    public interface UserIF {\n        class Inner {\n"
            + SENS_FIELDS + "        }\n    }\n}\n",
            "src/main/java/a/dto/Svc.java": "package a.dto;\n\npublic class Svc implements Outer.UserIF {\n    void f(Inner i) {\n"
            + '        log.info("i={}", i);\n' + "    }\n}\n",
        }),
        tcase("t79_header_extends_member_of_same_package_outer_class", {
            "src/main/java/a/dto/Outer.java": "package a.dto;\n\npublic class Outer {\n    public static class Base {\n        public static class Inner {\n"
            + SENS_FIELDS + "        }\n    }\n}\n",
            "src/main/java/a/dto/Svc.java": "package a.dto;\n\npublic class Svc extends Outer.Base {\n    void f(Inner i) {\n"
            + '        log.info("i={}", i);\n' + "    }\n}\n",
        }),
        # 类体里继承来的成员类型遮蔽同包的顶层类（JLS 6.4.1）：同包另有干净的顶层 UserDO
        tcase("t80_inherited_member_type_over_same_package_top_level_class", {
            "src/main/java/a/dto/Base.java": base_nested % SENS_FIELDS,
            "src/main/java/a/dto/UserDO.java": top_clean,
            "src/main/java/a/dto/Svc.java": "package a.dto;\n\npublic class Svc extends Base {\n" + uses_userdo + "}\n",
        }),
        tcase("t81_inherited_member_type_over_wildcard_import", {
            "src/main/java/a/dto/Base.java": base_nested % SENS_FIELDS,
            "src/main/java/a/dto/UserDO.java": top_clean,
            "src/main/java/b/Svc.java": "package b;\n\nimport a.dto.*;\n\npublic class Svc extends a.dto.Base {\n" + uses_userdo + "}\n",
        }),
        # 另一个消费点：POJO 的字段类型
        tcase("t82_field_typed_with_inherited_member_type", {
            "src/main/java/a/dto/Base.java": base_nested % SENS_FIELDS,
            "src/main/java/a/dto/UserDO.java": top_clean,
            "src/main/java/a/dto/CardVO.java": "package a.dto;\n\npublic class CardVO extends Base {\n    private UserDO user;\n}\n",
            "src/main/java/b/Svc.java": "package b;\n\nimport a.dto.CardVO;\n\npublic class Svc {\n    void f(CardVO c) {\n"
            + '        log.info("c={}", c);\n' + "    }\n}\n",
        }),
        # 并集的另一头：继承来的是干净的、同包顶层的是敏感的。父类型按整个文件记，分不清，照报（宁多报不漏报）
        tcase("t83_inherited_clean_member_counted_on_top_of_sensitive_same_package_class", {
            "src/main/java/a/dto/Base.java": base_nested % "        public String name;\n",
            "src/main/java/a/dto/UserDO.java": "package a.dto;\n\npublic class UserDO {\n" + SENS_FIELDS + "}\n",
            "src/main/java/a/dto/Svc.java": "package a.dto;\n\npublic class Svc extends Base {\n" + uses_userdo + "}\n",
        }),
        # 兄弟类的父类型：Svc 里嵌了个 Inner extends BaseVO（BaseVO 里嵌着同名的 NVO）。Svc.f 写的 NVO.UserDO 是同包的 b.NVO 里的那个
        tcase("t84_sibling_class_parent_does_not_override_same_package_outer_class", {
            "src/main/java/a/dto/BaseVO.java": "package a.dto;\n\npublic class BaseVO {\n    public static class NVO {\n        public String name;\n    }\n}\n",
            "src/main/java/b/NVO.java": "package b;\n\npublic class NVO {\n    public static class UserDO {\n" + SENS_FIELDS + "    }\n}\n",
            "src/main/java/b/Svc.java": ("package b;\n\npublic class Svc {\n    static class Inner extends a.dto.BaseVO {\n    }\n\n"
                                        "    void f(NVO.UserDO u) {\n" + LOG_U + "    }\n}\n"),
        }),
    ]
    # ---- 第十四轮：初始化块里嵌的类型、switch 的模式变量、循环头与声明头的作用域、var 的类型推断、日志调用的识别（L）；父类型解析、枚举（T） --------
    toString = "public String toString() {\n                return password;\n        }"
    # switch 的模式变量：冒号式的到 default 标签为止（default 臂里的 s 是字段，再赋值不跟踪）；箭头式的是这个臂里的局部变量
    def _pattern(arms: str) -> str:
        return ("package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    void f(Object o, String password) {\n"
                "        switch (o) {\n" + arms + "        }\n    }\n}\n")

    # 无花括号的循环体是 if (…) …; else …;：第一个分号后面还接着 else，这条语句没完
    def _for_body(body: str) -> str:
        return ("package p;\n\npublic class Svc {\n    private String t = \"field-safe\";\n\n    void nop() {\n    }\n\n    void f(String password) {\n"
                "        boolean x = false;\n        for (String t = password; !x; ) " + body + '        log.info("after={}", t);\n    }\n}\n')

    cases += [
        # 初始化块里赋给字段的对象不是外面这个变量，它的 toString() 打印不出来（数组元素里直接创建的那个才是，见 l81）
        tcase("l79_anonymous_tostring_created_in_an_instance_initializer_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n            Object inner;\n"
            "            { inner = new Object() {\n                " + toString + "\n            }; }\n        };\n" + '        log.info("v={}", v);\n    }\n}\n')}),
        tcase("l80_anonymous_tostring_with_a_throws_clause", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n"
            "            public String toString() throws RuntimeException {\n                return password;\n            }\n        };\n"
            + '        log.info("v={}", v);\n    }\n}\n')}),
        # SLF4J 把单元素数组摊开当参数，打印出来就是它的 toString()
        tcase("l81_guard_anonymous_tostring_that_is_an_array_element_taints", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        var v = new Object[]{ new Object() {\n"
            "            " + toString + "\n        } };\n" + '        log.info("v={}", v);\n    }\n}\n')}),
        tcase("l82_guard_tostring_overload_with_a_throws_clause_does_not_taint", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n"
            "            public String toString(int mode) throws RuntimeException {\n                return password;\n            }\n        };\n"
            + '        log.info("v={}", v);\n    }\n}\n')}),
        # 成员头比回看窗口（2 万字符）还长：认不出是哪个成员，别赌它是初始化块
        tcase("l83_guard_member_head_longer_than_the_lookback_window", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String password) {\n        Object v = new Object() {\n            void big() throws "
            + ", ".join(["RuntimeException"] * 2600) + " {\n                String q = password;\n            }\n        };\n" + '        log.info("v={}", v);\n    }\n}\n')}),
        tcase("l84_colon_style_pattern_variable_does_not_reach_the_default_arm", {P + "Svc.java": _pattern(
            "            case String s: break;\n            default: s = \"pwd=\" + password; log.info(\"{}\", s);\n")}),
        tcase("l85_pattern_variable_reassigned_inside_its_arrow_arm", {P + "Svc.java": _pattern(
            "            case String s -> {\n                s = \"pwd=\" + password;\n                log.info(\"{}\", s);\n            }\n            default -> {\n            }\n")}),
        tcase("l86_guard_colon_style_pattern_variable_reassigned_inside_its_own_arm", {P + "Svc.java": _pattern(
            "            case String s:\n                s = \"pwd=\" + password;\n                log.info(\"{}\", s);\n                break;\n            default:\n                break;\n")}),
        tcase("l87_braceless_for_with_a_braceless_if_else", {P + "Svc.java": _for_body("if (x) nop(); else log.info(\"else={}\", t);\n")}),
        tcase("l88_braceless_for_with_a_braceless_if_and_a_braced_else", {P + "Svc.java": _for_body("if (x) nop(); else { log.info(\"else={}\", t); }\n")}),
        tcase("l89_braceless_for_with_an_else_if_chain", {P + "Svc.java": _for_body(
            "if (x) nop(); else if (!x) nop(); else log.info(\"else={}\", t);\n")}),
        tcase("l90_guard_braceless_for_whose_body_is_one_statement", {P + "Svc.java": _for_body("if (x) nop();\n")}),
        # var 从 new 推断类型：new UserDO[0] 是数组、不打元素；带元素的数组初始化器才按元素类型算
        tcase("l91_guard_var_array_created_with_a_size", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f() {\n        var arr = new q.dto.UserDO[0];\n" + '        log.info("arr={}", arr);\n    }\n}\n'),
            "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("l92_guard_var_empty_array_initializer", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f() {\n        var arr = new q.dto.UserDO[]{};\n" + '        log.info("arr={}", arr);\n    }\n}\n'),
            "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("l93_guard_var_array_initializer_with_elements", {P + "Svc.java": (
            "package p;\n\nimport q.dto.UserDO;\n\npublic class Svc {\n    void f() {\n        UserDO u = new UserDO();\n        var v = new UserDO[]{u};\n"
            + '        log.info("v={}", v);\n    }\n}\n'), "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        # 声明头里先闭合一对小括号、再出现花括号：第一个 `)` 不是头的结尾
        tcase("l94_for_header_closes_a_pair_of_parentheses_before_its_block", {P + "Svc.java": (
            "package p;\n\nimport q.dto.UserDO;\n\npublic class Svc {\n    java.util.List<UserDO> list() {\n        return null;\n    }\n\n"
            "    java.util.List<UserDO> concat(java.util.List<UserDO> a, UserDO[] b) {\n        return null;\n    }\n\n    UserDO make() {\n        return null;\n    }\n\n"
            "    void f() {\n        for (UserDO u : concat(list(), new UserDO[]{make()})) {\n" + LOG_U + "        }\n    }\n}\n"),
            "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("l95_parameter_list_with_an_annotation_taking_an_array_argument", {P + "Svc.java": (
            "package p;\n\nimport q.dto.UserDO;\n\npublic class Svc {\n    void save(UserDO user, @java.lang.SuppressWarnings({\"y\"}) String extra) {\n"
            '        log.info("u={}", user);\n    }\n}\n'), "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("l96_response_headers_in_a_payload_log", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    void f(String responseHeaders, String body) {\n" + '        log.info("headers={}, body={}", responseHeaders, body);\n    }\n}\n')}),
        tcase("l97_fluent_api_entered_through_at_level", {P + "Svc.java": (
            "package p;\n\npublic class Svc {\n    static final LoggingEventBuilder log = null;\n\n"
            "    enum Level {\n        INFO\n    }\n\n"
            "    static class LoggingEventBuilder {\n        LoggingEventBuilder atLevel(Level level) {\n            return this;\n        }\n\n"
            "        LoggingEventBuilder addArgument(Object o) {\n            return this;\n        }\n\n"
            "        LoggingEventBuilder setMessage(String m) {\n            return this;\n        }\n\n"
            "        void log() {\n        }\n    }\n\n"
            "    void f(String password) {\n"
            "        log.atLevel(Level.INFO).addArgument(password).setMessage(\"pwd={}\").log();\n    }\n}\n")}),
        # 独立复查报的两条：泛型 POJO 用 var 接住（修 `new Xxx[0]` 时加的前瞻把类型名后面的 `<` 挡了）；带 when 守卫的模式变量原先整条不记
        # （守卫里引用的局部变量必须事实上 final——臂里要再赋值的模式变量自己不能出现在守卫里，javac 报错）
        tcase("l98_a_generic_pojo_created_with_var_is_typed", {P + "Svc.java": (
            "package p;\n\nimport q.dto.BoxVO;\n\npublic class Svc {\n    void f() {\n        var b = new BoxVO<String>();\n        var c = new BoxVO<>();\n"
            + '        log.info("b={}", b);\n        log.info("c={}", c);\n    }\n}\n'),
            "src/main/java/q/dto/BoxVO.java": "package q.dto;\n\npublic class BoxVO<T> {\n    /** 身份证号 */\n    public String idCard;\n}\n"}),
        tcase("l99_guard_a_generic_container_created_with_var_is_not_typed_as_its_element_type", {P + "Svc.java": (
            "package p;\n\nimport q.dto.UserDO;\n\npublic class Svc {\n    void f() {\n        var m = new java.util.HashMap<String, UserDO>();\n"
            + '        log.info("m={}", m);\n    }\n}\n'), "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        tcase("l100_a_pattern_variable_with_a_when_guard_is_tracked", {P + "Svc.java": _pattern(
            "            case String s when o != null -> {\n                s = \"pwd=\" + password;\n                log.info(\"{}\", s);\n            }\n            default -> {\n            }\n")}),
        tcase("l101_a_pattern_variable_with_a_when_guard_containing_a_ternary_is_tracked", {P + "Svc.java": _pattern(
            "            case String s when o != null ? password.isEmpty() : false -> {\n                s = \"pwd=\" + password;\n                log.info(\"{}\", s);\n            }\n            default -> {\n            }\n")}),
        tcase("l102_guard_a_colon_style_pattern_variable_with_a_when_guard_does_not_reach_the_default_arm", {P + "Svc.java": _pattern(
            "            case String s when o != null: break;\n            default: s = \"pwd=\" + password; log.info(\"{}\", s);\n")}),
        # 第二次复查报的三条：泛型模式类型 + when 守卫（门原先拿类型名之后的位置找 case，隔着 `>` 找不到）；模式类型前带的注解挡住找 case
        # （冒号式作用域退化到整个方法块，default 臂里给同名字段赋值被当成本地变量）；`new Xxx().field` / `new Xxx<…>().getter()` 后面还接着调用
        tcase("l103_a_generic_pattern_variable_with_a_when_guard_is_typed", {
            P + "Svc.java": (
                "package p;\n\nimport q.dto.BoxVO;\n\npublic class Svc {\n    void f(BoxVO<String> o) {\n        switch (o) {\n"
                "            case BoxVO<String> b when b != null -> log.info(\"b={}\", b);\n            default -> {\n            }\n        }\n    }\n}\n"),
            "src/main/java/q/dto/BoxVO.java": "package q.dto;\n\npublic class BoxVO<T> {\n    /** 身份证号 */\n    public String idCard;\n}\n",
        }),
        tcase("l104_guard_an_annotated_pattern_variable_does_not_reach_the_default_arm", {
            P + "Svc.java": (
                "package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    void f(Object o, String password) {\n"
                "        switch (o) {\n            case @p.UA(\"x\") String s when o != null: break;\n"
                "            default: s = \"pwd=\" + password; log.info(\"{}\", s);\n        }\n    }\n}\n"),
            "src/main/java/p/UA.java": "package p;\n\npublic @interface UA {\n    String value() default \"\";\n}\n",
        }),
        tcase("l105_guard_a_var_initialized_from_a_member_of_a_new_pojo_is_not_typed_as_the_pojo", {P + "Svc.java": (
            "package p;\n\nimport q.dto.UserDO;\n\npublic class Svc {\n    void f() {\n        var s = new UserDO().idCard;\n"
            + '        log.info("s={}", s);\n    }\n}\n'), "src/main/java/q/dto/UserDO.java": userdo("q.dto", True)}),
        # 第三次复查报的残枝：注解和 final 一起（`@UA final` 是合法的修饰符顺序）、注解在整个限定名前面——往回找 case 时都得越过
        tcase("l106_guard_an_annotated_final_pattern_variable_does_not_reach_the_default_arm", {
            P + "Svc.java": (
                "package p;\n\npublic class Svc {\n    private String s = \"field-safe\";\n\n    void f(Object o, String password) {\n"
                "        switch (o) {\n            case @p.UA(\"x\") final String s: break;\n"
                "            default: s = \"pwd=\" + password; log.info(\"{}\", s);\n        }\n    }\n}\n"),
            "src/main/java/p/UA.java": "package p;\n\npublic @interface UA {\n    String value() default \"\";\n}\n",
        }),
        tcase("l107_an_annotated_final_qualified_generic_pattern_variable_with_a_when_guard_is_typed", {
            P + "Svc.java": (
                "package p;\n\nimport q.dto.BoxVO;\n\npublic class Svc {\n    void f(BoxVO<String> o) {\n        switch (o) {\n"
                "            case @p.UA final q.dto.BoxVO<String> b when b != null -> log.info(\"b={}\", b);\n            default -> {\n            }\n        }\n    }\n}\n"),
            "src/main/java/p/UA.java": "package p;\n\npublic @interface UA {\n    String value() default \"\";\n}\n",
            "src/main/java/q/dto/BoxVO.java": "package q.dto;\n\npublic class BoxVO<T> {\n    /** 身份证号 */\n    public String idCard;\n}\n",
        }),
    ]
    # 父类型的解析、枚举（T）
    cases += [
        # 同一个简单名既在成员层又在两层：Impl 的类头里写的 XIF 是 DeepVO 的成员（压过逐项 import b.other.XIF）
        tcase("t85_nested_class_header_with_a_same_name_member_declared_at_two_levels", {
            "src/main/java/b/other/XIF.java": "package b.other;\n\npublic interface XIF {\n}\n",
            "src/main/java/a/dto/DeepVO.java": (
                "package a.dto;\n\nimport b.other.XIF;\n\npublic class DeepVO {\n    public interface XIF {\n    }\n\n"
                "    public static class Mid2 {\n        public interface XIF {\n        }\n    }\n\n"
                "    public static class Impl implements XIF {\n" + SENS_FIELDS + "    }\n}\n"),
            "src/main/java/a/dto/ChannelDO.java": "package a.dto;\n\nimport a.dto.DeepVO.XIF;\n\npublic class ChannelDO {\n    private XIF x;\n}\n",
            "src/main/java/p/Svc.java": "package p;\n\nimport a.dto.ChannelDO;\n\npublic class Svc {\n    void f(ChannelDO c) {\n" + '        log.info("c={}", c);\n' + "    }\n}\n",
        }),
        # 两个父类型都写了限定名：嵌套类头里 Sub.Token 的 Sub 是另一个父类型 Outer.UserIF 带进来的成员
        tcase("t86_two_qualified_parents_one_qualifier_brought_in_by_the_other", {
            "src/main/java/a/dto/Outer.java": (
                "package a.dto;\n\npublic class Outer {\n    public static class UserIF {\n        public static class Sub {\n            public static class Token {\n"
                "                public static class Secret {\n" + SENS_FIELDS + "                }\n            }\n        }\n    }\n}\n"),
            "src/main/java/a/dto2/Secret.java": "package a.dto2;\n\npublic class Secret {\n    public String name;\n}\n",
            "src/main/java/a/dto/VictimVO.java": (
                "package a.dto;\n\nimport a.dto2.Secret;\n\npublic class VictimVO extends Outer.UserIF implements Runnable {\n"
                "    public static class Mid extends Sub.Token {\n        private Secret remark;\n    }\n\n    public void run() {\n    }\n}\n"),
            "src/main/java/p/Svc.java": "package p;\n\nimport a.dto.VictimVO.Mid;\n\npublic class Svc {\n    void f(Mid m) {\n" + '        log.info("m={}", m);\n' + "    }\n}\n",
        }),
        # 枚举和类一样：实例字段查敏感、字段类型和 implements 的接口参与传播（枚举常量不是字段）
        tcase("t87_enum_with_a_sensitive_field_type_is_reported_when_printed_whole", {
            "src/main/java/a/dto/UserDO.java": userdo("a.dto", True),
            "src/main/java/a/dto/Op.java": (
                "package a.dto;\n\npublic enum Op {\n    OK(\"o\"), BAD(\"b\");\n\n    private UserDO user;\n    private final String label;\n\n"
                "    Op(String label) {\n        this.label = label;\n    }\n}\n"),
            "src/main/java/p/Svc.java": "package p;\n\nimport a.dto.Op;\n\npublic class Svc {\n    void f(Op o) {\n" + '        log.info("o={}", o);\n' + "    }\n}\n",
        }),
        tcase("t88_enum_own_sensitive_fields_are_reported_and_enum_constants_are_not_fields", {
            "src/main/java/a/dto/Op.java": (
                "package a.dto;\n\npublic enum Op {\n    OK,\n    BAD {\n        String label() {\n            return \"b\";\n        }\n    },\n    UGLY;\n\n"
                "    private String password;\n" + SENS_FIELDS + "}\n"),
        }),
        tcase("t89_enum_passes_its_sensitivity_to_the_interface_it_implements", {
            "src/main/java/a/dto/UserIF.java": "package a.dto;\n\npublic interface UserIF {\n}\n",
            "src/main/java/a/dto/Op.java": "package a.dto;\n\npublic enum Op implements UserIF {\n    OK;\n" + SENS_FIELDS + "}\n",
            "src/main/java/p/Svc.java": "package p;\n\nimport a.dto.UserIF;\n\npublic class Svc {\n    void f(UserIF x) {\n" + '        log.info("x={}", x);\n' + "    }\n}\n",
        }),
        # ToString 检查里的枚举：Lombok 的 @ToString 能标在枚举上（@Data / @Value 标不上），手写的 toString() 也一样查，和类同形状同报
        tcase("t90_enum_with_lombok_tostring_and_a_sensitive_field", {
            "src/main/java/a/dto/Op.java": "package a.dto;\n\n@lombok.ToString\npublic enum Op {\n    OK;\n\n    private String password;\n}\n",
        }),
        tcase("t91_enum_with_a_manual_tostring_that_prints_a_sensitive_field", {
            "src/main/java/a/dto/Op.java": (
                "package a.dto;\n\npublic enum Op {\n    OK;\n\n    private String password;\n\n    public String toString() {\n        return password;\n    }\n}\n"),
        }),
        tcase("t92_guard_enum_whose_lombok_tostring_excludes_the_sensitive_field", {
            "src/main/java/a/dto/Op.java": (
                "package a.dto;\n\n@lombok.ToString\npublic enum Op {\n    OK;\n\n    @lombok.ToString.Exclude\n    private String password;\n}\n"),
        }),
    ]
    # M：merge-llm 的载荷序列
    svc_repo = {P + "Svc.java": svc("p", "", "String password", '        log.info("pwd={}", password);\n')}
    item = nf("src/main/java/svc/New.java", 7, "New.card", data_level="C1")
    pid = next(c.name for c in cases if c.name == "l01_sensitive_var")
    base_f = "src/main/java/p/Svc.java"
    m = [
        ("m01_rereport_p0_without_level", [{"new_findings": [dict(item, severity="P2")]}, {"verdicts": [{"id": "@0", "verdict": "confirmed", "reason": "看过"}]}, {"new_findings": [dict(item, severity="P0", data_level="")]}]),
        ("m02_rereport_p0_with_level", [{"new_findings": [dict(item, severity="P2")]}, {"verdicts": [{"id": "@0", "verdict": "confirmed", "reason": "看过"}]}, {"new_findings": [dict(item, severity="P0", data_level="C3")]}]),
        ("m03_same_payload_milder_then_severe", [{"new_findings": [dict(item, severity="P1", data_level="C2"), dict(item, severity="P0", data_level="C3")]}]),
        ("m04_same_payload_severe_then_milder", [{"new_findings": [dict(item, severity="P0", data_level="C3"), dict(item, severity="P1", data_level="C2")]}]),
        ("m05_verdict_reason_kept", [{"verdicts": [{"id": "@L01", "verdict": "confirmed", "reason": "核实：确实明文输出"}]}, {"verdicts": [{"id": "@L01", "verdict": "confirmed"}]}]),
        ("m06_false_positive_then_rereport", [{"new_findings": [dict(item, severity="P2")]}, {"verdicts": [{"id": "@0", "verdict": "false_positive", "reason": "误报"}]}, {"new_findings": [dict(item, severity="P0", data_level="C3")]}]),
        ("m07_waived_then_rereport", [{"new_findings": [dict(item, severity="P2")]}, {"verdicts": [{"id": "@0", "verdict": "waived", "reason": "备案"}]}, {"new_findings": [dict(item, severity="P0", data_level="C3")]}]),
        ("m08_path_spellings", [{"new_findings": [dict(item, file=f) for f in ("./src/main/java/svc/New.java", "src//main/java/svc/New.java", "src/../src/main/java/svc/New.java", "src/main/java/svc/New.java/", "src" + B + "main" + B + "java" + B + "svc" + B + "New.java")]}]),
        ("m09_absolute_inside_repo", [{"new_findings": [dict(item, file="{repo}/src/main/java/svc/New.java")]}]),
        ("m10_outside_paths", [{"new_findings": [dict(item, file="/etc/New.java", symbol="x.a"), dict(item, file="C:" + B + "work" + B + "New.java", symbol="x.b"), dict(item, file="../out/New.java", symbol="x.c")]}]),
        ("m11_same_payload_twice", [{"new_findings": [dict(item, severity="P1")]}, {"new_findings": [dict(item, severity="P1")]}]),
        ("m12_rereport_milder", [{"new_findings": [dict(item, severity="P0", data_level="C3")]}, {"new_findings": [dict(item, severity="P1", data_level="C1")]}]),
        ("m13_old_artefact_raw_spelling", [{"@legacy": "./src/main/java/svc/New.java"}, {"new_findings": [dict(item, file="./src/main/java/svc/New.java")]}]),
        ("m14_old_artefact_already_duplicated", [{"@legacy": "./src/main/java/svc/New.java"}, {"@legacy": "src/main/java/svc/New.java"}, {"new_findings": [dict(item)]}]),
        ("m15_legacy_found_by_location_upgraded", [{"@legacy": "./src/main/java/svc/New.java"}, {"new_findings": [dict(item, severity="P0", data_level="C3", reason="核实")]}]),
        ("m16_llm_verdict_replayed_without_reason", [{"new_findings": [dict(item)]}, {"verdicts": [{"id": "@0", "verdict": "confirmed", "reason": "看过"}]}, {"verdicts": [{"id": "@0", "verdict": "confirmed"}]}]),
        ("m17_re_report_symbol_case_differs", [{"new_findings": [dict(item)]}, {"new_findings": [dict(item, symbol="New.CARD", severity="P0")]}]),
    ]
    for name, merges in m:
        cases.append(Case(name, dict(svc_repo), merges=merges))
    cases.append(Case("m18_merge_without_repo_path", dict(svc_repo), merges=[{"new_findings": [dict(item, file="{repo}/src/main/java/svc/New.java")]}], merge_without_repo=True))
    # P：路径字节 × 区域设置（走命令行 + 真 Checkstyle）
    bad_name = os.fsdecode(b"src/main/java/dto/CardDTO\xff.java")
    bad_dir = os.fsdecode(b"src/main/java/dto/\xd6\xd0/CardDTO.java")
    cn = "src/main/java/用户模块/CnUserDO.java"
    p = [
        Case("p01_non_utf8_file_name", {bad_name: CARD_MISSING}, locale="C.UTF-8", skip_comments=False),
        Case("p02_non_utf8_directory", {bad_dir: CARD_MISSING}, locale="C.UTF-8", skip_comments=False),
        Case("p03_utf8_dir_utf8_locale", {cn: CN_MISSING}, locale="C.UTF-8", skip_comments=False),
        Case("p04_utf8_dir_ascii_jvm", {cn: CN_MISSING}, locale="C", skip_comments=False),
        Case("p05_mixed_dirs_ascii_jvm", {cn: CN_MISSING, "src/main/java/dto/UserDO.java": CN_MISSING.replace("用户模块", "dto").replace("CnUserDO", "UserDO")}, locale="C", skip_comments=False),
        Case("p06_non_utf8_repo_root", {"src/main/java/dto/CardDTO.java": CARD_MISSING}, locale="C.UTF-8", skip_comments=False, repo_dir=os.fsdecode(b"fix\xff5")),
        Case("p07_non_utf8_repo_root_gbk_locale", {"src/main/java/dto/CardDTO.java": CARD_MISSING}, locale="zh_CN.GBK", skip_comments=False, repo_dir=os.fsdecode(b"fix\xff5")),
        Case("p08_utf8_dir_gbk_locale", {"src/main/java/dto/订单/CardDTO.java": CARD_MISSING}, locale="zh_CN.GBK", skip_comments=False),
        Case("p09_percent_in_dir", {"src/main/java/dto/CardDTO.java": CARD_MISSING}, locale="C.UTF-8", skip_comments=False, repo_dir="pct%af"),
        Case("p10_symlink_loop_file", {"src/main/java/dto/CardDTO.java": CARD_MISSING}, links=(("src/main/java/dto/Loop.java", "Loop.java"),)),
        # 基准提交里是真实文件，工作区里换成了悬空的符号链接：路径在 diff 窗口里，打不开它 → file_missing。
        # （以前的写法是把符号链接提交进基准、工作区不动，它根本不在 diff 窗口里，三棵树全空）
        Case("p11_tracked_file_replaced_by_dangling_symlink", {P + "Svc.java": svc("p", "", "dto.X x", '        log.info("x={}", x);\n')},
             base={"README.md": "x\n", "src/main/java/dto/X.java": "package dto;\n\n@lombok.Data\npublic class X {\n    private String pwd;\n}\n"},     # 类名要和文件名对得上（基准文件也要是合法 Java）
             links=(("src/main/java/dto/X.java", "nowhere/X.java"),)),
    ]
    # 第十轮：工作区里换成符号链接的文件（类型变化）。发现要归在 diff 列出的这个路径上，不归到它指向的文件头上
    # （那个文件可能根本没改；指向仓库外时还会把机器上的绝对路径带进报告）；是不是 POJO 也按这个路径算，内容照常读链接指向的文件
    target_undocumented = "package dto;\n\npublic class Target {\n    private String phone;\n    private String remark;\n}\n"
    victim_clean = "package dto;\n\npublic class Victim {\n    private String x;\n}\n"
    helper_pwd = "package svc;\n\n@lombok.Data\npublic class Victim {\n    private String pwd;\n}\n"
    readme = {"README.md": "x\n"}
    p += [
        Case("p13_symlink_to_unchanged_sibling", {}, base={**readme, "src/main/java/dto/Target.java": target_undocumented, "src/main/java/dto/Victim.java": victim_clean},
             links=(("src/main/java/dto/Victim.java", "Target.java"),), skip_comments=False),
        Case("p14_symlink_to_file_outside_repo", {}, base={**readme, "src/main/java/dto/Victim.java": victim_clean},
             outside={"Victim.java": "package dto;\n\npublic class Victim {\n    private String phone;\n}\n"},
             links=(("src/main/java/dto/Victim.java", "../../../../{out}/Victim.java"),), skip_comments=False),
        Case("p15_pojo_path_symlink_into_non_pojo_dir", {"src/main/java/svc/Victim.java": helper_pwd}, base={**readme, "src/main/java/dto/Victim.java": victim_clean},
             links=(("src/main/java/dto/Victim.java", "../svc/Victim.java"),), skip_comments=False),
        Case("p16_full_scan_pojo_path_symlink_into_non_pojo_dir", {}, base={**readme, "src/main/java/dto/Victim.java": victim_clean, "src/main/java/svc/Victim.java": helper_pwd},
             links=(("src/main/java/dto/Victim.java", "../svc/Victim.java"),), skip_comments=False, full_scan=True),
        # 对照：链接指向的 POJO 文件自己也改了——两个路径各报各的
        Case("p17_symlink_to_changed_pojo_file", {"src/main/java/dto/Real.java": "package dto;\n\n@lombok.Data\npublic class Real {\n    private String pwd;\n}\n"},
             base={**readme, "src/main/java/dto/Victim.java": victim_clean, "src/main/java/dto/Real.java": "package dto;\n\npublic class Real {\n    private String remark;\n}\n"},
             links=(("src/main/java/dto/Victim.java", "Real.java"),), skip_comments=False),
        # 非 POJO 目录下的路径指向一个 POJO 文件：按路径算不是 POJO；那个 POJO 文件自己没改，不重报存量
        Case("p18_non_pojo_path_symlink_to_pojo_file", {}, base={**readme, "src/main/java/dto/Real.java": "package dto;\n\n@lombok.Data\npublic class Real {\n    private String pwd;\n}\n"},
             links=(("src/main/java/svc/Link.java", "../dto/Real.java"),), skip_comments=False),     # 路径名不能撞上非 POJO 后缀（Helper / Util 这类本身就不算 POJO）
        # 全量扫描：链接和它的目标在同一个仓里，是同一份源码——只报一次（留按路径算得上 POJO 的那条；都不是就留真实文件的路径）
        Case("p19_full_scan_link_and_target_in_same_repo", {}, base={**readme, "src/main/java/svc/Victim.java": (
            "package svc;\n\npublic class Victim {\n    void f(String password) {\n        log.info(\"pwd={}\", password);\n    }\n}\n"), "src/main/java/dto/Victim.java": victim_clean},
             links=(("src/main/java/dto/Victim.java", "../svc/Victim.java"),), full_scan=True, skip_comments=False),
        # 对照：非 POJO 目录下的链接指向一个 POJO 文件——留 POJO 文件自己的路径
        Case("p20_full_scan_non_pojo_link_to_pojo_file", {}, base={**readme, "src/main/java/dto/Real.java": "package dto;\n\n@lombok.Data\npublic class Real {\n    private String pwd;\n}\n"},
             links=(("src/main/java/svc/Link.java", "../dto/Real.java"),), full_scan=True, skip_comments=False),
    ]
    cases += p
    # 全量扫描：没改动的文件也在范围内（diff 模式下这个仓库一条发现都没有）
    cases.append(Case("p12_full_scan_covers_unchanged_files", {"README.md": "x\n"},
                      base={"README.md": "x\n", P + "Svc.java": svc("p", "", "String password", '        log.info("pwd={}", password);\n')}, full_scan=True))
    return cases


# ---- 随机对拍：按语法生成合法 Java，行尾注释读没读到由构造给出 ------------------------------------

_WORDS = ["plain", "don't", "can't", '"quoted"', "'c'", "// not a comment", "/* text", "a /* b", "it's", '"', "'"]


def rand_str(rng: random.Random) -> str:
    """合法的字符串字面量：内容里的引号和反斜杠都转义，可以含 // 和 /*。"""
    alphabet = ["a", "b", " ", "/", "*", "//", "/*", "'", Q, B, "密码", "卡号"]
    body = "".join(ch.replace(B, B + B).replace(Q, B + Q) for ch in rng.choices(alphabet, k=rng.randint(0, 6)))
    return Q + body + Q


def rand_expr(rng: random.Random) -> str:
    """合法的 String 初始化表达式：以字符串字面量开头，后面可以再接字符串 / 字符字面量。
    （单个字符字面量是 char、两个相加是 int，都赋不给 String——第一版没管这个，javac 拒了一批。）"""
    parts = [rand_str(rng)]
    for _ in range(rng.randint(0, 2)):
        parts.append(rand_str(rng) if rng.random() < 0.7 else rng.choice(["'/'", "'" + B + "''", "'" + Q + "'", "'a'", "'" + B + B + "'"]))
    return " + ".join(parts)


def fuzz_sources(count: int, seed: int = FUZZ_SEED):
    """→ [(源码, remark 字段应有的行尾注释, 是否分行声明)]。分行声明（分号在下一行）的那一行如果有行尾注释，解析器现在读不到
    （只看字段首行，已提交版本起就如此）——这是已知限制，单独计数，不混进回归里。类体开头是随机的「无关内容」：空行、上一行开、以后某行闭合的块注释、
    跨行文本块、带刁钻字面量的字段；然后是 remark 字段（随机初始化式，分号有时在下一行；行尾注释前有时有一段同行闭合的块注释，
    和行尾注释粘在一起写成 `*///`），一半带行尾注释。"""
    rng = random.Random(seed)
    out = []
    for _ in range(count):
        lines: list[str] = []
        for _ in range(rng.randint(0, 5)):
            kind = rng.choice(["blank", "block", "text", "field"])
            if kind == "blank":
                lines.append("")
            elif kind == "block":
                inner = rng.randint(0, 2)
                lines.append("    /* " + rng.choice(_WORDS))
                for _ in range(inner):
                    lines.append("     " + rng.choice(_WORDS))
                lines.append("     */ private int z%d;" % len(lines) if rng.random() < 0.5 else "     */")
            elif kind == "text":                       # 跨行文本块：起始定界符后必须换行，内容行里可以有引号、撇号、//
                lines.append("    private String t%d = %s" % (len(lines), Q * 3))
                for _ in range(rng.randint(0, 2)):
                    lines.append("        " + rng.choice(["more // text", "don't", 'say " hi', '"', "'"]))
                lines.append("        %s;" % (Q * 3))
            else:
                lines.append("    private String k%d = %s;" % (len(lines), rand_expr(rng)))
        split = rng.random() < 0.2
        glued = ""
        if not split and rng.random() < 0.3:
            # 上一行开的块注释，在 remark 这一行的开头才闭合（第八轮第 1 条回归的触发写法）。
            # 分行声明的后面接不上 `word */ `，不能留一段没闭合的块注释（第九轮之前这里生出过约 80 份 javac 都拒的源码）
            lines.append("    /* " + rng.choice(_WORDS))
            for _ in range(rng.randint(0, 2)):
                lines.append("     " + rng.choice(_WORDS))
            glued = rng.choice(_WORDS) + " */ "
        if split:
            lines.append("    private String remark = %s" % rand_str(rng))
            lines.append("        ;%s" % (" // 证件号" if rng.random() < 0.5 else ""))
            expected = lines[-1].split("// ", 1)[1] if "// " in lines[-1] else ""
        else:
            trail = "// 证件号" if rng.random() < 0.5 else ""
            if rng.random() < 0.4:
                # 同行闭合的块注释；和行尾注释之间不留空格就是粘连写法（*///）
                block = "/**/" if rng.random() < 0.2 else rng.choice(["/* %s */", "/** %s */"]) % rng.choice(_WORDS)
                tail = " " + block + rng.choice([" ", "", "\t"]) + trail
            else:
                tail = (" " + trail) if trail else ""
            lines.append("    " + glued + "private String remark = %s;%s" % (rand_expr(rng), tail))
            expected = "证件号" if trail else ""
            split = False
        lines.append("    private String other;")
        out.append(("package dto;\n\npublic class CardDTO {\n" + "\n".join(lines) + "\n}\n", expected, split))
    return out


def fuzz_declarators() -> list[tuple[str, list[str]]]:
    """C 风格 / Java 风格数组声明符的各种写法 → (声明, 应有的字段名)。敏感名 idCard / password，不敏感 name。"""
    return [
        ("private String idCard[];", ["idCard"]), ("private String idCard [];", ["idCard"]), ("private String idCard [][];", ["idCard"]),
        ("private String idCard [] [];", ["idCard"]), ("private String[] idCard;", ["idCard"]), ("private String[][] idCard;", ["idCard"]),
        ("private String name, idCardNo;", ["name", "idCardNo"]), ("private String name, idCardNo [];", ["name", "idCardNo"]),
        ("private String name, idCardNo [ ];", ["name", "idCardNo"]), ("private String name, idCardNo [][];", ["name", "idCardNo"]),
        ("private String idCardNo [], name;", ["idCardNo", "name"]), ("private String idCardNo [ ], name;", ["idCardNo", "name"]),
        ("private String idCardNo [], password [ ], name;", ["idCardNo", "password", "name"]),
        ("private java.util.List<String>[] idCard [][];", ["idCard"]), ("private int a, b [][], c;", ["a", "b", "c"]),
    ]


def fuzz_invalid_sources(sources) -> list[int]:
    """随机对拍生成的源码必须是合法 Java，真值才站得住：整批交给 javac（类名改成互不重复的、去掉包名），返回编译不过的下标。
    没有 javac 时返回空列表。上一版的生成器在分行分支里留了一段没闭合的块注释，1500 份里约 80 份 javac 都拒。"""
    javac = shutil.which("javac")
    if javac is None or not sources:
        return []
    with tempfile.TemporaryDirectory(prefix="slr-fuzz-") as work:
        names = []
        for i, (src, _expected, _split) in enumerate(sources):
            name = f"Card{i}"
            Path(work, name + ".java").write_text(src.replace("package dto;\n\n", "").replace("CardDTO", name), encoding="utf-8")
            names.append(str(Path(work, name + ".java")))
        proc = subprocess.run([javac, "-encoding", "UTF-8", "-d", str(Path(work, "out")), *names], capture_output=True, text=True, errors="replace")
    return sorted({int(m) for m in re.findall(r"/Card(\d+)\.java:\d+: error", proc.stderr)})


# ---- 手写夹具的合法性 ------------------------------------------------------------------------------

# 仓外的类：Lombok / 校验注解，以及夹具里 import 或限定名指向的「仓库外同名类」
_LIBRARY_STUBS = {
    "lombok/Data.java": "package lombok;\n\npublic @interface Data {\n}\n",
    "lombok/ToString.java": ("package lombok;\n\npublic @interface ToString {\n    boolean onlyExplicitlyIncluded() default false;\n\n    String[] of() default {};\n\n"
                                 "    String[] exclude() default {};\n\n    @interface Exclude {\n    }\n}\n"),
    "javax/validation/constraints/Size.java": (
        "package javax.validation.constraints;\n\n@java.lang.annotation.Target(java.lang.annotation.ElementType.TYPE_USE)\n\npublic @interface Size {\n"
        "    int max() default 0;\n}\n"),
    "com/ext/UserDO.java": "package com.ext;\n\npublic class UserDO {\n}\n",
    "com/ext/UserIF.java": "package com.ext;\n\npublic interface UserIF {\n}\n",
    "com/ext/OtherDTO.java": "package com.ext;\n\npublic class OtherDTO {\n    public static class Mid {\n        public static class UserDO {\n        }\n    }\n}\n",
    "com/a/UserDO.java": "package com.a;\n\npublic class UserDO {\n}\n",
    "com/b/UserDO.java": "package com.b;\n\npublic class UserDO {\n}\n",
}
# 夹具里裸用的工具类：每个包里都放一份（夹具不带 import）
_EVERY_PACKAGE_STUBS = {
    "Logs": "public class Logs {\n    public static final Logs log = new Logs();\n\n    public void info(String s, Object... a) {\n    }\n}\n",
    "MaskUtil": "public class MaskUtil {\n    public static String mask(String s) {\n        return s;\n    }\n}\n",
    "DesensitizeUtil": "public class DesensitizeUtil {\n    public static String mask(String s) {\n        return s;\n    }\n}\n",
    "StringUtils": "public class StringUtils {\n    public static boolean isEmpty(String s) {\n        return false;\n    }\n}\n",
    "JSON": "public class JSON {\n    public static String toJSONString(Object o) {\n        return null;\n    }\n}\n",
}
_LOG_USE_RE = re.compile(r"(?<![\w.$])log\s*\.\s*(?:trace|debug|info|warn|error|fatal)\s*\(")
_LOG_DECL_RE = re.compile(r"\bLogs\s+log\b|\blog\s*=[^=]")
_PKG_LINE_RE = re.compile(r"\s*package\s+([\w.]+)\s*;")
_IDENT_STEM_RE = re.compile(r"[A-Za-z_$][\w$]*\Z")


def _with_logger(source: str) -> str:
    """夹具里裸用的 log 当成项目里 Lombok 注入的 logger：校验时在 package 语句后面补一行静态导入，夹具本身不改。"""
    if not _LOG_USE_RE.search(source) or _LOG_DECL_RE.search(source):
        return source
    pkg = _PKG_LINE_RE.match(source)
    return f"{source[:pkg.end()]}\nimport static {pkg.group(1)}.Logs.log;{source[pkg.end():]}" if pkg else source


def javac_errors(groups: list[dict[str, str]]) -> dict[int, list[str]]:
    """几组源码交给 javac（每组一次：组内文件一起编译，类名不能重复），补上仓外的类和各个包里的 log / 工具类桩
    → {组的序号: [javac 的报错行（去掉临时目录前缀）]}，编译得过的组不出现。没有 javac 时返回 {}。"""
    javac = shutil.which("javac")
    if javac is None:
        return {}
    packages = {pkg for group in groups for text in group.values() for pkg in _PKG_LINE_RE.findall(text)}
    with tempfile.TemporaryDirectory(prefix="slr-javac-") as tmp:
        work = Path(tmp)
        stubs = {rel: text for rel, text in _LIBRARY_STUBS.items()}
        stubs.update(
            (pkg.replace(".", "/") + f"/{name}.java", f"package {pkg};\n\n{text}")
            for pkg in sorted(packages) for name, text in _EVERY_PACKAGE_STUBS.items()
        )
        for rel, text in stubs.items():
            put(work / "stubs" / rel, text)
        boot = subprocess.run(
            [javac, "-encoding", "UTF-8", "-proc:none", "-nowarn", "-d", str(work / "stubs-out"), *[str(work / "stubs" / r) for r in stubs]],
            capture_output=True, text=True, errors="replace",
        )
        if boot.returncode != 0:              # 桩自己编译不过：用到它的夹具会全被判成非法 Java，报错还指向各个夹具
            raise RuntimeError("门禁的桩源码自己编译不过（不是夹具的错）:" + "\n" + "\n".join(boot.stderr.splitlines()[:12]))

        def run(item: tuple[int, dict[str, str]]) -> list[str]:
            idx, group = item
            out = work / f"g{idx}"
            for rel, text in group.items():
                put(out / rel, _with_logger(text))
            proc = subprocess.run(
                [javac, "-encoding", "UTF-8", "-proc:none", "-nowarn", "-cp", str(work / "stubs-out"), "-d", str(out / "classes"),
                 *[str(out / r) for r in group]], capture_output=True, text=True, errors="replace",
            )
            return [line.replace(str(out) + '/', '') for line in proc.stderr.splitlines() if ": error: " in line]

        with ThreadPoolExecutor(os.cpu_count() or 1) as pool:        # 每组一个小 JVM，启动是大头：能并行多少就并行多少
            return {idx: lines for idx, lines in enumerate(pool.map(run, enumerate(groups))) if lines}


def invalid_fixtures(work: Path) -> list[str]:
    """手写夹具是不是合法 Java：逐个用例把工作区里的 .java 交给 javac，基准提交里的 .java 另编一组（用例名后面标「基准」——
    被工作区里的符号链接顶掉的文件只在这里查得到）→ 编译不过的 [(用例名, javac 报错)]。
    真值是按「合法 Java 会怎样」写下来的，夹具本身不是合法 Java 的话，断言对了也不说明扫描器对。
    符号链接按它指向的文件算（内容来自那边：类名和链接名对不上、同一个文件从两条路径读到，都是链接造成的，不是夹具的错）。
    有读不出来的文件的用例不参与（悬空 / 成环的链接：引用它的那个文件也编译不过）；文件名不是合法标识符的文件不参与
    （非 UTF-8 文件名那几个用例，类名和文件名对不上）。没有 javac 时返回 []。"""
    if shutil.which("javac") is None:
        return []
    groups: dict[str, dict[str, str]] = {}
    for case in corpus():
        repo = build(case, work, with_git=False)
        group: dict[str, str] = {}
        for path in sorted(repo.rglob("*.java")):
            try:
                text = path.read_bytes().decode("utf-8")
            except OSError:                       # 悬空 / 成环的链接
                group = {}
                break
            if not _IDENT_STEM_RE.match(path.stem):
                continue
            try:
                key = path.resolve().relative_to(repo).as_posix()
            except ValueError:
                key = "outside/" + path.resolve().name
            group[key] = text
        if group:
            groups[case.name] = group
        base = {rel: text for rel, text in (case.base or {}).items() if rel.endswith(".java") and _IDENT_STEM_RE.match(Path(rel).stem)}
        if base:
            groups[f"{case.name}（基准）"] = base
    errors = javac_errors(list(groups.values()))
    return [[name, line] for idx, name in enumerate(groups) for line in errors.get(idx, [])]


# ---- 随机对拍：局部变量再赋值的污点（log_scan）-------------------------------------------------------

def fuzz_taint(count: int, seed: int = FUZZ_SEED) -> list[tuple[str, set[str]]]:
    """按语法生成一个方法体：先声明三个干净的局部变量，一串普通再赋值，最后逐个打印 → (源码, 应当报 LOG_SENSITIVE_VAR 的变量名)。
    真值由构造给出：每个表达式生成的时候就知道自己带不带敏感数据（password 是敏感名，别的变量看它此刻的状态，MaskUtil.mask 整个是脱敏的）。
    中间夹着不该被当成再赋值的写法（条件里的赋值、for 初始化、lambda 体），也有块里的赋值——变脏管到声明的作用域结束，变干净只管到块内。
    外层随机套四种壳：普通类、类头 470 多个字符的泛型类、构造实参带 lambda 的匿名类、菱形匿名类。字段 msg 在别的方法里被赋值，不跟踪。"""
    rng = random.Random(seed)
    helpers = "    String foo(String s) {\n        return s;\n    }\n\n    String wrap(String a, String b) {\n        return a;\n    }\n\n"
    type_params = ", ".join(f"T{i} extends Comparable<T{i}> & java.io.Serializable" for i in range(8))
    out = []
    for _ in range(count):
        state = {"s0": False, "s1": False, "s2": False}

        def expr(depth: int) -> tuple[str, bool]:
            if depth == 0 or rng.random() < 0.35:
                if rng.random() < 0.4:
                    return "password", True
                if rng.random() < 0.5:
                    name = rng.choice(sorted(state))
                    return name, state[name]
                return rand_str(rng), False
            kind = rng.choice(["call", "wrap", "concat", "paren", "mask", "valueof"])
            a, tainted_a = expr(depth - 1)
            if kind == "mask":
                return f"MaskUtil.mask({a})", False
            if kind == "concat":
                b, tainted_b = expr(depth - 1)
                return f"{a} + {b}", tainted_a or tainted_b
            if kind == "wrap":
                b, tainted_b = expr(depth - 1)
                return f"wrap({a}, {b})", tainted_a or tainted_b
            if kind == "paren":
                return f"({a})", tainted_a
            if kind == "valueof":
                return f"String.valueOf({a})", tainted_a
            return f"foo({a})", tainted_a

        lines = [f'        String {name} = "x";' for name in sorted(state)]
        for n in range(rng.randint(1, 8)):
            name = rng.choice(sorted(state))
            text, tainted = expr(rng.randint(0, 4))
            roll = rng.random()
            if roll < 0.15:
                lines.append(f"        if (({name} = {text}) != null) {{\n            int z = 1;\n        }}")
            elif roll < 0.25:
                lines.append(f"        if (System.nanoTime() > 0L) {{\n            {name} = {text};\n        }}")
                state[name] = state[name] or tainted
            elif roll < 0.3:
                lines.append("        for (int i = 0, j = 0; i < 1; i++) {\n            int z = 1;\n        }")
            elif roll < 0.35:
                lines.append(f"        Runnable r{n} = () -> {{\n            int q = 1;\n        }};")
            else:
                lines.append(f"        {name} = {text};")
                state[name] = tainted
        # 两个方法都是 private 的：菱形匿名类不能声明新的非 private 方法（JLS 9.5.1），别的壳里 private 也合法
        body = (
            ["    private String msg;", "", "    private void a(String password) {", '        msg = "pwd=" + password;', "    }", "",
             "    private void f(String password) {", *lines, *(f'        log.info("{name}={{}}", {name});' for name in (*sorted(state), "msg")), "    }"])
        shell = rng.randrange(4)
        if shell == 0:
            source = "package p;\n\npublic class Svc {\n" + helpers + "\n".join(body) + "\n}\n"
        elif shell == 1:
            source = "package p;\n\npublic class Svc<" + type_params + "> {\n" + helpers + "\n".join(body) + "\n}\n"
        else:
            head = "        Object r = new Thread(() -> {\n            int z = 1;\n        }) {" if shell == 2 else "        Object r = new java.util.concurrent.Callable<>() {"
            tail = "" if shell == 2 else "            @Override\n            public Object call() {\n                return null;\n            }\n"
            source = "package p;\n\npublic class Svc {\n" + helpers + head + "\n" + "\n".join("    " + line for line in body) + "\n" + tail + "    };\n}\n"
        out.append((source, {f"{name}<-password" for name, tainted in state.items() if tainted}))
    return out


def fuzz_taint_errors(count: int = 300) -> list[str]:
    """再赋值随机对拍生成的源码必须是合法 Java：类名改成互不重复的，一次 javac。→ javac 的报错行。"""
    renamed = {f"p/T{i}.java": src.replace("public class Svc", f"public class T{i}") for i, (src, _) in enumerate(fuzz_taint(count))}
    return javac_errors([renamed]).get(0, [])


# ---- 跑一个用例 ---------------------------------------------------------------------------

def put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", *args], check=True, capture_output=True)


def link(path: Path, target: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        path.unlink()                           # 基准提交里是真实文件、工作区里换成符号链接
    os.symlink(target, path)


def build(case: Case, root: Path, *, with_git: bool = True) -> Path:
    """按夹具摆目录：基准提交里的文件 →（建 git 仓库并提交）→ 工作区里的文件和符号链接。
    with_git=False 只摆文件不建仓库：校验夹具是不是合法 Java 用不着 git。"""
    repo = root / (case.repo_dir or case.name)
    shutil.rmtree(repo, ignore_errors=True)
    outside = Path(f"{repo}-outside")          # 仓库旁边的目录：里面的文件对仓库来说是「仓库外」
    shutil.rmtree(outside, ignore_errors=True)
    for rel, text in case.outside.items():
        put(outside / rel, text)
    to_out = os.path.relpath(outside, repo)    # 链接目标写成相对于链接所在目录的路径，所以由夹具自己写 `../`，这里只给出仓库根到仓库外的相对路径
    for rel, text in ({"README.md": "x\n"} if case.base is None else case.base).items():
        put(repo / rel, text)
    for rel, target in case.base_links:
        link(repo / rel, target.replace("{out}", to_out))
    if with_git:
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "base")
    for rel, text in case.files.items():
        put(repo / rel, text)
    for rel, target in case.links:
        link(repo / rel, target.replace("{out}", to_out))
    return repo


def norm_failures(items) -> list:
    return sorted([x if isinstance(x, list) else list(x) for x in items])


_PATH_IN_TEXT_RE = re.compile(r"(?<![\w.$])/(?:[\w.-]+/)*[\w.-]+")      # 机器上的绝对路径（临时目录、JDK 的位置）：原因文字里带着它，两棵树上就比不出东西


def _rows(items, ascii_only: bool = False) -> list[str]:
    """每条发现 / 失败的全部字段，按 JSON 串排好序（字典之间比不了大小）。原因文字里的绝对路径换成占位符。
    ascii_only：非 ASCII 字符写成转义——路径字节解不开时文件名里带着代理字符，原样写出来存不了盘。"""
    rows = []
    for item in items:
        d = asdict(item) if hasattr(item, "__dataclass_fields__") else dict(item)
        if d.get("reason"):
            d["reason"] = _PATH_IN_TEXT_RE.sub("<path>", d["reason"])
        rows.append(json.dumps(d, sort_keys=True, ensure_ascii=ascii_only, default=str))
    return sorted(rows)


def scan_inproc(tree: Path, case: Case, repo: Path) -> dict:
    sys.path.insert(0, str(tree / "scripts"))
    import slr.engine as engine  # noqa: PLC0415

    report = engine.run_scan(repo, skip_comments=case.skip_comments, full_scan=case.full_scan)
    out = {
        "findings": _rows(report.findings),                                           # 每条发现的全部字段
        "failures": _rows(report.failures),                                           # 每条失败的 step / file / reason
        "gate": report.meta.gate_status,
        "pojo_summaries": sorted(json.dumps(x, sort_keys=True, ensure_ascii=False, default=str) for x in report.pojo_summaries),      # 报告的 POJO 概览
        "meta": [report.meta.scanned_java_files, report.meta.scanned_pojo_files],     # 只掉文件、不掉发现的回归要看得见
    }
    if case.merges:
        from slr.llm_bridge import merge_llm_results  # noqa: PLC0415

        for payload in case.merges:
            if "@legacy" in payload:            # 升级前的产物：发现按原始拼法存、id 也按原始拼法算
                from slr.models import Finding, make_finding_id  # noqa: PLC0415

                raw = payload["@legacy"]
                fid = make_finding_id("LLM_SEMANTIC", raw, 7, "New.card")
                report.findings.append(Finding(fid, "LLM_SEMANTIC", "field", "P2", "C2", "", "medium", raw, 7, 7, "New.card", "r", "f", source="llm"))
                continue
            real = json.loads(json.dumps(payload).replace("{repo}", json.dumps(str(repo))[1:-1]))
            real["verdicts"] = [dict(v, id=report.findings[0].id if v["id"] == "@L01" else llm_ids(report)[int(v["id"][1:])]) for v in real.get("verdicts", [])]
            report, _, _ = merge_llm_results(report, real, repo_path=None if case.merge_without_repo else repo)
        out["after_merge"] = _rows(report.findings)
        out["gate"] = report.meta.gate_status
    return out


def llm_ids(report) -> list[str]:
    return [f.id for f in report.findings if f.source == "llm"]


def run_cli(tree: Path, case: Case, repo: Path, root: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANG", "LC_", "PYTHON"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"        # 被扫描的代码树多半是只读的对照副本，别往里写 __pycache__
    if case.locale:
        env["LANG"] = env["LC_ALL"] = case.locale
    out = root / (case.name + ".out")
    shutil.rmtree(out, ignore_errors=True)
    args = [sys.executable, str(tree / "scripts/slr.py"), "scan", "--repo", str(repo), "-o", str(out)] + (["--full-scan"] if case.full_scan else [])
    proc = subprocess.run(args, capture_output=True, text=True, errors="replace", env=env)
    if not (out / "findings.json").exists() and proc.returncode != 0:       # 子进程崩了（回溯在 stderr 里）：记下来，不然两棵树各崩各的也看着「一致」
        lines = [line for line in (proc.stderr.strip() + "\n" + proc.stdout.strip()).splitlines() if line.strip()]
        return {"crashed": f"命令行子进程退 {proc.returncode}、没有产出 findings.json： {_PATH_IN_TEXT_RE.sub('<path>', lines[-1] if lines else '')[:160]}"}
    data = json.loads((out / "findings.json").read_text(encoding="utf-8")) if (out / "findings.json").exists() else {}
    return {
        "exit": proc.returncode,
        "findings": _rows(data.get("findings", []), ascii_only=True),                  # 报告里的每条发现，字段全比
        "failures": _rows(data.get("failures", []), ascii_only=True),                  # 每条失败：step / file / reason 都比
        "pojo_summaries": sorted(json.dumps(x, sort_keys=True, ensure_ascii=False, default=str) for x in data.get("pojo_summaries", [])),
        "meta": [data.get("meta", {}).get("scanned_java_files"), data.get("meta", {}).get("scanned_pojo_files")],
        # 扫描没出报告时的兜底：每条「错误: [步骤] 文件: 原因」整行都比（原因里带着临时目录的换成占位符）
        "stderr": sorted(set((step, _PATH_IN_TEXT_RE.sub("<path>", rest)) for step, rest in re.findall(r"^(?:错误|警告): \[([^\]]+)\] (.*)$", proc.stderr, re.M))),
        "stdout_gate": (re.search(r"^\[(\w+)\]", proc.stdout, re.M) or [None, None])[1],
    }


def run_fuzz(tree: Path) -> dict:
    sys.path.insert(0, str(tree / "scripts"))
    from slr.java_parser import parse_java_source  # noqa: PLC0415

    sources = fuzz_sources(1500)
    taint_sources = fuzz_taint(800)
    declarators = fuzz_declarators()
    if len(sources) != 1500 or len(taint_sources) != 800 or not declarators:
        # 生成器退化成空的话，「 mismatched = 0」是空转出来的全绿
        raise RuntimeError(f"随机对拍的生成器退化了：尾注释 {len(sources)} / 1500 份，再赋值 {len(taint_sources)} / 800 份，声明符 {len(declarators)} 组")
    bad: list[list] = []
    split_bad = 0
    for i, (src, expected, split) in enumerate(sources):
        fields = [f for c in parse_java_source(src) for f in c.fields if f.name == "remark"]
        got = fields[0].comment if fields else "<字段丢了>"
        # 解析器取的是「上方紧邻的注释块 + 同行行尾注释」，这里只关心行尾那段有没有取到：上方的块里不会出现「证件号」四个字
        if ("证件号" in got) != bool(expected):
            if split:
                split_bad += 1
            else:
                bad.append([i, expected, got])
    decl_bad = []
    for decl, names in declarators:
        got = sorted(f.name for f in parse_java_source("public class X {\n    " + decl + "\n}")[0].fields)
        if got != sorted(names):
            decl_bad.append([decl, names, got])
    from slr.dictionary import load_catalog  # noqa: PLC0415
    from slr.scanners.log_scan import load_log_config, scan_logs  # noqa: PLC0415

    catalog = load_catalog()
    cfg = load_log_config()
    taint_bad = [
        [i, sorted(expected), sorted(got)] for i, (src, expected) in enumerate(taint_sources)
        if (got := {f.symbol for f in scan_logs("F.java", src, catalog, cfg, {}) if f.rule_id == "LOG_SENSITIVE_VAR"}) != expected
    ]
    return {
        "trailing_comment": {"checked": len(sources), "mismatched": len(bad), "examples": bad[:8], "known_gap_split_declaration": split_bad},
        "declarators": decl_bad,
        "reassignment": {"checked": len(taint_sources), "mismatched": len(taint_bad), "examples": taint_bad[:6]},
    }


def emit(tree: Path, work: Path, only) -> dict:
    results: dict[str, object] = {}
    for case in corpus():
        if only and only not in case.name:
            continue
        if case.locale:
            available = shutil.which("java") is not None and shutil.which("locale") is not None and case.locale.lower().replace("c.utf-8", "c.utf8") in subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.lower()
            if not available:
                results[case.name] = {"skipped": f"缺 java 或区域设置 {case.locale}"}
                continue
        try:
            repo = build(case, work)
            results[case.name] = run_cli(tree, case, repo, work) if case.locale else scan_inproc(tree, case, repo)
        except Exception as exc:  # noqa: BLE001 —— 夹具建不起来、或者某棵树在这个夹具上崩了，也是一种结果，记下来继续跑
            results[case.name] = {"crashed": f"{type(exc).__name__}: {str(exc)[:160]}"}
    if not only or only.startswith("fuzz"):
        results["fuzz"] = run_fuzz(tree)
    return results


def show_diff(a: dict, b: dict) -> int:
    changed = 0
    for name in sorted(set(a) | set(b)):
        ra, rb = a.get(name), b.get(name)
        if ra == rb:
            continue
        changed += 1
        print(f"\n## {name}")
        if name == "fuzz":
            print("   A:", json.dumps(ra, ensure_ascii=False)[:900])
            print("   B:", json.dumps(rb, ensure_ascii=False)[:900])
            continue
        keys = sorted(set(ra or {}) | set(rb or {}))
        for key in keys:
            va, vb = (ra or {}).get(key), (rb or {}).get(key)
            if va == vb:
                continue
            if isinstance(va, list) and isinstance(vb, list):
                # 带上重复次数：同一棵树把同一条失败记了两次，集合差会把它抵消掉
                rows_a, rows_b = Counter(map(json.dumps, va)), Counter(map(json.dumps, vb))
                for row in sorted((rows_a - rows_b).elements()):
                    print(f"   {key}  只在 A: {row}")
                for row in sorted((rows_b - rows_a).elements()):
                    print(f"   {key}  只在 B: {row}")
            else:
                print(f"   {key}: A={va!r}  B={vb!r}")
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("emit", "diff", "check"):
        p = sub.add_parser(name)
        p.add_argument("--work", default="/tmp/slr_diff_corpus")
        if name != "check":
            p.add_argument("--only", default="", help="只跑名字含这个子串的用例")
        if name == "diff":
            p.add_argument("--allow-skip", action="store_true", help="有夹具在两棵树上都没跑（缺 java / 区域设置）时照常以 0 退出")
        if name == "emit":
            p.add_argument("--tree", required=True)
        elif name == "diff":
            p.add_argument("--a", required=True, help="回修前的技能目录（或已提交版本）")
            p.add_argument("--b", required=True, help="工作区技能目录")
    args = parser.parse_args()
    work = Path(args.work).resolve()
    try:
        work.mkdir(parents=True, exist_ok=True)
    except OSError as exc:                   # 工作目录建不出来 / 不可写：裸 traceback 看着像夹具的问题
        print(f"工作目录用不了（{work}）: {exc}")
        return 2
    if args.cmd in ("check", "diff") and shutil.which("git") is None:
        print("没找到 git：每个夹具都要建一个基准提交，git 起不来时两棵树在每个夹具上都「崩」，比不出任何东西")
        return 2
    only = getattr(args, "only", "")          # check 没有这个参数
    if only and not only.startswith("fuzz") and not any(only in case.name for case in corpus()):      # fuzz 是随机对拍的选择器，不是夹具名
        print(f"没有名字含「{only}」的用例：什么都没跑、什么都没比")      # 以前是「0 / 0」退 0，看着像全绿
        return 2
    if args.cmd in ("check", "diff"):
        # 真值得站在「夹具是合法 Java」上：先查这个，不对就不比（否则两边错得一样，看不出问题）
        try:
            bad = invalid_fixtures(work)
        except RuntimeError as exc:           # 桩源码自己编译不过：报出来就停，别把错安到夹具头上
            print(exc)
            return 2
        except (OSError, subprocess.SubprocessError) as exc:   # git / 文件系统的问题，不是夹具的问题
            print(f"夹具建不起来（不是夹具的错）: {type(exc).__name__}: {str(exc)[:200]}")
            return 2
        if bad:
            print(f"手写夹具不是合法 Java 的 {len(bad)} 个（先修夹具再比）：")
            for name, error in bad:
                print(f"  {name}: {error}")
            return 2
        if args.cmd == "check":
            print("手写夹具都是合法 Java")
            return 0
    if args.cmd == "emit":
        print(json.dumps(emit(Path(args.tree).resolve(), work, args.only), ensure_ascii=False, indent=1))
        return 0
    outs = []
    for tree in (args.a, args.b):
        proc = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "emit", "--tree", str(tree), "--work", str(work), "--only", args.only], capture_output=True, text=True, errors="replace")
        if proc.returncode != 0:
            print(f"emit 失败 ({tree}):\n{proc.stderr[-1500:]}")
            return 2
        outs.append(json.loads(proc.stdout))
    print(f"A = {args.a}\nB = {args.b}")
    total = len(set(outs[0]) | set(outs[1]))
    print(f"用例 {total} 个，结果不同的：")
    changed = show_diff(outs[0], outs[1])
    # 两棵树抛同样异常 / 同样跳过的夹具结果相同，算不进差异：它们什么都没验证，得单独点名
    unrun = {
        key: sorted(name for name, ra in outs[0].items() if isinstance(ra, dict) and set(ra) == {key} and outs[1].get(name) == ra)
        for key in ("crashed", "skipped")
    }
    print(f"\n合计：{changed} / {total} 个用例结果不同；两棵树都崩的 {len(unrun['crashed'])} 个，都没跑的 {len(unrun['skipped'])} 个")
    for key, label in (("crashed", "两棵树都崩（这个形态没被验证）"), ("skipped", "两棵树都没跑")):
        if unrun[key]:
            print(f"  {label}: {' '.join(unrun[key])}")
    if unrun["crashed"] or (unrun["skipped"] and not args.allow_skip):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
