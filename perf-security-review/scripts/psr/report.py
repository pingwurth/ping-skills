"""自包含单文件交互式 HTML 报告生成器（零外部依赖、浅/深色主题、多维筛选、100 条分页、PR 摘要复制）。"""

from __future__ import annotations

import json
from dataclasses import asdict
from html import escape
from pathlib import Path

from psr.models import ReportData


def _safe_json_for_script(obj: object) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )


def render_html(report: ReportData) -> str:
    html_payload = {
        "meta": asdict(report.meta),
        "findings": [asdict(f) for f in report.findings],
        "failures": [asdict(e) for e in report.failures],
    }
    data_json = _safe_json_for_script(html_payload)
    title = escape(f"性能/SQL/安全专项审查报告 · {report.meta.repo}")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" href="data:,">
<title>{title}</title>
<style>
:root {{
  --bg: #f6f8fa;
  --surface: #ffffff;
  --surface-2: #f1f5f9;
  --border: #e2e8f0;
  --text: #0f172a;
  --muted: #64748b;
  --p0: #dc2626;
  --p0-bg: #fef2f2;
  --p0-bd: #fecaca;
  --p1: #d97706;
  --p1-bg: #fffbeb;
  --p1-bd: #fde68a;
  --p2: #2563eb;
  --p2-bg: #eff6ff;
  --p2-bd: #bfdbfe;
  --ok: #16a34a;
  --ok-bg: #f0fdf4;
  --ok-bd: #bbf7d0;
  --code-bg: #0f172a;
  --code-fg: #e2e8f0;
  --code-hit: rgba(239, 68, 68, 0.22);
  --accent: #0ea5e9;
  --radius: 10px;
  --shadow: 0 1px 3px rgba(15, 23, 42, 0.06);
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --border: #263244;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --p0: #f87171;
    --p0-bg: rgba(239, 68, 68, 0.14);
    --p0-bd: rgba(248, 113, 113, 0.35);
    --p1: #fbbf24;
    --p1-bg: rgba(245, 158, 11, 0.14);
    --p1-bd: rgba(251, 191, 36, 0.35);
    --p2: #60a5fa;
    --p2-bg: rgba(59, 130, 246, 0.14);
    --p2-bd: rgba(96, 165, 250, 0.35);
    --ok: #4ade80;
    --ok-bg: rgba(34, 197, 94, 0.14);
    --ok-bd: rgba(74, 222, 128, 0.35);
    --code-bg: #070b14;
    --code-fg: #e2e8f0;
    --code-hit: rgba(248, 113, 113, 0.24);
  }}
}}
:root[data-theme="dark"] {{
  --bg: #0b1120;
  --surface: #111827;
  --surface-2: #1e293b;
  --border: #263244;
  --text: #f1f5f9;
  --muted: #94a3b8;
  --p0: #f87171;
  --p0-bg: rgba(239, 68, 68, 0.14);
  --p0-bd: rgba(248, 113, 113, 0.35);
  --p1: #fbbf24;
  --p1-bg: rgba(245, 158, 11, 0.14);
  --p1-bd: rgba(251, 191, 36, 0.35);
  --p2: #60a5fa;
  --p2-bg: rgba(59, 130, 246, 0.14);
  --p2-bd: rgba(96, 165, 250, 0.35);
  --ok: #4ade80;
  --ok-bg: rgba(34, 197, 94, 0.14);
  --ok-bd: rgba(74, 222, 128, 0.35);
  --code-bg: #070b14;
  --code-fg: #e2e8f0;
  --code-hit: rgba(248, 113, 113, 0.24);
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  line-height: 1.55;
}}
.wrap {{ max-width: 1180px; margin: 0 auto; padding: 20px 16px 48px; }}
.banner {{
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 16px;
  padding: 20px 24px; border-radius: var(--radius); background: var(--surface);
  border: 1px solid var(--border); box-shadow: var(--shadow); margin-bottom: 16px;
}}
.banner-left {{ display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }}
.gate-pill {{
  font-weight: 700; font-size: 13px; letter-spacing: .04em; padding: 6px 12px;
  border-radius: 999px; border: 1px solid transparent;
}}
.gate-PASS {{ color: var(--ok); background: var(--ok-bg); border-color: var(--ok-bd); }}
.gate-BLOCKED {{ color: var(--p0); background: var(--p0-bg); border-color: var(--p0-bd); }}
.gate-WARN {{ color: var(--p1); background: var(--p1-bg); border-color: var(--p1-bd); }}
.banner h1 {{ margin: 0; font-size: 20px; font-weight: 700; }}
.meta-row {{ font-size: 13px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 12px; margin-top: 4px; }}
.actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
.btn {{
  cursor: pointer; border: 1px solid var(--border); background: var(--surface-2); color: var(--text);
  padding: 7px 12px; border-radius: 8px; font-size: 13px; font-weight: 500;
}}
.btn:hover {{ border-color: var(--accent); }}
.kpis {{
  display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 16px;
}}
.kpi {{
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 14px 16px; box-shadow: var(--shadow);
}}
.kpi-label {{ font-size: 12px; color: var(--muted); }}
.kpi-val {{ font-size: 26px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }}
.kpi-p0 .kpi-val {{ color: var(--p0); }}
.kpi-p1 .kpi-val {{ color: var(--p1); }}
.kpi-p2 .kpi-val {{ color: var(--p2); }}
.toolbar {{
  display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between;
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 12px 16px; margin-bottom: 16px;
}}
.chips {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
.chip {{
  cursor: pointer; border: 1px solid var(--border); background: var(--surface-2); color: var(--text);
  padding: 5px 10px; border-radius: 999px; font-size: 12px; font-weight: 500;
}}
.chip.active {{ background: var(--text); color: var(--surface); border-color: var(--text); }}
.search {{
  border: 1px solid var(--border); background: var(--bg); color: var(--text);
  padding: 7px 12px; border-radius: 8px; font-size: 13px; min-width: 220px;
}}
.group-title {{
  font-size: 14px; font-weight: 700; color: var(--muted); margin: 20px 0 10px;
  display: flex; align-items: center; gap: 8px;
}}
.card {{
  background: var(--surface); border: 1px solid var(--border); border-left: 4px solid var(--border);
  border-radius: var(--radius); padding: 16px 18px; margin-bottom: 12px; box-shadow: var(--shadow);
}}
.card.sev-P0 {{ border-left-color: var(--p0); }}
.card.sev-P1 {{ border-left-color: var(--p1); }}
.card.sev-P2 {{ border-left-color: var(--p2); }}
.card.checked {{ opacity: 0.62; }}
.card-head {{
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px;
}}
.badges {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
.badge {{
  font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 6px; border: 1px solid transparent;
}}
.b-P0 {{ color: var(--p0); background: var(--p0-bg); border-color: var(--p0-bd); }}
.b-P1 {{ color: var(--p1); background: var(--p1-bg); border-color: var(--p1-bd); }}
.b-P2 {{ color: var(--p2); background: var(--p2-bg); border-color: var(--p2-bd); }}
.b-neutral {{ color: var(--muted); background: var(--surface-2); border-color: var(--border); font-weight: 500; }}
.b-llm {{ color: #7c3aed; background: rgba(124, 58, 237, 0.12); border-color: rgba(124, 58, 237, 0.3); }}
.loc {{
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px;
  color: var(--accent); cursor: pointer; word-break: break-all;
}}
.loc:hover {{ text-decoration: underline; }}
.reason {{ font-size: 14px; margin: 6px 0 8px; }}
.evidence {{ font-size: 12px; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; margin-bottom: 6px; }}
.codebox {{
  background: var(--code-bg); color: var(--code-fg); border-radius: 8px; padding: 10px 0;
  overflow-x: auto; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12.5px;
  margin: 8px 0 10px;
}}
.code-line {{ display: flex; padding: 1px 12px; white-space: pre; }}
.code-line.hit {{ background: var(--code-hit); }}
.ln {{ width: 44px; flex-shrink: 0; color: #64748b; user-select: none; text-align: right; padding-right: 12px; }}
.fix {{
  font-size: 13px; background: var(--surface-2); border-radius: 8px; padding: 9px 12px;
  color: var(--text); border: 1px solid var(--border);
}}
.fix strong {{ color: var(--ok); }}
.empty {{
  text-align: center; padding: 40px 16px; background: var(--surface); border: 1px dashed var(--border);
  border-radius: var(--radius); color: var(--muted);
}}
.pager {{ text-align: center; margin: 16px 0; }}
details.drawer {{
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 12px 16px; margin-top: 16px;
}}
details.drawer summary {{ cursor: pointer; font-weight: 600; font-size: 14px; }}
.mini-table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }}
.mini-table th, .mini-table td {{
  text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); word-break: break-word;
}}
.toast {{
  position: fixed; bottom: 20px; right: 20px; background: var(--text); color: var(--surface);
  padding: 8px 14px; border-radius: 8px; font-size: 13px; opacity: 0; transition: opacity .2s;
  pointer-events: none;
}}
.toast.show {{ opacity: 1; }}
@media print {{
  .toolbar, .actions, .toast {{ display: none !important; }}
  .card {{ break-inside: avoid; }}
}}
</style>
</head>
<body>
<div class="wrap">
  <div class="banner">
    <div class="banner-left">
      <span id="gatePill" class="gate-pill"></span>
      <div>
        <h1 id="repoTitle">性能 / SQL / 安全专项审查报告</h1>
        <div id="metaRow" class="meta-row"></div>
      </div>
    </div>
    <div class="actions">
      <button class="btn" id="copyMdBtn">复制 PR 摘要</button>
      <button class="btn" id="viewBtn">视图：按风险级别</button>
      <button class="btn" id="themeBtn">切换主题</button>
    </div>
  </div>

  <div id="kpis" class="kpis"></div>

  <div class="toolbar">
    <div class="chips" id="sevChips"></div>
    <div class="chips" id="catChips"></div>
    <div class="chips" id="srcChips"></div>
    <input class="search" id="searchInput" type="search" placeholder="搜索文件、规则 ID、符号或原因..." />
  </div>

  <div id="listRoot"></div>

  <details class="drawer" id="fpDrawer" style="display:none">
    <summary id="fpSummary"></summary>
    <table class="mini-table">
      <thead><tr><th>位置</th><th>规则 / 符号</th><th>状态</th><th>仲裁依据</th></tr></thead>
      <tbody id="fpBody"></tbody>
    </table>
  </details>

  <details class="drawer" id="failDrawer" style="display:none">
    <summary id="failSummary"></summary>
    <table class="mini-table">
      <thead><tr><th>阶段</th><th>文件</th><th>原因</th></tr></thead>
      <tbody id="failBody"></tbody>
    </table>
  </details>
</div>
<div id="toast" class="toast"></div>

<script>
const REPORT = {data_json};
const CAT_LABELS = {{ all: "全部维度", perf: "性能/SQL", security: "通用安全", change: "变更风险" }};
const SRC_LABELS = {{ all: "全部来源", rule: "确定性规则", llm: "LLM 复核" }};
const PAGE_SIZE = 100;
const state = {{ sev: "ALL", cat: "all", src: "all", q: "", view: "severity", limit: PAGE_SIZE, checked: {{}} }};

function esc(s) {{
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}}

function toast(msg) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(window.__psrToastTimer);
  window.__psrToastTimer = setTimeout(() => el.classList.remove("show"), 2000);
}}

function copyText(text, okMsg) {{
  if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(text).then(() => toast(okMsg)).catch(() => fallbackCopy(text, okMsg));
  }} else {{
    fallbackCopy(text, okMsg);
  }}
}}

