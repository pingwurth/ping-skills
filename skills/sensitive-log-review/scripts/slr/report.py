"""全新自包含 HTML 报告生成器（零外部依赖、浅/深色主题、交互筛选、代码上下文与 PR 摘要导出）。"""

from __future__ import annotations

from dataclasses import asdict
import json
from html import escape
from pathlib import Path

from slr.models import ReportData, atomic_write_text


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
    # HTML 不消费 pojo_summaries，剔除以大幅缩减大仓报告体积
    html_payload = {
        # 不带 repo_root：报告是拿去分享的，里面不该有扫描机的绝对路径（页面脚本不读它；merge-llm 读的是 findings.json）
        "meta": {k: v for k, v in asdict(report.meta).items() if k != "repo_root"},
        "findings": [asdict(f) for f in report.findings],
        "failures": [asdict(e) for e in report.failures],
    }
    data_json = _safe_json_for_script(html_payload)
    title = escape(f"敏感日志审查报告 · {report.meta.repo}")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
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
  display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 16px;
}}
.kpi {{
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 14px 16px; box-shadow: var(--shadow);
}}
.kpi-label {{ font-size: 12px; color: var(--muted); }}
.kpi-val {{ font-size: 28px; font-weight: 700; margin-top: 4px; }}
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
.reason {{ font-size: 14px; margin: 6px 0 10px; }}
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
        <h1 id="repoTitle">敏感日志审查报告</h1>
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
    <input class="search" id="searchInput" type="search" placeholder="搜索文件、字段、规则 ID 或原因..." />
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
const CAT_LABELS = {{ all: "全部类别", log: "日志输出", tostring: "@ToString", field: "敏感字段", comment: "POJO 注释" }};
const SRC_LABELS = {{ all: "全部来源", rule: "确定性规则", llm: "LLM 复核" }};
const PAGE_SIZE = 100;
const state = {{ sev: "ALL", cat: "all", src: "all", q: "", view: "severity", limit: PAGE_SIZE, checked: {{}} }};

function copyText(text, okMsg) {{
  // file:// 等非安全上下文下直接同步走 execCommand，避免异步 reject 后丢失用户点击手势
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

// 「已复核」勾选状态按仓库区分：目录名会重名而发现 id 不会；旧版 findings.json 没带 repo_key 时退回目录名
const REPO_KEY = "slr_checked_" + (REPORT.meta.repo_key || REPORT.meta.repo);
function parseChecked(raw) {{                     // → {{已勾选的 id: true}}；不是这个形状（坏 JSON、null、数组）就当没有勾选
  try {{
    const value = JSON.parse(raw);
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  }} catch (_) {{
    return null;
  }}
}}
try {{
  let checked = parseChecked(localStorage.getItem(REPO_KEY));
  if (!checked && REPORT.meta.repo_key) {{        // 技能升级前按目录名存的勾选：读一次并搬到新 key，升级后重扫不丢；形状不对的不搬
    // 升级前的 key 用的是原始目录名；现在的 meta.repo 是可显示名（% 写成 %25），两种拼法都找一遍
    const legacy = localStorage.getItem("slr_checked_" + REPORT.meta.repo) || localStorage.getItem("slr_checked_" + REPORT.meta.repo.replace(/%25/g, "%"));
    checked = parseChecked(legacy);
    if (checked) localStorage.setItem(REPO_KEY, legacy);
  }}
  if (checked) state.checked = checked;
}} catch (_) {{}}

function saveChecked() {{
  try {{ localStorage.setItem(REPO_KEY, JSON.stringify(state.checked)); }} catch (_) {{}}
}}

let toastTimer = null;
function toast(msg) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 1800);
}}

function esc(s) {{
  return String(s ?? "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;","'":"&#39;"}})[c]);
}}

function flat(s) {{
  // 压平换行 / 制表符：进剪贴板的摘要一行一条
  return String(s ?? "").replace(/[\\r\\n\\t]+/g, " ");
}}

