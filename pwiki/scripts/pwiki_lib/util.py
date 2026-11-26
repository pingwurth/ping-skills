"""共享小工具(git/哈希/文件名/退出)。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

from . import config


def posix(path: str) -> str:
    """路径统一 posix 形态(规划产物落库/比较的唯一口径)。

    曾在 ~22 个调用点各写一份 `.replace(os.sep, "/")` —— 规则要变时
    (如折叠 './'、重复斜杠)只会修到其中几处, 其余静默保持旧行为。"""
    return str(path).replace(os.sep, "/")


def dirname(p: str) -> str:
    """posix 路径的父目录(顶层返回 ''); themes 与 modules 共用一份
    (两套实现曾对同一目录算出不同的分组键, 把一个模块的证据拆成两堆)。"""
    p = str(p)
    d = p.rsplit("/", 1)[0] if "/" in p else ""
    return "" if d == "." else d


_REALPATH_CACHE: dict = {}
# 目录级 realpath memo(join_confined 用; 进程内 FS 不变, 与 _REALPATH_CACHE
# 同一安全性假设)。无上限增长是有意为之: 键是被分析仓库的目录集, 有界
_DIR_REALPATH_CACHE: dict = {}


def _realpath_dir(path: str) -> str:
    hit = _DIR_REALPATH_CACHE.get(path)
    if hit is None:
        hit = os.path.realpath(path)
        _DIR_REALPATH_CACHE[path] = hit
    return hit
"""repo → realpath 根的进程级缓存(join_confined 是最热助手, 一次运行
曾对同一 repo 做 5 万+ 次两段 realpath 链; 仓库根在进程内视为常量)。"""


def join_confined(repo: str, rel: str):
    """把被引/来源相对路径并入 repo, 越界返回 None(c049)。

    绝对路径(POSIX `/` 或 Windows 盘符)丢弃 repo; `../` 链与符号链接
    逃逸都在 commonpath 校验下拦截。返回的是绝对规范路径或 None ——
    调用方把 None 当"非法路径"处理, 且**不得**再区分仓外文件的存在性
    (那会变成宿主文件存在性/行数 oracle)。

    解析走目录链 memo(跟踪集遍历里同一目录成百上千次, 全路径 realpath
    曾是每文件一遍 ~10k 次全组件重走); 末段单独保留 —— 直接跳过末段
    解析的变体会漏掉"末段是指向仓外的符号链接文件"(实测从拦截退化为
    漏放), 故末段 islink 才付一次 realpath。"""
    p = str(rel or "").replace("\\", "/").strip()
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return None
    root = _REALPATH_CACHE.get(repo)
    if root is None:
        root = os.path.realpath(os.path.abspath(repo))
        _REALPATH_CACHE[repo] = root
    joined = os.path.join(root, p)
    if os.pardir in p.split("/"):
        # 含 `..` 段只能整体真实解析(先解符号链接再回退一级): 下面的字面
        # 折叠会把 `a/../x` 算成 <root>/x, 而 a 若是指向仓外的符号链接,
        # OS 实际解析在仓外 —— 门禁校验的是仓内那个文件, 发布出去的链接
        # 却跟出仓库。跟踪集/引用几乎不含 `..`, 慢路径不影响热路径
        full = os.path.realpath(joined)
    else:
        lex = os.path.normpath(joined)
        # normpath 只消 `..` 字面量; 已存在的符号链接段由 realpath 收口
        full = os.path.join(_realpath_dir(os.path.dirname(lex)),
                            os.path.basename(lex))
        if os.path.islink(full):
            full = os.path.realpath(full)
    try:
        if os.path.commonpath([root, full]) != root:
            return None
    except ValueError:  # 不同盘符等
        return None
    return full


def git(repo: str, *args: str) -> str:
    """git 只读查询; 失败返回 ''(分支显示为 '-')。

    显式 UTF-8 + replace: text=True 的本地 locale 解码在 LC_ALL=C 下对
    非_ascii 分支名/路径直接 UnicodeDecodeError 裸崩(crp/jaut/slr 三处
    git 包装早都修过, 这里是第 4 份拷贝, 别再漂移)。"""
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True,
                           timeout=30, encoding="utf-8", errors="replace")
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def die(msg: str, code: int = config.EXIT_ENV) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def info(msg: str) -> None:
    print(msg, file=sys.stderr)


# CJK 字符类(BM25 分词/qoder-plan 字节帽 lint/锚点生成共用 ——
# r4 #58: 三处各写一份 [一-鿿], 扩展字符块时只改这里)
CJK_RE = re.compile(r"[一-鿿]")


def read_submission(path_arg: str) -> str:
    """submit/write 共用的读稿入口(r4 #60: ~14 行块在两处逐字复制,
    c048/c086 的修复曾要打两遍)。

    stdin '-' 原样读; 文件缺失 = 前置不满足(3); 坏 UTF-8 = 门禁错(2)
    且带可诊断路径。strip+归一换行由调用方处理。"""
    if path_arg == "-":
        # c007: stdin 与文件分支同口径 —— 管道送 GBK/Latin-1 时裸
        # UnicodeDecodeError 曾穿透(非契约退出码、无孤儿保存)
        try:
            return sys.stdin.read()
        except UnicodeDecodeError as e:
            die(f"stdin 稿件不是合法 UTF-8({e}) — writer 侧统一 UTF-8 输出",
                config.EXIT_GATE)
    path = os.path.abspath(path_arg)
    if not os.path.isfile(path):
        die(f"页面文件不存在: {path}", config.EXIT_PRECOND)
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except UnicodeDecodeError as e:
        die(f"页面文件不是合法 UTF-8({path}: {e}) — writer 侧统一 UTF-8 输出",
            config.EXIT_GATE)
    except OSError as e:
        # r9 #14: chmod 000/EIO 的 PermissionError 曾裸 traceback 穿透
        # cmd_submit/cmd_write(r8 #3 在 read_published_utf8 修过同族)
        die(f"页面文件读取失败({path}: {e})", config.EXIT_GATE)


def json_list(raw):
    """JSON 列表列的容错解码('null'/None/坏行 → [])—— 单一实现,
    engine._json_list 与 publish/snapshot 的消费点共用(同一坏行 gate 侧
    被吞成 [], finish/update 却裸 JSONDecodeError)。"""
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def as_int(v, default: int = 0) -> int:
    """容错整数: 人工编辑面的 ordinal 等键可能是 None/yaml 空值/字符串
    —— 统一回落 default。`ordinal:` 空值曾以 None 穿过 validate(键存在,
    .get 默认值不生效), 在 begin/update/finish/qoder-plan 四处 int(None)
    裸崩; validate 报错是门, 这里是兜底。"""
    if isinstance(v, bool):
        return default
    if isinstance(v, int):
        return v
    try:
        if isinstance(v, float):
            # nan/inf/1e999(yamlite 会解成 float)在 int() 处抛
            # ValueError/OverflowError —— 挪进同一容错: 容错整数不挑
            # 最坏输入崩(曾炸穿 qoder-plan/plan --review/merge_manual
            # 三条链, 最重一条把 `ordinal: nan` 写回盘后 render 崩,
            # 计划文件已损坏)
            return int(v)
        return int(str(v).strip())
    except (TypeError, ValueError, OverflowError):
        return default


def read_published_utf8(full: str, what: str = "发布文件") -> str:
    """发布树的 UTF-8 读取(r7 #62: file_to_db 与 validate --content 的
    读取器曾是两份逐字拷贝, 各自标注 c048 同族 —— 解码策略/诊断改动
    改一边漏一边)。坏字节给可诊断的门禁错(die EXIT_GATE)。"""
    try:
        with open(full, encoding="utf-8") as fh:
            return fh.read()
    except UnicodeDecodeError as e:
        die(f"{what}不是合法 UTF-8({full}: {e})", config.EXIT_GATE)
    except OSError as e:
        # r8 #3: 曾吞 OSError 返回 "" —— 调用方 isfile 预检之后, EACCES/
        # EIO/TOCTOU 删失让 file_to_db 把页行内容当空串覆写(下次 finish 从
        # 被清空的行重渲染, 手工编辑永久丢失), validate 误诊"空内容"。
        # 缺失才是调用方前置检查负责的形态; 读不开 = 响亮的门禁错
        die(f"{what}读取失败({full}: {e})", config.EXIT_GATE)


def atomic_write(path: str, text: str) -> None:
    """c045 同款原子写(临时文件 + fsync + os.replace)。

    发布树工件(页面/知识文件/改名落盘/--fix 回写)曾用 open(path,'w')
    先截断 —— 进程中途被杀/ENOSPC 留下半份假装完成的发布文件, DB 行
    仍说 completed(content_hash 旧值)。planner.save_plan 之外的落盘
    点统一走这里。"""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        # r8 #43: 目录项也要落盘 —— rename 本身不保证持久, 崩电可丢
        # 重命名而 wiki.db 的 WAL 已持久化新 content_hash(DB 说新、树是
        # 旧的静默分叉)。部分文件系统对目录 fsync 报 EINVAL, 尽力而为
        try:
            dfd = os.open(d or ".", os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    except BaseException:
        # c018: open/write/fsync 失败时清掉 tmp —— 无清扫方(prune 只删
        # .md, 空目录 rmdir 对含 tmp 的目录失败), 残件会随发布树一起发布
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def baseline_sha(baseline, key: str, st) -> "str | None":
    """(size, mtime) 命中基线即复用旧哈希(r8 #47 单一属主): snapshot 的
    基线化与 publish 的 generation-state 两处内联短路曾各自维护谓词、
    已微妙分叉, 演进漏一边即静默失同步。mtime 约定 ms 粒度
    (int(st.st_mtime*1000)); 基线条目需带非空 sha256。"""
    old = (baseline or {}).get(key)
    if old and old.get("size") == st.st_size \
            and old.get("mtime") == int(st.st_mtime * 1000) \
            and old.get("sha256"):
        return old["sha256"]
    return None


def safe_filename(title: str) -> str:
    # c079: 手编面的 `title:` 空值(None)会击穿 .get 默认(键存在值为
    # None), finish 重读计划后不重跑 validate —— re.sub(None) 直接裸崩;
    # 非 str/空一律回落 untitled, 与 as_int 同族防御
    if not isinstance(title, str) or not title.strip():
        return "untitled"
    name = config.ILLEGAL_FN.sub("-", title).strip().rstrip(".-")
    return name or "untitled"


def slugify(text: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return s or fallback