function fallbackCopy(text, okMsg) {{
  try {{
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    toast(ok ? okMsg : "复制失败，请手动选中复制");
  }} catch (_) {{
    toast("复制失败，请手动选中复制");
  }}
}}

const CHECK_STORAGE_KEY = "psr_checked_" + REPORT.meta.repo + "|" + REPORT.meta.branch + "|" + REPORT.meta.mode + "|" + REPORT.meta.timestamp;

try {{
  const saved = localStorage.getItem(CHECK_STORAGE_KEY);
  if (saved) state.checked = JSON.parse(saved);
}} catch (_) {{}}

function saveChecked() {{
  try {{
    localStorage.setItem(CHECK_STORAGE_KEY, JSON.stringify(state.checked));
  }} catch (_) {{}}
}}

function isActiveFinding(f) {{
  return f.verdict !== "false_positive" && f.verdict !== "waived";
}}

function renderHeaderAndKpis() {{
  const m = REPORT.meta;
  const pill = document.getElementById("gatePill");
  pill.textContent = m.gate_status === "BLOCKED" ? "BLOCKED · 门禁拦截" : m.gate_status === "WARN" ? "WARN · 需关注" : "PASS · 审查通过";
  pill.className = "gate-pill gate-" + m.gate_status;

  document.getElementById("repoTitle").textContent = "性能 / SQL / 安全专项审查 · " + m.repo;
  const bd = m.file_breakdown || {{}};
  const bdText = Object.entries(bd).filter(([, v]) => v > 0).map(([k, v]) => k + ":" + v).join(" / ") || "0";
  document.getElementById("metaRow").innerHTML = [
    "<span>模式: " + esc(m.mode) + " (" + esc(m.branch) + ")</span>",
    "<span>扫描文件: " + esc(m.scanned_files) + " (" + esc(bdText) + ")</span>",
    "<span>耗时: " + esc(m.duration_ms) + "ms</span>",
    "<span>阻断门槛: " + esc((m.fail_on || []).join(",") || "无") + "</span>",
    m.llm_merged ? "<span>已合并 LLM 复核</span>" : "<span>纯确定性扫描</span>"
  ].join("");

  const active = REPORT.findings.filter(isActiveFinding);
  const countSev = (sv) => active.filter(f => f.severity === sv).length;
  const countCat = (c) => active.filter(f => f.category === c).length;
  document.getElementById("kpis").innerHTML = [
    {{ cls: "kpi-p0", label: "P0 红线阻断", val: countSev("P0") }},
    {{ cls: "kpi-p1", label: "P1 高危风险", val: countSev("P1") }},
    {{ cls: "kpi-p2", label: "P2 启发提示", val: countSev("P2") }},
    {{ cls: "", label: "性能 / SQL", val: countCat("perf") }},
    {{ cls: "", label: "通用安全", val: countCat("security") }},
    {{ cls: "", label: "变更风险", val: countCat("change") }}
  ].map(k => '<div class="kpi ' + k.cls + '"><div class="kpi-label">' + k.label + '</div><div class="kpi-val">' + k.val + '</div></div>').join("");
}}

