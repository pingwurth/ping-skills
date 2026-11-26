"""第十轮 max 审查(性能视角)回修回归测试。

发现编号对应审查原文(主题同 docs/code-review/TODO.txt: 是否有相同操作
重复执行)。
"""
from __future__ import annotations

import os
import sys
import types

import pytest

from conftest import _cli

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pwiki_lib import config, corpus, modules, publish, util, yamlite  # noqa: E402


# --------------------------------------------------------------------------- #
# r10 #2 path_match: 模式侧记忆化 + 通配模式编译一次; Corpus.match 全池按
# 模式预计算命中集。三者的结果都必须与修复前的实现逐对一致
# --------------------------------------------------------------------------- #

_PATHS = [
    "services/svc00/src/main/java/UserApi.java", "services/svc00/README.md",
    "services/svc00/api/a.b.proto", "gen/x.pb.go", "x_test.py", "tests/t.java",
    "Readme.MD", "svc00-api/pom.xml", "a/[ab].txt", "a+b/c+d.java", "Dockerfile",
    "svc01/SVC.java", "src/gen/java/G.java", "README", "q.mjs", "deep/a/b/c/d/e.ts",
    "svc00/test/x.java", "a?b/x.java", "a*b/y.java", "üñî/Z.java", "x/y/README.md",
    "k.test.ts", "node_modules/p/index.js", "config.yaml", "svc00/util.py",
    "svc00/svc01-dep/pom.xml", "gen/models_pb2.py", "a/b.proto", "c/README.txt",
]
_PATS = ["*.java", "*.JAVA", "readme*", "/src/main/", "svc*", "*-api", "user*",
         "*.pb.*", "*_test.py", "?.java", "[ab]*", "a+b", "a\\+b", "**/*.java",
         "*/x/", "x", "/java", "*.md", ".*", "gen.*", "*[[]ab[]]*", "ü*", "a?b",
         "config.y?ml", "readme.md", "/svc00/", "services/*", "services/**",
         "/test/", "/tests/", ".test.", "/gen/", "_pb.", "svc00-api"]


def _reference(path, pattern):
    """修复前的 path_match(fnmatch 双试), 独立于被测实现。"""
    import fnmatch
    p = util.posix(os.path.normpath(path)).lower()
    if not p.startswith("/"):
        p = "/" + p
    pat = util.posix(pattern).lower()
    if "*" in pat or "?" in pat:
        return fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(os.path.basename(p), pat)
    return pat in p


def test_r10_02_path_match_matches_previous_implementation():
    pairs = [(p, q) for p in _PATHS for q in _PATS]
    pairs += [("./" + p, q) for p in _PATHS[:6] for q in ("*.java", "/readme", "svc*")]
    assert [corpus.path_match(p, q) for p, q in pairs] == \
        [_reference(p, q) for p, q in pairs]
    assert sum(_reference(*pq) for pq in pairs) > 60, "对拍面须含足量命中"
    assert {"*.java", "svc*"} <= set(corpus._PAT_NORM_CACHE)   # 模式侧已记忆化
    assert corpus._wild_match("*_test.py") is corpus._wild_match("*_test.py")


def test_r10_02_corpus_match_same_with_and_without_pool():
    files = [{"path": p, "lang": "java", "bytes": 10, "lines": 1} for p in _PATHS]
    c = corpus.Corpus("/nonexistent", files, {}, set())

    def ref(pats, exc, pool):
        base = files if pool is None else pool
        return [f["path"] for f in base
                if (not pats or any(_reference(f["path"], q) for q in pats))
                and not (exc and any(_reference(f["path"], q) for q in exc))]

    combos = [(["*.java"], ["/gen/"]), (["/svc00/", "*.proto"], ["/test/"]),
              ([], ["/gen/", "*.pb.*"]), (["readme*"], None), (["zzz"], ["/a/"]),
              (["services/*"], ["/node_modules/", ".test."])]
    pool = files[3:9] + files[20:24]
    # 先只走小池(模式尚无全池命中集), 再混入全池调用 —— 两种状态下都同参考
    for pats, exc in combos:
        assert [f["path"] for f in c.match(pats, exc, pool)] == ref(pats, exc, pool)
    for _ in range(2):
        for pats, exc in combos:
            for p in (None, pool, pool[:4]):
                assert [f["path"] for f in c.match(pats, exc, p)] == ref(pats, exc, p)


