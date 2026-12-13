"""HTML 报告: 固定模板(report/template.html) + 脚本填数据, 不做客户端渲染。

模板用 <!--@名字@--> 注释标记占位; 所有内容经 html.escape 后填入, 数字全部由台账计算。
同一份状态渲染出的报告逐字节相同(时间戳取 state.report.rendered_at)。
同时导出 ledger.json: 台账、覆盖与账目的机器可读副本。
"""

from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path

from . import config, ledger, prompts
from .chain import function_source, language_of

TEMPLATE = config.SKILL_ROOT / "report" / "template.html"
REPORT_FILENAME = "report.html"
LEDGER_FILENAME = "ledger.json"
PLACEHOLDERS = ("TITLE", "TARGET", "META", "KPIS", "DEFECT_COUNT", "OVERVIEW", "DEFECTS",
                "COVERAGE", "CHAIN", "KNOWLEDGE", "FOOTER")
SUBAGENT_KINDS = ("chain", "check", "brief", "candidates", "verdicts")   # 由子代理完成的提交
VERDICT_LABEL = {"CONFIRMED": "已确认", "PLAUSIBLE": "待定", "REFUTED": "已驳回"}
VERDICT_DOT = {"CONFIRMED": "s1", "PLAUSIBLE": "s2", "REFUTED": "dim"}
WHERE_LABEL = {"anchor": "函数体内", "class": "所在类", "chain": "调用链上", "outside": "文件清单之外"}
SOURCE_LABEL = {"checklist": "清单排查", "pitfalls": "踩坑排查", "final": "终审", "gap": "补漏"}
STATUS_LABEL = {"found": "有发现", "clean": "未发现", "agent_failed": "失败"}


class ReportError(Exception):
    """模板缺失或占位符对不上。"""


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _table(headers: list, rows: list, numeric: tuple = ()) -> str:
    """单元格一律转义; 没有任何「原样输出」的口子。"""
    head = "".join(f'<th class="{"num" if i in numeric else ""}">{esc(h)}</th>' for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(
        f'<td class="{"num" if i in numeric else ""}">{esc(cell)}</td>' for i, cell in enumerate(row)) + "</tr>"
        for row in rows)
    empty = f'<tr><td colspan="{len(headers)}">（空）</td></tr>'
    return f'<div class="tablewrap"><table><thead><tr>{head}</tr></thead><tbody>{body or empty}</tbody></table></div>'


def _list(items) -> str:
    return '<ul class="plain">' + "".join(f"<li>{esc(x)}</li>" for x in items) + "</ul>" if items else '<p class="empty">（无）</p>'


def _box(title: str, body: str) -> str:
    return f'<div class="box"><h2>{esc(title)}</h2>{body}</div>'


ORDINAL = {"P0": "o1", "P1": "o2", "P2": "o3", "P3": "o4"}


def _bar_rows(rows: list) -> str:
    """排名条形: 条厚 14px, 数据端 4px 圆角、基线端方角, 数值写在条尾。rows = [(标签, 数值, 色阶)]。"""
    if not rows:
        return '<p class="empty">没有成立的缺陷</p>'
    top = max(value for _, value, _ in rows) or 1
    out = [f'<div class="brow" title="{esc(label)}: {value}"><span class="blabel">{esc(label)}</span>'
           f'<span class="btrack"><span class="bar {css}" style="width:{value / top * 100:.1f}%"></span></span>'
           f'<span class="bval">{value}</span></div>' for label, value, css in rows]
    return '<div class="bars">' + "".join(out) + "</div>"


def _segmented(parts: list, name: str) -> str:
    """细分段条(8px, 段间 2px 留白) + 图例; parts = [(label, value, css)]。"""
    total = sum(value for _, value, _ in parts)
    if not total:
        body = '<div class="seg seg-empty" role="img" aria-label="' + esc(name) + ': 0"></div>'
    else:
        body = ('<div class="seg" role="img" aria-label="' + esc(name) + ": "
                + esc("，".join(f"{label} {value}" for label, value, _ in parts)) + '">')
        body += "".join(f'<span class="seg-part {css}" style="flex-grow:{value}" title="{esc(label)} {value}"></span>'
                        for label, value, css in parts if value)
        body += "</div>"
    legend = '<ul class="legend">' + "".join(
        f'<li><span class="dot {css}"></span>{esc(label)} <b>{value}</b></li>' for label, value, css in parts) + "</ul>"
    return body + legend


