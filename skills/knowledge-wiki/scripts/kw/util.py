"""通用工具：常量、路径 glob、仓库文件清单、稳定输出、配置与入口索引读取、错误类型。

其它模块都依赖这里；这里不依赖任何兄弟模块。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote
from functools import lru_cache


# 写进每个生成物（entries.json、manifest.json、入口索引页的 generated_by）。生成物的格式或规则变了就升它：
# doctor 拿它比对，旧版引擎写的产物会被点名要求重生成。0.1.0 之前的几轮改版（入口索引分层、角色模板、
# 登记表）都没升过，所以从前的产物认不出新旧——0.2.0 起才算数。
KW_VERSION = "0.4.0"


KW_HOME = Path(__file__).resolve().parents[2]        # scripts/kw/util.py → 技能根目录


CONFIG_NAME = "knowledge/wiki.json"


# 入口索引目录
ENTRIES_DIR = "knowledge/entries"


ENTRIES_NAME = "knowledge/entries/entries.json"


TEMPLATE_DIR = "knowledge/template"


NOTES_NAME = "knowledge/template/NOTES.md"


# 知识卡片：功能登记表、卡片目录、证据指纹（脚本写的行段哈希）
CARDS_NAME = "knowledge/cards.json"


CARDS_DIR = "knowledge/cards"


EVIDENCE_NAME = "knowledge/cards/evidence.json"


# 问题清单：每批写完卡之后记下走查发现的问题（agent 填，脚本留位、催填）
FINDINGS_NAME = "knowledge/cards/问题清单.md"


# 缺卡清单：登记表里有、还没有卡的功能（脚本写，--write 时重写；没有缺卡就删）
MISSING_NAME = "knowledge/cards/缺卡清单.md"


# 卡片索引：每张卡开头的标签与卡片的位置、按标签反查（脚本写，--write 时重写；没有卡就删）
INDEX_NAME = "knowledge/cards/index.md"


# 依赖台账：功能与契约、表、主题、缓存、外部系统之间的依赖（脚本写；ledger.md 是它的人读视图，--write 时一起重写）
LEDGER_NAME = "knowledge/ledger.json"

LEDGER_MD = "knowledge/ledger.md"

# 治理规则基线：存量违规冻在这里，之后 kw.py rules 只报新增（脚本写，--freeze --write 时重写）
RULES_BASELINE = "knowledge/rules-baseline.json"

# 基础设施/公共工具清单：供详细逻辑实现与日常编码优先查复用（脚本写 infra.json/infra.md；infra-notes.md 仅人工生效区合并）
INFRA_NAME = "knowledge/infra.json"
INFRA_MD = "knowledge/infra.md"
INFRA_NOTES = "knowledge/infra-notes.md"


AGENTS_START = "<!-- knowledge-wiki:start -->"


AGENTS_END = "<!-- knowledge-wiki:end -->"


FUNC_KINDS = frozenset(["method", "function"])


CLASS_KINDS = frozenset(["class", "struct", "interface", "enum", "trait", "impl"])


VAR_KINDS = frozenset(["field", "variable", "constant", "property"])


# 永远不进"代码全集"的目录：本技能与其它工具的产物。
BUILTIN_IGNORE = [
    ".codegraph/**", "graphify-out/**", ".repowise/**",
    "knowledge/entries/**", "knowledge/template/**", "knowledge/cards/**", "openwiki/.claims/**",
    "knowledge/ledger.json", "knowledge/ledger.md",
    "knowledge/infra.json", "knowledge/infra.md", "knowledge/infra-notes.md",
]


JUNK_DIRS = frozenset([
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".gradle", ".idea",
    ".codegraph", "graphify-out", ".repowise", ".cache", ".mypy_cache", ".ruff_cache",
])


# 默认的生成物/依赖忽略项；codegraph 的 generated 标记是另一道闸。
# build/ 不在这里：它只在 Gradle 模块下才是产物目录，`kw.py stack` 按模块加（前端的 build/ 是构建脚本，src/views/**/build/ 是页面）。
DEFAULT_IGNORE = [
    "**/node_modules/**", "**/dist/**", "**/target/**",
    "**/*.pb.go", "**/*_pb2.py", "**/*_pb2_grpc.py", "**/generated/**", "**/*.gen.ts",
]


EXT_LANG = {
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".groovy": "groovy",
    ".ts": "typescript", ".tsx": "tsx", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".rs": "rust", ".go": "go", ".py": "python", ".pyi": "python",
    ".proto": "proto", ".sql": "sql", ".vue": "vue", ".svelte": "svelte",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cs": "csharp", ".swift": "swift",
}


TEST_GLOBS = [
    "**/src/test/**", "**/src/it/**", "**/src/integrationTest/**", "**/tests/**",
    "**/test/**", "**/__tests__/**", "**/spec/**", "**/*_test.go", "**/*.test.ts",
    "**/*.test.tsx", "**/*.spec.ts", "**/*.spec.tsx", "**/*.spec.js", "**/*.test.js", "**/*.test.jsx", "**/test_*.py",
    "**/*_test.py", "**/conftest.py",
    "**/*Test.java", "**/*Tests.java", "**/*IT.java", "**/*Test.kt", "**/*Test.scala",
]

# 测试用例本身不算基础设施（哪怕它放在 infrastructure/ 下面）；测试夹具才算。
TEST_CASE_GLOBS = [
    "**/*Test.java", "**/*Tests.java", "**/*IT.java", "**/*Test.kt", "**/*.test.ts",
    "**/*.test.tsx", "**/*.spec.ts", "**/*.spec.tsx", "**/*.spec.js", "**/*_test.go",
    "**/test_*.py", "**/*_test.py", "**/tests.rs",
]


MANIFEST_NAMES = frozenset([
    "build.gradle.kts", "build.gradle", "pom.xml", "package.json", "go.mod",
    "pyproject.toml", "Cargo.toml",
])


class KwError(Exception):
    """给用户看的错误：一句话说清缺什么、下一步做什么。"""


class ConfigMissing(KwError):
    pass


class IndexUnavailable(KwError):
    pass


@lru_cache(maxsize=None)
def glob_regex(pattern):
    """把路径 glob 编译成正则。`**` 跨目录，`*` 不跨，`?`/`[...]` 照 gitignore 的方言；
    不含 `/` 的模式按文件名匹配（前导 `/` 是根锚定——路径都是仓库相对的，剥掉后按整条路径匹配）。"""
    p = pattern.replace("\\", "/").strip()
    if p.startswith("./"):
        p = p[2:]
    anchored = p.startswith("/")          # 照 gitignore 习惯写 /dist/** 的：剥掉 / 就对上相对路径，别静默不生效
    p = p.lstrip("/")
    dir_only = p.endswith("/")
    p = p.rstrip("/")
    out = []
    i = 0
    while i < len(p):
        c = p[i]
        if c == "*":
            if p[i:i + 3] == "**/":
                out.append("(?:.*/)?")
                i += 3
                continue
            if p[i:i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
            continue
        if c == "?":
            out.append("[^/]")
            i += 1
            continue
        if c == "[":
            j = i + 1
            neg = p[j:j + 1] in ("!", "^")
            j += 1 if neg else 0
            if p[j:j + 1] == "]":          # 紧跟的 ] 是字符本身（fnmatch 口径），[]a] 匹配 ] 或 a
                j += 1
            k = p.find("]", j)
            if k != -1:                    # 没闭合的 [ 是字面量（fnmatch 口径）
                inner = p[i + (2 if neg else 1):k].replace("\\", "\\\\").replace("]", "\\]")
                out.append("[" + ("^" if neg else "") + inner + "]")
                i = k + 1
                continue
        out.append(re.escape(c))
        i += 1
    body = "".join(out)
    if "/" not in p and not anchored:
        body = "(?:.*/)?" + body
    if dir_only:
        body = body + "(?:/.*)?"
    try:
        return re.compile("^" + body + "$")
    except re.error as e:              # `[...]` 的内容是原样拼进去的：倒序的范围（[z-a]、[9-0]）编译不过——点名是哪条 glob，不当裸栈崩掉整个命令
        raise KwError("glob 写得不对（%s）：%s" % (pattern, e))


def matches(path, patterns):
    return any(glob_regex(p).match(path) for p in patterns)


def run(cmd, cwd=None, timeout=120, errors="replace"):
    """跑一条外部命令，成功返回 stdout 文本，失败返回 None。不抛异常。"""
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.decode("utf-8", errors) if p.returncode == 0 else None


def repo_root(repo):
    top = run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"])
    return Path(top.strip()) if top else Path(repo)


def repo_files(repo):
    """代码全集：(相对路径列表, 仓库根)。git 仓库取已跟踪 + 未跟踪未忽略；否则走目录。"""
    repo = Path(repo)
    # surrogateescape：文件名不是 UTF-8 时保住原始字节（replace 会造出盘上不存在的假路径，文件从所有扫描里静默消失）
    top = (run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
               errors="surrogateescape") or "").strip()   # 带着结尾换行去 -C，git 必败
    files = None
    if top:
        out = run(["git", "-C", top, "ls-files", "-z", "--cached", "--others",
                   "--exclude-standard"], errors="surrogateescape")
        if out is None:
            # 是 git 仓库却列不出文件（git 出错、大仓库超过 120 秒）：不悄悄改按目录遍历——它的范围与 git 的不同
            # （被忽略的产物算进来），--write 会照另一个范围重写整份索引，下一次又换回来
            raise KwError("git ls-files 列不出 %s 的文件（git 出错，或仓库太大超过了 120 秒）：在仓库根跑一次 git ls-files 看原因" % top)
        files = sorted({f for f in out.split("\0") if f})
        root = Path(top)
    if files is None:
        root = repo.resolve()
        files = []

        def denied(e):
            raise KwError("目录读不了（%s）：修好权限再重跑——静默跳过会让里面的代码从清单里消失" % e.filename)

        for dp, dns, fns in os.walk(str(root), onerror=denied):
            dns[:] = sorted(d for d in dns if d not in JUNK_DIRS)
            for fn in fns:
                rel = os.path.relpath(os.path.join(dp, fn), str(root))
                files.append(rel.replace(os.sep, "/"))
        files.sort()
    files = [f for f in files if not matches(f, BUILTIN_IGNORE)]
    return files, root


READ_CAP = 4 * 1024 * 1024      # read_text 的默认上限


def _size(n):
    """字节数写给人看：整除就用大单位（4MB、8KB），不然写多少字节。"""
    for unit, scale in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= scale and n % scale == 0:
            return "%d%s" % (n // scale, unit)
    return "%dB" % n


def cut_utf8(data, cap):
    """读进来的字节按上限截断（read 多读的 1 字节用来判断超没超）：不超过上限的原样返回。
    刀口落在多字节字符中间时整只丢掉末尾字符，不让 replace 塞个 U+FFFD 进内容。按上限读源文件的都走这里（read_text、Graph._source）。"""
    if len(data) <= cap:
        return data
    data = data[:cap]
    j = len(data) - 1
    while j >= 0 and (data[j] & 0xC0) == 0x80:
        j -= 1
    if j >= 0 and data[j] & 0x80 and len(data) - j < 2 + (data[j] >= 0xE0) + (data[j] >= 0xF0):
        data = data[:j]
    return data


def read_text(path, cap=None):
    """整个文件读成文本。cap 缺省用默认上限并在超限时提醒（行号、行段指纹对 4MB 之后的内容全是错的）；
    显式给 cap 的调用方本来就只要开头（认生成标记、认栈、看卡片抬头、全文搜索），文件比上限长是常态，静默截断。"""
    warn = cap is None
    cap = READ_CAP if warn else cap
    try:
        with open(str(path), "rb") as fh:
            data = fh.read(cap + 1)
    except OSError:
        return ""
    if len(data) > cap:
        if warn:
            sys.stderr.write("kw: %s 超过 %s，只按前 %s 算——后面的行号与行段指纹不准\n"
                             % (path, _size(READ_CAP), _size(READ_CAP)))
        data = cut_utf8(data, cap)
    return data.decode("utf-8", "replace")


def read_exact(path):
    """要写回去的文件（接线文件）原样读成文本：行尾不翻译，保住 CRLF；UTF-8 解不了就抛 KwError——
    宁可停下，不把别人的文件按替换后的内容写坏。"""
    try:
        return Path(path).read_bytes().decode("utf-8")
    except OSError as e:
        raise KwError("%s 读不了（%s）" % (path, e))
    except UnicodeDecodeError as e:
        raise KwError("%s 不是 UTF-8，读不了（%s）：先转成 UTF-8" % (path, e))


def stable_json(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_if_changed(path, text):
    """内容相同就不写（保 mtime、保 git 安静）。返回 written / same。
    同目录临时文件 + os.replace 落盘：磁盘满、中断不会把旧文件截成半写。
    写不了（只读、磁盘满）抛 KwError：下游只认它（cli 只捕它），OSError 漏出去就是裸栈——收在这里，调用点不用各自包。"""
    path = Path(path)
    new = text.encode("utf-8", "surrogateescape")   # 清单里的非 UTF-8 文件名（surrogateescape）原样落盘，不在这里崩
    tmp = None
    try:
        if path.exists() and path.read_bytes() == new:
            return "same"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(new)
        if path.exists():
            if not os.access(path, os.W_OK):
                raise KwError("%s 写不了（只读文件）：修好再重跑 --write" % path)
            os.chmod(tmp, path.stat().st_mode & 0o777)   # mkstemp 给的是 0600：保住目标文件原来的权限位
        os.replace(tmp, path)
        tmp = None
    except OSError as e:
        raise KwError("%s 写不了（%s）：修好再重跑 --write" % (path, e))
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return "written"


def md_path(path):
    """Markdown 链接里的相对路径：空格、括号、方括号要转义，否则链接会在第一个括号处断掉
    （Next 的路由分组目录 app/(app)/(create)/create/page.tsx）。"""
    return quote(os.fsencode(str(path)).replace(os.sep.encode(), b"/"), safe=b"/")


def safe_name(name, maxlen=80):
    s = re.sub(r"[^0-9A-Za-z一-鿿._-]+", "-", name).strip("-.")
    return (s or "unnamed")[:maxlen]


def short_hash(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


HOSTS = ("gitee", "github", "gitlab", "codeberg", "bitbucket")


def host_key(url):
    """远端地址 → 托管方（HOSTS 之一）；地址为空是 none，认不出是 other。
    只看主机名——路径里带的字样不算（git@github.com:acme/gitee-mirror.git 是 github）。
    主机名按「.」拆开后，有一段等于 key（git@gitee.com、git@ssh.github.com），或是 key 带一串数字的镜像域名（gitee199.com），就算。"""
    u = (url or "").strip().lower()
    if not u:
        return "none"
    m = re.search(r"://([^/?#]+)", u)
    if m:                                     # 带协议：// 之后、第一个 / ? # 之前是「用户信息@主机:端口」——路径里的 @ 不在其中
        a = m.group(1).rsplit("@", 1)[-1]
        if a.startswith("["):
            j = a.find("]")                 # 缺 ] 的坏地址不裸崩：退回按冒号取主机，认不出就是 other
            host = a[1:j] if j != -1 else a.split(":", 1)[0]
        else:
            host = a.split(":", 1)[0]
    else:                                     # scp 写法：「用户@主机:路径」；本地路径取不到主机
        m = re.match(r"(?:[^/:@]+@)?(\[[^\]]+\]|[^/:]+):", u)
        host = m.group(1) if m else ""
    labels = host.strip("[]").split(".")
    for key in HOSTS:
        if any(label == key or re.fullmatch(key + r"\d+", label) for label in labels):
            return key
    return "other"


def detect_host(root):
    return host_key(run(["git", "-C", str(root), "remote", "get-url", "origin"]))


def tier_of(module, tiers):
    """模块归属哪一档（wiki.json 可选的 tiers）：按序匹配模块路径，首个命中即归属；
    配了却全不中时归末档（末档兜底）；没配 tiers 返回 None（目录平铺）。"""
    if not tiers:
        return None
    for t in tiers:
        if matches(module, t.get("match", [])):
            return t.get("id", "misc")
    return tiers[-1].get("id", "misc")


def _strs(items):
    """列表，且每一项都是非空字符串。"""
    return isinstance(items, list) and all(isinstance(x, str) and x for x in items)


def load_config(root):
    """wiki.json。缺了、JSON 坏了、手改坏了形状都抛 KwError（一句话说清哪个键该是什么样）——
    下游各命令都是直接下标取、当列表用，tiers 写成 ["frontend"]、列表清成 null 的话那里会裸崩。"""
    path = Path(root) / CONFIG_NAME
    if not path.exists():
        raise ConfigMissing("缺 %s：先运行 kw.py stack --repo <仓库> --write 生成配置" % CONFIG_NAME)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as e:                          # 读不了（权限、该是文件的地方是目录）：下游只认 KwError，OSError 漏出去就是裸栈
        raise ConfigMissing("%s 读不了（%s）" % (CONFIG_NAME, e))
    except ValueError as e:
        raise ConfigMissing("%s 不是合法 JSON：%s" % (CONFIG_NAME, e))
    if not isinstance(cfg, dict):
        raise KwError("%s 要是对象，现在是 %s" % (CONFIG_NAME, json.dumps(cfg, ensure_ascii=False)[:120]))
    shown = lambda v: json.dumps(v, ensure_ascii=False)[:120]     # noqa: E731

    def bad(key, want):
        raise KwError("%s 的 %s 要是%s，现在是 %s" % (CONFIG_NAME, key, want, shown(cfg.get(key))))

    for key in ("ignore_globs", "stacks", "suspect_ignore"):
        if key in cfg and not _strs(cfg[key]):
            bad(key, "字符串列表（如 [\"**/Modal.tsx\"]）")
    if "infra" in cfg:
        if not isinstance(cfg["infra"], dict):
            bad("infra", "对象（include_globs / exclude_globs 是字符串列表）")
        for key in ("include_globs", "exclude_globs"):
            if key in cfg["infra"] and not _strs(cfg["infra"][key]):
                raise KwError("%s 的 infra.%s 要是字符串列表，现在是 %s" % (CONFIG_NAME, key, shown(cfg["infra"][key])))
    mods = cfg.get("modules", [])
    if not isinstance(mods, list) or not all(
            (isinstance(m, str) and m) or (isinstance(m, dict) and isinstance(m.get("path", "."), str)
                                           and ("stacks" not in m or _strs(m["stacks"]))) for m in mods):
        bad("modules", "列表（每项是 {\"path\", \"stacks\"} 或路径字符串）")
    for i, m in enumerate(mods):   # 手写成 "svc/" 或 "" 的归一：下游拿模块路径当字典键、按「路径长度 + 1」切模块相对路径，带尾斜杠就对不上
        if isinstance(m, dict):
            m["path"] = m.get("path", ".").rstrip("/") or "."
        else:
            mods[i] = m.rstrip("/") or "."
    for key in ("roles", "extra_entries"):      # 里面的每一项由用到的命令自己细查（说得出第几条错在哪）
        if key in cfg and not isinstance(cfg[key], list):
            bad(key, "列表")
    if "tiers" in cfg:
        if not isinstance(cfg["tiers"], list):
            bad("tiers", "列表（每项是 {\"id\", \"display\", \"match\"}）")
        seen = set()
        for i, t in enumerate(cfg["tiers"]):
            if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not t.get("id"):
                # id 是必写的键：漏了它 tier_of 会归进兜底的 "misc"、tier_ids 却算出 None，两边的目录对不上
                raise KwError("%s 的 tiers 第 %d 项要是对象（如 {\"id\": \"frontend\", \"display\": \"前端\", \"match\": [\"ui\", \"ui/**\"]}），"
                              "现在是 %s" % (CONFIG_NAME, i + 1, shown(t)))
            if t["id"] in seen:             # 重复的 id 让两档静默合成一个：display 后写覆盖前写，第二档的意图无声丢失
                raise KwError("%s 的 tiers 第 %d 项的 id（%s）与前面的档重复：两条合成一档，改成不同的 id" % (CONFIG_NAME, i + 1, t["id"]))
            seen.add(t["id"])
            if isinstance(t.get("match"), str):        # 写成单个 glob 也认：与 ignore_globs、登记表里的 glob 同一口径
                t["match"] = [t["match"]]
            # match 缺了、空了都拦：这样的档永远匹配不上，入口静默全归兜底档（把 match 写成 paths 是前车之鉴）
            if not _strs(t.get("match")) or not t["match"]:
                raise KwError("%s 的 tiers 第 %d 项（%s）的 match 要是 glob 的列表（如 [\"ui\", \"ui/**\"]），现在是 %s"
                              % (CONFIG_NAME, i + 1, t.get("id"), shown(t.get("match"))))
    return cfg


def entry_groups(root):
    """knowledge/entries/entries.json 里的入口组；文件坏了（不是 JSON、形状不对）抛 KwError。"""
    try:
        doc = json.loads((Path(root) / ENTRIES_NAME).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise KwError("%s 读不了，先运行 kw.py entries --write 重生成：%s" % (ENTRIES_NAME, e))
    groups = doc.get("groups") if isinstance(doc, dict) else None      # 缺 groups 键与 groups 不是列表是同一类手改坏：都走下面的重生成报错，不静默当空表
    if groups is None or not isinstance(groups, list):
        raise KwError("%s 里 groups 要是列表，先运行 kw.py entries --write 重生成" % ENTRIES_NAME)
    if any(not _shaped(g, GROUP_SHAPE) or not isinstance(g.get("tier"), (str, type(None))) or not g["entries"]
           or not all(_shaped(e, ENTRY_SHAPE) for e in g["entries"]) for g in groups):
        raise KwError("%s 里的入口组形状不对（缺键、类型不对，或组里没有入口），先运行 kw.py entries --write 重生成" % ENTRIES_NAME)
    return groups


def call_depth(cfg):
    """调用链深度（wiki.json 的 call_depth，默认 3）。手改成不是整数（字符串、小数、true）就给一句话，
    别让 pages / brief 裸崩，也别 int() 一转静默截断（2.9 变 2、true 变 1）。"""
    v = cfg.get("call_depth", 3)
    if not isinstance(v, int) or isinstance(v, bool):
        raise KwError("%s 里 call_depth 要是整数（如 3），现在是 %r" % (CONFIG_NAME, cfg.get("call_depth")))
    return v


# entries.json 里每个入口组、每条入口都得有的键与类型（cmd_entries 写的就是这些）。下游各命令都是直接下标取，
# 手改瘦身过的文件在这里拦下，别让它们 KeyError；少一个键多半是旧版本写的，重跑 entries --write 就对。
GROUP_SHAPE = {"id": str, "stack": str, "module": str, "group": str, "group_name": str, "title": str, "file": str,
               "entries": list, "files": list, "page": str}
ENTRY_SHAPE = {"id": str, "kind": str, "trigger": str, "title": str, "file": str, "line": int, "end_line": int,
               "handler": str, "handler_id": str, "signature": str, "has_doc": bool, "container": bool, "source": str}


def _shaped(obj, shape):
    """obj 是 dict，shape 里的键都在、类型也对（bool 不算 int，null 不算 str）。"""
    return isinstance(obj, dict) and all(type(obj.get(k)) is t for k, t in shape.items())


def eol_of(text):
    """文本原本的行尾，按多数行算：LF 为主混了一行 CRLF 的算 LF；CRLF 为主、末行被 LF 工具追加过的算 CRLF。"""
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def cr_to_lf(text):
    """只有 CR 的旧式行尾统一成 \\n（`(?m)^` 与按 \\n 分行都不认 CR）；混合行尾的原样返回。"""
    return text.replace("\r", "\n") if "\r" in text and "\n" not in text else text


def to_lf(text):
    """行尾全部统一成 \\n（CRLF、孤立的 CR 都算）。只拿来比对内容，不拿来写回——写回按文件原本的行尾。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def fence_state(fence, raw):
    """围栏状态走一步：开的围栏只能被「不短于它」的同一串关上——四反引号块里记着 ``` 示例的，
    按老写法每行一翻，从那里到文件尾的内容全被当成围栏里的跳过；``` 开的围栏 ~~~ 关不上，反过来也一样。
    fence 是开着的围栏长度：正数是反引号围栏，负数是波浪线围栏。→ (新的围栏长度, 这一行是不是开 / 关围栏)"""
    s = raw.lstrip()
    run = len(s) - len(s.lstrip(s[0])) if s[:1] in ("`", "~") else 0
    is_close = fence != 0 and run >= abs(fence) and (fence > 0) == (s[0] == "`") and not s[run:].strip()
    if run >= 3 and (fence == 0 or is_close):
        return (0 if fence else run if s[0] == "`" else -run), True
    return fence, False


