"""文档门禁：围栏解析、正文指纹、章节 / mermaid / 标记 / 占位符 / 决策对账、
网络调用清单 ↔ sequenceDiagram 双向对账；check / confirm / finish 共用。"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .ledger import (
    ADR_FILE_RE, Item, _mermaid_type, is_single_mode, question_stats, scan_adr_files
)
from .netcall import _check_net_calls


MERMAID_ALLOWED = {"flowchart", "graph", "sequencediagram", "classdiagram",
                   "statediagram", "erdiagram"}  # 图型首词小写并剥 `-v2` 等版本后缀后比对
MERMAID_ALIAS = {"graph": "flowchart"}  # 归一化报告用
MAX_NODES = 15       # 单图复杂度 WARN 阈值（与 references/mermaid-uml.md 一致）
MAX_EDGES = 25
MAX_CODE_LINES = 15  # 非 mermaid 代码块行数 WARN 阈值（硬约束 5：文档不堆砌代码，伪代码 ≤10 行）
FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")  # ``` 与 ~~~ 两种围栏；闭合须同字符且不短于开启围栏
# 占位符禁词与配套匹配模式（按下标对齐）：词边界防误伤——
# “等待定时”“/TODOS” 等正常文本不命中（待定/TODO/TBD/FIXME 带边界；待补充/
# <占位 等词组本身就是占位短语，无需边界）；`……` 为模板省略号（doc-templates.md
# 承诺落笔时必须替换，两侧贴汉字的行文省略号不算）
PLACEHOLDERS = ["TODO", "TBD", "FIXME", "待补充", "待定", "<占位", "<动态", "……", "<特性名>", "<子域 N"]
PLACEHOLDER_RES = [
    re.compile(r"(?<![A-Za-z0-9_])TODO(?![A-Za-z0-9_])"),
    re.compile(r"(?<![A-Za-z0-9_])TBD(?![A-Za-z0-9_])"),
    re.compile(r"(?<![A-Za-z0-9_])FIXME(?![A-Za-z0-9_])"),
    re.compile(r"待补充"),
    re.compile(r"(?<![一-龥])待定(?![一-龥])"),
    re.compile(r"<占位"),
    re.compile(r"<动态"),
    re.compile(r"(?<![一-龥])……(?![一-龥])"),
    re.compile(r"<特性名>"),      # doc-templates.md 骨架里的尖括号占位：照抄未替换即 FAIL
    re.compile(r"<子域\s*\d"),
]
# 全角/半角冒号等价接受（中文输入法自然形态，与 STATUS_LINE_RE 口径一致）
UNRESOLVED_RE = re.compile(r"\[未决[:：]Q\d+\]")
DEFERRED_RE = re.compile(r"\[延期[:：](Q\d+)\]")
ADR_REF_RE = re.compile(r"ADR-(\d{4})")
STATUS_LINE_RE = re.compile(r"^状态[:：]\s*(Draft|Confirmed)\s*$", re.M)


def _parse_fences(lines: list[str]) -> tuple[list[bool], list[tuple[str, list[str], int]], bool]:
    """单一真相的 CommonMark 近似围栏解析器（``` 与 ~~~ 两种围栏）。

    返回 (states, blocks, unclosed)：
    - states  : 逐行是否处于围栏内（开/闭围栏行记 True，标题/状态行等不匹配）；
    - blocks  : 顶层围栏块列表 (lang_lower, content_lines, start_line_1based)，
                外层围栏（如 ````markdown）内嵌套的 ```mermaid 属于外层块正文，
                不再被误当真实图或误判围栏不配平；悬开块以已读行一并纳入；
    - unclosed: 是否存在未闭合的顶层围栏。
    """
    states: list[bool] = []
    blocks: list[tuple[str, list[str], int]] = []
    marker_len = 0
    marker_char = ""
    cur_lang = ""
    cur_lines: list[str] = []
    cur_start = 0
    for idx, line in enumerate(lines, 1):
        s = line.strip()
        m = FENCE_RE.match(s)
        if marker_len == 0:
            if m:
                states.append(True)
                marker_len = len(m.group(1))
                marker_char = m.group(1)[0]
                info = m.group(2).strip()
                cur_lang = info.split()[0].lower() if info else ""
                cur_lines = []
                cur_start = idx
            else:
                states.append(False)
        elif (m and m.group(1)[0] == marker_char
              and len(m.group(1)) >= marker_len and not m.group(2).strip()):
            states.append(True)
            blocks.append((cur_lang, cur_lines, cur_start))
            marker_len = 0
        else:
            states.append(True)
            cur_lines.append(line)
    unclosed = marker_len > 0
    if unclosed:
        blocks.append((cur_lang, cur_lines, cur_start))
    return states, blocks, unclosed


def _fence_states(lines: list[str]) -> list[bool]:
    return _parse_fences(lines)[0]


def _find_status_line(lines: list[str], states: list[bool]) -> int | None:
    """第一个围栏外的状态行下标；无则 None。"""
    for i, line in enumerate(lines):
        if not states[i] and STATUS_LINE_RE.match(line):
            return i
    return None


def _content_fingerprint(lines: list[str]) -> str:
    """已确认文档的正文指纹：围栏外状态行置空后取 sha256。

    状态行随 confirm / reopen 流转，不算内容改动；行尾由 splitlines 归一，
    换行符风格变化（如 git autocrlf）不算漂移。
    """
    lines = list(lines)
    idx = _find_status_line(lines, _fence_states(lines))
    if idx is not None:
        lines[idx] = ""
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
GUIDANCE_RE = re.compile(r"([（(].*[）)]|\*\*[^*]+\*\*[:：]\s*[（(].*[）)])")


def _has_substance(body: list[str], states: list[bool]) -> bool:
    """章节里有没有实质内容。围栏内（图、代码）算；空行、标题、纯括号指引
    （「（一段话说清…）」）、「**标签**：（说明）」、只有表头没有数据行的空表不算。"""
    for k, line in enumerate(body):
        s = line.strip()
        if states[k]:
            if s:
                return True  # 围栏里的图 / 代码
            continue
        if not s or s.startswith("#") or GUIDANCE_RE.fullmatch(s):
            continue
        if s.startswith("|"):
            if re.fullmatch(r"[\|\-\s:]+", s):
                continue  # 分隔行
            if k + 1 < len(body) and re.fullmatch(r"[\|\-\s:]+", body[k + 1].strip()):
                continue  # 表头（下一行是分隔行）
        return True
    return False
ARROW_RE = re.compile(r"-->>|-->|->>|-\.->|==>|--\|>|\|\|--")  # 各图型常见边的粗集


def _complexity(block: list[str], mtype: str) -> tuple[int, int]:
    """粗估 (节点数, 边数)。仅用于 WARN 阈值，不追求精确。"""
    if mtype == "sequencediagram":
        actors, edges = set(), 0
        for line in block:
            s = line.strip()
            m = re.match(r"^(?:participant|actor)\s+(\S+)", s)
            if m:
                actors.add(m.group(1))
            edges += len(ARROW_RE.findall(s))
            m2 = re.match(r"^(\S+)\s*(?:-->>|->>|-->|->)", s)
            if m2:
                actors.add(m2.group(1))
        return len(actors), edges
    nodes, edges = set(), 0
    for line in block:
        s = line.strip()
        if not s or s.startswith(("%%", "classDef", "style", "class ")):
            continue
        hits = ARROW_RE.findall(s)
        edges += len(hits)
        if hits:
            for seg in ARROW_RE.split(s):
                tok = seg.strip().split("[")[0].split("(")[0].strip()
                for piece in tok.split():
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", piece):
                        nodes.add(piece)
    if not edges:  # 无边的图（纯节点清单）按非空行估
        body = [l for l in block if l.strip() and not l.strip().startswith("%%")]
        return max(len(body), 1), 0
    return len(nodes), edges


# ---------- 内容一致性：能机械比对的对账（TDD 用例出处 / 术语别名 / 状态与码值 / 表与 ER / 决策文本） ----------

def _headings_all(lines: list[str], states: list[bool]) -> set[str]:
    """围栏外全部标题（H1~H6）文字。"""
    out = set()
    for i, line in enumerate(lines):
        if not states[i]:
            m = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
            if m:
                out.add(m.group(1))
    return out


def _section_body(lines: list[str], states: list[bool], title: str) -> list[int]:
    """某个 H2 章节围栏外的行下标；章节不存在返回空表。"""
    start = next((i for i, line in enumerate(lines)
                  if not states[i] and line.strip() == f"## {title}"), None)
    if start is None:
        return []
    end = next((k for k in range(start + 1, len(lines))
                if not states[k] and re.match(r"^#{1,2}\s", lines[k])), len(lines))
    return [k for k in range(start + 1, end) if not states[k]]


def _table_rows(lines: list[str], idxs: list[int]) -> list[list[str]]:
    """把下标范围内的表格行拆成单元格（只认以 | 开头的行）。"""
    rows = []
    for k in idxs:
        s = lines[k].strip()
        if s.startswith("|") and not re.fullmatch(r"[\|\-\s:]+", s):
            rows.append([c.strip("` ") for c in s.strip("|").split("|")])
    return rows


def _split_names(cell: str) -> list[str]:
    return [c.strip(" `") for c in re.split(r"[、，,;/；]", cell) if c.strip(" `")]


def _tc_dangling(lines: list[str], states: list[bool]) -> list[str]:
    """TDD 用例表「对应设计章节」列指向本文档里不存在的标题。"""
    rows = _table_rows(lines, _section_body(lines, states, "TDD 测试用例"))
    head = next((n for n, row in enumerate(rows) if any("章节" in h for h in row)), None)
    if head is None:
        return []
    col = next(k for k, h in enumerate(rows[head]) if "章节" in h)
    titles = _headings_all(lines, states)
    # 「核心逻辑说明（阈值判定）」这种标题后带补注的写法也算指到了；只有真没有的章节才报
    hit = lambda x: any(x == h or x.startswith(h) for h in titles)  # noqa: E731
    return sorted({x for r in rows[head + 1:] if re.match(r"^TC-\d+", r[0]) and col < len(r)
                   for x in _split_names(r[col]) if not hit(x)})


def _avoid_aliases(lines: list[str], states: list[bool]) -> tuple[list[str], set[int]]:
    """术语表里 _Avoid_ 登记的别名，以及术语表章节围栏外的行下标。"""
    idxs = _section_body(lines, states, "术语表")
    aliases = []
    for k in idxs:
        m = re.match(r"^\s*_?Avoid_?\s*[:：]\s*(.+)$", lines[k])
        if m:
            aliases += [a.strip("` ") for a in re.split(r"[、，,;/；]", m.group(1)) if len(a.strip("` ")) >= 2]
    return aliases, set(idxs)


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"[\W_]+", "", s.lower())
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _decision_fidelity(ledger: dict, doc_key: str, single: bool, lines: list[str], states: list[bool]) -> list[str]:
    """决策表里的决策文本与台账答案几乎不重叠——多半是写成了推荐答案、或把用户的改推荐写反了。"""
    stage_want = None if single else ("design" if doc_key == "design" else "requirements")
    _, gloss = _avoid_aliases(lines, states)
    flag = []
    for q in ledger["questions"]:
        if q["status"] != "answered" or stage_want not in (None, q.get("stage", "requirements")):
            continue
        ref = q["answer"].strip()
        m = re.match(r"^按推荐[:：\s]*(.+)$", ref)
        ref = (m.group(1) if m and len(m.group(1).strip()) >= 6 else ("" if m else ref)).strip()
        if len(re.sub(r"[\W_]+", "", ref)) < 6:
            continue  # 「按推荐」「同意」这类没有自己措辞的答案没法比
        ref_g = _bigrams(ref)
        best, bad_row = 0.0, False
        for k, line in enumerate(lines):
            if states[k] or k in gloss or not re.search(rf"(?<![A-Za-z0-9]){re.escape(q['id'])}(?![A-Za-z0-9])", line):
                continue
            cells = [c.strip("` ") for c in line.strip().strip("|").split("|")]
            others = [c for c in cells if c != q["id"]]
            row_g = _bigrams(" ".join(others)) if len(others) < len(cells) else _bigrams(line)
            j = len(ref_g & row_g) / len(ref_g | row_g) if ref_g and row_g else 0.0
            best = max(best, j)
            # 问题编号独占一格的表格行是一条「决策记录」：它写错了就是错了，别的行写对也盖不住
            if len(others) < len(cells) and j < 0.15:
                bad_row = True
        if bad_row or best < 0.15:
            flag.append(f"{q['id']}（相似度 {best:.2f}）" if not bad_row else q["id"])
    return flag


def _content_checks(repo: Path, ledger: dict, doc_key: str, lines: list[str], states: list[bool],
                    blocks: list[tuple[str, list[str], int]], items: list[Item]) -> None:
    """内容一致性对账。TDD 用例的出处无歧义，按「待确认 FAIL、已确认 WARN」；
    其余四项都要靠猜（术语别名、状态与码值、表与 ER、决策文本相似度），只 WARN。"""
    strict = "WARN" if ledger["docs"][doc_key]["status"] == "confirmed" else "FAIL"
    single = is_single_mode(ledger)

    bad = _tc_dangling(lines, states)
    if bad:
        items.append(Item(strict, "tc-section-dangling",
                          f"TDD 用例指向了本文档没有的章节：{'、'.join(bad)}",
                          "「对应设计章节」列填本文档里真实的 H2 / H3 标题，多个用「、」分隔"))

    aliases, gloss = _avoid_aliases(lines, states)
    if doc_key == "design" and not single:  # 详细设计沿用需求分析文档的术语表：别名同样不该复活
        try:
            a_path = repo / ledger["docs"]["analysis"]["path"]
            a_lines = a_path.read_text(encoding="utf-8").splitlines()
            aliases, _ = _avoid_aliases(a_lines, _fence_states(a_lines))
        except OSError:
            pass
    revived = sorted({a for a in aliases
                      if any(not states[k] and k not in gloss and a in lines[k] for k in range(len(lines)))})
    if revived:
        # 只 WARN：中文没有词边界，别名是常用词时（_Avoid_ 列了「价格」，而特性就叫「价格同步」）
        # 子串命中拦不住，真要拦就是把正常文档逼着改词
        items.append(Item("WARN", "glossary-avoid",
                          f"术语表列为 _Avoid_ 的别名又出现在正文里：{'、'.join(revived)}",
                          "一个概念只用术语表的规范词；别名只留在 _Avoid_ 行"))

    states_in_diagram, er_entities = set(), set()
    for lang, block, _ in blocks:
        if lang != "mermaid":
            continue
        mtype = _mermaid_type(block)
        if mtype == "statediagram":
            for raw in block:
                m = re.match(r"^\s*([^\s:]+?)\s*-->\s*([^\s:]+)", raw.strip())
                if m:
                    states_in_diagram |= {m.group(1), m.group(2)} - {"[*]"}
        elif mtype == "erdiagram":
            depth = 0  # 实体属性块 { … } 里的行（bigint id PK）不是实体
            for raw in block:
                s = raw.strip()
                if not s or s == "erDiagram":
                    continue
                if depth:
                    depth -= s == "}"
                    continue
                names = [w for w in s.split(":")[0].split() if re.fullmatch(r"[A-Za-z_]\w*", w)]
                er_entities.update(n.lower() for n in names)   # 关系行给出两个实体，实体块给出一个
                depth = s.endswith("{")
    enums = set()
    for n, line in enumerate(lines):
        cells = [c.strip("` ") for c in line.strip().strip("|").split("|")]
        if states[n] or not line.strip().startswith("|"):
            continue
        col = next((k for k, c in enumerate(cells) if "枚举名" in c), None)
        if col is not None and any("码值" in c for c in cells):
            for r in lines[n + 2:n + 200]:
                rc = [c.strip("` ") for c in r.strip().strip("|").split("|")]
                if not r.strip().startswith("|") or re.fullmatch(r"[\|\-\s:]+", r.strip()):
                    break
                if col < len(rc) and rc[col] not in ("—", "-", "—（预留）"):
                    enums.add(rc[col])
    if states_in_diagram and enums:
        orphans = sorted(states_in_diagram - enums)
        if orphans:
            items.append(Item("WARN", "state-code-mismatch",
                              f"状态图里的状态没出现在任何码值表的「枚举名」列：{'、'.join(orphans)}",
                              "状态机与码值表用同一批枚举名（coding-standards.md 码值规则 5）"))
    if er_entities:
        defined = {m.group(1).lower() for k in _section_body(lines, states, "数据库设计")
                   for m in [re.match(r"^\*\*(\w+)\*\*", lines[k].strip())] if m}
        lost = sorted(defined - er_entities)
        if lost:
            items.append(Item("WARN", "er-table-missing",
                              f"「数据库设计」里定义的表没出现在 erDiagram 里：{'、'.join(lost)}",
                              "表结构表格与 erDiagram 对齐：新表都要在图里出现"))

    fuzzy = _decision_fidelity(ledger, doc_key, single, lines, states)
    if fuzzy:
        items.append(Item("WARN", "decision-fidelity",
                          f"决策文本与台账答案几乎不重叠：{'、'.join(fuzzy)}",
                          "核对这几行是不是写成了推荐答案、或把用户的改推荐写反了"))


def check_doc(repo: Path, ledger: dict, doc_key: str, confirm_mode: bool = False) -> tuple[list[Item], set[str]]:
    """对单份文档跑检查项 ①~⑧（⑨⑩ 由 run_checks 汇总层处理）。

    - 围栏代码块内的标题/状态行不参与判定（防引用模板骨架欺骗门禁）；
    - confirm_mode=True 时 ⑦ 只要求存在围栏外状态行——confirm 将强制同步为
      Confirmed，Draft↔Confirmed 漂移由重跑 confirm 自愈（严格对账归 check）；
    - 返回 (items, 文中出现的 ADR 引用号集合)（run_checks 全局对账 c 用）。
    """
    items: list[Item] = []
    doc = ledger["docs"][doc_key]
    path = repo / doc["path"]

    if not path.is_file():
        items.append(Item("FAIL", "doc-missing", f"文档不存在：{doc['path']}",
                          "按 references/doc-templates.md 骨架创建文档（H1 下第二行写 状态: Draft）"))
        return items, set()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        items.append(Item("FAIL", "doc-read", f"文档读取失败（须 UTF-8）：{e}"))
        return items, set()
    lines = text.splitlines()
    states, blocks, unclosed = _parse_fences(lines)

    # ① 章节完整性（H2 精确标题，且非空；围栏内的标题不算——引用的模板骨架不是正文）
    headings = {}
    for i, line in enumerate(lines):
        if states[i]:
            continue
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            headings.setdefault(m.group(1), i)
    sec_items: list[Item] = []
    n_enabled = 0
    for s in ledger["manifest"]["sections"]:
        if s["doc"] != doc_key or not s["enabled"]:
            continue
        n_enabled += 1
        if s["title"] not in headings:
            sec_items.append(Item("FAIL", "section-missing",
                                  f"缺少章节「## {s['title']}」",
                                  "章节标题须与 manifest 完全一致（dd.py MANIFEST_DEFAULTS 为单一事实源）"))
            continue
        j = headings[s["title"]]
        # 章节边界只认围栏外的 H1/H2：H3+ 子标题及其内容都算本章节实体
        nxt = len(lines)
        for k in range(j + 1, len(lines)):
            if not states[k] and re.match(r"^#{1,2}\s", lines[k]):
                nxt = k
                break
        body, body_states = lines[j + 1:nxt], states[j + 1:nxt]
        if not "\n".join(body).strip():
            sec_items.append(Item("FAIL", "section-empty", f"章节「{s['title']}」为空",
                                  "补充内容；确不需要该章节时先 dd.py manifest --disable <id>"))
        elif not _has_substance(body, body_states):
            sec_items.append(Item("FAIL", "section-skeleton",
                                  f"章节「{s['title']}」只有模板指引或空表，没有实质内容",
                                  "照抄的括号说明不算内容；补齐实质内容，或确不需要时 dd.py manifest --disable <id>"))
    # 每个门都给结论：全过时发 PASS（SKILL.md 阶段 4 的逐项 PASS/FAIL/WARN）
    items.extend(sec_items or [Item("PASS", "sections-ok", f"启用章节全部齐全非空（{n_enabled} 项）")])

    # ② 代码围栏配平（与 _parse_fences 同口径：CommonMark 长度匹配，嵌套围栏不误报）
    if unclosed:
        items.append(Item("FAIL", "fence-imbalance",
                          f"存在未闭合的代码围栏（起始行 L{blocks[-1][2]}）", "补齐缺失的闭合围栏"))
    else:
        items.append(Item("PASS", "fence-ok", f"代码围栏配平（{len(blocks)} 个代码块）"))

    # ③④ 图类型白名单 + 复杂度（仅检顶层 mermaid 块）+ 非 mermaid 超长代码块 WARN（硬约束 5）
    mermaid_n = 0
    mm_items: list[Item] = []
    for lang, block, start_line in blocks:
        if lang != "mermaid":
            if len(block) > MAX_CODE_LINES:
                items.append(Item(
                    "WARN", "code-block-long",
                    f"第 L{start_line} 行起的代码块（{lang or '无语言标注'}）共 {len(block)} 行，超过 {MAX_CODE_LINES} 行上限",
                    "硬约束 5：文档不堆砌代码；接口用表格+一行签名，DB 用表结构+erDiagram，伪代码 ≤10 行",
                ))
            continue
        mermaid_n += 1
        t = _mermaid_type(block)
        if t is None:
            mm_items.append(Item("FAIL", "mermaid-empty", f"第 {mermaid_n} 张 mermaid 图为空"))
            continue
        if t not in MERMAID_ALLOWED:
            mm_items.append(Item("FAIL", "mermaid-type",
                                 f"第 {mermaid_n} 张图类型 `{t}` 不在白名单（flowchart/sequenceDiagram/classDiagram/stateDiagram/erDiagram）",
                                 "逻辑设计不用 mindmap/gantt/pie 等，按 references/mermaid-uml.md 改型"))
            continue
        shown = MERMAID_ALIAS.get(t, t)
        nodes, edges = _complexity(block, t)
        if nodes > MAX_NODES or edges > MAX_EDGES:
            mm_items.append(Item("WARN", "mermaid-complex",
                                 f"第 {mermaid_n} 张图（{shown}）粗估 {nodes} 节点/{edges} 边，超上限 {MAX_NODES}/{MAX_EDGES}",
                                 "拆分为多张图，每图只回答一个问题"))
    items.extend(mm_items)
    if mermaid_n and not any(i.level == "FAIL" for i in mm_items):
        items.append(Item("PASS", "mermaid-ok", f"{mermaid_n} 张 mermaid 图类型全部在白名单"))

    # ⑤ 未决/延期标记（全角/半角冒号等价）
    marker_items: list[Item] = []
    unresolved = UNRESOLVED_RE.findall(text)
    if unresolved:
        marker_items.append(Item("FAIL", "unresolved-marker",
                                 f"存在未决标记 {'、'.join(sorted(set(unresolved)))}",
                                 "未决问题必须先 q-answer 或裁剪出范围（写进 IN/OUT）"))
    doc_deferred = set(DEFERRED_RE.findall(text))
    if doc_key == "design":
        if doc_deferred:
            marker_items.append(Item("FAIL", "deferred-marker",
                                     f"设计文档不允许延期标记：{'、'.join(sorted(doc_deferred))}",
                                     "详细设计确认前延期问题必须答掉或裁剪出范围"))
    else:
        ledger_deferred = {q["id"] for q in ledger["questions"] if q["status"] == "deferred"}
        missing = ledger_deferred - doc_deferred
        dangling = doc_deferred - ledger_deferred
        if missing:
            marker_items.append(Item("FAIL", "deferred-reconcile",
                                     f"台账延期但文档未标注：{'、'.join(sorted(missing))}",
                                     "在「未决与延期」节逐条 [延期:Qxxx] 标注"))
        if dangling:
            marker_items.append(Item("FAIL", "deferred-reconcile",
                                     f"文档延期标记在台账中不存在或非延期：{'、'.join(sorted(dangling))}",
                                     "标记必须与台账 deferred 集合一一对应"))
    items.extend(marker_items or [Item("PASS", "markers-ok", "未决/延期标记与台账对账一致")])

    # ⑤b 决策对账：台账里每个已答问题都要在对应文档里出现——用户拍过的板不能在交付物里丢
    #     （需求问题 → 需求分析文档的决策表；设计问题 → 详细设计文档的决策与 ADR 索引；
    #     single 模式只有设计文档，已答问题全归它）。待确认文档缺了就 FAIL；
    #     已 confirmed 的只 WARN（含旧台账存量，要改它得先 reopen）
    stage_want = None if is_single_mode(ledger) else ("design" if doc_key == "design" else "requirements")
    decided = [q["id"] for q in ledger["questions"]
               if q["status"] == "answered" and stage_want in (None, q.get("stage", "requirements"))]
    lost = [qid for qid in decided
            if not re.search(rf"(?<![A-Za-z0-9]){re.escape(qid)}(?![A-Za-z0-9])", text)]
    if lost:
        items.append(Item("WARN" if doc["status"] == "confirmed" else "FAIL", "decision-coverage",
                          f"已答问题未在文档中出现：{'、'.join(lost)}",
                          "台账里每个已答问题都要落进对应文档（需求分析文档的决策表 / 详细设计文档的决策与 ADR 索引）"))
    elif decided:
        items.append(Item("PASS", "decision-coverage-ok", f"已答问题均已在文档出现（{len(decided)} 项）"))
    # 反向：文档里出现的问题编号必须来自台账——凭空写出的决策行等于替用户做了决定
    phantom = sorted(set(re.findall(r"Q\d{3,}", text)) - {q["id"] for q in ledger["questions"]})
    if phantom:
        items.append(Item("WARN" if doc["status"] == "confirmed" else "FAIL", "decision-dangling",
                          f"文档引用了台账里不存在的问题：{'、'.join(phantom)}",
                          "问题编号只能来自 dd.py q-add；删掉编造的行，或先把问题补录进台账"))
    _content_checks(repo, ledger, doc_key, lines, states, blocks, items)

    # ⑥ 占位符（词边界：等待定时 / TODOS 等正常文本不误伤）
    ph_hits = [w for w, pat in zip(PLACEHOLDERS, PLACEHOLDER_RES) if pat.search(text)]
    if ph_hits:
        items.append(Item("FAIL", "placeholder",
                          f"存在占位符残留：{'、'.join(ph_hits)}",
                          "所有占位符（含模板省略号 ……）替换为具体内容后才能确认"))
    else:
        items.append(Item("PASS", "placeholder-ok", "无占位符残留"))

    # ⑦ 状态行与台账一致（只认围栏外状态行）
    expect = "Confirmed" if doc["status"] == "confirmed" else "Draft"
    idx = _find_status_line(lines, states)
    if idx is None:
        items.append(Item("FAIL", "status-line", f"缺少状态行（H1 下应有 `状态: {expect}`）"))
    else:
        val = STATUS_LINE_RE.match(lines[idx]).group(1)
        if confirm_mode:
            items.append(Item("PASS", "status-ok", f"状态行存在（{val}），confirm 将同步为 Confirmed"))
        elif val != expect:
            items.append(Item("FAIL", "status-line",
                              f"状态行为 {val}，台账为 {doc['status']}（期望 {expect}）",
                              "状态行只能随 confirm 流转，勿手改漂移；确认意图仍在时重跑 confirm 可自愈同步"))
        else:
            items.append(Item("PASS", "status-ok", f"状态行 {val} 与台账一致"))

    # ⑦b 已确认文档的正文不得再变（硬约束 2 的脚本把关）：confirm 记指纹，改了只能 reopen 后重新确认
    if doc["status"] == "confirmed":
        if not doc.get("sha256"):
            items.append(Item("WARN", "fingerprint-missing",
                              "文档已 confirmed 但台账没有内容指纹（旧台账）",
                              "reopen 后重新 confirm 起受保护"))
        elif _content_fingerprint(lines) != doc["sha256"]:
            items.append(Item("FAIL", "confirmed-drift", "文档在 confirmed 之后被修改（内容指纹不符）",
                              f"已确认文档只能经 dd.py reopen --doc {doc_key} --reason \"<原因>\" "
                              "解除锁定后修订，再重走 check + confirm"))
        else:
            items.append(Item("PASS", "content-ok", "正文与确认时一致（内容指纹）"))

    # ⑧ ADR 对账（b：文档引用→文件存在；a/c 在 run_checks 汇总层做全局对账）
    adr_files = scan_adr_files(repo, ledger)
    refs = set(ADR_REF_RE.findall(text))
    ref_bad = [num for num in sorted(refs) if num not in adr_files]
    for num in ref_bad:
        items.append(Item("FAIL", "adr-ref",
                          f"文档引用 ADR-{num} 但 {ledger['adrs_dir']}/{num}-*.md 不存在",
                          "按分配路径补写 ADR 文件（references/doc-templates.md 的 ADR 模板）"))
    if not ref_bad:
        items.append(Item("PASS", "adr-ref-ok", f"文档 ADR 引用均有对应文件（{len(refs)} 处）"))

    if doc_key == "design":
        items.extend(_check_net_calls(lines, states, headings, blocks, ledger))
        if mermaid_n == 0 and any(
                s["doc"] == "design" and s["id"] == "core-logic" and s["enabled"]
                for s in ledger["manifest"]["sections"]):
            items.append(Item("WARN", "mermaid-none",
                              "设计文档没有任何 mermaid 图", "复杂逻辑应以图表达（硬约束 5）"))
    return items, refs


LAST_ITEMS: list = []  # 最近一次 run_checks 的门禁项（--json 用；每个进程从空开始）


def run_checks(repo: Path, ledger: dict, which: str,
               confirm_doc: str | None = None) -> tuple[list[Item], bool]:
    """跑门禁。which: analysis|design|all（full 模式下 design 含 analysis 复检——确认后
    劣化的分析文档必须挡住 design 确认与 finish；single 模式只检 design）。返回 (items, has_fail)。

    confirm_doc：正在 confirm 的文档键——该文档的 ⑦ 状态行检查放宽为
    「存在即可」（confirm 会强制同步），其余文档仍严格对账。
    """
    items: list[Item] = []
    single = is_single_mode(ledger)
    if single:
        docs = ["design"]
    else:
        docs = ["analysis", "design"] if which in ("all", "design") else [which]
    stats = question_stats(ledger)

    refs_union: set[str] = set()
    for dk in docs:
        doc_items, refs = check_doc(repo, ledger, dk, confirm_mode=(dk == confirm_doc))
        for i in doc_items:
            i.doc = dk
        items.extend(doc_items)
        refs_union |= refs
        # ⑨⑩ 前置
        n_before = len(items)
        if dk == "analysis" and which in ("analysis", "all"):
            if stats["open"] > 0:
                items.append(Item("FAIL", "open-questions",
                                  f"台账还有 {stats['open']} 个 open 问题",
                                  "frontier 清零（全部 q-answer / --defer / --drop）后才能确认分析文档"))
            else:
                items.append(Item("PASS", "open-ok", "台账 open 问题已清零"))
        if dk == "design":
            prereq_ok = True
            if not single and ledger["docs"]["analysis"]["status"] != "confirmed":
                items.append(Item("FAIL", "design-prereq",
                                  "分析文档尚未 confirmed",
                                  "先 check+confirm analysis，再 phase design-grilling 完成设计拷问后 phase design-doc"))
                prereq_ok = False
            if not single and ledger["phase"] not in ("design-doc", "done"):
                # 堵死后门：不经 phase design-doc（防空过守卫所在）直接 confirm 设计文档
                items.append(Item("FAIL", "design-grilling",
                                  f"设计文档门禁要求 phase 为 design-doc（当前 {ledger['phase']}）",
                                  "设计拷问完成并经用户确认后 dd.py phase design-doc（零新增设计问题带 --reason）"))
                prereq_ok = False
            if stats["open"] > 0 or stats["deferred"] > 0:
                items.append(Item("FAIL", "design-prereq",
                                  f"设计确认要求台账零 open 零 deferred（当前 open={stats['open']} deferred={stats['deferred']}）",
                                  "延期问题要么答掉（q-answer），要么裁剪掉（q-answer --drop --reason）"))
                prereq_ok = False
            if prereq_ok:
                ok_msg = ("前置满足：单文档模式、台账零 open 零 deferred" if single
                          else "前置满足：analysis 已确认、台账零 open 零 deferred")
                items.append(Item("PASS", "prereq-ok", ok_msg))
        for i in items[n_before:]:
            i.doc = dk

    # 未被检文档的 ADR 引用并入（全局对账 c 的口径是「任何决策表」）
    active_doc_keys = ("design",) if single else ("analysis", "design")
    for dk in active_doc_keys:
        if dk in docs:
            continue
        p = repo / ledger["docs"][dk]["path"]
        if p.is_file():
            try:
                refs_union |= set(ADR_REF_RE.findall(p.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError):
                pass

    # ⑧ 全局对账（不依赖 which，对台账里分配过的 ADR 负责；编号从文件名锚定解析，
    # 目录名里的年份片段（如 docs/2024-adr/0001-x.md）不得冒充编号）
    adr_audited = 0
    adr_audit_ok = True
    for q in ledger["questions"]:
        adr = q.get("adr") or {}
        if adr.get("needed") and q["status"] == "answered":
            adr_audited += 1
            p = repo / adr.get("path", "")
            num_m = ADR_FILE_RE.match(Path(adr.get("path", "")).name)
            if not p.is_file():
                items.append(Item("FAIL", "adr-file",
                                  f"{q['id']} 分配了 ADR 但文件不存在：{adr.get('path')}",
                                  "按 references/doc-templates.md 的 ADR 模板立即补写"))
                adr_audit_ok = False
            elif num_m and num_m.group(1) not in refs_union:
                items.append(Item("FAIL", "adr-ref",
                                  f"ADR-{num_m.group(1)}（{q['id']}）未被任何决策表引用",
                                  "在分析或设计文档的决策表/ADR 索引中补 ADR-NNNN 引用"))
                adr_audit_ok = False
    if adr_audited and adr_audit_ok:
        items.append(Item("PASS", "adr-audit-ok",
                          f"ADR 对账通过（{adr_audited} 项分配：文件存在且被引用）"))
    global LAST_ITEMS
    LAST_ITEMS = items
    has_fail = any(i.level == "FAIL" for i in items)
    return items, has_fail


def render_items(items: list[Item], label: bool = False) -> None:
    """label=True 时每行带上所属文档（[analysis] / [design]）——两份文档一起检时，分得清哪条是哪份的。"""
    for i in items:
        prefix = f"[{i.doc}] " if label and i.doc else ""
        line = f"{prefix}[{i.level}] {i.code}: {i.msg}"
        if i.hint:
            line += f"\n{' ' * len(prefix)}       ↳ {i.hint}"
        print(line)
