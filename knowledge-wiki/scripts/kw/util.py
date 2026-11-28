"""通用工具：常量、路径 glob、仓库文件清单、稳定输出、配置读写、错误类型。

其它模块都依赖这里；这里不依赖任何兄弟模块。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote
from functools import lru_cache


KW_VERSION = "0.1.0"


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


AGENTS_START = "<!-- knowledge-wiki:start -->"


AGENTS_END = "<!-- knowledge-wiki:end -->"


FUNC_KINDS = frozenset(["method", "function"])


CLASS_KINDS = frozenset(["class", "struct", "interface", "enum", "trait", "impl"])


# 永远不进"代码全集"的目录：本技能与其它工具的产物。
BUILTIN_IGNORE = [
    ".codegraph/**", "graphify-out/**", ".repowise/**",
    "knowledge/entries/**", "knowledge/template/**", "knowledge/cards/**", "openwiki/.claims/**",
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
    "**/*.test.tsx", "**/*.spec.ts", "**/test_*.py", "**/*_test.py", "**/conftest.py",
    "**/*Test.java", "**/*Tests.java", "**/*IT.java", "**/*Test.kt", "**/*Test.scala",
]

# 测试用例本身不算基础设施（哪怕它放在 infrastructure/ 下面）；测试夹具才算。
TEST_CASE_GLOBS = [
    "**/*Test.java", "**/*Tests.java", "**/*IT.java", "**/*Test.kt", "**/*.test.ts",
    "**/*.test.tsx", "**/*.spec.ts", "**/*_test.go", "**/test_*.py", "**/*_test.py", "**/tests.rs",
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
    """把路径 glob 编译成正则。`**` 跨目录，`*` 不跨；不含 `/` 的模式按文件名匹配。"""
    p = pattern.replace("\\", "/").strip()
    if p.startswith("./"):
        p = p[2:]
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
        out.append(re.escape(c))
        i += 1
    body = "".join(out)
    if "/" not in p:
        body = "(?:.*/)?" + body
    if dir_only:
        body = body + "(?:/.*)?"
    return re.compile("^" + body + "$")


def matches(path, patterns):
    return any(glob_regex(p).match(path) for p in patterns)


def run(cmd, cwd=None, timeout=120):
    """跑一条外部命令，成功返回 stdout 文本，失败返回 None。不抛异常。"""
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None


def repo_root(repo):
    top = run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"])
    return Path(top.strip()) if top else Path(repo)


def repo_files(repo):
    """代码全集：(相对路径列表, 仓库根)。git 仓库取已跟踪 + 未跟踪未忽略；否则走目录。"""
    repo = Path(repo)
    top = run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"])
    files = None
    if top:
        out = run(["git", "-C", str(top), "ls-files", "-z", "--cached", "--others",
                   "--exclude-standard"])
        if out is not None:
            files = sorted({f for f in out.split("\0") if f})
        root = Path(top.strip())
    if files is None:
        root = repo.resolve()
        files = []
        for dp, dns, fns in os.walk(str(root)):
            dns[:] = sorted(d for d in dns if d not in JUNK_DIRS)
            for fn in fns:
                rel = os.path.relpath(os.path.join(dp, fn), str(root))
                files.append(rel.replace(os.sep, "/"))
        files.sort()
    files = [f for f in files if not matches(f, BUILTIN_IGNORE)]
    return files, root


def read_text(path, cap=4 * 1024 * 1024):
    try:
        with open(str(path), "rb") as fh:
            data = fh.read(cap)
    except OSError:
        return ""
    return data.decode("utf-8", "replace")


def stable_json(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_if_changed(path, text):
    """内容相同就不写（保 mtime、保 git 安静）。返回 written / same。"""
    path = Path(path)
    new = text.encode("utf-8")
    if path.exists() and path.read_bytes() == new:
        return "same"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(new)
    return "written"


def md_path(path):
    """Markdown 链接里的相对路径：空格、括号、方括号要转义，否则链接会在第一个括号处断掉
    （Next 的路由分组目录 app/(app)/(create)/create/page.tsx）。"""
    return quote(str(path).replace(os.sep, "/"), safe="/")


def safe_name(name, maxlen=80):
    s = re.sub(r"[^0-9A-Za-z一-鿿._-]+", "-", name).strip("-.")
    return (s or "unnamed")[:maxlen]


def short_hash(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def detect_host(root):
    url = run(["git", "-C", str(root), "remote", "get-url", "origin"])
    if not url:
        return "none"
    u = url.strip().lower()
    for key in ("gitee", "github", "gitlab", "codeberg", "bitbucket"):
        if key in u:
            return key
    return "other"


def tier_of(module, tiers):
    """模块归属哪一档（wiki.json 可选的 tiers）：按序匹配模块路径，首个命中即归属；
    配了却全不中时归末档（末档兜底）；没配 tiers 返回 None（目录平铺）。"""
    if not tiers:
        return None
    for t in tiers:
        if matches(module, t.get("match", [])):
            return t.get("id", "misc")
    return tiers[-1].get("id", "misc")


def load_config(root):
    path = Path(root) / CONFIG_NAME
    if not path.exists():
        raise ConfigMissing("缺 %s：先运行 kw.py stack --repo <仓库> --write 生成配置" % CONFIG_NAME)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ConfigMissing("%s 不是合法 JSON：%s" % (CONFIG_NAME, e))


def module_of(path, modules):
    """文件属于哪个模块：取路径前缀最长的模块；都不是就取一级目录。"""
    best = None
    for m in modules:
        mp = m.get("path", ".") if isinstance(m, dict) else str(m)
        if mp in (".", ""):
            if best is None:
                best = mp
            continue
        if (path + "/").startswith(mp.rstrip("/") + "/") and (best is None or len(mp) > len(best)):
            best = mp
    if best is not None:
        return best
    return path.split("/", 1)[0] if "/" in path else "."


LINE_CACHE = {}


def file_lines(root, path):
    if path not in LINE_CACHE:
        LINE_CACHE[path] = read_text(Path(root) / path).split("\n")
    return LINE_CACHE[path]


SKELETON_LANG = {
    ".java": "java", ".kt": "kotlin", ".ts": "ts", ".tsx": "ts", ".mts": "ts", ".cts": "ts",
    ".js": "ts", ".jsx": "ts", ".mjs": "ts", ".cjs": "ts", ".go": "go", ".rs": "rust", ".py": "python",
    ".vue": "vue",
}


def lang_of(path):
    name = path.rsplit("/", 1)[-1]
    return SKELETON_LANG.get("." + name.rsplit(".", 1)[-1].lower()) if "." in name else None


def gitignored(root, entry):
    p = Path(root) / ".gitignore"
    return p.exists() and any(l.strip() == entry for l in p.read_text(encoding="utf-8").split("\n"))
