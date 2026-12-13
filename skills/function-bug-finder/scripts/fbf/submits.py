"""提交物校验与应用(八种提交)。

全有或全无: 一处不合形状整份拒收(exit 3), 不截断、不静默修补。任何提交里的字符串
含提示词禁用词同样整份拒收 —— 这些文本会原样进后面的提示词与报告。仓库相对路径
(file / where)是标识符, 例外: 见 words.PATH_KEYS。

validate_* 只读 state、返回错误列表; apply_* 在校验通过后落账并推进相位。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import chain, config, knowledge, ledger
from .words import BANNED_HINT, PATH_KEYS, scan_banned, split_fences, unmask_banned

KINDS = ("chain", "check", "stack", "pitfalls", "brief", "candidates", "verdicts", "details")
CHECK_STATUSES = ("found", "clean", "agent_failed")
STACK_KINDS = ("language", "framework", "orm", "db", "cache", "mq", "rpc", "http-client",
               "serialization", "util", "middleware", "other")
BRIEF_TITLES = ("函数做什么", "声明与怀疑", "定向检查", "红线", "角度优先级")
BRIEF_MAX_CHARS = 30000
AWAITING = {"chain": "chain", "checklist": "check", "stack": "stack", "draft-pitfalls": "pitfalls",
            "pitfalls": "check", "brief": "brief", "sweep": "candidates", "verify": "verdicts",
            "gap": "candidates", "details": "details"}
FINAL_SOURCE = {"sweep": "final", "gap": "gap"}


class SubmissionError(Exception):
    """提交文件读不出来或不是合法 JSON。"""


def load_submission(path: Path, kind: str) -> object:
    """读提交物: brief 是 Markdown 原文, 其余是 JSON(容忍 ```json 围栏)。"""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise SubmissionError(f"提交文件读取失败: {path} ({exc})") from exc
    if kind == "brief":
        return text.strip()
    body = text.strip()
    if body.startswith("```"):
        body = re.sub(r"\A```[a-zA-Z]*\s*\n?", "", body)
        body = re.sub(r"\n?```\s*\Z", "", body)
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise SubmissionError(
            f"提交文件不是合法 JSON: {path} ({exc})。子代理的输出要原样保存, 不要改写或截断") from exc
    return _restore_paths(data)


def _restore_paths(value):
    """file / where 是仓库路径(标识符): 提示词里遮蔽显示的写法在这里还原成真实路径。"""
    if isinstance(value, dict):
        return {key: (unmask_banned(item) if key in PATH_KEYS and isinstance(item, str)
                      else _restore_paths(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [_restore_paths(item) for item in value]
    return value


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _str(data: dict, key: str, where: str, errs: list, limit: int, required: bool = True) -> None:
    value = data.get(key)
    if value is None or value == "":
        if required:
            errs.append(f"{where}.{key} 必填")
        return
    if not isinstance(value, str):
        errs.append(f"{where}.{key} 必须是字符串")
    elif len(value) > limit:
        errs.append(f"{where}.{key} 长度 {len(value)} 超上限 {limit}")


def _note_list(data: dict, key: str, where: str, errs: list, limit: int) -> list:
    """字符串数组(可空); 返回原值或空列表。"""
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        errs.append(f"{where}.{key} 必须是数组")
        return []
    if len(value) > limit:
        errs.append(f"{where}.{key} 条数 {len(value)} 超上限 {limit}")
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errs.append(f"{where}.{key}[{i}] 必须是非空字符串")
        elif len(item) > 600:
            errs.append(f"{where}.{key}[{i}] 长度超上限 600")
    return value


def _validate_examined(data: dict, where: str, errs: list) -> list:
    value = data.get("examined")
    if value is None:
        value = []
    if not isinstance(value, list):
        errs.append(f"{where}.examined 必须是数组")
        return []
    if len(value) > config.MAX_EXAMINED:
        errs.append(f"{where}.examined 条数 {len(value)} 超上限 {config.MAX_EXAMINED}")
    out = []
    for i, item in enumerate(value):
        if isinstance(item, str) and item.strip():
            out.append({"where": item.strip()[:200], "note": ""})
            continue
        if not isinstance(item, dict) or not isinstance(item.get("where"), str) or not item["where"].strip():
            errs.append(f"{where}.examined[{i}] 必须是 {{where: 位置, note: 结论}} 或一个位置字符串")
            continue
        out.append({"where": item["where"].strip()[:200],
                    "note": str(item.get("note") or "").strip()[:config.MAX_LIST_NOTE_CHARS]})
    return out


def _validate_candidates(data: dict, state, root, where: str, errs: list) -> list:
    cands = data.get("candidates")
    if cands is None:
        cands = []
    if not isinstance(cands, list):
        errs.append(f"{where}.candidates 必须是数组")
        return []
    if len(cands) > config.MAX_CANDIDATES_PER_ITEM:
        errs.append(f"{where}.candidates 有 {len(cands)} 条, 超上限 {config.MAX_CANDIDATES_PER_ITEM} —— "
                    f"留下最要紧的 {config.MAX_CANDIDATES_PER_ITEM} 条后重交(不截断)")
    for i, cand in enumerate(cands):
        errs.extend(ledger.validate_candidate(cand, root, state, f"{where}.candidates[{i}]"))
    return cands


def _check_common(data: dict, state, root, where: str, errs: list) -> dict:
    """check 与 candidates 共用的字段: status / examined / candidates / note。"""
    status = data.get("status")
    if status not in CHECK_STATUSES:
        errs.append(f"{where}.status 必须是 {'/'.join(CHECK_STATUSES)}(得到 {status!r})")
    examined = _validate_examined(data, where, errs)
    if status != "agent_failed" and not examined:
        errs.append(f"{where}.examined 不能为空: 没有发现也要交出逐个核查过的位置")
    cands = _validate_candidates(data, state, root, where, errs)
    if status == "clean" and cands:
        errs.append(f"{where}: status=clean 时 candidates 必须为空数组")
    if status == "found" and not cands:
        errs.append(f"{where}: status=found 时至少要有一条候选")
    _str(data, "note", where, errs, config.MAX_LIST_NOTE_CHARS, required=False)
    if status == "agent_failed":
        _str(data, "note", where, errs, config.MAX_LIST_NOTE_CHARS)
        if cands:
            errs.append(f"{where}: status=agent_failed 时 candidates 必须为空数组")
    return {"status": status, "examined": examined, "cands": cands,
            "note": str(data.get("note") or "").strip()[:config.MAX_LIST_NOTE_CHARS]}


# --------------------------------------------------------------------------- #
# 各提交的校验
# --------------------------------------------------------------------------- #
def validate(state, kind: str, data: object, root, ctx: dict) -> list:
    """ctx: {item: 当前审查项/踩坑项 id, angle: 当前角度键} —— 错序即拒。"""
    if kind == "brief":
        errs: list = []
        if not isinstance(data, str) or not data.strip():
            return ["brief 提交必须是简报的 Markdown 原文"]
        # 标题只在围栏外数: 代码示例里的 #/## 注释不是标题
        outside = split_fences(data)[0].split("\n")
        headings = [h.strip() for h in re.findall(r"(?m)^## (.+?)\s*$", "\n".join(outside))]
        if headings != list(BRIEF_TITLES):
            errs.append(f"简报必须恰好五个二级标题、顺序与文字固定: {' / '.join('## ' + t for t in BRIEF_TITLES)}"
                        f"(收到 {headings})")
        else:
            lines = data.split("\n")
            starts = [i for i, line in enumerate(outside) if line.startswith("## ")]
            bodies = ["\n".join(lines[a + 1:b]) for a, b in zip(starts, starts[1:] + [len(lines)])]
            for title, body in zip(BRIEF_TITLES, bodies):
                if not body.strip():
                    errs.append(f"简报『## {title}』一节为空")
            if split_fences(data)[1]:
                errs.append("简报里的代码围栏没有成对闭合")
            if any(re.match(r"^#\s", ln) for ln in outside):
                errs.append("简报不要用一级标题（# 开头），标题从二级起")
            targeted = bodies[2]
            lines = [ln for ln in targeted.splitlines() if re.match(r"^\s*(?:[-*]|\d+[.、)])\s+\S", ln)]
            if len(lines) < config.BRIEF_MIN_TARGETED:
                errs.append(f"简报『## 定向检查』至少 {config.BRIEF_MIN_TARGETED} 条可判定的检查(每条一行列表项)")
        if len(data) > BRIEF_MAX_CHARS:
            errs.append(f"简报长度 {len(data)} 超上限 {BRIEF_MAX_CHARS}")
        errs.extend(scan_banned(data, "brief"))
        if errs:
            errs.append(BANNED_HINT)
        return errs

    if not isinstance(data, dict):
        return [f"{kind} 提交必须是 JSON 对象"]
    errs = scan_banned(data, kind, skip=PATH_KEYS)      # 仓库路径是标识符: 真实路径里带禁用词也照收
    if errs:
        errs.append(BANNED_HINT)
    if kind == "chain":
        errs.extend(chain.validate_chain(state, data, root))
    elif kind == "check":
        _check_common(data, state, root, kind, errs)
        tech = data.get("tech")
        if tech is None:
            tech = []
        if not isinstance(tech, list):
            errs.append("tech 必须是数组")
            tech = []
        for i, hint in enumerate(tech):
            if not isinstance(hint, dict) or not isinstance(hint.get("name"), str) or not hint["name"].strip():
                errs.append(f"tech[{i}] 必须是 {{name, where}}")
            elif len(hint["name"]) > 60:
                errs.append(f"tech[{i}].name 长度超上限 60")
        adds = data.get("files_add")
        if adds is None:
            adds = []
        if not isinstance(adds, list):
            errs.append("files_add 必须是数组")
            adds = []
        if len(adds) > 10:
            errs.append(f"files_add 条数 {len(adds)} 超上限 10")
        for i, item in enumerate(adds):
            if not isinstance(item, dict):
                errs.append(f"files_add[{i}] 必须是 {{file, reason}}")
                continue
            try:
                rel = chain.norm_rel(item.get("file"), root)
                if not (root / rel).is_file():
                    errs.append(f"files_add[{i}].file 在被审仓库中不存在: {rel}")
            except ValueError as exc:
                errs.append(f"files_add[{i}].file {exc}")
            if not isinstance(item.get("reason"), str) or not item["reason"].strip():
                errs.append(f"files_add[{i}].reason 必填(为什么要读这个文件)")
    elif kind == "stack":
        _validate_stack(state, data, errs)
    elif kind == "pitfalls":
        _validate_draft(state, data, errs)
    elif kind == "candidates":
        if data.get("angle") != ctx.get("angle"):
            errs.append(f"angle 必须是 {ctx.get('angle')!r}(当前待办的角度), 收到 {data.get('angle')!r}")
        _check_common(data, state, root, kind, errs)
    elif kind == "verdicts":
        errs.extend(ledger.validate_votes(data, state))
    elif kind == "details":
        _validate_details(state, data, errs)
    return errs


def _validate_stack(state, data: dict, errs: list) -> None:
    items = data.get("items")
    if not isinstance(items, list):
        errs.append("items 必须是数组")
        items = []
    if len(items) > config.MAX_STACK_ITEMS:
        errs.append(f"items 条数 {len(items)} 超上限 {config.MAX_STACK_ITEMS}")
    names: set = set()
    for i, item in enumerate(items):
        w = f"items[{i}]"
        if not isinstance(item, dict):
            errs.append(f"{w} 必须是对象")
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            errs.append(f"{w}.name 必须是非空字符串")
            continue
        if len(name) > 60:
            errs.append(f"{w}.name 长度超上限 60")
        keys = _name_keys(item.get("name"), item.get("aliases"))
        if names & keys:
            errs.append(f"{w}: 技术 {name} 与前面的条目重复")
        names |= keys
        if item.get("kind") not in STACK_KINDS:
            errs.append(f"{w}.kind 必须是 {'/'.join(STACK_KINDS)} 之一")
        if item.get("usage") not in ("used", "declared"):
            errs.append(f"{w}.usage 必须是 used 或 declared")
        _str(item, "evidence", w, errs, 200, required=item.get("usage") == "used")
        _str(item, "version", w, errs, 60, required=False)
        _str(item, "declared_from", w, errs, 200, required=False)
        aliases = item.get("aliases") or []
        if not isinstance(aliases, list) or len(aliases) > 20 or any(
                not isinstance(a, str) or not a.strip() or len(a) > 60 for a in aliases):
            errs.append(f"{w}.aliases 必须是最多 20 个非空字符串的数组")
    ignored = data.get("ignored") or []
    if not isinstance(ignored, list) or len(ignored) > 200:
        errs.append("ignored 必须是最多 200 项的数组")
        ignored = []
    for i, item in enumerate(ignored):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            errs.append(f"ignored[{i}] 必须是 {{name, reason}}")
            continue
        _str(item, "reason", f"ignored[{i}]", errs, config.MAX_LIST_NOTE_CHARS)
        names |= _name_keys(item["name"])
    missing = [d.get("name") for d in (state.stack or {}).get("declared") or []
               if not (_declared_keys(d.get("name")) & names)]
    if missing:
        errs.append(f"构建文件里声明的依赖没有逐项交代(既不在 items 也不在 ignored): "
                    f"{missing[:8]}{' …' if len(missing) > 8 else ''}")
    hints = [h.get("name") for h in (state.chain or {}).get("tech") or [] if knowledge.norm_tech(h.get("name")) not in names]
    if hints:
        errs.append(f"交回的技术线索没有逐条交代(归到某一项的 aliases, 或进 ignored 写理由): {hints[:8]}")


def _name_keys(name: object, aliases=()) -> set:
    """依赖名的匹配键: 全名, 加上 Maven 坐标里的 artifactId(构建文件扫出来的多半只是 artifactId)。"""
    keys = set()
    for text in [name, *(aliases or [])]:
        text = str(text or "").strip().lower()
        if not text:
            continue
        keys.add(knowledge.norm_tech(text))
        if ":" in text:
            keys.add(knowledge.norm_tech(text.rsplit(":", 1)[-1]))
    keys.discard("")
    return keys


def _declared_keys(name: object) -> set:
    """声明的依赖能被哪些技术名交代: 全名, 以及按连字符切开的各级前缀
    (mybatis-plus 交代得了 mybatis-plus-boot-starter)。"""
    full = knowledge.norm_tech(str(name or ""))
    keys = _name_keys(full)
    parts = full.split("-")
    keys.update("-".join(parts[:i]) for i in range(1, len(parts) + 1))
    keys.discard("")
    return keys


def used_items(state) -> list:
    return [it for it in (state.stack or {}).get("items") or [] if it.get("usage") == "used"]


def proposals(state, kind: str) -> list:
    return [p["entry"] for p in (state.knowledge or {}).get("proposals") or [] if p.get("for") == kind]


def pitfall_pool(state) -> list:
    """本轮可用的踩坑项: 冻结的生效清单 + 本轮起草的。"""
    return list((state.knowledge or {}).get("pitfalls") or []) + proposals(state, "pitfalls")


def refresh_selection(state) -> None:
    """按用到的技术重算: 选中的踩坑项与仍无条目覆盖的技术。"""
    kn = state.knowledge
    selected, uncovered = knowledge.select_pitfalls(pitfall_pool(state), used_items(state))
    kn["selected"] = [entry["id"] for entry in selected]
    kn["uncovered"] = [item.get("name") for item in uncovered]


def selected_entries(state) -> list:
    by_id = {entry["id"]: entry for entry in pitfall_pool(state)}
    return [by_id[i] for i in (state.knowledge or {}).get("selected") or [] if i in by_id]


def _validate_draft(state, data: dict, errs: list) -> None:
    items = data.get("items")
    if not isinstance(items, list):
        errs.append("items 必须是数组(没有拿得准的就交空数组)")
        items = []
    if len(items) > config.MAX_PITFALL_DRAFTS:
        errs.append(f"items 条数 {len(items)} 超上限 {config.MAX_PITFALL_DRAFTS}")
    existing = {entry["id"] for entry in (state.knowledge or {}).get("pitfalls") or []}
    existing |= {entry["id"] for entry in proposals(state, "pitfalls")}
    _, uncovered = knowledge.select_pitfalls(pitfall_pool(state), used_items(state))
    uncovered_keys: set = set()
    for item in uncovered:
        uncovered_keys |= knowledge.item_keys(item)
    seen: set = set()
    for i, entry in enumerate(items):
        errs.extend(knowledge.validate_entry("pitfalls", entry, f"items[{i}]"))
        if not isinstance(entry, dict):
            continue
        identifier = entry.get("id")
        if identifier in existing:
            errs.append(f"items[{i}].id 与已有条目重复: {identifier}")
        elif identifier in seen:
            errs.append(f"items[{i}].id 与本次提交里的另一条重复: {identifier}")
        seen.add(identifier)
        if not (knowledge.tech_keys(entry) & uncovered_keys):
            errs.append(f"items[{i}]: 只给列出的无条目技术起草, tech 要写这些技术的名字: "
                        f"{[it.get('name') for it in uncovered]}")


def _validate_details(state, data: dict, errs: list) -> None:
    details = data.get("details")
    if not isinstance(details, list):
        errs.append("details 必须是数组")
        details = []
    kept_ids = {c["id"] for c in state.candidates if c.get("kept")}
    seen: set = set()
    for i, item in enumerate(details):
        w = f"details[{i}]"
        if not isinstance(item, dict):
            errs.append(f"{w} 必须是对象")
            continue
        cid = item.get("id")
        if cid not in kept_ids:
            errs.append(f"{w}.id 必须是成立的缺陷编号之一(得到 {cid!r})")
        elif cid in seen:
            errs.append(f"{w}.id 重复: {cid}")
        else:
            seen.add(cid)
        _str(item, "title", w, errs, config.MAX_TITLE_CHARS)
        _str(item, "fix", w, errs, 1500)
    missing = sorted(kept_ids - seen)
    if missing:
        errs.append(f"这些成立的缺陷没有补标题和修法: {missing}")
    bullets = _note_list(data, "summary_bullets", "details", errs, 5)
    if not 3 <= len(bullets) <= 5:
        errs.append(f"summary_bullets 要 3 到 5 条(收到 {len(bullets)})")
    for key in ("open_questions", "residual_risks", "testing_gaps"):
        _note_list(data, key, "details", errs, 30)
    new = data.get("new_knowledge")
    if new is None:
        new = []
    if not isinstance(new, list) or len(new) > 30:
        errs.append("new_knowledge 必须是最多 30 项的数组")
        new = []
    existing = {entry["id"] for entry in (state.knowledge or {}).get("checklist") or []}
    existing |= {entry["id"] for entry in pitfall_pool(state)}
    existing |= {p["entry"]["id"] for p in (state.knowledge or {}).get("proposals") or []}
    seen_new: set = set()
    for i, item in enumerate(new):
        w = f"new_knowledge[{i}]"
        if not isinstance(item, dict) or item.get("for") not in ("checklist", "pitfalls"):
            errs.append(f"{w} 必须是 {{for: checklist|pitfalls, entry}}")
            continue
        errs.extend(knowledge.validate_entry(item["for"], item.get("entry"), f"{w}.entry"))
        if not isinstance(item.get("entry"), dict):
            continue
        identifier = item["entry"].get("id")
        if identifier in existing:
            errs.append(f"{w}.entry.id 与已有条目重复: {identifier}")
        elif identifier in seen_new:
            errs.append(f"{w}.entry.id 与本次提交里的另一条重复: {identifier}")
        seen_new.add(identifier)


# --------------------------------------------------------------------------- #
# 应用(校验通过后)
# --------------------------------------------------------------------------- #
def apply(state, kind: str, data, root, ctx: dict) -> str:
    """落账并推进相位; 返回一句记账说明。"""
    if kind == "chain":
        note = chain.apply_chain(state, data, root)
        state.phase = "checklist"
        state.cursor["item_index"] = 0
        return note
    if kind == "check":
        return _apply_check(state, data, root, ctx["round"], ctx["item"])
    if kind == "stack":
        state.stack["items"] = data.get("items") or []
        state.stack["ignored"] = data.get("ignored") or []
        refresh_selection(state)
        enter_pitfalls(state)
        return (f"技术栈 {len(state.stack['items'])} 项(用到 {len(used_items(state))} 项); "
                f"匹配到踩坑项 {len(state.knowledge['selected'])} 条, 无条目覆盖的技术 {len(state.knowledge['uncovered'])} 项")
    if kind == "pitfalls":
        for entry in data.get("items") or []:
            proposed = dict(entry)
            proposed["status"] = "proposed"
            state.knowledge.setdefault("proposals", []).append({
                "for": "pitfalls", "entry": proposed,
                "origin": {"run": state.run_id, "from": "draft-pitfalls"}})
        state.knowledge["drafted"] = True
        refresh_selection(state)
        enter_pitfalls(state)
        return (f"新起草踩坑项 {len(data.get('items') or [])} 条; 本轮执行踩坑项 "
                f"{len(state.knowledge['selected'])} 条")
    if kind == "brief":
        state.brief = {"text": data, "sections": len(BRIEF_TITLES), "chars": len(data)}
        state.phase, state.cursor["round_kind"] = "sweep", "sweep"
        state.cursor["round"], state.cursor["item_index"] = 1, 0
        return f"契约简报 {len(data)} 字"
    if kind == "candidates":
        return _apply_candidates(state, data, root)
    if kind == "verdicts":
        return _apply_votes(state, data)
    if kind == "details":
        return _apply_details(state, data)
    raise ValueError(f"未知提交种类: {kind}")


def _apply_check(state, data: dict, root, round_name: str, item_id: str) -> str:
    for item in data.get("files_add") or []:
        chain.add_file(state, root, chain.norm_rel(item["file"], root), "related", item["reason"])
    state.chain["tech"] = chain.merge_tech(state.chain.get("tech") or [], data.get("tech"))
    result = ledger.ingest(state, data.get("candidates") or [], root,
                           {"round": round_name, "item": item_id})
    examined = _validate_examined(data, "examined", [])      # 已通过校验: 这里只取归一化后的位置清单
    state.coverage.setdefault(round_name, {})[item_id] = {
        "status": data.get("status"), "examined": len(examined),
        "examined_list": examined[:config.MAX_EXAMINED_KEPT],
        "fresh": len(result["fresh_ids"]), "dup": len(result["dup_ids"]), "ids": result["fresh_ids"],
        "note": str(data.get("note") or "")[:config.MAX_LIST_NOTE_CHARS]}
    if data.get("status") == "agent_failed":
        state.accounting["agents_failed"] = state.accounting.get("agents_failed", 0) + 1
    state.cursor["item_index"] += 1
    done = state.cursor["item_index"]
    if round_name == "checklist":
        total = len((state.knowledge or {}).get("checklist") or [])
        if done >= total:
            state.phase = "stack"
        return f"清单排查 {done}/{total}: 新增 {len(result['fresh_ids'])} 条, 重复 {len(result['dup_ids'])} 条"
    total = len(state.knowledge.get("selected") or [])
    if done >= total:
        state.phase = "brief"
    return f"踩坑排查 {done}/{total}: 新增 {len(result['fresh_ids'])} 条, 重复 {len(result['dup_ids'])} 条"


def enter_pitfalls(state) -> None:
    """定第二轮的去向: 有技术没条目覆盖且还没起草 → 先起草; 有选中的踩坑项 → 逐项排查;
    都没有 → 直接去终审。"""
    kn = state.knowledge
    state.cursor["item_index"] = 0
    if kn.get("uncovered") and not kn.get("drafted"):
        state.phase = "draft-pitfalls"
    elif kn.get("selected"):
        state.phase = "pitfalls"
    else:
        state.phase = "brief"
        state.coverage["pitfalls_note"] = "没有匹配到可执行的踩坑项, 第二轮跳过"


def _apply_candidates(state, data: dict, root) -> str:
    phase = state.phase
    round_no = state.cursor.get("round", 1)
    angle = data.get("angle")
    key = angle if phase == "sweep" else f"GAP-{round_no}"
    result = ledger.ingest(state, data.get("candidates") or [], root,
                           {"round": FINAL_SOURCE[phase], "item": angle}, round_no)
    examined = _validate_examined(data, "examined", [])
    state.coverage.setdefault("final", {})[key] = {
        "status": data.get("status"), "examined": len(examined),
        "examined_list": examined[:config.MAX_EXAMINED_KEPT],
        "fresh": len(result["fresh_ids"]), "dup": len(result["dup_ids"]), "ids": result["fresh_ids"],
        "note": str(data.get("note") or "")[:config.MAX_LIST_NOTE_CHARS]}
    if data.get("status") == "agent_failed":
        state.accounting["agents_failed"] = state.accounting.get("agents_failed", 0) + 1
    state.phase = "verify"
    note = f"补漏第 {round_no} 轮: 新增 {len(result['fresh_ids'])} 条"
    if phase == "sweep":
        state.cursor["item_index"] += 1
        total = len(config.FINAL_ANGLES)
        note = f"终审角度 {angle}({state.cursor['item_index']}/{total}): 新增 {len(result['fresh_ids'])} 条"
        if state.cursor["item_index"] < total:
            state.phase = "sweep"
            return note                      # 扫描还没结束, 先不排队
    # 进验证之前才排队: 验证覆盖前两轮 + 终审的全部候选, 同轮先后到达的合批
    ledger.queue_for_verify(state, [c["id"] for c in state.candidates if c.get("status") == "fresh"])
    return note


def _apply_votes(state, data: dict) -> str:
    outcome = ledger.apply_votes(state, data)
    unit = data.get("unit")
    if data.get("status") == "agent_failed":
        note = f"验证单元 {unit}: 子代理失败, 已记入覆盖"
    else:
        votes = data.get("votes") or []
        tally = {v: sum(1 for x in votes if x.get("verdict") == v) for v in config.VERDICTS}
        note = (f"验证单元 {unit}: 确认 {tally['CONFIRMED']} / 待定 {tally['PLAUSIBLE']} / "
                f"驳回 {tally['REFUTED']}")
    if outcome["upgraded"]:
        note += f"; {len(outcome['upgraded'])} 条被验证者升为 P0/P1, 回队补另外两个视角"
    return note


def _apply_details(state, data: dict) -> str:
    by_id = ledger.by_id(state)
    for item in data.get("details") or []:
        by_id[item["id"]]["title"] = item["title"].strip()
        by_id[item["id"]]["fix"] = item["fix"].strip()
    state.report["details"] = {
        "summary_bullets": data.get("summary_bullets") or [],
        "open_questions": data.get("open_questions") or [],
        "residual_risks": data.get("residual_risks") or [],
        "testing_gaps": data.get("testing_gaps") or []}
    added = 0
    for item in data.get("new_knowledge") or []:
        state.knowledge.setdefault("proposals", []).append({
            "for": item["for"], "entry": item["entry"],
            "origin": {"run": state.run_id, "from": "details"}})
        added += 1
    state.knowledge["gap_findings"] = [c["id"] for c in state.candidates if ledger.is_gap_finding(c)]
    state.phase = "knowledge" if state.knowledge.get("proposals") else "report"
    return f"收尾明细: 标题与修法 {len(data.get('details') or [])} 条, 知识草案 +{added}"
