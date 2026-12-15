"""基础设施 / 公共工具清单：零 LLM 确定性扫描仓库内可复用的工具类、公共辅助函数与已引入公共库，
合并人工维护的 knowledge/infra-notes.md（仅读生效区），输出 knowledge/infra.json 与 knowledge/infra.md。

不依赖 CodeGraph 索引即可运行（CI / 离线仓库均可用）；产物不含时间戳与提交号，重复运行字节相同。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .util import (
    DEFAULT_IGNORE,
    INFRA_MD,
    INFRA_NAME,
    INFRA_NOTES,
    KW_VERSION,
    KwError,
    fence_state,
    lang_of,
    matches,
    read_exact,
    read_text,
    repo_files,
    repo_root,
    stable_json,
    to_lf,
    write_if_changed,
)

# 路径片段命中即视为工具/公共基础层目录
_INFRA_DIR_PARTS = frozenset({
    "util", "utils", "helper", "helpers", "kit", "kits",
    "composables", "hooks", "shared",
})

# 文件基名（去扩展名）正则命中即视为工具/基础设施类
_INFRA_STEM_RE = re.compile(
    r"(?:Utils?|Helpers?|Tools?|Kit|Assert|Asserts|Convert|Converter|MapperUtil|Validator|"
    r"Formatter|Masker?|Crypto|Encrypt|Decrypt|LockUtil|CacheUtil|RedisUtil|HttpUtil|"
    r"DateUtil|TimeUtil|MoneyUtil|AmountUtil|JsonUtil|BeanUtil|CollUtil|PageUtil|SecurityUtil|"
    r"AuthUtil|ContextHolder|RequestContext)$|^use[A-Z]\w*$",
)

# 测试与构建产物排除
_TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:test|tests|__tests__|spec|specs|fixtures?|mocks?)/|"
    r"(?:Test|Tests|Spec|IT)\.(?:java|kt|ts|tsx|js|jsx|py)$|"
    r"\.(?:test|spec)\.(?:ts|tsx|js|jsx)$|^test_.*\.py$",
    re.I,
)

_SUPPORTED_EXTS = frozenset({".java", ".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs", ".py", ".go"})

_CATEGORY_RULES = [
    ("日期时间", re.compile(r"date|time|clock|calendar|localdate|chrono|duration", re.I)),
    ("字符串与集合", re.compile(r"str|string|text|coll|collection|list|map|set|array|regex|number|math|idgen|uuid|snowflake", re.I)),
    ("对象转换", re.compile(r"bean|convert|json|yaml|xml|serial|codec|objectmapper|copy|page", re.I)),
    ("校验与异常", re.compile(r"valid|assert|check|precondition|exception|error|result|response", re.I)),
    ("缓存与锁", re.compile(r"cache|redis|lock|rate|limit|throttle|idempoten|retry", re.I)),
    ("鉴权与上下文", re.compile(r"auth|security|token|jwt|tenant|context|user|session|perm|login", re.I)),
    ("HTTP 与远程调用", re.compile(r"http|request|client|feign|rpc|url|web|servlet|ip|header", re.I)),
    ("加解密与脱敏", re.compile(r"crypt|encrypt|decrypt|hash|sign|digest|mask|desensit|secret|aes|rsa|md5|sha", re.I)),
    ("文件与导入导出", re.compile(r"file|io|excel|csv|pdf|zip|export|import|upload|download|oss|s3|image", re.I)),
    ("前端 Hooks 与状态", re.compile(r"^use[A-Z]|composables/|hooks/|store|router|dom|storage|clipboard", re.I)),
]

# 常见已引入的三方/二方公共工具库（按构建文件声明识别，提示“可直接复用勿重复造轮子”）
_KNOWN_JAVA_LIBS = [
    ("hutool", "Hutool 工具集（StrUtil/CollUtil/DateUtil/BeanUtil/NumberUtil 等）", "通用工具"),
    ("commons-lang3", "Apache Commons Lang3（StringUtils/ObjectUtils/ArrayUtils）", "字符串与集合"),
    ("commons-collections4", "Apache Commons Collections4（CollectionUtils/MapUtils）", "字符串与集合"),
    ("commons-io", "Apache Commons IO（IOUtils/FileUtils）", "文件与导入导出"),
    ("guava", "Google Guava（Preconditions/Lists/Maps/Splitter/Cache）", "字符串与集合"),
    ("mapstruct", "MapStruct（编译期 DTO/DO 对象映射）", "对象转换"),
    ("easyexcel", "EasyExcel（Excel 导入导出）", "文件与导入导出"),
    ("redisson", "Redisson（分布式锁/限流器/延迟队列）", "缓存与锁"),
]

_KNOWN_JS_LIBS = [
    ("lodash-es", "lodash-es（防抖节流/深拷贝/集合工具）", "字符串与集合"),
    ("lodash", "lodash（防抖节流/深拷贝/集合工具）", "字符串与集合"),
    ("dayjs", "dayjs（日期格式化与计算）", "日期时间"),
    ("date-fns", "date-fns（日期格式化与计算）", "日期时间"),
    ("@vueuse/core", "VueUse（Vue 通用组合式 Hooks）", "前端 Hooks 与状态"),
    ("zod", "Zod（运行时结构校验）", "校验与异常"),
    ("radash", "radash（轻量函数式工具集）", "字符串与集合"),
]

INFRA_NOTES_DEFAULT = """# 基础设施与公共工具补注（infra-notes）

