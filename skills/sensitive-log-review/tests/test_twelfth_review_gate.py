"""第十二轮 max 审查里门禁工具自己的回归测试（#5 #13 #17 #18），外加把语料夹具的结果钉进 pytest。

#5：语料夹具以前只有差分比对——夹具烂掉（助手函数改错、手滑写错类型名）之后两棵树同错，门禁零信号；第十轮那批之外的夹具
    都没有钉期望。这里把语料里的每个用例都钉住（p 开头的要跑真 Checkstyle，带区域设置的那几个走命令行子进程）。
    第十三轮 #10：钉住的行带上 severity / data_level / confidence（合并后的再加裁定和来源），命令行子进程那条路的失败也比；数据段由
    tests/gen_corpus_pins.py 按工作区的 emit 输出生成。
#13：比对载荷补齐——发现的全部字段、失败的原因、文件数、命令行子进程那条路的 POJO 概览。
#17：夹具建不起来（缺 git、工作目录不可用）时不再是一句「emit 失败」或者裸 traceback。
#18：两棵树都没跑时不再退 0。"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.engine as engine
from test_tenth_review import NEED_JAVA

REPO = Path(__file__).resolve().parents[1]


def _corpus():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import diff_corpus

    return diff_corpus


# ---- #5：语料夹具的结果 -------------------------------------------------------------------------------------------
# 门禁比对的是两棵树的差：夹具烂掉（助手函数改错、手滑写错类型名）之后两棵树同错，门禁零信号。所以每个夹具「应该是什么」要在这里钉住：
# [规则, 文件, 行, severity, data_level, confidence]，合并后的再加裁定和来源。
# 分组只说明期望是哪一轮核过、怎么来的。第十二轮（ROUND12）、第十一轮（ROUND11）、第十三轮（ROUND13）和第十四轮（ROUND14）的期望是逐条按语义推的；
# 第十轮那批（ROUND10）在 test_tenth_review 的 _NEW_CASES 里另有一份按语义推的期望，这里是带全字段的现行结果；
# 更早的（第八、九轮，EARLIER）当时没钉，这里钉的是第十二轮核过的工作区结果——那批的意图写在 diff_corpus.py 各自的注释里，没有逐条重新推导过。
# 数据段由 tests/gen_corpus_pins.py 按工作区的 emit 输出生成，上面的说明和下面的测试不归它管。


_EARLIER_CASES = [
    ("a01", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a02", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a03", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a04", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a05", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P2", "C1", "low"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a06", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P2", "C1", "low"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a07", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P2", "C1", "low"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a08", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P2", "C1", "low"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a09", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P2", "C1", "low"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a10", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("a11", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c01_plain", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c02_javadoc_only", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c03_slash_in_literal", {"gate": "WARN", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P2", "NONE", "medium"]], "failures": []}),
    ("c04_open_string_semicolon_next_line", {"gate": "WARN", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P2", "NONE", "medium"]], "failures": []}),
    ("c05_block_comment_quote", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c06_text_block_quote_on_closing_line", {"gate": "WARN", "findings": [["FIELD_UNQUALIFIED", "src/main/java/dto/CardDTO.java", 5, "P2", "NONE", "low"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P2", "NONE", "medium"]], "failures": []}),
    ("c07_char_literals", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c08_escaped_quote", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c09_slash_star_in_string", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c10_slash_slash_in_char", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c11_multiline_block_apostrophe", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c12_multiline_block_plain", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c13_multiline_block_quote", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c14_multiline_block_then_same_line_block", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c15_block_open_on_field_line", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 7, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c16_block_closed_then_comment", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c17_comment_right_after_quote", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c18_division_then_comment", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c19_triple_slash", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c20_string_apostrophe_before_comment", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c21_javadoc_apostrophe_above", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c22_escaped_backslash_quote", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c23_adjacent_literals", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c24_generic_field", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c25_comment_with_url", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c26_slash_in_multiline_block", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 8, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c27_escaped_char_quote", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c28_text_block_field_then_comment", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 8, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c29_annotation_string_then_comment", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c30_multi_declarator_comment", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C3", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c31_glued_close_then_comment", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c32_glued_double_star", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c33_glued_empty_block", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c34_glued_block_apostrophe", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c35_glued_no_space_before_block", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c36_glued_cross_line_close_code_block", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c37_glued_javadoc_close", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c38_glued_then_second_slash_pair", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c39_guard_sensitive_only_in_block", {"gate": "WARN", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P2", "NONE", "medium"]], "failures": []}),
    ("c40_cross_line_close_glued_comment_above_field", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 7, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c41_block_close_then_remark_above", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c42_cross_line_block_close_then_remark_above", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 7, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c43_same_line_glued_above", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 6, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c44_javadoc_close_with_remark_above", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 8, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("c45_guard_blank_line_after_remark", {"gate": "WARN", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P2", "NONE", "medium"]], "failures": []}),
    ("c46_guard_code_line_above", {"gate": "BLOCKED", "findings": [["FIELD_COMMENT_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "medium"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("h01_blank_line_above_class", {"gate": "PASS", "findings": [], "failures": []}),
    ("h02_javadoc_above_class", {"gate": "BLOCKED", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("h03_line_comment_above_class", {"gate": "BLOCKED", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("h04_multiline_javadoc_above_class", {"gate": "BLOCKED", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 8, "P1", "C2", "high"]], "failures": []}),
    ("h05_field_line_changed", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("h06_comment_blank_class", {"gate": "PASS", "findings": [], "failures": []}),
    ("h07_other_class_glued_above", {"gate": "PASS", "findings": [], "failures": []}),
    ("h08_javadoc_between_annotation_and_class", {"gate": "BLOCKED", "findings": [["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("h09_blank_line_above_record", {"gate": "PASS", "findings": [], "failures": []}),
    ("h10_javadoc_above_record", {"gate": "BLOCKED", "findings": [["TOSTRING_MISSING", "src/main/java/dto/R.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("h11_line_comment_above_record", {"gate": "BLOCKED", "findings": [["TOSTRING_MISSING", "src/main/java/dto/R.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("l01_sensitive_var", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": []}),
    ("l02_masked_call", {"gate": "PASS", "findings": [], "failures": []}),
    ("l03_whole_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("l04_json_serialize", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 5, "P1", "C2", "high"], ["LOG_JSON_SERIALIZE", "src/main/java/p/Svc.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("l05_taint_via_local", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 6, "P0", "C3", "high"]], "failures": []}),
    ("l06_safe_wrapper", {"gate": "PASS", "findings": [], "failures": []}),
    ("l07_tostring_missing", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("l08_reassign_masks_clears_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l09_reassign_adds_sensitive_data", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l10_reassign_keeps_tainted_data", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l11_reassign_declared_json", {"gate": "BLOCKED", "findings": [["LOG_JSON_SERIALIZE", "src/main/java/p/Svc.java", 7, "P1", "C2", "high"]], "failures": []}),
    ("l12_assignment_inside_while_condition", {"gate": "PASS", "findings": [], "failures": []}),
    ("l13_reassign_in_one_method_only", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l14_template_fullwidth_comma", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_TEMPLATE", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("l15_template_halfwidth_comma", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_TEMPLATE", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("l16_template_fullwidth_semicolon", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_TEMPLATE", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("l17_guard_keyword_as_own_argument", {"gate": "PASS", "findings": [], "failures": []}),
    ("m01_rereport_p0_without_level", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P0", "C1", "medium", "confirmed", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m02_rereport_p0_with_level", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P0", "C3", "medium", "confirmed", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m03_same_payload_milder_then_severe", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P0", "C3", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m04_same_payload_severe_then_milder", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P0", "C3", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m05_verdict_reason_kept", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "confirmed", "rule"]]}),
    ("m06_false_positive_then_rereport", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C1", "medium", "false_positive", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m07_waived_then_rereport", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C1", "medium", "waived", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m08_path_spellings", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C1", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m09_absolute_inside_repo", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C1", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m10_outside_paths", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "/etc/New.java", 7, "P2", "C1", "medium", "open", "llm"], ["LLM_SEMANTIC", "C:/work/New.java", 7, "P2", "C1", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m11_same_payload_twice", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P1", "C1", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m12_rereport_milder", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P0", "C3", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m13_old_artefact_raw_spelling", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C2", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m14_old_artefact_already_duplicated", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C2", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m15_legacy_found_by_location_upgraded", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P0", "C3", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m16_llm_verdict_replayed_without_reason", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C1", "medium", "confirmed", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m17_re_report_symbol_case_differs", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P0", "C1", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("m18_merge_without_repo_path", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": [], "after_merge": [["LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "P2", "C1", "medium", "open", "llm"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high", "open", "rule"]]}),
    ("p01_non_utf8_file_name", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO%ff.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/CardDTO%ff.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO%ff.java", 4, "P1", "C2", "high"]], "failures": [], "exit": 1}),
    ("p02_non_utf8_directory", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/%d6%d0/CardDTO.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/%d6%d0/CardDTO.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/%d6%d0/CardDTO.java", 4, "P1", "C2", "high"]], "failures": [], "exit": 1}),
    ("p03_utf8_dir_utf8_locale", {"gate": "WARN", "findings": [["POJO_MISSING_COMMENT", "src/main/java/用户模块/CnUserDO.java", 4, "P2", "NONE", "high"]], "failures": [], "exit": 0}),
    ("p04_utf8_dir_ascii_jvm", {"gate": "WARN", "findings": [["POJO_MISSING_COMMENT", "src/main/java/用户模块/CnUserDO.java", 4, "P2", "NONE", "high"]], "failures": [], "exit": 0}),
    ("p05_mixed_dirs_ascii_jvm", {"gate": "WARN", "findings": [["POJO_MISSING_COMMENT", "src/main/java/dto/UserDO.java", 4, "P2", "NONE", "high"], ["POJO_MISSING_COMMENT", "src/main/java/用户模块/CnUserDO.java", 4, "P2", "NONE", "high"]], "failures": [], "exit": 0}),
    ("p06_non_utf8_repo_root", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/CardDTO.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": [], "exit": 1}),
    ("p07_non_utf8_repo_root_gbk_locale", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/CardDTO.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": [], "exit": 1}),
    ("p08_utf8_dir_gbk_locale", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/订单/CardDTO.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/订单/CardDTO.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/订单/CardDTO.java", 4, "P1", "C2", "high"]], "failures": [], "exit": 1}),
    ("p09_percent_in_dir", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/CardDTO.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": [], "exit": 1}),
    ("p10_symlink_loop_file", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 5, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 4, "P1", "C2", "high"]], "failures": [["file_missing", "src/main/java/dto/Loop.java"]]}),
    ("p11_tracked_file_replaced_by_dangling_symlink", {"gate": "PASS", "findings": [], "failures": [["file_missing", "src/main/java/dto/X.java"]]}),
    ("p12_full_scan_covers_unchanged_files", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 5, "P0", "C3", "high"]], "failures": []}),
    ("r01_record_annotated_generic", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/R.java", 5, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/R.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t01_import_sensitive_own_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t02_import_clean_own_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"]], "failures": []}),
    ("t03_own_sensitive_no_import", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("t04_wildcard_sensitive_own_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t05_nested_sensitive_import_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 7, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 11, "P1", "C2", "medium"]], "failures": []}),
    ("t06_nested_clean_import_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 6, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t07_nested_in_other_file_import_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/OtherDTO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t07b_nested_in_other_file_import_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/OtherDTO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"]], "failures": []}),
    ("t08_qualified_names_import_clean_own_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t09_qualified_names_import_sensitive_own_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t10_var_new_qualified", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t11_cast_qualified", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t12_holder_fields_qualified", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t13_wildcard_clean_own_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t14_wildcard_only_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t15_wildcard_only_clean", {"gate": "WARN", "findings": [["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"]], "failures": []}),
    ("t16_local_class_other_method_import_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 8, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 13, "P1", "C2", "medium"]], "failures": []}),
    ("t17_local_class_same_method_local_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 9, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 12, "P1", "C2", "medium"]], "failures": []}),
    ("t18_member_of_nested_sibling_uses_import", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 8, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 15, "P1", "C2", "medium"]], "failures": []}),
    ("t19_member_of_second_toplevel_import_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 14, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t20_service_nested_clean_import_clean_other_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/r/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t21_field_type_shadowed_only_in_method", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/HolderDTO.java", 8, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t22_toplevel_first_local_later_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 4, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t23_toplevel_first_local_later_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 16, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 11, "P1", "C2", "medium"]], "failures": []}),
    ("t24_member_interface_not_in_own_header", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t25_nested_class_header_sees_outer_members", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 11, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t26_service_nested_clean_single_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t27_import_outside_two_indexed", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/r/dto/UserDO.java", 4, "P2", "C1", "low"]], "failures": []}),
    ("t28_import_outside_same_package_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t29_field_typed_outside_qualified_name", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t30_import_nested_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/Outer.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t31_field_typed_nested_of_same_package", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/Outer.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t32_qualified_type_from_outside_package", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/com/a/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t33_qualified_type_of_indexed_package", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/com/a/dto/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t34_nested_pojo_qualified_by_outer_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/SvcDTO.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/dto/SvcDTO.java", 11, "P1", "C2", "medium"]], "failures": []}),
]

_ROUND10_CASES = [
    ("l18_field_reassigned_in_class_with_long_header", {"gate": "PASS", "findings": [], "failures": []}),
    ("l19_field_reassigned_in_anonymous_class_with_lambda_in_ctor_args", {"gate": "PASS", "findings": [], "failures": []}),
    ("l20_field_reassigned_in_diamond_anonymous_class", {"gate": "PASS", "findings": [], "failures": []}),
    ("l21_field_reassigned_in_anonymous_nested_in_ctor_args", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("l22_guard_local_reassigned_inside_anonymous_class", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l23_reassignment_rhs_three_paren_levels", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 19, "P0", "C3", "high"]], "failures": []}),
    ("l24_reassignment_rhs_four_paren_levels", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 19, "P0", "C3", "high"]], "failures": []}),
    ("l25_guard_deep_rhs_masked_outermost", {"gate": "PASS", "findings": [], "failures": []}),
    ("l26_reassignment_rhs_lambda_in_arguments", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 13, "P0", "C3", "high"]], "failures": []}),
    ("l27_field_reassigned_in_enum_constant_body", {"gate": "PASS", "findings": [], "failures": []}),
    ("l28_guard_local_in_enum_constant_body_method", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Op.java", 8, "P0", "C3", "high"]], "failures": []}),
    ("l29_guard_local_in_lambda_in_enum_constant_args", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Op.java", 8, "P0", "C3", "high"]], "failures": []}),
    ("p13_symlink_to_unchanged_sibling", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/Victim.java", 4, "P1", "C2", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Victim.java", 4, "P2", "NONE", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Victim.java", 5, "P2", "NONE", "high"]], "failures": []}),
    ("p14_symlink_to_file_outside_repo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/Victim.java", 4, "P1", "C2", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Victim.java", 4, "P2", "NONE", "high"]], "failures": []}),
    ("p15_pojo_path_symlink_into_non_pojo_dir", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/Victim.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Victim.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/Victim.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("p16_full_scan_pojo_path_symlink_into_non_pojo_dir", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/Victim.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Victim.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/Victim.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("p17_symlink_to_changed_pojo_file", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/Real.java", 5, "P0", "C3", "high"], ["FIELD_SENSITIVE", "src/main/java/dto/Victim.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Real.java", 5, "P2", "NONE", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Victim.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/Real.java", 4, "P1", "C2", "high"], ["TOSTRING_MISSING", "src/main/java/dto/Victim.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("p18_non_pojo_path_symlink_to_pojo_file", {"gate": "PASS", "findings": [], "failures": []}),
    ("t35_outer_qualified_type_with_outside_import", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t36_fully_qualified_nested_type", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t37_field_typed_outer_qualified_with_outside_import", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t38_nested_of_nested_outer_qualified", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t39_guard_clean_nested_of_sensitive_outer", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 9, "P2", "C1", "low"], ["TOSTRING_MISSING", "src/main/java/b/dto/HolderDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("t40_guard_list_of_clean_nested_of_sensitive_outer", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/b/dto/HolderDTO.java", 9, "P2", "C1", "low"], ["TOSTRING_MISSING", "src/main/java/b/dto/HolderDTO.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("t41_implements_qualified_outside_interface", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t42_guard_implements_qualified_indexed_interface", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t43_nested_imported_mid_chain", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t44_nested_interface_qualified_by_outer_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 9, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
]

_ROUND11_CASES = [
    ("c47_header_annotation_with_brace_args", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 10, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 9, "P1", "C2", "high"]], "failures": []}),
    ("c48_type_param_annotation_with_brace_args", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/CardDTO.java", 10, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/CardDTO.java", 9, "P1", "C2", "high"]], "failures": []}),
    ("c49_guard_record_component_annotation_with_brace_args", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/R.java", 8, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/R.java", 8, "P1", "C2", "high"]], "failures": []}),
    ("l30_anonymous_space_before_ctor_paren", {"gate": "PASS", "findings": [], "failures": []}),
    ("l31_anonymous_newline_before_ctor_paren", {"gate": "PASS", "findings": [], "failures": []}),
    ("l32_anonymous_space_before_generic", {"gate": "PASS", "findings": [], "failures": []}),
    ("l33_guard_local_in_anonymous_with_space", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 8, "P0", "C3", "high"]], "failures": []}),
    ("l34_header_annotation_with_brace_args", {"gate": "PASS", "findings": [], "failures": []}),
    ("l35_type_param_annotation_with_brace_args", {"gate": "PASS", "findings": [], "failures": []}),
    ("l36_multi_declarator_second_is_tainted", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l37_guard_multi_declarator_first_is_tainted", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 6, "P0", "C3", "high"]], "failures": []}),
    ("p19_full_scan_link_and_target_in_same_repo", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/dto/Victim.java", 5, "P0", "C3", "high"]], "failures": []}),
    ("p20_full_scan_non_pojo_link_to_pojo_file", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/Real.java", 5, "P0", "C3", "high"], ["POJO_MISSING_COMMENT", "src/main/java/dto/Real.java", 5, "P2", "NONE", "high"], ["TOSTRING_MISSING", "src/main/java/dto/Real.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("t45_same_named_outer_import_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/b/dto/OtherDTO.java", 5, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t46_guard_same_named_outer_import_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/b/dto/OtherDTO.java", 5, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/z/dto/OtherDTO.java", 6, "P1", "C2", "high"]], "failures": []}),
    ("t47_guard_outer_class_named_like_a_package", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Holder.java", 7, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"]], "failures": []}),
    ("t48_field_same_named_outer_import_sensitive", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/b/dto/OtherDTO.java", 5, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t49_guard_field_same_named_outer_import_clean", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/b/dto/OtherDTO.java", 5, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/z/dto/OtherDTO.java", 6, "P1", "C2", "high"]], "failures": []}),
    ("t50_var_cast_outer_qualified", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("t51_var_cast_fully_qualified_nested", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 6, "P1", "C2", "medium"]], "failures": []}),
    ("t52_three_level_chain_import_simple_name", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
]

_ROUND12_CASES = [
    ("l38_try_with_resources_last_resource", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l39_try_with_resources_last_of_several_resources", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l40_guard_try_with_resources_first_resource", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("l41_anonymous_method_body_does_not_taint_the_variable", {"gate": "PASS", "findings": [], "failures": []}),
    ("l42_lambda_block_as_whole_initializer_does_not_taint_the_variable", {"gate": "PASS", "findings": [], "failures": []}),
    ("l43_guard_double_brace_initializer_taints_the_variable", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 13, "P0", "C3", "high"]], "failures": []}),
    ("l44_guard_lambda_invoked_in_place_taints_the_variable", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 13, "P0", "C3", "high"]], "failures": []}),
    ("l45_guard_switch_expression_block_taints_the_variable", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 13, "P0", "C3", "high"]], "failures": []}),
    ("l46_field_initializer_in_anonymous_body_does_not_taint_the_variable", {"gate": "PASS", "findings": [], "failures": []}),
    ("l47_anonymous_json_call_does_not_mark_the_variable", {"gate": "PASS", "findings": [], "failures": []}),
    ("l48_bare_declarator_in_multi_declarator_statement", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l49_declarators_after_a_bare_one", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 6, "P0", "C3", "high"]], "failures": []}),
    ("l50_for_header_variable_is_tainted_only_inside_the_loop", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 8, "P0", "C3", "high"]], "failures": []}),
    ("l51_guard_taint_inside_the_loop_body", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 9, "P0", "C3", "high"]], "failures": []}),
    ("l52_reassignment_rhs_array_initializer", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l53_c_style_array_declarator_in_multi_declarator_statement", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l54_guard_local_in_class_with_header_annotation_brace_args", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("l55_guard_local_in_class_with_type_parameter_annotation", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("r02_record_type_parameter_annotated_with_arguments", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/dto/R.java", 8, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/dto/R.java", 8, "P1", "C2", "high"]], "failures": []}),
    ("t55_subclass_sees_inherited_member_type", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t56_member_type_inherited_through_two_levels", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t57_guard_same_named_top_level_class_shadows_the_nested_one", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/b/dto/Base.java", 7, "P1", "C2", "high"]], "failures": []}),
    ("t58_static_import_of_nested_type", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t59_static_wildcard_import", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t60_wildcard_import_of_nested_types", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t61_guard_static_import_of_a_member_does_not_hijack_the_outer_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/x/dto/Holder.java", 8, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/y/dto/Holder.java", 5, "P2", "C1", "low"]], "failures": []}),
    ("t62_nested_import_next_to_same_named_top_level_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/HolderVO.java", 6, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t63_guard_sensitive_nested_import_next_to_same_named_top_level_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/HolderVO.java", 7, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t64_fully_qualified_nested_next_to_same_named_top_level_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/HolderVO.java", 6, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t65_outer_qualified_nested_next_to_same_named_top_level_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/HolderVO.java", 5, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t66_guard_outer_qualified_sensitive_nested_next_to_same_named_top_level_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/HolderVO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t67_import_of_nested_class_in_unindexed_outer_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t68_outer_class_name_in_lower_case", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/wrapper.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t69_same_package_nested_class_named_like_a_package", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Holder.java", 6, "P0", "C3", "high"], ["FIELD_SENSITIVE", "src/main/java/p/UserDO.java", 4, "P2", "C1", "low"]], "failures": []}),
    ("t70_guard_same_package_outer_qualified_nested_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Holder.java", 6, "P0", "C3", "high"], ["LOG_WHOLE_POJO", "src/main/java/a/dto/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("t71_field_typed_nested_next_to_same_named_top_level_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/HolderVO.java", 5, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t72_guard_field_typed_sensitive_nested_next_to_same_named_top_level_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/HolderVO.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t73_guard_cast_to_outside_qualified_chain", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/OtherDTO.java", 7, "P1", "C2", "high"]], "failures": []}),
    ("t74_class_implementing_annotated_interface", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 12, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t75_class_implementing_qualified_interface_annotated_before_the_simple_name", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 12, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t76_class_implementing_interface_annotated_with_brace_args", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/p/dto/PayDTO.java", 12, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/s/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
]

_ROUND13_CASES = [
    ("l56_try_second_resource_dirty_only_inside_the_try", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 12, "P0", "C3", "high"]], "failures": []}),
    ("l57_try_middle_resource_of_three_dirty_only_inside_the_try", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 12, "P0", "C3", "high"]], "failures": []}),
    ("l58_anonymous_tostring_override_taints_the_variable", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("l59_guard_lambda_field_in_anonymous_class_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l60_guard_double_brace_field_in_anonymous_class_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l61_guard_switch_expression_field_in_anonymous_class_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l62_guard_anonymous_tostring_stored_in_a_field_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l63_first_declarator_bare_second_initialized", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 6, "P0", "C3", "high"]], "failures": []}),
    ("l64_first_declarator_bare_then_reassigned", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 7, "P0", "C3", "high"]], "failures": []}),
    ("l65_guard_bare_declarator_named_like_a_sensitive_field_does_not_taint_the_previous_one", {"gate": "PASS", "findings": [], "failures": []}),
    ("l66_colon_style_case_block_of_switch_expression", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 13, "P0", "C3", "high"]], "failures": []}),
    ("l67_labeled_block_inside_a_case_block_of_switch_expression", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 14, "P0", "C3", "high"]], "failures": []}),
    ("l68_first_element_of_nested_array_initializer", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 6, "P0", "C3", "high"]], "failures": []}),
    ("l69_braceless_for_with_a_braced_if_body", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 8, "P0", "C3", "high"]], "failures": []}),
    ("l70_braceless_for_with_a_braced_if_else_body", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 8, "P0", "C3", "high"]], "failures": []}),
    ("l71_reassignment_rhs_switch_expression", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 13, "P0", "C3", "high"]], "failures": []}),
    ("l72_reassignment_rhs_double_brace_initializer", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 9, "P0", "C3", "high"]], "failures": []}),
    ("l73_guard_reassignment_rhs_anonymous_class_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l74_long_throws_clause_in_anonymous_method", {"gate": "PASS", "findings": [], "failures": []}),
    ("l75_guard_declaration_inside_a_body_nested_in_a_resource_is_not_a_resource", {"gate": "PASS", "findings": [], "failures": []}),
    ("l76_guard_typed_lambda_parameters_do_not_make_a_same_named_field_a_local", {"gate": "PASS", "findings": [], "failures": []}),
    ("l77_guard_anonymous_tostring_overload_with_parameters_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l78_anonymous_tostring_with_whitespace_before_the_parentheses", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("t77_same_name_member_declared_at_two_nesting_levels", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/SecretVO.java", 5, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/Top.java", 5, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/a/dto/Top.java", 13, "P1", "C2", "medium"]], "failures": []}),
    ("t78_header_implements_member_of_same_package_outer_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Outer.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/a/dto/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("t79_header_extends_member_of_same_package_outer_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Outer.java", 7, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/a/dto/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("t80_inherited_member_type_over_same_package_top_level_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/a/dto/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("t81_inherited_member_type_over_wildcard_import", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t82_field_typed_with_inherited_member_type", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 6, "P1", "C2", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 4, "P2", "C1", "low"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t83_inherited_clean_member_counted_on_top_of_sensitive_same_package_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Base.java", 5, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/a/dto/Svc.java", 5, "P1", "C2", "medium"]], "failures": []}),
    ("t84_sibling_class_parent_does_not_override_same_package_outer_class", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/BaseVO.java", 5, "P2", "C1", "low"], ["FIELD_SENSITIVE", "src/main/java/b/NVO.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/b/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
]

_ROUND14_CASES = [
    ("l100_a_pattern_variable_with_a_when_guard_is_tracked", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l101_a_pattern_variable_with_a_when_guard_containing_a_ternary_is_tracked", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l102_guard_a_colon_style_pattern_variable_with_a_when_guard_does_not_reach_the_default_arm", {"gate": "PASS", "findings": [], "failures": []}),
    ("l103_a_generic_pattern_variable_with_a_when_guard_is_typed", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/BoxVO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("l104_guard_an_annotated_pattern_variable_does_not_reach_the_default_arm", {"gate": "PASS", "findings": [], "failures": []}),
    ("l105_guard_a_var_initialized_from_a_member_of_a_new_pojo_is_not_typed_as_the_pojo", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"], ["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 8, "P1", "C2", "high"]], "failures": []}),
    ("l106_guard_an_annotated_final_pattern_variable_does_not_reach_the_default_arm", {"gate": "PASS", "findings": [], "failures": []}),
    ("l107_an_annotated_final_qualified_generic_pattern_variable_with_a_when_guard_is_typed", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/BoxVO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 8, "P1", "C2", "medium"]], "failures": []}),
    ("l79_anonymous_tostring_created_in_an_instance_initializer_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l80_anonymous_tostring_with_a_throws_clause", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l81_guard_anonymous_tostring_that_is_an_array_element_taints", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l82_guard_tostring_overload_with_a_throws_clause_does_not_taint", {"gate": "PASS", "findings": [], "failures": []}),
    ("l83_guard_member_head_longer_than_the_lookback_window", {"gate": "PASS", "findings": [], "failures": []}),
    ("l84_colon_style_pattern_variable_does_not_reach_the_default_arm", {"gate": "PASS", "findings": [], "failures": []}),
    ("l85_pattern_variable_reassigned_inside_its_arrow_arm", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l86_guard_colon_style_pattern_variable_reassigned_inside_its_own_arm", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 10, "P0", "C3", "high"]], "failures": []}),
    ("l87_braceless_for_with_a_braceless_if_else", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("l88_braceless_for_with_a_braceless_if_and_a_braced_else", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("l89_braceless_for_with_an_else_if_chain", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 11, "P0", "C3", "high"]], "failures": []}),
    ("l90_guard_braceless_for_whose_body_is_one_statement", {"gate": "PASS", "findings": [], "failures": []}),
    ("l91_guard_var_array_created_with_a_size", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("l92_guard_var_empty_array_initializer", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("l93_guard_var_array_initializer_with_elements", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 9, "P1", "C2", "medium"]], "failures": []}),
    ("l94_for_header_closes_a_pair_of_parentheses_before_its_block", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 20, "P1", "C2", "medium"]], "failures": []}),
    ("l95_parameter_list_with_an_annotation_taking_an_array_argument", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("l96_response_headers_in_a_payload_log", {"gate": "WARN", "findings": [["LOG_HTTP_PAYLOAD", "src/main/java/p/Svc.java", 5, "P2", "C2", "medium"]], "failures": []}),
    ("l97_fluent_api_entered_through_at_level", {"gate": "BLOCKED", "findings": [["LOG_SENSITIVE_VAR", "src/main/java/p/Svc.java", 28, "P0", "C3", "high"]], "failures": []}),
    ("l98_a_generic_pojo_created_with_var_is_typed", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/BoxVO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 9, "P1", "C2", "medium"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 10, "P1", "C2", "medium"]], "failures": []}),
    ("l99_guard_a_generic_container_created_with_var_is_not_typed_as_its_element_type", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/q/dto/UserDO.java", 5, "P1", "C2", "high"]], "failures": []}),
    ("t85_nested_class_header_with_a_same_name_member_declared_at_two_levels", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/DeepVO.java", 16, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t86_two_qualified_parents_one_qualifier_brought_in_by_the_other", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Outer.java", 9, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t87_enum_with_a_sensitive_field_type_is_reported_when_printed_whole", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/UserDO.java", 5, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t88_enum_own_sensitive_fields_are_reported_and_enum_constants_are_not_fields", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Op.java", 12, "P0", "C3", "high"], ["FIELD_SENSITIVE", "src/main/java/a/dto/Op.java", 14, "P1", "C2", "high"]], "failures": []}),
    ("t89_enum_passes_its_sensitivity_to_the_interface_it_implements", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Op.java", 6, "P1", "C2", "high"], ["LOG_WHOLE_POJO", "src/main/java/p/Svc.java", 7, "P1", "C2", "medium"]], "failures": []}),
    ("t90_enum_with_lombok_tostring_and_a_sensitive_field", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Op.java", 7, "P0", "C3", "high"], ["TOSTRING_MISSING", "src/main/java/a/dto/Op.java", 4, "P1", "C2", "high"]], "failures": []}),
    ("t91_enum_with_a_manual_tostring_that_prints_a_sensitive_field", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Op.java", 6, "P0", "C3", "high"], ["TOSTRING_SENSITIVE_FIELD", "src/main/java/a/dto/Op.java", 3, "P0", "C3", "high"]], "failures": []}),
    ("t92_guard_enum_whose_lombok_tostring_excludes_the_sensitive_field", {"gate": "BLOCKED", "findings": [["FIELD_SENSITIVE", "src/main/java/a/dto/Op.java", 8, "P0", "C3", "high"]], "failures": []}),
]

_ALL_CASES = [*_EARLIER_CASES, *_ROUND10_CASES, *_ROUND11_CASES, *_ROUND12_CASES, *_ROUND13_CASES, *_ROUND14_CASES]


@pytest.mark.parametrize("name, want", _ALL_CASES, ids=[name for name, _ in _ALL_CASES])
def test_the_corpus_fixtures_behave_as_intended(tmp_path: Path, name: str, want: dict):
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == name)
    if case.locale:                        # 路径字节 × 区域设置：走命令行子进程
        if NEED_JAVA or shutil.which("locale") is None:
            pytest.skip("需要 java 和区域设置")
        got = dc.run_cli(REPO, case, dc.build(case, tmp_path), tmp_path)
        assert got["exit"] == want["exit"]
    else:
        got = dc.scan_inproc(REPO, case, dc.build(case, tmp_path))

    assert sorted([x["step"], x["file"]] for x in map(json.loads, got["failures"])) == want["failures"]
    rows = sorted([f["rule_id"], f["file"], f["line"], f["severity"], f["data_level"], f["confidence"]] for f in map(json.loads, got["findings"]))
    assert rows == want["findings"] and got.get("gate", got.get("stdout_gate")) == want["gate"]      # 命令行那条路的门禁取自 stdout
    assert sorted([f["rule_id"], f["file"], f["line"], f["severity"], f["data_level"], f["confidence"], f["verdict"], f["source"]]
                  for f in map(json.loads, got.get("after_merge", []))) == want.get("after_merge", [])


def test_every_corpus_case_is_pinned():
    """语料里的每个用例（随机对拍 fuzz 除外）都要有钉住的期望，且只钉一处；新增夹具忘了钉，这条会红。"""
    pinned = [name for name, _ in _ALL_CASES]

    assert len(pinned) == len(set(pinned))
    assert sorted(pinned) == sorted(c.name for c in _corpus().corpus())


# ---- #13：比对载荷 ------------------------------------------------------------------------------------------------


def _base_report(tmp_path: Path):
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == "l03_whole_pojo")
    return dc, case, dc.build(case, tmp_path)


def _out(monkeypatch, dc, case, repo, report) -> dict:
    monkeypatch.setattr(engine, "run_scan", lambda *a, **k: report)
    return dc.scan_inproc(REPO, case, repo)


def test_the_gate_sees_a_change_in_the_number_of_scanned_files(monkeypatch, tmp_path: Path):
    """只掉文件、不掉发现的回归（比如链接去重去过头了）：以前比对载荷里没有文件数，门禁看不见。"""
    dc, case, repo = _base_report(tmp_path / "a")
    real = engine.run_scan(repo, skip_comments=True)
    fewer = dataclasses.replace(real, meta=dataclasses.replace(real.meta, scanned_java_files=real.meta.scanned_java_files - 1))

    assert _out(monkeypatch, dc, case, repo, real)["meta"] != _out(monkeypatch, dc, case, repo, fewer)["meta"]


@pytest.mark.parametrize("field, value", [("confidence", "low"), ("end_line", 99), ("reason", "换了说法")])
def test_the_gate_sees_a_change_in_any_finding_field(monkeypatch, tmp_path: Path, field: str, value):
    dc, case, repo = _base_report(tmp_path / "a")
    real = engine.run_scan(repo, skip_comments=True)
    changed = dataclasses.replace(real, findings=[dataclasses.replace(f, **{field: value}) if f.rule_id == "LOG_WHOLE_POJO" else f for f in real.findings])

    assert _out(monkeypatch, dc, case, repo, real)["findings"] != _out(monkeypatch, dc, case, repo, changed)["findings"]


def test_the_gate_sees_a_change_in_a_failure_reason(monkeypatch, tmp_path: Path):
    from slr.models import FailureRecord

    dc, case, repo = _base_report(tmp_path / "a")
    one = dataclasses.replace(engine.run_scan(repo, skip_comments=True), failures=[FailureRecord("file_missing", "x/A.java", "打不开")])
    other = dataclasses.replace(one, failures=[FailureRecord("file_missing", "x/A.java", "读不了")])
    here = dataclasses.replace(one, failures=[FailureRecord("file_missing", "x/A.java", "打不开 /tmp/slr-ascii-abc/x.java")])
    there = dataclasses.replace(one, failures=[FailureRecord("file_missing", "x/A.java", "打不开 /tmp/slr-javac-xyz/x.java")])

    assert _out(monkeypatch, dc, case, repo, one)["failures"] != _out(monkeypatch, dc, case, repo, other)["failures"]
    assert _out(monkeypatch, dc, case, repo, here)["failures"] == _out(monkeypatch, dc, case, repo, there)["failures"]      # 临时目录每跑一次换地方，不算


def test_the_command_line_path_of_the_gate_compares_pojo_summaries_and_file_counts(tmp_path: Path, monkeypatch):
    """#10 上一轮只补了进程内那条路；走命令行子进程的区域设置用例照样不比 POJO 概览。"""
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == "p01_non_utf8_file_name")
    repo = dc.build(case, tmp_path)
    summary = {"class": "CardDTO", "file": "src/main/java/dto/CardDTO.java", "line": 4, "fields": []}
    prepared = {}
    for tag, summaries, count in (("bare", [], 1), ("with", [summary], 2)):
        prepared[tag] = tmp_path / f"{tag}.json"
        prepared[tag].write_text(json.dumps({"findings": [], "failures": [], "pojo_summaries": summaries,
                                             "meta": {"scanned_java_files": count, "scanned_pojo_files": count}}), encoding="utf-8")

    def fake_run(cmd, **kw):
        out = Path(cmd[cmd.index("-o") + 1])
        out.mkdir(parents=True)
        shutil.copy(prepared[out.parent.name.split(".")[0]], out / "findings.json")
        return subprocess.CompletedProcess(cmd, 1, stdout="[BLOCKED] x\n", stderr="")

    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    bare = dc.run_cli(REPO, case, repo, tmp_path / "bare.out")
    with_summary = dc.run_cli(REPO, case, repo, tmp_path / "with.out")

    assert bare["pojo_summaries"] == [] and with_summary["pojo_summaries"] == [json.dumps(summary, sort_keys=True, ensure_ascii=False)]
    assert bare["meta"] != with_summary["meta"]


