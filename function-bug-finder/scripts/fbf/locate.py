"""函数定位: 把用户给的函数名解析成唯一的声明锚点。

入口只收函数(或 Class.method)。文件、类、包、模块、路径一律拒收 —— 这是
技能的硬边界, 由本模块的 parse_target 强制, 不靠提示词。

声明识别是"按语言一张正则表"的启发式: 不做完整语法分析, 但每个候选都会在
后续 chain 提交里被再次核对(锚点行必须落在函数体行范围内), 所以误报的代价
只是多一个候选, 漏报的代价是用户无法定位 —— 宁多勿漏, 误报交给消歧。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

from . import gitops
from .words import mask_banned

# 语言族 → 扩展名
FAMILIES = {
    "jvm": (".java", ".kt", ".kts", ".scala", ".groovy", ".cs"),
    "js": (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte", ".astro"),
    "python": (".py",),
    "go": (".go",),
    "rust": (".rs",),
    "php": (".php",),
    "ruby": (".rb",),
}
EXT_FAMILY = {ext: fam for fam, exts in FAMILIES.items() for ext in exts}

# 明显不是函数名的输入: 常见文件扩展名(含 Class.method 里方法名恰好像扩展名的情况)
_FILE_EXTS = set(EXT_FAMILY) | {
    ".md", ".json", ".txt", ".yml", ".yaml", ".xml", ".html", ".htm", ".css", ".scss",
    ".less", ".sql", ".sh", ".bat", ".ps1", ".toml", ".ini", ".cfg", ".conf", ".properties",
    ".gradle", ".csv", ".log", ".pyc", ".class", ".jar", ".war", ".png", ".jpg", ".svg",
    ".lock", ".mod", ".sum", ".proto", ".graphql", ".env", ".gitignore", ".editorconfig",
}

SKIP_DIRS = {
    ".git", "node_modules", "target", "build", "dist", "out", "bin", ".idea", ".vscode",
    ".venv", "venv", "__pycache__", ".gradle", ".tox", ".mypy_cache", ".pytest_cache",
    "vendor", "coverage", ".next", ".nuxt", "cmake-build-debug",
}
MAX_FILE_BYTES = 2 * 1024 * 1024

_NAME_RE = re.compile(r"^[A-Za-z_#$][A-Za-z0-9_$]*$")
_QUALIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.]*$")
_TYPE_RE = re.compile(r"(?<![\w$.])(?:class|interface|enum|record|struct|object|trait|type)\s+([A-Za-z_][\w]*)")

_JVM_MODIFIERS = {
    "public", "private", "protected", "static", "final", "abstract", "synchronized",
    "native", "default", "strictfp", "transient", "volatile", "open", "override",
    "operator", "inline", "suspend", "internal", "extern", "virtual", "sealed",
    "partial", "fun", "def", "lateinit", "infix", "tailrec", "reified", "vararg",
    "noinline", "crossinline", "required",
}
_JVM_STOP = {
    "return", "throw", "else", "case", "assert", "import", "package", "if", "for",
    "while", "switch", "catch", "do", "try", "instanceof", "typeof", "new",
}
_JVM_TYPE_TOKEN = re.compile(r"^[\w$<>\[\],?]+$")

_JS_RESERVED = {"if", "for", "while", "switch", "catch", "function", "return", "with", "do", "else"}
_JS_MODS = "public|private|protected|static|async|get|set|readonly|override|abstract|declare"


class LocateError(Exception):
    """输入不是函数名, 或仓库里找不到它。"""


# --------------------------------------------------------------------------- #
# 输入解析
# --------------------------------------------------------------------------- #
def parse_target(raw: str, cwd: Optional[Path] = None) -> tuple[Optional[str], str]:
    """解析用户输入 → (所属类型限定或 None, 函数名)。

    拒收: 空; 含路径分隔符或通配符; 带文件扩展名; 指向已存在的路径; 不是标识符。
    合法形态: `name`、`Class.name`、`Outer.Inner.name`、`Class::name`。
    """
    text = (raw or "").strip()
    if not text:
        raise LocateError("没有给出函数名。用法: /function-bug-finder <函数名或 Class.method>")
    if any(ch in text for ch in ("/", "\\", "*", "?", "[", "]", "<", ">", "|", '"', "'", " ", "\t")):
        raise LocateError(
            f"只接受函数名, 收到的『{text}』像路径、通配符或一段话。\n"
            "文件、类、包、模块、路径都不收 —— 请给出函数名, 例如 createOrder 或 OrderService.createOrder。")
    normalized = text.replace("::", ".")
    suffix = Path(normalized).suffix.lower()
    if suffix in _FILE_EXTS:
        raise LocateError(f"只接受函数名,『{text}』带文件扩展名『{suffix}』。请给出函数名, 例如 OrderService.createOrder。")
    base = Path(cwd) if cwd else Path.cwd()
    if (base / text).exists():
        raise LocateError(f"『{text}』是当前目录下已存在的路径 —— 只接受函数名。请给出其中的函数, 例如 <类型>.<函数>。")
    parts = normalized.split(".")
    if len(parts) == 1:
        if not _NAME_RE.match(normalized):
            raise LocateError(f"只接受函数名,『{text}』不是合法的函数名。例如 createOrder 或 OrderService.createOrder。")
        return None, normalized
    name = parts[-1]
    qualifier = ".".join(parts[:-1])
    if not _NAME_RE.match(name) or not _QUALIFIER_RE.match(qualifier):
        raise LocateError(
            f"只接受函数名,『{text}』不是合法的函数名。合法形态: createOrder、OrderService.createOrder、OrderService::createOrder。")
    return qualifier, name


# --------------------------------------------------------------------------- #
# 声明识别(逐行)
# --------------------------------------------------------------------------- #
def _name_pattern(name: str) -> str:
    return r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])"


def _is_jvm_decl(line: str, name_re: "re.Pattern") -> bool:
    match = name_re.search(line)
    if not match:
        return False
    pre = line[:match.start()].strip()
    if not pre:
        return False                      # 裸调用 `foo(x);`
    tokens = pre.replace("(", " ( ").split()
    if not tokens:
        return False
    for tok in tokens:
        if tok in _JVM_MODIFIERS:
            continue
        if tok in _JVM_STOP:
            return False                  # return/new/throw/if …
        if not _JVM_TYPE_TOKEN.match(tok):
            return False                  # '=', '->', '.', 引号, 注释符 …
    return True


def _js_regexes(name: str) -> list:
    n = _name_pattern(name)
    mods = _JS_MODS
    wrapper = r"(?:[\w$]+\s*\(\s*)*"
    tail = r"(?:async\s*)?(?:function\b|\(|[\w$]+\s*=>)"
    return [
        re.compile(r"\bfunction\s*\*?\s*" + n + r"\s*\("),
        re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:const|let|var)\s+" + n + r"\s*=\s*" + wrapper + tail),
        re.compile(r"^\s*(?:(?:" + mods + r")\s+)*#?" + n
                   + r"\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^={;]+)?\{"),
        re.compile(r"^\s*(?:async\s+)?" + n + r"\s*:\s*" + tail),
        re.compile(r"^\s*(?:(?:" + mods + r")\s+)*#?" + n
                   + r"\s*(?::\s*[^=;]+)?=\s*" + wrapper + tail),
    ]


def _is_js_decl(line: str, regexes: list) -> bool:
    stripped = line.strip()
    if stripped.startswith(("//", "*", "/*", "<!--")):
        return False
    return any(rx.search(line) for rx in regexes)


def compile_matchers(family: str, name: str):
    """返回 (callable(line) -> bool)。"""
    if family == "jvm":
        name_re = re.compile(_name_pattern(name) + r"\s*\(")
        return lambda line: _is_jvm_decl(line, name_re)
    if family == "js":
        if name in _JS_RESERVED:
            return lambda line: False
        regexes = _js_regexes(name)
        return lambda line: _is_js_decl(line, regexes)
    n = re.escape(name)
    patterns = {
        "python": r"^\s*(?:async\s+)?def\s+" + n + r"\s*\(",
        "go": r"^\s*func\s+(?:\([^)]*\)\s*)?" + n + r"\s*\(",
        "rust": (r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?"
                 r"(?:extern\s+(?:\"[^\"]*\"\s+)?)?fn\s+" + n + r"\s*(?:<|\()"),
        "php": r"^\s*(?:(?:public|private|protected|static|abstract|final)\s+)*function\s+&?" + n + r"\s*\(",
        "ruby": r"^\s*def\s+(?:self\.)?" + n + r"(?=\s*[ (\t;]|$)",
    }[family]
    rx = re.compile(patterns)
    return lambda line: bool(rx.search(line)) and not line.strip().startswith(("#", "//"))


def enclosing_type(lines: list, family: str, index: int) -> str:
    """从 index 行往上找最近的类型声明; 找不到返回空串。"""
    if family == "go":
        recv = re.search(r"^\s*func\s*\(\s*\w*\s*\*?\s*([A-Za-z_]\w*)\s*\)", lines[index])
        if recv:
            return recv.group(1)
    for i in range(index, -1, -1):
        stripped = lines[i].strip()
        if stripped.startswith(("//", "*", "/*", "#")):
            continue
        match = _TYPE_RE.search(lines[i])
        if match:
            return match.group(1)
    return ""


# --------------------------------------------------------------------------- #
# 全仓扫描
# --------------------------------------------------------------------------- #
def _encodable(rel: str) -> bool:
    """文件名能不能原样进提示词与 state.json: 名字里有解不出的字节(os 给的代理字符, 或 git 输出里被
    替换成的 U+FFFD)的文件不扫 —— 扫到了也锚不了、写不进 state。"""
    return not any(chr(0xD800) <= ch <= chr(0xDFFF) or ch == chr(0xFFFD) for ch in rel)


def _iter_files(root: Path) -> list:
    files = [rel for rel in gitops.ls_files(root) if _encodable(rel)]
    if files:
        return files
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for filename in filenames:
            rel = os.path.relpath(os.path.join(dirpath, filename), root)
            rel = rel.replace(os.sep, "/")
            if _encodable(rel):
                found.append(rel)
    return sorted(found)


def _read_text(path: Path) -> Optional[str]:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None                      # 二进制
    return data.decode("utf-8", errors="replace")


def split_lines(text: str) -> list:
    """按换行符(LF)切行, 每行去掉尾随的回车(CR); 结尾的换行不多算一行。

    行号的唯一口径: 与宿主的读取工具、git、编辑器一致 —— 它们都只认 LF。str.splitlines()
    还会把换页符、垂直制表符、U+2028、孤立的回车当换行, 数出来的行号会偏。定位(locate.scan)
    与调用链(chain.file_lines)都走这里, 两边的行号才是同一套。
    """
    lines = text.split("\n")
    if lines and not lines[-1]:
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def scan(root: Path, name: str, qualifier: Optional[str] = None) -> dict:
    """扫全仓找函数声明点。

    返回 {"candidates": [{file, line, text, type, lang}], "type_hits": [...]}。
    candidates 已按 (file, line) 排序; type_hits 是同名类型声明(用于把"给的是
    类型名"这种情况说清楚)。
    """
    candidates = []
    type_hits = []
    type_re = re.compile(r"(?<![\w$.])(?:class|interface|enum|record|struct|object|trait|type)\s+"
                         + re.escape(name) + r"(?![\w$])")
    inside = root.resolve()
    for rel in _iter_files(root):
        family = EXT_FAMILY.get(Path(rel).suffix.lower())
        if not family:
            continue
        text = _read_text(root / rel)
        if text is None or name not in text:
            continue
        if not (root / rel).resolve().is_relative_to(inside):
            continue                  # 仓库内的软链指向仓库外: 不算仓库里的文件(chain.norm_rel 同样会拒)
        lines = split_lines(text)
        is_decl = compile_matchers(family, name)
        for idx, line in enumerate(lines):
            hit_type = bool(type_re.search(line)) and not line.strip().startswith(("//", "*", "/*"))
            if hit_type:
                type_hits.append({"file": rel, "line": idx + 1, "text": line.strip()[:200]})
            if is_decl(line):
                candidates.append({
                    "file": rel, "line": idx + 1, "text": line.strip()[:200],
                    "type": enclosing_type(lines, family, idx), "lang": family,
                })
    candidates.sort(key=lambda c: (c["file"], c["line"]))
    type_hits.sort(key=lambda c: (c["file"], c["line"]))
    if qualifier:
        simple = qualifier.split(".")[-1]
        matched = [c for c in candidates if c["type"] == simple]
        if matched:
            return {"candidates": matched, "type_hits": type_hits}
    return {"candidates": candidates, "type_hits": type_hits}


def describe(candidate: dict) -> str:
    """消歧列表里的一行: 文件:行 — 所属类型 — 声明原文(被审原文, 遮蔽禁用词后才能进追问)。"""
    owner = candidate.get("type") or "(顶层)"
    return mask_banned(f"{candidate['file']}:{candidate['line']} — {owner} — {candidate['text']}")
