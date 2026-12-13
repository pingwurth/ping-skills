"""网络调用对账：解析「网络调用清单」表与 sequenceDiagram 参与方，
清单 ⊆ 时序图、时序图里的中间件 ⊆ 清单，两个方向都对。"""
from __future__ import annotations

import re

from .ledger import Item, MANIFEST_DEFAULTS, _mermaid_type


SEQ_PARTICIPANT_RE = re.compile(r"^(?:participant|actor)\s+(\S+)(?:\s+as\s+(.+))?$", re.I)
SEQ_ARROW_RE = re.compile(r"^([^\s:<>\-]+)\s*(?:--?>>|--?>|--?x|--?\))\s*[+-]?([^\s:]+)\s*:")
NET_CALL_HINT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(Redis|Kafka|RocketMQ|RabbitMQ|Feign|gRPC|Elasticsearch|MySQL|PostgreSQL|MongoDB"
    r"|ClickHouse|MinIO)(?![A-Za-z0-9_])", re.I)  # ASCII 边界：紧贴汉字的「发送Kafka消息」也要认


def _parse_net_call_table(section_lines: list[str], section_states: list[bool]) -> tuple[list[tuple[str, str]], bool]:
    """解析「核心逻辑说明」中的网络调用清单表，返回 ([(target, kind_lower), ...], explicit_none)。"""
    explicit_none = False
    entries: list[tuple[str, str]] = []
    i, n = 0, len(section_lines)
    while i < n:
        if section_states[i]:
            i += 1
            continue
        s = section_lines[i].strip()
        if "无网络调用" in s:
            explicit_none = True
        if s.startswith("|") and "目标" in s and "类型" in s and i + 1 < n:
            sep = section_lines[i + 1].strip()
            if sep.startswith("|") and re.fullmatch(r"[\|\-\s:]+", sep):
                headers = [c.strip() for c in s.strip("|").split("|")]
                t_idx = next((k for k, h in enumerate(headers) if "目标" in h), None)
                k_idx = next((k for k, h in enumerate(headers) if "类型" in h), None)
                i += 2
                while i < n and not section_states[i]:
                    row = section_lines[i].strip()
                    if not row.startswith("|"):
                        break
                    cols = [c.strip() for c in row.strip("|").split("|")]
                    if t_idx is not None and k_idx is not None and max(t_idx, k_idx) < len(cols):
                        target = cols[t_idx].strip("` ")
                        kind = cols[k_idx].strip("` ").lower()
                        if target and target != "-" and target != "—":
                            entries.append((target, kind))
                    i += 1
                continue
        i += 1
    return entries, explicit_none


def _extract_seq_interactions(blocks: list[tuple[str, list[str], int]]) -> tuple[set[str], set[str], dict[str, str]]:
    """提取所有 sequenceDiagram 的参与方：返回 (active, declared, names)。

    active  ：有真实调用箭头的参与方（id 与别名都算，箭头写哪一边都行）；
    declared：显式 participant/actor 声明过的；
    names   ：跨图的 id↔别名映射（小写）。
    """
    active: set[str] = set()
    declared: set[str] = set()
    names: dict[str, str] = {}  # id↔别名双向映射：箭头写哪一边都算该参与方有调用
    for lang, block, _ in blocks:
        if lang != "mermaid" or _mermaid_type(block) != "sequencediagram":
            continue
        touched_ids: set[str] = set()
        for raw in block:
            s = raw.strip()
            if not s or s.startswith("%%"):
                continue
            pm = SEQ_PARTICIPANT_RE.match(s)
            if pm:
                pid = pm.group(1).strip().lower()
                alias = (pm.group(2) or "").strip().lower()
                declared.add(pid)
                if alias:
                    names[pid] = alias
                    names.setdefault(alias, pid)
                    declared.add(alias)
                continue
            am = SEQ_ARROW_RE.match(s)
            if am:
                touched_ids.add(am.group(1).strip().lower())
                touched_ids.add(am.group(2).strip().lower())
        for pid in touched_ids:
            active.add(pid)
            active.add(names.get(pid, pid))
    return active, declared, names