def _where(cand: dict) -> str:
    return WHERE_LABEL.get(cand.get("where"), "清单外")


def _card(cand: dict) -> str:
    verdict = cand.get("verdict") or ""
    sev = cand.get("severity_final") or cand.get("severity")
    flags = ""
    if cand.get("unverified"):
        flags += '<span class="flag">⚠ 未验证: 验证子代理没有交出票</span>'
    if cand.get("stale"):
        flags += '<span class="flag">⚠ 所在文件在运行期间变更, 结论待复核</span>'
    sources = "".join(f'<span class="chip">{esc(SOURCE_LABEL.get(s.get("round"), s.get("round")))} {esc(s.get("item"))}</span>'
                      for s in cand.get("sources") or [])
    via = f'<p class="via">对目标函数的影响: {esc(cand.get("via"))}</p>' if cand.get("via") else ""
    if verdict == "REFUTED":
        body = (f'<section><h5>驳回证据</h5><pre>{esc(cand.get("evidence_final"))}</pre></section>'
                f'<section><h5>当初的引证</h5><pre>{esc(cand.get("evidence"))}</pre></section>')
    else:
        verified = (f'<section><h5>验证依据</h5><pre>{esc(cand.get("evidence_final"))}</pre></section>'
                    if cand.get("evidence_final") else "")      # 对抗验证的引证与判定依据, 不能只留在台账里
        body = (f'<section><h5>失败场景</h5><p>{esc(cand.get("failure_scenario"))}</p></section>'
                f'<section><h5>证据</h5><pre>{esc(cand.get("evidence"))}</pre></section>' + verified
                + f'<section><h5>修法</h5><p>{esc(cand.get("fix"))}</p></section>')
    return (f'<article class="defect" id="{esc(cand["id"])}" data-verdict="{esc(verdict)}">'
            f'<header><span class="sev sev-{esc(sev)}">{esc(sev)}</span>'
            f'<span class="verdict"><span class="dot {VERDICT_DOT.get(verdict, "dim")}"></span>{esc(VERDICT_LABEL.get(verdict, "未裁定"))}</span>'
            f'<span>{esc(cand["id"])}</span><span>置信度 {float(cand.get("confidence") or 0):.2f}</span>'
            f'<span>被 {ledger.independent_hits(cand)} 个来源命中</span>{flags}</header>'
            f'<h4>{esc(cand.get("title") or cand.get("summary"))}</h4>'
            f'<p><span class="chip">{_where(cand)}</span><code>{esc(cand.get("file"))}:{esc(cand.get("line"))}</code>'
            f' · {esc(config.CATEGORY_LABELS.get(cand.get("category"), cand.get("category")))}</p>{via}'
            f'{body}<footer>来源: {sources or "—"}</footer></article>')


def _kpis(t: dict) -> str:
    out = (f'<div class="hero"><div class="hero-label">成立的缺陷</div><div class="hero-value">{t["kept"]}</div>'
           f'<div class="hero-sub">已确认 {t["confirmed"]} · 待定 {t["plausible"]}</div></div>')
    for label, value, sub in (("候选总数", t["total"], "去重前曾见的一切"),
                              ("重复", t["dup"], "并入已有的同一条"),
                              ("已驳回", t["refuted"], "验证时被推翻"),
                              ("低于置信度下限", t["below"], "成立但把握不足"),
                              ("未验证", t["unverified"], "验证子代理没交出票")):
        out += f'<div class="tile"><div class="tile-label">{label}</div><div class="tile-value">{value}</div><div class="tile-sub">{sub}</div></div>'
    return out


