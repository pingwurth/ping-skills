"""发布层: DB → 文件树 + 知识层 + 索引 + Qoder 形元数据。

移植 qwiki _write_page_files/_write_indexes/compose_export_content(3487-3763)
+ repowiki render_artifacts 的 uuid5 ID/wiki_overview/wiki_readme/
generation-state/D19 守卫, 并修复两个 qwiki 缺陷:
  - bug18: finish 期相对链接规范化(writer 两类系统性错误 + 双重编码空格)
  - bug e: file_to_db 导入时剥掉注入的 <cite>/## 目录(qwiki 曾原样吞进 DB)

注入物只存在于导出文件, 永不写回 page.content(bug10 自毒防线)。
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid

from . import config, i18n
from .config import Ctx, now_iso
from .db import PAGE_META_COLS
from .planner import module_dir_name
from .util import (as_int, atomic_write, baseline_sha, CJK_RE, json_list,
                   posix, die, info, join_confined)
from .yamlite import yaml_dump

NAMESPACE = uuid.UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")  # uuid.NAMESPACE_URL


def _uuid5(path: str, repo: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"repowiki:{repo}#{path}"))


def _md_anchor(text: str) -> str:
    t = str(text).strip().lower()
    t = re.sub(rf"[^\w{CJK_RE.pattern[1:-1]}\s-]", "", t)
    return re.sub(r"\s+", "-", t)


# --------------------------------------------------------------------------- #
# 链接规范化(qwiki bug18: writer 两类系统性相对链接错 + 双重编码空格)
# --------------------------------------------------------------------------- #

# r7 #44: 目标段容忍一层嵌套括号 —— safe_filename 保留括号, 标题
# '支付(核心)' 派生的路径含 '('')', [^)]+ 曾在首 ')' 处截断(链接不
# 改写不校验, 坏链零警告出厂)。
# r8 #45: 形态抽成构造器单一来源 —— gates 的校验器正则曾手抄同款技巧,
# 仅靠"同口径"注释保持同步, 下次目标形态演进漏一边即发布器改写/校验器
# 报错两判; cls 是普通字符类(校验器用 [^()#] —— 锚点切分归它自己)
def paren_tolerant_target(cls: str) -> str:
    return rf"{cls}*(?:\([^()]*\))*{cls}*"


LINK_RE = re.compile(
    r"\[([^\]]*)\]\((" + paren_tolerant_target(r"[^()]") + r")\)")

# "非导航链接"跳过前缀 —— 内链改写(normalize_links)与校验(validate_content
# 的 links/internal)共用的单一来源: 两套检测器曾各持一份 lookahead/startswith,
# 邮箱链接 `(mailto:x@example.md)` 发布器原样保留、校验器报硬错, 同一链接
# 两个相反判定。
# r8 #33: http 家族带_scheme 分隔(http:// https://)—— 裸 'http' 前缀曾把
# http-client.md/http2-guide.md 整族相对 .md 目标挡在断链检查与改写之外
LINK_SKIP_PREFIXES = ("file://", "http://", "https://", "#", "mailto:")

# r9 #62: normalize_links 的 basename 索引单槽缓存 (路径集签名, 索引)
_BY_NAME_CACHE = (None, {})


def row_module(m) -> dict:
    """DB module 行 → 计划模块形态(r8 #41 单一属主): repowiki metadata/
    optimized_catalog/submit 的 mod_titles 三处手抄曾各自漂移 —— submit
    版把 path 列映射成 dir, path≠dir 的模块提示标题静默丢失。"""
    return {"id": m.get("module_id"), "title": m.get("title"),
            "dir": m.get("dir"), "path": m.get("path", ""),
            "parent": m.get("parent_id", "")}


def normalize_links(content: str, page_path: str, all_paths: set,
                    renames: dict = None, renamed_only: bool = False) -> tuple:
    from . import gates   # _md_href/split_fences(P61/P66 同源)
    """把内部 .md 相对链接改写为由页面真实位置出发的正确相对路径。

    writer 的两类系统错误(ping 实跑):
      1. 漏掉一级父目录(在 子页 写 父兄弟.md 应为 ../父兄弟.md)
      2. 深度 2 处漏 ../ 前缀
    另外处理 %2520 双重编码空格(qwiki bug18 第三案)与 `页.md#锚点` 形式
    (锚点保留, 路径部分照常解析改写 —— 曾整类不改写)。返回 (content, n_fixed)。

    代码栅栏内不改写(示例链接是内容, 不是导航); 重建从捕获组拼装 ——
    曾用 label.replace 搜原始串, %2520 修复计数+1 而内容纹丝不动。

    renamed_only=True(D22 改名跟进改写草稿/盘上文本): 只动"靠 renames
    才解析得到"的链接, 其余一律原样 —— 不重合成, 手改内容的其他部分不碰。"""
    page_dir = os.path.dirname(page_path)
    # 裸文件名兜底只在**全树唯一**时启用: 跨子树同名(架构/部署.md 与
    # 运维/部署.md 合法共存 —— 只有同父同名被 validate 拦)曾折叠成一条,
    # 断链被静默改写到错误子树的页, validate 还查不出来(目标确实存在)
    # r9 #62: 索引按全路径集单槽记忆 —— 每页合成曾各重建一遍(P 页树 =
    # P×O(P) 次 basename 工作, 冷缓存 finish 与 validate --fix 页页白付)
    # 键用 frozenset(集合相等语义与原 sorted 元组一致): 排序元组是每页
    # 一次 O(P log P), P 页 finish 累加成 O(P² log P)
    global _BY_NAME_CACHE
    _sig = frozenset(all_paths)
    if _BY_NAME_CACHE[0] != _sig:
        _idx: dict = {}
        for p in all_paths:
            if p.endswith(".md"):
                _idx.setdefault(os.path.basename(p)[:-3], []).append(p)
        _BY_NAME_CACHE = (_sig, _idx)
    by_name = _BY_NAME_CACHE[1]
    # r11 #2: 改名映射按旧 basename 兜底 —— writer 常写的裸文件名/错相对
    # 前缀链接解析出的 cand 不等于旧全路径, 而 by_name 里旧名已消失, 死链
    # 曾原样留着。排在正常解析之后: 只多解析"原来解析不到"的链接(旧树里
    # 另有同名页时仍按原样解析到它); 旧 basename 在本批改名里唯一才认
    by_old: dict = {}
    for _old, _new in (renames or {}).items():
        by_old.setdefault(os.path.basename(_old)[:-3], []).append(_new)
    fixed = 0

    def repl(m):
        nonlocal fixed
        text, raw = m.group(1), m.group(2)
        if raw.startswith(LINK_SKIP_PREFIXES):
            return m.group(0)
        orig = raw
        if "%2520" in raw:
            raw = raw.replace("%2520", "%20")
        path_part, _, anchor = raw.partition("#")
        # r9 #42: %20 形态先解码再解引用(引用发射侧统一 %20 编码)——
        # 子页回写 '%20 标题.md' 曾既不在 all_paths 也不在 by_name, 不被
        # 识别也不被改写; validate --content 却按解码口径硬错
        from urllib.parse import unquote
        lookup = unquote(path_part)
        if not lookup.endswith(".md"):
            if renamed_only:
                return m.group(0)
            if raw != orig:
                fixed += 1
                return f"[{text}]({raw})"
            return m.group(0)
        # 解引用 writer 的(可能错的)相对路径, 找目标标题
        cand = posix(os.path.normpath(os.path.join(page_dir, lookup)))
        name = os.path.basename(lookup)[:-3]
        target = via_rename = None
        if cand in all_paths:
            target = cand
        elif renames and cand in renames:
            # 改名跟进(D22): 目标已搬到别处 —— 按旧标题名在 by_name 里已
            # 解析不到, 只有改名映射知道它去了哪
            target = via_rename = renames[cand]
        elif len(by_name.get(name, [])) == 1:
            target = by_name[name][0]
        elif renames and len(by_old.get(name, [])) == 1:
            target = via_rename = by_old[name][0]
        if renamed_only and not via_rename:
            return m.group(0)     # 不是靠改名映射解析到的: 不动
        if not target:
            return f"[{text}]({raw})" if raw != orig else m.group(0)
        rel = posix(os.path.relpath(target, page_dir or "."))
        # P66: 空格编码走 gates._md_href(与全部 file:// 引用链接同源; 两套
        # 编码器 + 一次性 %2520 修补是三个必须同步的漂移点)
        rel = gates._md_href(rel) + (f"#{anchor}" if anchor else "")
        if rel == orig and raw == orig:
            return m.group(0)
        fixed += 1
        return f"[{text}]({rel})"

    # 只在代码栅栏之外改写(P61: 共用切分器)
    parts = gates.split_fences(content)
    out = "".join(p if p.startswith("```") else LINK_RE.sub(repl, p)
                  for p in parts)
    return out, fixed


# --------------------------------------------------------------------------- #
# 导出内容合成(legacy 注入; DB 恒存原文)
# --------------------------------------------------------------------------- #

def export_injects(ctx: Ctx, style: str, plan: dict = None) -> bool:
    """导出层是否注入 <cite>/编号目录 —— 注入侧与剥除侧共用的唯一判定。

    条件: preset 的 export=='legacy'(concise)且生效 export_style=='legacy'
    (plan 级 > config 级; current = 作者自管注入物)。file_to_db 吸收手改
    文件与 validate --content 复检前的剥除必须同判 —— 曾两侧各判一半
    (compose 看两键、file_to_db 只看 preset), concise + export_style:
    current 下注入层从不注入, 作者手写的 cite/目录被当注入物永久剥除。"""
    from .styles import preset
    export_style = ((plan or {}).get("export_style")
                    or ctx.config.get("export_style", "legacy"))
    return preset(style)["export"] == "legacy" and export_style == "legacy"


def _toc_insert_pos(content: str):
    """编号目录的注入位: 正文里首个 `</cite>`(cite 块之后), 否则正文首个
    H1 —— 栅栏感知(P61 同族): 栅栏内的示例 `</cite>` / '# 注释' 不是注入
    位, 曾把编号目录注进示例代码里把栅栏劈开出厂。无正文命中返回 None。"""
    from . import gates as _g
    for pattern in (r"</cite>\s*", r"(?m)^# .*$"):
        offset = 0
        for seg in _g.split_fences(content):
            if not seg.startswith("```"):
                m = re.search(pattern, seg)
                if m:
                    return offset + m.end()
            offset += len(seg)
    return None


def compose_export_content(ctx: Ctx, p, style: str, all_paths: set,
                           plan: dict = None, renames: dict = None) -> tuple:
    """(content, link_fixes): 页面按风格注入 <cite>/目录 并规范化内链。

    renames= {旧路径: 新路径} 交给 normalize_links 做改名跟进(D22 和解用;
    发布路径 renames=None)。
    链接规范化与 D23 差一钳位对**所有 kind** 生效(卡/sheet 同样有引用与
    内链; 曾对非 page 早退, 而 finish 又对该类错误全抑制 —— 坏锚点照发,
    同一引用在页面却被钳位)。注入物(<cite>/目录)仍仅限 page。
    concise/legacy: 注入 cite 块 + 编号目录(Qoder 导出口径)。
    deep: 原文照发(writer 自带 cite 块)。
    export_style 优先级: plan 级 `export_style`(人工编辑面) > config.json。"""
    from . import gates
    content = p["content"]
    content, n_links = normalize_links(content, p["path"], all_paths,
                                       renames=renames)
    # D23 差一钳位落在发布层(lining 对 citation/off-by-one 静默, 由这里收口;
    # 只改导出文件, DB 仍存 writer 原稿)
    content, n_clamp = gates.fix_off_by_one(content, ctx.repo)
    n_links += n_clamp
    # r7 #23: kind 容错 —— 无 kind 键的合法计划页(validate_plan 用
    # .get('kind','page') 放行)曾让 validate --content --fix 在裸索引处
    # KeyError 崩掉。rowget 兼容 sqlite3.Row 与 dict 两种调用方
    if str(gates.rowget(p, "kind", "page") or "page") != "page":
        return content, n_links
    if not export_injects(ctx, style, plan):
        # 判定收敛到 export_injects(注入侧与剥除侧共用)—— 曾 compose 看
        # preset+export_style 两键而 file_to_db 只看 preset, current 模式
        # 下作者手写的 cite 块被导回时整块剥掉
        return content, n_links
    content = gates.rebuild_cite_block(content, ctx.repo, ctx.locale)
    # 目录标题集合单一来源(i18n.toc_titles, 与剥除正则同源)
    h2 = [m.group(1).strip() for m in gates.iter_h2(content)
          if m.group(1).strip() not in i18n.toc_titles()]
    if len(h2) >= 3:
        toc = ["## " + i18n.toc_title(ctx.locale)] + \
            [f"{i}. [{h}](#{_md_anchor(h)})" for i, h in enumerate(h2, 1)]
        # 旧目录节的剥除同样栅栏感知: 裸 TOC_SECTION_RE 在未剥栅栏的原文
        # 上跑, 示例代码里的 '## 目录' 连同栅栏闭合符到下一个真实 '## '
        # 整段被删 —— 发布文件带着未闭合栅栏出厂, 且 DB 存原文, 每次
        # finish 确定性重复损毁
        content = "".join(
            seg if seg.startswith("```") else i18n.TOC_SECTION_RE.sub("", seg)
            for seg in gates.split_fences(content))
        # 手写 '## 目录' 节内自带的 <cite>(concise 下仅警告, 合法)会随节
        # 一起被剥掉 —— 再补一次重建保证注入点存在(常态下 cite 未随节
        # 走, 这里是幂等 no-op)
        content = gates.rebuild_cite_block(content, ctx.repo, ctx.locale)
        pos = _toc_insert_pos(content)
        if pos is not None:
            content = (content[:pos].rstrip("\n") + "\n\n" + "\n".join(toc)
                       + "\n\n" + content[pos:].lstrip("\n"))
    return content, n_links


def _strip_injected(content: str) -> str:
    """file_to_db 导入前剥掉导出层注入物(qwiki bug e 修复)。
    剥除正则/范围与注入侧共用一份(gates.strip_injected_layers + i18n)。"""
    from .gates import strip_injected_layers
    return strip_injected_layers(content).strip() + "\n"


# --------------------------------------------------------------------------- #
# 发布主流程
# --------------------------------------------------------------------------- #

def _d19_guard(ctx: Ctx, yes: bool) -> None:
    """D19: 可疑的新根(一次要造 >1 级缺失目录)停下来确认 —— `clalude`
    typo 实跑曾凭空调出一棵 wiki 树。合法新根的目录骨架由 init/begin/
    update 落位(Ctx.ensure_publish_tree, P1): 全新 workspace 的首次 finish
    不再需要 --yes; 守卫只对骨架之外的多级缺失(根漂移/手删目录/typo)
    触发, 确认用 --yes。"""
    for sub in (os.path.join(ctx.locale, "content"), os.path.join("knowledge", ctx.locale)):
        target = os.path.join(ctx.root, sub)
        if os.path.exists(target):
            continue
        probe = target
        missing = 0
        while not os.path.exists(probe):
            missing += 1
            probe = os.path.dirname(probe)
        if missing > 1 and not yes:
            die(f"新发布根将创建 {missing} 级缺失目录({target}) —— 像路径 "
                "typo(D19); 确认无误加 --yes", config.EXIT_PRECOND)


def publish_run(ctx: Ctx, run, plan: dict, style: str, prune=False,
                yes=False, jobs=None) -> list:
    """发布: completed jobs + 计划内未动的已发布项(kept 规则), 落文件树。

    kept 语义(qwiki): 已发布 ∩ 计划 − 本次 run 重跑**完成**的项 → 原样重
    发布; 重跑失败/跳过的项保留上一版好稿(重写失败绝不连坐删除已发布内容);
    树位置在计划里变了的项(catalog 漂移, 含卡片改名)按新 plan 重算路径 ——
    零 LLM 移动。prune=False 只清理本引擎自己腾出的旧路径(移动/下架);
    True 才全量清扫计划外孤儿 .md(用户手放的笔记默认保留)。
    jobs= 调用方已读的整队行直传(finish 曾数秒内 SELECT * 整队读两遍)。
    返回 (needs_review, pages): needs_review=落盘失败条目; pages=发布后
    的全量行(调用方 finish 的计数/快照直接复用, 不再各自重查)。"""
    from .planner import (card_path_for, page_path_for, plan_cards,
                          plan_modules, plan_pages)
    part = ctx.partition()
    pid = part["id"]
    _d19_guard(ctx, yes)
    jobs = list(jobs) if jobs is not None else ctx.db.jobs(run["id"])

    pages_plan = plan_pages(plan)
    cards_plan = plan_cards(plan)
    modules_plan = plan_modules(plan)
    plan_ids = {str(p.get("id")) for p in pages_plan} | \
        {str(c.get("id")) for c in cards_plan}
    plan_by_id = {str(p.get("id")): p for p in pages_plan}
    # 卡片也进 plan_by_id: kept 重发布要按 plan 重算卡片路径(改名才能落地)
    plan_by_id.update({str(c.get("id")): c for c in cards_plan})
    mods_by_id = {m.get("id"): m for m in modules_plan}
    completed_ids = {j["page_id"] for j in jobs if j["state"] == "completed"}

    # 发布前已发布行只取一次(old_paths + kept 循环共用; 曾各自全表
    # SELECT *, 一次 finish 白拖整库稿体 5 遍)
    existing = list(ctx.db.published_pages(pid))
    # 旧路径集合(发布前) —— 默认只清理这些里不再保留的文件
    old_paths = {os.path.normpath(os.path.join(ctx.root, p["path"]))
                 for p in existing if p["path"]}
    # r9 #1: 跨分区保护 —— 发布树按 locale 共享、不按 (branch, locale)
    # 隔离: 本分区腾出的旧路/--prune 清扫若删掉同 locale 其他分支分区
    # 仍发布着的文件(两分支同仓同名标题很常见), 对方 page 行仍声称已
    # 发布, 行与文件树静默分叉。删除性操作只碰无人认领的文件;
    # _index.yaml/repowiki-metadata.json 仍是"最后 finish 者口径"(树共享
    # 的既定设计, 对方下次 finish 自愈), 这里只修不可逆的删除。
    _others: set = set()
    _pub_db = getattr(ctx, "db", None)   # 单测桩 ctx 可不带 db
    if _pub_db is not None:
        for _opid in _pub_db.published_partitions(ctx.locale):
            if _opid == pid:
                continue
            # 只要路径: 轻消费方走 published_paths(全列 published_pages 为
            # 每个文件名拖出对方分区的整库稿体, 1 页增量 finish 也照付)
            _others.update(os.path.normpath(os.path.join(ctx.root, _pth))
                           for _pth in _pub_db.published_paths(_opid) if _pth)

    kept_ids = []
    # F36: 两个重发布循环 + 下架 + 模块同步包进单个 BEGIN IMMEDIATE ——
    # 旧路在 autocommit 连接上每行一条 INSERT OR REPLACE, 稳态 finish(只
    # 触及几页)也对全库各行各发一个 fsync 写事务, 并发 next/submit 的写锁
    # 竞争成倍放大; 循环不触及 leases/claim token, 包事务零语义风险。
    # 未变行(落库列逐列相等)跳写 —— 与文件树侧"先比后写"的 r4 #72 修复
    # 同口径对齐。
    existing_by_id = {p["page_id"]: p for p in existing}
    ctx.db.begin()
    try:
        # 1) kept: 计划内、本次 run 未重跑完成的已发布项(目录漂移项重算路径)
        for p in existing:
            if p["page_id"] in completed_ids or p["page_id"] not in plan_ids:
                continue
            item = plan_by_id.get(p["page_id"])
            row = dict(p)
            if item is not None:
                merged = dict(item)
                merged["kind"] = item.get("kind", p["kind"])
                if config.is_card_kind(p["kind"]) or \
                        config.is_card_kind(merged.get("kind")):
                    row["path"] = posix(card_path_for(merged, ctx.locale))
                else:
                    row["path"] = posix(page_path_for(pages_plan, merged,
                                                      ctx.locale, mods_by_id))
                # kept 合并曾只搬 title/parent/ordinal/path —— plan 改了
                # type/slug/module/kind 而 DB 行保持旧值: snapshot.check_item
                # 按 type/slug 对账, update 每轮重标 catalog_changed 却每轮
                # 合并不进去, 0-job INCREMENT 死循环。目录字段随 plan 全量
                # 同步(kind 归一到行形态, 与 queue_jobs 同规)
                if config.is_card_kind(merged.get("kind")):
                    row["kind"] = "card"
                    row["card_kind"] = str(merged.get("card_kind")
                                           or merged.get("kind"))
                else:
                    row["kind"] = str(merged.get("kind") or "page")
                    row["card_kind"] = str(merged.get("card_kind") or "")
                # r7 #7: 缺键/空值统一视为根(与 check_item 的 after 侧
                # `str(item.get('parent') or '')` 同口径) —— 曾 .get 默认
                # 回落旧父: 删 parent: 行提升顶层的合法手编被写回旧父 id
                # 而 path 按无父重算, 行成"顶层路径+旧父"的自相矛盾态,
                # 每轮 update 再报 catalog_changed(0-job 死循环)
                row["parent_id"] = str(item.get("parent") or "")
                # 显式 `ordinal:` 空值(None)会击穿 .get 默认 —— begin 的
                # ordinal 守卫只在排队前跑, finish 重读手编 plan 后曾
                # int(None) 裸崩在 LINING 中途; as_int 是本 crash 类的统一
                # 容错(同族: lease_minutes/limbs 解码)
                # r7 #67: 卡的默认序数与 queue_jobs 同规(950)—— kept 曾
                # 回落行值, 同一张卡按 run 来源显示不同序数
                row["ordinal"] = as_int(
                    item.get("ordinal"),
                    950 if config.is_card_kind(merged.get("kind"))
                    else p["ordinal"])
                # r8 #37: `or` 归一显式空 title: —— str(item.get(..., 默认))
                # 的默认只在**缺键**时生效, None 值写出字面量 'None', 而
                # path 侧 safe_filename(None)='untitled', 行成自相矛盾态
                row["title"] = str(item.get("title") or p["title"])
                row["module"] = str(item.get("module") or "")
                row["sheet"] = str(item.get("sheet") or "")
                # r9 #46: 双拼写读取走 config.article_type_of 单一属主
                row["article_type"] = config.article_type_of(item)
                row["slug"] = str(item.get("slug") or "")
                # 对账字段全量同步(snapshot.check_item 比较的 9 字段一个
                # 不缺): objective/modules/required_sections/pack_key 曾
                # "比而不合" —— update 标 catalog_changed 排 0-job
                # INCREMENT, finish 的 kept 合并不写这四个字段, page 行保持
                # 旧值, 下轮 update 又 catalog_changed, 手编永不出循环
                row["objective"] = str(merged.get("objective") or "")
                row["modules"] = json.dumps(merged.get("modules") or [],
                                            ensure_ascii=False)
                row["required_sections"] = json.dumps(
                    merged.get("required_sections") or [], ensure_ascii=False)
                row["pack_key"] = str(merged.get("pack_key") or "")
                # r7 #6 收尾: 声明源也随 plan 同步(编码与 queue_jobs 同规)
                # —— 被跳过/失败的项走 kept 时行曾保持旧声明, 而对账
                # (sources_redeclared)已按新计划触发, 不同步则每轮 update
                # 重报 stale 且跟踪集永不换新。
                # r8 #6/#38: 键存在语义(显式 [] 是清空声明, `or` 回退旧行值
                # 会重开 sources_redeclared 循环); 旧行列解码走 json_list
                # —— 裸 json.loads 对 'null'/非 JSON 旧值正是 :768 记录过
                # 的 footgun(None 写回 "null", 非 JSON 值打死整个 finish)
                _sf = merged.get("source_files")
                if _sf is None:
                    _sf = json_list(p["source_files"])
                row["source_files"] = json.dumps(_sf, ensure_ascii=False)
                _sc = merged.get("scope")
                if _sc is None:
                    _sc = json_list(p["scope"])
                row["scope"] = json.dumps(_sc, ensure_ascii=False)
            new_row = _row_like(row)
            if _republish_changed(p, new_row, p["content"]):
                ctx.db.publish_page(pid, new_row, p["content"], run["id"])
            kept_ids.append(p["page_id"])
        # 2) completed jobs → page 表
        for j in jobs:
            if j["state"] != "completed":
                continue
            old = existing_by_id.get(j["page_id"])
            if old is None or _republish_changed(old, j, j["content"]):
                ctx.db.publish_page(pid, j, j["content"], run["id"])
            kept_ids.append(j["page_id"])
        ctx.db.unpublish_pages(pid, kept_ids)
        ctx.db.publish_modules(pid, modules_plan)
        ctx.db.commit()
    except BaseException:
        ctx.db.rollback()
        raise

    modules = ctx.db.modules(pid)
    pages = list(ctx.db.published_pages(pid))
    # 同路径碰撞最后一道闸: 行路径汇合(手编 plan 未走 assign_paths 拦截 /
    # 卡片改名与已有页同名)时, 下方逐行写文件是后写静默覆盖先写 —— 宁可
    # 中止发布也不静默丢一页
    seen_path: dict = {}
    # r9 #44: 大小写不敏感的第二维度(assign_paths/validate 同判)—— 仅
    # 大小写不同的路径在不敏感文件系统上是同一物理文件, 后写静默覆盖
    seen_ci: dict = {}
    for p in pages:
        key = str(p["path"] or "")
        if not key:
            continue
        if key in seen_path and seen_path[key] != p["page_id"]:
            die(f"发布中止: 页 {seen_path[key]!r} 与 {p['page_id']!r} 同路径"
                f" {key!r} — 后写会静默覆盖先写, 改其一标题后再 finish",
                config.EXIT_GATE)
        ck = key.casefold()
        if ck in seen_ci and seen_ci[ck] != p["page_id"]:
            die(f"发布中止: 页 {seen_ci[ck]!r} 与 {p['page_id']!r} 路径仅"
                f"大小写不同({key!r}) — 大小写不敏感文件系统上后写静默覆盖"
                "先写, 改其一标题", config.EXIT_GATE)
        seen_path[key] = p["page_id"]
        seen_ci[ck] = p["page_id"]
    all_paths = {p["path"] for p in pages}

    written = link_fixes = 0
    # P71: 合成短路缓存 —— 合成输入(page_id/内容哈希/风格/路径/全路径集
    # 签名/commit/文件 mtime)与上次落盘完全一致时, 跳过 normalize+钳位+
    # 引用块重建的整段工作(每次 finish 曾对全部已发布页重组, 3 页增量也
    # 白付 ~132 页的正则与 stat)。任一输入变化(key 不匹配)即回退全量合成,
    # 引用钳位随仓库演化的自愈语义不变; 缓存本身走原子写。
    # r9 #58: 哈希入口统一 config.sha256_bytes(第四处本地 hashlib 曾脱离
    # 引擎级哈希约定的演进, 如 themes 的 md5 FIPS 标志)
    _paths_sig = config.sha256_bytes(
        "\n".join(sorted(all_paths)).encode("utf-8"))[:16]
    # r7 #69: run 级单一维度, 循环外求值一次(与 export_injects 同式)
    _export_style = str((plan or {}).get("export_style")
                        or ctx.config.get("export_style", "legacy"))
    _cache_path = os.path.join(ctx.root, "work", "compose-cache.json")
    try:
        with open(_cache_path, encoding="utf-8") as _fh:
            _cache = json.load(_fh)
        if not isinstance(_cache, dict):
            _cache = {}
    except (OSError, ValueError):
        _cache = {}
    # 合并而不是整体替换: 这个缓存文件是同一 root 下全部分区与 locale 共用
    # 的, 从空开始写只会留下本次 finish 那个分区的条目 —— 两个分支交替
    # finish 时对方每次都零命中, 对全树重付一遍合成。条目在使用时按完整键
    # + 文件 mtime 校验, 别的分区的残留无害; 只清掉本分区已不再发布的 id
    # r11 #19: 键带分区前缀 —— 同一 root 下各分区(locale、共用计划 id 的
    # 分支)的 page id 全同, 裸 id 记键时后跑者的 _own_ids 把先跑者的条目
    # 全部清掉, 互相永远零命中。无 ':' 的旧键(裸 page_id)永不再命中, 顺手清
    _own_ids = {f"{pid}:{p['page_id']}" for p in pages}
    _new_cache: dict = {k: v for k, v in _cache.items()
                        if ":" in k and k not in _own_ids}
    # r11 #13: commit/脏签名整轮只求一次 —— ctx.commit 对 git 失败不缓存
    # (r7 #13 刻意), 非 git 仓库上曾每页 fork 一次 git rev-parse
    _commit = str(ctx.commit or "")
    _dirty = ctx.dirty_signature()
    for p in pages:
        target = os.path.join(ctx.root, p["path"])
        _cid = f"{pid}:{p['page_id']}"
        # 合成按行自己的盖章风格(p['style'] > 调用方兜底)—— kept 行/旧 run
        # 行带着写入时的盖章, finish 曾按统一的当前风格合成, 换风格后旧页
        # 的注入层口径被翻转(行是 sqlite3.Row, 取键不用 .get)
        row_style = str(p["style"] or style)
        # 缓存键含生效 export_style(plan 级 > config 级, 与 export_injects
        # 同源读): 曾漏该维度 —— 切换 export_style 后未变页全部命中缓存
        # 继续供旧注入口径的文件, 后续 file_to_db 按新配置不剥, 注入物被
        # 吸进 page.content(bug10 防线被绕过; plan_hash 也不含它, update
        # 直接 noop 不给重合成机会)
        _key = [str(p["page_id"]), str(p["content_hash"] or ""), row_style,
                str(p["path"] or ""), _paths_sig, _commit,
                # r9 #43: 脏工作树签名 —— 未提交的源码行数改动曾保持缓存
                # 命中, #L 钳位按旧行数发布(干净树恒 "", 不扰动既有键)
                _dirty, _export_style]
        try:
            _st = os.stat(target)
            _ent = _cache.get(_cid)
            if isinstance(_ent, dict) and _ent.get("key") == _key \
                    and int(_st.st_mtime * 1000) == _ent.get("mtime"):
                _new_cache[_cid] = _ent
                continue
        except OSError:
            pass
        content, n = compose_export_content(ctx, p, row_style, all_paths,
                                            plan=plan)
        link_fixes += n
        # 先比后写(r4 #72): 3 页 INCREMENT 也曾对全树 ~180 份未变文件各做
        # 一遍 tmp+fsync+rename(每次 finish 数秒 + 写放大); 未变不落盘
        try:
            with open(target, encoding="utf-8") as fh:
                if fh.read() == content:
                    try:
                        _new_cache[_cid] = {
                            "key": _key,
                            "mtime": int(os.stat(target).st_mtime * 1000)}
                    except OSError:
                        pass
                    continue
        except (OSError, UnicodeDecodeError):
            pass
        atomic_write(target, content)
        written += 1
        try:
            _new_cache[_cid] = {
                "key": _key, "mtime": int(os.stat(target).st_mtime * 1000)}
        except OSError:
            pass
    atomic_write(_cache_path, json.dumps(_new_cache, ensure_ascii=False))
    keep_files = {os.path.normpath(os.path.join(ctx.root, p["path"]))
                  for p in pages if p["path"]}
    pruned = swept = 0
    # 默认: 只删本引擎自己腾出的旧路径(移动/下架), 计划外手放文件不动
    for fp in sorted(old_paths - keep_files - _others):
        if os.path.isfile(fp):
            os.unlink(fp)
            pruned += 1
    if prune:
        for base in (ctx.content_dir(), ctx.knowledge_dir()):
            if not os.path.isdir(base):
                continue
            for dirpath, _dirnames, filenames in os.walk(base):
                for fn in filenames:
                    if not fn.endswith(".md"):
                        continue   # 索引文件单独重写
                    fp = os.path.normpath(os.path.join(dirpath, fn))
                    if fp not in keep_files and fp not in _others:
                        os.unlink(fp)
                        swept += 1
    for base in (ctx.content_dir(), ctx.knowledge_dir()):
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, _fns in os.walk(base, topdown=False):
            for dn in dirnames:
                try:
                    os.rmdir(os.path.join(dirpath, dn))
                except OSError:
                    pass
    info(f"publish: {written} files ({pruned} moved-out pruned"
         + (f", {swept} orphans swept (--prune)" if prune else "")
         + f", {link_fixes} links normalized)")
    _write_indexes(ctx, part, pages, modules, run["id"])
    _write_generation_state(ctx, part, run, pages)
    needs_review = [p["page_id"] for p in pages if p["path"]
                    and not os.path.isfile(os.path.join(ctx.root, p["path"]))]
    return needs_review, pages


def _row_like(d: dict):
    """publish_page 读取 job 行的键; 从 page 行拷贝时补齐缺省。"""
    base = {
        "page_id": d.get("page_id"), "title": d.get("title"),
        "parent_id": d.get("parent_id", ""), "ordinal": d.get("ordinal", 0),
        "kind": d.get("kind", "page"), "module": d.get("module", ""),
        "sheet": d.get("sheet", ""), "card_kind": d.get("card_kind", ""),
        "path": d.get("path", ""), "prompt": d.get("prompt", ""),
        "source_files": d.get("source_files", "[]"),
        "article_type": d.get("article_type", ""), "slug": d.get("slug", ""),
        "objective": d.get("objective", ""), "modules": d.get("modules", "[]"),
        "summary": d.get("summary", ""), "key_topics": d.get("key_topics", "[]"),
        "style": d.get("style", ""), "scope": d.get("scope", "[]"),
        "required_sections": d.get("required_sections", "[]"),
        "title_check": d.get("title_check", 0), "pack_key": d.get("pack_key", ""),
    }
    return base


# F36: publish_page 落库列中参与"未变跳写"比对的键 —— run_id/updated_at
# 是过程性簿记(全库零读者), content_hash 由 content 推出, 均不参与比对。
# 列集派生自 db.PAGE_META_COLS 单一真源(r6 #40: 曾与 _row_like/publish_page
# 的手抄清单各自漂移)
_REPUBLISH_CMP_COLS = PAGE_META_COLS


def _republish_changed(old_row, new_row, new_content: str) -> bool:
    """F36: 重发布行是否真的变化(未变行跳写, 与文件树侧"先比后写"对齐)。

    逐列比对 publish_page 会落库的元数据列 + 稿体; 任一不等即视为变化。
    比对从严: 类型/None 差异一律算变(多写一次无害, 漏写才是回归)。"""
    if new_content != (old_row["content"] or ""):
        return True
    for c in _REPUBLISH_CMP_COLS:
        try:
            old_v, new_v = old_row[c], new_row[c]
        except (KeyError, IndexError):
            return True     # 行形状异常 —— 保守写库
        if old_v != new_v:
            return True
    return False


def _write_indexes(ctx: Ctx, part, pages: list, modules: list,
                  run_id: str) -> None:
    from .planner import render_module_tree
    os.makedirs(ctx.meta_dir(), exist_ok=True)
    os.makedirs(ctx.content_dir(), exist_ok=True)
    os.makedirs(ctx.knowledge_dir(), exist_ok=True)

    # 台账 id 空间 = slug||page_id; WIKI_ITEM 边两端都必须换算到该空间
    # (曾页↔页边用 page_id、目录边用 slug, slug≠id 的子树导入即失联)
    cid_of = {p["page_id"]: (p["slug"] or p["page_id"])
              for p in pages if p["kind"] == "page"}
    relations = []
    for p in pages:
        # PARENT_CHILD 边只在下方 cat_relations 一处发(两个循环同条件各发
        # 一份, 合并后每条边在 repowiki-metadata 里逐字出现两次)
        if p["module"]:
            dst = cid_of.get(p["page_id"], p["page_id"])
            relations.append({
                "source_id": p["module"], "target_id": dst,
                "source_type": "MODULE", "target_type": "WIKI_ITEM",
                "relationship_type": "MODULE",
                "extra": f"Module membership: {p['module']} -> {dst}"})
    metadata = {
        "schema_version": 1,
        "generator": {"name": config.SKILL_NAME, "version": config.VERSION},
        "wiki_repo": {"last_commit_id": ctx.commit, "branch": part["branch"],
                      "locale": part["locale"]},
        "run_id": run_id,
        "generated_at": now_iso(),
        "items": [{"id": p["page_id"], "title": p["title"], "kind": p["kind"],
                   "parent_id": p["parent_id"], "ordinal": p["ordinal"],
                   "module": p["module"], "sheet": p["sheet"],
                   "card_kind": p["card_kind"], "path": p["path"],
                   "article_type": p["article_type"] or "page",
                   "slug": p["slug"] or p["page_id"],
                   "objective": p["objective"],
                   "modules": json_list(p["modules"]),
                   "summary": p["summary"],
                   "key_topics": json_list(p["key_topics"]),
                   "source_files": json_list(p["source_files"])}
                  for p in pages],
        "modules": [dict(row_module(m),
                         scope=json_list(m.get("scope")),
                         depends_on=json_list(m.get("depends_on")),
                         related_to=json_list(m.get("related_to")))
                    for m in modules],
        "knowledge_relations": relations,
    }
    # Qoder 可导入的目录台账(wiki_catalogs/wiki_items 1:1 + PARENT_CHILD 边)
    tree_pub = [p for p in pages if p["kind"] == "page"]
    catalogs, items, cat_relations = [], [], []
    by_page = {q["page_id"]: q for q in tree_pub}
    for i, p in enumerate(tree_pub):
        cid = p["slug"] or p["page_id"]
        depth, cur, guard = 0, p["parent_id"], 0
        while cur and guard < 12:
            depth += 1
            row = by_page.get(cur)
            cur = row["parent_id"] if row is not None else ""
            guard += 1
        catalogs.append({
            "id": cid, "repo_id": "", "name": p["title"],
            "description": cid, "prompt": p["prompt"],
            # parent 也换算到 slug 空间 —— 曾存原始 page_id, slug≠id 的
            # 子树在 Qoder 导入时找不到父目录, 整枝失联(cid_of 的初衷)
            "parent_id": cid_of.get(p["parent_id"], p["parent_id"]),
            "layer_level": depth,
            "order": i,
            "progress_status": "completed",
            "dependent_files": ",".join(
                json_list(p["source_files"])[:7]),
            "article_type": p["article_type"], "objective": p["objective"],
            "modules": json_list(p["modules"]),
        })
        items.append({"catalog_id": cid, "title": p["title"],
                      "description": cid, "extend": {},
                      "progress_status": "completed", "reference_count": 0,
                      "id": f"{cid}-item"})
        if p["parent_id"]:
            cat_relations.append({
                "source_id": cid_of.get(p["parent_id"], p["parent_id"]),
                "target_id": cid,
                "source_type": "WIKI_ITEM", "target_type": "WIKI_ITEM",
                "relationship_type": "PARENT_CHILD",
                "extra": f"Wiki parent-child relationship: "
                         f"{cid_of.get(p['parent_id'], p['parent_id'])} -> {cid}"})
    metadata["wiki_catalogs"] = catalogs
    metadata["wiki_items"] = items
    metadata["knowledge_relations"] = relations + cat_relations
    # repowiki 形态补充: uuid5 稳定 ID + wiki_overview + wiki_readme
    metadata["page_ids"] = {p["page_id"]: _uuid5(p["path"], ctx.repo)
                            for p in pages}
    ov = next((p for p in pages
               if p["kind"] == "page" and p["article_type"] == "overview"),
              None)
    if ov is not None:
        metadata["wiki_overview"] = {
            "content": "<blog>\n" + ov["content"] + "\n</blog>"}
    readme = os.path.join(ctx.repo, "README.md")
    if os.path.isfile(readme):
        try:
            with open(readme, encoding="utf-8", errors="ignore") as fh:
                metadata["wiki_readme"] = {"content": fh.read(200_000)}
        except OSError:
            pass
    try:
        metadata["wiki_repo"]["optimized_catalog"] = render_module_tree({
            "modules": [dict(row_module(m),
                             notes=m.get("notes") or m.get("title"))
                        for m in modules]})
    except Exception as e:   # noqa: BLE001 —— 元数据尽力而为, 不挡发布
        info(f"note: optimized_catalog 渲染失败({e})")
    atomic_write(os.path.join(ctx.meta_dir(), "repowiki-metadata.json"),
                 json.dumps(metadata, ensure_ascii=False, indent=2))

    # content 索引
    index = {
        "schema_version": 1, "locale": part["locale"],
        "branch": part["branch"], "exported_at": now_iso(),
        "pages": [{"id": p["page_id"], "title": p["title"],
                   "parent": p["parent_id"], "ordinal": p["ordinal"],
                   "path": p["path"]}
                  for p in pages if p["kind"] == "page"],
    }
    atomic_write(os.path.join(ctx.content_dir(), "_index.yaml"),
                 "# repo wiki 目录索引(pwiki 生成)\n" + yaml_dump(index))

    # 知识层索引(模块树; root 键 "/")—— 模块身份键与树路径键单一推导
    # (三处各写一份且键形不同时, _index.yaml 记 'auth' 而 _module.yaml 记
    # 'auth/', Qoder 的两个注册表看到两个节点)
    cards = [p for p in pages if config.is_card_kind(p["kind"])]
    sheets = [p for p in pages if p["kind"] == "module_sheet"]

    def module_path_of(m) -> str:
        return "/" if m.get("module_id") == "root" \
            else (m.get("path") or m.get("dir") or m.get("module_id") or "")

    # P49: 索引 key 与 module_path 字段同源(曾两套派生, 手编计划空 path
    # + dir 时同一节点 key/module_path 互不一致)
    id_path = {m.get("module_id"): module_path_of(m) for m in modules}
    children = {}
    for m in modules:
        pid = m.get("parent_id") or ""
        children.setdefault(id_path.get(pid, pid), []).append(
            id_path.get(m.get("module_id"), ""))
    kindex = {
        "schema_version": 1, "locale": part["locale"],
        "branch": part["branch"], "exported_at": now_iso(),
        "nodes_managed": True,
        "modules": {
            module_path_of(m): {
                "module_path": module_path_of(m),
                "dir_name": m.get("title", ""),
                "title": m.get("title", ""),
                "scope": json_list(m.get("scope")),
                "source_files": [],
                "children": sorted(children.get(module_path_of(m), [])),
                "depends_on": json_list(m.get("depends_on")),
                "related_to": json_list(m.get("related_to")),
            } for m in modules},
        "cards": [{"id": c["page_id"], "kind": c["card_kind"],
                   "title": c["title"], "path": c["path"]} for c in cards],
        "module_sheets": [{"module": s["module"], "sheet": s["sheet"],
                           "path": s["path"]} for s in sheets],
    }
    atomic_write(os.path.join(ctx.knowledge_dir(), "_index.yaml"),
                 "# 知识层索引(pwiki 生成: 模块注册表 + 速查表 + 知识卡)\n"
                 + yaml_dump(kindex))
    # D5: 每 sheet 模块目录一份 _module.yaml —— 它是 Qoder 侧的导出元数据
    # (synchronizeWiki 吸收用); 本引擎的 validate 一律按 plan(kind 字段)
    # 区分 sheet 与卡, 不读此文件(c031: 原注释宣称 validate 靠它, 不实)
    mods_by_id = {m.get("module_id"): m for m in modules}
    for s in {s["module"] for s in sheets}:
        m = mods_by_id.get(s)
        if not m:
            continue
        mdir = os.path.join(ctx.knowledge_dir(),
                            module_dir_name(m, mods_by_id))
        os.makedirs(mdir, exist_ok=True)
        my = {
            "schema_version": 1,
            "module_path": module_path_of(m),
            "title": m.get("title", ""),
            "scope": json_list(m.get("scope")),
            "source_files": [],
            "depends_on": json_list(m.get("depends_on")),
            "related_to": json_list(m.get("related_to")),
        }
        atomic_write(os.path.join(mdir, "_module.yaml"), yaml_dump(my))
    # 剪孤儿 _module.yaml(模块不再在注册表 —— ping 实跑标题碰撞案的修复)
    keep_dirs = {module_dir_name(m, mods_by_id) for m in modules}
    # r9 #1: 同 locale 其他已发布分区的模块目录一并保留 —— knowledge 树
    # 按 locale 共享, 只因不在本分区注册表就 unlink 曾删掉另一分支分区的
    # _module.yaml(该分区的 sheet/卡文件都还在, 注册表元数据却没了)
    _idx_db = getattr(ctx, "db", None)   # 单测桩 ctx 可不带 db
    if _idx_db is not None:
        for _opid in _idx_db.published_partitions(part["locale"]):
            if _opid == part["id"]:
                continue
            _om = _idx_db.modules(_opid)
            if _om:
                _oby = {m.get("module_id"): m for m in _om}
                keep_dirs |= {module_dir_name(m, _oby) for m in _om}
    for dp, _dn, fns in os.walk(ctx.knowledge_dir(), topdown=False):
        if "_module.yaml" in fns and os.path.basename(dp) not in keep_dirs:
            os.unlink(os.path.join(dp, "_module.yaml"))
        try:
            os.rmdir(dp)
        except OSError:
            pass


def _write_generation_state(ctx: Ctx, part, run, pages: list) -> None:
    # r8 #16: 基线整表只读一次 —— 曾放在逐页字典推导里, finish/delete/
    # rename 每个发布页都全表 SELECT+物化一次 file_hash(132 页 × 10k 文件
    # ≈ 130 万行白读), 量级恰是 r7 #50 要消除的重哈希
    _baseline = ctx.db.file_hashes(part["id"])
    state = {
        "schema_version": 2,
        "repo": ctx.repo,
        "commit": ctx.commit,
        "generated_at": now_iso(),
        "locale": part["locale"],
        "run_id": run["id"],
        "pages": {p["page_id"]: {"path": p["path"],
                                 "source_hashes": _source_hashes(
                                     ctx, p, baseline=_baseline)}
                  for p in pages},
    }
    atomic_write(os.path.join(ctx.meta_dir(), "generation-state.json"),
                 json.dumps(state, ensure_ascii=False, indent=2))


def _source_hashes(ctx: Ctx, p, baseline: dict = None) -> dict:
    out = {}
    # json_list 是该列解码的单一实现(本模块 :384/:417 同款)—— 裸
    # json.loads 对真值 'null' 返回 None, 'for s in None' 打死 finish 的
    # generation-state 写; 现行写库已归一, 此处是旧库/手改 DB 的兜底
    baseline = baseline or {}
    for s in json_list(p["source_files"]):
        # c049: 仓外路径不哈希(导出文件不得携带宿主文件指纹)
        full = join_confined(ctx.repo, str(s).rstrip("/"))
        if full and os.path.isfile(full):
            # r7 #50: (size, mtime) 命中复用上轮哈希 —— 每 CLI 进程的
            # ctx.file_sha 缓存从空开始, 零变更 finish 曾对全部源文件整读
            # 重哈希只为写出与上轮相同的哈希; r8 #47: 谓词走 util.baseline_sha
            # 单一属主(与 snapshot 基线化同款, 曾两处内联各自漂移)
            try:
                st = os.stat(full)
            except OSError:
                continue
            sha = baseline_sha(baseline, str(s), st)
            if not sha:
                # ctx 级共享缓存: 同一源文件喂多页 + snapshot_run 复用同一份
                sha = ctx.file_sha(full)
            if sha:
                out[str(s)] = sha
    return out


# --------------------------------------------------------------------------- #
# wiki 工具面: pages / read / write / delete / export
# --------------------------------------------------------------------------- #

def cmd_pages(args) -> int:
    ctx = Ctx(args).load(create=False)   # P44: 只读不物化工作区
    # r8 #44: 分区行也只读 —— `pages --locale en` 曾静默 INSERT ('-',en)
    part = ctx.partition(create=False)
    pages = ctx.db.published_pages(part["id"] if part else -1)
    if args.json:
        print(json.dumps([{"id": p["page_id"], "title": p["title"],
                           "kind": p["kind"], "parent": p["parent_id"],
                           "path": p["path"]} for p in pages],
                          ensure_ascii=False, indent=2))
        return config.EXIT_OK
    if args.tree:
        by_parent = {}
        for p in pages:
            by_parent.setdefault(p["parent_id"], []).append(p)

        def emit(parent, depth=0):
            for p in sorted(by_parent.get(parent, []),
                            key=lambda x: (x["ordinal"], x["page_id"])):
                # r7 #10: .get 容错 —— regenerate 路径不跑 validate_plan,
                # 任意 kind 字符串可落库(裸索引曾让 pages --tree 永久 KeyError)
                kind = {"page": "", "module_sheet": " [速查表]",
                        "card": " [卡]"}.get(p["kind"], "")
                print("  " * depth + f"- {p['title']}{kind} · {p['page_id']}")
                emit(p["page_id"], depth + 1)
        emit("")
        return config.EXIT_OK
    for p in pages:
        print(f"{p['page_id']}\t{p['kind']}\t{p['path']}")
    return config.EXIT_OK


def cmd_read(args) -> int:
    ctx = Ctx(args).load(create=False)   # P44: 只读不物化工作区
    part = ctx.partition(create=False)   # r8 #44: 同 cmd_pages
    p = ctx.db.published_page(part["id"] if part else -1, args.page_id)
    if not p:
        die(f"未发布条目: {args.page_id}", config.EXIT_PRECOND)
    if args.meta:
        print(json.dumps({k: p[k] for k in p.keys()
                          if k not in ("content",)},
                         ensure_ascii=False, indent=2, default=str))
        return config.EXIT_OK
    print(p["content"], end="")
    return config.EXIT_OK


def cmd_write(args) -> int:
    """edit_wiki: 直接发布修正(无 run); 同门禁; 刷新哈希基线(修 qwiki 缺陷 g)。"""
    from . import gates
    from .snapshot import refresh_baseline_for
    ctx = Ctx(args).load()
    pid = ctx.partition()["id"]
    # c039: write 的基线刷新是读-合-写 —— 与 finish/update 并发会互相覆盖
    # 哈希行; 与 update 的活动 run 守卫同款, write 也要求无活动 run
    # 活动 run 前置单一属主(r7 #58)
    ctx.db.die_if_active_run(pid, "finish/cancel 再手工 write"
                             "(避免基线互相覆盖)")
    p = ctx.db.published_page(pid, args.page_id)
    if not p:
        die(f"未发布条目: {args.page_id}", config.EXIT_PRECOND)
    # 读稿本体 = util.read_submission(submit/write 共用, r4 #60 收敛)
    from .util import read_submission
    content = read_submission(args.file).strip() + "\n"
    # 门禁/合成风格取当前 plan(与 validate --content / update / export 同
    # 口径 —— 行盖章只反映写入时的口径; plan 换风格后手工修正按新口径
    # 验收, 否则 write 放行的内容被自家 validator 拒), 并把行盖章刷新成
    # 生效值, 后续 finish 的逐行合成不再翻转
    from .planner import load_plan_optional, mod_titles_for, plan_modules
    plan = load_plan_optional(ctx)   # P60: 单一实现(坏计划留 warn)
    style = str((plan or {}).get("style") or p["style"] or ctx.style)
    # P32: mod_titles 与 submit/finish 同源 —— strict 升级层不再缺输入
    mod_titles = mod_titles_for(p, plan_modules(plan)) if plan else []
    errs, warns = gates.gate_item(content, p, ctx.repo, style,
                                  phase="lining", mod_titles=mod_titles)
    for w in warns:
        info(f"warn: {w}")
    # 过滤策略单一属主(gates.blocking_errors, 与 finish/submit 同契约):
    # 差一引用是机械可修(compose 落盘时钳位), lenient 只放宽 H1/无引用
    errs = gates.blocking_errors(
        errs, lenient=bool(getattr(args, "lenient", False))
        and not args.force)
    if errs and not args.force:
        for e in errs:
            print(f"  rejected: {e}", file=sys.stderr)
        return config.EXIT_GATE
    # P65: 保存与重盖章同事务(两句裸自动提交之间中断会留"新内容+旧样式
    # 戳", 下次 finish 按陈旧风格组合该页); UPDATE 走 db.set_page_style
    # 单一入口(与 snapshot 的重盖章同源)
    ctx.db.begin()
    try:
        ctx.db.save_page_content(pid, args.page_id, content)
        if str(p["style"] or "") != style:
            ctx.db.set_page_style(pid, args.page_id, style)
        ctx.db.commit()
    except Exception:
        ctx.db.rollback()
        raise
    target = os.path.join(ctx.root, p["path"])
    os.makedirs(os.path.dirname(target), exist_ok=True)
    all_paths = ctx.db.published_paths(pid)
    exported, _ = compose_export_content(ctx, {**dict(p), "content": content},
                                         style, all_paths, plan=plan)
    atomic_write(target, exported)
    refresh_baseline_for(ctx, [args.page_id])   # 修 qwiki: write 后基线不再陈旧
    ctx.db.log("manual", "manual_edit", args.page_id)
    print(f"written {args.page_id} -> {p['path']} (baseline refreshed)")
    return config.EXIT_OK


def cmd_delete(args) -> int:
    ctx = Ctx(args).load()
    pid = ctx.partition()["id"]
    # P12: 与 write(c039)/export file_to_db(c028)同门 —— 活跃 run 的 finish
    # 会用旧 job 行把删掉的页整页复活(重插行+重写文件); run 期间的
    # delete --all 更是当场清光已发布行, 留下 DB/计划/树三方不一致
    ctx.db.die_if_active_run(pid, "finish/cancel 再 delete"
                             "(避免发布回滚删除)")
    if args.all:
        # 先清文件树再清 DB: 曾先提交 unpublish 再裸 os.unlink —— 一个
        # EBUSY/EACCES 文件让 DB 宣称"已全删"而树上挂着半堆 + 裸 traceback
        import shutil
        leftover = []
        # P26: meta/ 一并清 —— 单条目路径会重写 repowiki-metadata.json /
        # generation-state.json, --all 曾留着全量幽灵条目(Qoder 导入面读的
        # 正是这些索引)
        for base in (ctx.content_dir(), ctx.knowledge_dir(), ctx.meta_dir()):
            if os.path.isdir(base):
                shutil.rmtree(base, ignore_errors=True)
                if os.path.isdir(base):
                    leftover.append(base)
        ctx.db.unpublish_pages(pid, [])
        ctx.db.log("manual", "delete_index", "all")
        if leftover:
            info("note: 部分目录未能删除(文件被占用?) — " + ", ".join(leftover))
        print("deleted: 全部已发布条目与文件树(deleteIndex)")
        return config.EXIT_OK
    if not args.page_id:
        die("给出 page_id 或 --all", config.EXIT_PRECOND)
    p = ctx.db.published_page(pid, args.page_id)
    if not p:
        die(f"未发布条目: {args.page_id}", config.EXIT_PRECOND)
    ctx.db.unpublish_page(pid, args.page_id)
    target = os.path.join(ctx.root, p["path"])
    if os.path.isfile(target):
        os.unlink(target)
    # 索引同步重写: 曾只删行删文件 —— _index.yaml / knowledge/_index.yaml /
    # repowiki-metadata.json / generation-state.json 仍挂着幻影条目指向
    # 已删文件(Qoder 导入面读的正是这些索引), 直到某次 finish 才自愈
    try:
        pages_now = ctx.db.published_pages(pid)
        _write_indexes(ctx, ctx.partition(), pages_now,
                       ctx.db.modules(pid), "manual")
        _write_generation_state(ctx, ctx.partition(),
                                {"id": "manual"}, pages_now)
    except Exception as e:   # noqa: BLE001 — 索引尽力而为, 不挡删除
        info(f"note: 索引重算失败({e}) — 下次 finish 会重写")
    ctx.db.log("manual", "delete_wiki", args.page_id)
    print(f"deleted {args.page_id}")
    return config.EXIT_OK


def cmd_export(args) -> int:
    ctx = Ctx(args).load()
    pid = ctx.partition()["id"]
    if args.direction == "db_to_file":
        # P39: --force 是 file_to_db 的基线越权开关, db_to_file 无条件重
        # 渲染 —— 曾被解析后静默丢弃, 看起来像记录在案的强制语义
        if getattr(args, "force", False):
            die("--force 只用于 file_to_db(越过无基线守卫); "
                "db_to_file 本就无条件重渲染", config.EXIT_PRECOND)
        # r9 #7: 与 file_to_db(c028)同款活动 run 守卫 —— db_to_file 也是树
        # 变异命令: 快照页行 → 逐页 atomic_write 打的正是 finish 刚写/正写
        # 的同一批目标, 交错时旧合成盖掉新发布文件, 随后的 file_to_db 再按
        # content_hash 不匹配把旧文本吸回 DB(静默还原已发布内容)
        ctx.db.die_if_active_run(
            pid, "finish/cancel 再 export db_to_file(避免与发布互相覆盖)")
        pages = ctx.db.published_pages(pid)
        if not pages:
            die("DB 无已发布条目", config.EXIT_PRECOND)
        all_paths = {p["path"] for p in pages}
        # 崩溃自愈路径与 finish/write/update 同口径: plan 级 style 与
        # export_style 都优先 —— 曾按 last_run 渲染, plan 改风格后的一次
        # 自愈把整库重渲染回旧风格
        from .planner import load_plan_optional
        plan = load_plan_optional(ctx)   # P60: 单一实现(坏计划留 warn)
        style = str((plan or {}).get("style")
                    or (ctx.db.last_run(pid) or {"style": ""})["style"]
                    or ctx.style)
        for p in pages:
            # P2: 每行按自己的盖章风格渲染(与 publish_run 逐行合成、
            # file_to_db 的剥除判定同口径) —— 曾整库用单一 plan/run 级
            # 风格重渲染: 行戳 deep 的页被按 concise 注入 TOC/cite, 随后
            # file_to_db 按行戳(deep→不剥)把注入层永久吸收进 page.content
            # (违反"注入物只存在于导出文件, 永不写回 page.content"防线)
            row_style = str(p["style"] or style)
            target = os.path.join(ctx.root, p["path"])
            exported, _ = compose_export_content(ctx, p, row_style, all_paths,
                                                 plan=plan)
            atomic_write(target, exported)
        print(f"db_to_file: 重写 {len(pages)} 个文件(崩溃自愈路径)")
        return config.EXIT_OK
    # file_to_db: 吸收手改文件(守卫 + 剥注入物 —— 只剥该风格真会注入的;
    # c028: 与 cmd_write 同款活动 run 守卫 —— 读树文件→写 DB 的循环可与
    # finish 的发布交错, 把 finish 刚发布的新内容用旧渲染盖回 DB)
    ctx.db.die_if_active_run(pid, "finish/cancel 再 export file_to_db"
                             "(避免与发布互相覆盖)")
    # deep 的 cite 块是 writer 正文, 曾被无差别剥掉再反手判 deep 页违规)
    part = ctx.partition()
    if not args.force:
        baseline_commit = part["baseline_commit"]
        head = ctx.commit
        if head and (not baseline_commit or "magic" in baseline_commit):
            die("拒绝把真实 HEAD 导入无基线(或 magic)的 wiki —— "
                "Qoder 同款守卫; 确认用 --force", config.EXIT_GATE)
    run_style = str((ctx.db.last_run(pid) or {"style": ""})["style"] or "")
    # 剥注入物与注入侧同判(export_injects, plan 级 export_style 优先)
    # —— 曾只看 preset, current 模式下注入层从不注入, 作者手写的
    # cite/目录被当注入物剥掉再写回 DB(永久丢稿)
    from .planner import load_plan_optional
    plan = load_plan_optional(ctx)   # P60: 单一实现(坏计划留 warn)
    # 空盖章行的兜底链与 db_to_file 同序(行戳 > plan > last_run > ctx)——
    # 曾只到 last_run: plan 改风格后 db_to_file 按 plan 注入 cite/目录,
    # file_to_db 按 last_run 判"该风格不注入"而不剥, 注入物被吸收进
    # page.content(bug10 防线在空盖章 + plan≠run 时重新打开)
    _fallback = str((plan or {}).get("style") or run_style or ctx.style)
    absorbed = skipped = unchanged = 0
    for p in ctx.db.published_pages(pid):
        full = os.path.join(ctx.root, p["path"])
        if not os.path.isfile(full):
            skipped += 1
            continue
        # c048 同族: 坏字节给可诊断的门禁错(指明停在哪一页), 早前页已
        # 吸收, 修好该文件重跑即可 —— 读取器单一属主 util.read_published_utf8
        from .util import read_published_utf8
        content = read_published_utf8(full)
        page_style = str(p["style"] or _fallback)
        if p["kind"] == "page" and export_injects(ctx, page_style, plan):
            content = _strip_injected(content)   # bug e: 剥注入物再入库
        # content_hash 的读者: 吸收前比对, 未变的行不再无脑重写
        if config.sha256_bytes(content.encode()) == (p["content_hash"] or ""):
            unchanged += 1
            continue
        ctx.db.save_page_content(pid, p["page_id"], content)
        absorbed += 1
    ctx.db.log("manual", "file_to_db", f"absorbed {absorbed}, skipped {skipped}")
    print(f"file_to_db: 吸收 {absorbed} 个手改文件(注入物按风格剥离), "
          f"跳过 {skipped}, 无变化 {unchanged}")
    return config.EXIT_OK
