"""pytest 配置：scripts/ 入 sys.path；临时目标库、sk.py 运行器、骨架样本，以及「环境里有没有这个工具」的跳过标记。

依赖真实工具（java / Checkstyle jar / javac + ArchUnit jar / node 工具链 / mvn）的用例在工具缺失时 skip，
不假过；不依赖工具的用例一律在进程内直接调 sk.py 的函数或用假的 mvn / tsc。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SK = SCRIPTS_DIR / "sk.py"

import sk as skm  # noqa: E402  —— 本文件有个叫 sk 的 fixture，模块只能换个名字引

RULES = skm.load_rules(None)

FIXTURE_JAVA = Path(__file__).resolve().parent / "fixtures" / "java"


def _why(*need):
    """缺什么就返回跳过原因；什么都不缺返回空串。"""
    missing = [f"缺 {n}" for n in need if shutil.which(n) is None]
    return "、".join(missing)


needs_checkstyle = pytest.mark.skipif(
    _why("java") or not skm.find_jar(RULES, "checkstyle"),
    reason="缺 java 或 Checkstyle jar（sk.py tools --install）")
needs_arch = pytest.mark.skipif(
    _why("java", "javac") or not skm.find_archunit(RULES),
    reason="缺 java / javac 或 archunit、slf4j-api jar（sk.py tools --install）")
needs_eslint = pytest.mark.skipif(not skm.node_toolchain(), reason="缺 node 或 ESLint 工具链（sk.py tools --install）")
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="缺 node")
needs_mvn = pytest.mark.skipif(bool(_why("mvn", "java", "javac")), reason="缺 mvn / java / javac")


@pytest.fixture()
def repo(tmp_path):
    """临时目标库：带 .gitignore（忽略台账与编译产物）和一个已提交的文件，方便测 git diff。"""
    (tmp_path / ".gitignore").write_text("docs/agentspace/\ntarget/\n", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def sk():
    """子进程运行 sk.py（隔离 stdout / 退出码 / 日志全局态），返回 (code, stdout)。"""
    def _run(*args, cwd, env=None):
        base_env = {k: v for k, v in os.environ.items() if k != "SK_OUTPUT_DIR"}
        p = subprocess.run(
            [sys.executable, str(SK), *[str(a) for a in args]],
            cwd=str(cwd), capture_output=True, text=True, env={**base_env, **(env or {})},
        )
        return p.returncode, p.stdout
    return _run


# ---------- 造场景的小工具 ----------


def write(repo: Path, rel: str, text: str) -> Path:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def design_doc(repo: Path, status: str = "Confirmed", name: str = "export") -> Path:
    head = f"# {name} 详细设计\n\n状态: {status}\n" if status else f"# {name} 详细设计\n"
    return write(repo, f"docs/design/{name}/design.md", head + "\n## 接口设计\n\n| 创建导出任务 | POST /api/exports |\n")


def plan_file(repo: Path, entries: list) -> Path:
    return write(repo, "docs/agentspace/code-skeleton-generator/plan.json", json.dumps({"entries": entries}, ensure_ascii=False))


def entry(path: str, action: str = "create", role: str = "service", template=None, **extra) -> dict:
    return {"path": path, "action": action, "role": role, "template": template, **extra}


def state(repo: Path) -> dict:
    return json.loads(skm.state_path(repo).read_text(encoding="utf-8"))


def boot(runner, repo: Path, entries: list, *init_args) -> None:
    """init → plan → approve，走到 approved（骨架还没写）。"""
    design_doc(repo)
    code, out = runner("init", "--design", "docs/design/export/design.md", *init_args, cwd=repo)
    assert code == 0, out
    plan_file(repo, entries)
    code, out = runner("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0, out
    code, out = runner("plan", "--approve", "--because", "测试：计划没问题", cwd=repo)
    assert code == 0, out


def good_java() -> str:
    return (FIXTURE_JAVA / "Good.java").read_text(encoding="utf-8")


def bad_java() -> str:
    return (FIXTURE_JAVA / "Bad.java").read_text(encoding="utf-8")


POM = (
    '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>\n'
    "<groupId>com.demo</groupId><artifactId>demo</artifactId><version>1.0</version>\n"
    "<properties><maven.compiler.release>17</maven.compiler.release>"
    "<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties></project>\n"
)
STUB_ANNOTATIONS = {
    "src/main/java/org/springframework/web/bind/annotation/RestController.java":
        "package org.springframework.web.bind.annotation; public @interface RestController {}",
    "src/main/java/org/springframework/stereotype/Service.java":
        "package org.springframework.stereotype; public @interface Service {}",
    "src/main/java/org/springframework/beans/factory/annotation/Autowired.java":
        "package org.springframework.beans.factory.annotation; public @interface Autowired {}",
}
SERVICE = """package com.demo.export.service;

/** 导出服务。 */
public interface ExportService {

    /** 创建导出任务。 */
    Long createExport(String orderId);
}
"""
IMPL = """package com.demo.export.service.impl;

import org.springframework.stereotype.Service;

import com.demo.export.service.ExportService;

/** 导出服务实现。 */
@Service
public class ExportServiceImpl implements ExportService {

    /** 创建导出任务。 */
    @Override
    public Long createExport(String orderId) {
        // TODO 校验订单存在 → 判重 → 写 t_export_task → 返回 id
        throw new UnsupportedOperationException("TODO: createExport");
    }
}
"""
CONTROLLER = """package com.demo.export.controller;

import org.springframework.web.bind.annotation.RestController;

import com.demo.export.service.ExportService;

/** 导出任务接口。 */
@RestController
public class ExportController {

    /** 导出服务。 */
    private final ExportService exportService;

    public ExportController(ExportService exportService) {
        this.exportService = exportService;
    }

    /** 创建导出任务。 */
    public Long createExport(String orderId) {
        // TODO 校验入参 → 调服务 → 返回任务 id
        throw new UnsupportedOperationException("TODO: createExport");
    }
}
"""
BASE = "src/main/java/com/demo/export"
SKELETON = {
    f"{BASE}/service/ExportService.java": SERVICE,
    f"{BASE}/service/impl/ExportServiceImpl.java": IMPL,
    f"{BASE}/controller/ExportController.java": CONTROLLER,
}
PLAN = [entry(f"{BASE}/service/ExportService.java", role="service-contract"),
        entry(f"{BASE}/service/impl/ExportServiceImpl.java", role="service"),
        entry(f"{BASE}/controller/ExportController.java", role="controller")]


def maven_skeleton_repo(repo: Path, sources: dict | None = None) -> None:
    """一个能真编译的最小 Maven 仓库：pom + 桩注解（Spring 注解按全限定名认，不需要真依赖）+ 骨架。"""
    (repo / "pom.xml").write_text(POM, encoding="utf-8")
    for rel, code in {**STUB_ANNOTATIONS, **(sources if sources is not None else SKELETON)}.items():
        write(repo, rel, code)


def fake_tool(repo: Path, name: str, body: str) -> Path:
    """在仓库里放一个可执行脚本（假 mvn / 假 tsc），PATH 与环境变量由调用方给。"""
    p = write(repo, f"tools/{name}", f"#!/bin/sh\n{body}\n")
    p.chmod(0o755)
    return p