`knowledge/infra.md` 由 `kw.py infra --write` 确定性生成，**不要手改生成物**。
团队关于「优先推荐用哪个工具 / 哪个老工具已废弃禁用 / 内部二方 starter 约定」的说明写在本文件的 **生效区**；生成器只读生效区，永不覆盖本文件。

- 按条目补注写法：`### 符号或库名`（如 `### DateUtils`、`### hutool`、`### 团队通用约定`）
- 下面写 1–3 行建议（何时用 / 禁用替代品 / 示例）

## 生效区

## 草稿区（LLM 写这里，人审过后挪到生效区）

"""

_JAVA_CLASS_RE = re.compile(r"^\s*(?:public\s+)?(?:final\s+|abstract\s+)?(?:class|interface|enum|record)\s+([A-Z]\w*)")
_JAVA_STATIC_METHOD_RE = re.compile(
    r"^\s*public\s+static\s+(?:<[^>]+>\s+)?([\w<>\[\], ?]+?)\s+([a-zA-Z_$][\w$]*)\s*\(([^)]*)\)"
)
_TS_EXPORT_FN_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?function\s+([a-zA-Z_$][\w$]*)\s*(?:<[^>]+>)?\s*\(([^)]*)\)(?:\s*:\s*([^={;]+))?"
)
_TS_EXPORT_CONST_FN_RE = re.compile(
    r"^\s*export\s+const\s+([a-zA-Z_$][\w$]*)\s*=\s*(?:async\s+)?(?:<[^>]+>)?\s*\(([^)]*)\)(?:\s*:\s*([^=]+))?\s*=>"
)
# 首字符类 [a-zA-Z] 已排除下划线开头的私有函数（_private 进不了捕获组），不用再显式过滤
_PY_DEF_RE = re.compile(r"^def\s+([a-zA-Z][a-zA-Z0-9_]*)\s*\(([^)]*)\)(?:\s*->\s*([^:]+))?:")
_GO_FUNC_RE = re.compile(r"^func\s+([A-Z]\w*)\s*\(([^)]*)\)\s*([^{]*)")

_MAX_METHODS_PER_FILE = 24
_MAX_INFRA_FILES = 200


def _first_doc_line(lines: list[str], idx: int) -> str:
    """提取声明行上方紧邻的 Javadoc / JSDoc / // 注释首句。"""
    j = idx - 1
    while j >= 0 and not lines[j].strip():
        j -= 1
    if j < 0:
        return ""
    line = lines[j].strip()
    if line.startswith("//") or line.startswith("#"):
        return line.lstrip("/# ").strip()[:80]
    if line.endswith("*/"):
        buf = []
        while j >= 0:
            cur = lines[j].strip()
            buf.append(cur)
            if cur.startswith("/*"):
                break
            j -= 1
        for raw in reversed(buf):
            cleaned = re.sub(r"^/\*+\s*|\*+/$|^\*\s*", "", raw).strip()
            if cleaned and not cleaned.startswith("@"):
                return cleaned[:80]
    return ""


