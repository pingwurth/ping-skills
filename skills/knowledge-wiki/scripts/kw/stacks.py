"""技术栈登记表与配置：识别栈与模块，提议扫描器和默认角色，写出 knowledge/wiki.json。

也放各生成器共用的上下文装载（open_context）。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .codegraph import open_graph
from .ontology import CORE_NAME, bindings, check_binding, load as load_ontology
from .roles import assign_roles, load_roles, stack_exts
from .util import (CONFIG_NAME, DEFAULT_IGNORE, EXT_LANG, IndexUnavailable, KW_HOME, KW_VERSION, KwError,
    MANIFEST_NAMES, detect_host, glob_regex, lang_of, load_config, matches, module_of, read_text, repo_files,
    stable_json, write_if_changed,)


# 本地索引目录：不入库，但 OpenWiki 生成期间它们一直在变（codegraph 的文件监听写库），
# 不忽略的话 finish 之后元数据永远停在 interrupted。一律忽略、不看在不在：冷启动时
# .codegraph/ 到阶段 2 才建，而 wiki.json 阶段 1 就写好了
LOCAL_INDEX_DIRS = (".codegraph", "graphify-out", ".claude")

# 已有的知识源（目录 → 是什么）：逐个问用户纳入 / 忽略 / 移出版本库
KNOWLEDGE_SOURCES = (("openwiki", "叙事层（OpenWiki）"), (".qoder/repowiki", "Qoder 导出的 wiki"),
                     ("knowledge", "本技能的 knowledge/"), (".wiki", ".wiki/"), (".ua", ".ua/"))

# 模块路径里有这么一段的，多半不是真实代码：脚手架、示例、PoC。只提示，不自动忽略
SCAFFOLD_SEGS = frozenset(["scaffold", "scaffolds", "template", "templates", "poc", "pocs", "example", "examples", "demo",
                           "demos", "sample", "samples", "fixture", "fixtures", "stub", "stubs", "placeholder"])


def _norm_globs(d, where):
    """手写的栈把 glob 写成单个字符串也认：读进来就归成列表，下游一律当列表用。
    别的形状给一句话——悄悄当作没写的话，改了登记表还以为生效了（不归的话字符串被逐字符当成 glob，带 * 的匹配所有文件）。"""
    for k in list(d):
        if not (k.endswith("_glob") or k == "ignore_globs"):
            continue
        if isinstance(d[k], str):
            d[k] = [d[k]]
        elif not isinstance(d[k], list) or not all(isinstance(g, str) and g for g in d[k]):
            raise KwError("stacks/%s.json 的 %s 要是 glob（字符串或字符串列表），现在是 %s"
                          % (where, k, json.dumps(d[k], ensure_ascii=False)[:120]))


def _norm_rules(d):
    """手写的识别规则形状不对给一句话（与 _norm_globs 同一口径）：detect_stacks 直接取下标、编译正则，
    缺了 file、正则写错的话是 KeyError / re.error 的裸堆栈。"""
    where = "stacks/%s.json 的 " % d["id"]
    shown = lambda v: json.dumps(v, ensure_ascii=False)[:120]     # noqa: E731

    def checked(what, rx):
        try:
            re.compile(rx)
        except re.error as e:
            raise KwError("%s%s的正则写错了（%s）：%s" % (where, what, e, rx))

    rules = d.get("detect", [])
    if not isinstance(rules, list):
        raise KwError("%sdetect 要是规则列表（每条 {\"file\": glob, \"contains\": 正则}），现在是 %s" % (where, shown(rules)))
    for i, rule in enumerate(rules):
        if (not isinstance(rule, dict) or not isinstance(rule.get("file"), str) or not rule["file"]
                or ("contains" in rule and (not isinstance(rule["contains"], str) or not rule["contains"]))):
            # contains 缺省是纯文件存在规则；写成 []、0、false 的假值不算缺省——悄悄当纯文件规则会把任何同名清单都认成这个栈
            raise KwError("%sdetect 第 %d 条要是 {\"file\": glob[, \"contains\": 非空正则]}，现在是 %s" % (where, i + 1, shown(rule)))
        stray = sorted(set(rule) - {"file", "contains"})
        if stray:
            raise KwError("%sdetect 第 %d 条有不认识的键：%s（只认 file、contains——拼错的键会被静默忽略）"
                          % (where, i + 1, "、".join(stray)))
        if rule.get("contains"):
            checked("detect 第 %d 条的 contains " % (i + 1), rule["contains"])
    for key in ("detect_any_file", "code_detect", "entry_exts", "code_exts"):
        val = d.get(key, [])
        if not isinstance(val, list) or not all(isinstance(x, str) and x for x in val):
            raise KwError("%s%s 要是字符串列表，现在是 %s" % (where, key, shown(val)))
        for x in (val if key == "code_detect" else []):       # 这一个的每一项是正则；其余是 glob，写错了只是匹配不上，不会崩
            checked(key + " ", x)


def _norm_lists(d, where, keys):
    """非 glob 的列表键与 glob 同一口径：写成单个字符串也认；别的形状给一句话——
    不归的话字符串被逐字符迭代（annotations: "Scheduled" 成了 ['S','c',…]），整类入口静默归零还不知道。"""
    for k in keys:
        if k not in d:
            continue
        if isinstance(d[k], str):
            d[k] = [d[k]]
        elif not isinstance(d[k], list) or not all(isinstance(x, str) and x for x in d[k]):
            raise KwError("%s 的 %s 要是字符串（或字符串列表），现在是 %s"
                          % (where, k, json.dumps(d[k], ensure_ascii=False)[:120]))


def _norm_members(ed, where):
    """external_members（仓库外祖先的回调成员）与列表键同一个口径：成员写成单个字符串也认；别的形状给一句话——
    悄悄滤掉的话这类监听器一条入口都出不来（只剩 extra_entries 手工登记整文件），改了一轮还以为生效了。"""
    em = ed.get("external_members")
    shown = lambda v: json.dumps(v, ensure_ascii=False)[:120]     # noqa: E731
    if not isinstance(em, dict):
        raise KwError("%s 的 external_members 要是对象（如 {\"ExecutionListener\": \"notify\"}），现在是 %s" % (where, shown(em)))
    if not em:
        return                       # 规则配了、成员还没点名：形状合法，先什么都不收（报错的话术会把写对的人说糊涂）
    for k, v in em.items():
        vals = [v] if isinstance(v, str) else v
        if not isinstance(k, str) or not k or not isinstance(vals, list) or not vals \
                or not all(isinstance(x, str) and x for x in vals):
            raise KwError("%s 的 external_members 每一项要是 {\"祖先名\": \"成员名\"} 或 {\"祖先名\": [\"成员名\", …]}，"
                          "都写成非空字符串，现在是 %s" % (where, shown(em)))
        em[k] = list(vals)


def _check_fallback(st_id, ed):
    """fallback 是工具请用户手补的部分（「补 stacks/*.json，重跑」）：缺 pattern / file_glob、拼错键名的话，
    扫的时候是 KeyError / TypeError 裸堆栈——读进来就校验，坏了给一句话。"""
    fb = ed.get("fallback")
    fg = fb.get("file_glob") if isinstance(fb, dict) else None
    where = "stacks/%s.json 的 %s 的 fallback" % (st_id, ed.get("kind", ""))
    if (not isinstance(fb, dict) or not isinstance(fb.get("pattern"), str) or not fb["pattern"]
            or not (isinstance(fg, str) and fg or isinstance(fg, list) and all(isinstance(g, str) and g for g in fg))):
        raise KwError("%s要是 {\"pattern\": 正则, \"file_glob\": glob[, \"trigger\": …]}，现在是 %s"
                      % (where, json.dumps(fb, ensure_ascii=False)[:120]))
    try:
        re.compile(fb["pattern"])
    except re.error as e:
        raise KwError("%s 的正则写错了（%s）：%s" % (where, e, fb["pattern"]))


# stacks/<栈>.json 的 facts（依赖台账的识别配方）认的六个键
FACT_KEYS = ("contract", "persistence", "table", "named", "called", "write_prefixes")


def _strs(v):
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x for x in v)


def _norm_facts(d):
    """facts 的形状不对给一句话（与 _norm_rules 同一口径）——悄悄滤掉的话，这类事实一条都抽不出来，改了一轮还以为生效了。
    关系与概念的搭配对着本体核：`rel` 的起点必须是 feature、终点必须是这条规则的 concept（台账的边只能长成本体里声明的样子）。"""
    f = d.get("facts")
    if f is None:
        return
    where = "stacks/%s.json 的 facts" % d["id"]

    def bad(why, v):
        raise KwError("%s%s：%s" % (where, why, json.dumps(v, ensure_ascii=False)[:120]))

    def is_int(v):
        return isinstance(v, int) and not isinstance(v, bool) and v >= 0

    if not isinstance(f, dict):
        bad(" 要是对象", f)
    stray = sorted(set(f) - set(FACT_KEYS))
    if stray:
        bad(" 有不认识的键 ", "、".join(stray))
    core = load_ontology()
    rels = core["relations"]
    c = f.get("contract")
    if c is not None and (not isinstance(c, dict) or c.get("on") not in ("interface", "class") or not _strs(c.get("annotations"))
                          or not all(isinstance(c.get(k, ""), str) for k in ("service", "url"))):
        bad(' 的 contract 要是 {"on": "interface" 或 "class", "annotations": [注解名…][, "service": 属性名][, "url": 属性名]}', c)
    p = f.get("persistence")
    if p is not None and (not isinstance(p, dict) or not isinstance(p.get("extends"), str) or not p["extends"] or not is_int(p.get("generic"))):
        bad(' 的 persistence 要是 {"extends": 正则, "generic": 第几个类型实参}', p)
    if p is not None:
        try:
            re.compile(p["extends"])
        except re.error as e:
            bad(" 的 persistence 的 extends 正则写错了（%s）" % e, p["extends"])
    t = f.get("table")
    if t is not None and (not isinstance(t, dict) or not _strs(t.get("annotations")) or not isinstance(t.get("value", ""), str)
                          or t.get("fallback", "snake_case") not in ("snake_case", "class_name", None)):
        bad(' 的 table 要是 {"annotations": [注解名…][, "value": 属性名][, "fallback": "snake_case" 或 "class_name" 或 null]}', t)
    for key in ("named", "called"):
        lst = f.get(key)
        if lst is None:
            continue
        if not isinstance(lst, list):
            bad(" 的 %s 要是规则列表" % key, lst)
        for i, r in enumerate(lst):
            ok = (isinstance(r, dict) and isinstance(r.get("concept"), str) and r["concept"] in core["concepts"]
                  and isinstance(r.get("rel"), str) and r["rel"] in rels
                  and rels[r["rel"]] == ["feature", r["concept"]])    # 先验是字符串再做成员测试：列表/对象做键会 TypeError 裸崩
            if ok and key == "named":
                ok = (isinstance(r.get("annotations"), dict) and bool(r["annotations"])
                      and all(isinstance(k, str) and k and (v is None or isinstance(v, str)) for k, v in r["annotations"].items()))
            elif ok:
                ok = (_strs(r.get("types")) and isinstance(r.get("methods", []), list)
                      and all(isinstance(m, str) and m for m in r.get("methods", []))
                      and (r.get("arg") is None or is_int(r["arg"])))
            if not ok:
                bad(" 的 %s 第 %d 条不对：concept / rel 要对得上本体（rel 从 feature 指到这个 concept），另外要写好 %s"
                    % (key, i + 1, "annotations（{注解名: 属性名}）" if key == "named" else "types、methods、arg"), r)
    w = f.get("write_prefixes")
    if w is not None and not _strs(w):
        bad(" 的 write_prefixes 要是字符串列表（数据访问方法的名字以它们开头的算写表）", w)


def load_registry(only=None):
    out = []
    for p in sorted((KW_HOME / "stacks").glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            # 随技能发行的登记表不是可缺可坏的用户输入：悄悄跳过会让整个栈从识别里消失、入口静默少认一门语言
            raise KwError("stacks/%s 读不了或不是合法 JSON（%s）：从技能仓库恢复这份文件再重跑" % (p.name, e))
        if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not d["id"]:
            # 合法 JSON 但形状坏了也点名：静默丢整份登记表会让一个栈从识别里消失；非字符串 id 还会在 --write 的 sorted 里混型裸崩
            raise KwError("stacks/%s 要是带非空字符串 id 的对象，现在是 %s：从技能仓库恢复这份文件再重跑"
                          % (p.name, json.dumps(d, ensure_ascii=False)[:120]))
        _norm_globs(d, d["id"])
        _norm_rules(d)
        _norm_lists(d, "stacks/%s.json" % d["id"], ("imports", "languages"))
        _norm_facts(d)
        exts = d.get("entry_exts")
        if not isinstance(exts, list) or not exts or not all(isinstance(e, str) and e for e in exts):
            # 少了这个键，认出这个栈的模块里所有文件都成了「没参与」，提示语却指向「还没登记的栈」
            raise KwError("stacks/%s.json 的 entry_exts 要是扩展名列表（如 [\".java\", \".kt\"]），现在是 %s" % (
                d["id"], json.dumps(exts, ensure_ascii=False)[:120]))
        n_route = 0
        for ed in d.get("entries", []) if isinstance(d.get("entries"), list) else []:
            if isinstance(ed, dict):
                _norm_globs(ed, "%s 的 %s" % (d["id"], ed.get("kind", "")))
                _norm_lists(ed, "stacks/%s.json 的 %s" % (d["id"], ed.get("kind", "")),
                            ("imports_exclude", "node_kinds", "annotations", "decorators", "ext"))
                if ed.get("extends_pattern") is not None:      # entries 拿它 re.compile：坏正则在这里点名，不留到扫描时裸崩
                    ep = ed["extends_pattern"]
                    if not isinstance(ep, str):
                        raise KwError("stacks/%s.json 的 %s 的 extends_pattern 要是正则字符串，现在是 %s"
                                      % (d["id"], ed.get("kind", ""), json.dumps(ep, ensure_ascii=False)[:120]))
                    try:
                        re.compile(ep)
                    except re.error as e:
                        raise KwError("stacks/%s.json 的 %s 的 extends_pattern 正则写错了（%s）：%s"
                                      % (d["id"], ed.get("kind", ""), e, ep))
                if ed.get("concept") is not None or ed.get("channel") is not None:   # 绑到本体的哪一类：拼错的话这类入口跨仓库归不了类
                    check_binding(ed.get("concept"), ed.get("channel"), "stacks/%s.json 的 %s" % (d["id"], ed.get("kind", "")))
                if ed.get("fallback") is not None:
                    _check_fallback(d["id"], ed)
                if ed.get("external_members") is not None:
                    _norm_members(ed, "stacks/%s.json 的 %s" % (d["id"], ed.get("kind", "")))
                if ed.get("source") == "route":
                    n_route += 1
        if n_route > 1:      # 第二条的路由表与兜底正则会静默盖掉第一条（一个赢在前、一个赢在后），没有任何报错
            raise KwError("stacks/%s.json 的 entries 里 source:\"route\" 的入口至多一条——要覆盖别的路由写法，"
                          "把 table_glob / fallback 并进那一条；两条的话第二条的路由表永远不被读" % d["id"])
        out.append(d)
    if only:
        want = set(only)
        out = [d for d in out if d["id"] in want]
    return out


GEN_MARK = re.compile(r"@generated|DO NOT EDIT|do not edit|generated by|自动生成", re.I)


def detect_generated_dirs(files, root):
    """入库的生成物目录：目录名叫 gen / generated，且抽样的代码文件开头带生成标记。→ [目录/**]"""
    cands = {}
    for f in files:
        parts = f.split("/")
        for i, seg in enumerate(parts[:-1]):
            if seg in ("gen", "generated"):
                cands.setdefault("/".join(parts[:i + 1]), []).append(f)
                break
    out = []
    for d in sorted(cands):
        sample = [f for f in cands[d] if lang_of(f)][:3]
        if sample and all(GEN_MARK.search(read_text(Path(root) / f, cap=8192)) for f in sample):
            out.append(d + "/**")
    # 默认忽略项已经盖住的（**/generated/**、**/dist/** 之下的）不再单列：写进 wiki.json 和 .openwikiignore 只是噪声
    return [g for g in out if not matches(g[:-3] + "/x", DEFAULT_IGNORE)]


def detect_generator_output(files, root):
    """代码生成器的产物清单：openapi-generator 把生成的文件列在 <包>/.openapi-generator/FILES（一行一个，相对包根）。
    这些产物的目录不叫 gen / generated、文件头也未必带生成标记，detect_generated_dirs 认不出来。
    → 忽略 glob：一个目录下的文件全在清单里就写 目录/**，不然逐个写文件路径。
    只认仓库里有的；手写的（lib.rs 之类）不在清单里，不受影响。"""
    known, by_dir = set(files), {}
    for f in files:
        by_dir.setdefault(f.rsplit("/", 1)[0], []).append(f)
    out = []
    for manifest in sorted(f for f in files if f.endswith("/.openapi-generator/FILES")):
        base = manifest[:-len("/.openapi-generator/FILES")]
        try:
            listed = {base + "/" + l.strip() for l in (Path(root) / manifest).read_text(encoding="utf-8").split("\n")
                      if l.strip() and not l.startswith("#")} & known
        except (OSError, ValueError):
            continue
        for d in sorted(by_dir):           # 包根自己也算：openapi-generator 把 pom.xml、go.mod 这类列在包根
            if d != base and not d.startswith(base + "/"):
                continue
            mine = [f for f in by_dir[d] if f in listed]
            if not mine:
                continue
            if len(mine) == len(by_dir[d]):
                out.append(d + "/**")
                if d == base:              # 包根的文件全在清单里：整包都是产物，下面的目录不用再列（包根排在它们前面）
                    break
            else:
                out.extend(mine)
    return sorted(set(out))


def existing_config(root):
    """已有的 wiki.json。坏了、读不了就当没有：stack 是修复的入口，不能被坏配置挡在门外。"""
    try:
        cfg = load_config(root)
    except KwError:
        return {}
    return cfg if isinstance(cfg, dict) else {}


def existing_raw(root):
    """wiki.json 的原始解析（不做形状校验）：形状坏了但 JSON 合法时，--force 重建靠它把手维护的键带出来——
    existing_config 对坏形状给 {}，照着它保留会把 tiers / roles / extra_entries / scan 静默丢掉。读不了给 {}。"""
    try:
        doc = json.loads((Path(root) / CONFIG_NAME).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def looks_like_scaffold(path):
    """模块路径里有一段是 scaffold / template / poc / example 之类的，或那一段以 poc- 开头。"""
    return any(seg in SCAFFOLD_SEGS or seg.startswith("poc-") for seg in path.split("/"))


def detect_stacks(files, root, registry):
    """按清单文件识别技术栈，每项带证据；登记表带 code_detect 的栈再看代码里的导入——依赖是从上层继承来的、
    自己的清单里没写框架的模块（Maven 的 *-server、monorepo 的子包），光看清单认不出来。
    只读文件，不执行任何东西。证据不截断：它要用来给模块认栈，大仓库里清单文件可以有几百个。"""
    found, heads = [], {}

    def head(f):
        if f not in heads:
            heads[f] = read_text(Path(root) / f, cap=8192)
        return heads[f]

    for st in registry:
        ev = []
        for rule in st.get("detect", []):
            rx = re.compile(rule["contains"], re.M) if rule.get("contains") else None
            for f in (f for f in files if glob_regex(rule["file"]).match(f)):
                text = read_text(Path(root) / f, cap=2 * 1024 * 1024)
                m = rx.search(text) if rx else True
                if m:
                    ev.append({"file": f, "token": (m.group(0).strip()[:60] if hasattr(m, "group") else "")})
            # 每条规则都看：证据要用来给模块认栈，前一条在别的模块命中了，后一条命中的模块也不能漏（Nuxt 与 Vue 混着的仓库）
        for pat in st.get("detect_any_file", []):
            for f in (f for f in files if glob_regex(pat).match(f)):
                ev.append({"file": f, "token": ""})
        pats = [re.compile(p) for p in st.get("code_detect", [])]
        exts = tuple(x.lower() for x in st.get("entry_exts", []))
        by_ext = {x.lower() for x in st.get("code_exts", [])}
        if (pats or by_ext) and exts:
            for f in files:
                low = f.lower()
                if not low.endswith(exts):
                    continue
                hit = None
                for p in pats:
                    m = p.search(head(f))
                    if m:
                        hit = m.group(0).strip()[:60]
                        break
                if hit is not None:
                    ev.append({"file": f, "token": hit})
                elif any(low.endswith(x) for x in by_ext):
                    ev.append({"file": f, "token": ""})    # 同一文件只计一处证据：扩展名与模式都命中时不重复 append
        if ev:
            found.append({"id": st["id"], "display": st.get("display", st["id"]), "evidence": ev})
    return found


def detect_modules(files, found, root=None):
    """模块 = 含清单文件的目录（src-tauri 归到上一层）。给了 root 才让没认出栈的模块继承上层的栈；继承来的带 inherited 记号。"""
    counts = {}
    for f in files:
        base = f.rsplit("/", 1)[-1]
        if base in MANIFEST_NAMES:
            d = f.rsplit("/", 1)[0] if "/" in f else "."
            if d.rsplit("/", 1)[-1] == "src-tauri":
                d = d.rsplit("/", 1)[0] if "/" in d else "."
            counts[d] = counts.get(d, 0) + 1
    mods = [{"path": d, "stacks": [], "files": 0} for d in sorted(counts)]
    owner = {m["path"]: set() for m in mods}
    owner.setdefault(".", set()).update(s["id"] for s in found)     # 根模块：整个仓库认出的栈
    for s in found:                 # 证据落在哪个模块里，就归哪个模块；也归它上层带清单的目录
        for e in s["evidence"]:
            mp = module_of(e["file"], mods)
            while True:                 # 走满祖先链：中间目录没清单也不断上层归栈（owner 里只有带清单的目录）
                if mp in owner:
                    owner[mp].add(s["id"])
                if mp == ".":
                    break
                mp = mp.rsplit("/", 1)[0] if "/" in mp else "."
    for m in mods:
        m["stacks"] = sorted(owner[m["path"]])
    if root is None:
        return mods
    for m in mods:                # 依赖都声明在上一层（monorepo 把依赖提在根上）的包：自己一个栈都没认出，就继承最近的认出了栈的上层模块
        if m["stacks"]:
            continue
        parent = next((p for p in sorted(mods, key=lambda p: -len(p["path"])) if p["stacks"] and p["path"] != "."
                       and m["path"].startswith(p["path"] + "/")), None)
        mans = [f for f in files if f.rsplit("/", 1)[-1] in MANIFEST_NAMES and f.rsplit("/", 1)[0] == m["path"]]
        # shortcut: 不看清单声明了什么依赖——按「声明了依赖就不继承」分的话，只依赖内部包的 Maven API 子模块（yudao 的 mp-api）
        # 又会落回「未识别的模块」。代价是用了登记表不认的框架的子模块也跟着上层走，所以带 inherited 记号、报告里点名让人判；
        # 能分开内部依赖与外部框架时再补门槛
        if parent and mans:
            m["stacks"] = list(parent["stacks"])
            m["inherited"] = True
    own = {}
    for f in files:                      # 各算各的：子模块的文件不再算进父模块
        mp = module_of(f, mods)
        own[mp] = own.get(mp, 0) + 1
    for m in mods:
        m["files"] = own.get(m["path"], 0)
    return mods


GRADLE_FILES = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")


def unknown_modules(files, mods):
    """未识别的模块按形态分三类 → (只有 TS/JS 的, 没有代码文件的, 其余)。
    只有 TS/JS 的多半是内部库、构建或 lint 配置，没有页面或接口入口；带页面文件（.vue、.tsx）或别的语言的要读代码判断框架。"""
    ts_js, no_code, rest = [], [], []
    for m in mods:
        if m["stacks"] or m["path"] == ".":
            continue
        sub = [f for f in files if f.startswith(m["path"].rstrip("/") + "/")]
        langs = set(top_languages(sub, k=10 ** 6))
        (no_code if not langs else ts_js if langs <= {"typescript", "javascript"} else rest).append(m["path"])
    return ts_js, no_code, rest


def top_languages(files, k=3):
    c = {}
    for f in files:
        if f.endswith(".gradle.kts"):        # Gradle 的 Kotlin DSL 是构建脚本，不是 Kotlin 源码：算进去的话 Java 服务个个都「java,kotlin」
            continue
        lang = EXT_LANG.get("." + f.rsplit(".", 1)[-1].lower()) if "." in f.rsplit("/", 1)[-1] else None
        if lang:
            c[lang] = c.get(lang, 0) + 1
    return [l for l, _ in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[:k]]


def cmd_stack(args):
    if args.json and args.write:             # --json 先于 --write 返回：不拦的话打出 JSON、退出码 0，却一个字不写
        raise KwError("--json 只输出结果、不落盘：要写 %s 就去掉 --json" % CONFIG_NAME)
    root = Path(args.repo).resolve()
    if not root.is_dir():
        raise KwError("--repo 目录不存在：%s" % args.repo)    # 拼错的路径不能静默当空仓库：--write 会在错误位置建出配置
    files, root = repo_files(root)      # 文件清单相对 git 顶层：root 也要重绑到顶层，与 open_context 同一口径
    registry = load_registry()
    generated = detect_generated_dirs(files, root)
    gen_out = detect_generator_output(files, root)
    gradle = {f.rsplit("/", 1)[0] if "/" in f else "." for f in files if f.rsplit("/", 1)[-1] in GRADLE_FILES}
    local = [d + "/**" for d in LOCAL_INDEX_DIRS]
    old = existing_config(root)                 # 已有 wiki.json：按它确认过的忽略项过滤，这里的数字才和之后各步看到的一致
    old_raw = old or existing_raw(root)         # 形状坏了也要把手维护的裁决带出重建：--force 只重算「扫出来的那几样」
    ig = old_raw.get("ignore_globs")
    # 写成单个字符串也认（与 tiers.match 同口径）：--force 重建不丢这条用户裁决
    user = [ig] if isinstance(ig, str) and ig else ([g for g in ig if isinstance(g, str)] if isinstance(ig, list) else [])
    ignore = sorted(set(DEFAULT_IGNORE) | set(generated) | set(gen_out) | set(local) | set(user)
                    | {("build/**" if d == "." else d + "/build/**") for d in gradle})   # 只有 Gradle 模块的 build/ 是产物
    files = [f for f in files if not matches(f, ignore)]
    found = detect_stacks(files, root, registry)
    reg = {s["id"]: s for s in registry}
    by_stack = sorted({g for s in found for g in reg[s["id"]].get("ignore_globs", [])})
    if by_stack:                         # 栈自带的约定：第三方插件目录、构建产物
        ignore = sorted(set(ignore) | set(by_stack))
        files = [f for f in files if not matches(f, ignore)]
    mods = detect_modules(files, found, root)
    for s_ in found:                      # 给人看的证据截到 60 处（给模块认栈时用的是全量）；总数另记，报告与 --json 都报全量
        s_["count"] = len(s_["evidence"])
        del s_["evidence"][60:]
    ts_js, no_code, rest = unknown_modules(files, mods)
    host = detect_host(root)
    # 角色：代码模板按「模块 × 角色」各出一份。这里是登记表默认角色在各模块的命中数；
    # 靠入口种类认的角色（路由文件、页面）要等有了入口索引才看得出，不在这里
    roles = old_raw.get("roles") if isinstance(old_raw.get("roles"), list) else []   # 仓库自己的角色也算进命中数；按 existing_raw 取，与落盘同一口径
    extra = old_raw.get("extra_entries") if isinstance(old_raw.get("extra_entries"), list) else []   # 仓库自己登记的入口种类：角色按 entry_kind 认时要看，与 template 读同一份
    rcfg = {"modules": mods, "roles": roles, "extra_entries": extra}
    try:
        role_map, bad_roles = load_roles(rcfg, registry), []
    except KwError:
        # 一条坏角色不能挡住整个报告——stack 是修复的入口。逐条读：坏的点名，好的照算
        good, bad_roles, first = [], [], {}
        for i, raw in enumerate(roles):
            try:
                load_roles({"roles": [raw], "extra_entries": extra}, registry)
            except KwError as e:
                bad_roles.append("第 %d 条：%s" % (i + 1, e))
            else:
                rid = raw.get("id")
                if rid in first:         # 两条用户角色 id 相同：整表读会报错，这里留先出现的、后一条点名，不然它又把报告挡回去
                    bad_roles.append("第 %d 条：%s 的 roles 里角色 %s 写了两遍（与第 %d 条 id 相同）：要改默认角色就只留改的那一条，"
                                     "另一种角色换一个 id" % (i + 1, CONFIG_NAME, rid, first[rid]))
                    continue
                first[rid] = i + 1
                good.append(raw)
        rcfg = {"modules": mods, "roles": good, "extra_entries": extra}
        role_map = load_roles(rcfg, registry)
    members, unroled, skipped, _ = assign_roles(root, files, rcfg, role_map, stack_exts(registry), set(files), {})
    hits = [{"module": m, "role": v["role"]["id"], "files": len(v["files"])} for (m, _), v in sorted(members.items())]
    result = {
        "kw_version": KW_VERSION,
        "host": host,
        "stacks": found,
        "modules": mods,
        "roles": {s["id"]: [r["id"] for r in role_map.get(s["id"], [])] for s in found},
        "role_hits": hits,
        "unroled": {m: {d: len(fs) for d, fs in sorted(ds.items())} for m, ds in sorted(unroled.items())},
        "skipped": {m: dict(sorted(c.items())) for m, c in sorted(skipped.items())},
        "bad_roles": bad_roles,
        "generated_dirs": generated,
        "generator_output": gen_out,
        "ignore_globs": ignore,
        "unknown_modules": {"ts_js": ts_js, "no_code": no_code, "rest": rest},
    }
    if args.json:
        sys.stdout.write(stable_json(result))
        return 0
    out = ["仓库：%s（托管：%s）  文件 %d" % (root, host, len(files)), ""]
    out += _write_cfg(root, old_raw, result, bad_roles, args.force) if args.write else (
        _report(root, files, result, registry, old_raw, user, by_stack, bad_roles)
        + ["", "确认后运行：kw.py stack --repo . --write  → 生成 %s" % CONFIG_NAME])
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def _bad_role_lines(bad_roles):
    """roles 里读不了的条目：空跑的报告与 --write 的结果里都要点名——重建时原样留着它们，不点名的话用户以为重建修好了。"""
    if not bad_roles:
        return []
    return (["%s 的 roles 里有 %d 条读不了——没算进角色命中，重建时原样保留；改好或删掉再跑：" % (CONFIG_NAME, len(bad_roles))]
            + ["    " + b for b in bad_roles])


def _report(root, files, res, registry, old_raw, user, by_stack, bad_roles):
    """空跑的确认报告（--write 只报结果，不出这份）。res 是 --json 输出的那份数据。→ 报告行"""
    found, mods, hits, unroled = res["stacks"], res["modules"], res["role_hits"], res["unroled"]
    skipped = res.get("skipped") or {}     # 旧版的 --json 结果里没有这个键
    ts_js, no_code, rest = (res["unknown_modules"][k] for k in ("ts_js", "no_code", "rest"))
    generated, gen_out = res["generated_dirs"], res["generator_output"]
    local = [d + "/**" for d in LOCAL_INDEX_DIRS]
    out = []
    out.append("技术栈（按清单文件识别）")
    for s in found:
        n, first = s["count"], s["evidence"][0]["file"]
        out.append("  ✓ %s %s 依据 %s%s" % (pad(s["id"], 16), pad(s["display"], 26), first, " 等 %d 处" % n if n > 1 else ""))
    if not found:
        out.append("  （登记表里没有匹配的栈：需要 AI 看代码后补一份 stacks/*.json）")
    out.append("")
    if generated or gen_out:
        if generated:
            out.append("识别出的入库生成物目录（已计入忽略）：%s" % "、".join(generated))
        if gen_out:
            out.append("代码生成器的产物（按 .openapi-generator/FILES 清单，已计入忽略）：%s" % "、".join(gen_out))
        out.append("")
    out.append("本地索引目录（已计入忽略——OpenWiki 生成期间它们一直在变，不忽略就永远停在 interrupted）：%s"
               % "、".join(g[:-3] for g in local))
    out.append("")
    if user:
        out.append("已有 %s：按它确认过的 %d 条忽略项过滤——下面的文件数、模块表、角色命中数才是之后各步看到的。"
                   % (CONFIG_NAME, len(user)))
        out.append("")
    if by_stack:
        out.append("按栈的约定忽略（第三方插件目录、构建产物）：%s" % "、".join(by_stack))
        out.append("")
    out.append("模块（含清单文件的目录）")
    head = ("模块", "技术栈", "文件", "主要语言")
    out.append("  %s %s %6s  %s" % (pad(head[0], 44), pad(head[1], 34), head[2], head[3]))
    for m in mods:
        sub = files if m["path"] == "." else [f for f in files if f.startswith(m["path"].rstrip("/") + "/")]
        out.append("  %s %s %6d  %s" % (pad(m["path"], 44), pad(",".join(m["stacks"]) or "(未识别)", 34),
                                       m["files"], ",".join(top_languages(sub))))
    inh = [m["path"] for m in mods if m.get("inherited")]
    if inh:
        out.append("  跟着上层认栈的模块 %d 个（%s）：自己的清单没认出栈，按最近一层认出了栈的上层模块算。"
                   "其中有用了别的框架的（登记表没认出来），补 stacks/*.json 后重跑——不然它按上层的栈出模板"
                   % (len(inh), "、".join(inh[:8]) + (" 等" if len(inh) > 8 else "")))
    fake = [m["path"] for m in mods if looks_like_scaffold(m["path"])]
    if fake:
        out.append("  疑似脚手架、示例或 PoC 的模块 %d 个（%s）：多半不是真实代码，不该扫入口、出模板——"
                   "确认后在 %s 的 ignore_globs 里加 <路径>/**，重跑" % (len(fake), "、".join(fake[:6]), CONFIG_NAME))
    if ts_js or no_code or rest:
        out.append("")
        out.append("未识别的模块 %d 个：" % (len(ts_js) + len(no_code) + len(rest)))
        if ts_js:
            out.append("  %d 个只有 TS/JS（%s%s）——多半是内部库、构建或 lint 配置，没有页面或接口入口，不扫入口也行，确认一句就好。"
                       % (len(ts_js), "、".join(ts_js[:4]), " 等" if len(ts_js) > 4 else ""))
        if no_code:
            out.append("  %d 个没有代码文件（%s）——配置包，不用管。" % (len(no_code), "、".join(no_code[:6])))
        if rest:
            out.append("  %d 个带页面文件或别的语言（%s）——读两三个文件判断是什么框架，不认识的就补 stacks/*.json。"
                       % (len(rest), "、".join(rest[:8]) + (" 等" if len(rest) > 8 else "")))
    out.append("")
    out.append("角色（确认点 ①）：代码模板按「模块 × 角色」各出一份。下面是登记表里默认角色的命中数")
    out += _bad_role_lines(bad_roles)
    for s in found:
        ids = res["roles"][s["id"]]
        if ids:
            out.append("  %-16s %s" % (s["id"], "、".join(ids)))
    by_mod = {}
    for h in hits:
        by_mod.setdefault(h["module"], []).append("%s %d" % (h["role"], h["files"]))
    for m in sorted(by_mod):
        out.append("    %s  %s" % (pad(m, 44), "、".join(by_mod[m])))
    unc = {m: sum(d.values()) for m, d in unroled.items()}        # unroled 在 res 里已经是「模块 → 目录 → 个数」
    if unc:
        out.append("  没归角色的文件 %d 个：%s——要出模板的，在 %s 的 roles 里加角色；"
                   "不想要的不用管。" % (sum(unc.values()), top_join(unc), CONFIG_NAME))
        dirs = sorted(((m, d, n) for m, ds in unroled.items() for d, n in ds.items()),
                      key=lambda t: (-t[2], t[0], t[1]))      # 只报模块的总数的话，确认点 ① 上看不出该给哪一层加角色
        out.append("    最多的几处：%s（完整列表看 kw.py template 的空跑报告）"
                   % "、".join("%s %s %d" % (m.rsplit("/", 1)[-1], "/".join(d.split("/")[-2:]) or ".", n)
                               for m, d, n in dirs[:8]))
    if skipped:                  # 确认栈正是在这一步：语言不属于所在模块的栈的文件，不能等到 template 阶段才报
        out.append("  没参与的文件 %d 个（语言不属于所在模块认出的栈，多半是还没登记的栈）：%s。" % (
            sum(sum(d.values()) for d in skipped.values()),
            "、".join("%s %d（%s）" % (m, sum(d.values()), " ".join(sorted(d))) for m, d in sorted(skipped.items()))))
    out.append("")
    out.append("待确认：")
    out.append("  1. 技术栈与模块对不对？没识别到的栈要补登记表。")
    out.append("  2. 角色要不要增删改名？仓库自己的叫法写进 %s 的 roles。" % CONFIG_NAME)
    out.append("  3. 输出语言（默认 zh-CN）。")
    n = 4
    client = {st["id"] for st in registry if st.get("side") == "client"}
    ui = sorted(s["id"] for s in found if s["id"] in client)
    server = sorted(s["id"] for s in found if s["id"] not in client)
    # 跨界面端与服务端的仓库 tiers 必配：入口索引按层分目录，不分的话两层混在一个平级目录里。
    # 写了列表（哪怕是空的）就是定过了，不再替用户提议
    if ui and server and not isinstance(old_raw.get("tiers"), list):
        front = [m["path"] for m in mods if m["stacks"] and not (set(m["stacks"]) - client)]
        front = [p for p in front if not any(p != q and p.startswith(q.rstrip("/") + "/") for q in front)]   # 嵌在别的条目下的不再单列
        out.append("  %d. 分档（tiers，必配）：仓库同时有界面端（%s）与服务端（%s）的栈，入口索引要按层分目录。%s"
                   % (n, "、".join(ui), "、".join(server), "提议写进 %s：" % CONFIG_NAME if front else
                      "没有只有界面端栈的模块（前后端写在同一个模块里），给不出能用的提议——按目录结构手写 %s 的 tiers；"
                      "确认两层混在一个目录也行，写 \"tiers\": []。" % CONFIG_NAME))
        if front:                 # match 为空的提议不能给：照抄进去，读配置就报错
            out.append('     [{"id": "frontend", "display": "前端", "match": [%s]}, {"id": "backend", "display": "后端", "match": ["**"]}]'
                       % ", ".join('"%s", "%s/**"' % (p, p) for p in front))
        n += 1
    # knowledge/ 里有 wiki.json 就是本技能自己的产物（--write 之后重跑 stack 很常见），不算「已有知识源」
    known = [(d, what) for d, what in KNOWLEDGE_SOURCES
             if (root / d).is_dir() and not (d == "knowledge" and (root / CONFIG_NAME).exists())]
    if known:
        out.append("  %d. 已有知识源（%s）：逐个问用户纳入 / 忽略 / 移出版本库；过期又没有指纹机制的（如 Qoder 导出）建议移出，"
                   "至少把路径加进 ignore_globs。" % (n, "、".join("%s（%s）" % kv for kv in known)))
        n += 1
    return out


def _write_cfg(root, old_raw, res, bad_roles, force):
    """--write：已有配置又没带 --force 就只报一句；不然重建「扫出来的那几样」，手维护的键原样留着。→ 给人看的几行"""
    path = root / CONFIG_NAME
    if path.exists() and not force:
        return ["已存在 %s，未覆盖（要重建加 --force：栈、模块、忽略项按现在的仓库重算，"
                "tiers / roles / extra_entries / scan / suspect_ignore / workspace / infra / call_depth / language 原样保留）。" % CONFIG_NAME]
    lang, cdepth = old_raw.get("language"), old_raw.get("call_depth")
    cfg = {
        "kw_version": KW_VERSION,
        "host": res["host"],
        "language": lang if isinstance(lang, str) and lang else "zh-CN",
        "stacks": sorted(s["id"] for s in res["stacks"]),
        "modules": [{"path": m["path"], "stacks": m["stacks"]} for m in res["modules"]],
        "ignore_globs": res["ignore_globs"],
        "call_depth": cdepth if isinstance(cdepth, int) and not isinstance(cdepth, bool) else 3,
    }
    for key in ("tiers", "roles", "extra_entries", "scan", "suspect_ignore", "workspace", "infra"):
        # 手改的键原样留着：--force 重建的是「扫出来的那几样」，不该把用户的裁决冲掉。
        # 形状坏了的键也照留：丢裁决比留下一句能点名的报错更糟。tiers 是空列表也留：「定了不分档」也是裁决，按真值判断会把它抹掉
        if old_raw.get(key) or (key == "tiers" and isinstance(old_raw.get(key), list)):
            cfg[key] = old_raw[key]
    write_if_changed(path, stable_json(cfg))
    return ["已写入 %s。" % CONFIG_NAME] + _bad_role_lines(bad_roles)


def top_join(counts, cap=8):
    """「模块 数量」的清单：只列数量最多的 cap 个，其余并成「另 M 个模块共 K 个」。
    几十个模块各占一项的话，一行两三千个字符，确认点上没法读。"""
    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    head = "、".join("%s %d" % kv for kv in items[:cap])
    if len(items) <= cap:
        return head
    return "%s、另 %d 个模块共 %d 个" % (head, len(items) - cap, sum(v for _, v in items[cap:]))


def _width(s):
    """终端显示宽度：中日韩字符算 2。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in s)


def pad(s, w):
    """按显示宽度右侧补空格。"""
    return s + " " * max(0, w - _width(s))


def open_context(args):
    root = Path(args.repo).resolve()
    files, root = repo_files(root)
    cfg = load_config(root)
    registry = load_registry(cfg.get("stacks", []))
    graph = None
    try:
        graph = open_graph(root)
    except IndexUnavailable:
        pass
    return root, files, cfg, registry, graph


def report_ontology(doc, got, heading="绑定："):
    """kw.py ontology 的正文：本体里有什么、各栈的入口种类与角色绑到了哪一类、哪些还没绑。→ 报告行"""
    out = ["本体：%s（版本 %s），所有仓库共用这一份" % (CORE_NAME, doc["version"])]
    out.append("  台账概念 %d 类：%s" % (len(doc["concepts"]),
                                    "、".join("%s %s" % (k, v["display"]) for k, v in doc["concepts"].items())))
    out.append("  代码角色 %d 类：%s" % (len(doc["roles"]),
                                    "、".join("%s %s" % (k, v["display"]) for k, v in doc["roles"].items())))
    out.append("  关系 %d 种：%s" % (len(doc["relations"]),
                                    "、".join("%s（%s → %s）" % (k, v[0], v[1]) for k, v in doc["relations"].items())))
    out.append("  来源 %d 种：%s" % (len(doc["provenance"]),
                                    "、".join("%s %s" % (k, v) for k, v in doc["provenance"].items())))
    out.append("  规则种类 %d 种：%s" % (len(doc["rules"]), "、".join(doc["rules"])))
    out.append(heading)
    for st in got["stacks"]:
        out.append("  %s · %s" % (st["id"], st["display"]))
        if st["entries"]:
            out.append("    入口种类")
            for e in st["entries"]:
                out.append("      %s → %s" % (pad(e["kind"] or "—", 20), _bound(e["concept"], e["channel"])))
        if st["roles"]:
            out.append("    角色")
            for r in st["roles"]:
                out.append("      %s → %s" % (pad(r["id"], 20), r["concept"] or "没绑"))
    if got["unbound"]:
        out.append("没绑定的 %d 处（登记表里有、没写 concept；要让它进台账就补一行）：" % len(got["unbound"]))
        out += ["  - %s" % u for u in got["unbound"]]
    else:
        out.append("没绑定的：无")
    return out


def _bound(concept, channel):
    if concept is None:
        return "没绑"
    return "%s · 通道 %s" % (concept, channel) if channel else concept


def cmd_ontology(args):
    """kw.py ontology：本体里有什么、每个入口种类和角色绑到了哪一类、哪些还没绑。只看不写，退出码 0。
    默认只列这个仓库认出的栈（读 knowledge/wiki.json 的 stacks）；还没有配置、或加 --all 时列全部技术栈。"""
    doc = load_ontology()
    cfg = {} if args.all else existing_config(Path(args.repo).resolve())
    registry = load_registry(list(cfg.get("stacks") or []) or None)
    got = bindings(registry, cfg)
    if args.json:
        got["ontology"] = doc
        sys.stdout.write(stable_json(got))
        return 0
    heading = ("绑定（这个仓库认出的栈：%s；看全部技术栈加 --all）：" % "、".join(cfg["stacks"])) if cfg.get("stacks") \
        else "绑定（全部技术栈）："
    sys.stdout.write("\n".join(report_ontology(doc, got, heading)) + "\n")
    return 0