def open_fence(text):
    """文件尾还开着的围栏长度（0 = 都闭合了）。开着的围栏延伸到文件尾：它认不出后面的标记，追加的内容也整个落进围栏。"""
    fence = 0
    for ln in cr_to_lf(text).split("\n"):
        fence = fence_state(fence, ln)[0]
    return fence


def fence_closer(fence):
    """关上这个围栏要补的那一串（``` 或 ~~~，长度不短于开着的那个）。"""
    return ("`" if fence > 0 else "~") * abs(fence)


def bare_line(text, want):
    """`want` 独占一行、且不在 ``` 围栏里的那一行是第几行（0 基）；没有返回 -1。
    围栏里的只是示例：CLAUDE.md 引用一段「怎么接线」的代码块时，里面的标记与指针行都不算数（围栏按 fence_state 认）。"""
    fence = 0
    for i, line in enumerate(cr_to_lf(text).split("\n")):
        fence, tog = fence_state(fence, line)
        if not fence and not tog and line.strip() == want:
            return i
    return -1


def agents_pointer(text):
    """CLAUDE.md 里有没有引进 AGENTS.md 的那一行（`@AGENTS.md` 独占一行，render 写的就是这个样子）。
    只按真换行分行：splitlines 还会把 \\x0b、\\x0c 这些当成行尾，一行里夹一个就算「独占一行」了。"""
    return bare_line(text, "@AGENTS.md") >= 0


