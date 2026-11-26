"""数据库层(schema 以 Qoder wiki.v1.db 为蓝本, 本地 CLI 适配)。

移植自 qwiki/scripts/qwiki.py:497-912 并扩展:
  - schema v3: page_job/page 增风格与规划字段; module 增类型/骨架/证据;
    run 增 style; 新表 glossary(活术语) 与 reconcile(D7/D22 队列)。
  - 并发认领(头条修复, 取代 qwiki 的"reset all processing"协作约定):
    claim_jobs() 单 BEGIN IMMEDIATE 事务内先回收过期租约再原子认领,
    kind_rank/depth 在入队时预计算, 认领排序完全在 SQL 内完成。

事务模型: 连接 isolation_level=None(全自动提交); 单语句写天然原子,
多语句原子块(认领/成组发布)用显式 BEGIN IMMEDIATE ... COMMIT。
qwiki 风格的 conn.commit() 调用保留为无害空操作。
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid

from . import config
from .config import now_iso
from .util import as_int

SCHEMA_VERSION = "v3"

# F47: 可隐式迁移的老库版本集合 —— SCHEMA 全程 CREATE TABLE IF NOT
# EXISTS + 附加列默认值, 老库 executescript 后即等效新库, 无数据改写
# (pwiki 史上只发过 v3 一个版本; 未来 bump SCHEMA_VERSION 且仍是无损
# 变更时, 把老版本加进本集合, 有损变更则要写真正的迁移步骤)。
IMPLICIT_SCHEMA_VERSIONS = frozenset({"v3"})

# page 表**元数据**列的单一真源(r6 #40): publish_page 的 INSERT、
# publish._row_like 的键集、F36 比对列(_REPUBLISH_CMP_COLS)全部应与这份
# 对齐 —— 曾九处手工枚举互相漂移("kept 合并曾只搬 4 字段"、"对账字段曾
# 不触发 stale"都是清单漂移的现行案例)。content/content_hash/run_id/
# updated_at 是稿体与簿记列, 不在此集。测试锁定三处派生一致。
PAGE_META_COLS = ("title", "parent_id", "ordinal", "kind", "module",
                  "sheet", "card_kind", "path", "prompt", "source_files",
                  "article_type", "slug", "objective", "modules", "summary",
                  "key_topics", "style", "scope", "required_sections",
                  "title_check", "pack_key")


class SchemaVersionError(RuntimeError):
    """开库时 schema_version 不被本版本支持(F47 开库门禁)。"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS db_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS partition (
  id                      INTEGER PRIMARY KEY AUTOINCREMENT,
  branch                  TEXT NOT NULL,
  locale                  TEXT NOT NULL,
  published_snapshot_id   TEXT NOT NULL DEFAULT '',
  baseline_commit         TEXT NOT NULL DEFAULT '',
  -- r9 #54: baseline_plan_hash 退役(只写不读; modules_hash 驱动
  -- modules_changed 是活列, 保留)
  baseline_modules_hash   TEXT NOT NULL DEFAULT '',
  baseline_run_id         TEXT NOT NULL DEFAULT '',
  created_at              TEXT NOT NULL,
  last_accessed_at        TEXT NOT NULL,
  UNIQUE(branch, locale)
);