def _overview(state, t: dict) -> str:
    kept = [c for c in state.candidates if c.get("kept")]
    details = state.report.get("details") or {}
    parts = []
    if details.get("summary_bullets"):
        parts.append(_box("小结", _list(details["summary_bullets"])))
    by_cat = [(label, sum(1 for c in kept if c.get("category") == key), "s1") for key, label in config.CATEGORIES]
    by_sev = [(sev, sum(1 for c in kept if c.get("severity_final") == sev), ORDINAL[sev])
              for sev in config.SEVERITIES]
    parts.append('<div class="grid2">' + _box("成立的缺陷 · 按类别", _bar_rows([r for r in by_cat if r[1]]))
                 + _box("成立的缺陷 · 按严重度", _bar_rows([r for r in by_sev if r[1]])) + "</div>")
    cov = state.coverage or {}
    parts.append(_box("运行账目", _accounting(state, t, cov)))
    risks = "".join(f"<h5>{title}</h5>{_list(details.get(key) or [])}" for title, key in
                    (("未决问题", "open_questions"), ("遗留风险", "residual_risks"), ("测试缺口", "testing_gaps")))
    if risks:
        parts.append(_box("没查清的地方", risks))
    if (state.drift or {}).get("note"):
        parts.append(_box("运行期间被审文件有变更", f'<p>{esc(state.drift["note"])}</p>'
                          + _list(sorted({item.get("path") for item in state.drift.get("files") or []}))))
    return "".join(parts)


def _accounting(state, t: dict, cov: dict) -> str:
    funnel = _segmented([("成立", t["kept"], "s1"), ("已驳回", t["refuted"], "dim"),
                         ("低于置信度下限", t["below"], "s2")], "验证后的候选去向")
    rows = []
    for title, group, total in (("清单排查", cov.get("checklist") or {}, len((state.knowledge or {}).get("checklist") or [])),
                                ("踩坑排查", cov.get("pitfalls") or {}, len((state.knowledge or {}).get("selected") or [])),
                                ("终审与补漏", cov.get("final") or {}, None)):
        counts = {status: sum(1 for e in group.values() if e.get("status") == status) for status in STATUS_LABEL}
        ran = sum(counts.values())
        rows.append([title, f"{ran}" + (f" / {total}" if total is not None else ""),
                     counts["found"], counts["clean"], counts["agent_failed"]])
    units = state.cursor.get("verify_units") or []
    votes = [v for c in state.candidates for v in c.get("votes") or []]
    rows.append(["对抗验证", f"{sum(1 for u in units if u.get('done'))} / {len(units)} 个单元",
                 f"确认 {sum(1 for v in votes if v.get('verdict') == 'CONFIRMED')}",
                 f"待定 {sum(1 for v in votes if v.get('verdict') == 'PLAUSIBLE')}",
                 f"驳回 {sum(1 for v in votes if v.get('verdict') == 'REFUTED')}；单元失败 {sum(1 for u in units if u.get('failed'))}"])
    spawns = sum(1 for s in state.submissions if s.get("kind") in SUBAGENT_KINDS and s.get("applied"))
    rows.append(["子代理", f"{spawns} 个", "", "", f"失败 {state.accounting.get('agents_failed', 0)} 个"])
    hist = state.accounting.get("round_history") or []
    if hist:
        rows.append(["扫描轮数", f"{len(hist)} 轮", "每轮新增 " + " / ".join(str(h.get("fresh", 0)) for h in hist), "",
                     "连续零新增 " + str(state.cursor.get("dry_streak", 0)) + " 轮"])
    return funnel + _table(["阶段", "已执行", "有发现", "未发现", "失败"], rows, numeric=(1, 2, 3))


