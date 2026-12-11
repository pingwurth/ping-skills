"""第三轮 max 审查(2026-12-11 晚)的回修用例: 一条发现一个编号(R01…R14), 与审查清单一一对应。

R01 选编号之前文件变了   R02 路径带禁用词         R03 裸名兜底             R04 stack 提示词的遮蔽说明
R05 range_stale 没清     R06 package.json 带 BOM  R07 非 UTF-8 的文件名    R08 软链逃出仓库
R09 terminate 的说明     R10 运行目录带禁用词     R11 同一份提交 id 重复    R12 验证依据不进报告
R13 协议标记字面量       R14 核查过的位置只留条数
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from driver import ANCHOR, Driver, SKILL_DIR, make_repo
from fbf import buildfiles, chain, config, gitops, locate, protocol, router, submits, words
from fbf import state as fbf_state
from fbf.models import State

BANNED, MASK = config.BANNED_PROMPT_WORDS[0], config.BANNED_WORD_MASK
BANNED_DIR = f"src/main/java/com/{BANNED}规则"          # 仓库相对路径里带禁用词的目录
REAL_ANCHOR = f"{BANNED_DIR}/OrderService.java"


def _move_sources(driver: Driver) -> None:
    """把夹具仓库的 Java 源码整体挪进目录名带禁用词的目录(锚点与候选都在里面)。"""
    old = driver.repo / "src" / "main" / "java" / "com" / "example"
    shutil.move(str(old), str(driver.repo / BANNED_DIR))


def _edit_anchor(driver: Driver, how: str) -> None:
    path = driver.repo / ANCHOR
    if how == "delete":
        path.unlink()
    else:
        path.write_text(path.read_text(encoding="utf-8").replace("calculateTotal", "computeTotal"), encoding="utf-8")


# ---- R01: 同名声明的追问挂着的时候目标文件变了, 选编号不能锚在过期的行上 ----
def test_R01_追问期间文件被改_选编号时按最新内容重扫再问(driver):
    driver.start("OrderService.calculateTotal")                # 两处同名 → 追问
    path = driver.repo / ANCHOR
    path.write_text("// 追问期间插进来的一行\n" * 4 + path.read_text(encoding="utf-8"), encoding="utf-8")
    rc, payload = driver.step_once(answer=("pick", "2"))
    step = payload["next_step"]
    assert rc == 1 and step["type"] == "ask_user" and driver.pending_key() == "locate"
    assert "按最新内容重新扫出来" in step["question"] and "候选已按最新内容刷新" in payload["summary"]
    assert [c["line"] for c in driver.state["anchor"]["candidates"]] == [17, 29]
    rc, payload = driver.step_once(answer=("pick", "1"))
    assert rc == 1 and payload["next_step"]["context"]["kind"] == "chain"
    anchor = driver.state["anchor"]
    assert anchor["line"] == 17 and "calculateTotal(List<BigDecimal> prices, String coupon) {" in anchor["text"]
    rc, payload = driver.step_once()                          # 剧本按新锚点行造 chain → 过
    assert rc == 1 and payload["next_step"]["context"]["kind"] == "check", payload["summary"]


@pytest.mark.parametrize("how", ["delete", "rename"])
def test_R01_追问期间文件被删或函数被改名_选编号时只能终止(driver, how):
    driver.start("OrderService.calculateTotal")
    _edit_anchor(driver, how)
    rc, _ = driver.step_once(answer=("pick", "1"))
    assert rc == 3 and "只能终止" in driver.payload["summary"]
    assert driver.state["phase"] == "locate" and driver.state["pending_question"]["key"] == "locate"
    driver.refresh()
    rc, payload = driver.step_once(answer=("terminate", None))
    assert rc == 0 and payload["next_step"]["type"] == "finish" and driver.state["phase"] == "aborted"


# ---- R02: 仓库相对路径是标识符 —— 路径里带禁用词的文件照常审 ----
def test_R02_标识符字段的还原与跳过是规则模块给的():
    assert words.unmask_banned(f"src/{MASK}/a.py") == f"src/{BANNED}/a.py" and words.unmask_banned("a.py") == "a.py"
    data = {"file": f"a/{BANNED}/b.py", "nodes": [{"file": f"a/{MASK}/c.py", "note": f"说明{BANNED}"}]}
    assert words.scan_banned(data, skip=words.PATH_KEYS) == ["$.nodes[0].note(含禁用词)"]
    assert words.scan_banned(data) == ["$.file(含禁用词)", "$.nodes[0].note(含禁用词)"]


def test_R02_路径带禁用词的文件照常审_走完全程(driver):
    _move_sources(driver)
    rc, payload = driver.start("OrderService.calculateTotal")
    assert rc == 1 and payload["next_step"]["type"] == "ask_user" and MASK in payload["next_step"]["question"]
    driver.run_to_finish()
    assert [rc for _, _, rc in driver.trace if rc not in (0, 1)] == []       # 没有一步因为禁用词被拒或 exit 2
    state = driver.state
    assert state["anchor"]["file"] == REAL_ANCHOR and REAL_ANCHOR in state["chain"]["files"]
    assert {c["file"] for c in state["candidates"]} == {REAL_ANCHOR}        # 落账的是真实路径
    for text in [p.read_text(encoding="utf-8") for p in (driver.run_dir / "prompts").glob("*.md")] \
            + [json.dumps(p, ensure_ascii=False) for p in driver.payloads]:
        assert BANNED not in text                                             # 提示词与协议块里一律是遮蔽写法
    assert REAL_ANCHOR in (driver.run_dir / "out" / "report.html").read_text(encoding="utf-8")


def test_R02_提交里的路径照提示词写遮蔽写法也收_落账是真实路径(driver):
    _move_sources(driver)
    driver.start("OrderService.calculateTotal")
    rc, payload = driver.step_once(answer=("pick", "1"))      # 第一个重载: 剧本的 chain 按它的签名行造
    assert rc == 1 and payload["next_step"]["context"]["kind"] == "chain"
    data = driver.scripted("chain")
    for node in data["nodes"]:
        node["file"] = node["file"].replace(BANNED, MASK)
    rc, _ = driver.step_once(data=data)
    assert rc == 1, driver.payload["summary"]
    assert [n["file"] for n in driver.state["chain"]["nodes"]] == [REAL_ANCHOR] * 2
    helper = f"{BANNED_DIR}/PriceRules.java"
    check = driver.scripted("check")
    check["candidates"] = [driver.candidate(0, "isNegative 用 doubleValue 比较",
                                            file=helper.replace(BANNED, MASK), via="被目标函数调用")]
    check["examined"] = [{"where": helper.replace(BANNED, MASK) + ":4", "note": "看了判空"}]
    rc, _ = driver.step_once(data=check)
    assert rc == 1, driver.payload["summary"]
    assert driver.state["candidates"][0]["file"] == helper
    assert driver.state["coverage"]["checklist"]["line-by-line-logic"]["examined_list"][0]["where"] == helper + ":4"


# ---- R03: PATH 上找不到可执行文件时不拿裸名去启动(Windows 会搜当前目录) ----
def test_R03_PATH上没有可执行文件时不拿裸名去启动(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    planted = repo / "git"                                     # 被审仓库根下放了一个同名的
    planted.write_text("#!/bin/sh\necho planted\n", encoding="utf-8")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "not-on-disk"))  # PATH 上没有 git
    monkeypatch.chdir(repo)
    assert gitops._on_path("git") is None
    assert gitops.run(["rev-parse"], repo) == (False, "")      # 什么都没启动
    assert gitops.is_git_repo(repo) is False and gitops.repo_root(repo) is None
    assert gitops.ls_files(repo) == [] and not (repo / ".git").exists()


# ---- R04: 依赖名带禁用词时, stack 提示词要说明「照遮蔽写法写名字」 ----
def test_R04_依赖名带禁用词时stack提示词带遮蔽说明(driver):
    pom = driver.repo / "pom.xml"
    pom.write_text(pom.read_text(encoding="utf-8").replace(
        "mybatis-plus-boot-starter", f"{BANNED}-parser"), encoding="utf-8")
    driver.start("OrderService.calculateTotal")
    driver.run_until(stop=lambda s: s.get("context", {}).get("kind") == "stack")
    prompt = Path(driver.step["context"]["prompt"]).read_text(encoding="utf-8")
    assert f"- {MASK}-parser" in prompt and "照这个遮蔽后的样子写名字" in prompt and BANNED not in prompt


# ---- R05: chain 落账前选了「继续」, 落账之后不再是「按语法重估」 ----
def test_R05_chain落账前选了继续_落账后不再写按语法重估(driver):
    driver.start_anchored()
    path = driver.anchor_file()
    path.write_text("// 新增的一行\n" * 3 + path.read_text(encoding="utf-8"), encoding="utf-8")
    driver.refresh()
    driver.step_once(answer=("continue_stale", None))
    assert driver.state["anchor"]["range_stale"] is True        # 落账前: 范围确实是重估的
    rc, payload = driver.step_once()                            # chain 落账
    assert rc == 1 and "range_stale" not in driver.state["anchor"]
    prompt = Path(payload["next_step"]["context"]["prompt"]).read_text(encoding="utf-8")
    assert "按语法重估" not in prompt
    assert driver.state["drift"]["note"] == "1 个被审文件在调用链测绘之前变更过, 已按新内容重新测绘"


# ---- R06: 构建文件带 BOM(人手编辑的文件常见) ----
def test_R06_packagejson与composer带BOM也扫得出依赖(tmp_path):
    (tmp_path / "src").mkdir()
    for name, text in (("package.json", '{"dependencies": {"lodash": "^4.17.21"}}'),
                       ("composer.json", '{"require": {"monolog/monolog": "^3.0"}}')):
        (tmp_path / name).write_text(text, encoding="utf-8-sig")
    assert [d["name"] for d in buildfiles.declared(tmp_path, "src/a.js")] == ["lodash", "monolog/monolog"]


# ---- R07: 文件名不是合法 UTF-8 的文件: 跳过它、别崩; 仓库路径含这种字符时明说 ----
@pytest.mark.skipif(os.name == "nt", reason="Windows 上造不出非 UTF-8 的文件名")
def test_R07_文件名不是合法UTF8的文件不扫_仓库路径含这种字符时直接说清(driver, tmp_path):
    legacy = os.fsdecode(driver.repo.as_posix().encode("utf-8") + b"/caf\xe9-old.py")   # latin-1 的 é
    Path(legacy).write_text("def legacy_fn():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(driver.repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(driver.repo), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", "legacy"], check=True)
    assert "�" in next(n for n in gitops.ls_files(driver.repo) if "caf" in n)      # git 的输出确实解不出来
    assert locate.scan(driver.repo, "legacy_fn")["candidates"] == []
    assert [c["file"] for c in locate.scan(driver.repo, "isNegative")["candidates"]] == [ANCHOR.replace("OrderService", "PriceRules")]
    rc, _ = driver.call("start", "--function", "legacy_fn")
    assert rc == 3 and "全仓库没有找到函数 legacy_fn" in driver.payload["summary"]

    plain = tmp_path / "plain"                                 # 非 git 目录: 以前这里直接 exit 2
    (plain / "pkg").mkdir(parents=True)
    (plain / "pkg" / "ok.py").write_text("def ok_fn():\n    return 1\n", encoding="utf-8")
    with open(os.fsdecode(plain.as_posix().encode("utf-8") + b"/caf\xe9-old.py"), "w", encoding="utf-8") as fh:
        fh.write("def legacy_fn():\n    return 1\n")
    other = Driver(plain, tmp_path / "home")
    rc, _ = other.call("start", "--function", "legacy_fn", "--repo", plain)
    assert rc == 3 and "全仓库没有找到函数 legacy_fn" in other.payload["summary"]
    rc, _ = other.call("start", "--function", "ok_fn", "--repo", plain)
    assert rc == 1 and other.payload["next_step"]["type"] == "do_work"

    weird = os.fsdecode(tmp_path.as_posix().encode("utf-8") + b"/caf\xe9-repo")          # 仓库路径本身带这种字节
    os.mkdir(weird)
    make_repo(Path(weird))
    assert gitops.repo_root(weird) is None                    # 解出来的路径对不上真实目录: 不采信
    slug = fbf_state.repo_slug(Path(weird))
    assert re.fullmatch(r"caf-+-repo-[0-9a-f]{8}", slug), slug    # 只留 ASCII: 解不出的字符折成连字符
    third = Driver(Path(weird), tmp_path / "home2")
    rc, _ = third.call("start", "--function", "isNegative")
    assert rc == 3 and "不是合法 UTF-8" in third.payload["summary"]
    assert not (tmp_path / "home2" / "runs").exists()          # 没留半截运行


# ---- R08: 仓库内指向仓库外的软链不算仓库里的文件 ----
@pytest.mark.skipif(os.name == "nt", reason="Windows 上建软链要特权")
def test_R08_仓库内指向仓库外的软链不算仓库里的文件(driver, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Poison.java").write_text("class Poison {}\n", encoding="utf-8")
    (outside / "Linked.java").write_text("class Linked {\n    public int linked() { return 1; }\n}\n", encoding="utf-8")
    (driver.repo / "linkdir").symlink_to(outside, target_is_directory=True)
    (driver.repo / "Linked.java").symlink_to(outside / "Linked.java")        # 软链文件
    (driver.repo / "OK.java").symlink_to(driver.repo / "src" / "main" / "java" / "com" / "example" / "PriceRules.java")
    root = driver.repo.resolve()
    for bad in ("linkdir/Poison.java", "Linked.java"):
        with pytest.raises(ValueError, match="经软链逃出"):
            chain.norm_rel(bad, root)
    assert chain.norm_rel("OK.java", root) == "OK.java" and chain.norm_rel("a.py", None) == "a.py"
    assert locate.scan(driver.repo, "linked")["candidates"] == []            # 经软链读得到的声明不当候选
    assert {c["file"] for c in locate.scan(driver.repo, "isNegative")["candidates"]} == {
        "src/main/java/com/example/PriceRules.java", "OK.java"}              # 仓库内 → 仓库内: 照常
    driver.start_anchored()
    data = driver.scripted("chain")
    data["nodes"].append({"label": "Poison", "file": "linkdir/Poison.java", "line": 1,
                          "role": "callee", "depth": 1, "note": ""})
    rc, _ = driver.step_once(data=data)
    assert rc == 3 and "经软链逃出被审仓库" in driver.payload["summary"]


# ---- R09: schema 与文档要说清 terminate 选项也带命令、必须执行 ----
def test_R09_文档与schema写明terminate选项也带命令():
    schema = (SKILL_DIR / "protocol" / "next-step.schema.json").read_text(encoding="utf-8")
    assert "terminate 选项无" not in schema and "terminate 选项同样带命令" in schema
    models = (SKILL_DIR / "scripts" / "fbf" / "models.py").read_text(encoding="utf-8")
    assert "空串 script 表示无命令" not in models and "terminate 也是" in models
    assert "`terminate` 也要执行" in (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    state = State()
    state.anchor = {"name": "f", "candidates": [{"file": "a", "line": 1, "text": "t"}]}
    state.pending_question = {"key": "locate"}
    stop = [opt for opt in router.ask_decision(state, "/tmp/x").resume if opt.option == "terminate"][0]
    assert stop.script == config.ENTRY_FILENAME and stop.params[-1] == "terminate"


# ---- R10: 运行目录的路径带禁用词 → 一开始就拒, 不留半截运行 ----
def test_R10_运行目录的路径带禁用词时一开始就拒_不留半截运行(driver, tmp_path):
    run_dir = tmp_path / f"run-{BANNED}"
    rc, _ = driver.call("start", "--function", "isNegative", "--run-dir", run_dir)
    assert rc == 3 and "运行目录的路径里有提示词禁用词" in driver.payload["summary"]
    assert BANNED not in json.dumps(driver.payload, ensure_ascii=False) and not run_dir.exists()
    home = tmp_path / f"home-{BANNED}"                         # FBF_HOME 本身带禁用词: 默认运行目录就在它下面
    other = Driver(driver.repo, home)
    rc, _ = other.call("start", "--function", "isNegative")
    assert rc == 3 and "FBF_HOME" in other.payload["summary"] and not (home / "runs").exists()


# ---- R11: 同一份提交里的知识条目 id 重复 ----
def test_R11_同一份提交里的知识条目id重复被拒(driver):
    state = State()
    state.repo = {"root": str(driver.repo)}
    state.knowledge = {"checklist": [{"id": "a"}], "pitfalls": [], "proposals": []}
    entry = {"id": "rate-rule", "title": "t", "category": "data", "source": "s",
             "statement": "x", "how": ["找构造调用"]}
    details = {"details": [], "summary_bullets": ["a", "b", "c"], "open_questions": [],
               "residual_risks": [], "testing_gaps": [],
               "new_knowledge": [{"for": "checklist", "entry": entry}, {"for": "checklist", "entry": dict(entry)}]}
    assert "new_knowledge[1].entry.id 与本次提交里的另一条重复: rate-rule" in submits.validate(
        state, "details", details, driver.repo, {})
    state.stack = {"items": [{"name": "hutool", "kind": "util", "usage": "used", "evidence": "a:1", "aliases": []}],
                   "ignored": []}
    draft = {"id": "hutool-str", "tech": ["hutool"], "title": "t", "pitfall": "p",
             "check": ["a", "b", "c"], "category": "logic", "source": "s", "versions": ""}
    assert "items[1].id 与本次提交里的另一条重复: hutool-str" in submits.validate(
        state, "pitfalls", {"items": [draft, dict(draft)]}, driver.repo, {})


# ---- R12: 成立的缺陷卡片带验证依据 ----
def test_R12_成立的缺陷卡片带验证依据(rich_run):
    html = (rich_run.run_dir / "out" / "report.html").read_text(encoding="utf-8")
    verified = [c for c in rich_run.state["candidates"] if c.get("kept") and c.get("evidence_final")]
    assert verified and all(c["evidence_final"] in html for c in verified)
    assert html.count("<h5>验证依据</h5>") == len(verified)
    assert "验证依据（对抗验证的引证" in (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")


# ---- R13: 被审仓库的原文里带着协议标记本身 ----
def test_R13_协议块里的标记字面量被拆开_输出里标记恰好一对(capsys):
    begin, end = config.NEXT_STEP_BEGIN_MARKER, config.NEXT_STEP_END_MARKER
    protocol.emit({"protocol_version": "1.0", "script": "fbf.py", "status": "needs_input", "exit_code": 1,
                   "summary": f"摘要 {begin}", "artifacts": [],
                   "next_step": {"type": "ask_user", "reason": "r",
                                 "question": f'2. a.py:3 — def parse(marker="{end}"):',
                                 "report": f"收尾 {end}"}})
    out = capsys.readouterr().out
    assert out.count(begin) == out.count(end) == 1
    body = json.loads(re.search(re.escape(begin) + r"\n(.*?)\n" + re.escape(end), out, re.S).group(1))
    assert body["summary"] == "摘要 ::: NEXT_STEP_BEGIN:::"
    assert body["next_step"]["question"].endswith('def parse(marker="::: NEXT_STEP_END:::"):')
    assert body["next_step"]["report"] == "收尾 ::: NEXT_STEP_END:::"


# ---- R14: 核查过的位置要留痕(位置 + 结论), 不能只留一个条数 ----
def test_R14_核查过的位置留在覆盖页与台账导出里(plain_run):
    first = plain_run.state["coverage"]["checklist"]["line-by-line-logic"]
    assert first["examined"] == 1 and first["examined_list"] == [{"where": ANCHOR + ":19", "note": "divide 缺精度"}]
    exported = json.loads((plain_run.run_dir / "out" / "ledger.json").read_text(encoding="utf-8"))
    assert exported["coverage"]["final"]["A"]["examined_list"] == [{"where": ANCHOR + ":15", "note": "构造方式"}]
    html = (plain_run.run_dir / "out" / "report.html").read_text(encoding="utf-8")
    assert html.count("<summary>各条目核查过的位置</summary>") == 3            # 三轮各一份, 折叠在覆盖表下面
    assert f"<li><code>{ANCHOR}:19</code> — divide 缺精度</li>" in html


def test_R14_核查位置很多时只留前若干处_条数照实记(driver):
    driver.start_anchored()
    driver.step_once()
    data = driver.scripted("check")
    data["examined"] = [{"where": f"{ANCHOR}:{i % 30 + 1}", "note": f"第 {i} 处"} for i in range(config.MAX_EXAMINED)]
    driver.step_once(data=data)
    entry = driver.state["coverage"]["checklist"]["line-by-line-logic"]
    assert entry["examined"] == config.MAX_EXAMINED and len(entry["examined_list"]) == config.MAX_EXAMINED_KEPT
