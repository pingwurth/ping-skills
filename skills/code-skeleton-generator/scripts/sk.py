#!/usr/bin/env python3
"""sk.py — code-skeleton-generator 唯一 CLI 入口。

职责：登记设计文档（必填、须已确认）、登记并校验文件计划、四道关卡（形态 → 规矩 → 编译 → 架构）、
台账与断点续跑、交付摘要。骨架代码由 LLM 写，规矩由现成工具查：
  Checkstyle 13.7.0  源码级：体量、命名、骨架形态（编译前就能跑）
  ArchUnit 1.5.1     字节码级：依赖方向、面向接口、包间无环（编译后跑，Plain Java 用法，不改 pom）
  ESLint 10          TS / Vue：体量、命名、import 方向（技能自管工具链，不碰宿主 node_modules）

轻协议（对齐 design-doc-writer 的 dd.py）：stdout = 人类可读摘要 + 末行唯一
`next_step: <指令>`；详细日志走 --log；退出码契约——
  0 = 完成 / 关卡全 PASS
  1 = 正常流转信号（设计文档未确认 / 计划待批准 / 关卡有 FAIL、SKIPPED、ERROR）
  2 = 执行异常（参数错 / 台账缺失或损坏 / IO 错误）

纯 stdlib。台账与产物默认在 <WORKSPACE>/docs/agentspace/code-skeleton-generator/：
state.json（脚本专属，LLM 不得手编）、plan.json（LLM 写的批次文件）、sk.log、todos.md、gen/（渲染出来的规则配置与日志）。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
try:
    import fcntl                    # POSIX 的系统级咨询锁；Windows 上没有，退到 msvcrt
except ImportError:                 # noqa: N818 —— Windows
    fcntl = None
try:
    import msvcrt
except ImportError:                 # noqa: N818 —— 非 Windows
    msvcrt = None
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import quoteattr

sys.dont_write_bytecode = True   # 技能目录里不留 __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from utils import next_step, setup_logging  # noqa: E402

# ==================== 常量（单一事实源） ====================

SKILL_NAME = "code-skeleton-generator"
STATE_VERSION = 1
SKILL_HOME = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / SKILL_NAME
RULES_FILE = SKILL_HOME / "rules" / "rules.json"
ARCH_TEMPLATE = SKILL_HOME / "rules" / "java" / "ArchGate.java.tpl"
LOCAL_RULES = SKILL_HOME / "rules" / "ts" / "local-rules.mjs"

EXIT_OK, EXIT_FLOW, EXIT_ERR = 0, 1, 2     # 沿用 dd.py：0 完成 / 全 PASS，1 正常流转信号，2 执行异常
GATES = ("shape", "rules", "compile", "arch")
GATE_NAMES = {"shape": "形态", "rules": "规矩", "compile": "编译", "arch": "架构"}
MAX_ROUNDS = 8                              # check 的修复轮次上限：超过说明修不动了，得人看
DEFAULT_TIMEOUT = 900                       # 编译关卡超时（秒）：大仓库首次 -am 可能要十几分钟
ITEM_CAP = 200                              # 一道关卡最多打印多少条发现
CHECKSTYLE_JAVA = 21                        # Checkstyle 13.7.0 的 class 文件是 major 65：JDK 21 起才跑得动
OVERRIDE_KEYS = ("max", "enabled", "stages", "java", "ts")   # 项目覆盖文件里每个规矩可以改的键（metric/source 运行时没人读，不许覆盖）
FETCHABLE = ("checkstyle", "archunit + slf4j-api", "eslint 工具链")   # tools --install 装得了的几样；其余（java / mvn / node）只能自己装

PASS, FAIL, SKIPPED, ERROR, WAIVED = "PASS", "FAIL", "SKIPPED", "ERROR", "WAIVED"
_WORST = {PASS: 0, SKIPPED: 1, FAIL: 2, ERROR: 3}

# knowledge-wiki 模板里的占位符（JetBrains Live Template 写法）与文件头标记：骨架里不许残留。
# 只认这八个：Java 标识符本身可以带 $，泛匹配 \$[A-Z]+\$ 会把 "a$b" 这类正常代码误报
PLACEHOLDERS = ("NAME", "TYPE_NAME", "FIELD_NAME", "METHOD_NAME", "TYPE", "PARAMS", "VALUE", "END")
_PLACEHOLDER_RE = re.compile(r"\$(?:%s)\$" % "|".join(PLACEHOLDERS))
_HEADER_MARKS = ("知识库·代码模板", "自动生成，勿手改", "占位符（JetBrains Live Template 写法）")
_SRC_ROOT_RE = re.compile(r"(?:^|/)src/[^/]+/(?:java|kotlin)/")
# 文件的第一个类型声明：顶格的才算（嵌套类型有缩进），前面可以跟着同一行上的注解与修饰词
_TOP_TYPE_RE = re.compile(
    r"(?m)^(?P<head>(?:@[\w.]+(?:\((?:[^()\n]|\([^()\n]*\))*\))?\s+)*(?:(?:public|abstract|final|sealed|non-sealed|static|strictfp)\s+)*)"
    r"(?:class|interface|enum|record|@interface)\s+(?P<name>[\w$]+)")
_TODO_RE = re.compile(r"//\s*(TODO\b.*)$")      # 行首、语句后面写的都认：口径要与 SKEL-1 一致，不然清单里少条目
_PACKAGE_RE = re.compile(r"(?m)^\s*package\s+([\w.]+)\s*;")

# 编译错误：Maven 的 [ERROR] File.java:[行,列] 说明；javac / Gradle 的 File.java:行: error: 说明；tsc 的 File(行,列): error TSxxxx
# 文件名那段要容得下空格（"My Project"、带空格的用户目录）：懒惰匹配一直到 ".java:[行,列]" 或 ":行: error:"。
# Maven 的 COMPILATION ERROR 块里文件行不带 [ERROR] 前缀，所以前缀可有可无
_MVN_ERR_RE = re.compile(r"(?m)^\s*(?:\[ERROR\]\s+)?(.+?\.java):\[(\d+),(\d+)\]\s+(.*)")
_JAVAC_ERR_RE = re.compile(r"(?m)^\s*(.+?\.java):(\d+):\s*(?:error|错误):\s*(.*)")
_TS_ERR_RE = re.compile(r"^(.+?)\((\d+),(\d+)\):\s*error\s+(TS\d+)\s*:\s*(.*)", re.M)
# pretty 形态（tsconfig 设 pretty、或自定义编译命令的输出）的文件名可能带缩进（包在别的工具输出里）
_TS_PRETTY_RE = re.compile(r"(?m)^\s*(.+?):(\d+):(\d+)\s*-\s*error\s+(TS\d+):\s*(.*)$")
_GUTTER_RE = re.compile(r"\d+\s")      # pretty 输出代码框里的行：行号栏 + 空格 + 源码（里面可能引了错误形的字符串）
_ODD_BREAK_RE = re.compile(f"[{chr(0x2028)}{chr(0x2029)}]|\\r(?!\\n)")     # ESLint 与 Checkstyle 当换行、git 不当的字符：U+2028 / U+2029、孤 \r。
                                               # 实测（Checkstyle 13.7、ESLint 10）：\f、\v、x85、CRLF 两边行号一致，不在其内
_ENV_RE = re.compile(
    r"Could not (?:not )?resolve|Non-resolvable|offline mode|PKIX|Unknown host|"
    r"Connection (?:refused|reset|timed out)|Could not transfer|401 Unauthorized|403 Forbidden|"
    r"ETIMEDOUT|ENOTFOUND|EAI_AGAIN", re.I)
_ARCH_LOC_RE = re.compile(r"\(([A-Za-z0-9_$]+\.java):(\d+)\)")

CONFIG_HEAD = (
    '<?xml version="1.0"?>\n'
    '<!DOCTYPE module PUBLIC "-//Checkstyle//DTD Checkstyle Configuration 1.3//EN" '
    '"https://checkstyle.org/dtds/configuration_1_3.dtd">\n'
    '<module name="Checker">\n'
    '  <property name="charset" value="UTF-8"/>\n'
    '  <property name="severity" value="error"/>\n')

LOG = logging.getLogger(SKILL_NAME)


class SkError(Exception):
    """执行异常（退出码 2）：参数错、台账损坏、IO 错误。"""

    def __init__(self, msg: str, nxt: str = "按 SKILL.md 工作流修正后重试"):
        super().__init__(msg)
        self.msg = msg
        self.next_ = nxt


@dataclass
class Item:
    """一条关卡发现：文件:行 [规则ID] 说明。warn=True 只提醒，不让关卡失败。"""
    file: str
    line: int
    rule: str
    msg: str
    warn: bool = False


@dataclass
class Gate:
    name: str
    status: str = PASS
    note: str = ""
    items: list = field(default_factory=list)


@dataclass
class Job:
    """一次编译：kind 决定怎么读输出（maven / gradle / tsc / custom）。"""
    kind: str
    cmd: list | str
    cwd: Path
    label: str


# ==================== 路径与台账 ====================

_ACTIVE_OUT_DIR: Path | None = None


def resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    """解析执行产物目录：-o/--output-dir > SK_OUTPUT_DIR > <当前工作空间>/docs/agentspace/code-skeleton-generator。"""
    if output_dir:
        return Path(output_dir).resolve()
    env_dir = os.environ.get("SK_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return Path.cwd().resolve() / DEFAULT_OUTPUT_REL


def work_dir(repo: Path) -> Path:
    if _ACTIVE_OUT_DIR is not None:
        return _ACTIVE_OUT_DIR
    return repo / DEFAULT_OUTPUT_REL


def state_path(repo: Path) -> Path:
    return work_dir(repo) / "state.json"


def cache_home() -> Path:
    base = os.environ.get("SK_HOME") or os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / SKILL_NAME


def _atomic_write_text(path: Path, text: str) -> None:
    """原子写：临时文件 + fsync + os.replace；失败清理临时文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.tmp-{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json(path: Path, what: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SkError(f"{what}读不了（{path}）：{e}", "修正文件内容或路径后重试")


def load_state(repo: Path) -> dict:
    p = state_path(repo)
    if not p.is_file():
        raise SkError(f"没有台账（{p}）", "提供设计文档路径后先跑 `sk.py init --design <设计文档>`")
    st = _read_json(p, "台账 state.json")
    if not isinstance(st, dict) or st.get("version") != STATE_VERSION:
        raise SkError("台账 version 对不上：这份台账不是本版脚本写的", "把旧台账移走后重新 init")
    return st


def save_state(repo: Path, st: dict) -> None:
    st["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _atomic_write_text(state_path(repo), json.dumps(st, ensure_ascii=False, indent=2) + "\n")


_SHA_CACHE = {}


def _lock_fd(fd: int) -> bool:
    """给锁文件上系统级的咨询锁（非阻塞）；别人正拿着返回 False。
    用系统锁而不是「锁文件 + 进程号」：进程一退出（哪怕被 kill -9）内核就放锁，不会留下陈旧锁，
    也就没有接管陈旧锁时「删掉别人刚建好的活锁」那种竞争。"""
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    if msvcrt is not None:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    return True                         # 两个都没有的平台：不上锁照常跑


@contextlib.contextmanager
def ledger_lock(repo: Path):
    """台账的读-改-写串行化：两个 sk.py 同时跑时，后写的会把先写的放行记录、轮次盖掉。
    没有台账就不上锁（只读探测不该留文件）；别人正拿着锁直接报错，不排队干等。"""
    if not state_path(repo).is_file():
        yield None
        return
    path = state_path(repo).with_name("state.json.lock")
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError:                     # 建不了锁文件（比如仓库是只读的）：别为一把锁挡住正事
        yield None
        return
    try:
        if not _lock_fd(fd):
            raise SkError("另一个 sk.py 正在改台账（state.json.lock 被系统锁着）", "等它跑完再来")
        yield path
    finally:
        os.close(fd)                    # 关句柄就是放锁；锁文件是空的，留着不碍事，也不去删它（删了反倒有竞争）


def _sha256(path: Path) -> str:
    """按 (路径, 大小, 修改时间) 记结果：Checkstyle 的 jar 有 17MB，一次命令里要验好几遍。"""
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _SHA_CACHE:
        _SHA_CACHE[key] = hashlib.sha256(path.read_bytes()).hexdigest()
    return _SHA_CACHE[key]


def _relpath(repo: Path, path: str) -> str:
    """绝对路径 → 仓库相对路径（正斜杠）；相对路径要先拼上它所在的工作目录再传进来。"""
    try:
        return os.path.relpath(os.path.normpath(os.path.abspath(path)), repo).replace(os.sep, "/")
    except ValueError:
        return path


def _rel_inside(repo: Path, path: str) -> str:
    """计划 / 送检路径归一到仓库相对路径；越界直接报错。"""
    try:
        return str(Path(os.path.normpath(os.path.join(repo, path))).relative_to(repo)).replace(os.sep, "/")
    except ValueError:
        raise SkError(f"路径越出仓库：{path}")


def _render(template: str, mapping: dict) -> str:
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(mapping[m.group(1)]), template)


# ==================== 规矩清单 ====================


def load_rules(override: str | None) -> dict:
    """rules.json + 可选的项目覆盖文件。覆盖只认三种键：rules.<ID>（改阈值、开关）、java、ts；写错规矩 id 直接报错，不静默忽略。"""
    rules = _read_json(RULES_FILE, "规矩清单 rules.json")
    if not override:
        return rules
    ov = _read_json(Path(override).resolve(), "项目规矩覆盖文件")
    if not isinstance(ov, dict):
        raise SkError("项目规矩覆盖文件要是一个 JSON 对象")
    bad_top = sorted(set(ov) - {"rules", "java", "ts"})
    if bad_top:
        # 大小写写错（TS）、多余的节（tools）都静默忽略过：用户以为覆盖生效，实际全按默认跑
        raise SkError(f"覆盖文件里有不认识的节：{'、'.join(bad_top)}（只认 rules、java、ts）")
    if ov.get("rules") is not None and not isinstance(ov["rules"], dict):
        raise SkError("覆盖文件的 rules 要是一个对象，如 {\"SRP-1\": {\"max\": 50}}")
    by_id = {r["id"]: r for r in rules["rules"]}
    for rid, patch in (ov.get("rules") or {}).items():
        if rid not in by_id:
            raise SkError(f"覆盖文件里有不存在的规矩 id：{rid}（可选：{' '.join(by_id)}）")
        if not isinstance(patch, dict):
            raise SkError(f"覆盖 rules.{rid} 要是一个对象，如 {{\"max\": 50}} 或 {{\"enabled\": false}}")
        # 拼错的键不报错就会被悄悄合并成没用的字段，阈值没变也没人知道（maximum、maxx 都是这个毛病）
        bad = sorted(set(patch) - set(OVERRIDE_KEYS))
        if bad:
            raise SkError(f"覆盖 rules.{rid} 里有不认识的键：{'、'.join(bad)}"
                          f"（可以改的是 {'、'.join(OVERRIDE_KEYS)}；阈值叫 max）")
        if "max" in patch and not (isinstance(patch["max"], (int, float)) and not isinstance(patch["max"], bool)):
            raise SkError(f"覆盖 rules.{rid} 的 max 要是数字，现在是 {patch['max']!r}")
        if "enabled" in patch and not isinstance(patch["enabled"], bool):
            raise SkError(f"覆盖 rules.{rid} 的 enabled 要是 true 或 false")
        if "stages" in patch and not (isinstance(patch["stages"], list) and patch["stages"]
                                      and set(patch["stages"]) <= set(rules["profiles"])):
            raise SkError(f"覆盖 rules.{rid} 的 stages 要是 {'、'.join(rules['profiles'])} 组成的非空列表")
        for key in ("java", "ts"):
            if key in patch and not isinstance(patch[key], dict):
                raise SkError(f"覆盖 rules.{rid}.{key} 要是一个对象")
        def _check_style(where: str, j: dict, base: dict):
            """校验一份 java 侧覆盖：props 要 dict、parent 要 str。MatchXpath 的 query / message 项上、规矩级
            （这份覆盖的 java 上，或底层规矩的 java 上）哪一处有都行——渲染时项上优先、其次规矩级，两处都没有才是写错。"""
            for k in ("severity", "skeleton_severity", "query", "message"):
                if k in j and not (isinstance(j[k], str) and j[k]):
                    raise SkError(f"覆盖 {where}.{k} 要是非空字符串，现在是 {j[k]!r:.60}")
            if not isinstance(j.get("props", {}), dict):
                raise SkError(f"覆盖 {where} 的 props 要是对象")
            if not isinstance(j.get("parent", "TreeWalker"), str):
                raise SkError(f"覆盖 {where} 的 parent 要是字符串")
            cs = j.get("checkstyle")
            if cs is None:
                return
            for it in cs if isinstance(cs, list) else [cs]:
                if not isinstance(it, (str, dict)) or (isinstance(it, dict) and not it.get("name")):
                    raise SkError(f"覆盖 {where}.checkstyle 的每一项要是模块名或带 name 键的对象，现在是 {it!r:.60}")
                if (it if isinstance(it, str) else it.get("name")) == "MatchXpath":
                    for k in ("query", "message"):
                        own = it.get(k) if isinstance(it, dict) else None
                        if not (isinstance(own, str) and own) \
                                and not (isinstance(j.get(k, base.get(k)), str) and j.get(k, base.get(k))):
                            raise SkError(f"覆盖 {where} 的 MatchXpath 缺 {k}：项上、这份覆盖的 java 上、"
                                         f"底层规矩 {rid} 的 java 上，至少写一处")
                if not isinstance(it, dict):
                    continue
                for k in ("props", "parent"):
                    if k in it and not isinstance(it[k], dict if k == "props" else str):
                        raise SkError(f"覆盖 {where}.checkstyle 里 {it.get('name')} 的 {k} 类型不对")

        def _check_ts(where: str, t: dict):
            """校验一份 ts 侧覆盖：eslint / arch / skeleton_severity 要是非空字符串，opts 是列表或对象。"""
            for k in ("eslint", "arch", "skeleton_severity"):
                if k in t and not (isinstance(t[k], str) and t[k]):
                    raise SkError(f"覆盖 {where}.{k} 要是非空字符串，现在是 {t[k]!r:.60}")
            if "opts" in t and not isinstance(t["opts"], (list, dict)):
                raise SkError(f"覆盖 {where}.opts 要是列表或对象，现在是 {t['opts']!r:.60}")
        if "java" in patch:
            _check_style(f"rules.{rid}.java", patch["java"], by_id[rid].get("java") or {})
        if "ts" in patch:
            _check_ts(f"rules.{rid}.ts", patch["ts"])
        # java / ts 子字典按键合并（不能整个替换：只写 props 会把 checkstyle / eslint 绑定挤掉，规矩静默失效）
        for key in ("java", "ts"):
            if key in patch:
                merged = dict(by_id[rid].get(key) or {})
                merged.update(patch[key])
                patch = {k: v for k, v in patch.items() if k != key}
                by_id[rid][key] = merged
        by_id[rid].update(patch)
    for sec in ("java", "ts"):
        if ov.get(sec) is not None:
            if not isinstance(ov[sec], dict):
                raise SkError(f"覆盖 {sec} 要是一个对象")
            bad = sorted(set(ov[sec]) - set(rules[sec]))
            if bad:
                raise SkError(f"覆盖 {sec} 里有不认识的键：{'、'.join(bad)}（可以改的是 {'、'.join(sorted(rules[sec]))}）")
            for k, v in ov[sec].items():
                # 值的形状要与 rules.json 里同键的一致：标量被当成列表会逐字符渲染（controller_annotations
                # 成了 {"@", "R", "e", …}），DIP-1 的识别静默失效
                want = type(rules[sec][k])
                if not isinstance(v, want) or (want is str and not v) \
                        or (want is list and not all(isinstance(x, str) and x for x in v)):
                    raise SkError(f"覆盖 {sec}.{k} 的类型不对：rules.json 里是"
                                 f"{'非空字符串' if want is str else '非空字符串组成的列表'}，现在是 {v!r:.60}")
            rules[sec].update(ov[sec])
    return rules


def active(rules: dict, profile: str) -> list:
    """某个 profile 下生效的规矩：stages 含该 profile 且没被关掉。"""
    return [r for r in rules["rules"] if profile in r["stages"] and r.get("enabled", True)]


def _cs_prop(v) -> str:
    return "true" if v is True else "false" if v is False else str(v)


def render_checkstyle(rules: dict, profile: str) -> str:
    """规矩清单 → Checkstyle 配置。每个模块带 id=规矩ID，违规的 source 属性末尾就是它（…Check#SRP-1），拿来回映。"""
    walker, checker = [], []
    for r in active(rules, profile):
        j = r.get("java") or {}
        cs = j.get("checkstyle")
        if not cs:
            continue
        for it in cs if isinstance(cs, list) else [cs]:
            # 一个规矩可以对应多个模块（嵌套深度 = if / for / try 三个检查）：props 与 parent 写在规矩这一级，模块自己也能带
            name, props, parent = (it, dict(j.get("props", {})), j.get("parent", "TreeWalker")) if isinstance(it, str) else (
                it["name"], {**j.get("props", {}), **it.get("props", {})}, it.get("parent", j.get("parent", "TreeWalker")))
            if r.get("max") is not None and name != "MatchXpath":
                props = {"max": r["max"], **props}
            lines = [f'    <module name="{name}">', f'      <property name="id" value="{r["id"]}"/>']
            # skeleton_severity：骨架期桩里用不到的 import 是正常状态，到实现期才升级成硬错
            if profile == "skeleton" and j.get("skeleton_severity") == "warn":
                severity = "warning"
            else:
                severity = j.get("severity", "error")
            if severity != "error":
                lines.append(f'      <property name="severity" value="{severity}"/>')
            for k, v in props.items():
                lines.append(f'      <property name="{k}" value={quoteattr(_cs_prop(v))}/>')
            if name == "MatchXpath":
                # query / message 是规矩级的属性（rules.json 里就这么写），项上也能写（几条 xpath 各带一条说明）：
                # 项上优先、其次规矩级。两处都没有是规矩清单写坏了：点名规矩，别让 KeyError 裸崩成「修脚本」
                own = it if isinstance(it, dict) else {}
                query = own.get("query") or j.get("query")
                message = own.get("message") or j.get("message")
                if not isinstance(query, str) or not query or not isinstance(message, str) or not message:
                    raise SkError(f"规矩 {r['id']} 的 MatchXpath 缺 query 或 message：写在项上，或写在规矩的 java 上")
                lines.append(f'      <property name="query" value={quoteattr(query.replace("{{max}}", str(r.get("max"))))}/>')
                lines.append(f'      <message key="matchxpath.match" value={quoteattr(message.format(max=r.get("max")))}/>')
            lines.append("    </module>")
            (walker if parent == "TreeWalker" else checker).append("\n".join(lines))
    return (CONFIG_HEAD + "\n".join(checker) + ("\n" if checker else "") + '  <module name="TreeWalker">\n'
            + "\n".join(walker) + ("\n" if walker else "") + "  </module>\n</module>\n")


def render_eslint(rules: dict, profile: str, roots=(".",)) -> str:
    """规矩清单 → ESLint flat config。写在工具链目录里（插件从同目录的 node_modules 解析），cwd 用宿主根目录。
    roots = 送检文件所在的 package 根（仓库相对）：DIP-1 的目录匹配要按它们展开。"""
    exts = [f"**/*{e}" for e in rules["exts"]["ts"]]
    core, local = {}, {}
    for r in active(rules, profile):
        t = r.get("ts")
        if not t or "eslint" not in t or r["id"] == "DIP-1":
            continue
        warn = profile == "skeleton" and t.get("skeleton_severity") == "warn"
        opts = t.get("opts")
        # 带对象的规则（max-lines 等）阈值写在对象里：["error", {"max": 80, ...}]；只带数字的才是 ["error", 10]。
        # naming-convention 有好几个对象选项，opts 给了列表就摊开
        if isinstance(opts, dict):
            args = [{**opts, **({"max": r["max"]} if r.get("max") is not None else {})}]
        else:
            args = ([] if r.get("max") is None else [r["max"]]) + (list(opts) if isinstance(opts, list) else [])
        (local if t["eslint"].startswith("skeleton/") else core)[t["eslint"]] = ["warn" if warn else "error", *args]
    ts = rules["ts"]

    def block(name: str, globs: list, banned: list, why: str) -> str:
        # ES 文件的匹配是相对仓库根的：前端代码在子目录（yudao-ui/xxx/src/...）时，仓库根相对的 src/views/** 摸不到，
        # 所以按送检文件所在的 package 根各展开一份
        globs = sorted({f"{r}/{g}" if r != "." else g for r in roots for g in globs})
        pattern = {"patterns": [{"group": banned, "message": f"DIP-1：{why}"}]}
        return (f'  {{ name: "csg/{name}", files: {json.dumps(globs)},\n'
                f'    rules: {{"no-restricted-imports": {json.dumps(["error", pattern], ensure_ascii=False)}}} }},')

    dip = ""
    if any(r["id"] == "DIP-1" for r in active(rules, profile)):
        dip = "\n".join([
            block("dip-views", ts["view_globs"], ts["view_banned_imports"],
                  "视图 / 组件 / store 不直接依赖 axios，也不反向依赖视图层"),
            block("dip-api", ts["api_globs"], ts["api_banned_imports"], "接口层不反向依赖视图与 store"),
        ])
    rules_json = json.dumps({**core, **local}, ensure_ascii=False, indent=2).replace("\n", "\n    ")
    return "\n".join([
        LOCAL_RULES.read_text(encoding="utf-8").rstrip(),
        'import tseslint from "@typescript-eslint/eslint-plugin";',
        'import tsParser from "@typescript-eslint/parser";',
        'import vueParser from "vue-eslint-parser";',
        "",
        "export default [",
        f'  {{ name: "csg/base", files: {json.dumps(exts)},',
        '    languageOptions: { parser: tsParser, ecmaVersion: "latest", sourceType: "module" },',
        '    plugins: { "@typescript-eslint": tseslint, skeleton: skeletonPlugin },',
        f"    rules: {rules_json},",
        "  },",
        '  { name: "csg/vue", files: ["**/*.vue"],',
        '    languageOptions: { parser: vueParser, parserOptions: { parser: tsParser, sourceType: "module", ecmaVersion: "latest" } } },',
        dip,
        "];",
        "",
    ])


# ==================== 工具定位与自举 ====================


def _verified(cands, want: str | None) -> Path | None:
    """候选路径里第一个存在、且 sha256 对得上的。"""
    for c in cands:
        try:
            p = Path(os.path.normpath(os.path.expanduser(str(c))))
            if p.is_file() and _sha256(p) == want:
                return p
        except OSError:
            continue
    return None


def find_jar(rules: dict, key: str) -> Path | None:
    """三处找钉死的 jar：环境变量 → 技能缓存 → ~/.m2（宿主自己拉过就有）。"""
    spec = rules["tools"][key]
    env = {"checkstyle": "SK_CHECKSTYLE_JAR", "archunit": "SK_ARCHUNIT_JAR", "slf4j": "SK_SLF4J_JAR"}[key]
    cands = [os.environ[env]] if os.environ.get(env) else []
    cands += [cache_home() / "tools" / spec["file"]]
    if "m2" in spec:
        cands.append(Path(os.path.expanduser(os.environ.get("MAVEN_REPO_LOCAL") or "~/.m2/repository")) / spec["m2"])
    # 别处装的敏感日志审查技能：~/… 开头的要先展开，不然 ~ 落在路径中间，expanduser 不认
    for d in spec.get("sibling_dirs", []):
        base = Path(os.path.expanduser(d))
        cands.append((base if base.is_absolute() else SKILL_HOME / base) / spec["file"])
    return _verified(cands, spec["sha256"])


def find_archunit(rules: dict) -> tuple | None:
    """→ (archunit jar, slf4j-api jar)；缺一个就 None。"""
    arch, slf4j = find_jar(rules, "archunit"), find_jar(rules, "slf4j")
    return (arch, slf4j) if arch and slf4j else None


def node_toolchain() -> tuple | None:
    """→ (node 可执行文件, eslint 的 bin/eslint.js)；缺一个、或缓存的钉子与当前 package.json 不一致就 None。
    jar 每次都验 sha256，工具链也一样：技能升级钉子后，旧缓存不再冒充「已装」。"""
    node = shutil.which("node")
    chain = cache_home() / "node"
    bin_js = chain / "node_modules" / "eslint" / "bin" / "eslint.js"
    try:
        want = _sha256(SKILL_HOME / "rules" / "ts" / "package.json")
        pinned = (chain / ".pinned").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None                                    # manifest / .pinned 读不了或不是 UTF-8：当作没装
    return (node, bin_js) if node and bin_js.is_file() and pinned == want else None


def tools_report(rules: dict) -> list:
    """[(工具, 状态, 说明)]：给 init 和 tools 命令打印。"""
    def ok(p, alt="sk.py tools --install"):
        return ("OK", str(p)) if p else ("缺", alt)
    arch, chain = find_archunit(rules), node_toolchain()
    return [
        ("java", *ok(shutil.which("java"), f"装 JDK {CHECKSTYLE_JAVA} 及以上")),
        ("mvn", *ok(shutil.which("mvn"))),
        ("checkstyle", *(( "OK", str(find_jar(rules, "checkstyle"))) if not (gap := _checkstyle_gap(rules)) else ("缺", gap))),
        ("archunit + slf4j-api", *(( "OK", f"{arch[0]} ｜ {arch[1]}") if arch else ("缺", "sk.py tools --install"))),
        ("node", *ok(shutil.which("node"), "装 Node.js")),
        ("eslint 工具链", *(( "OK", str(chain[1])) if chain else ("缺", "sk.py tools --install"))),
    ]


def _parse_java_version(text: str) -> int | None:
    """`java -version` 的输出 → 主版本号：\"21.0.2\" → 21，\"1.8.0_392\" → 8，\"17-ea\" → 17；认不出给 None。"""
    m = re.search(r'version "([^"]+)"', text)
    if not m:
        return None
    parts = re.split(r"[-+]", m.group(1))[0].split(".")
    major = parts[1] if parts[0] == "1" and len(parts) > 1 else parts[0]
    return int(major) if major.isdigit() else None


def _java_major() -> int | None:
    """PATH 上 java 的主版本号；没有 java 或问不出来给 None。"""
    java = shutil.which("java")
    if not java:
        return None
    try:
        out = subprocess.run([java, "-version"], capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_java_version(out.stderr + out.stdout)


def _checkstyle_gap(rules: dict) -> str:
    """跑不了 Checkstyle 的原因（空串 = 能跑）：jar 或 java 缺失，或 JDK 太旧。"""
    if not find_jar(rules, "checkstyle"):
        return "没找到 Checkstyle jar（敏感日志审查技能自带一份；否则 sk.py tools --install）"
    major = _java_major()
    if major is None:
        return "没找到 java"
    if major < CHECKSTYLE_JAVA:
        return f"JDK {major} 太旧：Checkstyle 13.7.0 要 JDK {CHECKSTYLE_JAVA} 及以上"
    return ""


def _mvn_tool(repo: Path) -> list | None:
    """宿主的 mvnw（优先）或 PATH 上的 mvn。"""
    w = repo / "mvnw"
    if w.is_file():
        return [str(w)] if os.access(w, os.X_OK) else ["sh", str(w)]
    mvn = shutil.which("mvn")
    return [mvn] if mvn else None


def _kill_tree(proc) -> None:
    """超时后连子进程一起杀：mvnw / gradlew 是脚本，真正干活的 java 是它的孩子——只杀脚本会留下孤儿继续写 target/。"""
    if os.name == "nt":
        # Windows 没有 killpg，proc.kill() 只杀直接子进程（cmd / mvnw.cmd），孙进程握着管道会让 communicate 永久挂起
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)             # 进程是自己起的一个会话，组号就是它的 pid
    except (AttributeError, OSError, ValueError):       # 进程组已经没了
        try:
            proc.kill()
        except OSError:
            pass


def _run(cmd, cwd: Path, timeout: int, log: Path | None = None) -> tuple:
    """跑一条命令 → (退出码, stdout+stderr)。字符串命令经 shell（--compile-cmd 这种带参数的）。
    超时 / 找不到命令时退出码给 124 / 127，正文写明原因。"""
    try:
        proc = subprocess.Popen(cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                errors="replace", shell=isinstance(cmd, str), start_new_session=(os.name != "nt"))
    except OSError as e:              # FileNotFoundError / PermissionError：工具不在或不可执行
        code, out = 127, f"__NOTOOL__ {e}"
    else:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            code, out = proc.returncode, stdout + (("\n" + stderr) if stderr else "")
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.communicate(timeout=30)            # 兜底再等 30 秒：孙进程还握着管道时放弃读取，别永久挂起
            except subprocess.TimeoutExpired:
                pass
            code, out = 124, f"__TIMEOUT__ 超过 {timeout} 秒"
    if log is not None:
        try:
            shown = cmd if isinstance(cmd, str) else " ".join(map(str, cmd))
            _atomic_write_text(log, f"$ {shown}\n{out}")
        except OSError as e:          # 日志写不了不该让关卡结果丢掉
            LOG.warning(f"日志写不了：{e}")
    LOG.info("cmd=%s rc=%s", cmd, code)
    return code, out


def install_tools(rules: dict, repo: Path) -> tuple:
    """自举：jar 用 mvn dependency:copy 取（走宿主 settings.xml 里的私服镜像），node 工具链 npm install。→ (失败数, 输出行)"""
    tools_dir, failures, lines = cache_home() / "tools", 0, []
    mvn, plugin = _mvn_tool(repo), rules["tools"]["maven_dependency_plugin"]   # 仓库的 mvnw 优先，再看 PATH
    if mvn:
        tools_dir.mkdir(parents=True, exist_ok=True)      # mvn 的 cwd 就是这个目录的上一级，得先建出来
    for key in ("checkstyle", "archunit", "slf4j"):
        spec = rules["tools"][key]
        if find_jar(rules, key):
            lines.append(f"  {spec['file']}：已有")
            continue
        if not mvn:
            failures += 1
            lines.append(f"  {spec['file']}：没有 mvn，装不了")
            continue
        code, out = _run(mvn + ["-q", "-B", f"{plugin}:copy", f"-Dartifact={spec['artifact']}",
                                f"-DoutputDirectory={tools_dir}"], cache_home(), 600)
        if code == 0 and _verified([tools_dir / spec["file"]], spec["sha256"]):
            lines.append(f"  {spec['file']}：已装到 {tools_dir / spec['file']}")
        else:
            failures += 1
            lines.append(f"  {spec['file']}：取不到（mvn 退出码 {code}）——检查私服 / 镜像 / 网络；"
                         f"或用 SK_{key.upper()}_JAR 环境变量指向现成的 jar")
    if node_toolchain():
        lines.append("  eslint 工具链：已有")
    elif not (shutil.which("node") and shutil.which("npm")):
        failures += 1
        lines.append("  eslint 工具链：没有 node / npm，装不了")
    else:
        chain = cache_home() / "node"
        chain.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SKILL_HOME / "rules" / rules["tools"]["node_manifest"], chain / "package.json")
        code, out = _run([shutil.which("npm"), "install", "--omit=dev", "--no-audit", "--no-fund"], chain, 600)
        manifest = SKILL_HOME / "rules" / rules["tools"]["node_manifest"]
        if code == 0:
            _atomic_write_text(chain / ".pinned", _sha256(manifest))       # 先钉上再验：node_toolchain 要看它
        if code == 0 and node_toolchain():
            lines.append(f"  eslint 工具链：已装到 {chain}")
        else:
            failures += 1
            lines.append(f"  eslint 工具链：npm install 失败（退出码 {code}）——检查 npm 源（npm config set registry）")
    return failures, lines


# ==================== 认栈、认模板、认宿主自带的 lint ====================


def detect_stacks(repo: Path) -> list:
    """先看 knowledge/wiki.json 里登记的栈，再用构建文件补：pom / gradle → java-spring，package.json 里有 vue → ts-vue。"""
    found = set()
    wj = repo / "knowledge" / "wiki.json"
    if wj.is_file():
        try:
            for m in json.loads(wj.read_text(encoding="utf-8")).get("modules", []) or []:
                stacks = m.get("stacks") if isinstance(m, dict) else None
                if isinstance(stacks, list):      # 写成字符串的话 set.update 会把它拆成单个字符
                    found.update(s for s in stacks if isinstance(s, str))
        except (OSError, ValueError, AttributeError):
            pass
    if any((repo / n).is_file() for n in ("pom.xml", "build.gradle", "build.gradle.kts")):
        found.add("java-spring")
    pj = repo / "package.json"
    if pj.is_file():
        try:
            deps = json.loads(pj.read_text(encoding="utf-8"))
            sections = [deps.get(k) for k in ("dependencies", "devDependencies")] if isinstance(deps, dict) else []
            if any(isinstance(s, dict) and "vue" in s for s in sections):
                found.add("ts-vue")
        except (OSError, ValueError, AttributeError, TypeError):
            pass                                  # 形状不对的 package.json 只当认不出栈，不该挡住 init
    return sorted(found)


# 状态行的三种写法。规范形态：键（可有 ** 加粗）后跟冒号，值随便写——不是精确的 Confirmed 一律按 Draft。
# 没有冒号的两种：键加粗时值随便写（**状态** 评审中——散文里不会把「状态」加粗）；
# 没加粗时得像个状态值（Confirmed / Draft / 草稿 / 已定稿 …），不然前言里的「Status of this specification: stable」也成了状态行
_STATUS_LINE_RE = re.compile(r"^\s*\**\s*(?:状态|[Ss]tatus)\s*\**\s*[:：]\s*(.*?)\s*\**\s*$")
_STATUS_BOLD_RE = re.compile(r"^\s*\*\*\s*(?:状态|[Ss]tatus)\s*\*\*\s*(\S.*)$")
_STATUS_WORDS = ("[Cc]onfirmed", "[Dd]raft", "已确认", "确认", "草稿", "草案", "定稿", "已定稿", "待定", "待确认", "待评审", "评审中",
                 "已评审", "已通过", "通过评审", "评审通过", "已失效", "已废弃", "已作废", "正式")
_STATUS_LOOSE_RE = re.compile(r"^\s*\**\s*(?:状态|[Ss]tatus)\s*\**\s+(?=%s)(\S.*)$" % "|".join(_STATUS_WORDS))
_STATUS_LIST_RE = re.compile(r"^(?:[*+\-]|\d+\.)\s")     # 列表标记：后面是空格或 tab 都算（`*\t状态: …` 是 CommonMark 合法的列表项）

_H1_RE = re.compile(r"(?m)^#[ \t]+\S[^\r\n\f\v\x85\u2028\u2029]*")    # 标题只到本行为止：\r、U+2028 这些不是换行
_HEADING_RE = re.compile(r"^##\s")
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")


def _header_lines(text: str) -> list:
    """头部区的各行：H1 之后、第一个围栏外的二级标题之前。围栏里的 `## ` 是示例，不是标题。"""
    h1 = _H1_RE.search(text)
    out, fence = [], ""
    for line in text[h1.end():].splitlines() if h1 else text.splitlines():
        mark = _FENCE_RE.match(line.lstrip())
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence):
                fence = ""                                  # 不短于开栏的同一串才关得上
        elif mark:
            fence = mark.group(1)
        elif _HEADING_RE.match(line):
            break
        out.append(line)
    return out