# --------------------------------------------------------------------------- #
# r10 #19 _strip_comment: 无 '#' 的行不再逐字符扫描(带 '#' 的行走原循环)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("line,expected", [
    ("  key: value  ", "  key: value"),
    ("", ""),
    ("   ", ""),
    ("title: don't stop", "title: don't stop"),
    ("a: b # c", "a: b"),
    ("a: b#c", "a: b#c"),                 # '#' 前无空白: 不是注释
    ("# 整行注释", ""),
    ("a: 'x # y'", "a: 'x # y'"),         # 引号内的 '#' 不是注释
    ('a: "x # y"  ', 'a: "x # y"'),
    ("a: don't # c", "a: don't"),         # 值中点的撇号不开引
    ("a: b # c # d", "a: b"),
])
def test_r10_19_strip_comment_contract(line, expected):
    assert yamlite._strip_comment(line) == expected


# --------------------------------------------------------------------------- #
# r10 #21 normalize_links: 同一路径集(不论构造顺序)不重建裸文件名索引
# --------------------------------------------------------------------------- #

def test_r10_21_by_name_index_not_rebuilt_for_same_path_set():
    paths = {f"zh/content/p{i}.md" for i in range(40)}
    paths.add("zh/content/部署.md")
    page = "zh/content/sub/page.md"
    link = "见 [部署](部署.md)。\n"
    first = publish.normalize_links(link, page, set(paths))
    cache = publish._BY_NAME_CACHE
    # 换一种构造顺序的同一集合: 键按集合相等比较, 索引对象必须原样复用
    second = publish.normalize_links(link, page, set(reversed(sorted(paths))))
    assert publish._BY_NAME_CACHE is cache
    assert first == second and first[1] == 1 and "../部署.md" in first[0]
    # 集合真变了才重建: 出现第二个同名页后, 裸文件名兜底必须失效
    publish.normalize_links(link, page, paths | {"zh/other/部署.md"})
    assert publish._BY_NAME_CACHE is not cache
    assert publish.normalize_links(link, page, paths | {"zh/other/部署.md"})[1] == 0


# --------------------------------------------------------------------------- #
# r10 #24 seed_depends_on: 已有 depends_on 的模块不展开 scope(消费循环本就跳过)
# --------------------------------------------------------------------------- #

def test_r10_24_seed_depends_on_skips_scope_of_seeded_modules(monkeypatch):
    expanded = []
    monkeypatch.setattr(modules, "expand_scope",
                        lambda repo, entries, seen, s: expanded.append(s))
    plan = {"modules": [
        {"id": "a", "scope": ["a/"]},
        {"id": "b", "scope": ["b/"], "depends_on": ["a"]},
        {"id": "c", "scope": ["c/"], "depends_on": []},   # 空列表 = 待播种
    ]}
    ctx = types.SimpleNamespace(repo="/nonexistent")
    assert modules.seed_depends_on(ctx, plan) == 0
    assert expanded == ["a/", "c/"]


# --------------------------------------------------------------------------- #
# r10 #26 join_confined: `符号链接/../x` 的字面折叠会把仓外目标算回仓内
# --------------------------------------------------------------------------- #

