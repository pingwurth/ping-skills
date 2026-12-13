"""契约：规矩清单、文档、模板之间不漂移。

rules/rules.json 是规矩的单一事实源：人读的 coding-rules.md、ArchGate 模板的占位符、工具链的版本号都跟它对账。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import sk as skm

SKILL_ROOT = Path(__file__).resolve().parent.parent
RULES = skm.load_rules(None)
IDS = [r["id"] for r in RULES["rules"]]


def test_rule_ids_match_coding_rules_md():
    """coding-rules.md 的表里，规矩 ID 与 rules.json 完全一致（不多不少）。"""
    text = (SKILL_ROOT / "references" / "coding-rules.md").read_text(encoding="utf-8")
    ids = re.findall(r"(?m)^\| ([A-Z]+-\d) \|", text)
    assert sorted(ids) == sorted(IDS)
    assert len(IDS) == len(set(IDS)), "rules.json 里有重复的规矩 ID"


def test_every_rule_is_well_formed():
    """每条规矩：ID 前缀对得上原则、硬指标与来源不空、至少落在一个工具上（或明说是流程关卡）。"""
    for r in RULES["rules"]:
        assert r["metric"].strip() and r["source"].strip() and r["stages"], r["id"]
        assert r["id"].split("-")[0] in {"SRP", "OCP", "DIP", "BASE", "SKEL"}, r["id"]
        java, ts = r.get("java"), r.get("ts")
        assert (java and ("checkstyle" in java or "archunit" in java)) or (ts and ("eslint" in ts or "arch" in ts)) \
            or r.get("tool") == "process", f"{r['id']} 没有落到任何工具上"
        if "{" in r["metric"]:          # 硬指标里引用了阈值，就得有 max
            assert r.get("max") is not None, r["id"]
    assert {p for r in RULES["rules"] for p in r["stages"]} == set(RULES["profiles"])


def test_archgate_template_placeholders_are_all_fed():
    """ArchGate.java.tpl 的每个占位符，rules.json 的 java 段都有对应的键。"""
    tpl = (SKILL_ROOT / "rules" / "java" / "ArchGate.java.tpl").read_text(encoding="utf-8")
    names = set(re.findall(r"\{\{(\w+)\}\}", tpl))
    assert names == {"controller_annotations", "service_annotations", "persistence_packages",
                     "persistence_annotations", "impl_suffix"}
    assert names <= set(RULES["java"])
    # 模板里登记的规则 id，规矩清单里都有人用
    rule_ids = set(re.findall(r'rules\.put\("([A-Z]+-\d)"', tpl))
    assert rule_ids == {r["java"]["archunit"] for r in RULES["rules"] if (r.get("java") or {}).get("archunit")}


def test_local_eslint_rules_are_registered_in_rules_json():
    """local-rules.mjs 里的每条本地规则，规矩清单里都有对应条目，反之亦然。"""
    src = (SKILL_ROOT / "rules" / "ts" / "local-rules.mjs").read_text(encoding="utf-8")
    local = {f"skeleton/{name}" for name in re.findall(r'^\s{4}"([a-z-]+)": \{', src, re.M)}
    used = {r["ts"]["eslint"] for r in RULES["rules"] if (r.get("ts") or {}).get("eslint", "").startswith("skeleton/")}
    assert local == used


def test_tool_versions_match_manifest_and_tooling_doc():
    """钉死的版本三处一致：rules.json 的 jar 文件名、工具链 package.json、tooling.md 的表。"""
    doc = (SKILL_ROOT / "references" / "tooling.md").read_text(encoding="utf-8")
    manifest = json.loads((SKILL_ROOT / "rules" / RULES["tools"]["node_manifest"]).read_text(encoding="utf-8"))
    for key in ("checkstyle", "archunit", "slf4j"):
        version = re.search(r"-(\d+(?:\.\d+)+)", RULES["tools"][key]["file"]).group(1)
        assert version in doc, f"tooling.md 没写 {key} {version}"
        assert len(RULES["tools"][key]["sha256"]) == 64
    for name, version in manifest["dependencies"].items():
        assert version in doc, f"tooling.md 没写 {name} {version}"
    # 工具链只留五样：eslint、typescript、typescript-eslint 的 parser 与 plugin、vue 的解析器
    assert set(manifest["dependencies"]) == {"@typescript-eslint/eslint-plugin", "@typescript-eslint/parser",
                                              "eslint", "typescript", "vue-eslint-parser"}


def test_skill_md_covers_every_subcommand_and_the_protocol():
    """SKILL.md 是用户契约：每个子命令、退出码、台账路径都得写到。"""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    for cmd in skm.build_parser()._actions[-1].choices:          # 子命令名直接取自解析器
        assert f"sk.py {cmd}" in text, cmd
    for word in ("next_step:", "| 0 |", "| 1 |", "| 2 |", "docs/agentspace/code-skeleton-generator", "-o/--output-dir", "--waive"):
        assert word in text, word
    assert text.count("references/coding-rules.md") and text.count("references/skeleton-rules.md")


def test_thresholds_are_the_documented_ones():
    """默认阈值就是文档承诺的那几个数；改之前先改 coding-rules.md。"""
    by_id = {r["id"]: r.get("max") for r in RULES["rules"]}
    assert by_id == {"SRP-1": 80, "SRP-2": 10, "SRP-3": 3, "SRP-4": 5, "SRP-5": 750, "SRP-6": 35,
                     "SRP-7": 20, "SRP-8": None, "OCP-1": 3, "OCP-2": None, "DIP-1": None, "DIP-2": None,
                     "DIP-3": None, "DIP-4": None, "BASE-1": None, "BASE-2": None, "BASE-3": None, "BASE-4": None,
                     "BASE-5": None, "SKEL-1": None, "SKEL-2": 2}
