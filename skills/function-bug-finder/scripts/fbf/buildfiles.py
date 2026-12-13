"""构建文件扫描: 从函数所在文件往上找最近的构建文件, 得到"声明了哪些技术"。

只做确定性的提取(依赖坐标、版本、作用域), 不做语义判断 —— 把 artifactId
对应到哪个技术名, 是 stack 那一步 LLM 的工作; 它必须用 declared_from 逐个
交代这里提取出的每一项。
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .words import mask_banned

# 往上找的构建文件(每种取离函数最近的一份)
BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts", "package.json", "go.mod",
               "requirements.txt", "pyproject.toml", "Cargo.toml", "composer.json", "Gemfile")

_GRADLE = re.compile(
    r"\b(?:implementation|api|compileOnly|runtimeOnly|testImplementation|testCompileOnly|"
    r"testRuntimeOnly|annotationProcessor|kapt|ksp|compile|provided|deployed|debugImplementation|"
    r"releaseImplementation)\s*\(?\s*[\"']([A-Za-z0-9_.\-]+):([A-Za-z0-9_.\-]+)(?::([^\"']+))?[\"']")
_GO_LINE = re.compile(r"^\s*([A-Za-z0-9_.\-/]+)\s+(v[\w.\-+]+)\s*(?://.*)?$")
_SPEC = r"(?:===|==|>=|<=|~=|!=|>|<)"
_VERSION_SPEC = _SPEC + r"[\w.\-+*!]*(?:\s*,\s*" + _SPEC + r"[\w.\-+*!]*)*"
_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)(?:\[[^\]]*\])?\s*(" + _VERSION_SPEC + r")?(?:\s|[;#]|$)")
_TOML_DEP = re.compile(r"[\"']([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*(" + _VERSION_SPEC + r")?[\"']")
_COMPOSER_SKIP = {"php", "ext-", "lib-"}
_GEM = re.compile(r"^\s*gem\s+[\"']([A-Za-z0-9_.\-]+)[\"']")


def nearest_build_files(root: Path, anchor_rel: str) -> dict:
    """从锚点文件所在目录往上(到仓库根为止)找构建文件 → {文件名: 仓库相对路径}。"""
    found: dict = {}
    directory = (root / anchor_rel).parent
    while True:
        for name in BUILD_FILES:
            if name not in found and (directory / name).is_file():
                found[name] = directory.joinpath(name).relative_to(root).as_posix()
        if directory == root or directory.parent == directory:
            break
        directory = directory.parent
    # 同目录同时有 build.gradle 与 build.gradle.kts 时只认其一(优先 kts)
    if "build.gradle.kts" in found and "build.gradle" in found \
            and Path(found["build.gradle"]).parent == Path(found["build.gradle.kts"]).parent:
        found.pop("build.gradle")
    return found


def _entry(name: str, source: str, group: str = "", version: str = "", scope: str = "") -> dict:
    # 依赖名、版本、构建文件路径都是仓库原文。主会话要把它们写回 stack 提交, 校验时与这里的名目
    # 对账 —— 入库时就遮蔽禁用词, 提示词里显示的、交回来的、比对过的才是同一份
    return {"name": mask_banned(name), "group": mask_banned(group), "version": mask_banned(version),
            "scope": mask_banned(scope), "source": mask_banned(source)}


def _pom(path: Path, rel: str) -> list:
    """pom.xml 的 parent 坐标与直接依赖(dependencyManagement 只管版本, 不算声明)。"""
    try:
        tree = ET.parse(str(path))
    except (ET.ParseError, OSError):
        return []
    props: dict = {}

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    def child_text(node: ET.Element, name: str) -> str:
        # 命名空间无关的子元素取值
        for child in node:
            if local(child.tag) == name:
                return (child.text or "").strip()
        return ""

    def resolve(value: str, project: ET.Element) -> str:
        match = re.fullmatch(r"\$\{([^}]+)\}", value)
        if not match:
            return value
        key = match.group(1)
        if key == "project.version":
            return child_text(project, "version")
        return props.get(key, value)

    project = tree.getroot()
    for child in project:
        if local(child.tag) == "properties":
            for prop in child:
                props[local(prop.tag)] = (prop.text or "").strip()
    out: list = []
    for child in project:
        tag = local(child.tag)
        if tag == "parent":
            out.append(_entry(child_text(child, "artifactId"), rel,
                              child_text(child, "groupId"), child_text(child, "version"), "parent"))
        elif tag == "dependencies":
            for dep in child:
                if local(dep.tag) != "dependency":
                    continue
                version = child_text(dep, "version")
                out.append(_entry(child_text(dep, "artifactId"), rel,
                                  child_text(dep, "groupId"),
                                  resolve(version, project) if version else "",
                                  child_text(dep, "scope")))
    return out


def _package_json(path: Path, rel: str) -> list:
    try:                                  # utf-8-sig: 构建文件是人手编辑的, 存成带 BOM 很常见
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    out: list = []
    for section, scope in (("dependencies", ""), ("devDependencies", "dev"),
                           ("peerDependencies", "peer")):
        block = data.get(section)
        if isinstance(block, dict):
            for name, version in block.items():
                out.append(_entry(str(name), rel, "", str(version or ""), scope))
    return out


def _go_mod(path: Path, rel: str) -> list:
    out: list = []
    in_block = False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("//"):
            continue
        if in_block:
            if stripped == ")":
                in_block = False
                continue
            match = _GO_LINE.match(line)
            if match:
                out.append(_entry(match.group(1), rel, "", match.group(2)))
        elif stripped.startswith("require ("):
            in_block = True
        elif stripped.startswith("require "):
            match = _GO_LINE.match(stripped[len("require "):])
            if match:
                out.append(_entry(match.group(1), rel, "", match.group(2)))
    return out


def _requirements(path: Path, rel: str) -> list:
    out: list = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "-")):
            continue
        match = _REQ.match(stripped)
        if match:
            out.append(_entry(match.group(1), rel, "", match.group(2).replace(" ", "") if match.group(2) else ""))
    return out


def _pyproject(path: Path, rel: str) -> list:
    out: list = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    section = ""
    in_array = False
    for line in lines:
        stripped = line.strip()
        if in_array:                       # 多行数组的后续行, 到右括号为止
            if stripped.startswith("]"):
                in_array = False
            out += _toml_deps(stripped, rel)
            continue
        if stripped.startswith("["):
            section = stripped
            continue
        if section in ("[project]", "[tool.poetry]", "") and stripped.startswith("dependencies"):
            _, _, tail = stripped.partition("=")
            out += _toml_deps(tail, rel)
            # 数组开头在这一行、右括号不在: PEP 621 / uv / poetry-core 都把依赖写成多行
            in_array = "[" in tail and "]" not in tail
        elif section == "[tool.poetry.dependencies]":
            match = re.match(r"^([A-Za-z0-9_.\-]+)\s*=\s*(.*)$", stripped)
            if match and match.group(1) != "python":
                version = re.search(r"version\s*=\s*[\"']([^\"']+)[\"']", match.group(2))
                out.append(_entry(match.group(1), rel, "", version.group(1) if version else ""))
    return out


def _toml_deps(text: str, rel: str) -> list:
    return [_entry(m.group(1), rel, "", m.group(2) or "") for m in _TOML_DEP.finditer(text)]


def _cargo(path: Path, rel: str) -> list:
    out: list = []
    section = ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped
            continue
        if section in ("[dependencies]", "[build-dependencies]"):
            match = re.match(r"^([A-Za-z0-9_\-]+)\s*(?:=\s*(.+))?$", stripped)
            if match:
                version = re.search(r"version\s*=\s*[\"']([^\"']+)[\"']", match.group(2) or "")
                out.append(_entry(match.group(1), rel, "",
                                  version.group(1) if version else (match.group(2) or "").strip("\"' ")))
    return out


def _gradle(path: Path, rel: str) -> list:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [_entry(m.group(2), rel, m.group(1), m.group(3) or "")
            for m in _GRADLE.finditer(text)]


def _composer(path: Path, rel: str) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    block = data.get("require") if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return []
    return [_entry(name, rel, "", str(version or ""))
            for name, version in block.items()
            if not any(name.startswith(skip) for skip in _COMPOSER_SKIP)]


def _gemfile(path: Path, rel: str) -> list:
    out: list = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        match = _GEM.match(line)
        if match:
            out.append(_entry(match.group(1), rel))
    return out


_PARSERS = {
    "pom.xml": _pom, "package.json": _package_json, "go.mod": _go_mod,
    "requirements.txt": _requirements, "pyproject.toml": _pyproject, "Cargo.toml": _cargo,
    "build.gradle": _gradle, "build.gradle.kts": _gradle, "composer.json": _composer,
    "Gemfile": _gemfile,
}


def declared(root: Path, anchor_rel: str) -> list:
    """声明过的依赖清单 [{name, group, version, scope, source}], 按构建文件出现顺序。"""
    out: list = []
    for filename, rel in nearest_build_files(root, anchor_rel).items():
        parser = _PARSERS.get(filename)
        if parser:
            out.extend(parser(root / rel, rel))
    return out