def _design_status(text: str) -> str:
    """设计文档的状态。头部区（H1 到第一个围栏外的二级标题）里的状态行：出现过一个不是精确 Confirmed 的就按 Draft——
    旧的 Confirmed 行压在真的 Draft 之上、值写成小写 / 中文 / 别字，全都宁可多拦一次；全是 Confirmed 才放行；
    一条都没有是「未标注」。列表行（* - +，标记后是空格或 tab）、引文（>）里的不算——变更记录里的历史结论不算状态。"""
    seen = False
    for line in _header_lines(text):
        stripped = line.lstrip()
        if stripped.startswith(">") or _STATUS_LIST_RE.match(stripped):
            continue                                    # 引文与列表里的状态行不算
        m = _STATUS_LINE_RE.match(line) or _STATUS_BOLD_RE.match(line) or _STATUS_LOOSE_RE.match(line)
        if not m:
            continue
        if m.group(1).strip().strip("*").strip() != "Confirmed":
            return "Draft"
        seen = True
    return "Confirmed" if seen else "未标注"


def template_dir(repo: Path) -> Path | None:
    d = repo / "knowledge" / "template"
    return d if d.is_dir() else None


def host_lint_configs(repo: Path) -> list:
    """宿主自带的 lint 配置（只报不跑）：根下三层以内，跳过构建产物与依赖目录。"""
    pats = ("checkstyle*.xml", "pmd-rules*.xml", ".eslintrc*", "eslint.config.*", "detekt*.yml")
    skip = {"node_modules", "target", "build", "dist", ".git", "agentspace", "knowledge"}
    out, base = [], len(repo.parts)
    for root, dirs, files in os.walk(repo):
        depth = len(Path(root).parts) - base
        dirs[:] = [] if depth >= 3 else [d for d in dirs if d not in skip]
        out += [str(Path(root, f).relative_to(repo)) for f in files if any(Path(f).match(p) for p in pats)]
    return sorted(out)[:20]


