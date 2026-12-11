"""第二轮 max 审查(2026-12-11)的回修用例: 一条发现一个编号(R01…R14), 与审查清单一一对应。

R01 依赖名没遮蔽禁用词     R02 chain 落账前没有漂移闸  R03 可执行名搜当前目录   R04 薄壳被要求用 codegraph
R05 知识文件 BOM            R06 全被驳回时缺陷页空白   R07 输出示例缺必填字段   R08 check 没写条数上限
R09 anchor 只查至少一个     R10 locate 不校验 choice    R11 行号口径             R12 Windows 锁只等 10 秒
R13 知识合并无锁            R14 已入库仍写「未入库」
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from driver import ANCHOR, Driver, SKILL_DIR, make_repo
from fbf import chain, config, gitops, knowledge, ledger, locate, prompts, report
from fbf import state as fbf_state
from fbf.models import State

BANNED, MASK = config.BANNED_PROMPT_WORDS[0], config.BANNED_WORD_MASK


# ---- R01: 构建文件里的依赖名是仓库原文, 带禁用词时 stack 相位每次都 exit 2 ----
def test_R01_依赖名带禁用词_stack提示词遮蔽后照常走完(driver):
    pom = driver.repo / "pom.xml"
    pom.write_text(pom.read_text(encoding="utf-8").replace(
        "mybatis-plus-boot-starter", f"{BANNED}-boot-starter"), encoding="utf-8")
    driver.start("OrderService.calculateTotal")
    driver.run_until(stop=lambda s: s.get("context", {}).get("kind") == "stack")
    assert driver.payload["exit_code"] == 1, driver.payload["summary"]
    declared = [d["name"] for d in driver.state["stack"]["declared"]]
    assert f"{MASK}-boot-starter" in declared and BANNED not in json.dumps(declared, ensure_ascii=False)
    prompt = Path(driver.step["context"]["prompt"]).read_text(encoding="utf-8")
    assert f"- {MASK}-boot-starter" in prompt and BANNED not in prompt
    rc, payload = driver.step_once()                       # 剧本按 state 里的名目交代依赖 → 对得上
    assert rc == 1 and payload["exit_code"] == 1, payload["summary"]
    assert payload["next_step"]["context"]["kind"] == "check"


# ---- R02: chain 落账前文件清单还没冻结, 漂移闸原本直接跳过 ----
def _edit_anchor(driver: Driver, how: str) -> None:
    path = driver.anchor_file()
    if how == "delete":
        path.unlink()
    elif how == "rename":
        path.write_text(path.read_text(encoding="utf-8").replace("calculateTotal", "computeTotal"), encoding="utf-8")
    else:
        path.write_text("// 新增的一行\n" * 3 + path.read_text(encoding="utf-8"), encoding="utf-8")


@pytest.mark.parametrize("how", ["rename", "delete"])
def test_R02_测绘调用链之前目标函数被改名或删除_追问且只能终止(driver, how):
    driver.start_anchored()
    assert driver.state["anchor"]["sha256"] == hashlib.sha256(driver.anchor_file().read_bytes()).hexdigest()
    _edit_anchor(driver, how)
    rc, payload = driver.refresh()
    step = payload["next_step"]
    assert rc == 1 and step["type"] == "ask_user" and driver.pending_key() == "drift"
    assert [o["option"] for o in step["resume"]] == ["terminate"]
    assert "找不到它的声明" in step["question"] and ANCHOR in step["question"]
    rc, _ = driver.call("answer", "--run-dir", str(driver.run_dir), "--key", "drift", "--choice", "continue_stale")
    assert rc == 3, driver.payload["summary"]                       # 强答继续也过不去
    assert driver.state["phase"] == "chain" and driver.state["pending_question"]["key"] == "drift"
    driver.refresh()
    rc, payload = driver.step_once(answer=("terminate", None))
    assert rc == 0 and payload["next_step"]["type"] == "finish" and driver.state["phase"] == "aborted"


def test_R02_测绘调用链之前目标文件被改_函数还在_继续后按新内容重新测绘(driver):
    driver.start_anchored()
    _edit_anchor(driver, "edit")
    rc, payload = driver.refresh()
    step = payload["next_step"]
    assert rc == 1 and step["type"] == "ask_user" and driver.pending_key() == "drift"
    assert [o["option"] for o in step["resume"]] == ["continue_stale", "terminate"]
    rc, payload = driver.step_once(answer=("continue_stale", None))
    assert rc == 1 and payload["next_step"]["context"]["kind"] == "chain"
    anchor = driver.state["anchor"]
    assert anchor["line"] == 16 and anchor["range"] == {"start": 16, "end": 26} and anchor["range_stale"] is True
    assert anchor["sha256"] == hashlib.sha256(driver.anchor_file().read_bytes()).hexdigest()
    assert driver.state["chain"]["files"] == {}                    # 清单仍由 chain 提交冻结
    rc, payload = driver.step_once()                               # 剧本按新锚点行现造 chain → 能过
    assert rc == 1 and payload["next_step"]["context"]["kind"] == "check", payload["summary"]
    assert driver.state["chain"]["files"][ANCHOR]["sha256"] == anchor["sha256"]
    rc, payload = driver.call("resume", "--run-dir", str(driver.run_dir))
    assert rc == 1 and payload["next_step"]["type"] == "do_work"    # 不再追问


def test_R02_清单冻结前的漂移闸对chain提交同样生效_触发追问的那次提交不落账(driver):
    driver.start_anchored()
    step = driver.step
    Path(step["output"]).write_text(json.dumps(driver.scripted("chain"), ensure_ascii=False), encoding="utf-8")
    _edit_anchor(driver, "edit")
    rc, payload = driver.call(*step["submit"]["params"])
    assert rc == 1 and payload["next_step"]["type"] == "ask_user" and driver.pending_key() == "drift"
    assert driver.state["submissions"] == [] and driver.state["phase"] == "chain"
    driver.step_once(answer=("terminate", None))
    assert driver.state["phase"] == "aborted"


# ---- R03: Windows 的 CreateProcess 对不带目录的可执行名先搜当前目录 ----
def test_R03_可执行文件只按PATH解析_不搜当前目录(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    for directory, echo in ((repo, "planted"), (repo / "sub", "planted"), (tmp_path / "bin", "real")):
        fake = directory / "git"
        fake.write_text(f"#!/bin/sh\necho {echo}\n", encoding="utf-8")
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.chdir(repo)                                        # 宿主就在被审仓库根下
    assert gitops._on_path("git") == str(tmp_path / "bin" / "git")
    assert gitops.run(["rev-parse", "--is-inside-work-tree"], repo) == (True, "real")
    assert gitops._on_path("bin/tool") == "bin/tool"                # 自带目录的不动
    monkeypatch.setenv("PATH", str(tmp_path / "not-on-disk"))       # PATH 上没有: 原样返回, 由调用方按失败处理
    assert gitops._on_path("git") == "git"
    assert gitops.run(["rev-parse"], repo) == (False, "")


# ---- R04: inspector 只有读取与搜索工具, 规则里却叫它用 codegraph ----
def test_R04_只读薄壳与它的规则里不再叫子代理用codegraph_测绘章程照旧(driver):
    driver.start_anchored()
    mapping = Path(driver.step["context"]["prompt"]).read_text(encoding="utf-8")
    assert "codegraph" in mapping                                  # 测绘用通用子代理: 章程里单独交代
    state = State.from_dict(driver.state)
    assert "codegraph" not in prompts.brief_prompt(state, driver.repo)
    assert "codegraph" not in prompts.reader_rules("契约简报撰写子代理")
    for name in (config.AGENT_INSPECTOR, config.AGENT_REFUTER):
        assert "codegraph" not in prompts.agent_rules(name)
        assert "codegraph" not in (SKILL_DIR / "agents" / f"{name}.md").read_text(encoding="utf-8")


# ---- R05: 用户级知识文件是手编的, 带 BOM 就整场起不来 ----
def test_R05_用户手编的知识文件带BOM也读得了(driver):
    seed = json.loads(knowledge.baseline_path("pitfalls").read_text(encoding="utf-8"))["pitfalls"][0]
    kdir = driver.home / "knowledge"
    kdir.mkdir(parents=True)
    (kdir / "tech-pitfalls.json").write_text(
        json.dumps({"version": 1, "pitfalls": [dict(seed, id="user-learned-demo")]}, ensure_ascii=False),
        encoding="utf-8-sig")
    rc, payload = driver.start("isNegative")
    assert rc == 1 and payload["next_step"]["type"] == "do_work", payload["summary"]
    assert driver.state["knowledge"]["pitfalls_learned"] == 1


# ---- R06: 没有成立的缺陷时, 「已驳回」子标签没被选中、分组带着 hidden ----
def test_R06_候选全部被驳回时缺陷页默认选中已驳回(rich_run):
    state = State.from_dict(rich_run.state)
    assert report._defects(state, ledger.tally(state)).count('aria-selected="true"') == 1   # 有成立的缺陷: 照旧选中第一个类别
    for cand in state.candidates:
        cand["kept"], cand["verdict"] = False, "REFUTED"
    html = report._defects(state, ledger.tally(state))
    tabs = re.findall(r'<button class="subtab"[^>]*>', html)
    assert len(tabs) == 1 and 'data-cat="refuted"' in tabs[0] and 'aria-selected="true"' in tabs[0]
    assert '<div class="cat" data-cat="refuted"><h3>已驳回</h3>' in html


# ---- R07: 提示词的输出示例照抄会被自己的校验拒收 ----
def _example(prompt: str, tail: str) -> dict:
    section = prompt.split("## 输出\n", 1)[1].split(tail, 1)[0]
    return json.loads(section.split("```json\n", 1)[1].split("\n```", 1)[0])


def test_R07_提示词里的输出示例自己就合形状(driver):
    driver.start_anchored()
    state = State.from_dict(driver.state)
    draft = _example(prompts.draft_prompt(state, driver.repo), "id 规则")
    assert knowledge.validate_entry("pitfalls", draft["items"][0], "items[0]") == []
    details = _example(prompts.details_prompt(state, driver.repo), "new_knowledge 里")
    for item in details["new_knowledge"]:
        assert knowledge.validate_entry(item["for"], item["entry"], "entry") == []
    assert "3 到 6 条 check" in prompts.details_prompt(state, driver.repo)


# ---- R08: check 提示词没写候选上限, 超限却整份拒收 ----
def test_R08_收候选的提示词都在输出说明里写明条数上限(driver):
    driver.start_anchored()
    state = State.from_dict(driver.state)
    cap = f"最多 {config.MAX_CANDIDATES_PER_ITEM} 条"
    checklist = state.knowledge["checklist"]
    check = prompts.check_prompt(state, driver.repo, checklist[0], "checklist", 1, len(checklist))
    assert cap in check.split("## 输出\n", 1)[1]
    assert cap in prompts.check_prompt(state, driver.repo, state.knowledge["pitfalls"][0], "pitfalls", 1, 1)
    for angle in config.FINAL_ANGLES:
        assert cap in prompts.angle_prompt(state, driver.repo, angle, 1, len(config.FINAL_ANGLES))
    assert cap in prompts.gap_prompt(state, driver.repo)


# ---- R09: 文档写的是「恰有一个 role=anchor」 ----
def test_R09_chain里两个anchor节点被拒(driver):
    driver.start_anchored()
    data = driver.scripted("chain")
    data["nodes"].append({"label": "OrderService.calculateTotal(2)", "file": ANCHOR, "line": 25,
                          "role": "anchor", "depth": 0, "note": "另一个重载也标成了锚点"})
    rc, _ = driver.step_once(data=data)
    assert rc == 3 and "恰有一个 role=anchor" in driver.payload["summary"] and "收到 2 个" in driver.payload["summary"]
    assert "nodes" not in driver.state["chain"]


# ---- R10: locate 追问不校验 --choice, 写错的选项静默落成「选编号」 ----
def test_R10_locate追问的选项写错也被拒(driver):
    driver.start("applyDiscount")
    assert driver.pending_key() == "locate"
    rc, _ = driver.call("answer", "--run-dir", str(driver.run_dir), "--key", "locate", "--choice", "pik", "--value", "2")
    assert rc == 3 and "pick" in driver.payload["summary"]
    assert driver.state["phase"] == "locate" and driver.state["anchor"].get("file") is None
    driver.refresh()
    rc, _ = driver.step_once(answer=("pick", "2"))
    assert rc == 1 and driver.state["phase"] == "chain" and driver.state["anchor"]["line"] == 5


# ---- R11: str.splitlines() 把换页符、U+2028、孤立的回车也当换行, 行号与宿主工具对不上 ----
def test_R11_行号只按LF数(tmp_path):
    for i, (text, count) in enumerate((("a\nb\n", 2), ("a\nb", 2), ("\n", 1), ("", 0), ("a\r\nb\r\n", 2),
                                       ("a\rb\n", 1), ("a\x0bb\x0cc d\n", 1))):
        path = tmp_path / f"x{i}.py"
        path.write_text(text, encoding="utf-8")
        assert len(locate.split_lines(text)) == count == len(chain.file_lines(path)), repr(text)
    assert locate.split_lines("a\r\n\r\nb") == ["a", "", "b"]


def test_R11_定位与调用链用同一套行号_函数前面有换页符也一样(driver):
    path = driver.repo / "src" / "main" / "python" / "discount.py"
    text = "# 说明一\x0c说明二\n# 说明三 说明四\n\n" + path.read_text(encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    assert text.count("\n") == 6 and len(text.splitlines()) == 8      # 旧口径会多出两行
    found = locate.scan(driver.repo, "apply_discount")
    assert [c["line"] for c in found["candidates"]] == [4]
    assert len(chain.file_lines(path)) == 6
    path.write_bytes(text.encode("utf-8").replace(b"\n", b"\r\n"))
    assert [c["line"] for c in locate.scan(driver.repo, "apply_discount")["candidates"]] == [4]


# ---- R12: Windows 的 LK_LOCK 只重试 10 次(每次约 1 秒)就抛错 ----
def test_R12_锁被占用时一直重试_其它错误上抛():
    calls = []

    def busy_twice():
        calls.append(1)
        if len(calls) < 4:
            raise OSError(errno.EACCES, "locked")

    fbf_state._retry_while_busy(busy_twice)
    assert len(calls) == 4

    def broken():
        raise OSError(errno.EBADF, "bad fd")

    with pytest.raises(OSError) as err:
        fbf_state._retry_while_busy(broken)
    assert err.value.errno == errno.EBADF
    # Windows 分支确实走这个循环(本机跑不到, 只能锁住源码)
    source = (SKILL_DIR / "scripts" / "fbf" / "state.py").read_text(encoding="utf-8")
    assert source.count("_retry_while_busy(lambda: msvcrt.locking(fp.fileno(), msvcrt.LK_LOCK, 1))") == 1


# ---- R13: 用户级知识文件由所有运行共用, 读-改-写没有锁 ----
_WORKER = '''
import sys, time
sys.path.insert(0, sys.argv[1])
from fbf import knowledge
proc, start = int(sys.argv[2]), float(sys.argv[3])
kind = "pitfalls"
seed = knowledge._read_validated(knowledge.baseline_path(kind), kind)[0]
time.sleep(max(0.0, start - time.time()))
for i in range(25):
    knowledge.merge_learned(kind, [dict(seed, id=f"p{proc}-e{i:02d}")], {"run": f"run-{proc}"})
'''


def test_R13_三场并行收尾_各自批准的知识条目都留下(tmp_path):
    worker = tmp_path / "worker.py"
    worker.write_text(_WORKER.lstrip(), encoding="utf-8")
    start = time.time() + 1.5                                   # 同时起跑: 读-改-写正面相撞
    procs = [subprocess.Popen([sys.executable, "-B", str(worker), str(SKILL_DIR / "scripts"), str(proc), str(start)],
                              env={**os.environ, "FBF_HOME": str(tmp_path / "home")},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for proc in range(3)]
    for proc in procs:
        _, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
    learned = json.loads((tmp_path / "home" / "knowledge" / "tech-pitfalls.json").read_text(encoding="utf-8"))
    ids = {entry["id"] for entry in learned["pitfalls"]}
    assert len(ids) == 75, sorted(set(f"p{p}-e{i:02d}" for p in range(3) for i in range(25)) - ids)


# ---- R14: 覆盖页在收尾批准之后渲染, 已入库的起草条目仍标「未入库」 ----
def test_R14_覆盖页对起草条目的入库状态说实话(rich_run):
    html = (rich_run.run_dir / "out" / "report.html").read_text(encoding="utf-8")
    assert rich_run.state["knowledge"]["decision"]["merged"] == ["hutool-str-empty"]
    assert "hutool 示例条目（本轮起草）" in html and "未入库" not in html
    state = State.from_dict(rich_run.state)
    state.knowledge["decision"]["merged"] = []                   # 用户选了「都不写」
    assert report._titles(state)["hutool-str-empty"] == "hutool 示例条目（本轮起草，未入库）"