function renderChips() {{
  const sevs = ["ALL", "P0", "P1", "P2"];
  document.getElementById("sevChips").innerHTML = sevs.map(s =>
    '<button class="chip ' + (state.sev === s ? "active" : "") + '" data-sev="' + s + '">' + (s === "ALL" ? "全部级别" : s) + "</button>"
  ).join("");
  document.getElementById("catChips").innerHTML = Object.entries(CAT_LABELS).map(([k, v]) =>
    '<button class="chip ' + (state.cat === k ? "active" : "") + '" data-cat="' + k + '">' + v + "</button>"
  ).join("");
  document.getElementById("srcChips").innerHTML = Object.entries(SRC_LABELS).map(([k, v]) =>
    '<button class="chip ' + (state.src === k ? "active" : "") + '" data-src="' + k + '">' + v + "</button>"
  ).join("");

  document.querySelectorAll("[data-sev]").forEach(b => b.onclick = () => {{ state.sev = b.dataset.sev; state.limit = PAGE_SIZE; renderAll(); }});
  document.querySelectorAll("[data-cat]").forEach(b => b.onclick = () => {{ state.cat = b.dataset.cat; state.limit = PAGE_SIZE; renderAll(); }});
  document.querySelectorAll("[data-src]").forEach(b => b.onclick = () => {{ state.src = b.dataset.src; state.limit = PAGE_SIZE; renderAll(); }});
}}