def build_module(repo: Path, rel: str, markers: tuple) -> str | None:
    """文件往上找最近的含构建文件的目录 → 仓库相对路径（根是 "."）；没有返回 None。"""
    cur = (repo / rel).parent
    while True:
        if any((cur / m).is_file() for m in markers):
            return "." if cur == repo else str(cur.relative_to(repo)).replace(os.sep, "/")
        if cur == repo:
            return None
        cur = cur.parent


# ==================== 子命令：tools / status / init ====================


def cmd_tools(args, repo: Path) -> tuple:
    report = tools_report(load_rules(None))
    if args.install:
        failures, lines = install_tools(load_rules(None), repo)
        print("工具自举：" + ("完成" if not failures else f"{failures} 项没装上"))
        for line in lines:
            print(line)
        report = tools_report(load_rules(None))
    print(f"{'工具':<22}{'状态':<4}位置")
    for name, status, where in report:
        print(f"{name:<22}{status:<4}{where}")
    missing = [name for name, s, _ in report if s == "缺"]
    if missing:
        fetch = [n for n in missing if n in FETCHABLE]           # tools --install 装得了的
        by_hand = [n for n in missing if n not in FETCHABLE]     # java / mvn / node 只能自己装
        how = "`sk.py tools --install` 能装 " + "、".join(fetch) if fetch else ""
        how += ("；" if how else "") + "、".join(by_hand) + " 要自己装" if by_hand else ""
        return EXIT_FLOW, f"缺 {len(missing)} 样工具（{'、'.join(missing)}）：{how}；缺的工具对应关卡会 SKIPPED"
    return EXIT_OK, "工具齐全，继续工作流（`sk.py status`，没有台账就 `sk.py init --design <设计文档>`）"


_NEXT = {
    "init": "读设计文档与 knowledge/template/README.md（没有 knowledge/ 就全部手写），写 plan.json，"
            "跑 `sk.py plan --batch <plan.json>`",
    "planned": "把计划表原样给用户看，得到明确批准后 `sk.py plan --approve --because \"<原话摘要>\"`",
    "approved": "按计划写骨架（references/skeleton-rules.md），写完跑 `sk.py check`；按输出修到全 PASS",
    "done": "骨架已交付：把交付摘要原样给用户；下一步是详细逻辑实现（todos.md）",
}


def _next_hint(phase: str, repo: Path) -> str:
    if phase == "init":
        plan_p = work_dir(repo) / "plan.json"
        return (f"读设计文档与 knowledge/template/README.md（没有 knowledge/ 就全部手写），写 `{plan_p}`，"
                f"跑 `sk.py plan --batch {plan_p}`")
    return _NEXT[phase]


def cmd_status(args, repo: Path) -> tuple:
    st = load_state(repo)
    n_create = sum(1 for f in st["files"] if f["action"] == "create")
    print(f"仓库：{repo}")
    print(f"产物目录：{work_dir(repo)}")
    print(f"设计文档：{st['design']['path']}（状态：{st['design']['status']}）")
    print(f"阶段：{st['phase']}｜计划：新增 {n_create}、修改 {len(st['files']) - n_create}｜check 已跑 {st.get('check_rounds', 0)} 轮")
    if st.get("compile_cmd"):
        print(f"编译关卡用自定义命令：{st['compile_cmd']}")
    for gate, w in sorted(st.get("waived", {}).items()):
        print(f"已放行：{GATE_NAMES[gate]}（{w['because']}）")
    return EXIT_OK, _next_hint(st["phase"], repo)