def module_of(path, modules):
    """文件属于哪个模块：取路径前缀最长的模块（根模块 "." 的前缀长度算 0，不压过单字符目录）；都不是就取一级目录。"""
    def plen(mp):
        return 0 if mp in (".", "") else len(mp.rstrip("/"))

    best = None
    for m in modules:
        mp = m.get("path", ".") if isinstance(m, dict) else str(m)
        if mp in (".", ""):
            if best is None:
                best = mp
            continue
        if (path + "/").startswith(mp.rstrip("/") + "/") and (best is None or plen(mp) > plen(best)):
            best = mp
    if best is not None:
        return best
    return path.split("/", 1)[0] if "/" in path else "."


def walk_tree(base, on_denied=None):
    """os.walk 版的 rglob → (文件, 子目录)，都按路径排序。读不了的子目录不静默跳过（rglob 会吞掉 PermissionError，
    里面的文件从清单里消失、与「没有」分不开），交给 on_denied(相对 base 的路径) 点名；符号链接的子目录不进去，同样点名
    （与 stale 的 claims 走查同口径）。base 自己是指向目录的符号链接照常走。"""
    files, dirs = [], []

    def denied(e):
        if on_denied is not None:
            on_denied(os.path.relpath(e.filename, str(base)))

    for dp, dns, fns in os.walk(str(base), onerror=denied):
        for d in list(dns):
            if (Path(dp) / d).is_symlink():
                if on_denied is not None:
                    on_denied(os.path.relpath(os.path.join(dp, d), str(base)))
                dns.remove(d)
        dirs += [Path(dp) / d for d in dns]
        files += [Path(dp) / f for f in fns]
    return sorted(files), sorted(dirs)


