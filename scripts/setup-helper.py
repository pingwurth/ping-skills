#!/usr/bin/env python3
"""ping-skills setup helper (pure Python 3 stdlib).

Handles structured config merges (JSON/JSONC/TOML) with atomic writes and backups,
local Git hook marker injection, GitHub/GitLab CI template rendering, repo probing,
and offline bundle manifest creation/verification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None

AGENTS = ("claude", "qwen", "qoder", "opencode", "codex", "grok")
RUN_STAMP = os.environ.get("SETUP_RUN_STAMP") or time.strftime("%Y%m%d-%H%M%S")
_BACKED_UP: set = set()


class ConfigError(RuntimeError):
    """Raised when an existing config file cannot be parsed safely."""


# ── Atomic I/O & backups ──────────────────────────────────────────────────────

def _backup_once(path: Path) -> Optional[Path]:
    key = str(path.resolve())
    if key in _BACKED_UP or not path.exists():
        return None
    backup = path.with_name(f"{path.name}.bak.{RUN_STAMP}")
    shutil.copy2(path, backup)
    _BACKED_UP.add(key)
    return backup


def safe_write(
    path: Path,
    content: str,
    *,
    dry_run: bool = False,
    executable: bool = False,
) -> Tuple[str, Optional[Path]]:
    """Atomically write UTF-8 text, preserving permissions and creating a backup."""
    existed = path.exists()
    if existed:
        try:
            old = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"无法读取现有文件 {path}: {exc}") from exc
        if old == content:
            return "unchanged", None

    if dry_run:
        return ("would-update" if existed else "would-create"), None

    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_once(path) if existed else None

    mode = path.stat().st_mode if existed else (0o755 if executable else 0o644)
    if executable:
        mode |= stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH

    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_path, stat.S_IMODE(mode))
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return ("updated" if existed else "created"), backup


# ── JSON / JSONC parsing ──────────────────────────────────────────────────────

def _strip_jsonc(text: str) -> str:
    """Strip //, /* */ comments and trailing commas outside string literals."""
    out: List[str] = []
    i, n = 0, len(text)
    in_str = False
    esc = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    cleaned = "".join(out)
    # Remove trailing commas before } or ] (outside strings is sufficient for standard configs)
    return re.sub(r",(\s*[}\]])", r"\1", cleaned)


def load_json_object(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"无法读取 {path}: {exc}") from exc
    if not raw.strip():
        return {}
    text = _strip_jsonc(raw) if path.suffix == ".jsonc" else raw
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"JSON 语法错误，拒绝覆盖 {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"期望根对象为 JSON dict，实际为 {type(data).__name__}: {path}")
    return data


# ── TOML section-aware updater (preserves unrelated comments & keys) ──────────

def _toml_quote(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, str):
        return _toml_quote(val)
    if isinstance(val, list):
        return "[" + ", ".join(_toml_value(x) for x in val) + "]"
    raise TypeError(f"Unsupported TOML value: {val!r}")


def _validate_toml(text: str, path: Path) -> None:
    if tomllib is None:
        return
    try:
        tomllib.loads(text)
    except Exception as exc:
        raise ConfigError(f"生成的 TOML 校验失败，已中止写入 {path}: {exc}") from exc


def _find_toml_section(lines: List[str], header: str) -> Optional[Tuple[int, int]]:
    """Return (start_idx, end_idx) for an exact [header] section."""
    target = header.strip()
    start = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            # Strip trailing inline comment outside quotes
            head = stripped.split("#", 1)[0].strip()
            if start is None:
                if head == target:
                    start = idx
            else:
                return start, idx
        elif start is not None and stripped.startswith("[["):
            return start, idx
    if start is not None:
        return start, len(lines)
    return None


def upsert_toml_table(text: str, header: str, entries: List[Tuple[str, Any]]) -> str:
    lines = text.splitlines()
    block = [header] + [f"{k} = {_toml_value(v)}" for k, v in entries]
    span = _find_toml_section(lines, header)
    if span is not None:
        s, e = span
        # Keep trailing blank line if there is a next section
        new_lines = lines[:s] + block
        if e < len(lines):
            new_lines.append("")
        new_lines.extend(lines[e:])
    else:
        new_lines = list(lines)
        if new_lines and new_lines[-1].strip() != "":
            new_lines.append("")
        new_lines.extend(block)
    return "\n".join(new_lines).rstrip("\n") + "\n"


def ensure_toml_flag(text: str, section: str, key: str, value: Any) -> str:
    header = f"[{section}]"
    lines = text.splitlines()
    kv_line = f"{key} = {_toml_value(value)}"
    span = _find_toml_section(lines, header)
    if span is None:
        if lines and lines[-1].strip() != "":
            lines.append("")
        lines.extend([header, kv_line])
        return "\n".join(lines).rstrip("\n") + "\n"

    s, e = span
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for idx in range(s + 1, e):
        if key_re.match(lines[idx]):
            lines[idx] = kv_line
            return "\n".join(lines).rstrip("\n") + "\n"
    insert_at = e
    while insert_at > s + 1 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    lines.insert(insert_at, kv_line)
    return "\n".join(lines).rstrip("\n") + "\n"


# ── MCP configuration ─────────────────────────────────────────────────────────