def _py_docstring(lines: list[str], idx: int) -> str:
    j = idx + 1
    while j < len(lines) and not lines[j].strip():
        j += 1
    if j >= len(lines):
        return ""
    s = lines[j].strip()
    for q in ('"""', "'''"):
        if s.startswith(q):
            rest = s[3:]
            if q in rest:
                return rest.split(q, 1)[0].strip()[:80]
            return rest.strip()[:80]
    return ""


def _categorize(rel: str, symbol: str, methods: list[dict]) -> str:
    probe = " ".join([rel, symbol] + [m["name"] for m in methods[:8]])
    for cat, rx in _CATEGORY_RULES:
        if rx.search(probe):
            return cat
    return "通用工具"


def _is_infra_candidate(rel: str, include_globs: list[str], exclude_globs: list[str]) -> bool:
    if _TEST_PATH_RE.search(rel):
        return False
    p = Path(rel)
    if p.suffix.lower() not in _SUPPORTED_EXTS:
        return False
    if exclude_globs and matches(rel, exclude_globs):
        return False
    if include_globs and matches(rel, include_globs):
        return True
    parts_lower = {part.lower() for part in p.parts[:-1]}
    if parts_lower & _INFRA_DIR_PARTS:
        return True
    if _INFRA_STEM_RE.search(p.stem):
        return True
    return False