function filteredActive() {{
  const q = state.q.trim().toLowerCase();
  return REPORT.findings.filter(f => {{
    if (!isActiveFinding(f)) return false;
    if (state.sev !== "ALL" && f.severity !== state.sev) return false;
    if (state.cat !== "all" && f.category !== state.cat) return false;
    if (state.src !== "all" && f.source !== state.src) return false;
    if (q) {{
      const hay = (f.file + " " + f.rule_id + " " + f.symbol + " " + f.reason + " " + (f.evidence || "")).toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});
}}

function renderCard(f) {{
  const loc = f.file + ":" + f.line;
  const checked = !!state.checked[f.id];
  const snipHtml = (f.snippet || []).length
    ? '<div class="codebox">' + f.snippet.map(s =>
        '<div class="code-line ' + (s.hit ? "hit" : "") + '"><span class="ln">' + s.line + "</span><span>" + esc(s.code) + "</span></div>"
      ).join("") + "</div>"
    : "";
  const evHtml = f.evidence ? '<div class="evidence">证据: ' + esc(f.evidence) + "</div>" : "";
  const vrHtml = f.verdict_reason ? '<div class="evidence">仲裁: [' + esc(f.verdict) + "] " + esc(f.verdict_reason) + "</div>" : "";
  return (
    '<div class="card sev-' + esc(f.severity) + (checked ? " checked" : "") + '" data-fid="' + esc(f.id) + '">' +
      '<div class="card-head">' +
        '<div class="badges">' +
          '<input type="checkbox" class="chk" data-chk="' + esc(f.id) + '" ' + (checked ? "checked" : "") + ' title="标记已阅/已处理" />' +
          '<span class="badge b-' + esc(f.severity) + '">' + esc(f.severity) + "</span>" +
          '<span class="badge b-neutral">' + esc(CAT_LABELS[f.category] || f.category) + "</span>" +
          '<span class="badge b-neutral">' + esc(f.rule_id) + "</span>" +
          '<span class="badge b-neutral">置信: ' + esc(f.confidence) + "</span>" +
          (f.source === "llm" ? '<span class="badge b-llm">LLM 复核</span>' : "") +
        "</div>" +
        '<span class="loc" data-copy="' + esc(loc) + '" title="点击复制文件路径与行号">' + esc(loc) + "</span>" +
      "</div>" +
      '<div class="reason">' + esc(f.reason) + "</div>" +
      evHtml + vrHtml + snipHtml +
      '<div class="fix"><strong>修复建议：</strong>' + esc(f.fix_suggestion) + "</div>" +
    "</div>"
  );
}}

function renderList() {{
  const items = filteredActive();
  const root = document.getElementById("listRoot");
  if (!items.length) {{
    root.innerHTML = '<div class="empty">当前筛选条件下无活跃风险发现。</div>';
    return;
  }}
  const slice = items.slice(0, state.limit);
  const groups = new Map();
  for (const f of slice) {{
    const key = state.view === "file" ? f.file : (f.severity + " 级别风险");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(f);
  }}
  let html = "";
  for (const [gTitle, arr] of groups.entries()) {{
    html += '<div class="group-title">' + esc(gTitle) + " (" + arr.length + ")</div>";
    html += arr.map(renderCard).join("");
  }}
  if (items.length > slice.length) {{
    html += '<div class="pager"><button class="btn" id="moreBtn">加载更多（已显示 ' + slice.length + " / " + items.length + "）</button></div>";
  }}
  root.innerHTML = html;

  root.querySelectorAll("[data-copy]").forEach(el => {{
    el.onclick = () => copyText(el.dataset.copy, "已复制: " + el.dataset.copy);
  }});
  root.querySelectorAll("[data-chk]").forEach(cb => {{
    cb.onchange = () => {{
      if (cb.checked) state.checked[cb.dataset.chk] = true;
      else delete state.checked[cb.dataset.chk];
      saveChecked();
      cb.closest(".card").classList.toggle("checked", cb.checked);
    }};
  }});
  const more = document.getElementById("moreBtn");
  if (more) more.onclick = () => {{ state.limit += PAGE_SIZE; renderList(); }};
}}

function renderDrawers() {{
  const excluded = REPORT.findings.filter(f => !isActiveFinding(f));
  const fpDrawer = document.getElementById("fpDrawer");
  if (excluded.length) {{
    fpDrawer.style.display = "block";
    document.getElementById("fpSummary").textContent = "已排除 / 误报 / 豁免项 (" + excluded.length + ")";
    document.getElementById("fpBody").innerHTML = excluded.map(f =>
      "<tr><td>" + esc(f.file + ":" + f.line) + "</td><td>" + esc(f.rule_id + " / " + f.symbol) + "</td><td>" + esc(f.verdict) + "</td><td>" + esc(f.verdict_reason || "-") + "</td></tr>"
    ).join("");
  }}
  const fails = REPORT.failures || [];
  const failDrawer = document.getElementById("failDrawer");
  if (fails.length) {{
    failDrawer.style.display = "block";
    document.getElementById("failSummary").textContent = "解析/扫描异常文件 (" + fails.length + ")";
    document.getElementById("failBody").innerHTML = fails.map(e =>
      "<tr><td>" + esc(e.step) + "</td><td>" + esc(e.file) + "</td><td>" + esc(e.reason) + "</td></tr>"
    ).join("");
  }}
}}

function mdSafe(s) {{
  return String(s == null ? "" : s).replace(/[\\r\\n]+/g, " ").replace(/`/g, "'").trim();
}}

function buildPrMarkdown() {{
  const m = REPORT.meta;
  const active = REPORT.findings.filter(isActiveFinding);
  const p0 = active.filter(f => f.severity === "P0").length;
  const p1 = active.filter(f => f.severity === "P1").length;
  const p2 = active.filter(f => f.severity === "P2").length;
  const lines = [
    "### 性能 / SQL / 安全专项审查结果（" + mdSafe(m.gate_status) + "）",
    "- 仓库 / 基准: `" + mdSafe(m.repo) + "` (" + mdSafe(m.mode) + " vs `" + mdSafe(m.branch) + "`)",
    "- 活跃发现: **P0=" + p0 + "**, **P1=" + p1 + "**, **P2=" + p2 + "**（扫描 " + m.scanned_files + " 个文件）",
    ""
  ];
  const top = active.slice(0, 30);
  for (const f of top) {{
    lines.push("- **[" + mdSafe(f.severity) + "][" + mdSafe(f.rule_id) + "]** `" + mdSafe(f.file) + ":" + f.line + "` — " + mdSafe(f.reason));
  }}
  if (active.length > top.length) {{
    lines.push("- ...其余 " + (active.length - top.length) + " 条请查看完整 HTML 报告");
  }}
  return lines.join("\\n");
}}

document.getElementById("searchInput").oninput = (e) => {{ state.q = e.target.value; state.limit = PAGE_SIZE; renderList(); }};
document.getElementById("viewBtn").onclick = () => {{
  state.view = state.view === "severity" ? "file" : "severity";
  document.getElementById("viewBtn").textContent = state.view === "severity" ? "视图：按风险级别" : "视图：按文件分组";
  renderList();
}};
document.getElementById("copyMdBtn").onclick = () => copyText(buildPrMarkdown(), "已复制 PR 摘要 Markdown");
document.getElementById("themeBtn").onclick = () => {{
  const root = document.documentElement;
  const current = root.getAttribute("data-theme") || (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  root.setAttribute("data-theme", current === "dark" ? "light" : "dark");
}};

function renderAll() {{
  renderHeaderAndKpis();
  renderChips();
  renderList();
  renderDrawers();
}}
renderAll();
</script>
</body>
</html>
"""


def write_html_report(report: ReportData, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(render_html(report), encoding="utf-8")
    tmp.replace(out_path)
    return out_path