LINE_CACHE = {}


def file_lines(root, path, cap=None):
    key = (str(Path(root)), path, cap)    # 带上仓库根：自检/库模式下一个进程里先后算多个仓库，不能串；cap 也得进键
    if key not in LINE_CACHE:
        # 每个值是一整个文件的行表：万级文件的大仓库跑一遍能攒几百 MB。访问按文件成簇，整个清掉重建只是再读一遍盘
        if len(LINE_CACHE) > 4096:
            LINE_CACHE.clear()
        LINE_CACHE[key] = read_text(Path(root) / path, cap=cap).split("\n")
    return LINE_CACHE[key]


SKELETON_LANG = {
    ".java": "java", ".kt": "kotlin", ".ts": "ts", ".tsx": "ts", ".mts": "ts", ".cts": "ts",
    ".js": "ts", ".jsx": "ts", ".mjs": "ts", ".cjs": "ts", ".go": "go", ".rs": "rust", ".py": "python",
    ".vue": "vue", ".nvue": "vue",        # .nvue：uni-app 的原生渲染页面，栈登记表里有它，这里不认的话模板层当它不存在
}


def lang_of(path):
    name = path.rsplit("/", 1)[-1]
    return SKELETON_LANG.get("." + name.rsplit(".", 1)[-1].lower()) if "." in name else None


def gitignored(root, entry):
    """`.gitignore` 里有没有这一项：`/.codegraph/`、`**/.codegraph/`、`**/.codegraph/**`、`.codegraph/**/`、`.codegraph`、
    `.codegraph/` 是同一项。"""
    def norm(s):
        s = s.strip()
        s = s[3:] if s.startswith("**/") else s
        s = s.strip("/")
        while s.endswith("/**") or s.endswith("/*"):   # 结尾的 /**、/**/、/* 逐个剥掉（目录语义下 dir/* 与 dir/** 等价）
            s = s[:-3] if s.endswith("/**") else s[:-2]
        return s.strip("/")

    p = Path(root) / ".gitignore"
    return p.exists() and any(norm(l) == norm(entry) for l in read_text(p).split("\n"))