def _mcp_spec(server: str, agent: str) -> Tuple[str, List[str]]:
    if server == "codegraph":
        return "codegraph", ["serve", "--mcp"]
    if server == "openwiki":
        host = agent if agent in ("claude", "opencode", "codex") else "claude"
        return "openwiki", ["mcp", "--host", host]
    if server == "playwright":
        return "npx", ["-y", "@playwright/mcp@latest"]
    raise ValueError(f"未知 MCP 服务: {server}")


def _mcp_target_path(agent: str, scope: str, project: Optional[Path]) -> Path:
    home = Path.home()
    if scope == "project":
        if project is None:
            raise ValueError("project scope 需要 --project")
        if agent in ("claude", "qwen", "qoder"):
            return project / ".mcp.json"
        if agent == "opencode":
            return project / "opencode.json"
        if agent == "codex":
            return project / ".codex" / "config.toml"
        if agent == "grok":
            return project / ".grok" / "config.toml"
    else:
        if agent == "claude":
            return home / ".claude.json"
        if agent == "qwen":
            return home / ".qwen" / "settings.json"
        if agent == "qoder":
            # Qoder CLI 的用户级 MCP 配置在 settings.json（~/.qoder/mcp.json 是 Qoder IDE 的文件）
            return home / ".qoder" / "settings.json"
        if agent == "opencode":
            return home / ".config" / "opencode" / "opencode.json"
        if agent == "codex":
            return home / ".codex" / "config.toml"
        if agent == "grok":
            return home / ".grok" / "config.toml"
    raise ValueError(f"未知 Agent 或 scope: {agent}/{scope}")


