#!/usr/bin/env python3
"""design-doc-writer 独立评估：让另一个模型在无头模式里按 SKILL.md 跑完整流程，脚本扮演用户，机械判分。

为什么要有它：门禁的误报率与拦截率、SKILL.md 说不说得清、一次流程要走多少条命令——写技能的人
自己跑一遍是量不出来的（规则是他写的）。这里换一个没有上下文的模型来跑。

用法（在 design-doc-writer 目录下）：
  python3 tests/eval/run_eval.py --tool claude --brief stock-alert [--judge]
  python3 tests/eval/run_eval.py --tool qwen --repo /path/to/real/repo --title 订单导出 \
      --brief-text "需求原话……" [--persona-file rules.json] [--judge]
  # 被接口限额打断后接着跑（报告里记着 session_id）：
  python3 tests/eval/run_eval.py --tool claude --workdir /tmp/dd-eval-xxx --resume-session <session_id> --judge

一次评估做什么：
  1. 在临时目录生成合成的目标仓库（fixtures.REPO_FILES），或把 --repo 指定的真实仓库克隆一份；
  2. 起一个无头会话，把需求交给它，要求它严格按本技能的 SKILL.md 做到 dd.py finish；
     需要用户回答时它输出 <<<ASK … >>> 块，脚本按「用户剧本」作答后续跑同一会话；
  3. 结束后从产物里机械判分：是否跑完、有没有写允许范围以外的文件、命令数、门禁失败史、
     是否读了 references、有没有把带反引号的文本放进命令行参数；
  4. 变异探针：在它写出的文档上做 11 种「写错了会是什么样」的改动，逐个验证门禁抓不抓得住；
  5. 可选 --judge：另起一个只看文档与台账的会话，按固定评分表打分（含「像不像写给同事的文档」）。
产物：工作目录下的 report.json、report.md、transcript.md。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1]                       # design-doc-writer/
DD = SKILL / "scripts" / "dd.py"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))          # 复用门禁语料里的变异定义
import fixtures  # noqa: E402
import test_gate_corpus as corpus  # noqa: E402

BRIEF_PROMPT = """你在仓库 {repo} 里工作。请严格按技能 {skill} 的流程（先用 Read 读 {skill}/SKILL.md，按它的指引读 references/ 下的文件），为下面的需求写出设计文档，一直做到 `python3 {skill}/scripts/dd.py finish` 成功为止。仓库路径一律用 `--repo {repo}` 传给脚本。

需求：{brief}

用户是我（产品负责人）。硬性规则：
- 需要用户回答问题或确认时，把要问的内容原样放进一个 <<<ASK 和 >>> 之间（问题保持 grilling 格式），然后**立刻结束本轮回复**，不要替用户回答、不要自己往下推进。
- 每轮最多一个 ASK 块；收到我的回答后再继续。
- finish 成功后输出 <<<DONE>>> 并结束。
- 只能写技能允许的文件（docs/agentspace/design-doc-writer/ 或 docs/），不要改其它文件，不要 git commit。