def _defects(state, t: dict) -> str:
    kept = [c for c in state.candidates if c.get("kept")]
    refuted = [c for c in state.candidates if c.get("verdict") == "REFUTED"]
    cats = [(key, label, [c for c in kept if c.get("category") == key]) for key, label in config.CATEGORIES]
    cats = [item for item in cats if item[2]]
    current = cats[0][0] if cats else "refuted"       # 默认选中的子标签: 没有成立的缺陷时就是「已驳回」

    def on(key: str) -> str:
        return "true" if key == current else "false"

    def off(key: str) -> str:
        return "" if key == current else " hidden"

    tabs = "".join(f'<button class="subtab" role="tab" data-cat="{key}" aria-selected="{on(key)}">{esc(label)} {len(cards)}</button>'
                   for key, label, cards in cats)
    tabs += (f'<button class="subtab" role="tab" data-cat="refuted" aria-selected="{on("refuted")}">已驳回 {len(refuted)}</button>'
             if refuted else "")
    if not tabs:
        return _box("缺陷", '<p class="empty">三轮审查与终审之后没有成立的缺陷。没查清的地方见概览页。</p>')
    filters = ('<div class="filters"><span>按裁决筛选</span>'
               '<button class="fbtn on" data-verdict="all">全部</button>'
               '<button class="fbtn" data-verdict="CONFIRMED"><span class="dot s1"></span>已确认</button>'
               '<button class="fbtn" data-verdict="PLAUSIBLE"><span class="dot s2"></span>待定</button></div>')
    groups = "".join(f'<div class="cat" data-cat="{key}"{off(key)}><h3>{esc(label)}</h3>'
                     + "".join(_card(c) for c in cards) + "</div>" for key, label, cards in cats)
    groups += (f'<div class="cat" data-cat="refuted"{off("refuted")}><h3>已驳回</h3>' + "".join(_card(c) for c in refuted) + "</div>"
               if refuted else "")
    return f'<div class="subtabs" role="tablist" aria-label="缺陷类别">{tabs}</div>{filters}<div class="cats">{groups}</div>'


def _titles(state) -> dict:
    titles = {key: heading.split(" · ", 1)[1] if " · " in heading else key
              for key, heading in ((k, v.splitlines()[0].lstrip("# ").strip()) for k, v in prompts.charters().items())}
    for entry in (state.knowledge or {}).get("checklist") or []:
        titles[entry["id"]] = entry["title"]
    for entry in (state.knowledge or {}).get("pitfalls") or []:
        titles[entry["id"]] = entry["title"]
    merged = set(((state.knowledge or {}).get("decision") or {}).get("merged") or [])
    for proposal in (state.knowledge or {}).get("proposals") or []:
        # 覆盖页在收尾批准之后才渲染: 已入库的不能再写「未入库」
        status = "" if proposal["entry"]["id"] in merged else "，未入库"
        titles.setdefault(proposal["entry"]["id"], proposal["entry"]["title"] + f"（本轮起草{status}）")
    return titles


def _group_table(entries: dict, expected: list, titles: dict) -> str:
    rows = []
    for key in expected:
        entry = entries.get(key) or {}
        status = entry.get("status")
        rows.append([key, titles.get(key, key), STATUS_LABEL.get(status, "未执行"),
                     entry.get("examined", 0), entry.get("fresh", 0), entry.get("dup", 0),
                     entry.get("note", "") or ""])
    return _table(["编号", "条目 / 角度", "状态", "核查位置", "新候选", "重复", "备注"], rows, numeric=(3, 4, 5))


def _examined(entries: dict, expected: list, titles: dict) -> str:
    """各条目 / 角度核查过的位置(折叠在覆盖表下面): 覆盖要留痕, 不能只留一个条数。"""
    blocks = []
    for key in expected:
        items = (entries.get(key) or {}).get("examined_list") or []
        if not items:
            continue
        lines = "".join(
            f"<li><code>{esc(item.get('where'))}</code>"
            f"{' — ' + esc(item.get('note')) if item.get('note') else ''}</li>" for item in items)
        blocks.append(f"<h5>{esc(titles.get(key, key))}</h5><ul class=\"plain\">{lines}</ul>")
    if not blocks:
        return ""
    return "<details><summary>各条目核查过的位置</summary>" + "".join(blocks) + "</details>"


