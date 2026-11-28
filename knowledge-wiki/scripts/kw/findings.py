"""问题清单：`knowledge/cards/问题清单.md`。

每批写卡或重写卡之后，`cards --write` 盖戳时在文末追加一节，给这一批每张卡留一行「待补」；
主会话把子 agent 回报的发现逐条对着代码核过之后填进去。没填的由 `cards` 和体检报出来，
所以「每批都把发现记下来」不靠记性。"""

from __future__ import annotations

import re
from pathlib import Path

from .util import FINDINGS_NAME, read_text


PENDING = "（待补）"

HEAD = "\n".join([
    "# 知识卡片 · 问题清单",
    "",
    "每批写卡或重写卡之后，`kw.py cards --write` 在文末追加一节，给这一批每张卡留一行「%s」；" % PENDING,
    "主会话把子 agent 回报的发现逐条对着代码核过之后填进去，没有发现就写「没有新发现」。",
    "还有「%s」没填时，`kw.py cards` 会报出来并退出码 1。" % PENDING,
    "",
    "- 一行一个问题。「位置」写仓库相对路径加行号，便于直接打开核对。",
    "- 状态：`新发现`（第一次记录）；`仍在`（以前记录过，这次重写卡片时复核仍然存在）；",
    "  `已修`（以前记录过，这次复核发现代码里已经没有了——补一行，让清单看得出哪些已经了结）。",
    "- 类别按仓库自定，常用的几个：链路缺陷 / 没接上 / 数据风险 / 契约缺口 / 需求未实现 / 文档过期 / 需求矛盾。",
    "- 这是流水：只追加、不改旧行；哪一行写错了，在它后面补一行更正。小节标题后面可以补上日期。",
    "",
])

ROW_HEAD = ["卡片", "问题", "类别", "位置", "状态"]


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def pending_findings(root, ids, present):
    """发现还没记进问题清单的卡片 → 排序后的 id 列表。

    清单里一行「待补」没换成真话（或者问题一格是空的）就算没记；清单还不存在时，盘上已有的卡全算。
    `present` 是盘上已有的卡的 id。"""
    path = Path(root) / FINDINGS_NAME
    if not path.exists():
        return sorted(present)
    pend = set()
    for line in read_text(path).split("\n"):
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        card = cells[0].strip("`") if cells else ""
        if len(cells) >= 2 and card in ids and cells[1] in ("", PENDING):
            pend.add(card)
    return sorted(pend & present)


def open_section(root, new_ids):
    """在问题清单文末追加一节，每张卡一行「待补」；清单还不存在就先写抬头。"""
    path = Path(root) / FINDINGS_NAME
    text = read_text(path) if path.exists() else ""
    head = HEAD if not text.strip() else text.rstrip("\n") + "\n"
    n = len(re.findall(r"(?m)^## ", text)) + 1
    lines = ["", "## 第 %d 批 · %s" % (n, "、".join(new_ids)), "",
             "| " + " | ".join(ROW_HEAD) + " |", "|" + "---|" * len(ROW_HEAD)]
    lines += ["| %s | %s | | | |" % (i, PENDING) for i in new_ids]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