CREATE TABLE IF NOT EXISTS run (
  id               TEXT PRIMARY KEY,
  partition_id     INTEGER NOT NULL,
  kind             TEXT NOT NULL,             -- generate | update | regenerate
  operation        TEXT NOT NULL DEFAULT '',  -- start | resume | retry | increment
  generation_type  TEXT NOT NULL DEFAULT 'FULL',  -- FULL | INCREMENT
  state            TEXT NOT NULL,
  -- r9 #54/#55: stage/plan_hash 退役(只写不读; 旧库列保留无害)
  error            TEXT NOT NULL DEFAULT '',
  style            TEXT NOT NULL DEFAULT '',
  started_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  finished_at      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS run_log (
  run_id  TEXT NOT NULL,
  ts      TEXT NOT NULL,
  event   TEXT NOT NULL,
  detail  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS run_log_run ON run_log(run_id, ts);

CREATE TABLE IF NOT EXISTS page_job (
  run_id           TEXT NOT NULL,
  page_id          TEXT NOT NULL,
  title            TEXT NOT NULL,
  parent_id        TEXT NOT NULL DEFAULT '',
  ordinal          INTEGER NOT NULL DEFAULT 0,
  kind             TEXT NOT NULL DEFAULT 'page',   -- page | module_sheet | card
  module           TEXT NOT NULL DEFAULT '',
  sheet            TEXT NOT NULL DEFAULT '',
  card_kind        TEXT NOT NULL DEFAULT '',
  path             TEXT NOT NULL DEFAULT '',
  prompt           TEXT NOT NULL DEFAULT '',
  source_files     TEXT NOT NULL DEFAULT '[]',
  article_type     TEXT NOT NULL DEFAULT '',
  slug             TEXT NOT NULL DEFAULT '',
  objective        TEXT NOT NULL DEFAULT '',
  modules          TEXT NOT NULL DEFAULT '[]',
  summary          TEXT NOT NULL DEFAULT '',
  key_topics       TEXT NOT NULL DEFAULT '[]',
  state            TEXT NOT NULL DEFAULT 'pending',
  attempts         INTEGER NOT NULL DEFAULT 0,
  last_error       TEXT NOT NULL DEFAULT '',
  content          TEXT NOT NULL DEFAULT '',
  content_hash     TEXT NOT NULL DEFAULT '',
  -- r9 #56: notes 退役(写一次零读者; 跳过原因的真实审计在 run_log 的
  -- page_skipped 行, 旧库列保留无害)
  submitted_at     TEXT NOT NULL DEFAULT '',
  -- pwiki v3: 风格盖章 + 规划字段 + 并发认领
  style            TEXT NOT NULL DEFAULT '',
  scope            TEXT NOT NULL DEFAULT '[]',
  required_sections TEXT NOT NULL DEFAULT '[]',
  title_check      INTEGER NOT NULL DEFAULT 0,
  pack_key         TEXT NOT NULL DEFAULT '',
  report           TEXT NOT NULL DEFAULT '',
  kind_rank        INTEGER NOT NULL DEFAULT 2,   -- module_sheet=0 card=1 page=2
  depth            INTEGER NOT NULL DEFAULT 0,   -- 页树深度(入队时预计算)
  claim_token      TEXT NOT NULL DEFAULT '',
  claimed_at       TEXT NOT NULL DEFAULT '',
  lease_expires_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(run_id, page_id)
);
CREATE INDEX IF NOT EXISTS page_job_claim
  ON page_job(run_id, state, kind_rank, depth, ordinal, page_id);

CREATE TABLE IF NOT EXISTS page (
  partition_id  INTEGER NOT NULL,
  page_id       TEXT NOT NULL,
  title         TEXT NOT NULL,
  parent_id     TEXT NOT NULL DEFAULT '',
  ordinal       INTEGER NOT NULL DEFAULT 0,
  kind          TEXT NOT NULL DEFAULT 'page',
  module        TEXT NOT NULL DEFAULT '',
  sheet         TEXT NOT NULL DEFAULT '',
  card_kind     TEXT NOT NULL DEFAULT '',
  path          TEXT NOT NULL DEFAULT '',
  prompt        TEXT NOT NULL DEFAULT '',
  source_files  TEXT NOT NULL DEFAULT '[]',
  article_type  TEXT NOT NULL DEFAULT '',
  slug          TEXT NOT NULL DEFAULT '',
  objective     TEXT NOT NULL DEFAULT '',
  modules       TEXT NOT NULL DEFAULT '[]',
  summary       TEXT NOT NULL DEFAULT '',
  key_topics    TEXT NOT NULL DEFAULT '[]',
  content       TEXT NOT NULL DEFAULT '',
  content_hash  TEXT NOT NULL DEFAULT '',
  run_id        TEXT NOT NULL DEFAULT '',
  updated_at    TEXT NOT NULL,
  -- pwiki v3
  style         TEXT NOT NULL DEFAULT '',
  scope         TEXT NOT NULL DEFAULT '[]',
  required_sections TEXT NOT NULL DEFAULT '[]',
  title_check   INTEGER NOT NULL DEFAULT 0,
  pack_key      TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(partition_id, page_id)
);

CREATE TABLE IF NOT EXISTS module (
  partition_id  INTEGER NOT NULL,
  module_id     TEXT NOT NULL,
  title         TEXT NOT NULL,
  dir           TEXT NOT NULL DEFAULT '',
  scope         TEXT NOT NULL DEFAULT '[]',
  depends_on    TEXT NOT NULL DEFAULT '[]',
  related_to    TEXT NOT NULL DEFAULT '[]',
  parent_id     TEXT NOT NULL DEFAULT '',
  path          TEXT NOT NULL DEFAULT '',
  notes         TEXT NOT NULL DEFAULT '',
  -- pwiki v3: D8 骨架/类型 + repowiki 证据
  module_type   TEXT NOT NULL DEFAULT 'real',   -- real | group | container | skeleton
  skeleton      INTEGER NOT NULL DEFAULT 0,
  evidence      TEXT NOT NULL DEFAULT '{}',
  updated_at    TEXT NOT NULL,
  PRIMARY KEY(partition_id, module_id)
);

CREATE TABLE IF NOT EXISTS file_hash (
  partition_id INTEGER NOT NULL,
  path         TEXT NOT NULL,
  sha256       TEXT NOT NULL,
  size         INTEGER NOT NULL DEFAULT 0,
  mtime        INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(partition_id, path)
);

-- pwiki v3: 活术语表(submit --key-topics 累积, digest 从这里再生 —— 修
-- repowiki 静态 digest: 后到的 writer 也能看到先到 writer 的术语)
CREATE TABLE IF NOT EXISTS glossary (
  partition_id  INTEGER NOT NULL,
  term          TEXT NOT NULL,
  definition    TEXT NOT NULL DEFAULT '',
  source_page_id TEXT NOT NULL DEFAULT '',
  updated_at    TEXT NOT NULL,
  PRIMARY KEY(partition_id, term)
) WITHOUT ROWID;

-- pwiki v3: D7/D22 和解队列(writer 报告 → 结构化待办, 主 agent 决策)
CREATE TABLE IF NOT EXISTS reconcile (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  partition_id INTEGER NOT NULL,
  run_id       TEXT NOT NULL DEFAULT '',
  kind         TEXT NOT NULL,          -- title_mismatch | card_conflict
  payload      TEXT NOT NULL DEFAULT '{}',
  state        TEXT NOT NULL DEFAULT 'pending',  -- pending | applied | rejected
  created_at   TEXT NOT NULL,
  resolved_at  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS reconcile_pending ON reconcile(partition_id, state);
"""

# 并发认领的排序键(knowledge-first + 自底向上; 与 qwiki next_pending 一致)
KIND_RANK = {"module_sheet": 0, "card": 1, "page": 2}

# page_job 的重列(content/report 每行 10-30KB markdown): 状态机/计数类
# 消费方用 jobs_meta, 只有用稿体的路径(finish LINING/publish)才 jobs()
JOB_META_COLS = ("run_id,page_id,title,parent_id,ordinal,kind,module,sheet,"
                 "card_kind,path,prompt,source_files,article_type,slug,"
                 "objective,modules,summary,key_topics,state,attempts,"
                 "last_error,submitted_at,style,scope,"
                 "required_sections,title_check,pack_key,kind_rank,depth,"
                 "claim_token,claimed_at,lease_expires_at")

# active_run 的活动态集合从 config 派生(单一事实源; 曾在 SQL 里硬编码漂移)
_ACTIVE_RUN_IN = ",".join(f"'{s}'" for s in config.ACTIVE_RUN_STATES)


class WikiDB:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.path = os.path.join(self.root, config.DB_NAME)
        os.makedirs(self.root, exist_ok=True)
        need_init = not os.path.isfile(self.path)
        self.conn = sqlite3.connect(self.path, timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.isolation_level = None   # 自动提交; 原子块显式 BEGIN IMMEDIATE
        if not need_init:
            # r8 #42: 外代库的拒绝先于一切会改库的语句 —— WAL PRAGMA(重写
            # db 头/掉 -wal/-shm)与 executescript(SCHEMA)(补建 v3 表)曾先
            # 落库再 raise, "不碰别代 schema"的门禁自己先写了外代库。
            # 探测吞 "no such table"(db_meta 之前的老库 = 合法隐式迁移对象)
            try:
                _stamp = self.meta_get("schema_version")
            except sqlite3.OperationalError:
                _stamp = None
            if _stamp and _stamp != SCHEMA_VERSION \
                    and _stamp not in IMPLICIT_SCHEMA_VERSIONS:
                raise SchemaVersionError(
                    f"{self.path} 的 schema_version={_stamp!r} 不被本版本支持"
                    f"(当前 {SCHEMA_VERSION}, 可隐式迁移: "
                    f"{'/'.join(sorted(IMPLICIT_SCHEMA_VERSIONS))}) — "
                    "该库可能由更新版本的 pwiki 写入, 请用对应版本打开")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        # 与 connect(timeout=10.0) 同刻度: 5000 曾把 10s 等锁压回 5s ——
        # 两行自相矛盾, 并发 writer 在 finish 的多语句事务下提前
        # 'database is locked'
        self.conn.execute("PRAGMA busy_timeout=10000")
        # 嵌套事务深度(0=无事务): 见 begin() 的嵌套感知说明
        self._txn_depth = 0
        self.conn.executescript(SCHEMA)
        if need_init:
            self.meta_set("schema_version", SCHEMA_VERSION)
            self.meta_set("generator_version", config.VERSION)
        else:
            # F47: schema_version 曾是只写簿记(打完戳零人读, 暗示着不存在
            # 的迁移门)—— 接成真开库校验
            self._check_schema_version()

    def _check_schema_version(self) -> None:
        """F47: 已有库的 schema_version 开库门禁。

        相等 → 放行; ∈ 可隐式迁移集合(或无戳 —— db_meta 引入前的老库)
        → 放行并把戳/生成器版本带到当前(隐式迁移已由 executescript 完成);
        未来/未知版本(本工具更老, 库由更新版本写过)→ 明确报错, 不静默
        误读别代 schema。"""
        stamp = self.meta_get("schema_version")
        if stamp == SCHEMA_VERSION:
            return
        if not stamp or stamp in IMPLICIT_SCHEMA_VERSIONS:
            self.meta_set("schema_version", SCHEMA_VERSION)
            self.meta_set("generator_version", config.VERSION)
            return
        raise SchemaVersionError(
            f"{self.path} 的 schema_version={stamp!r} 不被本版本支持"
            f"(当前 {SCHEMA_VERSION}, 可隐式迁移: "
            f"{'/'.join(sorted(IMPLICIT_SCHEMA_VERSIONS))}) — "
            "该库可能由更新版本的 pwiki 写入, 请用对应版本打开")

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    # -- 显式事务助手 -------------------------------------------------------
    # 嵌套感知(F36): 外层 BEGIN IMMEDIATE, 内层 SAVEPOINT —— publish_run
    # 把 kept/completed 重发布 + 下架 + 模块同步包进单事务, 其间调用的
    # unpublish_pages/publish_modules 等自身也管事务(它们独立调用时行为
    # 不变)。嵌套 rollback 一律整笔回滚并清零深度: 既有调用点 rollback 后
    # 必然向上抛, 外层 except 再 rollback 是幂等 no-op。
    def begin(self) -> None:
        self._txn_depth += 1
        if self._txn_depth == 1:
            self.conn.execute("BEGIN IMMEDIATE")
        else:
            self.conn.execute(f"SAVEPOINT pwiki_sp{self._txn_depth}")

    def commit(self) -> None:
        if not self.conn.in_transaction:
            # 事务已不在(底层错误自动回滚/裸 ROLLBACK)—— 深度随之清零
            self._txn_depth = 0
            return
        if self._txn_depth > 1:
            self.conn.execute(f"RELEASE SAVEPOINT pwiki_sp{self._txn_depth}")
            self._txn_depth -= 1
            return
        self._txn_depth = 0
        self.conn.execute("COMMIT")

    def rollback(self) -> None:
        self._txn_depth = 0
        if self.conn.in_transaction:
            self.conn.execute("ROLLBACK")

    # -- meta ---------------------------------------------------------------
    def meta_set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO db_meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def meta_get(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM db_meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # -- partition ----------------------------------------------------------
    def partition(self, branch: str, locale: str, create: bool = True):
        row = self.conn.execute(
            "SELECT * FROM partition WHERE branch=? AND locale=?",
            (branch, locale)).fetchone()
        if row:
            # 只读路径不再顺手 UPDATE last_accessed_at(列无读者, 历史
            # schema 保留): pages/read/status/search 这些文档标注只读的
            # 命令曾全成了写者 —— finish 的长 BEGIN IMMEDIATE 发布事务
            # 期间阻塞在写锁上耗尽 busy_timeout, 裸崩 database is locked
            return row
        if not create:
            return None
        # 并发首建: OR IGNORE 吸收竞态(两个首跑 begin 曾有一个裸崩
        # IntegrityError), 输家统一回读到赢家的行
        self.conn.execute(
            "INSERT OR IGNORE INTO partition(branch,locale,created_at,"
            "last_accessed_at) VALUES(?,?,?,?)",
            (branch, locale, now_iso(), now_iso()))
        return self.conn.execute(
            "SELECT * FROM partition WHERE branch=? AND locale=?",
            (branch, locale)).fetchone()

    def set_baseline(self, pid: int, snapshot_id: str, commit: str, plan_hash: str,
                     modules_hash: str, run_id: str) -> None:
        # plan_hash 形参保留(调用方契约), 不再入库 —— baseline_plan_hash
        # 是只写不读的死列(r9 #54, r4 #68 同族); baseline_commit/
        # modules_hash 各有真实读者(export 守卫 / modules_changed)
        self.conn.execute(
            "UPDATE partition SET published_snapshot_id=?, baseline_commit=?, "
            "baseline_modules_hash=?, baseline_run_id=?, last_accessed_at=? "
            "WHERE id=?",
            (snapshot_id, commit, modules_hash, run_id,
             now_iso(), pid))

    # -- runs ---------------------------------------------------------------
    def _insert_run(self, pid: int, run_id: str, kind: str, operation: str,
                    generation_type: str, state: str, commit: str,
                    plan_hash: str, config_: dict, style: str) -> None:
        """run INSERT + run_log 的单一实现(create_run 与守卫式孪生共用
        —— 两份逐字拷贝曾各自漂移, schema 改一处漏一处测试仍绿)。
        commit/config_/plan_hash 形参保留(调用方契约稳定), 不再入库 ——
        run.target_commit/config_json 是只写无人读的死列(r4 #68);
        run.stage/plan_hash 同批退役(r9 #54/#55: stage 是 state 的弱镜像
        七处传常量零读者, plan_hash 只写不读且误导维护者以为有漂移检测)。"""
        ts = now_iso()
        self.conn.execute(
            "INSERT INTO run(id,partition_id,kind,operation,generation_type,"
            "state,style,started_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (run_id, pid, kind, operation, generation_type, state,
             style, ts, ts))
        self.conn.execute(
            "INSERT INTO run_log(run_id,ts,event,detail) VALUES(?,?,?,?)",
            (run_id, ts, "run_created",
             f"kind={kind} operation={operation} type={generation_type} style={style}"))

    def create_run(self, pid: int, kind: str, operation: str, generation_type: str,
                   state: str, commit: str, plan_hash: str, config_: dict,
                   style: str = "") -> str:
        """无守卫直建(测试/单进程确定性路径用)。产品调用方全部走
        create_run_guarded(c036: 检查+插入同事务, 并发 begin 不叠 run)。"""
        run_id = uuid.uuid4().hex[:12]
        self.begin()
        try:
            self._insert_run(pid, run_id, kind, operation, generation_type,
                             state, commit, plan_hash, config_, style)
            self.commit()
        except Exception:
            self.rollback()
            raise
        return run_id

    def create_run_guarded(self, pid: int, kind: str, operation: str,
                           generation_type: str, state: str, commit: str,
                           plan_hash: str, config_: dict,
                           style: str = "") -> tuple:
        """并发安全建 run: 单 BEGIN IMMEDIATE 内先查活动 run 再插入。

        c036 回修: active_run 检查与 create_run 曾分属两个事务 —— 两个并发
        begin 都看到"无活动 run"后各建一个, 留下双活动 run(40 次并发试验
        35 次命中), 僵尸 run 经"续用"复活整轮双倍生成。写锁串行化后,
        输家拿到赢家刚建的 run。返回 (run_id, None) 或 (None, active_row)。
        regenerate/reconcile 等显式取消旧 run 后的重建同样走这里 ——
        若在取消与重建之间有并发 begin 插入, 如实返回而不是叠 run。"""
        run_id = uuid.uuid4().hex[:12]
        self.begin()
        try:
            rows = self.conn.execute(
                f"SELECT * FROM run WHERE partition_id=? AND state IN "
                f"({_ACTIVE_RUN_IN}) ORDER BY started_at DESC",
                (pid,)).fetchall()
            if rows:
                self.rollback()
                return None, rows[0]
            self._insert_run(pid, run_id, kind, operation, generation_type,
                             state, commit, plan_hash, config_, style)
            self.commit()
        except Exception:
            self.rollback()
            raise
        return run_id, None

    def update_run(self, run_id: str, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = now_iso()
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE run SET {sets} WHERE id=?",
                          (*fields.values(), run_id))

    def update_run_guarded(self, run_id: str, expected_states,
                           **fields) -> bool:
        """带状态前置条件的 run 转移(c022): 仅当 run 当前处于 expected_states
        之一才应用 fields; 返回是否生效(rowcount=0 = 状态已被并发方改走)。

        finish 的 LINING 置位曾是无守卫 UPDATE —— 与并发 cancel/regenerate
        --force 的 CANCELLED 写互相盲覆盖, 把已取消的 run 复活成 LINING
        (LINING ∈ 活动态) → 双活动 run, 僵尸 run 永卡 LINING。"""
        if not fields:
            return True
        fields["updated_at"] = now_iso()
        sets = ", ".join(f"{k}=?" for k in fields)
        in_ph = ",".join("?" * len(expected_states))
        cur = self.conn.execute(
            f"UPDATE run SET {sets} WHERE id=? AND state IN ({in_ph})",
            (*fields.values(), run_id, *expected_states))
        return cur.rowcount > 0

    def active_run(self, pid: int):
        # 活动态集合 = config.ACTIVE_RUN_STATES(DOCUMENT_FAILED 刻意留在可
        # 恢复集合: 修复被标记项 → 重新 submit → finish 重新 lining)。
        rows = self.conn.execute(
            f"SELECT * FROM run WHERE partition_id=? AND state IN "
            f"({_ACTIVE_RUN_IN}) ORDER BY started_at DESC",
            (pid,)).fetchall()
        return rows[0] if rows else None

    def last_run(self, pid: int):
        rows = self.conn.execute(
            "SELECT * FROM run WHERE partition_id=? ORDER BY started_at DESC LIMIT 1",
            (pid,)).fetchall()
        return rows[0] if rows else None

    def run_state(self, run_id: str):
        """r9 #51: run 状态单点读取 —— engine 的裸 `SELECT state FROM run`
        是 db 之外的第二份 schema 所有权, 列演进会静默漏改。"""
        row = self.conn.execute("SELECT state FROM run WHERE id=?",
                                (run_id,)).fetchone()
        return str(row["state"]) if row is not None else None

    def update_page_title_path(self, pid: int, page_id: str, title: str,
                               path: str = None) -> None:
        """r9 #51: D22 改名的行更新单点(原是 reconcile 里的裸 UPDATE
        page SET title=?,path= —— schema 列演进会静默漏改副本)。"""
        if path is None:
            self.conn.execute(
                "UPDATE page SET title=? WHERE partition_id=? AND page_id=?",
                (title, pid, page_id))
        else:
            self.conn.execute(
                "UPDATE page SET title=?, path=? "
                "WHERE partition_id=? AND page_id=?",
                (title, path, pid, page_id))

    def skipped_page_ids(self, pid: int) -> set:
        """全部分区 run 里被显式 skip 的 page_id(begin --missing 的跳过集)。

        只看 last_run 曾把 update/regenerate 产生的 INCREMENT run 之后被跳过
        的页面复活重排 —— 跳过是用户决定, 任何后续 run 都不该翻案。"""
        rows = self.conn.execute(
            "SELECT DISTINCT j.page_id FROM page_job j "
            "JOIN run r ON j.run_id=r.id "
            "WHERE r.partition_id=? AND j.state='skipped'", (pid,)).fetchall()
        return {r["page_id"] for r in rows}

    def log(self, run_id: str, event: str, detail: str = "") -> None:
        # 单 CLI 进程 = 单日志行; 自动提交模式下逐条落盘, 进程中途死亡不丢审计。
        self.conn.execute("INSERT INTO run_log(run_id,ts,event,detail) VALUES(?,?,?,?)",
                          (run_id, now_iso(), event, detail))

    # -- page jobs ----------------------------------------------------------
    def queue_jobs(self, run_id: str, items: list, style: str = "") -> int:
        """成队入列: 预计算 kind_rank/depth(knowledge-first, 页自底向上),
        使认领排序完全在 SQL 内完成。单事务保证 run 队列原子成型。

        卡片规范化在这一个咽喉点完成(plan 卡 kind=<种类> → 行 kind='card'
        + card_kind + ordinal 950)—— 该字典字面量曾四处分拷, snapshot 的
        那份漏了 ordinal、自己重推 card_kind, 漂移出过伪页面事故。"""
        parent_of = {it["id"]: it.get("parent", "") for it in items}
        id_set = set(parent_of)

        def depth(it: dict) -> int:
            d, cur, guard = 0, it.get("parent", ""), 0
            while cur and cur in id_set and guard < 12:
                cur = parent_of.get(cur, "")
                d += 1
                guard += 1
            return d

        self.begin()
        try:
            for it in items:
                it = dict(it)
                kind = it.get("kind", "page")
                if config.is_card_kind(kind):
                    it.setdefault("card_kind", kind)
                    # 显式 None(yaml `ordinal:` 空值)不被 setdefault 替换,
                    # 曾以 None 入库后在多个 int() 位点裸崩 —— 归一到 950
                    it["ordinal"] = as_int(it.get("ordinal"), 950)
                    it["kind"] = "card"
                    kind = "card"
                self._insert_job(run_id, it, kind,
                                 KIND_RANK.get(kind, 3), depth(it), style)
            self.commit()
        except BaseException:
            # r9 #8: KeyboardInterrupt/SIGKILL 前兆不得带着敞口事务逃逸 —
            # 调用方的中断处理(begin/regenerate/update 的 cancel_run)会在
            # 同一连接上加入本事务, 进程退出时整笔回滚, "中断即取消"落空
            # (兄弟受保护写者 set_job_state_guarded/glossary_add_terms 均
            # BaseException)。SIGKILL 本身无 except 可拦, 但窗口从"整个
            # 排队期"缩到单语句
            self.rollback()
            raise
        return len(items)

    def queue_jobs_interruptible(self, run_id: str, items: list,
                                 style: str = "",
                                 cancel_note: str = "queue interrupted") -> int:
        """r9 #10/#11: 排队 + 中断即取消的单一属主 —— begin/regenerate/
        update/reconcile 四处手抄曾各自漂移(update/reconcile 侧缺中断包装:
        Ctrl-C 滞留 0-job 僵尸 run —— 可派发态被 next 误报 complete、
        finish 空完成、冲突记录被活动 run 挡住无法重试)。中断先由
        queue_jobs 的 BaseException 回滚(r9 #8), 再走取消三连属主
        cancel_run(守卫式置 CANCELLED + 释放认领 + 审计行)。"""
        try:
            return self.queue_jobs(run_id, items, style=style)
        except BaseException:
            self.cancel_run(run_id, cancel_note)
            raise

    def _insert_job(self, run_id: str, item: dict, kind: str,
                    kind_rank: int, depth: int, style: str) -> None:
        # 列序(24): run_id..modules(16 ?) + state('pending') + style..depth(7 ?)
        self.conn.execute(
            "INSERT OR REPLACE INTO page_job("
            "run_id,page_id,title,parent_id,ordinal,kind,module,sheet,card_kind,"
            "path,prompt,source_files,article_type,slug,objective,modules,"
            "state,style,scope,required_sections,title_check,pack_key,"
            "kind_rank,depth) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?,?,?,?,?,?,?)",
            (run_id, item["id"], item.get("title", item["id"]),
             item.get("parent", ""), as_int(item.get("ordinal"), 0),
             kind, item.get("module", ""), item.get("sheet", ""),
             item.get("card_kind", ""), item.get("path", ""),
             item.get("prompt", ""),
             # `source_files: null` 等空值曾入库为 'null'(truthy 串), 绕过
             # 消费方全部 `json.loads(x or '[]')` 守卫, next/submit 裸
             # join/迭代即崩 —— 入库前归一 []
             json.dumps(item.get("source_files") or [], ensure_ascii=False),
             # r8 #7: type 认双拼写; r9 #46: 单一属主 config.article_type_of
             config.article_type_of(item),
             item.get("slug", ""),
             item.get("objective", ""),
             json.dumps(item.get("modules") or [], ensure_ascii=False),
             style or item.get("style", ""),
             json.dumps(item.get("scope") or [], ensure_ascii=False),
             json.dumps(item.get("required_sections") or [],
                        ensure_ascii=False),
             1 if item.get("title_check") else 0,
             item.get("pack_key", ""), kind_rank, depth))

    def jobs(self, run_id: str):
        return self.conn.execute(
            "SELECT * FROM page_job WHERE run_id=? "
            "ORDER BY CASE parent_id WHEN '' THEN 0 ELSE 1 END, ordinal, page_id",
            (run_id,)).fetchall()

    def jobs_meta(self, run_id: str):
        """同 jobs() 但不拖 content/report(next/begin --missing 等元数据
        消费方; 一个 135-job run 的逐个 next 曾白读数百 MB 稿体)。"""
        return self.conn.execute(
            f"SELECT {JOB_META_COLS} FROM page_job WHERE run_id=? "
            "ORDER BY CASE parent_id WHEN '' THEN 0 ELSE 1 END, ordinal, page_id",
            (run_id,)).fetchall()

    def job(self, run_id: str, page_id: str):
        return self.conn.execute(
            "SELECT * FROM page_job WHERE run_id=? AND page_id=?",
            (run_id, page_id)).fetchone()

    # -- 并发认领(头条修复) ---------------------------------------------------
    def claim_jobs(self, run_id: str, count: int = 1,
                   lease_minutes: int = config.DEFAULT_LEASE_MINUTES) -> list:
        """原子认领至多 count 个 pending job。

        单 BEGIN IMMEDIATE 事务: (1) 先回收过期租约(死 writer 复活, 只在此处
        回收, 永不定时触发); (2) UPDATE ... WHERE rowid=(SELECT ... LIMIT 1)
        AND state='pending' 逐个认领 —— select-then-update 由构造保证原子。
        并发 next 串行化在写锁上: 第二个调用看到第一个的 processing 行,
        认领下一个 pending —— 不重发、不互踩(qwiki 协作约定的根治)。"""
        now = now_iso()
        expires = config.iso_plus_minutes(now, lease_minutes)
        claimed = []
        self.begin()
        try:
            # 事务内复查 run 仍处**可派发**态(同胞 create_run_guarded /
            # complete_job_guarded 都在事务内复查, 本方法曾漏): cmd_next
            # 读到活动 run 后、本事务拿到写锁前, 并发 cancel 可已置
            # CANCELLED 并释放全部认领 —— 无状态谓词时照样向死 run 认领,
            # 留下永久 processing 行(无任何清理路径再触达它)。
            # r8 #10/#13: 谓词从整 ACTIVE_RUN_STATES 收紧到 DISPATCHABLE
            # —— LINING(finish 拒稿置回 pending 的窗口, 派发必孤儿化)与
            # PAUSED(读后并发 pause, 派发照旧继续)曾是"活动=可派发"的
            # 两个反例
            _run = self.conn.execute("SELECT state FROM run WHERE id=?",
                                     (run_id,)).fetchone()
            if _run is None or _run["state"] not in \
                    config.DISPATCHABLE_RUN_STATES:
                self.rollback()
                return []
            self.conn.execute(
                "UPDATE page_job SET state='pending', claim_token='', "
                "last_error='lease_expired_reclaimed' "
                "WHERE run_id=? AND state='processing' AND lease_expires_at!='' "
                "AND lease_expires_at<?", (run_id, now))
            for _ in range(max(1, count)):
                token = uuid.uuid4().hex
                cur = self.conn.execute(
                    "UPDATE page_job SET state='processing', attempts=attempts+1, "
                    "claim_token=?, claimed_at=?, lease_expires_at=? "
                    "WHERE rowid=(SELECT rowid FROM page_job "
                    "             WHERE run_id=? AND state='pending' "
                    "             ORDER BY kind_rank, depth DESC, ordinal, page_id "
                    "             LIMIT 1) AND state='pending'",
                    (token, now, expires, run_id))
                if cur.rowcount == 0:
                    break
                # r7 #54: 回读只取元数据列(_job_payload/_fmt_job 都不读
                # content/report, 全行抓取曾把 10-30KB 稿体拖进事务窗口)
                row = self.conn.execute(
                    f"SELECT {JOB_META_COLS} FROM page_job "
                    "WHERE run_id=? AND claim_token=?",
                    (run_id, token)).fetchone()
                claimed.append(row)
            self.commit()
        except Exception:
            self.rollback()
            raise
        return claimed

    def match_claim(self, run_id: str, page_id: str, token: str) -> bool:
        row = self.job(run_id, page_id)
        return bool(row) and row["state"] == "processing" \
            and row["claim_token"] == token

    def leased_jobs(self, run_id: str):
        # 消费方(status/pause/cancel/regenerate)只读 page_id 与租约时间
        # —— SELECT * 曾为每个在写行拖 10-30KB 稿体。
        # 只报**未过期**的在写租约: 过期行的复位只发生在 claim_jobs(仅
        # next 触发)—— 曾不过滤, writer 全部死亡且租约自然过期后 pause
        # 永远被拒, 错误信息还承诺"租约过期后再 pause"这一永不兑现的恢复
        return self.conn.execute(
            "SELECT page_id, lease_expires_at FROM page_job "
            "WHERE run_id=? AND state='processing' AND claim_token!='' "
            "AND lease_expires_at!='' AND lease_expires_at>? "
            "ORDER BY claimed_at", (run_id, now_iso())).fetchall()

    def release_all_claims(self, run_id: str) -> int:
        """cancel 用: 释放所有认领(回 pending)。"""
        cur = self.conn.execute(
            "UPDATE page_job SET state='pending', claim_token='', claimed_at='', "
            "lease_expires_at='' WHERE run_id=? AND state='processing'",
            (run_id,))
        return cur.rowcount

    def set_job_state(self, run_id: str, page_id: str, state: str,
                      error: str = "", content: str = "", notes: str = "",
                      claim_token: str = "") -> bool:
        """更新 job 状态。给出 claim_token 时必须匹配当前认领(不匹配 →
        False, 调用方走孤儿稿路径); attempts 只在 claim_jobs 里递增,
        这里不再加(qwiki 在 processing 转移时加, 我们把认领即视为一次尝试)。
        notes 形参保留(调用方契约)但不再入库 —— page_job.notes 是只写
        不读的死列(r9 #56), 跳过原因的真实审计在 run_log 的 page_skipped。"""
        if claim_token:
            if not self.match_claim(run_id, page_id, claim_token):
                return False
            where = "run_id=? AND page_id=? AND claim_token=?"
            params = [run_id, page_id, claim_token]
        else:
            where = "run_id=? AND page_id=?"
            params = [run_id, page_id]
        cur = self.conn.execute(
            f"UPDATE page_job SET state=?, last_error=?, "
            f"content=CASE WHEN ?!='' THEN ? ELSE content END, "
            f"content_hash=CASE WHEN ?!='' THEN ? ELSE content_hash END, "
            f"submitted_at=CASE WHEN ? IN ('completed','failed','skipped') THEN ? "
            f"ELSE submitted_at END, claim_token='', claimed_at='', "
            f"lease_expires_at='' WHERE {where}",
            (state, error, content, content,
             content, config.sha256_bytes(content.encode()) if content else "",
             state, now_iso(), *params))
        if cur.rowcount == 0:
            # claim 分支: 令牌已在 WHERE 里, rowcount==0 = 在 match_claim 与
            # UPDATE 之间被换走(租约回收/重认领竞态) —— 如实报失配, 调用方
            # 走孤儿稿路径, 稿件不静默丢。no-token 分支: 0 行 = job 不存在
            # —— 不再谎报成功(c022/c042: 幽灵 id 曾 exit 0 还污染 run_log)
            return False
        return True

    def set_job_state_guarded(self, run_id: str, expected_run_states,
                              page_id: str, state: str, **kw):
        """带 run 状态前置的 job 状态写(P15/c037 同族的检查-进-事务)。

        fail/skip 的 LINING 防护曾是纯检查后行动: _fail_skip_guard 读一次
        run 状态, set_job_state 是无前置的裸 UPDATE —— finish 取计数快照
        与 jobs() 快照之间落笔时, 已完成 job 被翻 failed 从发布集蒸发,
        而 run 终态用陈旧计数仍报 COMPLETED。单 BEGIN IMMEDIATE 内复查
        run 仍处 expected_run_states 再写(与 submit 的
        complete_job_guarded 同串行化)。
        返回 True=已写 / False=claim token 失配 / None=run 状态不符。"""
        self.begin()
        try:
            row = self.conn.execute("SELECT state FROM run WHERE id=?",
                                    (run_id,)).fetchone()
            if row is None or row["state"] not in tuple(expected_run_states):
                self.rollback()
                return None
            ok = self.set_job_state(run_id, page_id, state, **kw)
            self.commit()
            return ok
        except BaseException:
            self.rollback()
            raise

    def cancel_run(self, run_id: str, note: str = "") -> tuple:
        """取消三连的单一属主(r7 #57): 守卫式置 CANCELLED → 释放全部
        认领 → log。"先置态后释放"的顺序是 stranding 防线(先释放会让
        并发 next 在仍活动的 run 上认领)。begin --force / regenerate /
        cancel 三处手抄曾各自维护。返回 (守卫是否生效, 释放数)。"""
        ok = self.update_run_guarded(run_id, config.CANCELABLE_RUN_STATES,
                                     state="CANCELLED",
                                     finished_at=now_iso())
        if not ok:
            return False, 0
        released = self.release_all_claims(run_id)
        self.log(run_id, "run_cancelled", note)
        return True, released

    def cancel_run_consented(self, run_id: str, note: str = "") -> tuple:
        """r9 #12: 租约同意检查与取消同事务(cmd_cancel/regenerate 专用)。

        引擎侧曾在事务外读 leased_jobs: 检查与 cancel_run 之间落进的新认领
        (并发 next 的 claim BEGIN IMMEDIATE 先行提交)被 release_all_claims
        无条件强释放 —— 未带 --force 也绕过 c040 同意守卫, 在制 writer 的
        submit 沦孤儿稿。单 BEGIN IMMEDIATE 内先复查活租约再取消: 竞态认领
        要么被写锁挡在本事务提交后(看到 CANCELLED, claim 的 run 状态复查
        拒领), 要么被本事务看到(返回 "leased")。
        返回 ("ok", released) | ("leased", rows) | ("state", None)。"""
        self.begin()
        try:
            leased = self.leased_jobs(run_id)
            if leased:
                self.rollback()
                return "leased", leased
            if not self.update_run_guarded(
                    run_id, config.CANCELABLE_RUN_STATES, state="CANCELLED",
                    finished_at=now_iso()):
                self.rollback()
                return "state", None
            released = self.release_all_claims(run_id)
            self.log(run_id, "run_cancelled", note)
            self.commit()
            return "ok", released
        except BaseException:
            self.rollback()
            raise

    def die_if_active_run(self, pid: int, hint: str) -> None:
        """手工命令的活动 run 前置(r7 #58): 四处 die 版手抄曾各自漂移
        (delete 直到 P12、export 直到 c028 才补上守卫)。"""
        from .util import die
        if self.active_run(pid):
            die(f"存在活动 run — 先 {hint}", config.EXIT_PRECOND)

    def set_job_report(self, run_id: str, page_id: str, report: dict) -> None:
        self.conn.execute(
            "UPDATE page_job SET report=? WHERE run_id=? AND page_id=?",
            (json.dumps(report, ensure_ascii=False), run_id, page_id))

    def complete_job_guarded(self, run_id: str, page_id: str, content: str,
                             claim_token: str = "", summary: str = "",
                             key_topics: str = "[]",
                             allow_completed_overwrite: bool = False) -> str:
        """submit 终写: 单 BEGIN IMMEDIATE 内核 run 状态再写 completed。

        finish 的 LINING 置位与 jobs() 快照之间曾是无守卫窗口 —— 迟到的
        submit 在快照后把 job 翻成 completed, finish 拿旧快照发布并报 run
        完成, 该页从未落盘(稿在 DB, published_page 返回 None)。事务使
        "检查+终写"与 finish 的 UPDATE run 串行化: 要么先于 LINING 提交
        (快照看得到), 要么在此看到 LINING/终态而拒收(调用方走孤儿稿)。
        返回 ok | busy | token_lost。

        summary/key_topics 随终写同事务落行(P9): 曾是其后一句裸自动提交
        —— 竞争 finish 在两步之间置 LINING 并快照到空摘要, 空值被发布/
        基线化且行永不自愈(kept-merge 只带目录字段, 重发布对 '' 视为未变)。"""
        self.begin()
        try:
            row = self.conn.execute(
                "SELECT state FROM run WHERE id=?", (run_id,)).fetchone()
            # busy = LINING + 全部终态(唯 DOCUMENT_FAILED 除外 —— 它按活动
            # 语义允许修好后重交再 finish)。曾漏 CANCELLED: 与 begin/cancel/
            # regenerate --force 竞争的无令牌提交在死 run 上照样落 completed
            # 还报 ok(带 --claim 时因令牌已被 release 清空才侥幸走孤儿稿)
            busy = ("LINING",) + tuple(
                s for s in config.TERMINAL_STATES if s != "DOCUMENT_FAILED")
            if row is not None and str(row["state"]) in busy:
                self.rollback()
                return "busy"
            if not claim_token:
                # c002: 无 token 路径(单写便利/租约过期)的 job 级守卫 ——
                # re-read 与终写之间落进的新认领(state=processing 且持新
                # token)不得被无条件 completed + 清租约顶掉(新 writer 的
                # 合法工作会沦为孤儿稿)。有活租约在 → token_lost 走孤儿。
                # r9 #5: 已 completed 的行同样拒 —— 该守卫此前只挡
                # processing, 刚完成的行落进 set_job_state 无状态 WHERE 的
                # UPDATE, 无 token 提交(竞态双交, 或 submit --force)曾静默
                # 换稿且无任何孤儿副本(带 --claim 的路径撞 match_claim 本就
                # 走孤儿, 无 token 是唯一裸通道; 连门禁拒绝都保稿, 唯它不
                # 保)。唯 allow_completed_overwrite(submit --force 的显式
                # 替换, 调用方先孤儿保存旧稿)放行。failed/skipped 行无稿
                # 可丢, 修稿重交的常规流不受影响。
                job = self.conn.execute(
                    "SELECT state, claim_token FROM page_job "
                    "WHERE run_id=? AND page_id=?",
                    (run_id, page_id)).fetchone()
                if job is not None and (
                        (str(job["state"]) == "processing"
                         and str(job["claim_token"] or ""))
                        or (str(job["state"]) == "completed"
                            and not allow_completed_overwrite)):
                    self.rollback()
                    return "token_lost"
            ok = self.set_job_state(run_id, page_id, "completed",
                                    content=content, claim_token=claim_token)
            if ok:
                # P9: 摘要/关键话题与 completed 终写同一事务(见 docstring)
                self.conn.execute(
                    "UPDATE page_job SET summary=?, key_topics=? "
                    "WHERE run_id=? AND page_id=?",
                    (summary, key_topics, run_id, page_id))
            self.commit()
            return "ok" if ok else "token_lost"
        except Exception:
            self.rollback()
            raise

    def pending_counts(self, run_id: str) -> dict:
        rows = self.conn.execute(
            "SELECT state, COUNT(*) AS n FROM page_job WHERE run_id=? "
            "GROUP BY state", (run_id,)).fetchall()
        counts = {s: 0 for s in config.PAGE_STATES}
        for r in rows:
            counts[r["state"]] = r["n"]
        return counts

    # -- published pages ------------------------------------------------------
    def publish_page(self, pid: int, job_row, content: str, run_id: str) -> None:
        """把一个 completed job 发布进 page 表(v3 全字段)。"""
        cols = ("partition_id,page_id,title,parent_id,ordinal,kind,module,sheet,"
                "card_kind,path,prompt,source_files,article_type,slug,objective,"
                "modules,summary,key_topics,content,content_hash,run_id,updated_at,"
                "style,scope,required_sections,title_check,pack_key")
        self.conn.execute(
            f"INSERT OR REPLACE INTO page({cols}) "
            f"VALUES({','.join('?' * len(cols.split(',')))})",
            (pid, job_row["page_id"], job_row["title"], job_row["parent_id"],
             job_row["ordinal"], job_row["kind"], job_row["module"],
             job_row["sheet"], job_row["card_kind"], job_row["path"],
             job_row["prompt"], job_row["source_files"], job_row["article_type"],
             job_row["slug"], job_row["objective"], job_row["modules"],
             job_row["summary"], job_row["key_topics"], content,
             config.sha256_bytes(content.encode()), run_id, now_iso(),
             job_row["style"], job_row["scope"], job_row["required_sections"],
             job_row["title_check"], job_row["pack_key"]))

    def published_partitions(self, locale: str) -> list:
        """r9 #1: 同 locale 下有已发布行的分区 id 列表 —— 发布树的破坏性
        清扫(腾位旧路 / --prune / 孤儿 _module.yaml)必须避开它们的文件。
        树按 locale 共享、不按 (branch, locale) 隔离: main 分支的 finish 曾
        unlink 掉 dev 分区仍声称已发布的页面与模块元数据, 行与文件树静默
        分叉。只取有发布行的分区(纯排队过的死分区不占树)。"""
        rows = self.conn.execute(
            "SELECT DISTINCT p.id FROM partition p WHERE p.locale=? AND "
            "EXISTS(SELECT 1 FROM page WHERE partition_id=p.id) ORDER BY p.id",
            (locale,)).fetchall()
        return [r["id"] for r in rows]

    def published_pages(self, pid: int):
        return self.conn.execute(
            "SELECT * FROM page WHERE partition_id=? "
            "ORDER BY CASE parent_id WHEN '' THEN 0 ELSE 1 END, ordinal, page_id",
            (pid,)).fetchall()

    def published_pages_in(self, pid: int, page_ids: list) -> list:
        """按 id 集合取发布行(c050: 改名级联曾对每个后代各发一条 SELECT,
        顶层页改名 = 数百次顺序查询 + 逐行拖整页稿体)。"""
        ids = [str(i) for i in page_ids if i]
        if not ids:
            return []
        ph = ",".join("?" * len(ids))
        return self.conn.execute(
            f"SELECT * FROM page WHERE partition_id=? AND page_id IN ({ph})",
            (pid, *ids)).fetchall()

    def set_page_style(self, pid: int, page_id: str, style: str) -> None:
        """重盖章已发布行的 style(c005: update 的 style-drift 对过检行收敛)。"""
        self.conn.execute(
            "UPDATE page SET style=? WHERE partition_id=? AND page_id=?",
            (style, pid, page_id))

    def published_paths(self, pid: int) -> set:
        """只要路径集合(手工 write 的链接改写等轻消费方 —— 全列 SELECT *
        曾为每个文件名拖出整库稿体)。"""
        rows = self.conn.execute(
            "SELECT path FROM page WHERE partition_id=?", (pid,)).fetchall()
        return {r["path"] for r in rows}

    def published_ids(self, pid: int) -> set:
        """只要 id 集合(begin --missing 的已发布判定 —— published_pages
        曾为建一个 id 集合拖出整库稿体)。"""
        rows = self.conn.execute(
            "SELECT page_id FROM page WHERE partition_id=?", (pid,)).fetchall()
        return {r["page_id"] for r in rows}

    def published_styles(self, pid: int) -> dict:
        """只要 id→盖章风格(validate --content 的行戳表 —— published_pages
        曾为建这张表拖出整库稿体)。"""
        rows = self.conn.execute(
            "SELECT page_id, style FROM page WHERE partition_id=?",
            (pid,)).fetchall()
        return {r["page_id"]: str(r["style"] or "") for r in rows}

    def published_kind_counts(self, pid: int) -> dict:
        rows = self.conn.execute(
            "SELECT kind, COUNT(*) AS n FROM page WHERE partition_id=? "
            "GROUP BY kind", (pid,)).fetchall()
        return {r["kind"]: r["n"] for r in rows}

    def published_page(self, pid: int, page_id: str):
        return self.conn.execute(
            "SELECT * FROM page WHERE partition_id=? AND page_id=?",
            (pid, page_id)).fetchone()

    def save_page_content(self, pid: int, page_id: str, content: str) -> None:
        """page.content 落库唯一入口(哈希/时间戳封装)—— write/export/reconcile
        三处曾各自复制粘贴裸 UPDATE, 漏改一处即产生 content_hash 永久漂移。"""
        self.conn.execute(
            "UPDATE page SET content=?, content_hash=?, updated_at=? "
            "WHERE partition_id=? AND page_id=?",
            (content, config.sha256_bytes(content.encode()), now_iso(),
             pid, page_id))

    def unpublish_pages(self, pid: int, keep_ids: list) -> None:
        self.begin()
        try:
            if not keep_ids:
                self.conn.execute("DELETE FROM page WHERE partition_id=?", (pid,))
            else:
                marks = ",".join("?" for _ in keep_ids)
                self.conn.execute(
                    f"DELETE FROM page WHERE partition_id=? AND page_id NOT IN ({marks})",
                    (pid, *keep_ids))
            self.commit()
        except Exception:
            self.rollback()
            raise

    def unpublish_page(self, pid: int, page_id: str) -> None:
        """删单行(cmd_delete 用)。注意 unpublish_pages 的入参是**保留**
        名单 —— 单页删除曾误传 [page_id], 语义反转为"删掉其余全部行",
        一次 delete 只剩被删的那行在库里。"""
        self.conn.execute(
            "DELETE FROM page WHERE partition_id=? AND page_id=?",
            (pid, page_id))

    # -- modules ---------------------------------------------------------------
    def publish_modules(self, pid: int, modules: list) -> None:
        self.begin()
        try:
            self.conn.execute("DELETE FROM module WHERE partition_id=?", (pid,))
            ts = now_iso()
            for m in modules:
                self.conn.execute(
                    "INSERT INTO module(partition_id,module_id,title,dir,scope,"
                    "depends_on,related_to,parent_id,path,notes,module_type,skeleton,"
                    "evidence,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, m.get("id", ""), m.get("title", ""), m.get("dir", ""),
                     json.dumps(m.get("scope", []), ensure_ascii=False),
                     json.dumps(m.get("depends_on", []), ensure_ascii=False),
                     json.dumps(m.get("related_to", []), ensure_ascii=False),
                     m.get("parent", ""), m.get("path", m.get("dir", "")),
                     m.get("notes", ""), m.get("module_type", "real"),
                     1 if m.get("skeleton") else 0,
                     json.dumps(m.get("evidence", {}), ensure_ascii=False), ts))
            self.commit()
        except Exception:
            self.rollback()
            raise

    def modules(self, pid: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM module WHERE partition_id=? ORDER BY module_id",
            (pid,)).fetchall()
        return [dict(r) for r in rows]

    # -- file hashes ----------------------------------------------------------
    def upsert_file_hashes(self, pid: int, entries: dict) -> None:
        """只写给出的行(手工 write 刷基线用)—— 全表删写曾让单页修正
        产生 10k 行 churn, 快照基线本身不动。

        P25: 整批单事务 —— 连接是 isolation_level=None, 裸 executemany 逐句
        自动提交, 刷新中途崩溃会留半更新基线(下次 update 对同一次逻辑编辑
        混报 stale/clean)。"""
        if not entries:
            return
        self.begin()
        try:
            self.conn.executemany(
                "INSERT OR REPLACE INTO file_hash(partition_id,path,sha256,size,mtime) "
                "VALUES(?,?,?,?,?)",
                [(pid, p, e["sha256"], e["size"], e["mtime"])
                 for p, e in entries.items()])
            self.commit()
        except Exception:
            self.rollback()
            raise

    def delete_file_hashes(self, pid: int, paths) -> None:
        paths = list(paths)
        if not paths:
            return
        marks = ",".join("?" for _ in paths)
        self.conn.execute(
            f"DELETE FROM file_hash WHERE partition_id=? AND path IN ({marks})",
            (pid, *paths))

    def file_hashes(self, pid: int) -> dict:
        rows = self.conn.execute(
            "SELECT path,sha256,size,mtime FROM file_hash WHERE partition_id=?",
            (pid,)).fetchall()
        return {r["path"]: {"sha256": r["sha256"], "size": r["size"],
                            "mtime": r["mtime"]} for r in rows}

    # -- glossary(活术语表) ----------------------------------------------------
    def glossary_add_terms(self, pid: int, terms: list, source_page_id: str = "") -> None:
        # r7 #56: 整批单事务(P25 批式同款)—— 每术语一条自动提交曾把
        # ~10 次 fsync 叠进 submit 热路径
        rows = [(pid, str(t).strip(), "", source_page_id, now_iso())
                for t in terms if str(t).strip()]
        if not rows:
            return
        self.begin()
        try:
            self.conn.executemany(
                "INSERT INTO glossary(partition_id,term,definition,source_page_id,"
                "updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(partition_id,term) DO UPDATE SET "
                "source_page_id=excluded.source_page_id, updated_at=excluded.updated_at",
                rows)
            self.commit()
        except BaseException:
            self.rollback()
            raise

    def glossary_all(self, pid: int) -> list:
        rows = self.conn.execute(
            "SELECT term,definition,source_page_id FROM glossary "
            "WHERE partition_id=? ORDER BY term", (pid,)).fetchall()
        return [dict(r) for r in rows]

    # -- reconcile(D7/D22 队列) -------------------------------------------------
    def reconcile_add(self, pid: int, kind: str, payload: dict,
                      run_id: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO reconcile(partition_id,run_id,kind,payload,state,created_at) "
            "VALUES(?,?,?,?, 'pending', ?)",
            (pid, run_id, kind, json.dumps(payload, ensure_ascii=False), now_iso()))
        return cur.lastrowid

    def reconcile_pending(self, pid: int) -> list:
        """待处理视图(只读, status 也走这里): pending 行 + 被已终止的 run
        消费却没发布的卡片冲突行(见 _reconcile_unpublished)。"""
        rows = self.conn.execute(
            "SELECT * FROM reconcile WHERE partition_id=? AND state='pending' "
            "ORDER BY id", (pid,)).fetchall()
        out = [dict(r) for r in rows] + self._reconcile_unpublished(pid)
        out.sort(key=lambda r: r["id"])
        return out

    def reconcile_resolve(self, rid: int, state: str) -> None:
        self.conn.execute(
            "UPDATE reconcile SET state=?, resolved_at=? WHERE id=?",
            (state, now_iso(), rid))

    def reconcile_set_run(self, consumed: list, run_id: str) -> None:
        """卡片冲突记录排进 run 时记下这个 run: [(记录 id, payload)] →
        payload.rewrite_run(见 _reconcile_unpublished)。run_id 列仍是"上报
        它的 run", 含义不动 —— 升级前已 applied 的旧记录没有这个键, 不会被
        误当成"消费它的 run 死了"而重开。"""
        self.conn.executemany(
            "UPDATE reconcile SET payload=? WHERE id=?",
            [(json.dumps({**payload, "rewrite_run": run_id}, ensure_ascii=False),
              rid) for rid, payload in consumed])

    def _reconcile_unpublished(self, pid: int) -> list:
        """r11 #4 卡片冲突记录的后路(只读): 记录排队时即置 applied; 那个 run
        已终止却没发布这张卡(被 cancel / 该卡 job 失败或跳过)时, 记录视同
        pending。活动中的 run 不动(等它收尾); COMPLETED = 全部卡已发布;
        PARTLY_COMPLETED 逐卡看 job 是否 completed。"""
        rows = self.conn.execute(
            "SELECT * FROM reconcile WHERE partition_id=? AND state='applied' "
            "AND kind='card_conflict'", (pid,)).fetchall()
        out: list = []
        seen: dict = {}       # run id → (状态, {(page_id, title)} 已 completed)
        for r in rows:
            try:
                payload = json.loads(r["payload"] or "{}")
            except ValueError:
                continue
            run_id = str(payload.get("rewrite_run") or "") \
                if isinstance(payload, dict) else ""
            if not run_id:
                continue
            if run_id not in seen:
                seen[run_id] = (
                    self.run_state(run_id) or "",
                    {(str(j["page_id"]), str(j["title"] or ""))
                     for j in self.conn.execute(
                         "SELECT page_id, title FROM page_job "
                         "WHERE run_id=? AND state='completed'",
                         (run_id,)).fetchall()})
            state, done = seen[run_id]
            if state in config.ACTIVE_RUN_STATES or state == "COMPLETED":
                continue
            name = str(payload.get("card") or "")
            if state == "PARTLY_COMPLETED" \
                    and any(name and name in pair for pair in done):
                continue
            out.append(dict(r))
        return out