def _coverage(state, t: dict) -> str:
    cov = state.coverage or {}
    titles = _titles(state)
    kn = state.knowledge or {}
    parts = []
    checklist = kn.get("checklist") or []
    entries = cov.get("checklist") or {}
    parts.append(_box(f"第一轮 · 清单排查（{len(entries)} / {len(checklist)} 项）",
                      _segmented([(label, sum(1 for e in entries.values() if e.get("status") == status), css)
                                  for status, label, css in (("found", "有发现", "s1"), ("clean", "未发现", "dim"),
                                                             ("agent_failed", "失败", "crit"))], "清单排查结果")
                      + _group_table(entries, [e["id"] for e in checklist], titles)
                      + _examined(entries, [e["id"] for e in checklist], titles)))
    selected = kn.get("selected") or []
    entries = cov.get("pitfalls") or {}
    body = ""
    if cov.get("pitfalls_note"):
        body += f'<p class="empty">{esc(cov["pitfalls_note"])}</p>'
    body += _segmented([(label, sum(1 for e in entries.values() if e.get("status") == status), css)
                        for status, label, css in (("found", "有发现", "s1"), ("clean", "未发现", "dim"),
                                                   ("agent_failed", "失败", "crit"))], "踩坑排查结果")
    body += _group_table(entries, selected, titles) + _examined(entries, selected, titles)
    if kn.get("uncovered"):
        body += "<h5>用到了、但知识库里没有任何踩坑条目的技术</h5>" + _list(kn["uncovered"])
    parts.append(_box(f"第二轮 · 踩坑排查（{len(entries)} / {len(selected)} 项）", body))
    entries = cov.get("final") or {}
    expected = list(config.FINAL_ANGLES) + sorted((k for k in entries if k.startswith("GAP-")),
                                                  key=lambda k: int(k.split("-")[1]))
    for key in expected:
        titles.setdefault(key, f"补漏 第 {key.split('-')[1]} 轮" if key.startswith("GAP-") else key)
    parts.append(_box(f"终审 · 角度扫描与补漏（{len(entries)} / {len(expected)} 个）",
                      _segmented([(label, sum(1 for e in entries.values() if e.get("status") == status), css)
                                  for status, label, css in (("found", "有发现", "s1"), ("clean", "未发现", "dim"),
                                                             ("agent_failed", "失败", "crit"))], "终审结果")
                      + _group_table(entries, expected, titles) + _examined(entries, expected, titles)))
    units = state.cursor.get("verify_units") or []
    rows = [[u.get("key"), "、".join(u.get("ids") or []), u.get("lens"),
             "失败" if u.get("failed") else ("已验证" if u.get("done") else "未执行"),
             "P0/P1 三视角" if str(u.get("key", "")).startswith("h-") else "按文件分批"]
            for u in units]
    parts.append(_box(f"终审 · 对抗验证（{sum(1 for u in units if u.get('done'))} / {len(units)} 个单元)",
                      _table(["单元", "候选", "视角", "状态", "方式"], rows) if rows else '<p class="empty">没有需要验证的候选</p>'))
    below = [c for c in state.candidates if c.get("drop_reason") == "below_floor"]
    if below:
        parts.append(_box("成立但置信度低于下限（不上榜）",
                          _table(["编号", "位置", "结论", "置信度", "最终严重度"],
                                 [[c["id"], f"{c.get('file')}:{c.get('line')}", c.get("summary"),
                                   f"{float(c.get('confidence') or 0):.2f}", c.get("severity_final")] for c in below],
                                 numeric=(3,))))
    return "".join(parts)


def _chain(state, root) -> str:
    anchor = state.anchor or {}
    chain = state.chain or {}
    rng = anchor.get("range") or {}
    parts = []
    head = (f'<p>目标: <code>{esc(prompts.target_name(state))}</code> · <code>{esc(anchor.get("file"))}:{esc(anchor.get("line"))}</code>'
            f' · 函数体第 {esc(rng.get("start"))}-{esc(rng.get("end"))} 行 · 语言 {esc(language_of(state))}</p>')
    try:
        source = function_source(state, root) if anchor.get("file") else ""
    except OSError:
        source = ""
    if source:
        head += f'<details><summary>目标函数源码（被审原文含提示词禁用词处已遮蔽）</summary><pre>{esc(source)}</pre></details>'
    parts.append(_box("目标函数", head))
    body = f'<p style="white-space: pre-wrap">{esc(chain.get("summary"))}</p>' if chain.get("summary") else '<p class="empty">（无链路摘要）</p>'
    nodes = chain.get("nodes") or []
    body += _table(["标签", "位置", "角色", "层数", "备注"],
                   [[n.get("label"), f"{n.get('file')}:{n.get('line')}", n.get("role"), n.get("depth"), n.get("note") or ""] for n in nodes],
                   numeric=(3,))
    edges = chain.get("edges") or []
    if edges:
        body += "<h5>边</h5>" + _list(f"{e.get('from')} → {e.get('to')}（{e.get('kind', 'call')}）" for e in edges)
    for key, title in (("depth_limited", "超出层数截断"), ("unresolved", "未能解析")):
        if chain.get(key):
            body += f"<h5>{title}</h5>" + _list(chain[key])
    parts.append(_box("调用链", body))
    changed = {item.get("path") for item in (state.drift or {}).get("files") or []}
    rows = [[rel, "、".join(info.get("roles") or []), info.get("lines", "?"), info.get("reason") or "",
             "已删除" if info.get("missing") else ("运行期间变更过" if rel in changed else "")]
            for rel, info in sorted((chain.get("files") or {}).items())]
    parts.append(_box(f"文件清单（{len(rows)} 个）", _table(["路径", "角色", "行数", "纳入理由", "状态"], rows, numeric=(2,))))
    return "".join(parts)