# ---- #17：环境问题要说清楚 ------------------------------------------------------------------------------------------


def _run_main(monkeypatch, *argv: str) -> tuple[int, str]:
    dc = _corpus()
    monkeypatch.setattr(sys, "argv", ["diff_corpus.py", *argv])
    cap = io.StringIO()
    with contextlib.redirect_stdout(cap):
        rc = dc.main()
    return rc, cap.getvalue()


def test_the_gate_says_so_when_git_is_missing(monkeypatch, tmp_path: Path):
    """以前 git 起不来时：check 是一句裸 traceback，diff 是一句「emit 失败」、全部用例结果都没了，看着像夹具的问题。"""
    dc = _corpus()
    real_which = shutil.which
    monkeypatch.setattr(dc.shutil, "which", lambda name: None if name == "git" else real_which(name))

    rc, out = _run_main(monkeypatch, "check", "--work", str(tmp_path))
    rc_diff, out_diff = _run_main(monkeypatch, "diff", "--a", "a", "--b", "b", "--work", str(tmp_path))

    assert rc == 2 and "没找到 git" in out and "Traceback" not in out
    assert rc_diff == 2 and "没找到 git" in out_diff


def test_the_gate_says_so_when_the_work_directory_cannot_be_created(monkeypatch):
    dc = _corpus()
    monkeypatch.setattr(dc.Path, "mkdir", lambda *a, **k: (_ for _ in ()).throw(PermissionError("Operation not permitted")))

    rc, out = _run_main(monkeypatch, "check", "--work", "/nonexistent/x")

    assert rc == 2 and "工作目录用不了" in out