def test_r10_26_join_confined_symlink_dotdot_escape(tmp_path):
    repo = tmp_path / "repo"
    (repo / "in").mkdir(parents=True)
    (repo / "secret.md").write_text("inside\n", encoding="utf-8")
    (repo / "in" / "x.md").write_text("x\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("outside\n", encoding="utf-8")
    os.symlink(str(outside), str(repo / "sym"))
    os.symlink("in", str(repo / "alias"))           # 指向仓内目录
    real = lambda *a: os.path.join(os.path.realpath(str(repo)), *a)  # noqa: E731

    # 字面折叠得 <repo>/secret.md(仓内), OS 实际解析在仓外 —— 必须拒绝
    assert util.join_confined(str(repo), "sym/../secret.md") is None
    assert util.join_confined(str(repo), "sym/x/../secret.md") is None
    assert util.join_confined(str(repo), "sym/secret.md") is None      # 既有口径
    # 真实解析仍在仓内的 .. 照常放行, 返回值与过去一致
    assert util.join_confined(str(repo), "secret.md") == real("secret.md")
    assert util.join_confined(str(repo), "in/../secret.md") == real("secret.md")
    assert util.join_confined(str(repo), "alias/../secret.md") == real("secret.md")
    assert util.join_confined(str(repo), "alias/x.md") == real("in", "x.md")
    assert util.join_confined(str(repo), "../outside/secret.md") is None


# --------------------------------------------------------------------------- #
# r10 #5 themes 规划器不限顶层根数: module deep-dive 回填每模块一个根页,
# 自产计划过不了 begin 的 validate(seed 路由早已为溢出留根位)
# --------------------------------------------------------------------------- #

def _many_module_repo(tmp_path, n_mod=24, n_files=26):
    from gitrepo import GitRepo
    repo = GitRepo(tmp_path / "repo")
    for m in range(n_mod):
        for i in range(n_files):
            repo.write(f"services/svc{m:02d}/m{i:02d}.py",
                       f"# 模块 {m}\n" + "X = 1\n" * 30)
        repo.write(f"services/svc{m:02d}/README.md", f"# svc{m:02d}\n\n说明。\n")
    repo.write("README.md", "# 多服务仓库\n")
    repo.commit("init")
    return repo


def test_r10_05_themes_plan_respects_max_top_articles(tmp_path):
    from pwiki_lib.config import Ctx
    from pwiki_lib.planner import load_plan
    repo = _many_module_repo(tmp_path)
    root = str(tmp_path / "wiki")
    for argv in (["init"], ["scan"], ["modules"], ["plan", "--themes"]):
        assert _cli(argv + ["--repo", repo.path, "--root", root]) == \
            config.EXIT_OK, argv
    ctx = Ctx(types.SimpleNamespace(repo=repo.path, root=root, locale="zh")).load()
    pages = load_plan(ctx)["pages"]
    roots = [p for p in pages if not p.get("parent")]
    limits = config.LIMIT_DEFAULTS
    assert len(roots) <= limits["max_top_articles"], f"{len(roots)} 个顶层"
    kids = {}
    for p in pages:
        if p.get("parent"):
            kids.setdefault(p["parent"], []).append(p["id"])
    assert kids and max(len(v) for v in kids.values()) <= limits["max_sub_per_parent"]
    assert len(pages) >= 40, "回填页应被下挂保留, 而不是丢到凑不够形状下限"
    # 带子篇的页不得是叶子类型(下游类型盖章的既有不变量在下挂后仍成立)
    ptype = {p["id"]: str(p.get("type") or "") for p in pages}
    assert not [pid for pid in kids if ptype.get(pid) in config.LEAF_TYPES]
    # 自产计划必须过得了自家门禁与 begin
    assert _cli(["validate", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == config.EXIT_OK


# --------------------------------------------------------------------------- #
# r10 #10 update 对全语料抽两遍引用(跟踪集一遍 + 陈旧对账一遍)
# --------------------------------------------------------------------------- #

def test_r10_10_update_extracts_citations_once_per_item(tmp_path, monkeypatch):
    from conftest import _ctx
    from pwiki_lib import snapshot
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    n_pub = len(ctx.db.published_pages(ctx.partition(create=False)["id"]))
    calls = []
    orig = snapshot.extract_citations
    monkeypatch.setattr(snapshot, "extract_citations",
                        lambda text: (calls.append(1), orig(text))[1])
    assert _cli(["update", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    assert n_pub >= 8 and len(calls) == n_pub, \
        f"每个已发布项应只抽一遍引用: {len(calls)} 次 / {n_pub} 项"


# --------------------------------------------------------------------------- #
# r10 #17 跟踪文件瞬时读不到: 沿用旧基线行, 而不是静默出集
# (出集 → finish 删基线行 → 下轮 update 误判新文件 → 引用页整页重写)
# --------------------------------------------------------------------------- #

def test_r10_17_transient_read_failure_keeps_baseline_row(tmp_path, monkeypatch):
    import errno
    from conftest import _ctx
    from pwiki_lib import snapshot
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition(create=False)["id"]
    baseline = ctx.db.file_hashes(pid)
    target = "services/user/m3.py"
    stale_row = {"sha256": "old-sha", "size": 1, "mtime": 1}
    baseline[target] = dict(stale_row)
    page = [{"page_id": "p1", "source_files": [],
             "content": f"见 [m3](file://{target}#L1)。\n"}]

    def run():
        return snapshot.snapshot_hashes(ctx, page, [], baseline=baseline)

    # (a) 哈希读取失败(sha256_file 把 OSError 吞成 '')
    real_sha = ctx.file_sha
    monkeypatch.setattr(ctx, "file_sha", lambda full: "")
    assert run().get(target) == stale_row
    monkeypatch.setattr(ctx, "file_sha", real_sha)
    # (b) stat 瞬时失败(EIO)
    real_stat = os.stat

    def flaky(path, *a, **k):
        if str(path).endswith("/" + target):
            raise OSError(errno.EIO, "boom")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(os, "stat", flaky)
    assert run().get(target) == stale_row
    monkeypatch.setattr(os, "stat", real_stat)
    # (c) 真的删了: 照常出跟踪集(removed 由此判定)
    os.remove(os.path.join(repo.path, target))
    assert target not in run()
    # (d) 读不到且从未入基线的新文件: 无旧行可用, 维持不入集
    fresh = os.path.join(repo.path, "services/user/m3.py")
    with open(fresh, "w", encoding="utf-8") as fh:
        fh.write("x\n")
    monkeypatch.setattr(ctx, "file_sha", lambda full: "")
    baseline.pop(target)
    assert target not in run()


def _active_increment_run(ctx, style="concise"):
    pid = ctx.partition()["id"]
    rid, raced = ctx.db.create_run_guarded(
        pid, "increment", "increment", "INCREMENT", "DOCUMENT_GENERATING",
        "HEAD", "hash0", {}, style=style)
    assert rid and not raced
    return ctx.db.active_run(pid)


# --------------------------------------------------------------------------- #
# r10 #14 轻消费方(只要路径/只要盖章)不再经全列 published_pages 拖出整库稿体
# --------------------------------------------------------------------------- #

def test_r10_14_light_consumers_skip_content_blobs(tmp_path, monkeypatch):
    import json
    from conftest import _ctx
    from pwiki_lib import db as dbmod
    from pwiki_lib import gates, publish
    from pwiki_lib.planner import load_plan
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    dev = ctx.db.partition("dev", "zh")          # 另一分支分区也发布着内容
    row = publish._row_like(dict(ctx.db.published_pages(pid)[0]))
    ctx.db.publish_page(dev["id"], row, "正文", "manual")
    assert ctx.db.published_styles(pid) == {
        p["page_id"]: str(p["style"] or "") for p in ctx.db.published_pages(pid)}

    asked = []
    real = dbmod.WikiDB.published_pages

    def spy(self, p):
        asked.append(p)
        return real(self, p)

    monkeypatch.setattr(dbmod.WikiDB, "published_pages", spy)
    plan = load_plan(ctx)
    publish.publish_run(ctx, _active_increment_run(ctx), plan, "concise",
                        yes=True, jobs=[])
    assert pid in asked and dev["id"] not in asked, \
        "跨分区保护集只要路径, 不该读对方分区的全列行"
    asked.clear()
    report, _code = gates.validate_content(ctx, plan)
    assert report and dev["id"] not in asked, "行戳表不该读全列行"


# --------------------------------------------------------------------------- #
# r10 #15 compose-cache 被整体替换: 缓存文件全分区共用, 每次 finish 清空
# 其他分支的条目 → 交替 finish 永远零命中
# --------------------------------------------------------------------------- #

def test_r10_15_compose_cache_keeps_other_partitions(tmp_path):
    import json
    from conftest import _ctx
    from pwiki_lib import publish
    from pwiki_lib.planner import load_plan
    from pwiki_lib.util import atomic_write
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    cache_path = os.path.join(root, "work", "compose-cache.json")
    with open(cache_path, encoding="utf-8") as fh:
        before = json.load(fh)
    own_ids = set(before)
    assert own_ids, "fixture 的 finish 应留下合成缓存"
    assert all(":" in k for k in own_ids), "r11 #19: 缓存键须带分区前缀"
    # 另一分区的新式键(分区 id 前缀)与 r11 #19 之前的旧式裸 page_id 键
    foreign = {"424242:other-partition-page": {"key": ["k", "dev-commit"], "mtime": 7}}
    with open(cache_path, "w", encoding="utf-8") as fh:
        json.dump({**before, **foreign, "legacy-bare-id": {"key": ["k"], "mtime": 1}}, fh)
    publish.publish_run(ctx, _active_increment_run(ctx), load_plan(ctx),
                        "concise", yes=True, jobs=[])
    with open(cache_path, encoding="utf-8") as fh:
        after = json.load(fh)
    assert after.get("424242:other-partition-page") == \
        foreign["424242:other-partition-page"], \
        "另一分区的缓存条目被本次 finish 清空"
    assert "legacy-bare-id" not in after, "旧式裸 id 键永不再命中, 应顺手清掉"
    assert own_ids <= set(after) and len(after) == len(own_ids) + 1


# --------------------------------------------------------------------------- #
# r10 #6 _fence_spans 记忆化: gate_item 一趟里五个助手各扫一遍同一稿
# --------------------------------------------------------------------------- #

def test_r10_06_fence_spans_memoized_and_read_only():
    from pwiki_lib import gates
    gates._FENCE_SPAN_CACHE.clear()
    text = ("# T\n\n```java\n## not a heading\n```\n\n## 概述\n\n"
            "````md\n```\ninner\n```\n````\n\n## 第二节\n")
    first = gates._fence_spans(text)
    assert gates._fence_spans(text) is first
    assert [m.group(1) for m in gates.iter_h2(text)] == ["概述", "第二节"]
    assert "not a heading" not in gates.strip_code_fences(text)
    assert [info for info, _body in gates.fence_blocks(text)] == ["java", "md"]
    gates._FENCE_SPAN_CACHE.clear()
    assert gates._fence_spans(text) == first and len(first) == 2
    for i in range(100):                      # 键持着稿体引用: 必须有界
        gates._fence_spans(f"x{i}\n```\n")
    assert len(gates._FENCE_SPAN_CACHE) <= 64


# --------------------------------------------------------------------------- #
# r10 #4 默认租约随初始风格: deep 页写作常态超过 30 分钟
# --------------------------------------------------------------------------- #

def test_r10_04_default_lease_follows_initial_style(tmp_path):
    import json
    repo = _many_module_repo(tmp_path, 1, 1)

    def init(root, *extra):
        assert _cli(["init", *extra, "--repo", repo.path, "--root", root]) \
            == config.EXIT_OK
        with open(os.path.join(root, "config.json"), encoding="utf-8") as fh:
            return json.load(fh)["lease_minutes"]

    tmp = str(tmp_path)
    assert init(os.path.join(tmp, "w-concise"), "--style", "concise") == \
        config.DEFAULT_LEASE_MINUTES
    assert init(os.path.join(tmp, "w-deep"), "--style", "deep") == \
        config.LEASE_MINUTES_BY_STYLE["deep"] > config.DEFAULT_LEASE_MINUTES
    # 显式配置与已初始化的工作区: 重跑 init 不被新默认覆盖
    root = os.path.join(tmp, "w-keep")
    assert init(root, "--style", "deep") == config.LEASE_MINUTES_BY_STYLE["deep"]
    path = os.path.join(root, "config.json")
    with open(path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg["lease_minutes"] = 15
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    assert init(root) == 15


# --------------------------------------------------------------------------- #
# r10 #8 孤儿稿目录无界增长: 同一页只留最近 ORPHAN_KEEP 份
# --------------------------------------------------------------------------- #

def test_r10_08_orphan_drafts_keep_latest_per_page(tmp_path):
    import re
    from conftest import _ctx
    from pwiki_lib import engine
    repo = _many_module_repo(tmp_path, 1, 1)
    root = str(tmp_path / "wiki")
    assert _cli(["init", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    ctx = _ctx(repo, root)
    keep = config.ORPHAN_KEEP
    saved = []
    for i in range(keep + 3):
        saved.append(engine._orphan_save(ctx, "pack-a", f"稿 {i}\n"))
        os.utime(saved[-1], (1_700_000_000 + i,) * 2)      # 让 mtime 可比
    neighbour = engine._orphan_save(ctx, "pack-a-b", "邻页的稿\n")   # id 互为前缀
    mine = re.compile(r"^pack-a-[0-9a-f]{6}\.md$")
    d = os.path.dirname(saved[0])
    left = sorted((f for f in os.listdir(d) if mine.match(f)),
                  key=lambda f: os.path.getmtime(os.path.join(d, f)))
    assert left == [os.path.basename(p) for p in saved[3:]], "应只留最近几份"
    assert os.path.isfile(neighbour), "邻页(id 以本页 id 为前缀)的稿被误删"


# --------------------------------------------------------------------------- #
# r10 #11 活着的 finish 在 LINING 拒绝循环里就是"LINING + pending>0",
# 并发的第二个 finish 把它当成上次 finish 的崩溃残局
# --------------------------------------------------------------------------- #

def test_r10_11_concurrent_finish_not_mistaken_for_crash(tmp_path, monkeypatch):
    from conftest import _ctx
    from pwiki_lib import engine, gates  # noqa: F401  (engine: 被测入口经 CLI)
    from test_e2e import _fixture, _write_all_jobs
    repo, root = _fixture(tmp_path)
    assert _cli(["begin", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    _write_all_jobs(repo, root)
    ctx = _ctx(repo, root)
    run = ctx.db.active_run(ctx.partition()["id"])
    bad = [j["page_id"] for j in ctx.db.jobs_meta(run["id"])
           if j["state"] == "completed"][:2]
    for page_id in bad:       # 两页改成必被 LINING 拒绝的稿
        ctx.db.conn.execute(
            "UPDATE page_job SET content='# 坏稿\n\n无引用正文。\n' "
            "WHERE run_id=? AND page_id=?", (run["id"], page_id))
    real = gates.gate_item
    seen = {"n": 0, "second": None}

    def hooked(*a, **k):
        seen["n"] += 1
        if seen["n"] == 2:    # 第 1 页已被判拒、循环仍在进行: 起并发的第二个 finish
            try:
                seen["second"] = ("rc", _cli(["finish", "--yes", "--repo",
                                              repo.path, "--root", root]))
            except SystemExit as e:
                seen["second"] = ("exit", e.code)
        return real(*a, **k)

    monkeypatch.setattr(gates, "gate_item", hooked)
    with pytest.raises(SystemExit) as first:
        _cli(["finish", "--yes", "--repo", repo.path, "--root", root])
    ctx2 = _ctx(repo, root)
    row = ctx2.db.active_run(ctx2.partition()["id"])
    assert seen["second"] == ("exit", config.EXIT_GATE)
    assert first.value.code in (config.EXIT_GATE, config.EXIT_PRECOND)
    assert row["state"] == "DOCUMENT_FAILED"
    assert "崩溃" not in str(row["error"]), "活着的 finish 被并发 finish 误标成崩溃残局"
    assert row["error"] == f"lining rejected {len(bad)} items"
    states = {j["page_id"]: j["state"] for j in ctx2.db.jobs_meta(row["id"])}
    assert all(states[p] == "pending" for p in bad), "被拒页须回到 pending 等修稿"


# --------------------------------------------------------------------------- #
# r10 #16 D22 改名只重合成被搬的文件: 兄弟页里指向旧路径/旧标题的内链留成死链
# --------------------------------------------------------------------------- #

def _sync_page_file(ctx, page_id):
    """把发布行的 DB 内容按发布口径合成回磁盘(测试里让盘上内容与 DB 同步)。"""
    from pwiki_lib import publish
    from pwiki_lib.planner import load_plan
    from pwiki_lib.util import atomic_write
    pid = ctx.partition()["id"]
    row = dict(ctx.db.published_page(pid, page_id))
    style = str(row["style"] or ctx.style)
    out, _ = publish.compose_export_content(
        ctx, row, style, set(ctx.db.published_paths(pid)), plan=load_plan(ctx))
    atomic_write(os.path.join(ctx.root, row["path"]), out)
    return row


def test_r10_16_rename_rewrites_inbound_links(tmp_path):
    from conftest import _ctx
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    # 兄弟页 packages 链接到 services; overview 页同样链接但盘上被手改过
    linked = dict(ctx.db.published_page(pid, "packages"))
    ctx.db.save_page_content(
        pid, "packages", linked["content"] + "\n见 [后端服务](后端服务.md)。\n")
    _sync_page_file(ctx, "packages")
    hand = dict(ctx.db.published_page(pid, "overview"))
    ctx.db.save_page_content(
        pid, "overview", hand["content"] + "\n见 [后端服务](后端服务.md)。\n")
    hand_row = _sync_page_file(ctx, "overview")
    hand_full = os.path.join(root, hand_row["path"])
    with open(hand_full, "a", encoding="utf-8") as fh:
        fh.write("\n手改的一行\n")

    rid = ctx.db.reconcile_add(pid, "title_mismatch", {
        "page_id": "services", "old": "后端服务", "proposed": "服务后端"})
    assert _cli(["reconcile", "--apply", str(rid), "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    assert not os.path.exists(os.path.join(root, "zh/content/后端服务.md"))
    with open(os.path.join(root, "zh/content/服务后端.md"), encoding="utf-8") as fh:
        assert fh.read().lstrip().startswith("# 服务后端")
    with open(os.path.join(root, "zh/content/共享包集合.md"), encoding="utf-8") as fh:
        sibling = fh.read()
    assert "[后端服务](服务后端.md)" in sibling and "后端服务.md" not in sibling
    # 盘上与 DB 分叉的手改文件: 只改写指向旧路径的那条链接, 手改的其余内容
    # 原样保留(r11 #9 起直接改写盘上文本, 不再要求"盘上 == 合成结果";
    # 此前手改文件整页跳过, 旧链接原样留着)
    with open(hand_full, encoding="utf-8") as fh:
        hand_after = fh.read()
    assert hand_after.endswith("手改的一行\n")
    assert "[后端服务](服务后端.md)" in hand_after and "后端服务.md" not in hand_after
    # 兄弟页与手改页都没有死链
    from pwiki_lib import gates
    from pwiki_lib.planner import load_plan
    ctx2 = _ctx(repo, root)
    report, code = gates.validate_content(ctx2, load_plan(ctx2))
    assert code == config.EXIT_OK and not report["global"]["errors"], \
        report["global"]["errors"]
    detail = ctx2.db.conn.execute(
        "SELECT detail FROM run_log WHERE run_id='manual' AND "
        "event='reconcile_title' ORDER BY ts DESC LIMIT 1").fetchone()["detail"]
    assert "2 兄弟页内链重写" in detail


# --------------------------------------------------------------------------- #
# r10 #18 reconcile --all 每轮只排一个卡片冲突: 一个 run 装全部冲突卡
# --------------------------------------------------------------------------- #

def test_r10_18_reconcile_all_queues_all_cards_in_one_run(tmp_path):
    from conftest import _ctx
    from test_review_fixes8 import _published_fixture
    repo, root = _published_fixture(tmp_path)
    ctx = _ctx(repo, root)
    pid = ctx.partition()["id"]
    ids = [ctx.db.reconcile_add(pid, "card_conflict", {"card": name})
           for name in ("构建系统", "依赖管理", "构建系统", "不存在的卡")]
    assert _cli(["reconcile", "--all", "--repo", repo.path,
                 "--root", root]) == config.EXIT_OK
    run = ctx.db.active_run(pid)
    assert run is not None and run["kind"] == "regenerate"
    assert {j["page_id"] for j in ctx.db.jobs(run["id"])} == {
        "card-build-system", "card-dependency-management"}
    states = {r["id"]: r["state"] for r in ctx.db.conn.execute(
        "SELECT id, state FROM reconcile").fetchall()}
    assert states == {ids[0]: "applied", ids[1]: "applied",
                      ids[2]: "applied", ids[3]: "rejected"}


# --------------------------------------------------------------------------- #
# r10 #13 pwiki modules 的手工合并按"旧值非空"判定: 显式清空(notes 置空 /
# depends_on: [] 删掉猜错的边)被当成"没手改", 重新分解出的值又盖回去
# --------------------------------------------------------------------------- #

def test_r10_13_modules_keeps_cleared_manual_fields(tmp_path):
    from conftest import _ctx
    from pwiki_lib.planner import load_plan, save_plan
    from test_e2e import _fixture
    repo, root = _fixture(tmp_path)
    ctx = _ctx(repo, root)

    def svc_of(a_plan):
        return next(m for m in a_plan["modules"] if m["id"] == "services")

    plan = load_plan(ctx)
    assert svc_of(plan)["notes"], "引擎输出须非空, 清空才测得出"
    svc_of(plan)["notes"] = ""                      # 用户显式清空
    svc_of(plan)["title"] = "手改标题"
    save_plan(ctx, plan)
    for _ in range(2):                              # 重跑稳定: 清空不被回填
        assert _cli(["modules", "--repo", repo.path, "--root", root]) \
            == config.EXIT_OK
        plan = load_plan(ctx)
        assert svc_of(plan)["notes"] == "" and svc_of(plan)["title"] == "手改标题"
    del svc_of(plan)["notes"]                       # 删行 = 清空(PLAN_HEADER)
    save_plan(ctx, plan)
    assert _cli(["modules", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    plan = load_plan(ctx)
    assert svc_of(plan).get("notes", "") == ""
    # 无快照(升级前的工作区): 退回"非空即手工"启发式, 非空手改照旧保留
    os.remove(os.path.join(root, "work", "manual-baseline.json"))
    svc_of(plan)["title"] = "再次手改"
    save_plan(ctx, plan)
    assert _cli(["modules", "--repo", repo.path, "--root", root]) == config.EXIT_OK
    assert svc_of(load_plan(ctx))["title"] == "再次手改"