def _knowledge(state) -> str:
    kn = state.knowledge or {}
    parts = [_box("生效的知识清单",
                  _table(["清单", "基线条数", "已学条数", "生效条数", "指纹"],
                         [["审查项 review-checklist.json", kn.get("checklist_baseline"), kn.get("checklist_learned"),
                           kn.get("checklist_count"), kn.get("checklist_sha")],
                          ["踩坑项 tech-pitfalls.json", kn.get("pitfalls_baseline"), kn.get("pitfalls_learned"),
                           kn.get("pitfalls_count"), kn.get("pitfalls_sha")]], numeric=(1, 2)))]
    merged = set(((kn.get("decision") or {}).get("merged")) or [])
    decided = bool(kn.get("decision"))
    rows = []
    for i, proposal in enumerate(kn.get("proposals") or [], 1):
        entry = proposal["entry"]
        status = "已入库" if entry["id"] in merged else ("用户未采纳" if decided else "未入库, 待用户批准")
        rows.append([str(i), "审查项" if proposal["for"] == "checklist" else "踩坑项", entry["id"], entry.get("title", ""),
                     entry.get("source", ""), proposal.get("origin", {}).get("from", ""), status])
    if rows:
        parts.append(_box("本轮提议的知识条目", _table(["编号", "类型", "id", "标题", "出处", "来源", "状态"], rows, numeric=(0,))))
    gap_ids = set(kn.get("gap_findings") or [])
    gap = [c for c in state.candidates if c.get("id") in gap_ids]
    if gap:
        parts.append(_box("只被终审或补漏找到的缺陷（审查清单的缺口）",
                          _table(["编号", "位置", "结论", "命中的轮次"],
                                 [[c["id"], f"{c.get('file')}:{c.get('line')}", c.get("title") or c.get("summary"),
                                   "、".join(sorted({SOURCE_LABEL.get(s.get("round"), "") for s in c.get("sources") or []}))]
                                  for c in gap])))
    if kn.get("uncovered"):
        parts.append(_box("用到了、但没有任何踩坑条目的技术", _list(kn["uncovered"])))
    items = (state.stack or {}).get("items") or []
    if items:
        parts.append(_box("技术栈",
                          _table(["技术", "类型", "版本", "用法", "证据", "别名", "声明出处"],
                                 [[it.get("name"), it.get("kind"), it.get("version") or "",
                                   "用到" if it.get("usage") == "used" else "仅声明", it.get("evidence") or "",
                                   "、".join(it.get("aliases") or []), it.get("declared_from") or ""] for it in items])
                          + ("<h5>声明了但不算在内的依赖</h5>" + _list(f"{x.get('name')}：{x.get('reason')}"
                                                                      for x in (state.stack or {}).get("ignored") or [])
                             if (state.stack or {}).get("ignored") else "")))
    return "".join(parts)