def _check_net_calls(lines: list[str], states: list[bool], headings: dict[str, int],
                     blocks: list[tuple[str, list[str], int]], ledger: dict) -> list[Item]:
    """设计文档网络调用清单 ↔ mermaid 图双向覆盖硬门禁：清单里每一项都要在 sequenceDiagram 里有真实调用，
    图里出现的中间件也都要在清单里。"""
    enabled = {s["id"] for s in ledger["manifest"]["sections"] if s["doc"] == "design" and s["enabled"]}
    if "core-logic" not in enabled:
        return []
    core_title = next((t for d, sid, t, _ in MANIFEST_DEFAULTS if d == "design" and sid == "core-logic"), "核心逻辑说明")
    if core_title not in headings:
        return []
    start = headings[core_title] + 1
    end = len(lines)
    for k in range(start, len(lines)):
        if not states[k] and re.match(r"^#{1,2}\s", lines[k]):
            end = k
            break

    entries, explicit_none = _parse_net_call_table(lines[start:end], states[start:end])
    db_on, cache_on = "db" in enabled, "cache" in enabled
    if not entries:
        # 没有清单也要过反向对账：声明「无网络调用」却在图里画了 Kafka，是自相矛盾，不能直接放行
        stray = [i for i in _unlisted_items(lines, blocks, entries) if i.level == "FAIL"]
        if explicit_none and not db_on and not cache_on:
            if stray:
                stray[0].msg = "声明了无网络调用，mermaid 图里却出现了中间件：" + stray[0].msg.split("中间件", 1)[-1]
                return stray
            return [Item("PASS", "net-call-ok", "已声明无网络调用且未启用数据库/缓存章节")]
        need = "、".join([x for x, on in (("数据库", db_on), ("缓存", cache_on)) if on])
        extra = f"（当前已启用{need}章节）" if need else ""
        return [Item("FAIL", "net-call-table",
                     f"「{core_title}」缺少有效的「网络调用清单」表{extra}",
                     "按 references/doc-templates.md 补齐 ### 网络调用清单 表（含 目标/类型 列）；纯本地无网络调用且停用 db/cache 时写明「无网络调用」"),
                *stray]

    out: list[Item] = []
    # 类型列宽认：DB / Database / MySQL / 数据库、Cache / Redis 都算——提示语说「补充 Cache/Redis 目标」，
    # 匹配口径得跟上，否则照提示补了还 FAIL
    kinds = [k.lower() for _, k in entries]
    if db_on and not any(w in k for k in kinds
                         for w in ("db", "database", "数据库", "mysql", "postgres", "oracle")):
        out.append(Item("FAIL", "net-call-db",
                        "已启用「数据库设计」但网络调用清单缺少 DB 类型条目",
                        "在 ### 网络调用清单 补充 DB 目标并在 sequenceDiagram 中画出数据库调用"))
    if cache_on and not any(w in k for k in kinds for w in ("cache", "redis")):
        out.append(Item("FAIL", "net-call-cache",
                        "已启用「缓存设计」但网络调用清单缺少 Cache 类型条目",
                        "在 ### 网络调用清单 补充 Cache/Redis 目标并在 sequenceDiagram 中画出缓存调用"))

    active, declared, names = _extract_seq_interactions(blocks)
    for target, _ in entries:
        t_norm = target.strip().lower()
        if t_norm not in active:
            if t_norm in declared:
                out.append(Item("FAIL", "net-call-sequence",
                                f"网络调用目标「{target}」在 sequenceDiagram 中仅声明了 participant 但无调用箭头",
                                f"在 sequenceDiagram 中补画与 {target} 的实际调用交互箭头"))
            else:
                out.append(Item("FAIL", "net-call-sequence",
                                f"网络调用目标「{target}」未在任何 sequenceDiagram 中体现",
                                f"在 sequenceDiagram 中将 {target} 作为独立 participant 并画出调用箭头（禁止折叠/省略）"))

    out.extend(_unlisted_items(lines, blocks, entries))

    if not any(i.level == "FAIL" for i in out):
        out.append(Item("PASS", "net-call-ok", f"网络调用清单全部 {len(entries)} 项已在 sequenceDiagram 中体现"))
    return out


def _unlisted_items(lines: list[str], blocks: list[tuple[str, list[str], int]],
                    entries: list[tuple[str, str]]) -> list[Item]:
    """反向对账：图里画了却没登记的中间件 FAIL，只在行文里提到才 WARN。

    信号词扫正文与围栏内全部文字。时序图只看参与方名（消息文字里提到不算），其余 mermaid 图
    （架构总览 flowchart 等）看整段图源——防误杀纯术语提及。清单写 id、图里用别名（或反过来）算已登记。
    """
    active, declared, names = _extract_seq_interactions(blocks)
    listed_blob = " ".join(f"{t} {k}" for t, k in entries).lower()
    listed_names = {n for t, _ in entries
                    for n in (t.strip().lower(), names.get(t.strip().lower(), ""))}
    hinted = {m.group(1) for m in NET_CALL_HINT_RE.finditer("\n".join(lines))}
    unlisted = sorted(h for h in hinted if h.lower() not in listed_names and h.lower() not in listed_blob)
    parties = active | declared
    other_mermaid = "\n".join("\n".join(b) for lang, b, _ in blocks
                              if lang == "mermaid" and _mermaid_type(b) != "sequencediagram")

    def in_other_diagram(h: str) -> bool:
        return re.search(rf"(?<![A-Za-z0-9_]){re.escape(h)}(?![A-Za-z0-9_])", other_mermaid, re.I) is not None

    drawn = [h for h in unlisted if h.lower() in parties or in_other_diagram(h)]
    out: list[Item] = []
    if drawn:
        out.append(Item("FAIL", "net-call-unlisted",
                        f"mermaid 图里的中间件 {'、'.join(drawn)} 未登记在网络调用清单",
                        "在 ### 网络调用清单 补一行（目标与参与方 id 或别名一致）"))
    mentioned = [h for h in unlisted if h not in drawn]
    if mentioned:
        out.append(Item("WARN", "net-call-hint",
                        f"正文提及 {'、'.join(mentioned)} 但未出现在网络调用清单或 sequenceDiagram 中",
                        "若涉及真实网络调用请补充到 ### 网络调用清单 并在 sequenceDiagram 中体现"))
    return out