def test_a_fixture_that_cannot_be_built_is_recorded_as_crashed_and_the_others_still_run(monkeypatch, tmp_path: Path):
    dc = _corpus()
    real_build = dc.build
    monkeypatch.setattr(dc, "build", lambda case, root, **kw: (_ for _ in ()).throw(OSError("disk full")) if case.name.startswith("l02") else real_build(case, root, **kw))

    results = dc.emit(REPO, tmp_path, "l0")

    assert results["l02_masked_call"] == {"crashed": "OSError: disk full"}
    assert "crashed" not in results["l01_sensitive_var"] and "crashed" not in results["l03_whole_pojo"]


def test_a_broken_stub_is_reported_as_the_gates_own_problem(monkeypatch, tmp_path: Path):
    dc = _corpus()
    monkeypatch.setattr(dc, "invalid_fixtures", lambda work: (_ for _ in ()).throw(RuntimeError("门禁的桩源码自己编译不过")))

    rc, out = _run_main(monkeypatch, "check", "--work", str(tmp_path))

    assert rc == 2 and "桩源码" in out and "Traceback" not in out


# ---- #18：两棵树都跳过 -----------------------------------------------------------------------------------------------


def _two_trees(monkeypatch, results: dict):
    dc = _corpus()
    monkeypatch.setattr(dc, "invalid_fixtures", lambda work: [])
    monkeypatch.setattr(dc.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(results), stderr=""))
    return dc


def test_the_gate_fails_when_a_fixture_is_skipped_on_both_trees(monkeypatch, tmp_path: Path):
    """缺 java 或区域设置的机器上，整条「路径字节 × 区域设置」轴会静默变绿：两棵树都没跑，以前照样退 0。"""
    results = {"l01": {"findings": [], "gate": "PASS"}, "p07": {"skipped": "缺 java 或区域设置 zh_CN.GBK"}}
    _two_trees(monkeypatch, results)

    rc, out = _run_main(monkeypatch, "diff", "--a", "a", "--b", "b", "--work", str(tmp_path))
    allowed, _ = _run_main(monkeypatch, "diff", "--a", "a", "--b", "b", "--work", str(tmp_path), "--allow-skip")

    assert rc == 2 and "两棵树都没跑: p07" in out
    assert allowed == 0