function md(s) {{
  // 代码块之外的文本转义 Markdown / HTML 记号，防止被审代码借 reason 注入条目或注释
  return flat(s).replace(/[\\`*_\\[\\]<>~|]/g, c => "\\\\" + c);
}}

function code(s) {{
  // 反引号里 Markdown 不处理反斜杠转义（\\_ 会原样显示）：不转义；内容里的反引号串用更长的反引号串包住，断不了代码块
  const text = flat(s);
  const tick = "`".repeat((text.match(/`+/g) || []).reduce((m, r) => Math.max(m, r.length), 0) + 1);
  const pad = text.startsWith("`") || text.endsWith("`") ? " " : "";
  return tick + pad + text + pad + tick;
}}

function isActive(f) {{ return f.verdict !== "false_positive" && f.verdict !== "waived"; }}

function renderHeader() {{
  const m = REPORT.meta;
  const pill = document.getElementById("gatePill");
  const labels = {{ PASS: "门禁通过 PASS", BLOCKED: "门禁拦截 BLOCKED", WARN: "存在提示 WARN" }};
  pill.textContent = labels[m.gate_status] || m.gate_status;
  pill.className = "gate-pill gate-" + m.gate_status;
  document.getElementById("repoTitle").textContent = "敏感日志审查报告 · " + m.repo;
  document.getElementById("metaRow").innerHTML = [
    "基准: " + esc(m.branch),
    "模式: " + (m.mode === "full" ? "全量扫描" : "增量 Diff"),
    "时间: " + esc(m.timestamp),
    "耗时: " + m.duration_ms + "ms",
    m.llm_merged ? "已合并 LLM 复核" : "确定性规则扫描",
    ...(m.config_note ? ["项目配置: " + esc(m.config_note)] : [])
  ].map(x => "<span>" + x + "</span>").join("");

  const active = REPORT.findings.filter(isActive);
  const fp = REPORT.findings.filter(f => !isActive(f));
  const cP0 = active.filter(f => f.severity === "P0").length;
  const cP1 = active.filter(f => f.severity === "P1").length;
  const cP2 = active.filter(f => f.severity === "P2").length;

  document.getElementById("kpis").innerHTML = [
    ["P0 阻断", cP0, "kpi-p0"],
    ["P1 高危", cP1, "kpi-p1"],
    ["P2 提示", cP2, "kpi-p2"],
    ["已排除误报", fp.length, ""],
    ["扫描 Java / 失败", m.scanned_java_files + " / " + REPORT.failures.length, ""]
  ].map(([l, v, cls]) => `<div class="kpi ${{cls}}"><div class="kpi-label">${{l}}</div><div class="kpi-val">${{v}}</div></div>`).join("");

  if (fp.length) {{
    document.getElementById("fpDrawer").style.display = "";
    document.getElementById("fpSummary").textContent = `已排除误报 / 仲裁记录 (${{fp.length}})`;
    document.getElementById("fpBody").innerHTML = fp.map(f =>
      `<tr><td><code>${{esc(f.file)}}:${{f.line}}</code></td><td>${{esc(f.rule_id)}} · ${{esc(f.symbol)}}</td><td>${{esc(f.verdict)}}</td><td>${{esc(f.verdict_reason || "-")}}</td></tr>`
    ).join("");
  }}
  if (REPORT.failures.length) {{
    document.getElementById("failDrawer").style.display = "";
    document.getElementById("failSummary").textContent = `扫描失败/跳过记录 (${{REPORT.failures.length}})`;
    document.getElementById("failBody").innerHTML = REPORT.failures.map(e =>
      `<tr><td>${{esc(e.step)}}</td><td><code>${{esc(e.file)}}</code></td><td>${{esc(e.reason)}}</td></tr>`
    ).join("");
  }}
}}

function renderChips() {{
  document.getElementById("sevChips").innerHTML = ["ALL", "P0", "P1", "P2"].map(s =>
    `<button class="chip ${{state.sev === s ? "active" : ""}}" data-sev="${{s}}">${{s === "ALL" ? "全部级别" : s}}</button>`
  ).join("");
  document.getElementById("catChips").innerHTML = Object.entries(CAT_LABELS).map(([k, v]) =>
    `<button class="chip ${{state.cat === k ? "active" : ""}}" data-cat="${{k}}">${{v}}</button>`
  ).join("");
  document.getElementById("srcChips").innerHTML = Object.entries(SRC_LABELS).map(([k, v]) =>
    `<button class="chip ${{state.src === k ? "active" : ""}}" data-src="${{k}}">${{v}}</button>`
  ).join("");
}}

function renderCard(f) {{
  const isDone = !!state.checked[f.id];
  const codeHtml = (f.snippet && f.snippet.length)
    ? `<div class="codebox">${{f.snippet.map(s =>
        `<div class="code-line ${{s.hit ? "hit" : ""}}"><span class="ln">${{s.line}}</span><span>${{esc(s.code)}}</span></div>`
      ).join("")}}</div>`
    : "";
  const dataBadge = f.data_level && f.data_level !== "NONE"
    ? `<span class="badge b-neutral">${{esc(f.data_level)}} · ${{esc(f.data_category)}}</span>` : "";
  const srcBadge = f.source === "llm"
    ? `<span class="badge b-llm">LLM 语义复核</span>` : `<span class="badge b-neutral">规则 · ${{esc(f.confidence)}}</span>`;
  // 复核过的活跃发现要让人看得出「复核过」（不然和没看过的一模一样）：裁定「确认成立」的即使没写理由也算复核过
  const review = f.verdict_reason || f.verdict === "confirmed"
    ? `<span class="badge b-llm">已复核 · ${{f.verdict === "confirmed" ? "确认成立" : "留有意见"}}</span>` : "";
  return `
  <div class="card sev-${{esc(f.severity)}} ${{isDone ? "checked" : ""}}" data-id="${{esc(f.id)}}">
    <div class="card-head">
      <div class="badges">
        <span class="badge b-${{esc(f.severity)}}">${{esc(f.severity)}}</span>
        <span class="badge b-neutral">${{esc(f.rule_id)}}</span>
        ${{dataBadge}}
        ${{srcBadge}}
        ${{review}}
      </div>
      <label style="font-size:12px;color:var(--muted);cursor:pointer;">
        <input type="checkbox" class="chk" data-id="${{esc(f.id)}}" ${{isDone ? "checked" : ""}} /> 已复核
      </label>
    </div>
    <div><span class="loc" data-copy="${{esc(f.file)}}:${{f.line}}" title="点击复制路径">${{esc(f.file)}}:${{f.line}}</span> · <strong>${{esc(f.symbol)}}</strong></div>
    <div class="reason">${{esc(f.reason)}}</div>
    ${{f.verdict_reason ? `<div class="fix"><strong>复核意见：</strong>${{esc(f.verdict_reason)}}</div>` : ""}}
    ${{codeHtml}}
    <div class="fix"><strong>修复建议：</strong>${{esc(f.fix_suggestion)}}</div>
  </div>`;
}}

function renderList() {{
  const q = state.q.trim().toLowerCase();
  const items = REPORT.findings.filter(f => {{
    if (!isActive(f)) return false;
    if (state.sev !== "ALL" && f.severity !== state.sev) return false;
    if (state.cat !== "all" && f.category !== state.cat) return false;
    if (state.src !== "all" && f.source !== state.src) return false;
    if (q) {{
      const hay = (f.file + " " + f.symbol + " " + f.rule_id + " " + f.reason + " " + f.data_category).toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});

  const root = document.getElementById("listRoot");
  if (!items.length) {{
    root.innerHTML = `<div class="empty">当前筛选条件下无待处理风险项。</div>`;
    return;
  }}

  const visible = items.slice(0, state.limit);
  const moreBtn = items.length > visible.length
    ? `<div style="text-align:center;margin:18px 0;"><button class="btn" id="loadMoreBtn">显示更多（已展示 ${{visible.length}} / ${{items.length}} 条）</button></div>`
    : "";

  if (state.view === "file") {{
    const groups = new Map();
    for (const f of visible) {{
      if (!groups.has(f.file)) groups.set(f.file, []);
      groups.get(f.file).push(f);
    }}
    root.innerHTML = Array.from(groups.entries()).map(([file, arr]) =>
      `<div class="group-title">${{esc(file)}} (${{arr.length}})</div>` + arr.map(renderCard).join("")
    ).join("") + moreBtn;
  }} else {{
    const groups = new Map([["P0", []], ["P1", []], ["P2", []]]);
    for (const f of visible) (groups.get(f.severity) || groups.get("P2")).push(f);
    const names = {{ P0: "P0 阻断级（必须修复）", P1: "P1 高危级（强烈建议修复）", P2: "P2 提示级（建议复核）" }};
    root.innerHTML = Array.from(groups.entries())
      .filter(([, arr]) => arr.length)
      .map(([sev, arr]) => `<div class="group-title">${{names[sev]}} · ${{arr.length}}</div>` + arr.map(renderCard).join(""))
      .join("") + moreBtn;
  }}
}}

document.addEventListener("click", e => {{
  if (e.target && e.target.id === "loadMoreBtn") {{
    state.limit += PAGE_SIZE;
    renderList();
    return;
  }}
  const sevBtn = e.target.closest("[data-sev]");
  if (sevBtn) {{ state.sev = sevBtn.dataset.sev; state.limit = PAGE_SIZE; renderChips(); renderList(); return; }}
  const catBtn = e.target.closest("[data-cat]");
  if (catBtn) {{ state.cat = catBtn.dataset.cat; state.limit = PAGE_SIZE; renderChips(); renderList(); return; }}
  const srcBtn = e.target.closest("[data-src]");
  if (srcBtn) {{ state.src = srcBtn.dataset.src; state.limit = PAGE_SIZE; renderChips(); renderList(); return; }}
  const loc = e.target.closest("[data-copy]");
  if (loc) {{
    copyText(loc.dataset.copy, "已复制: " + loc.dataset.copy);
    return;
  }}
}});

document.addEventListener("change", e => {{
  if (e.target.classList.contains("chk")) {{
    state.checked[e.target.dataset.id] = e.target.checked;
    saveChecked();
    renderList();
  }}
}});

document.getElementById("searchInput").addEventListener("input", e => {{
  state.q = e.target.value;
  state.limit = PAGE_SIZE;
  renderList();
}});

document.getElementById("viewBtn").addEventListener("click", e => {{
  state.view = state.view === "severity" ? "file" : "severity";
  state.limit = PAGE_SIZE;
  e.target.textContent = state.view === "severity" ? "视图：按风险级别" : "视图：按文件分组";
  renderList();
}});

document.getElementById("themeBtn").addEventListener("click", () => {{
  const root = document.documentElement;
  const cur = root.getAttribute("data-theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  root.setAttribute("data-theme", cur === "dark" ? "light" : "dark");
}});

document.getElementById("copyMdBtn").addEventListener("click", () => {{
  const active = REPORT.findings.filter(isActive);
  const lines = [
    `### 敏感日志审查摘要 (${{REPORT.meta.gate_status}})`,
    `- 仓库: ${{code(REPORT.meta.repo)}} | 基准: ${{code(REPORT.meta.branch)}} | 扫描文件: ${{REPORT.meta.scanned_java_files}}`,
    `- 统计: P0=${{active.filter(f=>f.severity==="P0").length}}, P1=${{active.filter(f=>f.severity==="P1").length}}, P2=${{active.filter(f=>f.severity==="P2").length}}`,
    ""
  ];
  for (const f of active.slice(0, 20)) {{
    lines.push(`- **[${{f.severity}}]** ${{code(f.file + ":" + f.line)}} (${{f.rule_id}}) — ${{md(f.reason)}}`);
  }}
  if (active.length > 20) {{
    lines.push(`- ... 其余 ${{active.length - 20}} 条见完整 HTML 报告`);
  }}
  copyText(lines.join("\\n"), "已复制 Markdown 摘要");
}});

renderHeader();
renderChips();
renderList();
</script>
</body>
</html>
"""


def write_html_report(report: ReportData, out_path: Path) -> None:
    # 与 findings.json 共用同一个原子写：扫描中途被杀时不留半份新报告
    atomic_write_text(out_path, render_html(report))
