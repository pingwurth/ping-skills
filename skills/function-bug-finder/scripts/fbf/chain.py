"""调用链与文件清单: 校验链路测绘结果、冻结文件清单(内容哈希)、漂移探测、函数源码。

文件清单(chain.files)是整场运行的阅读范围: {仓库相对路径: {roles, lines, sha256,
reason}}。它由 chain 提交冻结, 之后只能追加(审查项/候选可以追加文件, 须带理由)。
运行动辄数小时, 被审仓库可能在此期间变化 —— 每次 resume/submit 重算哈希, 锚点
文件变了要问用户, 其余文件变了标出并把它上面的候选标 stale。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import config
from .locate import EXT_FAMILY, compile_matchers, split_lines
from .words import mask_banned

ROLES = ("entry", "caller", "anchor", "callee", "sibling", "class-member", "leaf", "other")
# 函数体以收尾花括号结束、与声明行对齐的语言族; 其余(Python/Ruby)靠缩进判断函数体到哪结束
BRACE_FAMILIES = ("jvm", "js", "go", "rust", "php")
WHERE_ANCHOR, WHERE_CLASS, WHERE_CHAIN, WHERE_OUTSIDE = "anchor", "class", "chain", "outside"

_line_cache: dict = {}


# --------------------------------------------------------------------------- #
# 路径与文件读取
# --------------------------------------------------------------------------- #
def norm_rel(path: object, root: Path) -> str:
    """仓库相对路径(正斜杠)。绝对路径必须落在仓库内, 相对路径不得逃出仓库(经仓库内的软链逃出去的同样算)。"""
    text = str(path or "").strip()
    if not text:
        raise ValueError("路径为空")
    text = text.replace("\\", "/")
    candidate = Path(text)
    if candidate.is_absolute():
        try:
            text = candidate.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            raise ValueError(f"路径不在被审仓库内: {path}")
    while text.startswith("./"):
        text = text[2:]
    parts = text.split("/")
    if any(part == ".." for part in parts):
        raise ValueError(f"路径逃出被审仓库: {path}")
    if not parts or not text:
        raise ValueError("路径为空")
    if root is not None and not (root / text).resolve().is_relative_to(root.resolve()):
        raise ValueError(f"路径经软链逃出被审仓库: {path}")
    return text


def sha256_file(path: Path) -> str:
    """文件内容哈希; 不存在或不可读返回空串。"""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def file_lines(path: Path) -> list:
    """按行读取(utf-8, 容错解码); 不存在/二进制/过大返回空列表。

    行按 LF 数(locate.split_lines), 与定位得到的锚点行号同一口径。
    结果按 (路径, mtime, 大小) 缓存 —— 同一进程内文件被改写后不会读到旧行。
    """
    try:
        stat = path.stat()
    except OSError:
        return []
    if stat.st_size > _MAX_READ_BYTES:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key in _line_cache:
        return _line_cache[key]
    try:
        data = path.read_bytes()
    except OSError:
        return []
    if b"\0" in data[:8192]:
        _line_cache[key] = []
        return []
    lines = split_lines(data.decode("utf-8", errors="replace"))
    _line_cache[key] = lines
    return lines


def line_count(path: Path) -> int:
    return len(file_lines(path))


_MAX_READ_BYTES = 8 * 1024 * 1024


def line_limit(path: Path) -> int | None:
    """文件的行数上限。超过 _MAX_READ_BYTES 的文件读不成行, 返回 None —— 行号无从核对,
    调用方不设上限(压缩包、vendor 产物里也会有调用链节点, 不能因为文件大就永远拒收)。"""
    try:
        if path.stat().st_size > _MAX_READ_BYTES:
            return None
    except OSError:
        return 0
    return len(file_lines(path))


def line_ok(path: Path, line: object) -> bool:
    """行号是否落在文件内(空文件按 1 行算); 读不成行的超大文件只要求是正整数。"""
    if not _is_int(line) or line < 1:
        return False
    limit = line_limit(path)
    return limit is None or line <= max(1, limit)


# --------------------------------------------------------------------------- #
# chain 提交: 校验与应用
# --------------------------------------------------------------------------- #
def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip())


def _str_list(value: object, where: str, limit: int, errors: list) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append(f"{where} 必须是数组")
        return []
    if len(value) > 30:
        errors.append(f"{where} 条数超上限 30")
    out = []
    for i, item in enumerate(value[:30]):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{where}[{i}] 必须是非空字符串")
            continue
        if len(item) > config.MAX_LIST_NOTE_CHARS * 2:
            errors.append(f"{where}[{i}] 长度超上限 {config.MAX_LIST_NOTE_CHARS * 2}")
            continue
        out.append(item.strip())
    return out


def validate_chain(state, data: object, root: Path) -> list:
    """chain 提交校验; 返回错误列表(空 = 通过)。不修改 state。"""
    if not isinstance(data, dict):
        return ["chain 提交必须是 JSON 对象"]
    errors: list = []
    anchor = state.anchor or {}
    anchor_file = anchor.get("file") or ""
    anchor_line = anchor.get("line") or 0
    total = line_limit(root / anchor_file)

    rng = data.get("anchor_range")
    if not isinstance(rng, dict) or not _is_int(rng.get("start")) or not _is_int(rng.get("end")):
        errors.append("anchor_range 必须是 {start: 整数, end: 整数}")
    else:
        start, end = rng["start"], rng["end"]
        if not (1 <= start <= anchor_line <= end):
            errors.append(f"anchor_range 的 start..end 必须包住锚点行 {anchor_line}(收到 {start}..{end})")
        elif total and end > total:
            errors.append(f"anchor_range.end={end} 超过文件行数 {total}")
        else:
            lines = file_lines(root / anchor_file)
            head = "\n".join(lines[start - 1:min(start + 2, end)])
            name = anchor.get("name") or ""
            if name and not re.search(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])", head):
                errors.append(f"anchor_range 起始 {start} 行附近找不到函数名 {name} —— 行范围必须从函数声明行开始")
            def indent(text: str) -> int:
                return len(text) - len(text.lstrip())

            if start < end <= len(lines):
                family = EXT_FAMILY.get(Path(anchor_file).suffix.lower(), "")
                if family in BRACE_FAMILIES:
                    if indent(lines[end - 1]) > indent(lines[start - 1]):
                        errors.append("anchor_range.end 行的缩进比起始行更深 —— 范围应停在函数体的收尾花括号那一行")
                else:
                    # 没有花括号: 函数体之后第一条非空行必须回到声明行的缩进或更浅
                    following = next((text for text in lines[end:] if text.strip()), "")
                    if following and indent(following) > indent(lines[start - 1]):
                        errors.append("anchor_range.end 之后还有缩进更深的行 —— 范围没有到函数体结束")

    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary 必须是非空字符串(3-8 行链路摘要)")
    elif len(summary) > 4000:
        errors.append("summary 长度超上限 4000")

    nodes = data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        errors.append("nodes 必须是非空数组")
        nodes = []
    elif len(nodes) > config.MAX_NODES:
        errors.append(f"nodes 条数超上限 {config.MAX_NODES}")
        nodes = nodes[:config.MAX_NODES]
    labels: set = set()
    anchors = 0
    for i, node in enumerate(nodes):
        where = f"nodes[{i}]"
        if not isinstance(node, dict):
            errors.append(f"{where} 必须是对象")
            continue
        label = node.get("label")
        if not isinstance(label, str) or not label.strip():
            errors.append(f"{where}.label 必须是非空字符串")
            label = ""
        label = label.strip()
        if label and len(label) > 160:
            errors.append(f"{where}.label 长度超上限 160")
        elif label and label in labels:
            errors.append(f"{where}.label 重复: {label}")
        elif label:
            labels.add(label)
        note = node.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > 600):
            errors.append(f"{where}.note 必须是不超过 600 字的字符串")
        depth = node.get("depth")
        if depth is not None and (not _is_int(depth) or not 0 <= depth <= 20):
            errors.append(f"{where}.depth 必须是 0 到 20 的整数(省略表示未知)")
        try:
            rel = norm_rel(node.get("file"), root)
        except ValueError as exc:
            errors.append(f"{where}.file {exc}")
            continue
        if not (root / rel).is_file():
            errors.append(f"{where}.file 在被审仓库中不存在: {rel}")
            continue
        if node.get("role") not in ROLES:
            errors.append(f"{where}.role 必须是 {'/'.join(ROLES)} 之一")
        line = node.get("line", 1)
        if not line_ok(root / rel, line):
            errors.append(f"{where}.line 必须是不超过文件行数的正整数(超过 8 MiB 的文件不核对行号)")
        if node.get("role") == "anchor" and rel == anchor_file:
            anchors += 1
    if nodes and anchors != 1:      # 「恰有一个」: 两个节点都自称锚点, 之后的提示词与报告里就有两个目标函数
        errors.append(f"nodes 里必须恰有一个 role=anchor、file 为锚点文件的节点({anchor_file}), 收到 {anchors} 个")

    edges = data.get("edges")
    if edges is None:
        edges = []
    if not isinstance(edges, list):
        errors.append("edges 必须是数组")
        edges = []
    elif len(edges) > config.MAX_EDGES:
        errors.append(f"edges 条数超上限 {config.MAX_EDGES}")
        edges = edges[:config.MAX_EDGES]
    for i, edge in enumerate(edges):
        where = f"edges[{i}]"
        if not isinstance(edge, dict):
            errors.append(f"{where} 必须是对象")
            continue
        for key in ("from", "to"):
            value = edge.get(key)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{where}.{key} 必须是非空字符串")
            elif labels and value.strip() not in labels:
                errors.append(f"{where}.{key} 引用了 nodes 里没有的 label: {value.strip()}")
        kind = edge.get("kind")
        if kind is not None and (not isinstance(kind, str) or not kind.strip() or len(kind) > 40):
            errors.append(f"{where}.kind 必须是不超过 40 字的非空字符串")

    _str_list(data.get("depth_limited"), "depth_limited", 30, errors)
    _str_list(data.get("unresolved"), "unresolved", 30, errors)
    tech = data.get("tech")
    if tech is not None and not isinstance(tech, list):
        errors.append("tech 必须是数组")
    return errors


def apply_chain(state, data: dict, root: Path) -> str:
    """把通过校验的 chain 提交落进 state(锚点行范围 + 链路 + 冻结的文件清单)。"""
    anchor = state.anchor
    anchor["range"] = {"start": data["anchor_range"]["start"], "end": data["anchor_range"]["end"]}
    anchor.pop("range_stale", None)        # chain 是对着当前内容测绘的: 落账后行范围以它为准, 不再是「重估」
    nodes = []
    for node in data.get("nodes") or []:
        rel = norm_rel(node.get("file"), root)
        nodes.append({"label": str(node["label"]).strip(), "file": rel,
                      "line": node.get("line", 1), "role": node.get("role"),
                      "depth": node.get("depth"), "note": str(node.get("note") or "").strip()[:600]})
    # 端点与节点标签同样 strip: 同一份数据只有一种归一化
    edges = [{"from": str(e.get("from")).strip(), "to": str(e.get("to")).strip(),
              "kind": str(e.get("kind") or "call").strip()[:40]}
             for e in (data.get("edges") or [])]
    state.chain = {
        "summary": data["summary"].strip(),
        "nodes": nodes, "edges": edges,
        "depth_limited": [str(x) for x in (data.get("depth_limited") or [])[:30]],
        "unresolved": [str(x) for x in (data.get("unresolved") or [])[:30]],
        "tech": merge_tech([], data.get("tech")),
        "files": {},
    }
    add_file(state, root, anchor["file"], "anchor", "目标函数所在文件")
    for node in nodes:
        add_file(state, root, node["file"], node["role"], node["note"], quiet=True)
    return (f"链路 {len(nodes)} 个节点 / {len(edges)} 条边 / {len(state.chain['files'])} 个文件; "
            f"函数体 {anchor['range']['start']}-{anchor['range']['end']} 行")


def add_file(state, root: Path, rel: str, role: str, reason: str = "", quiet: bool = False) -> bool:
    """向文件清单追加(或补角色)。返回是否新增了文件。"""
    files = state.chain.setdefault("files", {})
    path = root / rel
    entry = files.get(rel)
    created = entry is None
    if created:
        entry = {"roles": [], "lines": line_count(path), "sha256": sha256_file(path),
                 "reason": "", "missing": False}
        files[rel] = entry
    if role and role not in entry["roles"]:
        entry["roles"].append(role)
    if reason and not entry.get("reason"):
        entry["reason"] = reason[:config.MAX_LIST_NOTE_CHARS]
    elif reason and not quiet:
        entry["reason"] = (entry.get("reason") + "；" + reason)[:config.MAX_LIST_NOTE_CHARS]
    entry["lines"] = line_count(path)
    return created


def merge_tech(existing: list, hints) -> list:
    """技术线索按归一化名字去重合并。"""
    out = list(existing)
    seen = {t["name"] for t in out}
    for hint in hints or []:
        if not isinstance(hint, dict):
            continue
        name = str(hint.get("name") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name[:60], "where": str(hint.get("where") or "")[:200]})
    return out


# --------------------------------------------------------------------------- #
# 漂移
# --------------------------------------------------------------------------- #
def check_drift(state, root: Path) -> list:
    """返回内容哈希与冻结时不同的文件(含已删除的)。"""
    changed = []
    for rel, info in (state.chain or {}).get("files", {}).items():
        if sha256_file(root / rel) != info.get("sha256"):
            changed.append(rel)
    return sorted(changed)


def acknowledge_drift(state, root: Path, changed: list) -> None:
    """记录漂移、把哈希更新为当前值, 并把这些文件上的候选标 stale。"""
    if not changed:
        return
    files = state.chain.setdefault("files", {})
    for rel in changed:
        if state.phase == "chain" and rel == (state.anchor or {}).get("file"):
            state.anchor["sha256"] = sha256_file(root / rel)     # 清单冻结前: 锚点文件的基线哈希记在锚点上
            continue
        info = files.setdefault(rel, {"roles": [], "reason": ""})
        info["sha256"] = sha256_file(root / rel)
        info["lines"] = line_count(root / rel)
        info["missing"] = not (root / rel).is_file()
    record = state.drift.setdefault("files", [])
    for rel in changed:
        if not any(item.get("path") == rel for item in record):
            record.append({"path": rel, "at_phase": state.phase})
    for cand in state.candidates:
        if cand.get("file") in changed:
            cand["stale"] = True
    state.drift["note"] = (f"{len(record)} 个被审文件在调用链测绘之前变更过, 已按新内容重新测绘"
                           if state.phase == "chain"
                           else f"{len(record)} 个被审文件在运行期间变更过, 其上的候选已标记待复核")
    if (state.anchor or {}).get("file") in changed:
        refresh_anchor(state, root)


def estimate_range(lines: list, start: int, family: str) -> int:
    """按语法估函数体的收尾行: 花括号语言停在第一条缩进回到声明行、以收尾括号开头的行;
    没有花括号的语言停在第一条缩进回到声明行的非空行。声明行自带收尾(单行函数、抽象方法)
    就到声明行为止; 找不到就到文件末尾。"""
    first = lines[start - 1]
    if family in BRACE_FAMILIES:
        opened, closed = first.count("{"), first.count("}")
        if opened == closed and (opened or first.rstrip().endswith(";")):
            return start                      # 声明行自己就收了尾: 单行函数、抽象方法
    base = _indent(lines[start - 1])
    for number in range(start + 1, len(lines) + 1):
        text = lines[number - 1]
        if not text.strip() or _indent(text) > base:
            continue
        if family not in BRACE_FAMILIES or text.strip().startswith(("}", ")", "]")):
            return number
    return len(lines)


def decl_hits(state, root: Path) -> list:
    """锚点文件里现在匹配目标函数声明的行号(只读; 文件不存在或语言不认识返回空列表)。"""
    anchor = state.anchor or {}
    name, rel = anchor.get("name") or "", anchor.get("file") or ""
    family = EXT_FAMILY.get(Path(rel).suffix.lower(), "")
    if not name or not family:
        return []
    is_decl = compile_matchers(family, name)
    return [number for number, line in enumerate(file_lines(root / rel), 1) if is_decl(line)]


def refresh_anchor(state, root: Path) -> bool:
    """锚点文件变更后: 按函数名重新找声明行, 并按语法重估函数体行范围(标 range_stale)。

    旧范围对着新文件会切出别的代码 —— 之后的每份提示词都用它, 所以不能原样保留。
    返回是否还找得到声明; 找不到就清掉范围。
    """
    anchor = state.anchor
    anchor["range_stale"] = True
    rel = anchor.get("file") or ""
    family = EXT_FAMILY.get(Path(rel).suffix.lower(), "")
    lines = file_lines(root / rel)
    hits = decl_hits(state, root)
    if not hits:
        anchor["range"], anchor["missing"] = {}, True
        return False
    anchor.pop("missing", None)
    old = anchor.get("line") or hits[0]
    start = min(hits, key=lambda number: (abs(number - old), number))
    top = start
    if family == "python":          # 紧贴声明上方的装饰器行算进范围(锚点行仍是 def 行)
        while top > 1 and lines[top - 2].strip().startswith("@") \
                and _indent(lines[top - 2]) == _indent(lines[start - 1]):
            top -= 1
    anchor["line"], anchor["range"] = start, {"start": top, "end": estimate_range(lines, start, family)}
    return True


# --------------------------------------------------------------------------- #
# 提示词素材
# --------------------------------------------------------------------------- #
def function_source(state, root: Path) -> str:
    """带行号的目标函数源码 + 截断说明(报告用)。"""
    body, note = source_lines(state, root)
    return body + ("\n" + note if note else "")


def source_lines(state, root: Path) -> tuple:
    """(带行号的目标函数源码, 截断说明或空串); 行范围未定时只给锚点行附近 ±25 行。"""
    anchor = state.anchor or {}
    lines = file_lines(root / (anchor.get("file") or ""))
    rng = anchor.get("range") or {}
    if rng:
        start, end = rng["start"], rng["end"]
    else:
        start = max(1, (anchor.get("line") or 1) - 25)
        end = min(len(lines), start + 50)
    width = max(4, len(str(end)))
    note = ""
    if end - start + 1 > config.MAX_SOURCE_LINES:
        note = f"… 函数共 {end - start + 1} 行，这里只列出前 {config.MAX_SOURCE_LINES} 行，其余请直接读文件"
        end = start + config.MAX_SOURCE_LINES - 1
    body = "\n".join(f"{number:>{width}} │ {text}" for number, text in
                     enumerate(lines[start - 1:end], start))
    return mask_banned(body), note


def language_of(state) -> str:
    anchor = state.anchor or {}
    return EXT_FAMILY.get(Path(anchor.get("file") or "").suffix.lower(), "text")


def where(state, cand: dict) -> str:
    """候选位置相对目标函数的关系: 函数体内 / 所在类 / 调用链上 / 清单外。"""
    anchor = state.anchor or {}
    rng = anchor.get("range") or {}
    file = cand.get("file")
    line = cand.get("line") or 0
    if file == anchor.get("file"):
        if rng and rng["start"] <= line <= rng["end"]:
            return WHERE_ANCHOR
        return WHERE_CLASS
    if file in (state.chain or {}).get("files", {}):
        return WHERE_CHAIN
    return WHERE_OUTSIDE
