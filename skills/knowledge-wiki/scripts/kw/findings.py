"""问题清单：`knowledge/cards/问题清单.md`。

每批写卡或重写卡之后，`cards --write` 盖戳时在文末追加一节，给这一批每张卡留一行「待补」；
主会话把子 agent 回报的发现逐条对着代码核过之后填进去。没填的由 `cards` 和体检报出来，
所以「每批都把发现记下来」不靠记性。"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .util import FINDINGS_NAME, KwError, cr_to_lf, eol_of, fence_state, open_fence, read_exact, to_lf, write_if_changed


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

_LINK = re.compile(r"\[([^]]*)\]\([^)]*\)")        # 卡片格写成了表格导航的链接：[id](cards/<id>.md)
_BATCH = re.compile(r"(?m)^## 第 (\d{1,9}) 批")


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _card_id(cell):
    """卡片格里的功能 id：反引号、`*` / `_` 装饰剥掉；写成链接 `[id](…)` 的取链接文字。
    shortcut: 链接文字不是 id（写的是标题）的行认不出，按已填处理；真遇到了再认路径末尾的 <id>.md"""
    cell = cell.strip("`*_ ")
    m = _LINK.fullmatch(cell)
    return (m.group(1) if m else cell).strip("`*_ ")


def _load(path):
    """清单全文：还没有清单、或者清单是空的（0 字节、全空白、只剩 BOM）返回 ""——两者是同一回事，
    里面一行待补都没有，不等于都填了。只有 CR 的旧式行尾统一成 LF；混合行尾原样留着，写回去要沿用它的行尾。
    断掉的符号链接不算「还没有」：它是坏掉的清单，照没有处理的话 `--write` 会顺着链接把被指走的那份重新建出来。
    读不了（权限、不是 UTF-8）由 read_exact 抛 KwError。"""
    if path.is_symlink() and not path.exists():
        raise KwError("%s 是断掉的符号链接（指向 %s）：先修好链接再跑" % (path, os.readlink(path)))
    text = cr_to_lf(read_exact(path)) if path.exists() else ""
    return text if text.lstrip("\ufeff").strip() else ""


def _flat(path, text):
    """行尾全归一成 LF 的全文，分行、数批号、看围栏都在它上面（混合行尾里孤立的 CR 后面也是一行，`^` 才认得出批标题）。
    文末还开着围栏就抛 KwError：它后面的内容渲染成代码块，人看不见——不追加，也不把那后面的待补行当成没有。"""
    flat = to_lf(text)
    if open_fence(flat):
        raise KwError("%s 文末还开着围栏（闭合的 ``` 丢了），它后面的内容渲染成代码块、人看不见：先补上闭合的围栏再重跑" % path)
    return flat


def pending_findings(root, ids, present):
    """发现还没记进问题清单的卡片 → 排序后的 id 列表。

    这张卡有一行「待补」没换成真话就算没记：问题一格是空的或还是「（待补）」，或者整行只剩卡片格。
    清单还没有、或者被清空了，盖过戳且卡还在的卡全算——空清单里一行待补都没有，不等于都填了。
    `present` 就是这些卡的 id（两个调用方 cards_summary 与 cmd_cards 传的都是这个口径）；没盖戳的卡不归这里报。
    行的写法从宽：认不出的行等于「已填」，正是这里要防的假结论——行首空白、卡片格的反引号 / `*` / `_` 装饰、
    链接形式的卡片格都认；围栏里的行只是示例，不算；文末的围栏没闭合则直接报（`_flat`）。
    清单不是 UTF-8 时同样报「读不了」：宽容解码会把「（待补）」变成替换符，没填的行就被当成已填，
    只读的 `cards` 与体检会给出「没事」的假结论，而 `--write` 又拒写——两条读路径得一致。"""
    path = Path(root) / FINDINGS_NAME
    text = _load(path)
    if not text:
        return sorted(present)
    pend, fence = set(), 0
    for line in _flat(path, text).split("\n"):
        fence = fence_state(fence, line)[0]
        if fence or not line.lstrip().startswith("|"):       # 行首空白照算表格行（GFM 只认前 3 个空格；多认的宁可多报，不漏报）
            continue
        cells = _cells(line)
        card = _card_id(cells[0])
        if card in ids and (len(cells) < 2 or cells[1] in ("", PENDING)):
            pend.add(card)
    return sorted(pend & present)


def open_section(root, new_ids):
    """在问题清单文末追加一节，每张卡一行「待补」；清单还没有（或是空的）就先写抬头。
    清单是人维护的流水、读完要写回去：严格解码（不是 UTF-8 就抛 KwError，不按替换符重写），追加的部分沿用它的行尾。
    文末还开着围栏就不追加（`_flat` 报错）：追加的整节会落进代码块，人看不见要填的行。批号接着已有的「## 第 N 批」往下数。"""
    path = Path(root) / FINDINGS_NAME
    text = _load(path)
    n = max([int(b) for b in _BATCH.findall(_flat(path, text))] or [0]) + 1
    eol = eol_of(text)
    head = HEAD if not text else text.rstrip("\r\n") + eol
    lines = ["", "## 第 %d 批 · %s" % (n, "、".join(new_ids)), "",
             "| " + " | ".join(ROW_HEAD) + " |", "|" + "---|" * len(ROW_HEAD)]
    lines += ["| %s | %s" % (i, PENDING) + " |" * (len(ROW_HEAD) - 1) for i in new_ids]
    write_if_changed(path, head + eol.join(lines) + eol)