def cmd_configure_mcp(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve() if args.project else None
    servers = [s.strip() for s in args.servers.split(",") if s.strip()]
    target = _mcp_target_path(args.agent, args.scope, project)

    if args.agent in ("codex", "grok"):
        text = target.read_text(encoding="utf-8") if target.exists() else ""
        if text.strip():
            _validate_toml(text, target)
        for srv in servers:
            cmd, cmd_args = _mcp_spec(srv, args.agent)
            table = f"[mcp_servers.{srv}]" if re.match(r"^[A-Za-z0-9_-]+$", srv) else f'[mcp_servers."{srv}"]'
            text = upsert_toml_table(text, table, [("command", cmd), ("args", cmd_args)])
        _validate_toml(text, target)
        status, backup = safe_write(target, text, dry_run=args.dry_run)
    elif args.agent == "opencode":
        data = load_json_object(target)
        mcp = data.get("mcp")
        if mcp is None:
            mcp = {}
        elif not isinstance(mcp, dict):
            raise ConfigError(f"{target} 中的 mcp 字段不是对象，拒绝覆盖")
        for srv in servers:
            cmd, cmd_args = _mcp_spec(srv, args.agent)
            mcp[srv] = {"type": "local", "command": [cmd, *cmd_args], "enabled": True}
        data.setdefault("$schema", "https://opencode.ai/config.json")
        data["mcp"] = mcp
        status, backup = safe_write(
            target, json.dumps(data, ensure_ascii=False, indent=2) + "\n", dry_run=args.dry_run
        )
    else:
        data = load_json_object(target)
        mcp_servers = data.get("mcpServers")
        if mcp_servers is None:
            mcp_servers = {}
        elif not isinstance(mcp_servers, dict):
            raise ConfigError(f"{target} 中的 mcpServers 字段不是对象，拒绝覆盖")
        for srv in servers:
            cmd, cmd_args = _mcp_spec(srv, args.agent)
            entry: Dict[str, Any] = {"type": "stdio", "command": cmd, "args": cmd_args}
            mcp_servers[srv] = entry
        data["mcpServers"] = mcp_servers
        status, backup = safe_write(
            target, json.dumps(data, ensure_ascii=False, indent=2) + "\n", dry_run=args.dry_run
        )

    print(json.dumps({
        "agent": args.agent,
        "scope": args.scope,
        "path": str(target),
        "status": status,
        "backup": str(backup) if backup else None,
        "servers": servers,
    }, ensure_ascii=False))
    return 0


# ── Agent Hook configuration ──────────────────────────────────────────────────

def _kw_session_start_cmd(kw_path: str) -> str:
    py_code = (
        "import json,subprocess,sys; "
        f"r=subprocess.run([sys.executable,{json.dumps(kw_path)},\"refresh\",\"--repo\",\".\",\"--check\",\"--json\"],"
        "capture_output=True,text=True); "
        "d=json.loads(r.stdout) if r.stdout.startswith(\"{\") else {}; "
        "ow=d.get(\"openwiki\",{}).get(\"stale_pages\",[]); "
        "rs=d.get(\"reasons\",[]); "
        "(rs or ow) and print(\"[knowledge-wiki] 检测到知识库漂移:\", \",\".join(rs), "
        "(f\"openwiki过期:{len(ow)}页\" if ow else \"\"), \"→ 按需运行 /knowledge-wiki --refresh\")"
    )
    quoted = "'" + py_code.replace("'", "'\"'\"'") + "'"
    return f"python3 -c {quoted} 2>/dev/null || true"


def _git_guardrails_hook_py() -> str:
    return r'''#!/usr/bin/env python3
"""Generated by ping-skills setup.sh — PreToolUse guardrail blocking destructive git commands.

Reads Claude/Codex/Qwen/Qoder/Grok PreToolUse JSON on stdin; exits 2 with a stderr reason
when a shell command invokes a blocked git operation, or exits 0 otherwise.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from typing import List, Optional

_SEPS = {";", "&&", "||", "|", "&", "\n", "(", ")"}
_WRAPPERS = {"env", "command", "builtin", "nohup", "time"}
_SHIMS = {"sh", "bash", "zsh", "dash", "ksh"}
_GIT_VAL_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_FALLBACK_SUBS = "|".join([
    r"push\b",
    r"reset\s+[^\n;|&]*--hard\b",
    r"clean\s+[^\n;|&]*(?:--force\b|-[A-Za-z]*f)",
    r"branch\s+[^\n;|&]*-D\b",
    r"(?:checkout|restore)\s+(?:[^\n;|&]*\s)?(?:--\s+)?\.(?:\s|$|[;&|)])",
])
_FALLBACK_RE = re.compile(
    r"(?:^|[;&|(\n])\s*(?:[A-Za-z_]\w*=\S+\s+)*git(?:\s+-\S+(?:\s+\S+)?)*\s+(?:" + _FALLBACK_SUBS + ")"
)


def _split_segments(cmd: str) -> List[List[str]]:
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    tokens = list(lexer)
    segments: List[List[str]] = []
    cur: List[str] = []
    for tok in tokens:
        if tok in _SEPS or tok.strip("\n") == "":
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def _extract_subshells(cmd: str) -> List[str]:
    out: List[str] = []
    for m in re.finditer(r"\$\(([^()]+)\)", cmd):
        out.append(m.group(1))
    for m in re.finditer(r"`([^`]+)`", cmd):
        out.append(m.group(1))
    return out


def _check_segment(seg: List[str]) -> Optional[str]:
    i = 0
    in_wrapper = False
    while i < len(seg):
        tok = seg[i]
        if _ENV_RE.match(tok):
            i += 1
            continue
        if tok in _WRAPPERS:
            in_wrapper = True
            i += 1
            continue
        if in_wrapper and tok.startswith("-"):
            i += 1
            continue
        if tok == "sudo":
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                if seg[i] in ("-u", "-g", "-C", "-h", "-p") and i + 1 < len(seg):
                    i += 2
                else:
                    i += 1
            continue
        break
    if i >= len(seg):
        return None
    exe = os.path.basename(seg[i])
    if exe in _SHIMS and "-c" in seg[i + 1:]:
        return inspect_command(seg[seg.index("-c", i + 1) + 1])      # sh -c "…": 看引号里真正要跑的命令
    if exe != "git":
        return None
    i += 1
    while i < len(seg) and seg[i].startswith("-"):
        opt = seg[i]
        if opt in _GIT_VAL_OPTS:
            i += 2
        else:
            i += 1
    if i >= len(seg):
        return None
    sub = seg[i]
    rest = seg[i + 1:]

    if sub == "push":
        return "git push"
    if sub == "reset" and "--hard" in rest:
        return "git reset --hard"
    if sub == "clean":
        flags = rest[:rest.index("--")] if "--" in rest else rest
        for a in flags:
            if a == "--force" or (a.startswith("-") and not a.startswith("--") and "f" in a[1:]):
                return "git clean -f"
    if sub == "branch":
        flags = rest[:rest.index("--")] if "--" in rest else rest
        has_d = any(a == "--delete" or (a.startswith("-") and not a.startswith("--") and "d" in a[1:]) for a in flags)
        has_f = any(a == "--force" or (a.startswith("-") and not a.startswith("--") and "f" in a[1:]) for a in flags)
        if any(a.startswith("-") and not a.startswith("--") and "D" in a[1:] for a in flags) or (has_d and has_f):
            return "git branch -D"
    if sub in ("checkout", "restore"):
        if sub == "restore" and "--staged" in rest and "--worktree" not in rest:
            return None                             # 只取消暂存，工作区改动还在
        if "--" in rest:
            pathspecs = rest[rest.index("--") + 1:]
        else:
            pathspecs = [a for a in rest if not a.startswith("-")]
        if "." in pathspecs:
            return f"git {sub} ."
    return None


def inspect_command(cmd: str) -> Optional[str]:
    for text in [cmd, *_extract_subshells(cmd)]:
        try:
            segs = _split_segments(text)
        except ValueError:
            m = _FALLBACK_RE.search(text)
            if m:
                return m.group(0).strip()
            continue
        for seg in segs:
            reason = _check_segment(seg)
            if reason:
                return reason
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    tool_input = payload.get("tool_input") or payload.get("toolInput")
    if not isinstance(tool_input, dict):
        return 0
    cmd = tool_input.get("command") or tool_input.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        return 0
    reason = inspect_command(cmd)
    if reason:
        sys.stderr.write(
            f"[ping-skills git-guardrails] 已拦截高危 Git 命令（{reason}）。"
            "请确认影响范围后由人工在终端自行执行。\n"
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def _opencode_kw_plugin_js(kw_path: str) -> str:
    return f"""// Generated by ping-skills setup.sh — read-only knowledge-wiki freshness check
import {{ execFileSync }} from "node:child_process"

const KW = {json.dumps(kw_path)}

function checkDrift(dir) {{
  try {{
    const out = execFileSync("python3", [KW, "refresh", "--repo", dir, "--check", "--json"], {{
      encoding: "utf-8",
      timeout: 15000,
    }})
    const d = JSON.parse(out)
    const rs = d.reasons || []
    const ow = (d.openwiki && d.openwiki.stale_pages) || []
    if (!rs.length && !ow.length) return ""
    return "[knowledge-wiki] 检测到知识库漂移: " + rs.join(", ")
      + (ow.length ? " openwiki过期:" + ow.length + "页" : "")
      + " → 按需运行 /knowledge-wiki --refresh"
  }} catch {{
    return ""
  }}
}}

export default {{
  id: "kw-freshness",
  async setup(ctx) {{
    const dir = (ctx && ctx.location && ctx.location.directory) || process.cwd()
    const notice = checkDrift(dir)
    if (!notice) return
    await ctx.session.hook("context", (event) => {{
      event.system.push({{ type: "text", text: notice }})
    }})
  }},
  async server({{ directory }} = {{}}) {{
    const notice = checkDrift(directory || process.cwd())
    if (!notice) return {{}}
    return {{
      "experimental.chat.system.transform": async (_input, output) => {{
        output.system.push(notice)
      }},
    }}
  }},
}}
"""


def _upsert_json_hook(
    data: Dict[str, Any],
    event: str,
    matcher: Optional[str],
    command: str,
    signature: str,
    timeout: int = 15,
) -> None:
    hooks_root = data.get("hooks")
    if hooks_root is None:
        hooks_root = {}
    elif not isinstance(hooks_root, dict):
        raise ConfigError("配置中的 hooks 字段不是 JSON 对象，拒绝覆盖")
    event_list = hooks_root.get(event)
    if event_list is None:
        event_list = []
    elif not isinstance(event_list, list):
        raise ConfigError(f"hooks.{event} 不是数组，拒绝覆盖")

    new_hook = {"type": "command", "command": command, "timeout": timeout}
    for entry in event_list:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            continue
        for idx, h in enumerate(inner):
            if isinstance(h, dict) and signature in str(h.get("command", "")):
                inner[idx] = new_hook
                hooks_root[event] = event_list
                data["hooks"] = hooks_root
                return

    new_entry: Dict[str, Any] = {"hooks": [new_hook]}
    if matcher is not None:
        new_entry["matcher"] = matcher
    event_list.append(new_entry)
    hooks_root[event] = event_list
    data["hooks"] = hooks_root


def cmd_configure_hook(args: argparse.Namespace) -> int:
    home = Path.home()
    project = Path(args.project).resolve() if args.project else None
    hooks_sel = [h.strip() for h in args.hooks.split(",") if h.strip()]
    results: List[Dict[str, Any]] = []

    if args.scope == "project" and project is None:
        raise ValueError("project scope 需要 --project")

    if args.agent == "opencode":
        if "kw-freshness" in hooks_sel:
            if not args.kw_path:
                raise ValueError("kw-freshness 需要 --kw-path")
            base = (project / ".opencode" / "plugins") if args.scope == "project" else (home / ".config" / "opencode" / "plugins")
            target = base / "kw-freshness.js"
            status, backup = safe_write(target, _opencode_kw_plugin_js(args.kw_path), dry_run=args.dry_run)
            results.append({"path": str(target), "status": status, "backup": str(backup) if backup else None})
        if "codegraph-prompt" in hooks_sel:
            results.append({"path": None, "status": "skipped", "reason": "OpenCode 不使用 JSON prompt-hook"})
        if "git-guardrails" in hooks_sel:
            results.append({"path": None, "status": "skipped", "reason": "OpenCode 不使用 JSON PreToolUse hook（请用原生 permission 规则拦截）"})
        print(json.dumps({"agent": args.agent, "scope": args.scope, "results": results}, ensure_ascii=False))
        return 0

    if args.agent in ("claude", "qwen", "qoder"):
        base = (project / f".{args.agent}") if args.scope == "project" else (home / f".{args.agent}")
        target = base / "settings.json"
        guard_script = base / "hooks" / "block-dangerous-git.py"
    elif args.agent == "codex":
        base = (project / ".codex") if args.scope == "project" else (home / ".codex")
        target = base / "hooks.json"
        guard_script = base / "hooks" / "block-dangerous-git.py"
    elif args.agent == "grok":
        base = (project / ".grok" / "hooks") if args.scope == "project" else (home / ".grok" / "hooks")
        target = base / "ping-skills.json"
        guard_script = base / "block-dangerous-git.py"
    else:
        raise ValueError(f"未知 Agent: {args.agent}")

    data = load_json_object(target)
    if "kw-freshness" in hooks_sel:
        if not args.kw_path:
            raise ValueError("kw-freshness 需要 --kw-path")
        matcher = "startup" if args.agent in ("claude", "qwen", "qoder") else None
        _upsert_json_hook(
            data,
            "SessionStart",
            matcher,
            _kw_session_start_cmd(args.kw_path),
            signature="[knowledge-wiki]",
            timeout=15,
        )
    if "codegraph-prompt" in hooks_sel:
        _upsert_json_hook(
            data,
            "UserPromptSubmit",
            None,
            "codegraph prompt-hook",
            signature="codegraph prompt-hook",
            timeout=10,
        )
    if "git-guardrails" in hooks_sel:
        g_status, g_backup = safe_write(
            guard_script, _git_guardrails_hook_py(), dry_run=args.dry_run, executable=True
        )
        results.append({"path": str(guard_script), "status": g_status, "backup": str(g_backup) if g_backup else None})
        matcher = {
            "claude": "Bash|PowerShell",
            "qwen": "run_shell_command",
            "qoder": "^Bash$",
            "codex": "^Bash$",
            "grok": "Bash",
        }[args.agent]
        _upsert_json_hook(
            data,
            "PreToolUse",
            matcher,
            f"python3 {json.dumps(str(guard_script))}",
            signature="block-dangerous-git.py",
            timeout=10,
        )

    status, backup = safe_write(
        target, json.dumps(data, ensure_ascii=False, indent=2) + "\n", dry_run=args.dry_run
    )
    results.append({"path": str(target), "status": status, "backup": str(backup) if backup else None})

    # Codex requires [features] hooks = true in config.toml for hooks.json to activate
    if args.agent == "codex" and hooks_sel:
        cfg = ((project / ".codex") if args.scope == "project" else (home / ".codex")) / "config.toml"
        toml_text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
        if toml_text.strip():
            _validate_toml(toml_text, cfg)
        toml_text = ensure_toml_flag(toml_text, "features", "hooks", True)
        _validate_toml(toml_text, cfg)
        c_status, c_backup = safe_write(cfg, toml_text, dry_run=args.dry_run)
        results.append({"path": str(cfg), "status": c_status, "backup": str(c_backup) if c_backup else None})

    print(json.dumps({"agent": args.agent, "scope": args.scope, "results": results}, ensure_ascii=False))
    return 0


# ── Local Git hooks ───────────────────────────────────────────────────────────

def _git_hooks_dir(repo: Path) -> Path:
    r = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--git-path", "hooks"],
        capture_output=True, text=True, check=False,
    )
    if r.returncode != 0 or not r.stdout.strip():
        raise ConfigError(f"目标目录不是可用的 Git 仓库: {repo}")
    p = Path(r.stdout.strip())
    return p if p.is_absolute() else (repo / p).resolve()


def _replace_marker_block(existing: str, start_marker: str, end_marker: str, block: str) -> str:
    wrapped = f"{start_marker}\n{block.rstrip()}\n{end_marker}"
    pattern = re.compile(
        re.escape(start_marker) + r".*?" + re.escape(end_marker),
        re.DOTALL,
    )
    if pattern.search(existing):
        return pattern.sub(lambda _: wrapped, existing, count=1)
    if not existing.strip():
        return "#!/usr/bin/env bash\nset -euo pipefail\n\n" + wrapped + "\n"
    sep = "" if existing.endswith("\n") else "\n"
    return existing + sep + "\n" + wrapped + "\n"


def cmd_install_git_hook(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    skills_root = Path(args.skills_root).resolve()
    gates = [g.strip() for g in args.gates.split(",") if g.strip()]
    hooks_dir = _git_hooks_dir(repo)
    hook_file = hooks_dir / "pre-push"

    cmds: List[str] = [
        'if [ "${PING_SKILLS_SKIP_HOOK:-0}" != "1" ]; then',
        '  _ps_repo="$(git rev-parse --show-toplevel)"',
    ]
    if "psr" in gates:
        psr = skills_root / "perf-security-review" / "scripts" / "psr.py"
        cmds.append(
            f'  if [ -f {json.dumps(str(psr))} ]; then '
            f'python3 {json.dumps(str(psr))} scan -r "$_ps_repo" -o "$_ps_repo/docs/agentspace/perf-security-review" || exit $?; fi'
        )
    if "slr" in gates:
        slr = skills_root / "sensitive-log-review" / "scripts" / "slr.py"
        cmds.append(
            f'  if [ -f {json.dumps(str(slr))} ]; then '
            f'python3 {json.dumps(str(slr))} scan -r "$_ps_repo" -o "$_ps_repo/docs/agentspace/sensitive-log-review" || exit $?; fi'
        )
    if "kw-rules" in gates:
        kw = skills_root / "knowledge-wiki" / "scripts" / "kw.py"
        cmds.append(
            f'  if [ -f {json.dumps(str(kw))} ] && [ -f "$_ps_repo/knowledge/ledger.json" ]; then '
            f'python3 {json.dumps(str(kw))} rules --repo "$_ps_repo" || exit $?; fi'
        )
    cmds.append("fi")

    existing = hook_file.read_text(encoding="utf-8") if hook_file.exists() else ""
    new_text = _replace_marker_block(
        existing,
        "# >>> ping-skills:pre-push >>>",
        "# <<< ping-skills:pre-push <<<",
        "\n".join(cmds),
    )
    status, backup = safe_write(hook_file, new_text, dry_run=args.dry_run, executable=True)
    print(json.dumps({
        "hook": "pre-push",
        "path": str(hook_file),
        "status": status,
        "backup": str(backup) if backup else None,
        "gates": gates,
    }, ensure_ascii=False))
    return 0


# ── CI templates (GitHub Actions & GitLab CI) ─────────────────────────────────

def _render_github_workflow(gates: List[str], skills_dir_expr: str) -> str:
    steps: List[str] = [
        "      - uses: actions/checkout@v4",
        "        with:",
        "          fetch-depth: 0",
        "      - uses: actions/setup-python@v5",
        "        with:",
        "          python-version: '3.12'",
    ]
    if "psr" in gates:
        steps += [
            "      - name: Perf & Security Review (psr)",
            f"        run: python3 \"{skills_dir_expr}/perf-security-review/scripts/psr.py\" scan -r . -o docs/agentspace/perf-security-review",
        ]
    if "slr" in gates:
        steps += [
            "      - name: Sensitive Log Review (slr)",
            f"        run: python3 \"{skills_dir_expr}/sensitive-log-review/scripts/slr.py\" scan -r . -o docs/agentspace/sensitive-log-review",
        ]
    if "kw-rules" in gates:
        steps += [
            "      - name: Knowledge Wiki Architecture Rules",
            "        if: hashFiles('knowledge/ledger.json') != ''",
            f"        run: python3 \"{skills_dir_expr}/knowledge-wiki/scripts/kw.py\" rules --repo .",
        ]
    if "kw-refresh" in gates:
        steps += [
            "      - name: Knowledge Wiki Freshness Check",
            "        if: hashFiles('knowledge/wiki.json') != ''",
            f"        run: python3 \"{skills_dir_expr}/knowledge-wiki/scripts/kw.py\" refresh --repo . --check",
        ]
    if "sk-rules" in gates:
        steps += [
            "      - name: Code Skeleton Coding Rules (changed files)",
            "        run: |",
            "          CHANGED=$(git diff --name-only origin/${{ github.base_ref }}...HEAD -- '*.java' '*.ts' '*.vue' || true)",
            f"          if [ -n \"$CHANGED\" ]; then python3 \"{skills_dir_expr}/code-skeleton-generator/scripts/sk.py\" rules --repo . --profile impl --json --files $CHANGED; fi",
        ]

    return (
        "# Generated by ping-skills setup.sh\n"
        "# Set PING_SKILLS_DIR in repo Variables/Env if skills are installed outside .claude/skills\n"
        "name: ping-skills Quality Gates\n\n"
        "on:\n"
        "  pull_request:\n"
        "  workflow_dispatch:\n\n"
        "env:\n"
        "  PING_SKILLS_DIR: ${{ vars.PING_SKILLS_DIR || '.claude/skills' }}\n\n"
        "jobs:\n"
        "  quality-gates:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        + "\n".join(steps)
        + "\n"
    )


def _render_gitlab_ci(gates: List[str]) -> str:
    jobs: List[str] = [
        "# Generated by ping-skills setup.sh",
        "# 在根目录 .gitlab-ci.yml 中通过以下两行接入：",
        "#   include:",
        "#     - local: '.gitlab/ci/ping-skills.yml'",
        "",
        "variables:",
        '  PING_SKILLS_DIR: "${PING_SKILLS_DIR:-.claude/skills}"',
        "  GIT_DEPTH: 0",
        "",
    ]
    if "psr" in gates:
        jobs += [
            "ping-skills-psr:",
            "  stage: test",
            "  rules:",
            "    - if: '$CI_PIPELINE_SOURCE == \"merge_request_event\"'",
            "  script:",
            '    - python3 "$PING_SKILLS_DIR/perf-security-review/scripts/psr.py" scan -r . -o docs/agentspace/perf-security-review',
            "  artifacts:",
            "    when: always",
            "    paths:",
            "      - docs/agentspace/perf-security-review/report.html",
            "      - docs/agentspace/perf-security-review/findings.json",
            "",
        ]
    if "slr" in gates:
        jobs += [
            "ping-skills-slr:",
            "  stage: test",
            "  rules:",
            "    - if: '$CI_PIPELINE_SOURCE == \"merge_request_event\"'",
            "  script:",
            '    - python3 "$PING_SKILLS_DIR/sensitive-log-review/scripts/slr.py" scan -r . -o docs/agentspace/sensitive-log-review',
            "  artifacts:",
            "    when: always",
            "    paths:",
            "      - docs/agentspace/sensitive-log-review/report.html",
            "      - docs/agentspace/sensitive-log-review/findings.json",
            "",
        ]
    if "kw-rules" in gates:
        jobs += [
            "ping-skills-kw-rules:",
            "  stage: test",
            "  rules:",
            "    - if: '$CI_PIPELINE_SOURCE == \"merge_request_event\"'",
            "      exists:",
            "        - knowledge/ledger.json",
            "  script:",
            '    - python3 "$PING_SKILLS_DIR/knowledge-wiki/scripts/kw.py" rules --repo .',
            "",
        ]
    if "kw-refresh" in gates:
        jobs += [
            "ping-skills-kw-refresh-check:",
            "  stage: test",
            "  rules:",
            "    - if: '$CI_PIPELINE_SOURCE == \"schedule\"'",
            "    - if: '$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH'",
            "      exists:",
            "        - knowledge/wiki.json",
            "  script:",
            '    - python3 "$PING_SKILLS_DIR/knowledge-wiki/scripts/kw.py" refresh --repo . --check',
            "",
        ]
    if "sk-rules" in gates:
        jobs += [
            "ping-skills-sk-rules:",
            "  stage: test",
            "  rules:",
            "    - if: '$CI_PIPELINE_SOURCE == \"merge_request_event\"'",
            "  script:",
            "    - CHANGED=$(git diff --name-only \"origin/${CI_MERGE_REQUEST_TARGET_BRANCH_NAME:-main}...HEAD\" -- '*.java' '*.ts' '*.vue' || true)",
            '    - if [ -n "$CHANGED" ]; then python3 "$PING_SKILLS_DIR/code-skeleton-generator/scripts/sk.py" rules --repo . --profile impl --json --files $CHANGED; fi',
            "",
        ]
    return "\n".join(jobs)


def cmd_render_ci(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    gates = [g.strip() for g in args.gates.split(",") if g.strip()]
    platforms = ["github", "gitlab"] if args.platform == "both" else [args.platform]
    outputs: List[Dict[str, Any]] = []

    for plat in platforms:
        if plat == "github":
            target = repo / ".github" / "workflows" / "ping-skills-gates.yml"
            content = _render_github_workflow(gates, "${{ env.PING_SKILLS_DIR }}")
            if target.exists() and not args.force and target.read_text(encoding="utf-8") != content:
                target = target.with_name(target.name + ".new")
            status, backup = safe_write(target, content, dry_run=args.dry_run)
            outputs.append({"platform": "github", "path": str(target), "status": status, "backup": str(backup) if backup else None})
        elif plat == "gitlab":
            frag = repo / ".gitlab" / "ci" / "ping-skills.yml"
            content = _render_gitlab_ci(gates)
            status, backup = safe_write(frag, content, dry_run=args.dry_run)
            root_ci = repo / ".gitlab-ci.yml"
            root_note = None
            if root_ci.exists():
                root_text = root_ci.read_text(encoding="utf-8")
                if ".gitlab/ci/ping-skills.yml" in root_text:
                    root_note = "existing .gitlab-ci.yml already includes .gitlab/ci/ping-skills.yml"
                else:
                    root_note = "existing .gitlab-ci.yml preserved; add include: - local: '.gitlab/ci/ping-skills.yml'"
            elif args.init_root_ci:
                root_content = "include:\n  - local: '.gitlab/ci/ping-skills.yml'\n"
                r_status, _ = safe_write(root_ci, root_content, dry_run=args.dry_run)
                root_note = f".gitlab-ci.yml {r_status}"
            outputs.append({
                "platform": "gitlab",
                "path": str(frag),
                "status": status,
                "backup": str(backup) if backup else None,
                "root_ci_note": root_note,
            })

    print(json.dumps({"outputs": outputs, "gates": gates}, ensure_ascii=False))
    return 0


# ── Repo detection ────────────────────────────────────────────────────────────

def cmd_detect_repo(args: argparse.Namespace) -> int:
    path = Path(args.repo).resolve()
    r = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=False,
    )
    is_git = r.returncode == 0
    root = Path(r.stdout.strip()) if is_git else path
    host = "other"
    remote_url = ""
    if is_git:
        ru = subprocess.run(
            ["git", "-C", str(root), "remote", "get-url", "origin"],
            capture_output=True, text=True, check=False,
        )
        remote_url = ru.stdout.strip() if ru.returncode == 0 else ""
        low = remote_url.lower()
        if "github.com" in low:
            host = "github"
        elif "gitlab" in low:
            host = "gitlab"
    stacks: List[str] = []
    if any((root / f).is_file() for f in ("pom.xml", "build.gradle", "build.gradle.kts")):
        stacks.append("java-spring")
    if (root / "package.json").is_file():
        stacks.append("node-ts")
    print(json.dumps({
        "is_git": is_git,
        "root": str(root),
        "host": host,
        "remote_url": remote_url,
        "stacks": stacks,
    }, ensure_ascii=False))
    return 0


# ── Offline bundle manifest & SHA-256 verification ────────────────────────────

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_build_manifest(args: argparse.Namespace) -> int:
    bundle_dir = Path(args.bundle_dir).resolve()
    meta_file = Path(args.meta_json).resolve()
    items = json.loads(meta_file.read_text(encoding="utf-8"))

    # `--only` 增量重打时保留清单里的其它包：以现有 manifest 为底，丢掉包文件已不在的条目，再覆盖本次的
    packages: Dict[str, Any] = {}
    old_manifest = bundle_dir / "manifest.json"
    if old_manifest.is_file():
        try:
            for name, meta in (json.loads(old_manifest.read_text(encoding="utf-8")).get("packages") or {}).items():
                if (bundle_dir / str(meta.get("file", ""))).is_file():
                    packages[name] = meta
        except (OSError, ValueError, AttributeError):
            packages = {}                    # 读不了的旧清单当作没有，按本次内容重建

    for item in items:
        rel = item["file"]
        full = bundle_dir / rel
        if not full.is_file():
            raise ConfigError(f"打包元数据指向的文件不存在: {full}")
        entry = dict(item)
        entry["sha256"] = _sha256_file(full)
        entry["size_bytes"] = full.stat().st_size
        packages[item["name"]] = entry
    packages = dict(sorted(packages.items()))

    manifest = {
        "schema_version": 1,
        "arch": args.arch,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "packages": packages,
        "bundled_in_repo": {
            "checkstyle": "skills/sensitive-log-review/scripts/checkstyle/checkstyle-13.7.0-all.jar",
            "release-prep-wheels": "skills/release-prep/vendor/",
        },
    }
    safe_write(bundle_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    sum_lines = [f"{meta['sha256']}  {meta['file']}" for meta in packages.values()]
    safe_write(bundle_dir / "SHA256SUMS", "\n".join(sum_lines) + "\n")

    # 各包对目标机的前置要求跟着它自己的元数据走，不写死在文案里
    notes: List[str] = [
        "- `checkstyle-13.7.0-all.jar` 已随 `skills/sensitive-log-review` 入仓，`release-prep` 离线 wheel 已在 `skills/release-prep/vendor/`。",
        "- 基础运行时（Python 3 / JDK 21+ / Maven / Node 22+）与 6 款 Agent CLI 本体不包含在离线包中，请提前准备。",
        "- `codegraph` / `openwiki` / `graphify` / `agent-browser` 是工具官方的离线安装器，对目标机的版本要求"
        "（如 graphify 的 Python 版本、openwiki 的 Node 版本）见各自包内 README，不满足时安装器会报错中止。",
    ]
    ow = packages.get("openwiki", {})
    if ow.get("node_abis"):
        notes.append(f"- `openwiki` 的原生模块按 Node ABI 预编译，本包内置 ABI {ow['node_abis']}："
                     "目标机 Node 的 ABI 不在其中时安装会失败，需要换对应主版本的 Node。")
    readme = (
        "# ping-skills 离线安装包（Linux x86_64）\n\n"
        "将本目录整体拷贝到内网机器的 `ping-skills/dist/offline-bundle/`（或任意路径），执行：\n\n"
        "```bash\n"
        "# 1. 校验完整性（可选，setup.sh 安装前也会自动校验）\n"
        "sha256sum -c SHA256SUMS\n\n"
        "# 2. 一键离线安装与配置\n"
        "./setup.sh --offline --offline-dir /path/to/offline-bundle\n"
        "```\n\n"
        "注意：\n" + "\n".join(notes) + "\n"
    )
    safe_write(bundle_dir / "README.txt", readme)
    print(json.dumps({"packages": sorted(packages.keys()), "count": len(packages)}, ensure_ascii=False))
    return 0


def cmd_verify_offline(args: argparse.Namespace) -> int:
    bundle_dir = Path(args.bundle_dir).resolve()
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        print(f"错误: 缺少离线清单 {manifest_path}", file=sys.stderr)
        return 1
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"错误: 无法解析 {manifest_path}: {exc}", file=sys.stderr)
        return 1

    pkgs = manifest.get("packages") or {}
    targets = [args.pkg] if args.pkg else sorted(pkgs.keys())
    failed: List[str] = []
    verified: List[str] = []
    for name in targets:
        meta = pkgs.get(name)
        if not meta:
            failed.append(f"{name}: 不在 manifest.json 中")
            continue
        rel = meta.get("file", "")
        full = bundle_dir / rel
        if not full.is_file():
            failed.append(f"{name}: 文件缺失 ({rel})")
            continue
        actual = _sha256_file(full)
        expected = meta.get("sha256", "")
        if actual != expected:
            failed.append(f"{name}: SHA256 不匹配 (expected {expected[:12]}..., got {actual[:12]}...)")
            continue
        verified.append(name)

    if args.json:
        print(json.dumps({"ok": not failed, "verified": verified, "failed": failed}, ensure_ascii=False))
    else:
        for name in verified:
            print(f"OK   {name}")
        for msg in failed:
            print(f"FAIL {msg}", file=sys.stderr)
    return 0 if not failed else 1


# ── CLI dispatch ──────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="ping-skills setup helper")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("configure-mcp")
    m.add_argument("--agent", required=True, choices=AGENTS)
    m.add_argument("--scope", required=True, choices=("user", "project"))
    m.add_argument("--servers", required=True, help="comma-separated: codegraph,openwiki,playwright")
    m.add_argument("--project", default=None)
    m.add_argument("--dry-run", action="store_true")
    m.set_defaults(func=cmd_configure_mcp)

    h = sub.add_parser("configure-hook")
    h.add_argument("--agent", required=True, choices=AGENTS)
    h.add_argument("--scope", required=True, choices=("user", "project"))
    h.add_argument("--hooks", required=True, help="comma-separated: kw-freshness,codegraph-prompt,git-guardrails")
    h.add_argument("--kw-path", default="")
    h.add_argument("--project", default=None)
    h.add_argument("--dry-run", action="store_true")
    h.set_defaults(func=cmd_configure_hook)

    g = sub.add_parser("install-git-hook")
    g.add_argument("--repo", required=True)
    g.add_argument("--skills-root", required=True)
    g.add_argument("--gates", required=True, help="comma-separated: psr,slr,kw-rules")
    g.add_argument("--dry-run", action="store_true")
    g.set_defaults(func=cmd_install_git_hook)

    c = sub.add_parser("render-ci")
    c.add_argument("--repo", required=True)
    c.add_argument("--platform", required=True, choices=("github", "gitlab", "both"))
    c.add_argument("--gates", required=True, help="comma-separated: psr,slr,sk-rules,kw-rules,kw-refresh")
    c.add_argument("--init-root-ci", action="store_true")
    c.add_argument("--force", action="store_true")
    c.add_argument("--dry-run", action="store_true")
    c.set_defaults(func=cmd_render_ci)

    d = sub.add_parser("detect-repo")
    d.add_argument("--repo", required=True)
    d.set_defaults(func=cmd_detect_repo)

    bm = sub.add_parser("build-manifest")
    bm.add_argument("--bundle-dir", required=True)
    bm.add_argument("--meta-json", required=True)
    bm.add_argument("--arch", default="linux-x64")
    bm.set_defaults(func=cmd_build_manifest)

    vo = sub.add_parser("verify-offline")
    vo.add_argument("bundle_dir")
    vo.add_argument("--pkg", default=None)
    vo.add_argument("--json", action="store_true")
    vo.set_defaults(func=cmd_verify_offline)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