def cmd_init(args, repo: Path) -> tuple:
    doc = Path(args.design).resolve()
    if not doc.is_file() or doc.suffix.lower() != ".md":
        raise SkError(f"设计文档不存在或不是 .md：{doc}", "设计文档必须由用户提供；确认路径后重跑 init")
    # 先说最要紧的：已经有台账（哪怕同时带了个读不了的 --rules，也先告诉用户去 status / --reset）
    if state_path(repo).is_file() and not args.reset:
        return EXIT_FLOW, f"已有台账（阶段 {load_state(repo)['phase']}）：用 `sk.py status` 续跑；确实要重来带 --reset"
    if args.accept_draft and not args.because:
        raise SkError("--accept-draft 必须带 --because（用户同意拿草稿开工的原话摘要）")
    rules = load_rules(args.rules)              # 覆盖文件读不了、键拼错了都在这里报
    try:
        text = doc.read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha256(doc.read_bytes()).hexdigest()
    except OSError as e:
        raise SkError(f"设计文档读不了：{e}")
    status = _design_status(text)
    if status == "Draft" and not args.accept_draft:
        return EXIT_FLOW, ("设计文档还是 Draft：先在 design-doc-writer 里 `dd.py confirm --doc design`；"
                           "用户明确同意拿草稿搭骨架时才带 --accept-draft --because \"<原话摘要>\" 重跑 init")
    tdir = template_dir(repo)
    # 第一层除保留名与点开头的之外都是人工维护的模板（knowledge-wiki 的目录规则）；只列直接放在那里的文件，子目录里的套模板时不找
    manual = sorted(p.name for p in tdir.iterdir() if p.is_file() and p.name not in ("README.md", "manifest.json", "NOTES.md")
                    and not p.name.startswith(".")) if tdir else []
    st = {
        "version": STATE_VERSION, "repo": str(repo),
        "out_dir": str(work_dir(repo)),
        "design": {"path": str(doc), "status": status, "sha256": digest,
                   "draft_accepted": args.because if (status == "Draft" and args.accept_draft) else None},
        "rules_file": str(Path(args.rules).resolve()) if args.rules else None,
        "compile_cmd": args.compile_cmd, "classes": None,
        "stacks": detect_stacks(repo),
        "template_dir": str(tdir) if tdir else None,
        "host_lint_configs": host_lint_configs(repo),
        "files": [], "phase": "init", "approved": None, "check_rounds": 0, "waived": {},
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_state(repo, st)
    print(f"产物目录：{work_dir(repo)}")
    print(f"设计文档：{doc}（状态：{status}{'，用户同意拿草稿开工' if st['design']['draft_accepted'] else ''}）")
    print(f"技术栈：{'、'.join(st['stacks']) or '没认出来'}")
    if tdir:
        n = sum(1 for _ in tdir.glob("roles/**/*.tmpl"))
        print(f"模板：{tdir}（{n} 份；模块 × 角色的表在 README.md，说明在 NOTES.md 生效区）")
        print("第一层的人工模板：" + ("、".join(manual) + "（找模板时优先于 roles/ 下的同名角色）" if manual else "还没有"))
    else:
        print("模板：仓库里没有 knowledge/template/，骨架全部手写（计划里 template 写 null）")
    print("宿主自带的 lint 配置（本技能不替你跑，读一下有没有要遵守的规矩）：" + ("、".join(st["host_lint_configs"]) or "没发现"))
    print(f"{'工具':<22}{'状态':<4}位置")
    for name, s, where in tools_report(rules):
        print(f"{name:<22}{s:<4}{where}")
    if st["compile_cmd"]:
        print(f"编译关卡用自定义命令：{st['compile_cmd']}")
    return EXIT_OK, _next_hint("init", repo)


# ==================== 子命令：plan ====================


def _root_template_dir(tdir: Path) -> str:
    """模块「.」在 roles/ 下的目录名：与 kw template.py build_template 的撞名逃逸同规则——
    真有个模块叫 _root 时根模块目录另起 __root、___root…（逐个加 _）。消费侧拿不到 kw 的模块清单，
    按盘上目录推：_root 与 __root 同时在时根在更深的那个（kw 只在 _root 被占时才逃逸）。"""
    name = "_root"
    while (tdir / "roles" / name).is_dir() and (tdir / "roles" / ("_" + name)).is_dir():
        name = "_" + name
    return name


def resolve_template(tdir: Path | None, ref: str, ext: str) -> Path | None:
    """「模块::角色」→ 先找第一层的人工模板 knowledge/template/<角色>.<扩展名>.tmpl（不分模块、只认同扩展名），
    没有再找自动生成的 knowledge/template/roles/<模块>/<角色>.<扩展名>.tmpl。模块「.」的模板目录叫 _root（撞名时跟进 kw 的逃逸别名）。"""
    if tdir is None:
        return None
    module, _, role = ref.partition("::")
    if not module or not role:
        return None
    manual = tdir / f"{role}{ext}.tmpl"
    if manual.is_file():
        return manual
    mdir = tdir / "roles" / (_root_template_dir(tdir) if module == "." else module)
    exact = mdir / f"{role}{ext}.tmpl"
    if exact.is_file():
        return exact
    # 别的扩展名的同名角色：逐个精确比对「角色.<一个扩展名>.tmpl」，不走 glob（角色名里的 * ? 会被当成通配符）
    for p in sorted(mdir.iterdir()) if mdir.is_dir() else []:
        if p.name.startswith(role + ".") and p.name.endswith(".tmpl") and "." not in p.name[len(role) + 1:-len(".tmpl")]:
            return p
    return None


def cmd_plan(args, repo: Path) -> tuple:
    if not args.approve and not args.batch:
        raise SkError("plan 需要 --batch <plan.json>（登记计划）或 --approve（记录批准）")
    if args.approve and args.batch:
        # 两个一起给时批准会先返回、批次文件根本不读：用户以为批准的是新计划，台账里却是旧的
        raise SkError("--approve 与 --batch 不能同时给：先 `plan --batch` 登记新计划，给用户看过后再 `plan --approve`")
    st = load_state(repo)
    if args.approve:
        if not args.because:
            raise SkError("--approve 必须带 --because（用户批准计划的原话摘要，审计留痕）")
        if st["phase"] != "planned":
            return EXIT_FLOW, "计划还没登记或已批准：先 `sk.py plan --batch <plan.json>`"
        st["phase"], st["approved"] = "approved", {"because": args.because, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        st["check_rounds"] = 0
        save_state(repo, st)
        print(f"计划已批准（{len(st['files'])} 条）：阶段 planned → approved")
        return EXIT_OK, _NEXT["approved"]
    batch = _read_json(Path(args.batch).resolve(), "计划批次文件 plan.json")
    entries = batch.get("entries") if isinstance(batch, dict) else batch
    if not isinstance(entries, list) or not entries:
        raise SkError("plan.json 要是 {\"entries\": [...]}（或直接一个数组），至少一条")
    tdir = template_dir(repo)
    problems, files, seen = [], [], set()
    for i, e in enumerate(entries):
        tag = f"第 {i + 1} 条"
        if not isinstance(e, dict):
            problems.append(f"{tag}：不是对象")
            continue
        try:
            rel = _rel_inside(repo, str(e.get("path", "")))
        except SkError as err:
            problems.append(f"{tag}：{err.msg}")
            continue
        action, role, tmpl = e.get("action"), e.get("role"), e.get("template")
        target = repo / rel
        if action not in ("create", "modify"):
            problems.append(f"{tag}：action 只能是 create 或 modify，现在是 {action!r}")
        elif action == "create" and target.exists():
            problems.append(f"{tag}：create 的文件已经存在 {rel}")
        elif action == "modify" and not target.is_file():
            problems.append(f"{tag}：modify 的文件不存在 {rel}")
        elif action == "modify" and not str(e.get("reason") or "").strip():
            problems.append(f"{tag}：modify 必须写 reason——改既有文件只许做登记式修改（OCP-2 只做加法）")
        if not role:
            problems.append(f"{tag}：缺 role（knowledge-wiki 的角色 id，如 controller / service / mapper / page / api）")
        if rel in seen:
            problems.append(f"{tag}：路径重复 {rel}")
        seen.add(rel)
        tmpl_path = None
        if tmpl is not None and re.search(r"[*?\[\]]", str(tmpl)):
            problems.append(f"{tag}：模板引用 {tmpl} 里不许有通配符（* ? [ ]），把模块与角色名写全")
        elif tmpl is not None:
            tmpl_path = resolve_template(tdir, str(tmpl), Path(rel).suffix)
            t_role = str(tmpl).partition("::")[2]
            if tmpl_path is None:
                module = str(tmpl).partition("::")[0]
                mdir = tdir / "roles" / (_root_template_dir(tdir) if module == "." else module) if tdir else None
                have = sorted({p.name.removesuffix(".tmpl").rsplit(".", 1)[0] for p in mdir.glob("*.tmpl")}) if mdir else []
                problems.append(f"{tag}：找不到模板 {tmpl}（{tdir or '仓库里没有 knowledge/template/'}；该模块有的角色："
                                f"{'、'.join(have) or '无'}）。找不到合适的模板就把 template 写 null（手写）")
            elif role and t_role != str(role):     # 交付摘要按 role 统计模板套用与手写：与套的模板对不上，就记成了另一个角色
                problems.append(f"{tag}：role 与模板角色对不上：role 是 {role!r}，模板 {tmpl} 的角色是 {t_role!r}"
                                "——role 改成模板的角色，或换成该角色的模板；没有就 template 写 null（手写）")
        files.append({"path": rel, "action": action if action in ("create", "modify") else str(action),
                      "role": str(role or ""), "template": tmpl, "tmpl": str(tmpl_path) if tmpl_path else None,
                      "reason": str(e.get("reason") or ""), "from": str(e.get("from") or "")})
    if problems:
        raise SkError("计划没通过校验：\n  " + "\n  ".join(problems), "改 plan.json 后重跑 `sk.py plan --batch`")
    was = st["phase"]
    # 计划变了，之前的批准、修复轮次、放行记录、--classes 全部作废：放行是逐次用户同意的事
    st.update({"files": files, "phase": "planned", "approved": None, "check_rounds": 0, "waived": {}, "classes": None})
    save_state(repo, st)
    if was in ("approved", "done"):
        print("计划变了：之前的批准作废，需要重新批准")
    w_path = max(24, min(64, max(len(f["path"]) for f in files)))
    w_role = max(6, max(len(f["role"]) for f in files))
    print(f"{'动作':<8}{('文件').ljust(w_path)}  {('角色').ljust(w_role)}  模板")
    for f in files:
        tail = f["template"] or ("手写" if f["action"] == "create" else "")
        if f["tmpl"] and Path(f["tmpl"]).parent == tdir:
            tail += "（第一层的人工模板）"        # 实际套的不是 roles/ 下的：写骨架的要读第一层那份
        print(f"{f['action']:<8}{f['path'].ljust(w_path)}  {f['role'].ljust(w_role)}  {tail}{('（' + f['reason'] + '）') if f['reason'] else ''}")
    hand = sorted({f["role"] for f in files if f["action"] == "create" and f["template"] is None})
    if hand:
        print(f"手写（没套模板）的角色：{'、'.join(hand)}")
    return EXIT_OK, _NEXT["planned"]


# ==================== 关卡 1：形态 ====================


def _read_raw(p: Path) -> str:
    r"""原样读文本，行尾不翻译。引擎的行号要与 git 的新增行对得上，只能按 \n 数行：
    Path.read_text() 走通用换行，会把孤 \r 翻成 \n——它后面的行号整体漂一行。"""
    with open(p, encoding="utf-8", errors="replace", newline="") as f:
        return f.read()


def _line_of(m, lines: list, group=0) -> int:
    r"""正则 match 的第 group 组起点在第几行（1 基）。按组里的位置算，不按整个 match 的起点：
    `^\s*package` 这类前缀能跨过上面的空行，起点会落在空行上。"""
    return m.string.count("\n", 0, m.start(group)) + 1


def shape_gate(repo: Path, files: list) -> Gate:
    """脚本自己查、纯正则：文件在且非空、没有残留占位符和模板头、Java 的 package 与 public 类型名跟文件对得上。
    改的既有文件只查这次新增的行——历史内容里的模板头、$TYPE$ 之类的字样不归这次修改管。"""
    g = Gate("形态")
    for f in files:
        rel, p = f["path"], repo / f["path"]
        try:
            text = _read_raw(p)
        except OSError:
            g.items.append(Item(rel, 0, "SHAPE", "文件不存在"))
            continue
        if not text.strip():
            g.items.append(Item(rel, 0, "SHAPE", "文件是空的"))
            continue
        # 新建文件全查；改的文件只查新增行（git 给不出 diff 就整文件查）
        added = _added_lines(repo, rel) if f.get("action") == "modify" else None
        # 行号只按 \n 数，与 git 的新增行同一个口径（splitlines 还按 \f、\v、孤 \r、\x85、U+2028 断行，之后的行号会整体漂移）
        lines = text.split("\n")
        for i, line in enumerate(lines, 1):
            if added is not None and i not in added:
                continue
            hit = _PLACEHOLDER_RE.search(line)
            if hit:
                g.items.append(Item(rel, i, "SHAPE", f"残留模板占位符 {hit.group(0)}：换成设计文档里的真名实参"))
            mark = next((mk for mk in _HEADER_MARKS if mk in line), None)
            if mark:
                g.items.append(Item(rel, i, "SHAPE", "把模板的文件头说明抄进来了：模板头只是共识与占位符说明，不进骨架"))

        def touched(m, group=0) -> bool:
            r"""这个声明是不是这次写的：modify 只认声明所在的那一行在新增行里（新建 / 给不出 diff 的整文件都算）。
            行号按 group（包名、类型名）所在的行算，不按 match 的起点——`^\s*package` 的前缀能跨过上面的空行、
            注解与声明之间的 \s+ 能跨过旧的注解行，只新增声明那一行时起点落在旧行上。"""
            return added is None or _line_of(m, lines, group) in added

        if rel.endswith(".java"):
            m = _SRC_ROOT_RE.search(rel)
            pm = _PACKAGE_RE.search(text)
            if m and pm and touched(pm, 1) and pm.group(1) != ".".join(Path(rel[m.end():]).parts[:-1]):
                g.items.append(Item(rel, 0, "SHAPE", f"package {pm.group(1)} 与所在目录不符"))
            # 只看第一个（顶层）类型，而且只管 public 的：包级私有的类里嵌着 public 类是合法写法
            tm = _TOP_TYPE_RE.search(text)
            if tm and touched(tm, "name") and "public" in tm.group("head").split() and tm.group("name") != Path(rel).stem:
                g.items.append(Item(rel, 0, "SHAPE", f"public 类型名 {tm.group('name')} 与文件名 {Path(rel).name} 不符"))
        elif rel.endswith(".vue") and "<script" not in text and (added is None or not any(added)):
            # 旧 .vue 缺 script 块只在没有新增内容时才报：登记式修改不负责补历史结构
            g.items.append(Item(rel, 0, "SHAPE", ".vue 文件里没有 <script> 块"))
    if g.items:
        g.status, g.note = FAIL, f"{len(g.items)} 条"
    return g


# ==================== 关卡 2：规矩（Checkstyle + ESLint） ====================


def _why(out: str) -> str:
    """工具没给出结果时，拿异常信息行（不是调用栈）当原因。"""
    lines = [l.strip() for l in out.strip().splitlines()
             if l.strip() and not l.strip().startswith(("at ", "...", "$ "))]
    return " ｜ ".join(l[:160] for l in lines[:5]) or "没有输出"


def _mentions_path(out: str, path: str) -> bool:
    """输出里是不是提到这个路径（前后都不是路径字符）：不是别的路径的一截。"""
    return re.search(r"(?<![\w./\\-])" + re.escape(path) + r"(?![\w./\\-])", out) is not None


def _checkstyle_run(java, jar, cfg, repo, files, log) -> tuple:
    """跑一批文件 → (退出码, 输出, 解析出来的 XML 根；stdout 上没有 XML 给 None)。"""
    code, out = _run([java, "-cp", str(jar), "com.puppycrawl.tools.checkstyle.Main", "-f", "xml",
                      "-c", str(cfg), *[str(repo / f) for f in files]], repo, 600, log)
    head, end = out.find("<?xml"), out.rfind("</checkstyle>")
    # stderr 接在 stdout 后面（Checkstyle 启动时会打一行日志），只取到 </checkstyle> 为止
    try:
        root = ET.fromstring(out[head:end + len("</checkstyle>")]) if head >= 0 and end >= 0 else None
    except ET.ParseError:
        root = None
    return code, out, root


def run_checkstyle(repo: Path, rules: dict, profile: str, files: list) -> Gate:
    """只送检计划内的文件。退出码等于错误条数（不是布尔值），所以一律解析 XML 输出。"""
    g = Gate("Checkstyle")
    gap = _checkstyle_gap(rules)
    if gap:
        g.status, g.note = SKIPPED, gap
        return g
    jar, java = find_jar(rules, "checkstyle"), shutil.which("java")
    gen = work_dir(repo) / "gen"
    cfg = gen / "checkstyle.xml"
    _atomic_write_text(cfg, render_checkstyle(rules, profile))
    pending, root, out, attempt = list(files), None, "", 0
    while True:
        log = gen / f"checkstyle-{attempt}.log"     # 每一遍各写各的：重跑不能把中止那一遍的异常盖掉
        code, out, root = _checkstyle_run(java, jar, cfg, repo, pending, log)
        if root is not None and list(root.iter("file")):
            break
        # 一个文件语法坏了，Checkstyle 13 会中止整批（退出码 254、stdout 上没有 XML）：
        # 把它单算一条 PARSE（是骨架的问题，不是环境的），其余的再跑一遍，别让一个好文件的发现跟着丢
        # 路径按边界匹配：裸子串的话，"仓库/java/Foo.java" 会被 "仓库/src/main/java/Foo.java" 的异常牵连
        broken = [f for f in pending if _mentions_path(out, str(repo / f))] \
            if "Exception was thrown" in out or "while processing" in out else []
        if not broken:
            break
        reason = next((l.strip() for l in reversed(out.splitlines()) if l.strip().startswith("Caused by")), "")
        reason = re.sub(r"^Caused by:\s*[\w.]+\.(\w+):", r"\1:", reason)[:200]
        g.items += [Item(f, 0, "PARSE", f"Checkstyle 解析不了这个文件（多半是语法错误）：{reason or '见日志'}"
                                f"（完整输出在 gen/{log.name}）") for f in broken]
        pending = [f for f in pending if f not in broken]
        attempt += 1
        if not pending:
            root = None
            break
    if root is None and not g.items:
        g.status = ERROR
        g.note = "Checkstyle 没给出结果：" + _why(out)
        if "UnsupportedClassVersion" in out or "class file version" in out:
            g.note += f"（这份 Checkstyle 要 JDK {CHECKSTYLE_JAVA} 及以上）"
        return g
    for fe in root.iter("file") if root is not None else []:
        rel = _relpath(repo, fe.get("name"))
        for err in fe:
            if err.tag != "error":
                continue
            name = err.get("source") or ""
            rule = name.rsplit("#", 1)[1] if "#" in name else "PARSE"
            g.items.append(Item(rel, int(err.get("line") or 0), rule, err.get("message", "").strip(),
                                err.get("severity") != "error"))
    g.status = FAIL if any(not i.warn for i in g.items) else PASS
    return g


def _first_json(out: str):
    """stdout+stderr 拼接串里的第一个 JSON 值（ESLint -f json 的结果）：从第一个 [ 起完整解析一个值，
    后面接着的 stderr（Node 的弃用告警，方括号里还带编号）一概不看。"""
    i = out.find("[")
    if i < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(out, i)[0]
    except ValueError:
        return None


def run_eslint(repo: Path, rules: dict, profile: str, files: list) -> Gate:
    """配置写在工具链目录、cwd 用宿主根目录、文件给绝对路径——实测这样仓库外的配置对宿主文件生效。"""
    g = Gate("ESLint")
    chain = node_toolchain()
    if not chain:
        g.status, g.note = SKIPPED, "没找到 ESLint 工具链（sk.py tools --install 会装到 ~/.cache/code-skeleton-generator/node）"
        return g
    node, bin_js = chain
    gen = work_dir(repo) / "gen"
    # 配置必须住在工具链目录里（插件从同目录的 node_modules 解析）；文件名带内容摘要，
    # 两个仓库（阈值、目录前缀不同）同时跑也不会互相覆盖对方的配置
    roots = {build_module(repo, f, ("package.json",)) or "." for f in files}
    text = render_eslint(rules, profile, roots)
    cfg = cache_home() / "node" / f"eslint.config.{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}.mjs"
    _atomic_write_text(cfg, text)
    code, out = _run([node, str(bin_js), "--config", str(cfg), "--no-inline-config", "--format", "json",
                      *[str((repo / f).resolve()) for f in files]], repo, 600, gen / "eslint.log")
    results = _first_json(out)
    if code not in (0, 1) or not isinstance(results, list):
        g.status = ERROR
        g.note = "ESLint 没给出结果：" + _why(out)
        return g
    if len(results) != len(files):
        g.status = ERROR
        g.note = f"有文件没被 ESLint 检查（送检 {len(files)}，结果 {len(results)}）：多半是配置没生效"
        return g
    rmap = {r["ts"]["eslint"]: r["id"] for r in rules["rules"] if r.get("ts") and r["ts"].get("eslint")}
    for res in results:
        rel = _relpath(repo, res["filePath"])
        for m in res["messages"]:
            rule = m.get("ruleId") or "PARSE"
            g.items.append(Item(rel, m.get("line") or 0, rmap.get(rule, rule), m.get("message", "").strip(), m.get("severity") == 1))
    g.status = FAIL if any(not i.warn for i in g.items) else PASS
    return g


def _odd_breaks(repo: Path, path: str) -> bool:
    """文件里有没有 ESLint / Checkstyle 当换行、git 不当的字符（U+2028 / U+2029、孤 \r）：有的话两边行号对不上，不能按行过滤。
    \f、\v、\x85、CRLF 实测两边一致，不在其内。"""
    try:
        return _ODD_BREAK_RE.search(_read_raw(repo / path)) is not None
    except OSError:
        return True


def rules_gate(repo: Path, rules: dict, profile: str, files: list) -> Gate:
    """files 的每一项是路径（当新建文件 / 整文件处理）或 {path, action}（modify 的只看新增行上的发现）。"""
    g = Gate("规矩")
    paths = [f["path"] if isinstance(f, dict) else f for f in files]
    # modify 文件这次新增的行：规矩关卡也只报新增行上的发现——历史代码的旧账不卡登记式修改。
    # 工具的行号与 git 对不上的文件（里有 U+2028 / U+2029、孤 \r）不过滤，整文件查：宁可多报，不让过滤静默吞掉发现
    scope = {f["path"]: None if _odd_breaks(repo, f["path"]) else _added_lines(repo, f["path"]) for f in files
             if isinstance(f, dict) and f.get("action") == "modify"}
    java = [f for f in paths if f.endswith(tuple(rules["exts"]["java"]))]
    ts = [f for f in paths if f.endswith(tuple(rules["exts"]["ts"]))]
    kotlin = [f for f in paths if f.endswith(tuple(rules["exts"]["kotlin"]))]
    other = [f for f in paths if f not in java and f not in ts and f not in kotlin]
    parts = [p for p in (run_checkstyle(repo, rules, profile, java) if java else None,
                         run_eslint(repo, rules, profile, ts) if ts else None) if p]
    for p in parts:
        # 行号 0 是整文件级的发现（Checkstyle 的 PARSE）：语法坏了就是这次的问题，不随新增行过滤
        p.items = [i for i in p.items if not (i.file in scope and scope[i.file] is not None
                                              and i.line and i.line not in scope[i.file])]
        if p.status in (PASS, FAIL):
            # 过滤后重算：唯一的硬发现在历史行上时，这一部件其实是过的。不重算就成了「FAIL（0 条）」——
            # 清单是空的，FAIL 又放行不了，check 死循环在「按上面的清单修骨架后重跑」
            p.status = FAIL if any(not i.warn for i in p.items) else PASS
    notes = []
    for p in parts:
        g.items.extend(p.items)
        if _WORST[p.status] > _WORST[g.status]:
            g.status = p.status
        if p.status in (SKIPPED, ERROR):
            notes.append(f"{p.name} {p.status}：{p.note}")
        else:
            notes.append(f"{p.name} {p.status}（{sum(1 for i in p.items if not i.warn)} 条）")
    if kotlin:
        if _WORST[g.status] < _WORST[SKIPPED]:
            g.status = SKIPPED
        notes.append(f"{len(kotlin)} 个 Kotlin 文件没查（首版不支持 .kt）")
    if other:
        notes.append(f"{len(other)} 个非代码文件不做规矩检查：{'、'.join(Path(f).name for f in other[:5])}")
    g.note = "；".join(notes)
    return g


# ==================== 关卡 3：编译 ====================


def _pom_modules(repo: Path, mod: str) -> list:
    """pom.xml 直接声明的 <modules>（忽略命名空间；挂在 profile 里的不算）。"""
    try:
        root = ET.parse(repo / mod / "pom.xml").getroot()
    except (OSError, ET.ParseError):
        return []
    return [m.text.strip() for el in root if el.tag.rsplit("}", 1)[-1] == "modules"
            for m in el if m.text and m.text.strip()]


def _reactor_modules(repo: Path, at: str = ".", acc=None) -> set:
    """从 at 的 pom 顺着 <modules> 能走到的所有模块目录（仓库相对路径）。"""
    acc = set() if acc is None else acc
    for name in _pom_modules(repo, at):
        child = os.path.normpath(os.path.join(at, name)).replace(os.sep, "/")
        if child not in acc and not child.startswith("..") and (repo / child / "pom.xml").is_file():
            acc.add(child)
            _reactor_modules(repo, child, acc)
    return acc


def _gradlew_cmd(wrapper: Path) -> list:
    return [str(wrapper)] if os.access(wrapper, os.X_OK) else ["sh", str(wrapper)]


def compile_jobs(repo: Path, rules: dict, files: list, custom: str | None) -> tuple:
    """→ (编译任务, 没法编译的说明)。说明非空时编译关卡不算过：有计划内的文件没被编译验证到。"""
    if custom:
        return [Job("custom", custom, repo, "自定义编译命令")], []
    jobs, notes = [], []
    no_mvn = "没找到 mvn / mvnw，Java 骨架没法编译（装上构建工具，或用户同意后 `check --waive compile` 放行）"
    java = [f for f in files if f.endswith(tuple(rules["exts"]["java"]))]
    if java:
        poms = {m for m in (build_module(repo, f, ("pom.xml",)) for f in java) if m}
        gradles = sorted({m for m in (build_module(repo, f, ("build.gradle", "build.gradle.kts")) for f in java) if m})
        if poms:
            flags = ["-q", "-B", "-Dcheckstyle.skip=true", "-Dpmd.skip=true", "-Dspotbugs.skip=true",
                     "-Dmaven.javadoc.skip=true", "-Denforcer.skip=true", "compile"]   # 只问「编不编得过」：validate 阶段的规矩不归本关卡管
            # 根 pom 的 <modules> 聚合树里的模块：从仓库根 -pl … -am（依赖模块跟着从源码编，~/.m2 里的旧 jar 带不偏结果）。
            # 不在聚合树里的（根上没有 pom，或根 pom 没列它）： reactor 里选不到，只能到模块目录里自己编
            reactor = {m for m in poms if (repo / "pom.xml").is_file() and (m == "." or m in _reactor_modules(repo))}
            mvn = _mvn_tool(repo)
            if reactor:
                if mvn:
                    scoped = reactor != {"."}
                    jobs.append(Job("maven", mvn + flags + (["-pl", ",".join(sorted(reactor)), "-am"] if scoped else []),
                                    repo, "mvn compile" + (f" -pl {','.join(sorted(reactor))} -am" if scoped else "")))
                else:
                    notes.append(no_mvn)
            for mod in sorted(poms - reactor):
                # 模块自己的 mvnw 优先，其次仓库根的 mvnw（mvn 已经是这个顺序），最后才是 PATH 上的
                w = repo / mod / "mvnw"
                own = _gradlew_cmd(w) if w.is_file() else mvn
                if own:
                    jobs.append(Job("maven", own + flags, repo / mod, f"mvn compile（在 {mod} 里）"))
                else:
                    notes.append(f"{mod}：{no_mvn}")
        # Gradle：模块目录里的 gradlew 优先，没有就用仓库根的（任务名带模块路径），再没有才找 PATH 上的 gradle
        root_tasks = []
        for mod in gradles:
            gw = shutil.which("gradle")
            if (repo / mod / "gradlew").is_file():
                jobs.append(Job("gradle", _gradlew_cmd(repo / mod / "gradlew") + ["compileJava", "-q", "--console=plain"],
                                repo / mod, f"gradle compileJava（{mod}）"))
            elif (repo / "gradlew").is_file():
                root_tasks.append("compileJava" if mod == "." else f":{mod.replace('/', ':')}:compileJava")
            elif gw:
                jobs.append(Job("gradle", [gw, "compileJava", "-q", "--console=plain"], repo / mod, f"gradle compileJava（{mod}）"))
            else:
                notes.append(f"{mod}：没找到 gradle / gradlew，Java 骨架没法编译（装上构建工具，或用户同意后 `check --waive compile` 放行）")
        if root_tasks:
            jobs.append(Job("gradle", _gradlew_cmd(repo / "gradlew") + sorted(root_tasks) + ["-q", "--console=plain"],
                            repo, "gradlew " + " ".join(sorted(root_tasks))))
        test_src = [f for f in java if re.search(r"(?:^|/)src/test/", f)]
        if test_src:
            notes.append(f"{len(test_src)} 个测试源文件不在编译范围（本技能不该写测试——SKILL.md 硬约束 2）："
                         f"{'、'.join(Path(f).name for f in test_src[:5])}")
        # 不在任何构建模块里的 Java 文件逐个点名：别的文件有模块、任务也过了，它们仍是没被编译验证到的
        loose = [f for f in java if not build_module(repo, f, ("pom.xml",))
                 and not build_module(repo, f, ("build.gradle", "build.gradle.kts"))]
        if loose:
            notes.append(f"{len(loose)} 个 Java 文件不在任何 pom.xml / build.gradle 的模块里，没法编译："
                         f"{'、'.join(Path(f).name for f in loose[:5])}（挪进构建模块，或用户同意后放行）")
    kotlin = [f for f in files if f.endswith(tuple(rules["exts"]["kotlin"]))]
    if kotlin:
        notes.append(f"{len(kotlin)} 个 Kotlin 文件没编译（首版不支持 .kt 的编译关卡）：{'、'.join(Path(f).name for f in kotlin[:5])}")
    ts_exts = tuple(rules["exts"]["ts"])
    node, roots, orphans = shutil.which("node"), [], []
    for f in files:
        if f.endswith(ts_exts):
            root = build_module(repo, f, ("package.json",))
            (roots if root else orphans).append(root or f)
    if orphans:
        notes.append(f"{len(orphans)} 个 TS / Vue 文件上面没有 package.json，没法编译：{'、'.join(Path(f).name for f in orphans[:5])}")
    for root in sorted(set(roots)):
        base = repo / root
        for tool, script in (("vue-tsc", "vue-tsc/bin/vue-tsc.js"), ("tsc", "typescript/bin/tsc")):
            js = base / "node_modules" / script
            has_vue = any(f.endswith(".vue") for f in files if (build_module(repo, f, ("package.json",)) or ".") == root)
            if js.is_file() and (base / "tsconfig.json").is_file() and node:
                if tool == "tsc" and has_vue:
                    # 纯 tsc 不解析 .vue：装了它任务也会 exit 0，.vue 全都白查——别建这个任务
                    notes.append(f"{root}：有 .vue 文件但没有 vue-tsc（tsc 不解析 .vue）——装 vue-tsc，"
                                 f"或用户同意后 `check --waive compile` 放行")
                    break
                # --pretty false：输出格式钉死成 file(l,c): error（tsconfig 设 pretty 时是 ANSI + file:l:c - error）
                # --listFiles：成功之后要核对计划文件真在 tsconfig 程序里（include 外的文件 tsc 根本不看）
                jobs.append(Job("tsc", [node, str(js), "--noEmit", "--pretty", "false", "--listFiles"],
                                base, f"{tool} --noEmit（{root}）"))
                break
        else:
            why = "没找到 node" if not node else f"{base / 'node_modules'} 里没有 vue-tsc / tsc，或没有 tsconfig.json"
            notes.append(f"{root}：{why}——.vue 只过了 ESLint 的语法解析；要真编译就用自定义编译命令"
                         f"（`sk.py check --compile-cmd \"<命令>\"` 指定，记进台账、下次不用再给），"
                         f"或用户同意后 `check --waive compile` 放行")
    return jobs, notes


def _java_errors(out: str, cwd: Path, repo: Path) -> list:
    """Maven 与 javac 两种格式都收，按 (文件, 行) 去重：Maven 会把同一条错误打印两遍。"""
    found, seen = [], set()
    for m in _MVN_ERR_RE.finditer(out):
        path, line, msg = m.group(1), int(m.group(2)), m.group(4)
        full = path if os.path.isabs(path) else os.path.join(str(cwd), path)
        key = (_relpath(repo, full), line)
        if key not in seen:
            seen.add(key)
            found.append((key[0], line, msg.strip()))
    for m in _JAVAC_ERR_RE.finditer(out):
        path, line, msg = m.group(1), int(m.group(2)), m.group(3)
        full = path if os.path.isabs(path) else os.path.join(str(cwd), path)
        key = (_relpath(repo, full), line)
        if key not in seen:
            seen.add(key)
            found.append((key[0], line, msg.strip()))
    return found


def _tail(out: str, n: int = 6) -> str:
    return " ⏎ ".join(l.strip() for l in out.strip().splitlines()[-n:])


def _ts_errors(out: str, cwd: Path, repo: Path) -> list:
    r"""tsc / vue-tsc 的错误：file(line,col): error（tsc 任务、自定义命令）与 pretty 的 file:line:col - error 两种形状，先剥 ANSI。
    文件名前后的空白去掉（自定义命令的输出可能被包了一层缩进）。两种形状重叠在同一行的 pretty 匹配不收
    （错误说明里引了 pretty 形状的字符串）。pretty 输出的代码框行（行号栏 + 空格 + 源码，里面可能引了错误形的字符串）
    不算错误：文件名以「行号 + 空格」起头的丢弃——盘上真有这个文件的除外（目录名以数字加空格开头的不是代码框）。"""
    out = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out)   # pretty 输出带 ANSI 控制序列（不止 SGR 颜色码）
    found = []
    for rx, primary in ((_TS_ERR_RE, ()), (_TS_PRETTY_RE, list(_TS_ERR_RE.finditer(out)))):
        for m in rx.finditer(out):
            if any(m.start() < p.end() and p.start() < m.end() for p in primary):
                continue
            raw = m.group(1).strip()
            full = raw if os.path.isabs(raw) else os.path.join(str(cwd), raw)
            if _GUTTER_RE.match(raw) and not os.path.isfile(full):
                continue
            found.append((_relpath(repo, full), int(m.group(2)), f"{m.group(4)}: {m.group(5).strip()}"))
    seen, uniq = set(), []
    for f, l, msg in found:
        if (f, l, msg) not in seen:
            seen.add((f, l, msg))
            uniq.append((f, l, msg))
    return uniq


def _worse(g: Gate, status: str) -> None:
    """多个任务各报各的，按最坏的算：后面的 FAIL 不该盖掉前面的 ERROR。"""
    if _WORST[status] > _WORST[g.status]:
        g.status = status


def _slash(p: Path, repo: Path) -> str:
    """仓库相对路径，分隔符一律 /（与 build_module 同一口径）：Windows 上 `web\app` 才对得上 `web/app`。"""
    return "." if p == repo else str(p.relative_to(repo)).replace(os.sep, "/")


def compile_gate(repo: Path, rules: dict, files: list, custom: str | None, timeout: int) -> Gate:
    g = Gate("编译")
    rel_files = [f["path"] if isinstance(f, dict) else f for f in files]
    jobs, notes = compile_jobs(repo, rules, rel_files, custom)
    if not jobs and not notes:
        g.note = "不涉及（计划里没有要编译的文件）"       # 纯登记式计划：没有东西可查就是过了，别逼人放行
        return g
    if not jobs:
        g.status, g.note = SKIPPED, "；".join(notes) or "没有要编译的文件"
        return g
    plan, labels, failed = set(rel_files), [], False
    src = tuple(rules["exts"]["ts"])          # 分诊用的源码扩展名：.js 在 allowJs / checkJs 项目里也进程序、也会报错
    gen = work_dir(repo) / "gen"
    for n, job in enumerate(jobs):
        labels.append(job.label)
        code, out = _run(job.cmd, job.cwd, timeout, gen / f"compile-{n}.log")
        if job.kind == "tsc":
            # tsc 只查 tsconfig 程序里的文件：include / exclude 之外的计划文件它根本不看，exit 0 也是白查。
            # .js / .jsx 这类要开了 allowJs / checkJs 才进程序：没在清单里就是没被类型检查，照样点名；路径按整行比并归一化大小写与分隔符
            # （tsc 的 --listFiles 打正斜杠，Windows 的 resolve() 给反斜杠）
            owned = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"} | ({".vue"} if "vue-tsc" in job.label else set())
            root = _slash(job.cwd, repo)
            mine = [f for f in plan if Path(f).suffix in owned
                    and (build_module(repo, f, ("package.json",)) or ".") == root]
            # 只收像源文件路径的行：错误行（src/a.ts(3,5): error …）resolve 出来是怪串，不能当清单
            listed = {os.path.normcase(str(Path(l.strip()).resolve())) for l in out.splitlines()
                      if l.strip() and Path(l.strip()).suffix in owned}
            absent = [f for f in mine if os.path.normcase(str((repo / f).resolve())) not in listed] if listed else []
            # listed 为空说明输出里一行路径都没有（工具没给清单）：核对不了，别乱报。
            # 退出非零（既有代码有类型错误）时 tsc 同样给清单：对账照做，不然 include 外的计划文件借着「既有代码不计」拿到 PASS
            if absent:
                _worse(g, SKIPPED)
                g.note += (f"{job.label}：{len(absent)} 个计划文件不在 tsconfig 程序里（include/exclude 之外，"
                           f"或 .js / .jsx 没开 allowJs / checkJs），"
                           f"类型没被检查：{'、'.join(Path(f).name for f in absent[:5])}。")
        if code == 0:
            continue
        failed = True
        if job.kind == "tsc":
            # tsc 查的是整个项目：既有代码的错误不计，只看落在计划内文件上的
            errs = _ts_errors(out, job.cwd, repo)
            mine = [e for e in errs if e[0] in plan]
            if mine:
                _worse(g, FAIL)
                g.items += [Item(f, l, "COMPILE", msg) for f, l, msg in mine]
            elif any(Path(e[0]).suffix in src for e in errs):
                # 错误落在源码文件上（哪怕是计划外的源码，.js 这类 allowJs / checkJs 才进程序的也算）
                # 说明 tsconfig 程序本身是好的：既有代码不计
                g.note += f"{job.label}：既有代码有 {len(errs)} 条类型错误，不在本次文件里，不计。"
            elif errs:
                # 错误全落在非源码上（tsconfig.json 的 TS5xxx）：配置坏了，一个文件都没被检查
                _worse(g, ERROR)
                g.note += (f"{job.label}：报的 {len(errs)} 条错误都不在源码文件上（多半 tsconfig 有错），"
                           f"计划文件一个都没被类型检查：看 gen/ 里这一轮的日志。")
            else:
                _worse(g, ERROR)
                g.note += f"{job.label} 退出码 {code}：" + ("超时" if code == 124 else _tail(out)) + "。"
            continue
        # 自定义编译命令的输出不知道是谁打的：Java 与 tsc 两种格式都收
        errs = _java_errors(out, job.cwd, repo) + (_ts_errors(out, job.cwd, repo) if job.kind == "custom" else [])
        mine = [e for e in errs if e[0] in plan]
        rest = len(errs) - len(mine)
        if mine:
            _worse(g, FAIL)
            g.items += [Item(f, l, "COMPILE", msg) for f, l, msg in mine]
        if rest:
            g.note += f"{job.label}：另有 {rest} 条编译错误不在本次文件里（既有代码），看 gen/compile-{n}.log。"
            if not mine:
                # 骨架自己的文件没错、别处编不过：这次验证不了，但不是骨架的错（放行得了）
                _worse(g, ERROR)
        if not mine and not rest:
            _worse(g, ERROR)
            if code == 124:
                why = f"超过 {timeout} 秒没编完（大仓库首次 -am 会慢；`check --timeout 1800` 放宽）"
            elif _ENV_RE.search(out):
                why = "依赖拉不下来：检查私服 / 镜像 / 网络"
            else:
                why = f"退出码 {code}：" + _tail(out)
            g.note += f"{job.label}：{why}。"
    if any(not i.warn for i in g.items):
        g.status = FAIL                           # 计划内的文件真有编译错：先修骨架，环境问题写在说明里；FAIL 放行不了
    # 「通过」只写给真过了的：对账触发 SKIPPED 时别拼出「… 通过；… 1 个计划文件不在 tsconfig 程序里」
    head = "；".join(labels) + (" 通过" if not failed and g.status == PASS else "")
    if notes:
        # 有计划内的文件压根没进编译：任务都过了也不算过
        _worse(g, SKIPPED)
        g.note = head + "；" + "；".join(notes) + (f"；{g.note}" if g.note else "")
    elif g.status == PASS:
        # tsc 查整个项目：既有代码有类型错误时本次照样算过，但要把「既有 N 条，不计」留在说明里
        g.note = head + (f"；{g.note}" if g.note else "")
    else:
        g.note = (head + "。" + g.note).strip("。")
    return g


# ==================== 关卡 4：架构（Java ArchUnit + TS/Vue 依赖图） ====================

_VUE_SCRIPT_RE = re.compile(r"<script\b[^>]*>([\s\S]*?)</script>", re.I)
_TS_TOKEN_RE = re.compile(
    r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`|//[^\n]*|/\*[\s\S]*?\*/)'
)
_TS_FROM_RE = re.compile(
    r'(?:^|[;\n}])\s*(import|export)\s+(type\s+)?([^;"\'\n]*(?:\n[^;"\'\n]*){0,8}?)\s+from\s+["\']([^"\']+)["\']'
)
_TS_SIDE_IMPORT_RE = re.compile(r'(?:^|[;\n}])\s*import\s+["\']([^"\']+)["\']')
_TS_DYN_IMPORT_RE = re.compile(r'\b(?:import|require)\s*\(\s*["\']([^"\']+)["\']\s*\)')
_TS_RESOLVE_EXTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue")
_JS_TO_TS_SWAP = {".js": (".ts", ".tsx"), ".jsx": (".tsx", ".ts"), ".mjs": (".mts",), ".cjs": (".cts",)}


def _ts_clause_is_type_only(clause: str) -> bool:
    """没写 `import type` 但花括号里每个成员都带行内 `type` 修饰（`import { type A } from "x"`）：同样是纯类型导入。"""
    body = clause.strip()
    if not (body.startswith("{") and body.endswith("}")):
        return False
    specs = [s.strip() for s in body[1:-1].split(",") if s.strip()]
    return bool(specs) and all(s.split()[0] == "type" for s in specs)


def _ts_clean_source(text: str, is_vue: bool) -> str:
    """去掉非 <script> 区域与注释，保留原始换行数以保证行号准确。"""
    if is_vue:
        out, pos = [], 0
        for m in _VUE_SCRIPT_RE.finditer(text):
            out.append("\n" * text[pos:m.start(1)].count("\n"))
            out.append(m.group(1))
            pos = m.end(1)
        text = "".join(out)

    def _mask(m: re.Match) -> str:
        tok = m.group(0)
        if tok.startswith("//"):
            return ""
        if tok.startswith("/*"):
            return "\n" * tok.count("\n")
        return tok

    return _TS_TOKEN_RE.sub(_mask, text)


def _ts_extract_imports(text: str, is_vue: bool) -> list[tuple[int, str, bool]]:
    """提取静态/动态 import 与 re-export → [(行号, specifier, is_type_only)]。"""
    cleaned = _ts_clean_source(text, is_vue)
    found: list[tuple[int, str, bool]] = []
    seen: set[tuple[int, str, bool]] = set()

    def _add(pos: int, spec: str, type_only: bool) -> None:
        ln = cleaned.count("\n", 0, pos) + 1
        key = (ln, spec, type_only)
        if key not in seen:
            seen.add(key)
            found.append(key)

    for m in _TS_FROM_RE.finditer(cleaned):
        type_only = bool(m.group(2)) or _ts_clause_is_type_only(m.group(3))
        _add(m.start(4), m.group(4), type_only)
    for m in _TS_SIDE_IMPORT_RE.finditer(cleaned):
        _add(m.start(1), m.group(1), False)
    for m in _TS_DYN_IMPORT_RE.finditer(cleaned):
        _add(m.start(1), m.group(1), False)
    found.sort(key=lambda x: x[0])
    return found


def _load_tsconfig_aliases(repo: Path, pkg_root: str) -> list[tuple[str, list[Path]]]:
    """读取 package 根目录下 tsconfig.json 的简单前缀 paths 映射，默认兜底 @/ → src/。"""
    base_dir = repo if pkg_root == "." else repo / pkg_root
    aliases: list[tuple[str, list[Path]]] = []
    ts_cfg = base_dir / "tsconfig.json"
    if ts_cfg.is_file():
        try:
            raw = _TS_TOKEN_RE.sub(lambda m: "" if m.group(0).startswith(("//", "/*")) else m.group(0),
                                   ts_cfg.read_text(encoding="utf-8", errors="replace"))
            raw = re.sub(r",\s*([}\]])", r"\1", raw)
            data = json.loads(raw)
            co = data.get("compilerOptions") if isinstance(data, dict) else None
            if isinstance(co, dict) and isinstance(co.get("paths"), dict):
                bu = base_dir / co["baseUrl"] if isinstance(co.get("baseUrl"), str) else base_dir
                for k, targets in co["paths"].items():
                    if isinstance(k, str) and k.endswith("/*") and isinstance(targets, list):
                        pref = k[:-1]
                        dirs = [bu / t[:-1] for t in targets if isinstance(t, str) and t.endswith("/*")]
                        if dirs:
                            aliases.append((pref, dirs))
        except (OSError, ValueError):
            pass
    if not any(pref == "@/" for pref, _ in aliases):
        aliases.append(("@/", [base_dir / "src"]))
    aliases.sort(key=lambda x: -len(x[0]))
    return aliases


def _resolve_ts_spec(repo: Path, repo_res: Path, src_rel: str, spec: str,
                     aliases: list[tuple[str, list[Path]]]) -> str | None:
    """将相对或别名 import 解析为仓库相对 POSIX 路径；外部 npm 包返回 None。"""
    candidates: list[Path] = []
    if spec.startswith(("./", "../")):
        candidates.append((repo / src_rel).parent / spec)
    else:
        for pref, dirs in aliases:
            if spec.startswith(pref):
                rest = spec[len(pref):]
                candidates.extend(d / rest for d in dirs)
                break
        else:
            return None

    def _probe(base: Path) -> Path | None:
        if base.is_file():
            return base
        if base.suffix in _JS_TO_TS_SWAP:
            for ext in _JS_TO_TS_SWAP[base.suffix]:
                alt = base.with_suffix(ext)
                if alt.is_file():
                    return alt
        for ext in _TS_RESOLVE_EXTS:
            alt = Path(str(base) + ext)
            if alt.is_file():
                return alt
        if base.is_dir():
            for ext in _TS_RESOLVE_EXTS:
                idx = base / f"index{ext}"
                if idx.is_file():
                    return idx
        return None

    for cand in candidates:
        hit = _probe(cand)
        if hit is not None:
            try:
                return hit.resolve().relative_to(repo_res).as_posix()
            except ValueError:
                return None
    return None


def _deep_module_slot(rel: str, pkg_root: str, roots: list[str]) -> tuple[str | None, str]:
    """判定 TS/Vue 文件在深度模块布局中的归属 → (模块根路径或 None, entry|internal|test|external)。"""
    bases: list[str] = []
    for r in roots:
        clean = r.strip("/")
        if not clean:
            continue
        bases.append(clean)
        if pkg_root != ".":
            bases.append(f"{pkg_root.strip('/')}/{clean}")
    # 最长前缀优先，避免根路径截胡子工程下的同构目录
    for base in sorted(set(bases), key=len, reverse=True):
        prefix = base + "/"
        if rel.startswith(prefix):
            parts = rel[len(prefix):].split("/")
            if len(parts) < 2:
                return None, "external"
            mod_id = f"{base}/{parts[0]}"
            if len(parts) == 2:
                return mod_id, "entry"
            if parts[1] in ("tests", "__tests__"):
                return mod_id, "test"
            return mod_id, "internal"
    return None, "external"


def _arch_gate_ts(repo: Path, rules: dict, profile: str, ts_files: list[str]) -> Gate:
    """TS / Vue 架构关卡（零外部依赖）：SRP-8 循环依赖 + DIP-4 深度模块边界。"""
    g = Gate("架构")
    enabled = [r["ts"]["arch"] for r in active(rules, profile) if (r.get("ts") or {}).get("arch")]
    if not enabled:
        g.note = "这个 profile 下没有 TS / Vue 架构规矩"
        return g
    repo_res = repo.resolve()
    deep_roots = rules.get("ts", {}).get("deep_module_roots") or []
    alias_cache: dict[str, list[tuple[str, list[Path]]]] = {}
    root_cache: dict[str, str] = {}

    def _pkg_root(rel: str) -> str:
        if rel not in root_cache:
            root_cache[rel] = build_module(repo, rel, ("package.json", "tsconfig.json")) or "."
        return root_cache[rel]

    def _aliases(rel: str) -> list[tuple[str, list[Path]]]:
        pr = _pkg_root(rel)
        if pr not in alias_cache:
            alias_cache[pr] = _load_tsconfig_aliases(repo, pr)
        return alias_cache[pr]

    # 只解析计划内的文件；节点和边都只在计划内（与 Java 侧「只看计划里的类」同一口径，存量代码不进检查范围）
    plan_set = set(ts_files)
    edge_map: dict[str, list[tuple[int, str, bool]]] = {}
    for src in ts_files:
        try:
            text = _read_raw(repo / src)
        except OSError:
            edge_map[src] = []
            continue
        aliases = _aliases(src)
        edge_map[src] = [
            (ln, tgt, type_only)
            for ln, spec, type_only in _ts_extract_imports(text, src.endswith(".vue"))
            if (tgt := _resolve_ts_spec(repo, repo_res, src, spec, aliases))
        ]

    # DIP-4：深度模块入口边界（只看计划内文件作为导入方的边，import type 同样算依赖）
    if "DIP-4" in enabled and deep_roots:
        for src in ts_files:
            src_mod, src_kind = _deep_module_slot(src, _pkg_root(src), deep_roots)
            for ln, tgt, _ in edge_map.get(src, []):
                tgt_mod, tgt_kind = _deep_module_slot(tgt, _pkg_root(tgt), deep_roots)
                if tgt_mod is None or tgt_kind == "entry":
                    continue
                if tgt_kind == "internal":
                    if src_mod != tgt_mod:
                        g.items.append(Item(
                            src, ln, "DIP-4",
                            f"深度模块边界：外部代码不得跨过入口文件直接导入 {tgt}，请改从 {tgt_mod} 根目录入口导入",
                        ))
                    elif src_kind == "test":
                        g.items.append(Item(
                            src, ln, "DIP-4",
                            f"深度模块边界：测试须经由公开入口文件，不得直接导入内部实现 {tgt}",
                        ))
                elif tgt_kind == "test" and not (src_mod == tgt_mod and src_kind == "test"):
                    g.items.append(Item(
                        src, ln, "DIP-4",
                        f"深度模块边界：不得导入其他模块的测试目录文件 {tgt}",
                    ))

    # SRP-8：计划内文件之间的运行时循环依赖（import type 在编译期被擦除，不算边；按最小旋转去重）
    if "SRP-8" in enabled:
        adj: dict[str, list[tuple[int, str]]] = {
            u: [(ln, v) for ln, v, type_only in edges if not type_only and v in plan_set and v != u]
            for u, edges in edge_map.items()
        }
        seen_cycles: set[tuple[str, ...]] = set()
        state: dict[str, int] = {}      # 0 未访 / 1 在栈 / 2 已完
        stack: list[str] = []
        edge_lines: dict[tuple[str, str], int] = {}
        for u, vs in adj.items():
            for ln, v in vs:
                edge_lines.setdefault((u, v), ln)

        def _dfs(u: str) -> None:
            state[u] = 1
            stack.append(u)
            for _, v in adj.get(u, []):
                st_v = state.get(v, 0)
                if st_v == 1:
                    cyc = stack[stack.index(v):]
                    k = min(range(len(cyc)), key=lambda i: cyc[i])
                    canon = tuple(cyc[k:] + cyc[:k])
                    if canon not in seen_cycles:
                        seen_cycles.add(canon)
                        nxt = canon[1]
                        chain = " -> ".join([*canon, canon[0]])
                        g.items.append(Item(
                            canon[0], edge_lines.get((canon[0], nxt), 0), "SRP-8",
                            f"TS / Vue 模块存在循环依赖：{chain}",
                        ))
                elif st_v == 0:
                    _dfs(v)
            stack.pop()
            state[u] = 2

        for start in sorted(ts_files):
            if state.get(start, 0) == 0:
                _dfs(start)

    g.status = FAIL if g.items else PASS
    g.note = f"TS / Vue 架构 {g.status}（计划内 {len(ts_files)} 个文件；规则 {'、'.join(enabled)}）"
    return g


def _java_array(values: list) -> str:
    return "{" + ", ".join(json.dumps(v, ensure_ascii=False) for v in values) + "}"


def _arch_gate_java(repo: Path, rules: dict, profile: str, java: list[str],
                    classes: str | None = None) -> Gate:
    """ArchUnit 跑在编译产物上：只查计划里的类，存量代码不进检查范围，所以用不着「冻结存量违规」。"""
    g = Gate("架构")
    notes = []
    # 测试源编译到 target/test-classes（架构关卡只导 target/classes）；package-info / module-info 没有普通类
    skip = [f for f in java if re.search(r"(?:^|/)src/test/", f) or Path(f).stem in ("package-info", "module-info")]
    if skip:
        notes.append(f"{len(skip)} 个文件不进架构范围（测试源 / package-info / module-info）："
                     f"{'、'.join(Path(f).name for f in skip[:5])}")
        java = [f for f in java if f not in skip]
    if not java:
        g.note = "计划内没有 Java 文件，不涉及（都在架构范围之外）"
        return g
    enabled = [r["java"]["archunit"] for r in active(rules, profile) if (r.get("java") or {}).get("archunit")]
    if not enabled:
        g.note = "这个 profile 下没有 ArchUnit 规矩"
        return g
    arch, java_bin = find_archunit(rules), shutil.which("java")
    if not arch or not java_bin:
        g.status = SKIPPED
        g.note = "没找到 archunit / slf4j-api jar 或 java（sk.py tools --install；宿主 ~/.m2 里有同版本就直接用）"
        return g
    dirs, missing, packages, fq, dup = [], [], set(), {}, []
    for f in java:
        mod = build_module(repo, f, ("pom.xml", "build.gradle", "build.gradle.kts")) or "."
        out = next((d for d in (repo / mod / "target/classes", repo / mod / "build/classes/java/main") if d.is_dir()), None)
        (dirs if out else missing).append(str(out or mod))
        try:
            m = _PACKAGE_RE.search((repo / f).read_text(encoding="utf-8", errors="replace"))
        except OSError:               # 源码不在了（只剩编译产物）：没有包名就不参与切片
            m = None
        if m:
            packages.add(m.group(1))
        # 计划文件 ↔ 类：按「包名.类名」对，不同包里的同名类（各模块各有一份 XxxDTO）才混不到一起
        key = f"{m.group(1)}.{Path(f).stem}" if m else Path(f).stem
        dup.append((key, fq[key], f)) if key in fq else fq.setdefault(key, f)
    if classes:
        # --classes 的相对路径按仓库根解析（sk.py 的 cwd 不一定是仓库）
        dirs = [str((repo / os.path.expanduser(c)).resolve()) if not os.path.isabs(os.path.expanduser(c))
                else os.path.expanduser(c) for c in classes.split(",") if c]
    elif missing:
        g.status = ERROR
        g.note = f"这些模块还没有编译产物（{'、'.join(sorted(set(missing)))}）：架构关卡跑在字节码上，先过编译关卡；输出目录不常规用 `check --classes` 指定"
        return g
    if dup:
        # 两个计划文件声明同一个类：ArchUnit 只能导入其中一个，查到谁算谁，得先把计划改掉
        g.status = FAIL
        g.note = "计划里有两个文件声明同一个类，架构关卡分不开它们：" + "；".join(
            f"{k}（{a}、{b}）" for k, a, b in dup)
        return g
    # SRP-8 在计划内的类之间找环（只管跨包的）：源码都在同一个包里就没有环可言
    if "SRP-8" in enabled and len(packages) == 1:
        enabled = [e for e in enabled if e != "SRP-8"]
        notes.append("SRP-8 不涉及（计划内的类都在同一个包）")
    gen = work_dir(repo) / "gen"
    src = _render(ARCH_TEMPLATE.read_text(encoding="utf-8"), {
        "controller_annotations": _java_array(rules["java"]["controller_annotations"]),
        "service_annotations": _java_array(rules["java"]["service_annotations"]),
        "persistence_packages": _java_array(rules["java"]["persistence_packages"]),
        "persistence_annotations": _java_array(rules["java"]["persistence_annotations"]),
        "impl_suffix": json.dumps(rules["java"]["impl_suffix"]),
    })
    gate_java = gen / "ArchGate.java"
    _atomic_write_text(gate_java, src)
    code, out = _run([java_bin, "-cp", os.pathsep.join(map(str, arch)), str(gate_java), ",".join(sorted(set(dirs))),
                      ",".join(sorted(fq)), ",".join(enabled)], repo, 600, gen / "arch.log")
    lines = out.splitlines()
    # ArchGate 自己喊的错（空导入等）是干净的一行 ERROR\t原因：先认它，别截进尾巴里混着 SLF4J 噪声
    gate_error = next((l for l in lines if l.startswith("ERROR\t")), None)
    if gate_error:
        g.status = ERROR
        g.note = "ArchGate：" + gate_error.split("\t", 1)[1]
        return g
    if not any(l.startswith("SUMMARY\t") for l in lines):
        g.status = ERROR
        g.note = "ArchGate 没给出结果：" + _tail(out)
        return g
    scope, missed = "", []
    for line in lines:
        parts = line.split("\t")
        if parts[0] == "ERROR":
            g.status = ERROR
            g.note = f"ArchGate：{parts[1] if len(parts) > 1 else '出错了'}"
            return g
        if parts[0] == "MISS":                      # 没进范围的计划类（ArchGate 先于 SCOPE 打印）
            missed.append(parts[1] if len(parts) > 1 else "")
        if parts[0] == "SCOPE":
            scope = f"导入 {parts[1]} 个类，计划内 {parts[2]} 个"
            # 对账（只拦「少了」）：计划里的类有一个没进范围（顶层类型名与文件名不符、--classes 指向陈旧目录），
            # 检查范围就静默缩小了——宁可喊出来。「计划内 N 个」数的是不同的顶层类：嵌套类、匿名类跟着外层算一个，
            # 不然一个计划类的嵌套类能顶替一个真缺的计划类
            if int(parts[2]) < len(fq):
                g.status = ERROR
                g.note = (f"计划内 {len(fq)} 个类只进去了 {parts[2]} 个（{scope}）"
                          + (f"，没进范围：{'、'.join(missed[:10])}" if missed else "")
                          + "：类名对不上编译产物，检查计划文件的顶层类型名或 --classes 指的目录")
                return g
        elif parts[0] == "VIOL":
            # 说明可能是多行的（ArchGate 把换行换成了空格、留着缩进）：压成一行
            detail = " ".join(parts[2].split())
            # 自己写的规则在说明末尾带「 @ 包名.类名」：直接对回计划文件。
            # 库规则（环、标准输出）没有这个标记，只能按 (Xxx.java:行) 的文件名对；同名类不止一个时说清楚归属不确定
            origin = re.search(r" @ ([\w.$]+)$", detail)
            if origin and origin.group(1) in fq:
                rel, detail = fq[origin.group(1)], detail[:origin.start()]
            else:
                loc = _ARCH_LOC_RE.search(detail)
                same = sorted(f for f in java if loc and Path(f).stem == Path(loc.group(1)).stem)
                rel = same[0] if len(same) == 1 else (same[0] + "（有同名类，归属不确定）" if same else "")
            g.items.append(Item(rel, int(loc.group(2)) if (loc := _ARCH_LOC_RE.search(detail)) else 0, parts[1], detail))
        elif parts[0] == "NOTE":
            notes.append(f"{parts[1]}：{parts[2] if len(parts) > 2 else '没有这条规则'}")
    g.status = FAIL if g.items else PASS
    g.note = f"ArchUnit {g.status}（{scope or '没有类'}；规则 {'、'.join(enabled)}" + ("；" + "；".join(notes) if notes else "") + "）"
    return g


def arch_gate(repo: Path, rules: dict, profile: str, files: list, classes: str | None = None) -> Gate:
    """架构关卡：Java 走 ArchUnit（编译产物），TS / Vue 走零依赖静态导入图（SRP-8 / DIP-4）。"""
    paths = [f["path"] if isinstance(f, dict) else f for f in files]
    java = [p for p in paths if p.endswith(tuple(rules["exts"]["java"]))]
    ts_files = [p for p in paths if p.endswith(tuple(rules["exts"]["ts"]))]
    if not java and not ts_files:
        return Gate("架构", PASS, "计划内没有 Java / TS 文件，不涉及")
    sub: list[Gate] = []
    if java:
        sub.append(_arch_gate_java(repo, rules, profile, java, classes))
    if ts_files:
        sub.append(_arch_gate_ts(repo, rules, profile, ts_files))
    if len(sub) == 1:
        return sub[0]
    g = Gate("架构")
    for s in sub:
        _worse(g, s.status)
        g.items.extend(s.items)
    g.note = " ｜ ".join(s.note for s in sub if s.note)
    return g


# ==================== 子命令：check / rules ====================


def _fmt(i: Item) -> str:
    return f"{i.file}:{i.line} [{i.rule}] {i.msg}" if i.file else f"[{i.rule}] {i.msg}"


def print_gate(g: Gate) -> None:
    print(f"{g.name:<6}{g.status:<8}{g.note}")
    hard = [i for i in g.items if not i.warn]
    soft = [i for i in g.items if i.warn]
    for i in hard[:ITEM_CAP]:
        print("  " + _fmt(i))
    if len(hard) > ITEM_CAP:
        print(f"  … 另 {len(hard) - ITEM_CAP} 条")
    if soft:
        print(f"  提醒（不计失败）：{len(soft)} 条")
        for i in soft[:20]:
            print("  " + _fmt(i))


def _added_lines(repo: Path, path: str) -> set | None:
    r"""这次为这个文件新增的行号。
    git diff（相对 HEAD，已暂存的也算）里有 @@ → 新增行（只有删除的改动是空集）；没有 @@（没有输出：
    untracked、改动已提交、无 HEAD；或跑不了 git；或 git 把文件判成了二进制——里面有 NUL）→ None，
    调用方按整文件处理（保守口径，已记录在文档）。"""
    try:
        out = subprocess.run(["git", "diff", "-U0", "HEAD", "--", path], cwd=repo, capture_output=True,
                             text=True, errors="replace", timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    added, hunks = set(), re.findall(r"(?m)^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", out)
    for first, count in hunks:
        added.update(range(int(first), int(first) + int(count or 1)))
    return added if hunks else None


def collect_todos(repo: Path, files: list) -> list:
    """骨架里所有 // TODO 行 → [(文件, 行, 文本)]：交给详细逻辑实现那一步的工作清单。
    新建文件全数；改的既有文件只数这次新增的行——它里面历史遗留的 TODO 不算这次的活。"""
    todos = []
    for f in files:
        try:
            lines = _read_raw(repo / f["path"]).split("\n")     # 原样读 + 只数 \n：行号口径同 _added_lines
        except OSError:
            continue
        # 新建文件全数；改的既有文件只数这次新增的行（git 给不出 diff——untracked、已提交、非 git 仓库——就整文件数）
        added = _added_lines(repo, f["path"]) if f["action"] == "modify" else None
        for n, line in enumerate(lines, 1):
            if (added is None or n in added) and (m := _TODO_RE.search(line)):
                todos.append((f["path"], n, m.group(1).strip()))
    return todos


def _deleted_lines(repo: Path, path: str) -> int | None:
    """既有文件这次删了多少行（相对 HEAD，已经 git add 的改动也算）；HEAD 还不存在时退回只比工作区。"""
    for refs in (("HEAD",), ()):
        try:
            out = subprocess.run(["git", "diff", "--numstat", *refs, "--", path], cwd=repo, capture_output=True,
                                 text=True, errors="replace", timeout=30).stdout.split()
        except (OSError, subprocess.SubprocessError):
            return None
        if out:
            return None if out[1] == "-" else int(out[1])
    return None


def _print_summary(repo: Path, st: dict, todos: list) -> None:
    created = [f for f in st["files"] if f["action"] == "create"]
    modified = [f for f in st["files"] if f["action"] == "modify"]
    print("交付摘要")
    print(f"  新增 {len(created)} 个文件，修改 {len(modified)} 个既有文件")
    print(f"  模板套用 {sum(1 for f in created if f['template'])} 个；手写 {sum(1 for f in created if not f['template'])} 个"
          + (f"（角色：{'、'.join(sorted({f['role'] for f in created if not f['template']}))}；"
             f"值得补 NOTES.md 或加角色后重跑 kw.py template）" if any(not f["template"] for f in created) else ""))
    for f in modified:
        gone = _deleted_lines(repo, f["path"])
        print(f"  修改：{f['path']}（{f['reason']}）" + (f"，删了 {gone} 行——只该做登记式修改" if gone else ""))
    print(f"  TODO {len(todos)} 条 → {work_dir(repo) / 'todos.md'}")


def _blocked_hint(g: Gate, repo: Path) -> str:
    key = next(k for k, v in GATE_NAMES.items() if v == g.name)
    if g.status == FAIL:
        return "按上面的清单修骨架后重跑 `sk.py check`"
    if g.status == SKIPPED:
        # 编译关卡的 SKIPPED 不都是缺工具（include 外、测试源、缺 vue-tsc 都不是）：指回上面关卡说明里写的原因，
        # 重新初始化会作废已批准的计划，别在提示里引导人去跑
        how = ("按上面编译关卡说明里写的原因处理（缺工具的装工具，文件问题的挪文件或改计划）"
               if key == "compile" else "补齐用 `sk.py tools --install`")
        return (f"{g.name}关卡没法查：{how}；补不了、用户同意跳过时"
                f"`sk.py check --waive {key} --because \"<原话摘要>\"`")
    return f"{g.name}关卡是环境问题：看 {work_dir(repo) / 'gen'} 里的日志，修好环境后重跑 `sk.py check`"


def _drop_dead_waivers(st: dict, gates: list) -> None:
    """放行只给真用上的关卡记账：给了 --waive 但这一关没成 WAIVED 的（自己 PASS 了、FAIL 放行不了、带着硬发现的 ERROR），
    不留在台账里当死账。没轮到的关卡不在 gates 里，它的放行照留——下次还要用。"""
    ran = {next(k for k, v in GATE_NAMES.items() if v == g.name): g for g in gates}
    for name in list(st.get("waived", {})):
        if name in ran and ran[name].status != WAIVED:
            del st["waived"][name]


def cmd_check(args, repo: Path) -> tuple:
    st = load_state(repo)
    if st["phase"] not in ("approved", "done"):
        return EXIT_FLOW, "计划还没批准：先把计划表给用户看，批准后 `sk.py plan --approve --because \"<原话摘要>\"`"
    if args.waive:
        if not args.because:
            raise SkError("--waive 必须带 --because（用户同意放行的原话摘要）")
        bad = [w for w in args.waive.split(",") if w not in GATES]
        if bad:
            raise SkError(f"--waive 只认 {', '.join(GATES)}，不认 {', '.join(bad)}")
        for w in filter(None, args.waive.split(",")):
            st.setdefault("waived", {})[w] = {"because": args.because, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if args.classes is not None:                   # 传空串就清除，回到各模块的 target/classes
        st["classes"] = args.classes or None
    if args.compile_cmd is not None:                # 传空串就清除，回到按栈自动认。与 --classes 同一类：环境配置，不改计划
        st["compile_cmd"] = args.compile_cmd or None
    save_state(repo, st)                           # 放行、--classes、--compile-cmd 先落盘：下面因为轮次超限提前返回，也不能把刚传的弄丢
    rounds = st.get("check_rounds", 0)
    if rounds >= MAX_ROUNDS and not args.reset_rounds:
        return EXIT_FLOW, f"已经修了 {MAX_ROUNDS} 轮还没过：请人看一下卡在哪；确认可以继续后 `sk.py check --reset-rounds`"
    st["check_rounds"] = 1 if args.reset_rounds else rounds + 1      # 清零后这一次就是第 1 轮
    rules = load_rules(st.get("rules_file"))
    files = [f["path"] for f in st["files"]]
    try:
        same = hashlib.sha256(Path(st["design"]["path"]).read_bytes()).hexdigest() == st["design"]["sha256"]
    except OSError:                                 # 文档被挪走或删了：关卡不依赖它，提醒一句照常跑
        same = False
    if not same:
        print("提醒：设计文档在 init 之后改过或不在了——骨架可能已经跟不上设计，必要时 `init --reset` 重来")
    waived, cleared, gates = st.setdefault("waived", {}), [], []
    try:
        for name in GATES:
            g = {"shape": lambda: shape_gate(repo, st["files"]),
                 "rules": lambda: rules_gate(repo, rules, "skeleton", st["files"]),
                 "compile": lambda: compile_gate(repo, rules, st["files"], st.get("compile_cmd"), args.timeout),
                 "arch": lambda: arch_gate(repo, rules, "skeleton", files, st.get("classes"))}[name]()
            if g.status in (SKIPPED, ERROR) and name in waived and not any(not i.warn for i in g.items):
                # 放行只管「没法查」的（没工具、环境不行）；FAIL、或者带着硬发现的关卡，都是真查出了问题，放行不了
                g.note = f"{g.status}，已放行（{waived[name]['because']}）：{g.note}"
                g.status = WAIVED
            elif g.status == PASS and name in waived:
                del waived[name]                   # 关卡自己过了，之前的放行记录随之作废
                cleared.append(name)
            gates.append(g)
            if g.status in (FAIL, ERROR):
                break
    except BaseException:
        # 中途抛异常（gen/ 下的文件写不了、Ctrl-C）：跑过的关卡里没用上的放行不能留在台账里当死账，这一轮也不算修过的轮次。
        # 台账写得回去就写回（写不回去也无济于事，别拿它盖住原来的异常）；没轮到的关卡，放行照留
        st["check_rounds"] = rounds                  # 崩掉的这一轮不算修过的轮次
        _drop_dead_waivers(st, gates)
        try:
            save_state(repo, st)
        except OSError:
            pass
        raise
    _drop_dead_waivers(st, gates)
    save_state(repo, st)                           # 轮次与放行记录的增减都要落盘
    for g in gates:
        print_gate(g)
    for name in GATES[len(gates):]:
        print(f"{GATE_NAMES[name]:<6}未跑    前面的关卡没过")
    if cleared:
        print("放行记录已作废（关卡自己过了）：" + "、".join(GATE_NAMES[n] for n in cleared))
    save_state(repo, st)
    blocked = [g for g in gates if g.status not in (PASS, WAIVED)]     # 放行的不算卡住
    if blocked:
        return EXIT_FLOW, _blocked_hint(blocked[0], repo) + f"（第 {st['check_rounds']}/{MAX_ROUNDS} 轮）"
    todos = collect_todos(repo, st["files"])
    try:
        _atomic_write_text(work_dir(repo) / "todos.md",                  # 先写清单：写不出来（磁盘满、没权限）就不算交付
                           "# 待实现清单（详细逻辑实现的输入）\n\n"
                           f"设计文档：{st['design']['path']}\n\n"
                           + "\n".join(f"- `{p}:{n}` {t}" for p, n, t in todos) + "\n")
    except OSError:
        st["check_rounds"] -= 1                  # 这一轮不算，省得重试时白白烧到轮次上限
        save_state(repo, st)
        raise
    st["phase"] = "done"
    save_state(repo, st)
    _print_summary(repo, st, todos)
    return EXIT_OK, _NEXT["done"]


def _gate_to_dict(key: str, g: Gate) -> dict:
    return {
        "key": key,
        "name": g.name,
        "status": g.status,
        "note": g.note,
        "items": [{"file": i.file, "line": i.line, "rule": i.rule, "warn": i.warn, "msg": i.msg} for i in g.items],
    }


def cmd_rules(args, repo: Path) -> tuple:
    """单独跑规矩 / 编译 / 架构关卡（给详细逻辑实现与 CI 复用）：不依赖台账，只看送检的文件。"""
    override, where = args.rules, "--rules"
    st_cmd, st_classes = None, None
    if state_path(repo).is_file():
        try:          # init 登记过的项目覆盖与环境参数沿用，不然实现期复查会悄悄退回默认阈值
            st = load_state(repo)
            if not override:
                override, where = st.get("rules_file"), "台账里登记的"
            st_cmd, st_classes = st.get("compile_cmd"), st.get("classes")
        except SkError:
            pass                                     # 台账坏了不该挡住单独复查
    rules = load_rules(override)
    as_json = bool(getattr(args, "json", False))
    if override and not as_json:
        print(f"项目规矩覆盖（{where}）：{override}")
    files = []
    for f in args.files:
        rel = _rel_inside(repo, f)
        if not (repo / rel).is_file():
            raise SkError(f"文件不存在：{f}")
        files.append(rel)
    files = list(dict.fromkeys(files))            # 重复路径会让 ESLint 的结果数对不上送检数
    modify_set = set()
    for mf in (getattr(args, "modify_files", None) or []):
        modify_set.add(_rel_inside(repo, mf))
    file_entries = [{"path": f, "action": "modify" if f in modify_set else "create"} for f in files]

    ran: list[tuple[str, Gate]] = []
    overall = Gate("总计")
    if not getattr(args, "skip_rules", False):
        g = rules_gate(repo, rules, args.profile, file_entries)
        ran.append(("rules", g))
        _worse(overall, g.status)
    if getattr(args, "compile", False) and overall.status not in (FAIL, ERROR):
        ccmd = getattr(args, "compile_cmd", None)
        effective_cmd = st_cmd if ccmd is None else (ccmd or None)
        c = compile_gate(repo, rules, file_entries, effective_cmd, getattr(args, "timeout", DEFAULT_TIMEOUT))
        ran.append(("compile", c))
        _worse(overall, c.status)
    want_arch = bool(args.classes) or bool(getattr(args, "arch", False))
    if want_arch and overall.status not in (FAIL, ERROR):
        cls = args.classes if args.classes is not None else st_classes
        a = arch_gate(repo, rules, args.profile, files, cls)
        ran.append(("arch", a))
        _worse(overall, a.status)

    if not as_json:
        for _, g in ran:
            print_gate(g)

    if overall.status == PASS:
        nxt = (f"规矩全过（profile={args.profile}）" if want_arch else
               f"规矩全过（profile={args.profile}）；架构关卡没跑——ArchUnit 查的是编译产物，要跑得带 --classes <target/classes> 或 --arch")
        code = EXIT_OK
    else:
        nxt = {
            FAIL: "按上面的清单修文件后重跑 `sk.py rules`",
            SKIPPED: "有工具没就绪：补齐用 `sk.py tools --install`",
            ERROR: f"环境或配置问题：看 {work_dir(repo) / 'gen'} 里的日志",
        }[overall.status]
        code = EXIT_FLOW

    if as_json:
        payload = {
            "exit": code,
            "status": overall.status,
            "profile": args.profile,
            "rules_file": override,
            "out_dir": str(work_dir(repo)),
            "gates": [_gate_to_dict(k, g) for k, g in ran],
            "next_step": nxt,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code, nxt


# ==================== 参数解析与出口 ====================


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sk.py",
        description="code-skeleton-generator 台账 / 关卡 CLI（退出码：0 完成/1 流转信号/2 异常）")
    p.add_argument("--repo", default=".", help="目标库根目录（默认 CWD；子命令前后均可传）")
    p.add_argument("-o", "--output-dir", default=None,
                   help="执行产物目录（默认 <当前工作空间>/docs/agentspace/code-skeleton-generator；子命令前后均可传）")
    p.add_argument("--log", default=None, help="日志文件（默认 <out_dir>/sk.log）")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, help_: str, func) -> argparse.ArgumentParser:
        s = sub.add_parser(name, help=help_)
        s.add_argument("--repo", default=argparse.SUPPRESS, help="目标库根目录")
        s.add_argument("-o", "--output-dir", default=argparse.SUPPRESS, help="执行产物目录")
        s.add_argument("--log", default=argparse.SUPPRESS, help="日志文件")
        s.set_defaults(func=func)
        return s

    s = add("tools", "工具自检；--install 自举（jar 走 mvn，ESLint 工具链走 npm）", cmd_tools)
    s.add_argument("--install", action="store_true", help="把缺的工具装到 ~/.cache/code-skeleton-generator/")
    add("status", "台账状态（中断恢复入口）", cmd_status)

    s = add("init", "登记设计文档（必填、须已确认），认栈、模板目录与工具", cmd_init)
    s.add_argument("--design", required=True, help="详细设计文档路径（.md）")
    s.add_argument("--compile-cmd", default=None, help="自定义编译命令（shell，cwd=仓库根）；不给就按栈自动认")
    s.add_argument("--rules", default=None, help="项目规矩覆盖文件（JSON：改阈值 / 开关规矩 / 分层包名）")
    s.add_argument("--accept-draft", action="store_true", help="用户明确同意拿 Draft 设计文档搭骨架")
    s.add_argument("--because", default=None, help="--accept-draft 的原话摘要")
    s.add_argument("--reset", action="store_true", help="已有台账时重来（原计划与批准作废）")

    s = add("plan", "登记并校验文件计划；--approve 记录用户批准", cmd_plan)
    s.add_argument("--batch", default=None, help="计划批次文件 plan.json")
    s.add_argument("--approve", action="store_true", help="记录用户对计划的批准")
    s.add_argument("--because", default=None, help="--approve 的原话摘要（必填）")

    s = add("check", "四道关卡：形态 → 规矩 → 编译 → 架构；全 PASS 置 done 并出交付摘要", cmd_check)
    s.add_argument("--waive", default=None, help="放行的关卡，逗号分隔（shape,rules,compile,arch）")
    s.add_argument("--because", default=None, help="--waive 的原话摘要（必填）")
    s.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"编译超时秒数（默认 {DEFAULT_TIMEOUT}）")
    s.add_argument("--classes", default=None,
                   help="ArchUnit 用的编译产物目录，逗号分隔（默认各模块 target/classes）；传空串 --classes \"\" 清除")
    s.add_argument("--compile-cmd", default=None,
                   help="自定义编译命令（shell，cwd=仓库根），记进台账、之后的 check 沿用；传空串 --compile-cmd \"\" 清除")
    s.add_argument("--reset-rounds", action="store_true", help=f"修复轮次清零（上限 {MAX_ROUNDS} 轮）")

    s = add("rules", "单独跑规矩（与编译/架构）关卡：给详细逻辑实现和 CI 复用，不依赖台账", cmd_rules)
    s.add_argument("--files", nargs="+", required=True, help="送检文件（相对仓库根）")
    s.add_argument("--modify-files", nargs="*", default=None, help="其中属于修改既有文件的路径（规矩关卡仅查新增行）")
    s.add_argument("--profile", choices=("skeleton", "impl"), default="impl", help="skeleton=骨架期（含 SKEL），impl=实现期（默认）")
    s.add_argument("--rules", default=None, help="项目规矩覆盖文件（JSON）")
    s.add_argument("--classes", default=None, help="ArchUnit 用的编译产物目录，逗号分隔；不给且未传 --arch 就不跑架构关卡")
    s.add_argument("--arch", action="store_true", help="跑架构关卡（未传 --classes 时自动探测各模块 target/classes）")
    s.add_argument("--compile", action="store_true", help="一并运行编译关卡")
    s.add_argument("--compile-cmd", default=None, help="配合 --compile 使用的自定义编译命令")
    s.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"编译超时秒数（默认 {DEFAULT_TIMEOUT}）")
    s.add_argument("--skip-rules", action="store_true", help="跳过 Checkstyle/ESLint（仅跑 --compile 或 --arch 时使用）")
    s.add_argument("--json", action="store_true", help="stdout 仅输出结构化 JSON（供 code-implementer / CI 消费）")
    return p


