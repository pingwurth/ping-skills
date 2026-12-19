"""生成 tests/test_twelfth_review_gate.py 里「语料夹具的结果」那段数据：从 `_EARLIER_CASES = [` 到 `_ALL_CASES = …` 那一行，其余部分不动。

    cd skills/sensitive-log-review
    python3 tests/diff_corpus.py emit --tree . --work <临时目录> > /tmp/emit.json      # 在工作区（回修后的代码）上跑
    python3 tests/gen_corpus_pins.py /tmp/emit.json

每一行一个用例：("名字", {"gate": …, "findings": [[规则, 文件, 行, severity, data_level, confidence], …], "after_merge": [[规则, 文件, 行,
severity, data_level, confidence, 裁定, 来源], …], "failures": [[步骤, 文件], …], "exit": …})。原因文字是自由文本，不钉（门禁在两棵树之间比）。分组只说明期望是哪一轮核过、怎么来的，和用例的编号没有绑定：
已经在文件里的用例留在原来的组，新出现的用例进最新的一组。第十轮那批在 test_tenth_review 的 _NEW_CASES 里另有一份按语义推的期望
（只有规则 / 文件 / 行），这里钉的是带全字段的现行结果。"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

GROUPS = ("_EARLIER_CASES", "_ROUND10_CASES", "_ROUND11_CASES", "_ROUND12_CASES", "_ROUND13_CASES", "_ROUND14_CASES")
NAME = r"[a-z]\d+[a-z]?(?:_[a-z0-9_]+)?"                                                  # 用例名：c47、p13、l38_try_…、a01
ENTRY_RE = re.compile(rf'^\s*\("({NAME})", (\{{.*\}})\),$', re.M)           # 每个用例一行：("名字", {…}),


def round10_names(tenth: str) -> list[str]:
    """test_tenth_review.py 的 _NEW_CASES 里钉过的用例名（期望行有 `[ … ]` 也有 `sorted([ … ])` 两种写法）。"""
    block = tenth[tenth.index("_NEW_CASES = ["):tenth.index('@pytest.mark.parametrize("name, expected", _NEW_CASES')]
    return re.findall(rf'^\s*\("({NAME})", (?:sorted\()?\[', block, re.M)


def entry(results: dict, name: str) -> str:
    r = results[name]
    want = {
        "gate": r.get("gate", r.get("stdout_gate")),          # 命令行子进程那条路的门禁取自 stdout
        "findings": sorted([f["rule_id"], f["file"], f["line"], f["severity"], f["data_level"], f["confidence"]] for f in map(json.loads, r["findings"])),
        "failures": sorted([x["step"], x["file"]] for x in map(json.loads, r["failures"])),
    }
    if "after_merge" in r:
        want["after_merge"] = sorted([f["rule_id"], f["file"], f["line"], f["severity"], f["data_level"], f["confidence"], f["verdict"], f["source"]]
                                     for f in map(json.loads, r["after_merge"]))
    if "exit" in r:
        want["exit"] = r["exit"]
    return f'    ("{name}", {json.dumps(want, ensure_ascii=False)}),'


def main() -> int:
    results = json.load(open(sys.argv[1], encoding="utf-8"))
    path = Path(sys.argv[2] if len(sys.argv) > 2 else "tests/test_twelfth_review_gate.py")
    t10 = open("tests/test_tenth_review.py", encoding="utf-8").read()
    round10 = round10_names(t10)

    s = path.read_text(encoding="utf-8")
    # 已经钉着的用例留在原来的组：各组那段数据从「<组名> = [」到下一个组名为止
    where: dict[str, str] = {}
    marks = sorted([s.index(m.group(0)) for m in re.finditer(r"^_\w+CASES = \[|^_ALL_CASES = ", s, re.M)] + [len(s)])
    for group in GROUPS:
        starts = [pos for pos in marks if s.startswith(f"{group} = [", pos)]
        if starts:                                               # 这一组的那段数据：到下一个组（或者 _ALL_CASES）为止
            where.update({m.group(1): group for m in ENTRY_RE.finditer(s[starts[0]:next(pos for pos in marks if pos > starts[0])])})
    groups: dict[str, list[str]] = {group: [] for group in GROUPS}
    for name in sorted(n for n in results if n != "fuzz"):
        assert isinstance(results[name], dict) and "crashed" not in results[name] and "skipped" not in results[name], (name, results[name])
        groups["_ROUND10_CASES" if name in round10 else where.get(name, GROUPS[-1])].append(name)     # 第十轮那批只记在第十轮那组
    assert not [n for n in round10 if n not in results], [n for n in round10 if n not in results]

    i = s.index("_EARLIER_CASES = [")
    j = s.index("\n", s.index("_ALL_CASES = [", i)) + 1
    if s.startswith("_ROUND10_CASES = [", j):                   # 老版本里跟在后面的那行名单
        j = s.index("\n", j) + 1
    data = "".join(f"{group} = [\n" + "\n".join(entry(results, name) for name in groups[group]) + "\n]\n\n" for group in GROUPS)
    new = s[:i] + data + "_ALL_CASES = [*" + ", *".join(GROUPS) + "]\n" + s[j:]
    ast.parse(new)
    path.write_text(new, encoding="utf-8")
    print({group: len(names) for group, names in groups.items()}, "合计", sum(map(len, groups.values())), "语料", len(results) - 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
