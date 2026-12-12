"""基础设施复用目录加载（优先 knowledge/infra.json，无 wiki 时降级扫描）、plan 校验与复用落地核验。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .common import ImError, mask_comments_and_strings, read_json, read_raw, rel_inside

_BANNED_EXTRA_FILES = {
    "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "pyproject.toml",
}
_SKIP_DIRS = {".git", "agentspace", "node_modules", "target", "build", "dist", "__pycache__", ".venv", "knowledge"}
_FALLBACK_DIR_PARTS = {"util", "utils", "helper", "helpers", "kit", "common", "shared", "composables", "hooks"}
_FALLBACK_STEM_RE = re.compile(r"(?:Utils?|Helpers?|Tools?|Kit|Assert|Convert|Formatter|Mask|Crypto|Lock|Cache)$|^use[A-Z]\w*$")
_FALLBACK_EXTS = {".java", ".ts", ".tsx", ".js", ".jsx", ".py", ".go"}
_KNOWN_LIB_MARKERS = ("hutool", "commons-lang3", "commons-collections4", "commons-io", "guava", "mapstruct", "easyexcel", "redisson",
                      "lodash-es", "lodash", "dayjs", "date-fns", "@vueuse/core", "zod")
_POM_ARTIFACT_RE = re.compile(r"<artifactId>\s*([A-Za-z0-9_.-]+)\s*</artifactId>")
_GRADLE_ARTIFACT_RE = re.compile(r"""['"][A-Za-z0-9_.-]+:([A-Za-z0-9_.-]+)(?::[^'"]+)?['"]""")


def _extract_declared_deps(fn: str, txt: str) -> list[str]:
    """从 pom.xml / build.gradle* / package.json 提取真实声明的依赖名（叠加常用库别名）。"""
    found: list[str] = []
    seen: set[str] = set()

    def add(name: str):
        n = name.strip().lower()
        if n and n not in seen:
            seen.add(n)
            found.append(n)

    if fn == "pom.xml":
        for m in _POM_ARTIFACT_RE.finditer(txt):
            add(m.group(1))
    elif fn in ("build.gradle", "build.gradle.kts"):
        for m in _GRADLE_ARTIFACT_RE.finditer(txt):
            add(m.group(1))
    elif fn == "package.json":
        try:
            pkg = json.loads(txt)
            if isinstance(pkg, dict):
                for sec in ("dependencies", "devDependencies", "peerDependencies"):
                    d = pkg.get(sec)
                    if isinstance(d, dict):
                        for k in d:
                            add(str(k))
        except ValueError:
            pass

    low_txt = txt.lower()
    for marker in _KNOWN_LIB_MARKERS:
        if marker in low_txt:
            add(marker)
    return found


def _lib_matches_known(lib: str, known_libs: set[str]) -> bool:
    key = lib.strip().lower()
    if not key:
        return False
    if key in known_libs:
        return True
    # 支持短名命中完整 artifactId（如 hutool 命中 hutool-all，mybatis-plus 命中 mybatis-plus-boot-starter）
    return any(k.startswith(key + "-") or k.endswith("/" + key) for k in known_libs)


def load_infra_catalog(repo: Path) -> dict[str, Any]:
    """优先读取 knowledge/infra.json；若目标仓未建 wiki，自动降级做轻量目录扫描。"""
    jpath = repo / "knowledge" / "infra.json"
    if jpath.is_file():
        data = read_json(jpath, "knowledge/infra.json")
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return {
                "source": "knowledge/infra.json",
                "items": data.get("items") or [],
                "libraries": data.get("libraries") or [],
                "notes": data.get("notes") or {},
                "item_count": len(data.get("items") or []),
                "lib_count": len(data.get("libraries") or []),
            }

    # 降级轻量扫描
    items: list[dict[str, Any]] = []
    libs: list[dict[str, Any]] = []
    seen_libs: set[str] = set()
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for fn in sorted(files):
            p = Path(root, fn)
            rel = p.relative_to(repo).as_posix()
            if fn in ("pom.xml", "package.json", "build.gradle", "build.gradle.kts"):
                txt = read_raw(p)
                for lib in _extract_declared_deps(fn, txt):
                    if lib not in seen_libs:
                        seen_libs.add(lib)
                        libs.append({"name": lib, "from": rel})
                continue
            if p.suffix.lower() not in _FALLBACK_EXTS:
                continue
            if "/test/" in f"/{rel}/" or "/tests/" in f"/{rel}/" or p.stem.endswith(("Test", "Tests", "Spec")):
                continue
            parts_low = {part.lower() for part in p.parts[:-1]}
            if (parts_low & _FALLBACK_DIR_PARTS) or _FALLBACK_STEM_RE.search(p.stem):
                items.append({"symbol": p.stem, "path": rel, "category": "扫描发现", "methods": []})
                if len(items) >= 120:
                    break
        if len(items) >= 120:
            break

    return {
        "source": "降级目录扫描（无 knowledge/infra.json）",
        "items": items,
        "libraries": libs,
        "notes": {},
        "item_count": len(items),
        "lib_count": len(libs),
    }


def validate_reuse_plan(
    repo: Path,
    ledger: dict[str, Any],
    raw_plan: Any,
    infra: dict[str, Any],
) -> dict[str, Any]:
    """严格校验 reuse-plan.json：TODO 全认领、D/R 对齐、复用路径真实存在、额外文件不越界。"""
    if not isinstance(raw_plan, dict):
        raise ImError("reuse-plan.json 顶层必须是 JSON 对象")
    raw_batches = raw_plan.get("batches")
    if not isinstance(raw_batches, list) or not raw_batches:
        raise ImError("reuse-plan.json 必须包含非空数组 `batches`")

    known_todos = {t["id"]: t for t in (ledger.get("todos") or [])}
    known_d = {d["id"]: d for d in ((ledger.get("obligations") or {}).get("design") or {}).get("items", [])}
    known_r = {r["id"]: r for r in ((ledger.get("obligations") or {}).get("spec") or {}).get("items", [])}
    known_libs = {lib["name"].lower() for lib in (infra.get("libraries") or [])}
    # 既纳入 init 登记的 files，也保留已通过 amend --add-file 登记的 extra_files
    existing_extra = [dict(e) for e in (ledger.get("extra_files") or [])]
    target_paths = {e["path"] for e in (ledger.get("files") or [])} | {e["path"] for e in existing_extra}

    # 额外新增文件校验（与既有 amend 项合并，绝不静默覆盖丢失）
    extra_files: list[dict[str, Any]] = list(existing_extra)
    for ef in raw_plan.get("extra_files") or []:
        if not isinstance(ef, dict):
            raise ImError("`extra_files` 每项必须是对象 {path, action, reason}")
        rel = rel_inside(repo, str(ef.get("path") or ""), "extra_files.path")
        if Path(rel).name in _BANNED_EXTRA_FILES:
            raise ImError(f"禁止在实现阶段修改构建配置文件：`{rel}`")
        action = str(ef.get("action") or "create")
        if action not in ("create", "modify"):
            raise ImError(f"extra_files `{rel}` 的 action 只能是 create 或 modify")
        reason = str(ef.get("reason") or "").strip()
        if not reason:
            raise ImError(f"extra_files `{rel}` 必须填写 `reason`")
        if action == "modify" and not (repo / rel).is_file():
            raise ImError(f"extra_files modify 的文件不存在：`{rel}`")
        if rel not in target_paths:
            extra_files.append({"path": rel, "action": action, "reason": reason})
            target_paths.add(rel)

    errors: list[str] = []
    claimed_todos: dict[str, str] = {}
    mapped_d: set[str] = set()
    mapped_r: set[str] = set()
    norm_batches: list[dict[str, Any]] = []
    seen_bid: set[str] = set()

    for idx, b in enumerate(raw_batches, 1):
        if not isinstance(b, dict):
            errors.append(f"batches[{idx}] 必须是对象")
            continue
        bid = str(b.get("id") or f"B{idx:02d}").strip()
        if bid in seen_bid:
            errors.append(f"批次 id 重复：{bid}")
        seen_bid.add(bid)
        title = str(b.get("title") or "").strip()
        if not title:
            errors.append(f"批次 {bid} 缺少 `title`")

        b_files_raw = b.get("files") or []
        b_files: list[str] = []
        for bf in b_files_raw:
            rel = rel_inside(repo, str(bf), f"{bid}.files")
            if rel not in target_paths:
                errors.append(f"批次 {bid} 引用了未在目标清单/extra_files 中登记的文件：`{rel}`")
            elif rel not in b_files:
                b_files.append(rel)

        b_todos = [str(x).strip() for x in (b.get("todos") or []) if str(x).strip()]
        for tid in b_todos:
            if tid not in known_todos:
                errors.append(f"批次 {bid} 引用了不存在的 TODO 编号：{tid}")
            elif tid in claimed_todos:
                errors.append(f"TODO {tid} 在批次 {claimed_todos[tid]} 与 {bid} 中被重复认领")
            else:
                claimed_todos[tid] = bid
                tf = known_todos[tid]["file"]
                if tf not in b_files:
                    b_files.append(tf)

        if not b_files:
            errors.append(f"批次 {bid} 必须至少关联 1 个文件或 TODO")

        b_dids = [str(x).strip() for x in (b.get("design_ids") or []) if str(x).strip()]
        for did in b_dids:
            if did not in known_d:
                errors.append(f"批次 {bid} 引用了不存在的详设义务编号：{did}")
            else:
                mapped_d.add(did)

        b_rids = [str(x).strip() for x in (b.get("req_ids") or []) if str(x).strip()]
        for rid in b_rids:
            if rid not in known_r:
                errors.append(f"批次 {bid} 引用了不存在的需规义务编号：{rid}")
            else:
                mapped_r.add(rid)

        # 复用核查条目校验
        norm_reuse: list[dict[str, str]] = []
        for r_item in b.get("reuse") or []:
            if not isinstance(r_item, dict):
                errors.append(f"批次 {bid} 的 reuse 项必须是对象")
                continue
            sym = str(r_item.get("symbol") or "").strip()
            rpath = str(r_item.get("path") or "").strip()
            lib = str(r_item.get("library") or "").strip()
            usage = str(r_item.get("usage") or "").strip()
            if not sym:
                errors.append(f"批次 {bid} 的 reuse 项缺少 `symbol`")
                continue
            if rpath:
                try:
                    rel_r = rel_inside(repo, rpath, f"{bid}.reuse.path")
                except ImError as e:
                    errors.append(str(e))
                    continue
                if not (repo / rel_r).is_file():
                    errors.append(f"批次 {bid} 声明复用的文件不存在：`{rel_r}`（symbol={sym}）")
                    continue
                norm_reuse.append({"symbol": sym, "path": rel_r, "library": lib, "usage": usage})
            elif lib:
                if not _lib_matches_known(lib, known_libs):
                    known_disp = ", ".join(sorted(known_libs)[:20]) if known_libs else "无"
                    errors.append(f"批次 {bid} 声明复用库 `{lib}` 未在仓库依赖中发现（已知：{known_disp}）")
                norm_reuse.append({"symbol": sym, "path": "", "library": lib, "usage": usage})
            else:
                errors.append(f"批次 {bid} 的 reuse `{sym}` 必须提供仓库内 `path` 或已引入 `library`")

        norm_direct: list[dict[str, str]] = []
        for d_item in b.get("implement_directly") or []:
            if not isinstance(d_item, dict) or not str(d_item.get("what") or "").strip():
                errors.append(f"批次 {bid} 的 implement_directly 项必须包含 `what`")
                continue
            norm_direct.append({
                "what": str(d_item["what"]).strip(),
                "reason": str(d_item.get("reason") or "确认基础设施清单无现成实现，直接实现").strip(),
            })

        norm_batches.append({
            "id": bid,
            "title": title,
            "files": b_files,
            "todos": b_todos,
            "design_ids": b_dids,
            "req_ids": b_rids,
            "split_notes": [str(x).strip() for x in (b.get("split_notes") or []) if str(x).strip()],
            "comment_points": [str(x).strip() for x in (b.get("comment_points") or []) if str(x).strip()],
            "reuse": norm_reuse,
            "implement_directly": norm_direct,
            "status": "pending",
            "build_rounds": 0,
        })

    # 检查是否有遗漏未认领的 TODO
    unclaimed = sorted(set(known_todos) - set(claimed_todos))
    if unclaimed:
        errors.append(f"以下骨架 TODO 未被任何批次认领：{', '.join(unclaimed)}")

    # 检查骨架缺口说明（如有）
    skeleton_gaps = [str(x).strip() for x in (raw_plan.get("skeleton_gaps") or []) if str(x).strip()]

    if errors:
        raise ImError("reuse-plan.json 校验失败：\n  - " + "\n  - ".join(errors), "修正 reuse-plan.json 后重跑 `im.py plan --batch`")

    unmapped_d = sorted(did for did, d in known_d.items() if d.get("kind") == "MUST" and did not in mapped_d)
    unmapped_r = sorted(rid for rid, r in known_r.items() if r.get("kind") == "MUST" and rid not in mapped_r)
    return {
        "batches": norm_batches,
        "extra_files": extra_files,
        "skeleton_gaps": skeleton_gaps,
        "unmapped_design_ids": unmapped_d,
        "unmapped_req_ids": unmapped_r,
    }


def _symbol_referenced(symbol: str, code_no_comments: str) -> bool:
    """在已屏蔽注释的代码上做整词/限定调用匹配：
    - `Owner.member` / `Owner::member`：允许 Owner 大小写变体（兼容 TS/Java 驼峰实例 orderService.create），
      或同时出现非注释 Owner 标识符与裸调用 `member(`（兼容 static import / 解构导入，不认无关对象的 `.member`）。
    """
    s = symbol.strip()
    if not s:
        return False
    if "." in s or "::" in s:
        parts = re.split(r"\.|::", s)
        owner, member = parts[0].strip(), parts[-1].strip()
        if not owner or not member:
            return False
        # 1. 直接限定调用（Owner 不分大小写，兼容 OrderService.create vs orderService.create）
        direct_rx = re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(owner)}\s*(?:\.|::)\s*{re.escape(member)}(?![A-Za-z0-9_])",
            re.I,
        )
        if direct_rx.search(code_no_comments):
            return True
        # 2. static import / 解构导入：非注释中出现 Owner 且存在独立裸调用 member(（不以 `.` 开头，防 localMask.mask() 冒充）
        owner_rx = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(owner)}(?![A-Za-z0-9_])", re.I)
        bare_call_rx = re.compile(rf"(?<![A-Za-z0-9_.]){re.escape(member)}\s*\(")
        return bool(owner_rx.search(code_no_comments) and bare_call_rx.search(code_no_comments))
    return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(s)}(?![A-Za-z0-9_])", code_no_comments))


def check_reuse_landing(
    repo: Path,
    plan: dict[str, Any],
    batch_id: str | None = None,
) -> list[dict[str, Any]]:
    """核验计划中声明的 reuse 符号是否真正在对应实现文件中被引用（已屏蔽注释，防注释写名字+无关调用蒙混）。"""
    missing: list[dict[str, Any]] = []
    batches = plan.get("batches") or []
    for b in batches:
        if batch_id and b["id"] != batch_id:
            continue
        code_chunks: list[str] = []
        for rel in b.get("files") or []:
            fp = repo / rel
            if fp.is_file():
                code_chunks.append(mask_comments_and_strings(read_raw(fp), fp.suffix, mask_strings=False))
        code_no_comments = "\n".join(code_chunks)
        for r_item in b.get("reuse") or []:
            sym = r_item["symbol"]
            if _symbol_referenced(sym, code_no_comments):
                continue
            missing.append({
                "batch": b["id"],
                "symbol": sym,
                "path": r_item.get("path") or r_item.get("library") or "",
                "files": b.get("files") or [],
            })
    return missing