def main(argv: list | None = None) -> int:
    global _ACTIVE_OUT_DIR
    argv = list(sys.argv[1:] if argv is None else argv)
    # argparse 错误发生在日志重定向前：usage 走 stderr、stdout 为空、exit 2（协议记录在案的例外）
    args = build_parser().parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    repo = Path(getattr(args, "repo", ".")).resolve()
    prev_out_dir = _ACTIVE_OUT_DIR
    _ACTIVE_OUT_DIR = resolve_output_dir(getattr(args, "output_dir", None))
    try:
        log = Path(getattr(args, "log", None) or work_dir(repo) / "sk.log")
        # 只读探测（没有台账的 status / tools / plan / check / rules）不建产物目录树：--repo 拼错也不该在别人目录里留东西
        probe_only = args.cmd in ("status", "tools", "plan", "check", "rules") and getattr(args, "log", None) is None \
            and not state_path(repo).is_file()
        try:
            setup_logging(SKILL_NAME, log, create_dirs=not probe_only)
        except OSError as e:
            if as_json:
                print(json.dumps({"exit": EXIT_ERR, "error": f"日志初始化失败：{e}", "next_step": "检查 --log 路径与权限后重试"}, ensure_ascii=False))
            else:
                print(f"错误: 日志初始化失败：{e}")
                next_step("检查 --log 路径与权限后重试")
            return EXIT_ERR
        code, nxt = EXIT_ERR, "按 SKILL.md 工作流修正后重试"
        try:
            LOG.info("[cmd] sk.py %s repo=%s out_dir=%s", " ".join(argv), repo, work_dir(repo))
            with ledger_lock(repo) if args.cmd in ("init", "plan", "check") else contextlib.nullcontext():
                code, nxt = args.func(args, repo)
        except SkError as e:
            if as_json:
                print(json.dumps({"exit": EXIT_ERR, "error": e.msg, "next_step": e.next_}, ensure_ascii=False))
            else:
                print(f"错误: {e.msg}")
            nxt = e.next_
            code = EXIT_ERR
        except OSError as e:
            if as_json:
                print(json.dumps({"exit": EXIT_ERR, "error": f"IO 异常：{e}", "next_step": "检查路径、权限、磁盘后重试"}, ensure_ascii=False))
            else:
                print(f"错误: IO 异常：{e}")
            nxt = "检查路径、权限、磁盘后重试"
            code = EXIT_ERR
        except KeyboardInterrupt:
            if not as_json:
                print("\n已取消")
            nxt = "需要时用 `sk.py status` 接着上次的状态继续"
            code = EXIT_ERR
        except Exception as e:  # noqa: BLE001 —— 脚本自己的 bug：栈进日志，stdout 仍以 next_step 收尾，不裸崩
            LOG.exception("未预期的异常")
            if as_json:
                print(json.dumps({"exit": EXIT_ERR, "error": f"未预期的异常：{e.__class__.__name__}: {e}",
                                  "next_step": "查看 sk.log 末尾调用栈并修复脚本"}, ensure_ascii=False))
            else:
                print(f"错误: 发生未预期的异常：{e.__class__.__name__}: {e}")
            nxt = "这是技能脚本自己的问题：看 sk.log 末尾的调用栈，修脚本后重试"
            code = EXIT_ERR
        if not as_json:
            next_step(nxt)
        return code
    finally:
        _ACTIVE_OUT_DIR = prev_out_dir


if __name__ == "__main__":
    sys.exit(main())
