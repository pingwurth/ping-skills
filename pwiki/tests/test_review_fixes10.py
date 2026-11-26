"""第九轮 max 审查回修回归测试。

批次①(发现 1/2/3/5/9): 跨分区发布破坏 / LINING 崩溃窗口死锁 / r8 #49
超帽回归 / 无 token 终写覆盖已完成稿 / next 复核漏 LINING。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from conftest import _cli, _ctx
from test_e2e import _fixture, _write_all_jobs
from test_review_fixes5 import _db, _run
from test_review_fixes8 import _skip_pending

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pwiki_lib import config  # noqa: E402


# --------------------------------------------------------------------------- #
# r9 #1 发布树按 locale 共享: 一支 finish 不得删另一分支分区的文件
# --------------------------------------------------------------------------- #

def test_r9_01_cross_partition_publish_keeps_other_branch(tmp_path, capsys):
    """main/dev 两分支同 locale 各自发布后, main 重 finish(带 --prune)——
    dev 分区仍声称已发布的页面文件与 _module.yaml 必须原样保留
    (曾: prune 扫掉 dev 的 .md、孤儿清扫 unlink dev 的 _module.yaml,
    行与文件树静默分叉)。"""
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    _write_all_jobs(repo, root)
    assert _cli(["finish", "--repo", repo.path, "--root", root,
                 "--yes"]) == config.EXIT_OK
    b1 = subprocess.run(
        ["git", "-C", repo.path, "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True, text=True).stdout.strip()
    # dev 分支再发布一轮(同 locale → 同一棵发布树, 不同分区)
    subprocess.run(["git", "-C", repo.path, "checkout", "-q", "-b", "dev"],
                   check=True)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    _write_all_jobs(repo, root)
    assert _cli(["finish", "--repo", repo.path, "--root", root,
                 "--yes"]) == config.EXIT_OK
    ctx = _ctx(repo, root)
    dev_part = ctx.db.partition("dev", "zh", create=False)
    assert dev_part is not None, "dev 分支应有自己的分区"
    dev_pages = [p["path"] for p in ctx.db.published_pages(dev_part["id"])
                 if p["path"]]
    assert dev_pages, "fixture 应产出 dev 发布页"
    dev_mods = ctx.db.modules(dev_part["id"])
    # 回到原分支重发布, 开 --prune(破坏面最大的路径)
    subprocess.run(["git", "-C", repo.path, "checkout", "-q", b1], check=True)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    _skip_pending(repo, root)
    capsys.readouterr()
    assert _cli(["finish", "--prune", "--repo", repo.path, "--root", root,
                 "--yes"]) == config.EXIT_OK
    missing = [p for p in dev_pages
               if not os.path.isfile(os.path.join(root, p))]
    assert not missing, f"dev 分区的页面文件被另一分支的 finish 删除: {missing}"
    # 模块注册表元数据同样不得删
    from pwiki_lib.planner import module_dir_name
    kd = os.path.join(root, "knowledge", "zh")
    by_id = {m.get("module_id"): m for m in dev_mods}
    gone = [module_dir_name(m, by_id) for m in dev_mods
            if not os.path.isfile(os.path.join(
                kd, module_dir_name(m, by_id), "_module.yaml"))]
    assert not gone, f"dev 分区的 _module.yaml 被另一分支的 finish 删除: {gone}"


# --------------------------------------------------------------------------- #
# r9 #2 LINING 拒绝循环中途死亡 → finish 入口恢复 DOCUMENT_FAILED
# --------------------------------------------------------------------------- #

def test_r9_02_finish_lining_crash_recovery(tmp_path, capsys):
    """run=LINING + pending>0(上次 finish 在 set_job_state 与
    DOCUMENT_FAILED 落态之间被 kill)曾是死锁态: 再 finish 被 counts 挡,
    submit 撞 busy, fail/skip/cancel 全被 LINING 守卫拒。finish 入口现在
    补齐被中断事务的意图并给出可行动诊断。"""
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    _write_all_jobs(repo, root)
    ctx = _ctx(repo, root)
    run = ctx.db.active_run(ctx.partition()["id"])
    assert run is not None and run["state"] == "DOCUMENT_GENERATING"
    job = next(j for j in ctx.db.jobs(run["id"]) if j["state"] == "completed")
    # 模拟崩溃残局: 拒绝循环把一个 job 置回 pending 后进程死亡
    ctx.db.conn.execute("UPDATE run SET state='LINING' WHERE id=?",
                        (run["id"],))
    ctx.db.conn.execute(
        "UPDATE page_job SET state='pending', claim_token='' "
        "WHERE run_id=? AND page_id=?", (run["id"], job["page_id"]))
    capsys.readouterr()
    with pytest.raises(SystemExit) as ei:
        _cli(["finish", "--repo", repo.path, "--root", root, "--yes"])
    assert ei.value.code == config.EXIT_GATE
    err = capsys.readouterr().err
    assert "恢复" in err and "DOCUMENT_FAILED" in err, err
    run2 = ctx.db.active_run(ctx.partition()["id"])
    assert run2["state"] == "DOCUMENT_FAILED", "崩溃残局应恢复为可续态"
    # 解锁证明: 被拒项可重新认领(DOCUMENT_FAILED ∈ 可派发态)
    capsys.readouterr()
    assert _cli(["next", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    # 再 finish: 正常 counts 守卫(EXIT_PRECOND), 不再是死锁态
    capsys.readouterr()
    with pytest.raises(SystemExit) as ei2:
        _cli(["finish", "--repo", repo.path, "--root", root, "--yes"])
    assert ei2.value.code == config.EXIT_PRECOND


# --------------------------------------------------------------------------- #
# r9 #3 r8 #49 回归: 文本缓存超帽后 read/read_lower 必须仍返回文本
# --------------------------------------------------------------------------- #

def test_r9_03_corpus_over_budget_returns_text(tmp_path):
    """超 64MB 帽后未缓存路径的 read() 曾 KeyError 打死整个 plan
    (r8 #49 收编 _maybe_cache 时丢返回值引入的回归)。"""
    from pwiki_lib.corpus import Corpus
    d = tmp_path / "repo"
    d.mkdir()
    (d / "a.txt").write_text("A" * 100, encoding="utf-8")
    (d / "b.txt").write_text("B" * 100, encoding="utf-8")
    files = [{"path": "a.txt", "lang": "text", "bytes": 100, "lines": 1},
             {"path": "b.txt", "lang": "text", "bytes": 100, "lines": 1}]
    c = Corpus(str(d), files, {}, set())
    c._text_budget = 150          # a(100) 落缓存后, b 超帽
    assert c.read("a.txt") == "A" * 100
    assert "a.txt" in c._text
    assert c.read("b.txt") == "B" * 100, "超帽路径必须返回刚读的文本"
    assert "b.txt" not in c._text, "超帽不常驻(r7 #51 语义不变)"
    # read_lower 同判: _text_lower 首条落缓存后, 次条超帽也必须返回文本
    assert c.read_lower("a.txt") == "a" * 100
    assert c.read_lower("b.txt") == "b" * 100
    assert "b.txt" not in c._text_lower


# --------------------------------------------------------------------------- #
# r9 #5 无 token 终写不得静默覆盖已完成稿 / force 替换先孤儿保存旧稿
# --------------------------------------------------------------------------- #

def test_r9_05_tokenless_resubmit_completed_rejected(tmp_path):
    """刚 completed 的行落入 set_job_state 无状态 WHERE 的 UPDATE ——
    无 token 二次提交(竞态双交)曾双 ok 且无孤儿副本。DB 守卫现在拒收,
    唯显式 allow_completed_overwrite(submit --force)放行。"""
    db, pid = _db(tmp_path)
    rid = _run(db, pid)
    db.queue_jobs(rid, [{"id": "p1", "title": "t", "kind": "page",
                         "ordinal": 1, "source_files": []}])
    assert db.complete_job_guarded(rid, "p1", "first-draft",
                                   claim_token="") == "ok"
    assert db.complete_job_guarded(rid, "p1", "second-draft",
                                   claim_token="") == "token_lost", \
        "无 token 不得静默覆盖刚完成的稿"
    assert db.job(rid, "p1")["content"] == "first-draft"
    assert db.complete_job_guarded(
        rid, "p1", "second-draft", claim_token="",
        allow_completed_overwrite=True) == "ok"
    assert db.job(rid, "p1")["content"] == "second-draft"
    # failed 行无稿可丢, 修稿重交的常规流不受影响
    db.conn.execute("UPDATE page_job SET state='failed', content='' "
                    "WHERE run_id=? AND page_id='p1'", (rid,))
    assert db.complete_job_guarded(rid, "p1", "retry-draft",
                                   claim_token="") == "ok"


def test_r9_05_force_submit_orphans_replaced_draft(tmp_path, capsys):
    """submit --force 替换已完成稿: 旧稿(未发布时只有 page_job 一份)
    必须先孤儿保存再覆盖; 非 force 的重交走守卫(新稿孤儿, 行不动)。"""
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    _write_all_jobs(repo, root)
    ctx = _ctx(repo, root)
    run = ctx.db.active_run(ctx.partition()["id"])
    job = next(j for j in ctx.db.jobs(run["id"])
               if j["kind"] == "page" and j["state"] == "completed"
               and (j["content"] or "").strip())
    old = job["content"]
    f1 = os.path.join(root, "work", "force-new.md")
    os.makedirs(os.path.dirname(f1), exist_ok=True)
    with open(f1, "w", encoding="utf-8") as fh:
        fh.write(f"# {job['title']}\n\nforce 替换稿。\n")
    capsys.readouterr()
    assert _cli(["submit", job["page_id"], "--file", f1, "--force",
                 "--repo", repo.path, "--root", root]) == config.EXIT_OK
    row = ctx.db.job(run["id"], job["page_id"])
    assert "force 替换稿" in row["content"]
    od = os.path.join(root, "work", config.ORPHAN_SUBMIT_DIR)
    saved = os.listdir(od)
    assert saved, "旧稿必须孤儿保存"
    assert any(old[:60] in open(os.path.join(od, fn),
                                encoding="utf-8").read() for fn in saved), \
        "孤儿文件里应是被替换的旧稿"
    # 非 force 重交: 行不动, 新稿孤儿
    f2 = os.path.join(root, "work", "plain-new.md")
    with open(f2, "w", encoding="utf-8") as fh:
        fh.write(f"# {job['title']}\n\n又一稿。\n")
    capsys.readouterr()
    with pytest.raises(SystemExit) as ei:
        _cli(["submit", job["page_id"], "--file", f2,
              "--repo", repo.path, "--root", root])
    assert ei.value.code == config.EXIT_PRECOND
    assert ctx.db.job(run["id"], job["page_id"])["content"] == row["content"]


# --------------------------------------------------------------------------- #
# r9 #9 next 认领空集后的复核漏 LINING → 曾谎报 complete+exit 0
# --------------------------------------------------------------------------- #

def test_r9_09_next_fallthrough_reports_lining(tmp_path, capsys, monkeypatch):
    """入场读过 DOCUMENT_GENERATING 后 finish 置 LINING 并把被拒 job
    翻回 pending: claim 返回 [], 复核只挡"非活动态/PAUSED"(LINING ∈
    ACTIVE)曾落进"全部终态"分支 → 编排方照提示起第二个 finish。"""
    from pwiki_lib.db import WikiDB
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    _write_all_jobs(repo, root)

    def _racing_claim(self, run_id, count=1, lease_minutes=5, **_kw):
        # 模拟精确交错: finish 在 claim 的事务复查前置 LINING 并翻回
        # pending job → claim 拒领返回 []
        self.conn.execute("UPDATE run SET state='LINING' WHERE id=?",
                          (run_id,))
        self.conn.execute(
            "UPDATE page_job SET state='pending', claim_token='' "
            "WHERE run_id=? AND state='completed'", (run_id,))
        return []

    monkeypatch.setattr(WikiDB, "claim_jobs", _racing_claim)
    capsys.readouterr()
    rc = _cli(["next", "--repo", repo.path, "--root", root, "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == config.EXIT_PRECOND
    assert payload.get("status") == "lining", payload


# --------------------------------------------------------------------------- #
# r9 #7 export db_to_file 缺活动 run 守卫(与 file_to_db 的 c028 对齐)
# --------------------------------------------------------------------------- #

def test_r9_07_export_db_to_file_active_run_guard(tmp_path, capsys):
    """db_to_file 也是树变异命令: 与 finish 的发布写同一批目标, 交错时
    旧合成盖掉新发布文件再被 file_to_db 吸回 DB(静默还原)。"""
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    capsys.readouterr()
    with pytest.raises(SystemExit) as ei:
        _cli(["export", "--direction", "db_to_file",
              "--repo", repo.path, "--root", root])
    assert ei.value.code == config.EXIT_PRECOND
    assert "活动 run" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# r9 #8 queue_jobs 的 KeyboardInterrupt 不带敞口事务逃逸
# --------------------------------------------------------------------------- #

def test_r9_08_queue_jobs_ki_rolls_back(tmp_path, monkeypatch):
    """KI 只捕 Exception 时逃逸的 BEGIN IMMEDIATE 让调用方的 cancel_run
    加入同一 doomed 事务, 进程退出时连 CANCELLED 一起回滚(僵尸 run)。"""
    from pwiki_lib.db import WikiDB
    db, pid = _db(tmp_path)
    rid = _run(db, pid)

    def _boom(self, *a, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(WikiDB, "_insert_job", _boom)
    with pytest.raises(KeyboardInterrupt):
        db.queue_jobs(rid, [{"id": "p1", "title": "t", "kind": "page",
                             "ordinal": 1, "source_files": []}])
    assert not db.conn.in_transaction, "KI 后事务必须已回滚"
    assert db.conn.execute(
        "SELECT COUNT(*) AS n FROM page_job WHERE run_id=?",
        (rid,)).fetchone()["n"] == 0


# --------------------------------------------------------------------------- #
# r9 #10 update 排队中断不留 0-job 僵尸 run(begin/regenerate 同款)
# --------------------------------------------------------------------------- #

def test_r9_10_update_queue_interrupt_cancels(tmp_path, capsys, monkeypatch):
    """cmd_update 曾是唯一缺中断包装的排队点: Ctrl-C 滞留活动的
    0-job DIRECTORY_GENERATING run, next 永报"正在建立/排队"。"""
    from pwiki_lib.db import WikiDB
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    # 制造一个 stale 项: 改动被跟踪源文件内容并提交
    repo.write("services/user/m0.py", "# 模块 0 改\n" + "Y = 2\n" * 24)
    repo.commit("touch m0")
    capsys.readouterr()
    assert _cli(["update", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK

    def _boom(self, *a, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(WikiDB, "_insert_job", _boom)
    # 收尾第一轮 update 的 run, 再制造新的 stale 触发排队 —— 中断必须取消
    _skip_pending(repo, root)
    assert _cli(["finish", "--repo", repo.path, "--root", root,
                 "--yes"]) == config.EXIT_OK
    repo.write("services/user/m1.py", "# 模块 1 改\n" + "Z = 3\n" * 24)
    repo.commit("touch m1")
    capsys.readouterr()
    with pytest.raises(KeyboardInterrupt):
        _cli(["update", "--repo", repo.path, "--root", root])
    ctx2 = _ctx(repo, root)
    run = ctx2.db.active_run(ctx2.partition()["id"])
    assert run is None, "中断后不得残留活动 run"
    last = ctx2.db.last_run(ctx2.partition()["id"])
    assert last["state"] == "CANCELLED", last["state"]


# --------------------------------------------------------------------------- #
# r9 #11 和解建 run 的 create→queue 窗口中断不留 0-job 僵尸
# --------------------------------------------------------------------------- #

def test_r9_11_reconcile_queue_interrupt_cancels(tmp_path, monkeypatch):
    from pwiki_lib import reconcile
    from pwiki_lib.db import WikiDB
    from pwiki_lib.planner import load_plan, plan_cards
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    cards = plan_cards(load_plan(ctx))
    assert cards, "fixture 计划应带卡片"

    def _boom(self, *a, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(WikiDB, "queue_jobs", _boom)
    with pytest.raises(KeyboardInterrupt):
        reconcile._apply_card_conflict(
            ctx, {"card": str(cards[0].get("title") or cards[0].get("id"))},
            dry_run=False)
    ctx2 = _ctx(repo, root)
    assert ctx2.db.active_run(ctx2.partition()["id"]) is None, \
        "中断后不得残留活动 run"
    last = ctx2.db.last_run(ctx2.partition()["id"])
    assert last is not None and last["state"] == "CANCELLED", \
        "被中断的和解 run 应已取消"


# --------------------------------------------------------------------------- #
# r9 #12 租约同意检查进取消事务(不再被间隙新认领绕过)
# --------------------------------------------------------------------------- #

def test_r9_12_cancel_consented_lease_guard(tmp_path):
    """活租约在 → 拒取消(行/租约原封不动); 租约过期后 → 正常取消;
    LINING 态 → state 拒绝(不把发布中的 run 拖去 CANCELLED)。"""
    db, pid = _db(tmp_path)
    rid = _run(db, pid)
    db.queue_jobs(rid, [{"id": "p1", "title": "t", "kind": "page",
                         "ordinal": 1, "source_files": []}])
    claimed = db.claim_jobs(rid, count=1)
    assert claimed and claimed[0]["claim_token"]
    verdict, detail = db.cancel_run_consented(rid)
    assert verdict == "leased", verdict
    assert [j["page_id"] for j in detail] == ["p1"]
    row = db.conn.execute("SELECT state FROM run WHERE id=?",
                          (rid,)).fetchone()
    assert row["state"] == "DOCUMENT_GENERATING", "有租约时不得取消"
    job = db.job(rid, "p1")
    assert job["state"] == "processing" and job["claim_token"], \
        "在制 writer 的租约必须原封不动"
    # 租约过期 → 同意路径放行
    db.conn.execute(
        "UPDATE page_job SET lease_expires_at='2000-01-01T00:00:00Z' "
        "WHERE run_id=?", (rid,))
    verdict2, released = db.cancel_run_consented(rid, "test cancel")
    assert verdict2 == "ok" and released == 1, (verdict2, released)
    assert db.conn.execute("SELECT state FROM run WHERE id=?",
                           (rid,)).fetchone()["state"] == "CANCELLED"
    # LINING → state 拒绝
    rid2 = _run(db, pid)
    db.update_run(rid2, state="LINING")
    verdict3, _ = db.cancel_run_consented(rid2)
    assert verdict3 == "state", verdict3


def test_r9_12_cancel_cli_consents_leases(tmp_path, capsys):
    """cancel CLI 对活租约拒绝(EXIT_PRECOND), --force 强撤。"""
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    ctx = _ctx(repo, root)
    run = ctx.db.active_run(ctx.partition()["id"])
    claimed = ctx.db.claim_jobs(run["id"], count=1)
    assert claimed
    capsys.readouterr()
    with pytest.raises(SystemExit) as ei:
        _cli(["cancel", "--repo", repo.path, "--root", root])
    assert ei.value.code == config.EXIT_PRECOND
    assert "租约" in capsys.readouterr().err
    job = ctx.db.job(run["id"], claimed[0]["page_id"])
    assert job["state"] == "processing", "非 force 取消不得释放租约"
    capsys.readouterr()
    assert _cli(["cancel", "--force", "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    assert ctx.db.active_run(ctx.partition()["id"]) is None


# --------------------------------------------------------------------------- #
# r9 #4 行内 ``` 不再开出幻影栅栏
# --------------------------------------------------------------------------- #

def test_r9_04_inline_backticks_not_fence():
    """正文行内"用 ``` 包裹代码"的字样曾开出幻影栅栏吞掉页面余下正文:
    引用/标题/链接门禁全按"正文为空"运转, publish 把注入层落库。"""
    from pwiki_lib import gates
    content = ("# 标题\n\n## 概述\n\n用 ``` 包裹代码的说明。\n\n"
               "**章节来源**\n- [README.md:1](file://README.md#L1)\n\n"
               "## 架构\n\n正文。\n")
    assert gates._fence_spans(content) == [], "行内 run 不是栅栏"
    stripped = gates.strip_code_fences(content)
    assert "## 架构" in stripped and "README.md" in stripped
    assert len(list(gates.iter_h2(content))) == 2
    # 真栅栏仍正常配对: 行内字样后的真栅栏不被幻影吞
    content2 = ("# t\n\n正文有 ``` 字样。\n\n```python\nx = 1\n```\n\n"
                "## 尾节\n\n正文。\n")
    spans = gates._fence_spans(content2)
    assert len(spans) == 1, spans
    assert "``` 字样" in gates.strip_code_fences(content2)
    assert len(list(gates.iter_h2(content2))) == 1


def test_r9_04_inline_fence_gate_sees_citations(tmp_path):
    """门禁层: 幻影栅栏曾让死引用/缺节检查全消失(citation/none +
    schema/h1 'got 0/2')。修复后同一页面照常被检查。"""
    from pwiki_lib import gates
    from test_gates import _item
    repo = os.path.join(str(tmp_path), "r")
    os.makedirs(repo)
    content = ("# 测试页\n\n## 概述\n\n用 ``` 包裹代码。\n\n"
               "**章节来源**\n- [nope/missing.py:1](file://nope/missing.py#L1)"
               "\n\n## 架构\n\nx\n")
    errs, _w = gates.gate_item(content, _item(), repo, "concise",
                               phase="submit")
    assert any("citation" in e or "nope/missing.py" in e for e in errs), errs


# --------------------------------------------------------------------------- #
# r9 #6 mermaid 门禁栅栏感知: 外层栅栏内的语法示例不是图
# --------------------------------------------------------------------------- #

def test_r9_06_mermaid_example_in_outer_fence():
    """4 反引号外栏内记录 ```mermaid 语法的示例(r8 #29 自己的激励案例)
    曾被数进频带、被 lint 成硬错误。"""
    from pwiki_lib import gates
    content = ("# 标题\n\n## 概述\n\n示例:\n\n"
               "````markdown\n```mermaid\ngraph TB\n```\n````\n\n"
               "## 架构\n\n正文真图:\n\n```mermaid\ngraph TB\n"
               "A --> B\n```\n")
    assert gates.lint_mermaid(content) == []
    from pwiki_lib.gates import fence_blocks
    mermaid = [info for info, _b in fence_blocks(content)
               if info.strip().lower() == "mermaid"]
    # 外层栏的 info 是 markdown; 内层 ```mermaid 是栏内字面量; 只有真图数
    assert len(mermaid) == 1, mermaid
    # 行内字样同样不算图
    assert gates.lint_mermaid("正文提到 ```mermaid 语法。\n") == []


# --------------------------------------------------------------------------- #
# r9 #21 4 反引号整页包装被外层栅栏门拦下
# --------------------------------------------------------------------------- #

def test_r9_21_four_backtick_wrapper_rejected(tmp_path):
    """整页包在 4 反引号栅栏里: 旧门只认 3 反引号 ```markdown 开头, 通过
    后 strip_code_fences 把正文清空, 下游门禁空转。"""
    from pwiki_lib import gates
    from test_gates import _item, _repo
    inner = "# 测试页\n\n## 概述\n\n正文。\n"
    content = "````markdown\n" + inner + "````\n"
    errs, _w = gates.gate_item(content, _item(), _repo(tmp_path), "concise",
                               phase="submit")
    assert any(e.startswith("schema/fence") for e in errs), errs


# --------------------------------------------------------------------------- #
# r9 #13 条目形状门收敛到 load_plan —— 全部入口同拦
# --------------------------------------------------------------------------- #

def test_r9_13_shape_gate_covers_all_entries(tmp_path, capsys):
    """标量 pages/cards 条目曾在 validate --content / qoder-plan / reconcile
    等入口裸 AttributeError; 现在加载点统一拦下(EXIT_GATE)。"""
    from pwiki_lib import planner, qoderplan
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    plan = planner.load_plan(ctx)
    plan["pages"].append("快速开始")
    planner.save_plan(ctx, plan)
    # 加载点
    with pytest.raises(SystemExit) as ei:
        planner.load_plan(ctx)
    assert ei.value.code == config.EXIT_GATE
    # qoder-plan emit 入口(此前未设防之一)
    out = os.path.join(root, "work", "qoder.json")
    with pytest.raises(SystemExit) as ei2:
        qoderplan._emit(ctx, out)
    assert ei2.value.code == config.EXIT_GATE


# --------------------------------------------------------------------------- #
# r9 #14/#15 读稿与读计划的 OSError/坏解码 → 契约 die
# --------------------------------------------------------------------------- #

@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受 chmod 000 影响")
def test_r9_14_read_submission_unreadable(tmp_path):
    """chmod 000 的草稿文件: PermissionError 曾裸 traceback 穿透
    cmd_submit/cmd_write, 无契约码无孤儿保存。"""
    from pwiki_lib.util import read_submission
    f = tmp_path / "draft.md"
    f.write_text("# x\n", encoding="utf-8")
    f.chmod(0)
    with pytest.raises(SystemExit) as ei:
        read_submission(str(f))
    assert ei.value.code == config.EXIT_GATE


def test_r9_15_load_plan_gbk_clean_die(tmp_path):
    """GBK 保存的 wiki_plan.yaml: 裸 UnicodeDecodeError 曾穿透所有
    plan 加载命令; 现走 read_published_utf8 的契约 die。"""
    from pwiki_lib import planner
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    with open(ctx.plan_path, "wb") as fh:
        fh.write("title: 标题\n".encode("gbk"))
    with pytest.raises(SystemExit) as ei:
        planner.load_plan(ctx)
    assert ei.value.code == config.EXIT_GATE


# --------------------------------------------------------------------------- #
# r9 #16 _orphan_die 对含花括号的页面 id 不再 KeyError
# --------------------------------------------------------------------------- #

def test_r9_16_orphan_die_braces_in_page_id(tmp_path):
    """id 'api{v2}' 合法(ID_RE_UNSAFE 不禁花括号), .format 曾抛
    KeyError 用裸 traceback 顶替契约 die。"""
    from pwiki_lib import engine
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    with pytest.raises(SystemExit) as ei:
        engine._orphan_die(
            ctx, "manual", "api{v2}", "# 稿\n",
            f"job api{{v2}} 未知 — 稿件已保存 {{saved}}", "测试")
    assert ei.value.code == config.EXIT_PRECOND


# --------------------------------------------------------------------------- #
# r9 #17 qoder-plan --lint 对不可读文件的契约返回
# --------------------------------------------------------------------------- #

@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受 chmod 000 影响")
def test_r9_17_qoderplan_lint_unreadable(tmp_path):
    """chmod 000 的 wiki_plan.yaml: _lint 曾在 open 处裸 PermissionError
    traceback(c086 只修了缺文件分支)。"""
    from pwiki_lib import qoderplan
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    os.chmod(ctx.plan_path, 0)
    assert qoderplan._lint(ctx, ctx.plan_path) == config.EXIT_GATE


# --------------------------------------------------------------------------- #
# r9 #18 深嵌套计划 → RecursionError 转 ValueError 契约
# --------------------------------------------------------------------------- #

def test_r9_18_yamlite_deep_nesting_value_error():
    """千级嵌套的手编 wiki_plan.yaml 曾以裸 RecursionError 穿透所有
    只捕 ValueError 的调用方。"""
    from pwiki_lib.yamlite import yaml_load
    text = "a:\n" + "".join(f"{'  ' * i}k{i}:\n" for i in range(1, 1500))
    with pytest.raises(ValueError):
        yaml_load(text)


# --------------------------------------------------------------------------- #
# r9 #19 抢救的 layers 会话缺键 → 干净 EXIT_GATE 而非 KeyError
# --------------------------------------------------------------------------- #

def test_r9_19_layers_salvage_missing_keys(tmp_path):
    """手工挽救的 plan-layers.json 条目缺 depth/modules 键: 曾让
    materialize_layers/layer_payload 裸 KeyError exit 1。"""
    from pwiki_lib import layers
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    p = os.path.join(root, "work", "plan-layers.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    import json as _json
    with open(p, "w", encoding="utf-8") as fh:
        _json.dump({"articles": [{"slug": "a", "title": "A"}]}, fh)
    with pytest.raises(SystemExit) as ei:
        layers._load_layers(ctx)
    assert ei.value.code == config.EXIT_GATE
    # 完整键形照常通过
    with open(p, "w", encoding="utf-8") as fh:
        _json.dump({"articles": [{"slug": "a", "title": "A", "type": "domain",
                                  "depth": 0, "modules": ["/"]}]}, fh)
    state = layers._load_layers(ctx)
    assert state["articles"][0]["slug"] == "a"


# --------------------------------------------------------------------------- #
# r9 #20 status 只读不物化工作区
# --------------------------------------------------------------------------- #

def test_r9_20_status_does_not_materialize(tmp_path):
    """未初始化仓库上 `pwiki status` 曾创建 wiki.db + 全套 schema
    (违反 P44 只读契约); 只读挂载上则裸 PermissionError。"""
    fresh = tmp_path / "fresh-root"
    fresh.mkdir()
    repo = tmp_path / "repo"          # 存在但未 init 的仓库目录
    repo.mkdir()
    with pytest.raises(SystemExit) as ei:
        _cli(["status", "--repo", str(repo), "--root", str(fresh)])
    assert ei.value.code == config.EXIT_PRECOND
    assert not os.path.isfile(os.path.join(str(fresh), "wiki.db")), \
        "status 不得物化工作区"


# ============================================================================ #
# B 组: 规划/发布静默错误(22-46)
# ============================================================================ #

# ---- yamlite 手编面(#24/25/26/27) ---------------------------------------- #

def test_r9_24_yamlite_flow_mapping_rejected():
    """流映射值曾静默落成字面串, plan_limits 的 isinstance 守卫把用户
    覆盖整体吞掉回退默认。现在显式报错指路块形。"""
    from pwiki_lib.yamlite import yaml_load
    with pytest.raises(ValueError):
        yaml_load("limits: {max_depth: 6, max_sub_per_parent: 12}\n")
    # 引号包裹的普通字符串不受影响(发射侧往返)
    v = yaml_load('prompt: "用 {x} 模板"\n')
    assert v["prompt"] == "用 {x} 模板"


def test_r9_25_yamlite_half_open_quote_rejected():
    """映射值半开引号曾把引号粘进值里(''快速开始''); 序列路径(r8 #1)
    已报错, 标量路径对齐。"""
    from pwiki_lib.yamlite import yaml_load
    with pytest.raises(ValueError):
        yaml_load("title: '快速开始\n")
    with pytest.raises(ValueError):
        yaml_load('title: "半开\n')
    assert yaml_load("title: 快速开始\n")["title"] == "快速开始"


def test_r9_26_yamlite_bom_stripped():
    """BOM 发射编辑器存盘后曾活着进第一个键, 门禁错误远离真因。"""
    from pwiki_lib.yamlite import yaml_load
    v = yaml_load("﻿schema_version: 3\n")
    assert v == {"schema_version": 3}, v


def test_r9_27_yamlite_flow_list_escaped_quote():
    """双引号串里的 \" 转义 —— 转义引号内的逗号曾错拆元素。"""
    from pwiki_lib.yamlite import yaml_load
    v = yaml_load('source_files: ["a\\", b"]\n')
    assert v["source_files"] == ['a", b'], v


# ---- scan(#22/23/40) ------------------------------------------------------ #

def test_r9_22_pyproject_multi_item_lines(tmp_path):
    """多项行('"foo", "bar",' 与末项带 ] 的 '"foo", "bar"]')曾被整行
    丢弃、数组永不收口吞掉后续段; m3 收的末项不剥版本说明符。"""
    from pwiki_lib.scan import parse_pyproject
    f1 = tmp_path / "p1.toml"
    f1.write_text('[project]\nname = "x"\ndependencies = [\n  "foo", "bar",\n]\n'
                  '[tool.poetry.dependencies]\nclick = "*"\n', encoding="utf-8")
    out = parse_pyproject(str(f1))
    assert sorted(out["dependencies"]) == ["bar", "click", "foo"], out
    f2 = tmp_path / "p2.toml"
    f2.write_text('[project]\ndependencies = [\n  "requests>=2.28",\n'
                  '  "sqlalchemy>=2.0"]\n', encoding="utf-8")
    out2 = parse_pyproject(str(f2))
    assert out2["dependencies"] == ["requests", "sqlalchemy"], out2


def test_r9_40_score_entry_segment_words():
    """降级词按路径段匹配 —— latest/special 目录不再被裸子串扣分,
    tests/ 目录照扣。"""
    from pwiki_lib.scan import score_entry
    assert score_entry("latest/server.ts") == score_entry("somewhere/server.ts")
    assert score_entry("special/app.py") == score_entry("somewhere/app.py")
    assert score_entry("tests/server.ts") < score_entry("latest/server.ts")


# ---- themes(#31/33/37) ----------------------------------------------------- #

def test_r9_31_p_sec_no_author_false_positive():
    """裸 'auth' 子串曾把 author/AUTHORS 文件当安全证据。"""
    from pwiki_lib import themes
    from pwiki_lib.corpus import match_any
    assert not match_any("src/models/author.ts", themes.P_SEC)
    assert not match_any("AUTHORS.md", themes.P_SEC)
    assert match_any("src/auth.ts", themes.P_SEC)
    assert match_any("src/auth/jwt.py", themes.P_SEC)
    assert match_any("src/auth-service.ts", themes.P_SEC)


def test_r9_33_desktop_window_ui_covered(tmp_path):
    """3≤desktop_ev<实例化门槛(standard 4)的窗口: 桌面包打包后被拒,
    前端包与 feature 兜底此前也都跳过 —— UI 页面零覆盖; 现在前端包接住。"""
    from gitrepo import GitRepo
    repo = GitRepo(tmp_path / "repo")
    for i, n in enumerate(("main.rs", "lib.rs", "build.rs")):
        repo.write(f"src-tauri/{n}", f"// tauri {i}\n" + "fn f() {}\n" * 20)
    for n in ("App.tsx", "main.tsx", "pages/Home.tsx", "pages/About.tsx",
              "components/X.tsx"):
        repo.write(f"src/{n}", "export const x = 1;\n" * 16)
    repo.write("README.md", "# 桌面应用\n\nTauri + React。\n")
    repo.commit("init")
    root = str(tmp_path / "wiki")
    assert _cli(["init", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    for argv in (["scan", "--repo", repo.path, "--root", root],
                 ["modules", "--repo", repo.path, "--root", root],
                 ["plan", "--seed", "--repo", repo.path, "--root", root],
                 ["plan", "--themes", "--repo", repo.path, "--root", root],
                 ["digest", "--repo", repo.path, "--root", root]):
        assert _cli(argv) == config.EXIT_OK, argv
    from pwiki_lib import planner
    ctx = _ctx(repo, root)
    plan = planner.load_plan(ctx)
    ids = [str(p.get("id")) for p in planner.plan_pages(plan)]
    assert any(i.startswith("pack-frontend") or i.startswith("pack-desktop")
               or i.startswith("feature") for i in ids), \
        f"UI 证据(5 tsx + 3 src-tauri)零覆盖: {ids}"


def test_r9_37_render_plan_md_style_null(tmp_path):
    """显式 `style:` 空值曾渲染 'style: `None`'。"""
    from pwiki_lib import themes
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    md = themes.render_plan_md(ctx, {"style": None, "pages": [], "cards": [],
                                     "modules": []})
    assert "`None`" not in md, md


# ---- planner(#28/29/30/44) ------------------------------------------------- #

def test_r9_28_card_source_files_scalar_clean_error(tmp_path):
    """卡的标量 source_files 曾逐字符过路径检查, 出垃圾错误流。"""
    from pwiki_lib import planner
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    plan = planner.load_plan(ctx)
    card = planner.plan_cards(plan)[0]
    card["source_files"] = "src/main.py"
    errors, _w = planner.validate_plan(ctx, plan, strict=True)
    hits = [e for e in errors if "source_files 必须是列表" in e]
    assert len(hits) == 1, errors
    assert not any("路径不存在: s" in e or "路径不存在: r" in e for e in errors), \
        "标量不得逐字符遍历"


def test_r9_29_module_id_space_sheet_dir(tmp_path):
    """模块 id 带不可见尾空格: validate 的 strip 比较放行, 页面查找曾
    落空把 sheet 静默发布进回退 module/ 目录。"""
    from pwiki_lib import planner
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    plan = planner.load_plan(ctx)
    mods = planner.plan_modules(plan)
    mods[0]["id"] = str(mods[0]["id"]) + " "
    sheet = next((p for p in planner.plan_pages(plan)
                  if p.get("kind") == "module_sheet"
                  and str(p.get("module")).strip() == str(mods[0]["id"]).strip()
                  and p.get("module")), None)
    if sheet is None:
        pytest.skip("fixture 计划无 module_sheet 引用")
    by_id = planner.modules_by_id(plan)
    path = planner.page_path_for(planner.plan_pages(plan), sheet, "zh", by_id)
    assert "/module/" not in path, f"sheet 落进回退目录: {path}"


def test_r9_30_plan_limits_bool_rejected():
    """'max_depth: yes'(YAML 1.1 → True)曾 int(True)=1 静默接受。"""
    from pwiki_lib.planner import plan_limits
    limits = plan_limits({"limits": {"max_depth": True}}, "standard")
    assert limits["max_depth"] == 4, limits


def test_r9_44_case_only_path_collision():
    """仅大小写不同的兄弟标题(不敏感文件系统同一物理文件)三道门全漏。"""
    from pwiki_lib import planner
    plan = {"schema_version": 3,
            "modules": [{"id": "root", "title": "根", "path": "/"}],
            "pages": [
                {"id": "p1", "title": "API", "kind": "page", "parent": ""},
                {"id": "p2", "title": "api", "kind": "page", "parent": ""}],
            "cards": []}
    with pytest.raises(SystemExit) as ei:
        planner.assign_paths(plan, "zh")   # 内部即含碰撞门(含大小写维度)
    assert ei.value.code == config.EXIT_GATE


# ---- corpus(#38/39) -------------------------------------------------------- #

def test_r9_38_connect_pattern_narrowed():
    """'connect-' 未锚定曾把手写 connect-transport.ts 当生成物排除。"""
    from pwiki_lib.corpus import is_generated
    assert not is_generated("lib/connect-transport.ts")
    assert not is_generated("ssh/connect-session.py")
    assert is_generated("gen/eliza_connect.ts")


def test_r9_39_test_patterns_no_latest_false_positive():
    """'Test.java' 子串在全小写匹配面上无法区分大小写约定, 只剩误伤
    (Latest.java/Fastest.kt); 已移除, 目录形照常。"""
    from pwiki_lib.corpus import match_any, TEST_PATTERNS
    assert not match_any("src/Latest.java", TEST_PATTERNS)
    assert not match_any("src/Fastest.kt", TEST_PATTERNS)
    assert match_any("src/user.test.ts", TEST_PATTERNS)
    assert match_any("src/tests/x.py", TEST_PATTERNS)


# ---- gates/publish/engine/config(#41/42/43/45/46) --------------------------- #

def test_r9_41_tab_separated_headings_counted(tmp_path):
    """计数正则只认字面空格, 制表符标题对计数门隐形 → 合规页假硬错。"""
    from pwiki_lib import gates
    from test_gates import _item, _repo
    sec_src = "\n**章节来源**\n- [src/a.py:1-3](file://src/a.py#L1-L3)\n"
    content = ("# 测试页\n\n## 概述\n\nx\n" + sec_src
               + "\n##\t架构\n\nx\n" + sec_src + "\n## 能力\n\nx\n" + sec_src
               + "\n## 数据\n\nx\n" + sec_src)
    errs, _w = gates.gate_item(content, _item(article_type="overview"),
                               _repo(tmp_path), "concise", phase="lining")
    assert not any("schema/h1" in e for e in errs), errs
    assert not any("schema/sections" in e for e in errs), errs


def test_r9_42_percent20_links_normalized():
    """%20 形态的内链曾被正常器无视(不识别不重写), validate 却硬错。"""
    from pwiki_lib.publish import normalize_links
    all_paths = {"支付 核心.md", "child/子页.md"}
    out, n = normalize_links("[x](支付%20核心.md)", "child/子页.md", all_paths)
    assert n == 1, out
    assert "支付%20核心.md" not in out or "../" in out
    assert "../支付%20核心.md" in out


def test_r9_43_dirty_signature_in_cache_key(tmp_path):
    """compose-cache 键含脏工作树签名: 干净树恒 "", 未提交改动非空。"""
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)
    assert ctx.dirty_signature() == ""
    repo.write("services/user/m0.py", "# dirty\n" + "Y = 2\n" * 24)  # 未提交
    ctx2 = _ctx(repo, root)
    assert ctx2.dirty_signature() != ""


def test_r9_45_report_non_object_informs(tmp_path, capsys):
    """--report 顶层非对象(JSON 数组)曾静默 None, 审查通道无声消失。"""
    from pwiki_lib import engine
    f = tmp_path / "rep.json"
    f.write_text('["finding1", "finding2"]', encoding="utf-8")
    assert engine._load_report(str(f)) is None
    assert "顶层必须是映射" in capsys.readouterr().err


def test_r9_46_article_type_accessor_single_owner():
    """type/article_type 双拼写: 五处手抄优先级互反, styles 又无回退
    —— config.article_type_of 统一(type 优先)。"""
    from pwiki_lib import config as _cfg
    assert _cfg.article_type_of({"type": "overview",
                                 "article_type": "deep_dive"}) == "overview"
    assert _cfg.article_type_of({"article_type": "domain"}) == "domain"
    from pwiki_lib.styles import cite_band_for, preset
    band = preset("deep")["cites_band"]
    page = {"article_type": "overview", "source_files": ["a", "b", "c", "d"]}
    assert cite_band_for(page, preset("deep")) == band["arch_ai_api"]


# ============================================================================ #
# C/D 组: 契约/文档(47-49) + 高度/简化/效率(50-63)
# ============================================================================ #

def test_r9_47_search_json_purity(tmp_path, capsys):
    """search --json 的 stdout 恒纯 JSON(r7 #29 为 next 建立的契约)——
    两条早退(未发布/纯停用词)曾把中文状态行打到 stdout。"""
    from test_review_fixes8 import _published_fixture
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    capsys.readouterr()
    rc = _cli(["search", "任意词", "--json", "--repo", repo.path,
               "--root", root])
    out = capsys.readouterr().out
    assert rc == config.EXIT_PRECOND
    assert json.loads(out) == {"status": "no_published"}, out
    # 纯停用词查询在已发布 wiki 上才可达(no_published 分支在前)
    repo2, root2 = _published_fixture(tmp_path)
    capsys.readouterr()
    rc2 = _cli(["search", ",,,", "--json", "--repo", repo2.path,
                "--root", root2])
    out2 = capsys.readouterr().out
    assert rc2 == config.EXIT_OK
    assert json.loads(out2)["status"] == "no_tokens", out2


def test_r9_50_derived_state_sets():
    """排队三态/LINING 含入守卫元组从 config 派生(engine 两处手抄退役)。"""
    assert config.QUEUING_RUN_STATES == ("WAITING", "INITIALIZING",
                                         "DIRECTORY_GENERATING")
    assert set(config.QUEUING_RUN_STATES) <= set(config.ACTIVE_RUN_STATES)
    assert config.LINING_ENTRY_STATES == ("DOCUMENT_GENERATING",
                                          "DOCUMENT_FAILED", "LINING",
                                          "PAUSED")
    assert set(config.LINING_ENTRY_STATES) <= set(config.ACTIVE_RUN_STATES)


def test_r9_51_db_owned_schema_helpers(tmp_path):
    """run 状态读取/改名行更新收敛 db 层(裸 SQL 退役)。"""
    db, pid = _db(tmp_path)
    rid = _run(db, pid)
    assert db.run_state(rid) == "DOCUMENT_GENERATING"
    assert db.run_state("no-such-run") is None
    db.queue_jobs(rid, [{"id": "p1", "title": "t", "kind": "page",
                         "ordinal": 1, "source_files": []}])
    db.publish_page(pid, db.job(rid, "p1"), "# t\n", rid)
    db.update_page_title_path(pid, "p1", "新标题", "zh/content/新标题.md")
    row = db.published_page(pid, "p1")
    assert row["title"] == "新标题" and row["path"] == "zh/content/新标题.md"
    db.update_page_title_path(pid, "p1", "只改标题")
    assert db.published_page(pid, "p1")["title"] == "只改标题"


def test_r9_52_is_knowledge_kind():
    """知识层谓词单一入口(engine/snapshot 两处内联退役)。"""
    assert config.is_knowledge_kind("module_sheet")
    assert config.is_knowledge_kind("card")
    assert config.is_knowledge_kind("external_dependency")
    assert not config.is_knowledge_kind("page")
    assert not config.is_knowledge_kind("")


def test_r9_54_55_56_retired_columns(tmp_path):
    """只写不读的死列退役(r4 #68 同族): run.stage/plan_hash、
    partition.baseline_plan_hash、page_job.notes —— 新库无列, 调用方
    契约参数保留。"""
    db, pid = _db(tmp_path)
    rid = _run(db, pid)  # plan_hash 形参仍被接受
    run_cols = {r["name"] for r in db.conn.execute(
        "PRAGMA table_info(run)").fetchall()}
    assert "stage" not in run_cols and "plan_hash" not in run_cols
    part_cols = {r["name"] for r in db.conn.execute(
        "PRAGMA table_info(partition)").fetchall()}
    assert "baseline_plan_hash" not in part_cols
    job_cols = {r["name"] for r in db.conn.execute(
        "PRAGMA table_info(page_job)").fetchall()}
    assert "notes" not in job_cols
    db.queue_jobs(rid, [{"id": "p1", "title": "t", "kind": "page",
                         "ordinal": 1, "source_files": []}], style="deep")
    db.set_job_state(rid, "p1", "skipped", notes="跳过原因")  # 形参保留
    assert db.job(rid, "p1")["state"] == "skipped"


def test_r9_57_version_single_source():
    import pwiki_lib
    assert pwiki_lib.VERSION == config.VERSION


def test_r9_62_by_name_cache_scoped_to_paths():
    """basename 索引单槽缓存按路径集签名失效 —— 换树不得用旧索引。"""
    from pwiki_lib.publish import normalize_links
    a = {"架构/部署.md", "child/子页.md"}
    out1, n1 = normalize_links("[x](部署.md)", "child/子页.md", a)
    assert n1 == 1 and "../架构/部署.md" in out1
    b = {"child/部署.md", "child/子页.md"}   # 同名 basename 在不同子树
    out2, n2 = normalize_links("[x](部署.md)", "child/子页.md", b)
    # 直接命中本树目标, 链接本就正确不改写; 旧索引(架构/部署)不得把它
    # 改写成 ../架构/部署.md
    assert out2 == "[x](部署.md)", out2


def test_r9_61_reconcile_all_batches_refresh(tmp_path, capsys, monkeypatch):
    """--all 的 N 个改名共享一份内存计划, 全树索引只刷一次(此前每项各触发
    全树重写)。r11 #8 起计划本身随各项的事务即时落盘 —— 一次原子的 yaml
    写, 便宜; 拖到批末则批内后续项出错时前面已 applied 的改名停在旧标题,
    期间并发的 begin/update 也读到旧计划。"""
    from pwiki_lib import reconcile
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == \
        config.EXIT_OK
    _write_all_jobs(repo, root)
    assert _cli(["finish", "--repo", repo.path, "--root", root,
                 "--yes"]) == config.EXIT_OK
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    from pwiki_lib.planner import load_plan, plan_pages
    plan = load_plan(ctx)
    pages = [p for p in plan_pages(plan)
             if p.get("kind", "page") == "page" and p.get("id")][:2]
    assert len(pages) == 2
    import json as _json
    for p in pages:
        ctx.db.conn.execute(
            "INSERT INTO reconcile(partition_id,run_id,kind,payload,state,"
            "created_at) VALUES(?,?,?,?, 'pending', datetime('now'))",
            (pid, "manual", "title_mismatch",
             _json.dumps({"page_id": str(p["id"]),
                          "old": p.get("title"),
                          "proposed": str(p["id"]) + "新标题"})))
    calls = {"refresh": 0, "save": 0}
    orig_refresh = reconcile._refresh_indexes
    monkeypatch.setattr(
        reconcile, "_refresh_indexes", lambda ctx: calls.__setitem__(
            "refresh", calls["refresh"] + 1))
    import pwiki_lib.planner as _pl
    orig_save = _pl.save_plan
    monkeypatch.setattr(
        _pl, "save_plan", lambda ctx, plan: calls.__setitem__(
            "save", calls["save"] + 1))
    capsys.readouterr()
    assert _cli(["reconcile", "--all", "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    out = capsys.readouterr().out
    assert out.count("->") >= 2, out
    assert calls["refresh"] == 1, f"全树索引应只刷一次: {calls}"
    assert calls["save"] == 2, f"计划应随每个已应用的事务各落盘一次: {calls}"