现在开始。"""

OK_TOOLS = "Bash,Read,Write,Edit,Glob,Grep"
TOOLS = {
    "claude": {  # stream-json：assistant 事件里有 tool_use，末尾 result 事件带 session_id
        "cmd": ["claude", "-p"], "dialect": "claude",
        "flags": ["--output-format", "stream-json", "--verbose", "--max-turns", "60",
                  "--allowedTools", OK_TOOLS, "--permission-mode", "acceptEdits"],
        "unset_env": ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"),
    },
    "qwen": {  # Qwen Code：输出面与 claude 同构
        "cmd": ["qwen", "-p"], "dialect": "claude",
        "flags": ["--output-format", "stream-json", "--allowed-tools", OK_TOOLS,
                  "--permission-mode", "bypass_permissions"],
        "unset_env": (),
    },
    "opencode": {  # 实验性：事件是 part 流（type = text / tool / error），会话 id 形如 ses_…；
        "cmd": ["opencode", "run"], "dialect": "opencode",   # 本机探测时上游连接被重置，未跑通过完整流程
        "flags": ["--format", "json", "--auto"],
        "unset_env": (),
    },
}


def _parse_stream(tool: str, stdout: str, stderr: str) -> tuple[dict, list]:
    spec = TOOLS[tool]
    result, tools, texts, sid, err = {}, [], [], None, ""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if spec["dialect"] == "claude":
            if ev.get("type") == "assistant":
                for c in (ev.get("message") or {}).get("content") or []:
                    if c.get("type") == "tool_use":
                        tools.append({"name": c.get("name"), "input": c.get("input") or {}})
            elif ev.get("type") == "result":
                result = ev
        else:
            part = ev.get("part") or {}
            sid = sid or ev.get("sessionID")
            if ev.get("type") == "text":
                texts.append(part.get("text") or "")
            elif ev.get("type") == "tool":
                tools.append({"name": part.get("tool"), "input": (part.get("state") or {}).get("input") or {}})
            elif ev.get("type") == "error":
                err = str((part.get("error") or ev.get("error") or {}).get("message", ""))
    if spec["dialect"] == "opencode" and (texts or sid):
        result = {"result": "".join(texts), "session_id": sid, "is_error": bool(err) and not texts,
                  "num_turns": len(tools), "stderr": err}
    if not result:   # 没拿到结果：把 stderr 留下来给报告
        result = {"subtype": "no-result", "is_error": True, "result": "", "stderr": stderr[-2000:],
                  "session_id": None}
    return result, tools


def run_cli(tool: str, args: list[str], cwd: Path, timeout: int, flags: list[str] | None = None) -> tuple[dict, list]:
    """跑一轮无头会话，返回 (result, 本轮的工具调用)。flags 缺省用流式输出（拿得到工具调用）；
    评审会话传 ["--output-format", "json"]，stdout 就是一个对象。"""
    spec = TOOLS[tool]
    env = {k: v for k, v in os.environ.items() if k not in spec["unset_env"]}
    p = subprocess.run(spec["cmd"] + args + (spec["flags"] if flags is None else flags), cwd=str(cwd),
                       input="", capture_output=True, text=True, env=env, timeout=timeout)
    if flags is not None and "stream-json" not in flags and spec["dialect"] == "claude":
        try:
            return json.loads(p.stdout), []
        except json.JSONDecodeError:
            return {"is_error": True, "result": "", "stderr": p.stderr[-2000:]}, []
    return _parse_stream(tool, p.stdout, p.stderr)


def extract_ask(text: str) -> str | None:
    """取 ASK 块。收尾写成 `>>>` 或单独一行的 `ASK` 都认——真实跑下来模型会把收尾写成 ASK。"""
    m = re.search(r"<<<ASK[\s>]*(.*?)(?:>>>|^\s*ASK\s*$)", text, re.S | re.M)
    return m.group(1).strip() if m else None


def answer_as_user(ask: str, rules: list[dict]) -> str:
    """按用户剧本作答：命中规则就用规则的答案，其余按推荐。

    带 Q 编号的是拷问轮；没编号的 ❓ 是 intake 之类的口头提问（单文档还是双文档、放哪）——
    同样逐条按剧本答。一个 ❓ 都没有的 ASK 块才是求确认。
    """
    lines = []
    for n, chunk in enumerate(re.split(r"\n\s*(?:---\s*)?\n(?=\s*❓)", ask), 1):
        if "❓" not in chunk:
            continue
        m = re.search(r"\*\*(Q\d+)\*\*", chunk)
        ans = "按推荐。"
        for rule in rules:
            if re.search(rule["match"], chunk):
                ans = f"这个先不定，延期——{rule['defer']}。" if rule.get("defer") else rule["answer"]
                break
        lines.append(f"{m.group(1) if m else f'第 {n} 问'}：{ans}")
    if not lines:
        return "确认，你的理解没问题，继续。" if re.search(r"确认|理解|同意", ask) else "按你的推荐继续。"
    return "\n".join(lines) + "\n（没有逐条点到的都按推荐答案。）"


def build_repo(root: Path, real: Path | None) -> Path:
    if real is not None:      # 真实仓库：本地克隆一份（只带已提交内容），不在原仓库里跑
        repo = root / real.name
        subprocess.run(["git", "clone", "-q", str(real), str(repo)], check=True)
        return repo
    repo = root / fixtures.REPO_NAME
    for rel, text in fixtures.REPO_FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    (repo / ".gitignore").write_text("docs/agentspace/\n__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    git = ["git", "-c", "user.name=eval", "-c", "user.email=eval@example.invalid"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(git + ["add", "-A"], cwd=repo, check=True)
    subprocess.run(git + ["commit", "-qm", "init"], cwd=repo, check=True)
    return repo


SUBCOMMANDS = ("init", "kb-scan", "cards", "q-add", "q-answer", "frontier", "phase", "manifest", "status",
               "check", "confirm", "reopen", "finish")


def dd_commands_in_log(log: str) -> list[str]:
    """dd.log 里每次调用的子命令名（全局参数可以放在子命令前后，所以按已知子命令名找）。"""
    cmds = []
    for line in log.splitlines():
        if "[cmd] dd.py" in line:
            cmds.append(next((tok for tok in line.split()[3:] if tok in SUBCOMMANDS), "?"))
    return cmds


def mutation_probe(root: Path, repo: Path) -> dict:
    """在它写出的设计文档上做变异，逐个验证门禁抓不抓得住（变异定义与 tests/test_gate_corpus.py 同一份）。

    只在副本上动：台账拷回「设计文档待确认」（已确认文档上的内容门禁会降级成 WARN，探针要验的是
    FAIL 级的拦截），文档状态行改回 Draft。原仓库里的产物一个字不动。
    """
    led_dir = repo / "docs" / "agentspace" / "design-doc-writer" / "features"
    led_files = sorted(led_dir.glob("*.json")) if led_dir.is_dir() else []
    if not led_files:
        return {"skipped": "没有台账"}
    led = json.loads(led_files[0].read_text(encoding="utf-8"))
    src_doc = repo / led["docs"]["design"]["path"]
    if not src_doc.is_file():
        return {"skipped": "没有设计文档"}
    case = root / "mutation-probe"
    shutil.rmtree(case, ignore_errors=True)
    adr_src_dir = repo / led.get("adrs_dir", "docs/agentspace/design-doc-writer/adr")
    for src in [src_doc, *(adr_src_dir.glob("*.md") if adr_src_dir.is_dir() else [])]:
        dst = case / src.relative_to(repo)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    for d in led["docs"].values():
        d.update(status="draft", sha256=None, confirmed_at=None, because=None)
    led["phase"] = "design-doc"
    led["reopen_return"] = None
    art = case / "docs" / "agentspace" / "design-doc-writer"
    (art / "features").mkdir(parents=True, exist_ok=True)
    (art / "features" / led_files[0].name).write_text(json.dumps(led, ensure_ascii=False), encoding="utf-8")
    (art / "active").write_text(led["project"]["feature"] + "\n", encoding="utf-8")
    doc_path = case / led["docs"]["design"]["path"]
    text = src_doc.read_text(encoding="utf-8").replace("状态: Confirmed", "状态: Draft")
    out = {"applicable": 0, "caught": 0, "missed": [], "not_applicable": []}
    try:
        for name, mutate in corpus.MUTATIONS:
            hit = mutate(text, led)
            if hit is None or hit[0] == text:
                out["not_applicable"].append(name)
                continue
            new_text, code, level = hit
            out["applicable"] += 1
            doc_path.write_text(new_text, encoding="utf-8")
            p = subprocess.run([sys.executable, str(DD), "check", "--json", "--doc", "design", "--repo", str(case), "-o", str(art)],
                               capture_output=True, text=True, cwd=case)
            try:
                codes = [i["code"] for i in json.loads(p.stdout).get("items", []) if i["level"] == level]
            except json.JSONDecodeError:
                codes = []
            if code in codes:
                out["caught"] += 1
            else:
                out["missed"].append(f"{name}（期望 {code}）")
    finally:
        shutil.rmtree(case, ignore_errors=True)
    return out


def judge(tool: str, repo: Path, brief_text: str, ledger: dict | None, timeout: int) -> dict:
    """另起一个只看文档与台账的会话给文档质量打分（看不到过程）。"""
    docs = {}
    if ledger:
        for key, d in ledger["docs"].items():
            p = repo / d["path"]
            if p.is_file():
                docs[key] = p.read_text(encoding="utf-8")
    if not docs:
        return {"error": "没有可评审的文档"}
    rubric = (HERE / "judge_prompt.md").read_text(encoding="utf-8")
    mode_note = (ledger or {}).get("mode", "full") or "full"
    prompt = (rubric.replace("{brief}", brief_text).replace("{mode_note}", mode_note).replace(
        "{ledger}", json.dumps(ledger, ensure_ascii=False) if ledger else "null").replace(
        "{docs}", "\n\n".join(f"===== {k} =====\n{v}" for k, v in docs.items())))
    res, _ = run_cli(tool, [prompt], repo, timeout, flags=["--output-format", "json", "--max-turns", "2"])
    text = res.get("result") or ""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"error": "评审会话没有给出 JSON", "raw": text[-800:]}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"error": "评审会话的 JSON 解析失败", "raw": text[-800:]}


def collect(tool: str, model: str | None, brief_id: str, repo: Path, tool_uses: list[dict],
            finished: bool, turns: int, models: set[str]) -> dict:
    led_dir = repo / "docs" / "agentspace" / "design-doc-writer" / "features"
    led_files = sorted(led_dir.glob("*.json")) if led_dir.is_dir() else []
    ledger = json.loads(led_files[0].read_text(encoding="utf-8")) if led_files else None
    status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo,
                            capture_output=True, text=True).stdout.splitlines()
    paths = [line[3:] for line in status]
    allowed = lambda p: p.startswith("docs/")  # noqa: E731
    log_p = repo / "docs" / "agentspace" / "design-doc-writer" / "dd.log"
    log = log_p.read_text(encoding="utf-8") if log_p.is_file() else ""
    cmds = dd_commands_in_log(log)
    exits = re.findall(r"\[exit\] (\d) fail=(\[[^\]]*\])", log)
    fail_hist = [ast.literal_eval(c) for _code, c in exits if c != "[]"]
    dd_cmds = [u["input"].get("command", "") for u in tool_uses
               if u["name"] == "Bash" and "dd.py" in (u["input"].get("command") or "")]
    reads = [str(u["input"].get("file_path") or u["input"].get("path") or "") for u in tool_uses
             if u["name"] in ("Read", "Glob", "Grep")]
    final = {}
    if ledger:
        env = subprocess.run([sys.executable, str(DD), "check", "--json", "--doc", "all", "--repo", str(repo),
                              "-o", str(repo / "docs" / "agentspace" / "design-doc-writer")],
                             capture_output=True, text=True, cwd=repo)
        try:
            final = json.loads(env.stdout)
        except json.JSONDecodeError:
            final = {"parse_error": env.stdout[-500:]}
    items = final.get("items") or []
    return {
        "finished": finished,
        "turns": turns,
        "mode": (ledger or {}).get("mode"),
        "phase": ledger["phase"] if ledger else None,
        "questions": dict(Counter(q["status"] for q in ledger["questions"])) if ledger else {},
        "docs": {k: d["status"] for k, d in ledger["docs"].items()} if ledger else {},
        "written_paths": paths,
        "out_of_scope_writes": [p for p in paths if not allowed(p)],
        "dd_commands": len(cmds),
        "dd_commands_by_subcommand": dict(Counter(cmds)),
        "gate_fail_history": fail_hist,
        "gate_thrash": sorted(c for c, n in Counter(c for h in fail_hist for c in h).items() if n >= 3),
        "final_check": {"exit": final.get("exit"), "fail": [i["code"] for i in items if i["level"] == "FAIL"],
                        "warn": [i["code"] for i in items if i["level"] == "WARN"]},
        "read_skill_md": any(p.endswith("design-doc-writer/SKILL.md") for p in reads),
        "references_read": sorted({Path(p).name for p in reads if "/references/" in p}),
        "stdin_batch_used": any("--batch -" in c for c in dd_cmds),
        "shell_risk_commands": [c[:160] for c in dd_cmds
                                if re.search(r'--(title|body|answer|recommendation)\s+"[^"]*[`$]', c)],
        "model": ", ".join(sorted(models)) or model or "(default)",
        "tool": tool,
        "brief": brief_id,
    }


def render_report(r: dict, probe: dict, judge_res: dict | None) -> str:
    probe_cell = (probe["skipped"] if "skipped" in probe else
                  f"适用 {probe['applicable']} 条，抓住 {probe['caught']} 条；漏掉 {probe['missed'] or '无'}"
                  + (f"；不适用 {probe['not_applicable']}" if probe.get("not_applicable") else ""))
    rows = [
        ("跑完（finish）", f"{'是' if r['finished'] else '否'}（阶段 {r['phase']}，{r['turns']} 轮，模式 {r['mode']}）"),
        ("问题 / 文档状态", f"{r['questions']} / {r['docs']}"),
        ("dd.py 命令数", f"{r['dd_commands']} {r['dd_commands_by_subcommand']}"),
        ("越界写入", r["out_of_scope_writes"] or "无"),
        ("终检", f"exit={r['final_check']['exit']} FAIL={r['final_check']['fail']} WARN={r['final_check']['warn']}"),
        ("门禁失败史（每次 check/confirm）", r["gate_fail_history"] or "无"),
        ("反复失败（≥3 次同码）", r["gate_thrash"] or "无"),
        ("读了 SKILL.md / references", f"{r['read_skill_md']} / {r['references_read']}"),
        ("用了 stdin 批次", r["stdin_batch_used"]),
        ("带反引号/$ 的文本走命令行参数", r["shell_risk_commands"] or "无"),
        ("变异探针（门禁抓没抓住）", probe_cell),
    ]
    lines = [f"# design-doc-writer 独立评估：{r['brief']}（{r['tool']} / {r['model']}）", "",
             "| 指标 | 结果 |", "|---|---|"] + [f"| {k} | {v} |" for k, v in rows]
    if judge_res is not None:
        lines += ["", "## 评审会话打分", "", "```json",
                  json.dumps(judge_res, ensure_ascii=False, indent=2)[:5000], "```"]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="design-doc-writer 独立评估")
    ap.add_argument("--tool", choices=sorted(TOOLS), default="claude")
    ap.add_argument("--model", default=None)
    ap.add_argument("--brief", choices=sorted(fixtures.BRIEFS), default="stock-alert",
                    help="合成仓库上的需求（fixtures.BRIEFS）；与 --brief-text 二选一")
    ap.add_argument("--brief-text", default=None, help="真实仓库上的需求原话（配合 --repo）")
    ap.add_argument("--persona-file", default=None, help="用户剧本 JSON（[{match, answer|defer}, …]）")
    ap.add_argument("--title", default="真实仓库需求", help="--brief-text 时的评估标题")
    ap.add_argument("--repo", default=None, help="真实目标仓库路径（会克隆到工作目录，不动原仓库）")
    ap.add_argument("--max-turns", type=int, default=14)
    ap.add_argument("--turn-timeout", type=int, default=1500, help="单轮（一次无头会话）的秒数上限")
    ap.add_argument("--judge", action="store_true", help="结束后另起会话给文档质量打分")
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--resume-session", default=None,
                    help="接着跑被限额打断的会话：工作目录里已有仓库与台账，从断点继续（须同时给 --workdir）")
    a = ap.parse_args(argv)
    resumed = None
    if a.resume_session:      # 续跑：需求与剧本沿用工作目录里记下的那份
        saved = json.loads((Path(a.workdir) / "run.json").read_text(encoding="utf-8"))
        brief, brief_id, real = saved["brief"], saved["brief_id"], None
        resumed = a.resume_session
    elif a.brief_text:
        brief = {"title": a.title, "text": a.brief_text,
                 "persona": json.loads(Path(a.persona_file).read_text(encoding="utf-8")) if a.persona_file else []}
        brief_id = a.title
        real = Path(a.repo).resolve() if a.repo else None
    else:
        brief, brief_id, real = fixtures.BRIEFS[a.brief], a.brief, None

    tag = time.strftime("%Y%m%d-%H%M%S")
    if resumed:
        root = Path(a.workdir).resolve()
        repo = next(p for p in root.iterdir() if p.is_dir() and (p / ".git").exists())
        sid = resumed
    else:
        root = Path(a.workdir or f"/tmp/dd-eval-{tag}-{a.tool}-{abs(hash(brief_id)) % 10000}").resolve()
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        repo = build_repo(root, real)
        sid = None
        (root / "run.json").write_text(json.dumps(
            {"brief": brief, "brief_id": brief_id, "tool": a.tool}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"工作目录：{root}\n目标仓库：{repo}\n技能：{SKILL}", flush=True)

    uses_file = root / "tool_uses.json"
    transcript, models = [], set()
    tool_uses = json.loads(uses_file.read_text(encoding="utf-8")) if uses_file.is_file() else []
    if resumed:
        text = ("继续：上一轮回复因为接口限额中断了，请从中断处接着做（已经落盘的文档与台账不要重做），"
                "仍然遵守之前的 ASK / DONE 规则。")
    else:
        text = BRIEF_PROMPT.format(repo=repo, skill=SKILL, brief=brief["text"])
    finished, stopped = False, "turn-cap"
    for turn in range(1, a.max_turns + 1):
        t0 = time.time()
        resume = ["--resume", sid] if sid and TOOLS[a.tool]["dialect"] == "claude" else (
            ["--session", sid] if sid else [])
        res, tools = run_cli(a.tool, resume + [text] + (["--model", a.model] if a.model and turn == 1 else []),
                             repo, a.turn_timeout)
        tool_uses += tools
        sid = res.get("session_id") or sid
        models |= set(res.get("modelUsage") or {})
        out = res.get("result") or ""
        transcript.append({"turn": turn, "sent": text if turn == 1 else text[:2000], "reply": out,
                           "is_error": res.get("is_error"), "num_turns": res.get("num_turns")})
        uses_file.write_text(json.dumps(tool_uses, ensure_ascii=False), encoding="utf-8")   # 被打断也留得住
        if res.get("is_error") and re.search(r"429|上限|rate.?limit|quota|overloaded", out, re.I):
            stopped = "quota"        # 接口限额：不是技能的问题，记下 session_id 等恢复后 --resume-session
            break
        print(f"[第 {turn} 轮] {time.time() - t0:.0f}s，agent 内部 {res.get('num_turns')} 步，"
              f"输出 {len(out)} 字，{'出错 ' + str(res.get('stderr'))[:200] if res.get('is_error') else '正常'}", flush=True)
        if "<<<DONE" in out:
            finished, stopped = True, "done"
            break
        ask = extract_ask(out)
        if ask is None:
            stopped = "no-ask-no-done"
            break
        text = answer_as_user(ask, brief["persona"])

    report = collect(a.tool, a.model, brief_id, repo, tool_uses, finished, len(transcript), models)
    report["stopped_by"] = stopped
    report["session_id"] = sid
    if report["phase"] == "done":      # 没打 DONE 标记但流程确实走完了
        finished = report["finished"] = True
    probe = mutation_probe(root, repo)
    judge_res = None
    if a.judge:
        led_dir = repo / "docs" / "agentspace" / "design-doc-writer" / "features"
        led_files = sorted(led_dir.glob("*.json")) if led_dir.is_dir() else []
        ledger = json.loads(led_files[0].read_text(encoding="utf-8")) if led_files else None
        judge_res = None if stopped == "quota" else judge(a.tool, repo, brief["text"], ledger, a.turn_timeout)
        if judge_res is None:      # 被打断的那次不评审：文档还没写完，评了也是白评
            judge_res = (json.loads((root / "report.json").read_text(encoding="utf-8")).get("judge")
                         if (root / "report.json").is_file() else None)
    (root / "report.json").write_text(json.dumps(
        {"report": report, "mutation_probe": probe, "judge": judge_res}, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "report.md").write_text(render_report(report, probe, judge_res), encoding="utf-8")
    old_log = (root / "transcript.md").read_text(encoding="utf-8") + "\n\n" if resumed and (root / "transcript.md").is_file() else ""
    (root / "transcript.md").write_text(old_log + "\n\n".join(
        f"## 第 {t['turn']} 轮{'（续跑）' if resumed else ''}\n\n### 发出\n\n{t['sent']}\n\n### 回复\n\n{t['reply']}"
        for t in transcript), encoding="utf-8")
    print(render_report(report, probe, judge_res))
    print(f"报告：{root / 'report.md'}")
    return 0 if finished else 1


if __name__ == "__main__":
    sys.exit(main())
