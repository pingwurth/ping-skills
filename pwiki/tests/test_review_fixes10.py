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