def render(state, root, run_dir) -> dict:
    """渲染 HTML 报告并导出台账; 返回 {file, ledger, summary}。"""
    try:
        template = TEMPLATE.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReportError(f"报告模板读取失败: {TEMPLATE} ({exc})") from exc
    found = set(re.findall(r"<!--@([A-Z_]+)@-->", template))
    if found != set(PLACEHOLDERS):
        raise ReportError(f"报告模板占位符与脚本不一致: 模板多出 {sorted(found - set(PLACEHOLDERS))}, "
                          f"缺少 {sorted(set(PLACEHOLDERS) - found)}")
    t = ledger.tally(state)
    anchor = state.anchor or {}
    rng = anchor.get("range") or {}
    state.report["rendered_at"] = state.report.get("rendered_at") or time.strftime("%Y-%m-%d %H:%M:%S")
    meta = (f"仓库 <code>{esc(state.repo.get('root'))}</code> · 运行 {esc(state.run_id)} · 建于 {esc(state.created_at)}"
            f" · 函数体第 {esc(rng.get('start'))}-{esc(rng.get('end'))} 行")
    values = {
        "TITLE": f"函数缺陷报告 · {esc(prompts.target_name(state))}",
        "TARGET": esc(prompts.target_name(state)),
        "META": meta,
        "KPIS": _kpis(t),
        "DEFECT_COUNT": str(t["kept"]),
        "OVERVIEW": _overview(state, t),
        "DEFECTS": _defects(state, t),
        "COVERAGE": _coverage(state, t),
        "CHAIN": _chain(state, root),
        "KNOWLEDGE": _knowledge(state),
        "FOOTER": (f"报告生成于 {esc(state.report.get('rendered_at'))} · 运行目录 {esc(run_dir)} · "
                   f"台账 {esc(LEDGER_FILENAME)} · 数字全部由台账计算 · "
                   f"知识指纹 审查项 {esc((state.knowledge or {}).get('checklist_sha'))} / "
                   f"踩坑项 {esc((state.knowledge or {}).get('pitfalls_sha'))}"),
    }
    html_text = re.sub(r"<!--@([A-Z_]+)@-->", lambda m: values[m.group(1)], template)
    out_dir = Path(run_dir) / config.OUT_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / REPORT_FILENAME
    path.write_text(html_text, encoding="utf-8")
    ledger_path = out_dir / LEDGER_FILENAME
    ledger_path.write_text(json.dumps({
        "run_id": state.run_id, "target": state.target, "phase": state.phase, "repo": state.repo,
        "anchor": state.anchor, "chain": {k: v for k, v in (state.chain or {}).items() if k != "files"},
        "files": (state.chain or {}).get("files") or {}, "stack": state.stack,
        "knowledge": {k: v for k, v in (state.knowledge or {}).items()
                      if k not in ("checklist", "pitfalls")},
        "candidates": state.candidates, "coverage": state.coverage, "accounting": state.accounting,
        "tally": t, "submissions": state.submissions, "drift": state.drift,
        "details": state.report.get("details") or {},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    state.report.update({"file": str(path), "ledger": str(ledger_path)})
    state.report["summary"] = chat_summary(state, t, path)
    return {"file": str(path), "ledger": str(ledger_path), "summary": state.report["summary"]}


def chat_summary(state, t: dict, report_path) -> str:
    """finish 时给聊天用的摘要: 计数 + 最该先修的 10 条 + 报告路径。"""
    kept = ledger.kept(state)
    anchor = state.anchor or {}
    lines = [f"函数 {prompts.target_name(state)}（{anchor.get('file')}:{anchor.get('line')}）三轮审查完成: "
             f"成立 {t['kept']} 条(已确认 {t['confirmed']} / 待定 {t['plausible']}), "
             f"驳回 {t['refuted']} 条, 低于置信度下限 {t['below']} 条。"]
    sev = {s: sum(1 for c in kept if c.get("severity_final") == s) for s in config.SEVERITIES}
    lines.append("严重度: " + " · ".join(f"{s} {n}" for s, n in sev.items()) + "。")
    if kept:
        lines.append("最该先修的:")
        lines += [f"{i}. [{c.get('severity_final')}][{VERDICT_LABEL.get(c.get('verdict'), '')}] "
                  f"{c.get('title') or c.get('summary')} — {c.get('file')}:{c.get('line')}" for i, c in enumerate(kept[:10], 1)]
    details = state.report.get("details") or {}
    for title, key in (("未决问题", "open_questions"), ("遗留风险", "residual_risks")):
        if details.get(key):
            lines.append(f"{title}: {details[key][0]}" + (f"（共 {len(details[key])} 条）" if len(details[key]) > 1 else ""))
    lines.append(f"报告: {report_path}")
    return "\n".join(lines)
