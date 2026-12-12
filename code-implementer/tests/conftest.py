"""code-implementer pytest 公共夹具。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SAMPLE_SPEC = """# 订单导出 需求分析

状态: Confirmed

> 运营人员异步导出订单明细，不阻塞主交易链路。

## 背景与目标

可度量目标：
- 支持按订单创建异步导出任务并查询状态

## 范围：IN 与 OUT

| IN（本期做） | OUT（明确不做 / 后续迭代） |
|---|---|
| 创建导出任务与状态查询 | 定时周期性自动导出 |
| 同一订单存在未完成任务时拒绝重复创建 | 支持 PDF 格式导出 |

## 术语表

**导出任务**:
一次异步生成导出文件的生命周期单元。
_Avoid_: 导出流水、export_flow

## 决策表

| 问题ID | 问题 | 决策 | 依据 | ADR |
|---|---|---|---|---|
| Q001 | 导出同步还是异步 | 异步任务 | 数据量大同步会超时 | ADR-0001 |

## 未决与延期

- [延期:Q003] 是否支持多租户配额隔离
"""

SAMPLE_DESIGN = """# 订单导出 详细设计

状态: Confirmed

## 功能概述

- 提供异步导出任务创建与状态查询能力

```markdown
## 围栏内的伪标题不应被误切
```

## 核心逻辑说明

### 网络调用清单

| 调用方 | 目标（participant） | 类型 | 调用说明 |
|---|---|---|---|
| ExportService | MySQL | DB | 插入导出任务记录 t_export_task |
| ExportService | Redis | Cache | 缓存进度键 `demo:export:progress:{id}` |

### 创建导出任务流程

校验订单存在后判重，落库 `t_export_task` 并写入进度缓存。

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> DONE: 完成
```

## 接口设计

| 接口名 | 方法与路径 | 入参 | 出参 | 错误码 |
|---|---|---|---|---|
| 创建导出任务 | POST /api/exports | orderId | taskId | 409 |

签名：`public Long createExport(Long orderId)`

## 数据库设计

**t_export_task**

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | BIGINT | PK | 主键 |
| order_id | BIGINT | IDX | 订单 ID |

迁移：新增表 t_export_task。

## 缓存设计

键 `demo:export:progress:{taskId}`；TTL 30 分钟；终态删除。

## UI 与页面交互

| 页面/组件 | 作用 | 关键状态（加载/空/错误） | 权限 |
|---|---|---|---|
| 导出按钮 | 发起导出 | 加载禁用 | export:run |

## TDD 测试用例

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 正常创建 | 订单存在 | 创建任务 | 返回 taskId | 核心逻辑说明 |
| TC-002 | 重复创建拦截 | 存在未完成任务 | 创建任务 | 抛出 409 | 核心逻辑说明 |

## 决策与 ADR 索引

| ADR | 标题 | 关联问题 |
|---|---|---|
| ADR-0001 | 导出走异步任务 | Q001 |
"""

SAMPLE_SKELETON_JAVA = """package com.demo.export;

import com.demo.util.DateUtils;

/**
 * 订单导出服务实现。
 */
public class ExportServiceImpl {

    /**
     * 创建导出任务。
     *
     * @param orderId 订单 ID
     * @return 任务 ID
     */
    public Long createExport(Long orderId) {
        // TODO 校验订单存在 → 判重（409）→ 写 t_export_task → 写缓存 demo:export:progress:
        throw new UnsupportedOperationException("TODO: createExport");
    }
}
"""

SAMPLE_UTIL_JAVA = """package com.demo.util;

/**
 * 日期格式化工具。
 */
public class DateUtils {

    /**
     * 返回当天日期字符串。
     *
     * @return yyyy-MM-dd
     */
    public static String today() {
        return "2026-12-12";
    }
}
"""


def default_out_dir(workspace: Path) -> Path:
    return workspace.resolve() / "docs" / "agentspace" / "code-implementer"


def run_im(repo: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "IM_OUTPUT_DIR"}
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "im.py"), "--repo", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd or repo,
        env=env,
    )


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=tmp_path, check=True)

    (tmp_path / "docs/design/order-export").mkdir(parents=True)
    (tmp_path / "docs/design/order-export/requirements-analysis.md").write_text(SAMPLE_SPEC, encoding="utf-8")
    (tmp_path / "docs/design/order-export/design.md").write_text(SAMPLE_DESIGN, encoding="utf-8")

    (tmp_path / "src/main/java/com/demo/export").mkdir(parents=True)
    (tmp_path / "src/main/java/com/demo/export/ExportServiceImpl.java").write_text(SAMPLE_SKELETON_JAVA, encoding="utf-8")
    (tmp_path / "src/main/java/com/demo/util").mkdir(parents=True)
    (tmp_path / "src/main/java/com/demo/util/DateUtils.java").write_text(SAMPLE_UTIL_JAVA, encoding="utf-8")

    # 写 knowledge/infra.json
    (tmp_path / "knowledge").mkdir(parents=True)
    (tmp_path / "knowledge/infra.json").write_text(json.dumps({
        "kw_version": "0.4.0",
        "items": [{
            "symbol": "DateUtils",
            "path": "src/main/java/com/demo/util/DateUtils.java",
            "category": "日期时间",
            "methods": [{"name": "today", "line": 12, "signature": "String today()"}],
        }],
        "libraries": [{"name": "hutool", "stack": "java", "from": "pom.xml"}],
        "notes": {},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    subprocess.run(["git", "add", "docs", "src", "knowledge"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    # 写 code-skeleton-generator 台账模拟骨架交接（位于工作空间 docs/agentspace/code-skeleton-generator/）
    sk_dir = tmp_path / "docs" / "agentspace" / "code-skeleton-generator"
    sk_dir.mkdir(parents=True)
    (sk_dir / "state.json").write_text(json.dumps({
        "version": 1,
        "repo": str(tmp_path),
        "design": {
            "path": str((tmp_path / "docs/design/order-export/design.md").resolve()),
            "status": "Confirmed",
            "sha256": "dummy",
        },
        "files": [
            {"path": "src/main/java/com/demo/export/ExportServiceImpl.java", "action": "create", "role": "service"}
        ],
        "rules_file": None,
        "compile_cmd": "true",
        "classes": None,
        "stacks": ["java"],
        "phase": "done",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (sk_dir / "todos.md").write_text(
        "# 待实现清单\n\n- `src/main/java/com/demo/export/ExportServiceImpl.java:17` 校验订单存在 → 判重\n",
        encoding="utf-8",
    )
    return tmp_path
