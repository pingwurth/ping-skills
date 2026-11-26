"""第十一轮 max 审查回修回归测试(发现编号对应审查原文)。

未修的取舍(有实测或既定取舍, 记录在 DEVELOPERS.md): #12 cite_lines 行数
缓存仅进程内; #14 publish_run 尾部索引重建; #15 corpus 超帽停止缓存(循环
扫描下 LRU 命中率反而归零); #18 BM25 每查询现算。#17(add_feature_leaf
分桶)与 #20/#22(改名跟进不再重合成)是行为不变的重构, 由 #9/#21 与既有
themes 用例覆盖。
"""
from __future__ import annotations

import json
import os
import sys
import types

import pytest

from conftest import _cli, _ctx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pwiki_lib import config, corpus, publish, themes  # noqa: E402


def _append_link(ctx, page_id, line):
    """给已发布页草稿追加一行, 返回该页路径(盘上文件由调用方自行同步)。"""
    pid = ctx.partition()["id"]
    row = dict(ctx.db.published_page(pid, page_id))
    ctx.db.save_page_content(pid, page_id, row["content"] + "\n" + line + "\n")
    return row["path"]


def _rename_services(ctx, repo, root):
    pid = ctx.partition()["id"]
    rid = ctx.db.reconcile_add(pid, "title_mismatch", {
        "page_id": "services", "old": "后端服务", "proposed": "服务后端"})
    assert _cli(["reconcile", "--apply", str(rid), "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def _no_dead_links(repo, root):
    from pwiki_lib import gates
    from pwiki_lib.planner import load_plan
    ctx = _ctx(repo, root)
    report, code = gates.validate_content(ctx, load_plan(ctx))
    assert code == config.EXIT_OK, report["global"]["errors"]


# --------------------------------------------------------------------------- #
# #1 改名跟进只重写盘上导出文件, 不回写 DB 草稿: 下次 finish 从草稿重合成,
# 死链被原样写回
# --------------------------------------------------------------------------- #

def test_r11_01_relink_rewrites_db_draft_and_survives_next_finish(tmp_path):
    from pwiki_lib.planner import load_plan
    from test_review_fixes11 import _active_increment_run, _sync_page_file
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    _append_link(ctx, "packages", "见 [后端服务](后端服务.md)。")
    _sync_page_file(ctx, "packages")
    _rename_services(ctx, repo, root)
    # DB 草稿本身已改写(不只盘上文件)
    draft = ctx.db.published_page(pid, "packages")["content"]
    assert "[后端服务](服务后端.md)" in draft and "后端服务.md" not in draft
    # 下次 finish 从草稿重合成: 改名改变了路径集签名, compose-cache 全 miss
    publish.publish_run(ctx, _active_increment_run(ctx), load_plan(ctx),
                        "concise", yes=True, jobs=[])
    text = _read(root, "zh", "content", "共享包集合.md")
    assert "[后端服务](服务后端.md)" in text and "后端服务.md" not in text
    _no_dead_links(repo, root)


# --------------------------------------------------------------------------- #
# #2 改名跟进只认 cand == 旧全路径: 裸文件名链接不命中
# --------------------------------------------------------------------------- #

def test_r11_02_renames_resolve_bare_filename_links():
    sib = "zh/content/ops/sib.md"
    text = "见 [部署](部署.md) 与 [本目录](./sib.md) 与 [坏链](没有.md)。\n"
    renames = {"zh/content/部署.md": "zh/content/发布.md"}
    paths = {"zh/content/发布.md", "zh/content/ops/发布.md", sib}
    # 裸文件名解析出的 cand(ops/部署.md) ≠ 旧全路径; 新树里"发布"同名两处,
    # by_name 兜底也失效 —— 只有改名映射知道它去了哪
    out, n = publish.normalize_links(text, sib, paths, renames=renames)
    assert out == "见 [部署](../发布.md) 与 [本目录](sib.md) 与 [坏链](没有.md)。\n"
    assert n == 2
    # renamed_only: 只动靠改名映射解析到的链接, 其余(含能正常解析的)原样
    cache = publish._BY_NAME_CACHE
    out, n = publish.normalize_links(text, sib, paths, renames=renames,
                                     renamed_only=True)
    assert out == "见 [部署](../发布.md) 与 [本目录](./sib.md) 与 [坏链](没有.md)。\n"
    assert n == 1 and publish._BY_NAME_CACHE is cache, "不该为改名跟进重建索引"
    # 旧 basename 在本批改名里不唯一: 不猜
    both = {"a/部署.md": "a/发布.md", "b/部署.md": "b/上线.md"}
    out, n = publish.normalize_links("见 [部署](部署.md)。\n", sib,
                                     {"a/发布.md", "b/上线.md", sib},
                                     renames=both, renamed_only=True)
    assert out == "见 [部署](部署.md)。\n" and n == 0
    # 旧树里另有同名页: 裸名本来就能正常解析到它, 改名跟进不抢
    out, n = publish.normalize_links("见 [部署](部署.md)。\n", sib,
                                     {"a/发布.md", "b/部署.md", sib},
                                     renames={"a/部署.md": "a/发布.md"},
                                     renamed_only=True)
    assert out == "见 [部署](部署.md)。\n" and n == 0


# --------------------------------------------------------------------------- #
# #3 themes 顶层上限: 溢出页换父不查树深; 无位时留根却一字不提
# --------------------------------------------------------------------------- #

def _node(pid, parent="", priority=500):
    return {"id": pid, "parent": parent, "priority": priority}


def test_r11_03_cap_top_roots_checks_depth_and_keeps_content_pages():
    pages = [_node(f"r{i}", priority=900 - i) for i in range(3)]     # 保留根
    # 高度 4 的子树: 挂到宿主下最深到 5 > max_depth 4 —— 不得挂
    pages += [_node("tall", priority=200), _node("tall-1", "tall"),
              _node("tall-2", "tall-1"), _node("tall-3", "tall-2"),
              _node("deep", priority=150), _node("deep-1", "deep"),
              _node("deep-2", "deep-1"), _node("deep-3", "deep-2"),
              _node("deep-4", "deep-3")]
    pages += [_node("module-deep-a", priority=100), _node("module-deep-b", priority=90),
              _node("module-deep-c", priority=80)]
    discarded = []
    leftover = themes.cap_top_roots(
        pages, {"max_top_articles": 3, "max_sub_per_parent": 1, "max_depth": 4},
        discarded.append)

    def depth(p):
        d = 0
        while p["parent"]:
            p = next(x for x in pages if x["id"] == p["parent"])
            d += 1
        return d

    by_id = {p["id"]: p for p in pages}
    assert by_id["tall"]["parent"] in {"r0", "r1", "r2"} and max(
        depth(p) for p in pages) <= 4, "挂入后树深越界"
    assert by_id["deep"]["parent"] == "" and leftover == 1, "深链不得挂入, 须留根并计数"
    assert by_id["module-deep-a"]["parent"] != "" and by_id["module-deep-b"]["parent"] != ""
    assert [p["id"] for p in discarded] == ["module-deep-c"]  # 无位的回填页丢弃
    # 顶层不超时不动作
    assert themes.cap_top_roots(pages[:3], {"max_top_articles": 3,
                                            "max_sub_per_parent": 8,
                                            "max_depth": 4}, discarded.append) == 0


def test_r11_03_full_hosts_leave_a_note(tmp_path, capsys):
    from pwiki_lib.planner import load_plan, save_plan
    from test_review_fixes11 import _many_module_repo
    repo = _many_module_repo(tmp_path)
    root = str(tmp_path / "wiki")
    for argv in (["init"], ["scan"], ["modules"], ["plan", "--themes"]):
        assert _cli(argv + ["--repo", repo.path, "--root", root]) == config.EXIT_OK
    ctx = _ctx(repo, root)
    plan = load_plan(ctx)
    plan["limits"] = {"max_top_articles": 3, "max_sub_per_parent": 1}   # 手工调小
    save_plan(ctx, plan)
    capsys.readouterr()
    assert _cli(["plan", "--themes", "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    err = capsys.readouterr().err
    assert "无位可挂" in err and "仍留在顶层" in err, \
        f"满位留根曾在规划阶段一字不提, 到 begin 才报错: {err}"


# --------------------------------------------------------------------------- #
# #4 卡片冲突记录一经排队即终态 applied: run 被取消后无处再排队
# --------------------------------------------------------------------------- #

def test_r11_04_dead_card_run_reopens_conflicts(tmp_path, capsys):
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    ids = [ctx.db.reconcile_add(pid, "card_conflict", {"card": name})
           for name in ("构建系统", "依赖管理", "构建系统")]
    legacy = ctx.db.reconcile_add(pid, "card_conflict", {"card": "构建系统"},
                                  run_id="some-old-cancelled-run")
    ctx.db.reconcile_resolve(legacy, "applied")     # 升级前消费的旧记录
    assert _cli(["reconcile", "--all", "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    run = ctx.db.active_run(pid)
    assert run is not None and ctx.db.reconcile_pending(pid) == [], "run 活动中不打扰"

    assert _cli(["cancel", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    assert {r["id"] for r in ctx.db.reconcile_pending(pid)} == set(ids), \
        "run 被取消: 冲突记录须回到待处理"
    assert _cli(["status", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    assert f"reconcile: {len(ids)} 项待处理" in capsys.readouterr().out
    # 再排一次: 新 run 装同样的卡
    assert _cli(["reconcile", "--all", "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    again = ctx.db.active_run(pid)
    assert again["id"] != run["id"]
    assert {j["page_id"] for j in ctx.db.jobs(again["id"])} == {
        "card-build-system", "card-dependency-management"}


# --------------------------------------------------------------------------- #
# #5 改名在事务内复查之前就改了共享内存计划, retry 不还原
# --------------------------------------------------------------------------- #

def _two_renames(ctx):
    pid = ctx.partition()["id"]
    for page_id, old, new in (("services", "后端服务", "服务后端"),
                              ("packages", "共享包集合", "公共包")):
        ctx.db.reconcile_add(pid, "title_mismatch", {
            "page_id": page_id, "old": old, "proposed": new})


def _titles_paths(repo, root):
    from pwiki_lib.planner import load_plan
    return {p["id"]: (p.get("title"), p.get("path"))
            for p in load_plan(_ctx(repo, root))["pages"]}


def test_r11_05_retry_restores_shared_plan(tmp_path, monkeypatch, capsys):
    from pwiki_lib import db as dbmod
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    _two_renames(ctx)
    before = _titles_paths(repo, root)
    real = dbmod.WikiDB.active_run
    calls = {"n": 0}

    def racing(self, p):
        # 每项改名查两次活动 run(前置 + 事务内): 第 4 次 = 第二项的事务内复查
        calls["n"] += 1
        if calls["n"] == 4:
            return {"id": "raced", "state": "DOCUMENT_GENERATING"}
        return real(self, p)

    monkeypatch.setattr(dbmod.WikiDB, "active_run", racing)
    assert _cli(["reconcile", "--all", "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    out = capsys.readouterr().out
    assert calls["n"] == 4 and "-?" in out
    after = _titles_paths(repo, root)
    assert after["services"] != before["services"], "第一项照常落地"
    assert after["packages"] == before["packages"], \
        "竞态项的改名不得随收尾 save_plan 落盘"
    row = ctx.db.published_page(pid, "packages")
    assert row["title"] == "共享包集合" and row["path"] == before["packages"][1]
    pend = ctx.db.reconcile_pending(pid)
    assert [r["payload"] for r in pend] and len(pend) == 1, "竞态项保留待处理"


# --------------------------------------------------------------------------- #
# #8 --all 的 save_plan/_refresh_indexes 延到批末且无异常守卫
# --------------------------------------------------------------------------- #

def test_r11_08_plan_lands_with_its_transaction_even_if_a_later_item_blows_up(
        tmp_path, monkeypatch):
    from pwiki_lib import db as dbmod
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    _two_renames(ctx)
    before = _titles_paths(repo, root)
    real = dbmod.WikiDB.update_page_title_path
    seen = []

    def boom(self, p, page_id, title, path=None):
        if page_id == "packages":
            # 第二项的事务进行中: 第一项的计划此刻就必须已在盘上 —— 不等
            # 批末(其间并发的 begin/update 读到的曾是旧标题的计划)
            seen.append(_titles_paths(repo, root)["services"][0])
            raise RuntimeError("disk on fire")
        return real(self, p, page_id, title, path)

    monkeypatch.setattr(dbmod.WikiDB, "update_page_title_path", boom)
    with pytest.raises(RuntimeError):
        _cli(["reconcile", "--all", "--repo", repo.path, "--root", root])
    assert seen == ["服务后端"], "计划须随各项的事务即时落盘"
    after = _titles_paths(repo, root)
    assert after["services"] != before["services"], \
        "已 applied 的改名不得停在旧标题"
    assert after["packages"] == before["packages"], "事务中途失败项的计划改动须还原"
    row = ctx.db.published_page(pid, "packages")
    assert row["title"] == "共享包集合" and row["path"] == before["packages"][1]
    assert len(ctx.db.reconcile_pending(pid)) == 1, "失败项保留待处理"


# --------------------------------------------------------------------------- #
# #6 finish 的 LINING 拒绝事务: 守卫式落态失败(_landed=False)仍 commit
# --------------------------------------------------------------------------- #

def test_r11_06_finish_losing_race_leaves_no_pending(tmp_path, monkeypatch):
    from pwiki_lib import gates
    from test_e2e import _fixture, _write_all_jobs
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    _write_all_jobs(repo, root)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    run = ctx.db.active_run(pid)
    bad = [j["page_id"] for j in ctx.db.jobs_meta(run["id"])
           if j["state"] == "completed"][:2]
    for page_id in bad:
        ctx.db.conn.execute(
            "UPDATE page_job SET content='# 坏稿\n\n无引用正文。\n' "
            "WHERE run_id=? AND page_id=?", (run["id"], page_id))
    real = gates.gate_item
    seen = {"n": 0, "second": None}

    def hooked(*a, **k):
        seen["n"] += 1
        if seen["n"] == 2:      # 第 1 页已判拒、循环仍在进行: 带 --force 的并发 finish
            seen["second"] = _cli(["finish", "--yes", "--force", "--repo",
                                   repo.path, "--root", root])
        return real(*a, **k)

    monkeypatch.setattr(gates, "gate_item", hooked)
    with pytest.raises(SystemExit) as first:
        _cli(["finish", "--yes", "--repo", repo.path, "--root", root])
    ctx2 = _ctx(repo, root)
    row = ctx2.db.last_run(pid)
    assert seen["second"] == config.EXIT_OK and first.value.code == config.EXIT_PRECOND
    assert row["state"] == "COMPLETED"
    states = {j["page_id"]: j["state"] for j in ctx2.db.jobs_meta(row["id"])}
    assert set(states.values()) == {"completed"}, \
        "输掉竞争的 finish 不得把 pending 标记留在已终态的 run 上"


# --------------------------------------------------------------------------- #
# #7 孤儿稿 mtime 轮转的平局可能删掉刚写出的那份
# --------------------------------------------------------------------------- #

def test_r11_07_orphan_rotation_never_deletes_fresh_draft(tmp_path, monkeypatch):
    from pwiki_lib import engine
    from test_review_fixes11 import _many_module_repo
    repo = _many_module_repo(tmp_path, 1, 1)
    root = str(tmp_path / "wiki")
    assert _cli(["init", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    ctx = _ctx(repo, root)
    d = os.path.join(root, "work", config.ORPHAN_SUBMIT_DIR)
    os.makedirs(d, exist_ok=True)
    for i in range(config.ORPHAN_KEEP):
        with open(os.path.join(d, f"pack-a-{i:06x}.md"), "w", encoding="utf-8") as fh:
            fh.write("旧稿\n")
    # 1s 粒度文件系统: 全部同 mtime; 新稿的随机名恰好排在最后
    monkeypatch.setattr(engine.uuid, "uuid4",
                        lambda: types.SimpleNamespace(hex="f" * 32))
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p=None: sorted(real_listdir(p)))
    monkeypatch.setattr(os.path, "getmtime", lambda p: 1_700_000_000.0)
    saved = engine._orphan_save(ctx, "pack-a", "新稿\n")
    assert _read(saved) == "新稿\n", "刚写出、已报给 writer 的那份被轮转删掉"
    left = os.listdir(d)
    assert len(left) == config.ORPHAN_KEEP and os.path.basename(saved) in left


# --------------------------------------------------------------------------- #
# #9 / #21 / #22 改名跟进曾重合成并要求"盘上 == 旧路径集的合成结果":
# 合成漂移与手改分不清; 预筛漏整段百分号编码; 风格兜底链与 publish 反序
# --------------------------------------------------------------------------- #

def test_r11_09_relink_survives_compose_drift(tmp_path):
    from pwiki_lib.planner import load_plan, save_plan
    from test_review_fixes11 import _sync_page_file
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    _append_link(ctx, "packages", "见 [后端服务](后端服务.md)。")
    path = _sync_page_file(ctx, "packages")["path"]
    assert "<cite>" in _read(root, path), "夹具前提: 盘上是 legacy 注入形态"
    # 合成漂移: 导出风格翻转后, 盘上(带注入物)≠ 现在的合成结果
    plan = load_plan(ctx)
    plan["export_style"] = "current"
    save_plan(ctx, plan)
    _rename_services(ctx, repo, root)
    text = _read(root, path)
    assert "[后端服务](服务后端.md)" in text and "后端服务.md" not in text, \
        "盘上≠合成结果的页曾被静默跳过, 死链留下"
    assert "<cite>" in text, "只改链接: 盘上其余内容原样保留"


def test_r11_21_fully_encoded_link_is_relinked(tmp_path):
    encoded = "%E5%90%8E%E7%AB%AF%E6%9C%8D%E5%8A%A1.md"
    from test_review_fixes11 import _sync_page_file
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    _append_link(ctx, "packages", f"见 [后端服务]({encoded})。")
    path = _sync_page_file(ctx, "packages")["path"]   # 合成会把它解码成裸名
    full = os.path.join(root, path)
    disk = _read(full).replace("(后端服务.md)", f"({encoded})")   # 手改/旧导出留下的整段编码形态
    assert encoded in disk
    with open(full, "w", encoding="utf-8") as fh:
        fh.write(disk)
    _rename_services(ctx, repo, root)
    assert "服务后端.md" in _read(full) and encoded not in _read(full), \
        "预筛只找裸名与 %20 形态: 整段百分号编码的链接曾被跳过"
    draft = ctx.db.published_page(pid, "packages")["content"]
    assert "(服务后端.md)" in draft and encoded not in draft


# --------------------------------------------------------------------------- #
# #10 随风格的默认租约到不了已初始化的工作区
# --------------------------------------------------------------------------- #

def _init(repo, root, *extra):
    assert _cli(["init", *extra, "--repo", repo.path, "--root", root]) == config.EXIT_OK
    return json.loads(_read(root, "config.json"))


def test_r11_10_legacy_default_lease_migrates_on_reinit(tmp_path, capsys):
    from test_review_fixes11 import _many_module_repo
    repo = _many_module_repo(tmp_path, 1, 1)
    deep_default = config.LEASE_MINUTES_BY_STYLE["deep"]
    tmp = str(tmp_path)
    # 旧版 init 写死的通用默认 30: deep 工作区重跑 init 视作未设置
    root = os.path.join(tmp, "deep")
    _init(repo, root, "--style", "deep")
    cfg_path = os.path.join(root, "config.json")
    cfg = json.loads(_read(cfg_path))
    cfg["lease_minutes"] = config.DEFAULT_LEASE_MINUTES
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    assert _init(repo, root)["lease_minutes"] == deep_default
    # concise 的默认本就是 30; 显式的其他值照旧保留
    root = os.path.join(tmp, "concise")
    assert _init(repo, root, "--style", "concise")["lease_minutes"] == \
        config.DEFAULT_LEASE_MINUTES
    root = os.path.join(tmp, "explicit")
    _init(repo, root, "--style", "deep")
    cfg_path = os.path.join(root, "config.json")
    cfg = json.loads(_read(cfg_path))
    cfg["lease_minutes"] = 15
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    assert _init(repo, root)["lease_minutes"] == 15
    # 不重跑 init 的工作区: begin 时明示, 不替用户改配置
    root = os.path.join(tmp, "hint")
    _init(repo, root, "--style", "deep")
    cfg_path = os.path.join(root, "config.json")
    cfg = json.loads(_read(cfg_path))
    cfg["lease_minutes"] = config.DEFAULT_LEASE_MINUTES
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    for argv in (["scan"], ["modules"], ["plan", "--themes"]):
        assert _cli(argv + ["--repo", repo.path, "--root", root]) == config.EXIT_OK
    capsys.readouterr()
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    err = capsys.readouterr().err
    assert "旧版通用默认" in err and str(deep_default) in err, err
    assert json.loads(_read(cfg_path))["lease_minutes"] == config.DEFAULT_LEASE_MINUTES


# --------------------------------------------------------------------------- #
# #11 _plan_cards 对每个依赖先扫全语料, 再做只看文件名的廉价拒绝
# --------------------------------------------------------------------------- #

def test_r11_11_dep_gate_rejects_before_full_corpus_grep(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    for i in range(40):
        (repo / "src" / f"m{i}.py").write_text("x = 1\n" * 20, encoding="utf-8")
    (repo / "src" / "redis_client.py").write_text(
        "import redis\nclient = redis.Redis()\n", encoding="utf-8")
    files = [{"path": f"src/m{i}.py", "lang": "python", "bytes": 60, "lines": 20}
             for i in range(40)]
    files.append({"path": "src/redis_client.py", "lang": "python", "bytes": 45, "lines": 2})
    deps = {"redis": "5", "lodash": "4", "axios": "1", "chalk": "5", "ms": "2"}
    inv = {"manifests": [{"path": "package.json", "dependencies": deps}]}
    c = corpus.Corpus(str(repo), files, {}, {"package.json"})
    full, partial = [], []
    real = c.grep

    def counting(pool, needles, limit=300, max_bytes=300_000):
        (full if len(pool) == len(files) else partial).append(tuple(needles))
        return real(pool, needles, limit=limit, max_bytes=max_bytes)

    c.grep = counting
    ctx = types.SimpleNamespace(repo=str(repo))
    cards = themes._plan_cards(ctx, inv, c, files, "standard")
    # 有专属包装模块的 redis 才扫全池; 其余四个连文件名像包装模块的候选
    # 都没有 —— 不读一个字就被拒(曾各扫一遍全语料)
    assert ("redis",) in full and not [n for n in full if n[0] in
                                       ("lodash", "axios", "chalk", "ms")]
    assert partial == [("redis",)]
    redis = next(c_ for c_ in cards if c_["kind"] == "external_dependency"
                 and "src/redis_client.py" in c_["source_files"])
    assert redis["title"] == "Redis"


# --------------------------------------------------------------------------- #
# #13 compose-cache 键在每页循环内取 ctx.commit: 非 git 仓库每页 fork 一次
# --------------------------------------------------------------------------- #

def test_r11_13_commit_resolved_once_regardless_of_page_count(tmp_path, monkeypatch):
    from pwiki_lib.planner import load_plan
    from test_review_fixes11 import _active_increment_run
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    calls = {"n": 0}
    orig = config.Ctx.commit.fget

    def counting(self):
        calls["n"] += 1
        return orig(self)

    monkeypatch.setattr(config.Ctx, "commit", property(counting))
    publish.publish_run(ctx, _active_increment_run(ctx), load_plan(ctx),
                        "concise", yes=True, jobs=[])
    n_pages = len(ctx.db.published_pages(ctx.partition()["id"]))
    assert n_pages >= 8 and calls["n"] <= 3, \
        f"commit 求值应与页数无关({n_pages} 页, 求值 {calls['n']} 次)"


# --------------------------------------------------------------------------- #
# #16 dirty_signature 不含未跟踪文件: 被引用的新文件行数变了缓存仍命中
# --------------------------------------------------------------------------- #

def test_r11_16_dirty_signature_sees_untracked_files(tmp_path):
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    assert _ctx(repo, root).dirty_signature() == ""
    new = os.path.join(repo.path, "src", "new_mod.py")
    os.makedirs(os.path.dirname(new))

    def sig():
        return config.Ctx(types.SimpleNamespace(
            repo=repo.path, root=root, locale="zh")).load().dirty_signature()

    with open(new, "w", encoding="utf-8") as fh:       # 不 git add: 未跟踪
        fh.write("x = 1\n" * 200)
    first = sig()
    with open(new, "a", encoding="utf-8") as fh:
        fh.write("y = 2\n" * 40)                       # 仍未 commit, 行数变了
    assert first and sig() != first, "未跟踪文件的改动须进入签名"
    os.remove(new)
    assert sig() == ""
    # wiki 自身的产物不算: root 没进 .gitignore 时它也在未跟踪集里
    inside = os.path.join(repo.path, ".pwiki")
    assert _cli(["init", "--repo", repo.path, "--root", inside]) == config.EXIT_OK

    def sig_inside():
        return config.Ctx(types.SimpleNamespace(
            repo=repo.path, root=inside, locale="zh")).load().dirty_signature()

    base = sig_inside()
    os.makedirs(os.path.join(inside, "work"), exist_ok=True)
    with open(os.path.join(inside, "work", "compose-cache.json"), "w") as fh:
        fh.write("{}")
    assert sig_inside() == base, "wiki 自己写的文件不该让合成缓存失效"


# --------------------------------------------------------------------------- #
# #19 compose-cache 按裸 page_id 记键: 同 id 的分区互相清掉对方条目
# --------------------------------------------------------------------------- #

def test_r11_19_compose_cache_keys_are_partition_scoped(tmp_path):
    from pwiki_lib.planner import load_plan
    from test_review_fixes11 import _active_increment_run
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    publish.publish_run(ctx, _active_increment_run(ctx), load_plan(ctx),
                        "concise", yes=True, jobs=[])
    cache_path = os.path.join(root, "work", "compose-cache.json")
    own = set(json.loads(_read(cache_path)))
    assert own and all(k.startswith(f"{pid}:") for k in own)
    # 另一分区发布同一批 page id(同计划的另一分支)
    dev = ctx.db.partition("dev", "zh")
    for row in list(ctx.db.published_pages(pid))[:3]:
        ctx.db.publish_page(dev["id"], publish._row_like(dict(row)),
                            row["content"], "manual")
    ctx.partition = lambda create=True: dev
    publish.publish_run(ctx, _active_increment_run(ctx), load_plan(ctx),
                        "concise", yes=True, jobs=[])
    keys = set(json.loads(_read(cache_path)))
    assert own <= keys, "后跑的分区清掉了先跑分区的缓存条目"
    assert {f"{dev['id']}:{p['page_id']}" for p in ctx.db.published_pages(dev["id"])} <= keys


# --------------------------------------------------------------------------- #
# #20 改名跟进每条改名全分区重读 + 每兄弟页两次全量合成
# --------------------------------------------------------------------------- #

def test_r11_20_relink_neither_recomposes_nor_rereads_partition(tmp_path, monkeypatch):
    from test_review_fixes11 import _sync_page_file
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    _append_link(ctx, "packages", "见 [后端服务](后端服务.md)。")
    _sync_page_file(ctx, "packages")
    from pwiki_lib import db as dbmod
    real_pages = dbmod.WikiDB.published_pages
    real_compose = publish.compose_export_content
    pages, compose = [], []

    def counting_pages(self, p):
        pages.append(p)
        return real_pages(self, p)

    def counting_compose(c, row, *a, **k):
        compose.append(str(row["page_id"]))
        return real_compose(c, row, *a, **k)

    monkeypatch.setattr(dbmod.WikiDB, "published_pages", counting_pages)
    monkeypatch.setattr(publish, "compose_export_content", counting_compose)
    _rename_services(ctx, repo, root)
    # 草稿跟进读一次 + 收尾重算索引读一次(单条 --apply 只收尾一次); 不再
    # 为兄弟页各读各合成
    assert pages == [ctx.partition()["id"]] * 2, "全分区行不该按兄弟页数重读"
    # 只有被搬的文件走合成; 兄弟页只原地改写那一条链接
    assert compose == ["services"]


# --------------------------------------------------------------------------- #
# #23 corpus.match 的集合捷径: 外来 pool 条目的结果随缓存冷暖漂移
# --------------------------------------------------------------------------- #

def test_r11_23_foreign_pool_entries_do_not_depend_on_cache_warmth():
    files = [{"path": f"src/a{i}.py", "lang": "python", "bytes": 1, "lines": 1}
             for i in range(5)]
    c = corpus.Corpus("/nonexistent", files, {}, set())
    extra = {"path": "src/extra.py", "lang": "python", "bytes": 1, "lines": 1}
    gen = {"path": "src/gen/x.py", "lang": "python", "bytes": 1, "lines": 1}
    pool = files[:2] + [extra, gen]
    cold = [f["path"] for f in c.match(["*.py"], ["/gen/"], pool)]
    c.match(["*.py"], ["/gen/"], None)                 # 预热全池命中集
    warm = [f["path"] for f in c.match(["*.py"], ["/gen/"], pool)]
    assert cold == warm == [f["path"] for f in files[:2]] + ["src/extra.py"]
    # 无 patterns 的落途: exclude 同样要算外来路径
    assert [f["path"] for f in c.match([], ["/gen/"], pool)] == \
        [f["path"] for f in files[:2]] + ["src/extra.py"]


# --------------------------------------------------------------------------- #
# #24 path_match 通配分支只对路径做 normcase(Windows 上含 / 的模式全失配)
# --------------------------------------------------------------------------- #

def test_r11_24_path_match_has_no_one_sided_normcase():
    assert not hasattr(corpus, "_NORMCASE"), "路径/模式两侧已 posix+小写, 不再套 normcase"
    assert corpus.path_match("src/main/java/A.java", "*/main/*")
    assert not corpus.path_match("src/test/java/A.java", "*/main/*")


# --------------------------------------------------------------------------- #
# #25 读不到的跟踪文件被钉在旧基线上, 永久故障没有任何输出
# --------------------------------------------------------------------------- #

@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root 不受 chmod 000 约束")
def test_r11_25_unreadable_tracked_file_is_reported(tmp_path, capsys):
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    target = os.path.join(repo.path, "README.md")
    assert "README.md" in ctx.db.file_hashes(pid), "夹具前提: README 在跟踪集"
    os.chmod(target, 0)
    try:
        capsys.readouterr()
        assert _cli(["update", "--repo", repo.path,
                     "--root", root]) == config.EXIT_OK
        err = capsys.readouterr().err
        assert "README.md" in err and "读不到" in err, \
            f"永久不可读的跟踪文件须报给操作者: {err}"
        assert "README.md" in ctx.db.file_hashes(pid), "瞬时/永久读不到都沿用旧基线行"
    finally:
        os.chmod(target, 0o644)