def _extract_file_entry(root: Path, rel: str) -> dict | None:
    text = read_text(root / rel)
    if not text.strip():
        return None
    # 按 \n 分行（与 util.file_lines 及证据行号同一口径）：splitlines 会把换页符等字符当行尾导致行号错位
    lines = text.split("\n")
    ext = Path(rel).suffix.lower()
    lang = lang_of(rel)
    symbol = Path(rel).stem
    summary = ""
    methods: list[dict] = []

    if ext == ".java":
        for i, ln in enumerate(lines):
            cm = _JAVA_CLASS_RE.match(ln)
            if cm and not summary:
                symbol = cm.group(1)
                summary = _first_doc_line(lines, i)
            mm = _JAVA_STATIC_METHOD_RE.match(ln)
            if mm:
                ret, name, params = mm.group(1).strip(), mm.group(2), " ".join(mm.group(3).split())
                if name == "main":
                    continue
                methods.append({
                    "name": name,
                    "line": i + 1,
                    "signature": f"{ret} {name}({params})",
                    "doc": _first_doc_line(lines, i),
                })
    elif ext in (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs"):
        for i, ln in enumerate(lines):
            m1 = _TS_EXPORT_FN_RE.match(ln)
            m2 = _TS_EXPORT_CONST_FN_RE.match(ln) if not m1 else None
            mm = m1 or m2
            if mm:
                name = mm.group(1)
                params = " ".join(mm.group(2).split())
                ret = (mm.group(3) or "").strip()
                sig = f"{name}({params})" + (f": {ret}" if ret else "")
                methods.append({
                    "name": name,
                    "line": i + 1,
                    "signature": sig,
                    "doc": _first_doc_line(lines, i),
                })
        if methods and not summary:
            summary = methods[0]["doc"]
    elif ext == ".py":
        for i, ln in enumerate(lines):
            mm = _PY_DEF_RE.match(ln)
            if mm:
                name = mm.group(1)
                params = " ".join(mm.group(2).split())
                ret = (mm.group(3) or "").strip()
                sig = f"{name}({params})" + (f" -> {ret}" if ret else "")
                methods.append({
                    "name": name,
                    "line": i + 1,
                    "signature": sig,
                    "doc": _py_docstring(lines, i),
                })
    elif ext == ".go":
        for i, ln in enumerate(lines):
            mm = _GO_FUNC_RE.match(ln)
            if mm:
                name = mm.group(1)
                params = " ".join(mm.group(2).split())
                ret = " ".join(mm.group(3).split())
                sig = f"{name}({params})" + (f" {ret}" if ret else "")
                methods.append({
                    "name": name,
                    "line": i + 1,
                    "signature": sig,
                    "doc": _first_doc_line(lines, i),
                })

    if not methods:
        return None
    truncated = len(methods) > _MAX_METHODS_PER_FILE
    kept = methods[:_MAX_METHODS_PER_FILE]
    return {
        "symbol": symbol,
        "path": rel,
        "lang": lang,
        "category": _categorize(rel, symbol, kept),
        "summary": summary,
        "method_count": len(methods),
        "truncated": truncated,
        "methods": kept,
    }


def _scan_known_libs(root: Path, files: list[str]) -> list[dict]:
    found: dict[str, dict] = {}
    for rel in files:
        if _TEST_PATH_RE.search(rel):      # 测试夹具里的样例清单不是项目真实依赖（与 _is_infra_candidate 同口径）
            continue
        name = Path(rel).name
        if name == "pom.xml" or name.startswith("build.gradle"):
            text = read_text(root / rel)
            if name == "pom.xml":
                text = re.sub(r"<!--.*?-->", "", text, flags=re.S)          # 注释里提到的库不算已引入
                text = re.sub(r"<exclusions>.*?</exclusions>", "", text, flags=re.S)   # 被排除的依赖不算已引入
                # dependencyManagement 只锁版本、不把库放上编译类路径（没在 <dependencies> 里用就没引入）：整段剥掉再认
                text = re.sub(r"<dependencyManagement>.*?</dependencyManagement>", "", text, flags=re.S)
            else:
                text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
                text = re.sub(r"//[^\n]*", "", text)
                text = re.sub(r"\bexclude\b[^\n]*", "", text)     # Gradle 的 exclude 是排除、不是引入（含嵌在 configurations.all { … } 里的）：从 exclude 起剥到行尾再认
            for key, desc, cat in _KNOWN_JAVA_LIBS:
                if key in text and key not in found:
                    found[key] = {"name": key, "stack": "java", "category": cat, "summary": desc, "from": rel}
        elif name == "package.json":
            try:
                pkg = json.loads(read_text(root / rel).lstrip("﻿"))
            except ValueError:
                continue
            if not isinstance(pkg, dict):      # 合法 JSON 但不是对象（[]、字符串、null）：不是清单，跳过，不 AttributeError 裸崩
                continue
            deps = {}
            for sec in ("dependencies", "devDependencies"):
                if isinstance(pkg.get(sec), dict):
                    deps.update(pkg[sec])
            for key, desc, cat in _KNOWN_JS_LIBS:
                if key in deps and key not in found:
                    found[key] = {"name": key, "stack": "ts", "category": cat, "summary": desc, "from": rel}
    return [found[k] for k in sorted(found)]


def parse_infra_notes(text: str) -> dict[str, list[str]]:
    """只解析 knowledge/infra-notes.md 的「## 生效区」下的 `### <key>` 补注。
    围栏里的示例标题不算数；## / ### 后的空格数不限（「##  生效区」也认）。"""
    notes: dict[str, list[str]] = {}
    in_active = False
    cur_key: str | None = None
    fence = 0
    for raw in text.splitlines():
        fence, is_fence_line = fence_state(fence, raw)
        if fence or is_fence_line:
            continue
        s = raw.strip()
        m = re.match(r"##\s+(.*)", s)
        if m:
            in_active = m.group(1).strip().startswith("生效区")
            cur_key = None
            continue
        if not in_active:
            continue
        m3 = re.match(r"###\s+(.*)", s)
        if m3:
            cur_key = m3.group(1).strip()
            if cur_key:
                notes.setdefault(cur_key, [])
            continue
        if cur_key and s:
            notes[cur_key].append(s)
    return {k: v for k, v in notes.items() if v}


def build_infra(root: Path, files: list[str], cfg: dict | None = None) -> tuple[dict, str]:
    """构建确定性基础设施清单 -> (infra_json_dict, infra_md_text)。不写盘。"""
    cfg = cfg or {}
    ignore = list(cfg.get("ignore_globs", [])) + list(DEFAULT_IGNORE)
    infra_cfg = cfg.get("infra") if isinstance(cfg.get("infra"), dict) else {}
    include_globs = [str(g) for g in (infra_cfg.get("include_globs") or [])]
    exclude_globs = [str(g) for g in (infra_cfg.get("exclude_globs") or [])]

    usable = [f for f in sorted(files) if not matches(f, ignore)]
    items: list[dict] = []
    for rel in usable:
        if not _is_infra_candidate(rel, include_globs, exclude_globs):
            continue
        entry = _extract_file_entry(root, rel)
        if entry:
            items.append(entry)
    items.sort(key=lambda x: (x["category"], x["symbol"].lower(), x["path"]))
    total_items = len(items)
    items_truncated = total_items > _MAX_INFRA_FILES
    items = items[:_MAX_INFRA_FILES]

    libs = _scan_known_libs(root, usable)
    notes_path = root / INFRA_NOTES
    # 严格读：宽解码会把 GBK 存的补注变成 U+FFFD 垃圾渲染进 infra.md，漂移比对还是自己比自己——报错停下一次就修了
    notes = parse_infra_notes(read_exact(notes_path)) if notes_path.is_file() else {}

    doc = {
        "kw_version": KW_VERSION,
        "total_items": total_items,
        "truncated": items_truncated,
        "items": items,
        "libraries": libs,
        "notes": notes,
    }
    md = render_infra_md(doc)
    return doc, md


def render_infra_md(doc: dict) -> str:
    lines = [
        "# 基础设施与公共工具清单（自动生成，勿手改）",
        "",
        "> 由 `kw.py infra --write` 确定性生成。编写确定性极高的小方法/工具类/业务无关逻辑前先查本清单；人工推荐/禁用约定写在 `knowledge/infra-notes.md` 的生效区。",
        "",
    ]
    if doc["notes"]:
        lines.append("## 团队人工约定（来自 `infra-notes.md` 生效区）")
        lines.append("")
        for key in sorted(doc["notes"]):
            lines.append(f"### {key}")
            for ln in doc["notes"][key]:
                lines.append(f"- {ln}")
            lines.append("")

    if doc["libraries"]:
        lines.append("## 已引入公共工具库")
        lines.append("")
        lines.append("| 库名 | 栈 | 类别 | 用途 | 声明位置 |")
        lines.append("|---|---|---|---|---|")
        for lib in doc["libraries"]:
            lines.append(f"| `{lib['name']}` | {lib['stack']} | {lib['category']} | {lib['summary']} | `{lib['from']}` |")
        lines.append("")

    total = doc.get("total_items", len(doc["items"]))
    lines.append(f"## 仓库内公共工具与辅助类（共 {total} 项）")
    lines.append("")
    if doc.get("truncated"):
        lines.append(f"> 超过清单上限 {_MAX_INFRA_FILES} 项，只列前 {len(doc['items'])} 项；其余用 wiki.json 的 infra.include_globs / exclude_globs 缩小范围分批看。")
        lines.append("")
    if not doc["items"]:
        lines.append("（未自动识别到公共工具类；可在 `knowledge/wiki.json` 的 `infra.include_globs` 中显式补充路径）")
        lines.append("")
    else:
        by_cat: dict[str, list[dict]] = {}
        for it in doc["items"]:
            by_cat.setdefault(it["category"], []).append(it)
        for cat in sorted(by_cat):
            lines.append(f"### {cat}")
            lines.append("")
            for it in by_cat[cat]:
                head = f"- **`{it['symbol']}`**（`{it['path']}`）"
                if it["summary"]:
                    head += f" — {it['summary']}"
                lines.append(head)
                for m in it["methods"][:12]:
                    doc_s = f" — {m['doc']}" if m["doc"] else ""
                    lines.append(f"  - `L{m['line']}` `{m['signature']}`{doc_s}")
                if it["method_count"] > 12:
                    more = ("完整列表见 `knowledge/infra.json`" if it["method_count"] <= _MAX_METHODS_PER_FILE
                            else "前 %d 个见 `knowledge/infra.json`，其余读源码" % _MAX_METHODS_PER_FILE)
                    lines.append(f"  - … 共 {it['method_count']} 个导出方法，{more}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def infra_drifted(root: Path, files: list[str], cfg: dict | None = None) -> bool:
    """仅当仓库已启用 knowledge/infra.json 时检查是否存在漂移。"""
    jpath = root / INFRA_NAME
    if not jpath.is_file():
        return False
    doc, md = build_infra(root, files, cfg)
    want_j = stable_json(doc)
    try:
        cur_j = jpath.read_text(encoding="utf-8-sig")
        cur_m = (root / INFRA_MD).read_text(encoding="utf-8-sig") if (root / INFRA_MD).is_file() else ""
    except (OSError, ValueError):
        return True
    # 行尾统一再比：CRLF 的 checkout 内容没动不算漂移（与卡片索引同口径）
    return to_lf(cur_j) != to_lf(want_j) or to_lf(cur_m) != to_lf(md)


def cmd_infra(args) -> int:
    from .util import CONFIG_NAME, load_config

    if getattr(args, "json", False) and getattr(args, "write", False):
        raise KwError("--json 只输出结果、不落盘：要写就去掉 --json")
    raw = Path(args.repo)
    if not raw.is_dir():
        raise KwError("--repo 目录不存在：%s" % args.repo)
    files, root = repo_files(raw.resolve())
    cfg = load_config(root) if (root / CONFIG_NAME).is_file() else {}
    doc, md = build_infra(root, files, cfg)

    if getattr(args, "json", False):
        sys.stdout.write(stable_json(doc))
        return 0

    lines = [
        "基础设施清单：仓库内工具类 %d 项%s，已引入公共库 %d 个，人工补注 %d 条。"
        % (doc.get("total_items", len(doc["items"])),
           "（超过上限 %d，只列前 %d 项）" % (_MAX_INFRA_FILES, len(doc["items"])) if doc.get("truncated") else "",
           len(doc["libraries"]), len(doc["notes"]))
    ]
    by_cat: dict[str, int] = {}
    for it in doc["items"]:
        by_cat[it["category"]] = by_cat.get(it["category"], 0) + 1
    if by_cat:
        lines.append("  分类：" + "、".join("%s %d" % kv for kv in sorted(by_cat.items())))
    if doc["libraries"]:
        lines.append("  公共库：" + "、".join(lib["name"] for lib in doc["libraries"]))

    if not getattr(args, "write", False):
        lines.append("（未写文件；确认后加 --write 落盘 %s 与 %s）" % (INFRA_NAME, INFRA_MD))
        sys.stdout.write("\n".join(lines) + "\n")
        return 0

    # write_if_changed 已把 OSError 收成 KwError（cli 只认它），这里不再包一层永不命中的 except OSError
    st_j = write_if_changed(root / INFRA_NAME, stable_json(doc))
    st_m = write_if_changed(root / INFRA_MD, md)
    created_notes = ""
    if not (root / INFRA_NOTES).exists():
        write_if_changed(root / INFRA_NOTES, INFRA_NOTES_DEFAULT)
        created_notes = "；已创建 %s（团队约定写这里）" % INFRA_NOTES
    lines.append("落盘：%s（%s）、%s（%s）%s。" % (INFRA_NAME, st_j, INFRA_MD, st_m, created_notes))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0
