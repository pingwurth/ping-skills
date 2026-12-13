"""第一轮 max 审查(2026-12-11)的回修用例: 一条发现一个编号(R01…R22), 与审查清单一一对应。

R01/R02 编号 0 与负数   R03 重复候选抬高置信度   R04 禁用词四处漏洞   R05 pyproject 多行依赖
R06 超大文件             R07 report 不加锁         R08 错误说明回显原值  R09 摘要与报告没拦
R10 stdout 编码          R11 start 留半截运行      R12 (在 test_e2e)     R13 根文档 pwiki 残留
R14 (在 test_parity)     R15 norm_file 是死代码    R16 限定类名没落上    R17/R18 (在 test_e2e)
R19 写错的运行目录       R20 重投绕过漂移闸        R21 check 条数         R22 会改写 index 的死代码
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading

import pytest

from driver import ANCHOR, BEGIN, END, ENTRY, HELPER, SKILL_DIR, Driver, make_repo
from fbf import buildfiles, chain, config, gitops, handlers, knowledge, ledger, protocol, router
from fbf import state as fbf_state
from fbf.models import State

BANNED, MASK = config.BANNED_PROMPT_WORDS[0], config.BANNED_WORD_MASK
ROOT = SKILL_DIR.parent


# ---- R01 / R02: 1 起的编号不接受 0 与负数(Python 负索引会静默取到倒数第几项) ----
def test_R01_R02_编号不收0与负数_消歧与知识挑选(driver, tmp_path):
    driver.start("OrderService.calculateTotal")                # 两处同名声明 → 追问
    assert driver.step["type"] == "ask_user" and driver.pending_key() == "locate"
    for bad in ("0", "-1", "3", "x"):
        rc, _ = driver.step_once(answer=("pick", bad))
        assert rc == 3, (bad, driver.payload["summary"])
        assert driver.state["anchor"].get("file") is None      # 没有静默锚定到最后一处
        driver.refresh()
    rc, _ = driver.step_once(answer=("pick", "2"))
    assert rc == 1 and driver.step["type"] == "do_work" and driver.state["anchor"]["line"] == 25

    repo = tmp_path / "r2"
    repo.mkdir()
    make_repo(repo)
    other = Driver(repo, tmp_path / "h2")
    other.start("OrderService.calculateTotal")
    other.run_until(stop=lambda s: s["type"] == "ask_user" and other.pending_key() == "knowledge")
    assert "1. [审查项] rate-construction" in other.step["question"]
    for bad in ("0", "-1"):
        rc, _ = other.step_once(answer=("select", bad))
        assert rc == 3 and not (other.home / "knowledge").exists()      # 错的编号不落盘
        other.refresh()
    rc, _ = other.step_once(answer=("select", "1"))
    assert rc == 0 and other.step["type"] == "finish"
    learned = json.loads((other.home / "knowledge" / "review-checklist.json").read_text(encoding="utf-8"))
    assert [entry["id"] for entry in learned["items"]] == ["rate-construction"]


# ---- R03: 重复候选把置信度抬过下限后, 已终裁的保留判定要跟着改 ----
def _cand(**extra):
    return {"file": "a.py", "line": 10, "summary": "金额漏算优惠券", "failure_scenario": "x → y", "evidence": "e",
            "confidence": 0.4, "severity": "P2", "category": "logic", **extra}


def _vote(verdict):
    return {"id": "c001", "lens": "correctness", "verdict": verdict, "evidence": "e", "severity": "P2"}


def _st() -> State:
    st = State()
    st.anchor = {"file": "a.py", "line": 1, "range": {"start": 1, "end": 50}}     # 候选都落在函数体内
    return st


def test_R03_重复候选抬高了置信度_已终裁的保留判定跟着改():
    st = _st()
    ledger.ingest(st, [_cand()], None, {"round": "final", "item": "A"}, 1)
    ledger.queue_for_verify(st, ["c001"])
    ledger.apply_votes(st, {"unit": "b-001", "votes": [_vote("CONFIRMED")]})
    anchor = st.candidates[0]
    assert anchor["kept"] is False and anchor["drop_reason"] == "below_floor"
    ledger.ingest(st, [_cand(line=11, summary="金额漏算了优惠券", confidence=0.9)], None,
                  {"round": "gap", "item": "GAP"}, 2)
    assert [c["status"] for c in st.candidates] == ["verified", "dup"]     # 重复行只留一行记录, 来源累加在锚上
    assert len(anchor["sources"]) == 2
    assert anchor["confidence"] == 0.9 and anchor["kept"] is True and anchor["drop_reason"] is None
    assert (st.accounting["kept"], st.accounting["below_floor"]) == (1, 0)
    assert len(ledger.kept(st)) == 1 and ledger.tally(st)["below"] == 0

    st = _st()                                      # 被驳回的不因置信度抬高而复活
    ledger.ingest(st, [_cand(conf=0.9, summary="并发下丢更新")], None, {"round": "final", "item": "A"}, 1)
    ledger.queue_for_verify(st, ["c001"])
    ledger.apply_votes(st, {"unit": "b-001", "votes": [_vote("REFUTED")]})
    ledger.ingest(st, [_cand(line=11, summary="并发下丢了更新", confidence=0.95)], None,
                  {"round": "gap", "item": "GAP"}, 2)
    assert st.candidates[0]["kept"] is False and st.candidates[0]["drop_reason"] == "refuted"


# ---- R04: 仓库原文里的禁用词在四处漏过出口拦截, 一处就把运行卡死 ----
def test_R04_被审声明里的禁用词进追问前被遮蔽_运行不会卡死(driver):
    path = driver.repo / ANCHOR
    lines = path.read_text(encoding="utf-8").split("\n")
    at = next(i for i, line in enumerate(lines) if "calculateTotal(List<BigDecimal> prices) {" in line)
    lines[at] = lines[at].replace("{", f"{{ // {BANNED}: 金额都大于零")
    path.write_text("\n".join(lines), encoding="utf-8")
    rc, payload = driver.start("OrderService.calculateTotal")
    assert rc == 1 and driver.step["type"] == "ask_user" and driver.pending_key() == "locate"
    assert BANNED not in json.dumps(payload, ensure_ascii=False)
    assert f"{MASK}: 金额都大于零" in driver.step["question"]
    rc, payload = driver.step_once(answer=("pick", "2"))           # 选带这段注释的那一处
    assert rc == 1 and payload["next_step"]["type"] == "do_work"
    assert BANNED not in json.dumps(payload, ensure_ascii=False)


def test_R04_漂移追问与错误说明里的仓库原文同样遮蔽():
    st = State()
    st.pending_question = {"key": "drift", "changed": [f"src/{BANNED}/a.py", "b.py"]}
    question = router.ask_decision(st, "run").question
    assert BANNED not in question and f"src/{MASK}/a.py" in question and "- b.py" in question
    err = handlers.state_error(f"读取失败: /repo/{BANNED}/x.json", f"问题 /repo/{BANNED}/x.json")
    assert BANNED not in err.summary + err.question
    assert BANNED not in handlers.internal_error(RuntimeError(f"bad path /repo/{BANNED}/x")).summary


def test_R04_仓库目录名带禁用词_运行目录路径仍是ASCII(driver, tmp_path):
    repo = tmp_path / f"{BANNED}项目"                     # 仓库顶层目录名本身就带禁用词
    repo.mkdir()
    make_repo(repo)
    slug = fbf_state.repo_slug(repo)
    assert slug == f"repo-{slug.split('-')[-1]}" and slug.isascii()      # 只留 ASCII 安全字符
    drv = Driver(repo, tmp_path / "home2")
    rc, payload = drv.start("isNegative")
    assert rc == 1 and payload["next_step"]["type"] == "do_work"
    assert BANNED not in json.dumps(payload, ensure_ascii=False) and slug in payload["next_step"]["output"]


# ---- R05: pyproject 的依赖数组通常写成多行 ----
def test_R05_pyproject的多行依赖数组扫得到(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndependencies = [\n    "requests>=2.31",\n    "flask==3.0.0",  # web\n'
        '    "pydantic[email]>=2.6",\n]\n\n[tool.poetry.dependencies]\npython = "^3.11"\nclick = "^8.1"\n'
        '[tool.ruff]\nline-length = 100\n', encoding="utf-8")
    by_name = {d["name"]: d for d in buildfiles.declared(tmp_path, "x.py")}
    assert set(by_name) == {"requests", "flask", "pydantic", "click"}
    assert by_name["flask"]["version"] == "==3.0.0" and by_name["pydantic"]["version"] == ">=2.6"
    assert by_name["click"]["version"] == "" and by_name["requests"]["source"] == "pyproject.toml"


# ---- R06: 读不成行的超大文件, 行号无从核对, 不能永远拒收 ----
def test_R06_超过8MiB的文件不核对行号_调用链不再永远被拒(driver):
    big = driver.repo / "vendor" / "bundle.min.js"
    big.parent.mkdir()
    big.write_bytes(b"x;" * (4 * 1024 * 1024 + 8))            # 8 MiB 出头, 没有换行
    st = State()
    st.anchor = {"file": ANCHOR, "line": 13, "name": "calculateTotal"}
    data = {"anchor_range": {"start": 13, "end": 23}, "summary": "s",
            "nodes": [{"label": "a", "file": ANCHOR, "line": 13, "role": "anchor"},
                      {"label": "bundle", "file": "vendor/bundle.min.js", "line": 500000, "role": "callee"}],
            "edges": []}
    assert chain.validate_chain(st, data, driver.repo) == []
    cand = {"file": "vendor/bundle.min.js", "line": 500000, "summary": "问题", "failure_scenario": "x", "evidence": "y",
            "confidence": 0.8, "severity": "P2", "category": "logic", "via": "被调方"}
    assert ledger.validate_candidate(cand, driver.repo, st, "candidates[0]") == []
    for bad in (0, -3, True):
        assert any(".line 必须" in e for e in ledger.validate_candidate({**cand, "line": bad}, driver.repo, st, "c"))
    assert ledger.validate_candidate({**cand, "file": HELPER, "line": 6}, driver.repo, st, "c") == []   # 小文件照常核对
    too_big = ledger.validate_candidate({**cand, "file": HELPER, "line": 60}, driver.repo, st, "c")
    assert any(".line 必须" in e for e in too_big)


# ---- R07: report 与提交同一把锁 ----
def test_R07_report与提交用同一把锁_不会存回旧状态(driver):
    driver.start_anchored()
    result = []

    def run_report():
        result.append(handlers.cmd_report(argparse.Namespace(run_dir=str(driver.run_dir))))

    with fbf_state.StateStore(driver.run_dir).locked():      # 一个进行中的提交正持有锁
        worker = threading.Thread(target=run_report)
        worker.start()
        worker.join(0.6)
        assert worker.is_alive() and result == []            # 报告在读等锁, 没有读走旧状态
    worker.join(10)
    assert result == [0]


# ---- R08: 拒收说明会回显提交里的原值, 原值带禁用词时说明本身必须发得出去 ----
def test_R08_提交原值里的禁用词不会让拒收说明发不出去(driver):
    driver.start_anchored()
    driver.step_once()
    rc, payload = driver.step_once(data={**driver.scripted("check"), "status": BANNED + "找到了"})
    assert rc == 3 and "含禁用词" in payload["summary"]
    assert BANNED not in json.dumps(payload, ensure_ascii=False)
    driver.refresh()                                         # 被拒后像真实流程那样 resume 取回当前步骤
    rc, payload = driver.step_once()                         # 照常推进
    assert rc == 1 and "清单排查 2/18" in payload["summary"]


# ---- R09: 协议块的摘要与报告也过禁用词这一关(遮蔽, 不拦) ----
def test_R09_协议块的摘要与报告也过禁用词这一关(capsys):
    payload = {"protocol_version": config.NEXT_STEP_PROTOCOL_VERSION, "script": "fbf.py", "status": "success",
               "exit_code": 0, "summary": f"已选定 {BANNED}目录/util.py:3", "artifacts": [],
               "next_step": {"type": "finish", "reason": "r", "report": f"函数 bar（{BANNED}目录/util.py:3）三轮审查完成"}}
    protocol.emit(payload)
    out = capsys.readouterr().out
    assert BANNED not in out and out.count(MASK) == 2 and out.count(config.NEXT_STEP_END_MARKER) == 1
    with pytest.raises(ValueError, match="含提示词禁用词"):          # 指令类文本仍然命中即停
        protocol.emit({**payload, "next_step": {"type": "do_work", "instructions": BANNED}})


# ---- R10: stdout 编不了中文时协议块照样完整 ----
def test_R10_stdout编不了中文时协议块照样完整(driver):
    env = {**driver.env, "PYTHONIOENCODING": "ascii"}
    for args, expected in ((["start", "--function", "OrderService.calculateTotal"], 1),
                           (["start", "--function", "nope"], 3), ([], 3)):
        proc = subprocess.run([sys.executable, "-B", str(ENTRY), *args], cwd=str(driver.repo), capture_output=True,
                              text=True, env=env)
        assert proc.returncode == expected and "Traceback" not in proc.stderr, (args, proc.stderr[-300:])
        assert proc.stdout.count(BEGIN) == 1 and proc.stdout.count(END) == 1
        json.loads(proc.stdout.split(BEGIN)[1].split(END)[0])


# ---- R11: start 建好运行目录后出错, 不留半截运行 ----
def test_R11_start在路由时出错_不留半截运行_用户目录原样(driver, monkeypatch):
    monkeypatch.setenv("FBF_HOME", str(driver.home))

    def boom(*args, **kwargs):
        raise ValueError("references/final-review.md 缺少『## A · …』一节")

    monkeypatch.setattr(router, "decide", boom)
    args = argparse.Namespace(function="OrderService.calculateTotal", repo=str(driver.repo), run_dir=None, force=False)
    with pytest.raises(handlers.StepError) as caught:
        handlers.cmd_start(args)
    assert caught.value.decision.exit_code == 2
    assert not list(driver.home.rglob("state.json"))

    mine = driver.home.parent / "mine"                        # 用户指定的目录: 只删这次新建的
    mine.mkdir()
    (mine / "notes.txt").write_text("用户的笔记", encoding="utf-8")
    with pytest.raises(handlers.StepError):
        handlers.cmd_start(argparse.Namespace(function="isNegative", repo=str(driver.repo), run_dir=str(mine), force=False))
    assert [entry.name for entry in mine.iterdir()] == ["notes.txt"]

    monkeypatch.undo()
    assert driver.start("isNegative")[0] == 1                 # 没有残留运行, 不用 --force


# ---- R13: 根文档里已删除的 pwiki ----
@pytest.mark.skipif(not ((ROOT / "CLAUDE.md").is_file() and (ROOT / "code-review-p").is_dir()),
                    reason="不在 ping-skills 仓库布局里(单独安装时)")
def test_R13_根文档不再提已删除的pwiki_并写明diff_review():
    for name in ("CLAUDE.md", "AGENTS.md"):
        text = (ROOT / name).read_text(encoding="utf-8")   # design-doc-writer 读的 .pwiki 知识源不在此列
        assert "| `pwiki" not in text and "### pwiki" not in text and " / pwiki /" not in text, name
        assert "| `diff-review" in text, name
    assert "### diff-review" in (ROOT / "CLAUDE.md").read_text(encoding="utf-8")


# ---- R15: 去重比路径要走归一函数(共享用例集认证的就是它) ----
def test_R15_去重比路径走归一_与共享用例集同一套语义():
    seen = [{"id": "c001", "file": "src/a.java", "line": 10, "summary": "缺少并发锁，重复提交订单", "status": "fresh"}]
    same = {"file": "./src/a.java", "line": 11, "summary": "缺少并发锁，重复提交订单"}
    assert ledger.find_dup(seen, same) is seen[0]


# ---- R16: 用户只给函数名时, 记下声明所在的类型 ----
def test_R16_只给函数名时记下声明所在的类型(driver):
    driver.start("calculateTotal")
    assert driver.step["type"] == "ask_user"
    driver.step_once(answer=("pick", "1"))
    assert driver.state["anchor"]["qualifier"] == "OrderService"
    assert "测绘调用链: OrderService.calculateTotal" in driver.payload["summary"]
    driver.start("isNegative", "--force")
    assert driver.state["anchor"]["qualifier"] == "PriceRules"


# ---- R19: 写错的 --run-dir 不留空壳目录 ----
def test_R19_写错的运行目录不留空壳(driver, tmp_path):
    wrong = tmp_path / "no-such-run"
    rc, payload = driver.call("submit", "--kind", "chain", "--file", "x.json", "--run-dir", str(wrong))
    assert rc == 3 and "没有找到运行目录" in payload["summary"] and not wrong.exists()


# ---- R20: 字节相同的重投不能绕过「目标文件变了」的追问 ----
def test_R20_字节相同的重投也要过漂移闸(driver):
    driver.start_anchored()
    chain_step = driver.step
    driver.step_once()                                       # 调用链落账, 文件清单冻结
    path = driver.repo / ANCHOR
    path.write_text(path.read_text(encoding="utf-8") + "\n// 中途加的一行\n", encoding="utf-8")
    rc, payload = driver.call(*chain_step["submit"]["params"])
    assert rc == 1 and payload["next_step"]["type"] == "ask_user" and driver.pending_key() == "drift"
    assert len(driver.state["submissions"]) == 1


# ---- R21: 起草踩坑项的逐条排查 3 到 6 条(文档这么写, 校验也要这么拦) ----
def test_R21_起草踩坑项的逐条排查要3到6条(driver, tmp_path):
    def entry(count):
        return {"id": "p-x", "title": "t", "pitfall": "p", "check": [f"查{i}" for i in range(count)],
                "category": "logic", "source": "s", "tech": ["java"]}

    assert knowledge.validate_entry("pitfalls", entry(3), "e") == []
    assert knowledge.validate_entry("pitfalls", entry(6), "e") == []
    assert "e.check 要 3 到 6 条(收到 2 条)" in "\n".join(knowledge.validate_entry("pitfalls", entry(2), "e"))
    assert "e.check 要 3 到 6 条(收到 7 条)" in "\n".join(knowledge.validate_entry("pitfalls", entry(7), "e"))
    doc = (SKILL_DIR / "references" / "submissions.md").read_text(encoding="utf-8")
    assert "`check` 3 到 6 条" in doc and knowledge.PITFALL_CHECK_RANGE == (3, 6)

    rich = Driver(driver.repo, tmp_path / "home-rich", rich=True)       # rich 剧本经过起草这一步
    rich.start_anchored()
    rich.run_until(stop=lambda s: s.get("context", {}).get("kind") == "pitfalls")
    thin = {"items": [{"id": "hutool-str-empty", "tech": ["hutool"], "title": "t", "pitfall": "p", "check": ["找调用"],
                       "category": "logic", "source": "示例出处"}]}
    rc, payload = rich.step_once(data=thin)
    assert rc == 3 and "check 要 3 到 6 条(收到 1 条)" in payload["summary"]


# ---- R22: 对被审仓库的 git 调用一个都不能写 ----
def test_R22_git调用不改写被审仓库的index(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=str(tmp_path), check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "new.py").write_text("y = 2\n", encoding="utf-8")
    git("add", "a.py")
    git("commit", "-q", "-m", "init")
    index = tmp_path / ".git" / "index"
    before = index.read_bytes()
    old = index.stat().st_mtime - 3600
    os.utime(tmp_path / "a.py", (old, old))       # index 里的 stat 信息过期: 此时一条 git status 就会改写它
    assert gitops.is_git_repo(tmp_path) and gitops.repo_root(tmp_path) == tmp_path
    assert gitops.head_sha(tmp_path) and set(gitops.ls_files(tmp_path)) == {"a.py", "new.py"}
    assert index.read_bytes() == before
    assert not hasattr(gitops, "porcelain_z") and not hasattr(gitops, "untracked_files")
