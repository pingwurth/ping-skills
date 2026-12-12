# ping-skills

一组面向 **Claude Code / Qwen / Qoder / OpenCode** 的自包含 Agent Skills 集合（共 15 个），覆盖软件研发的常见关键环节：代码知识库建设、需求与详细设计、代码骨架生成、单元测试生成、代码审查与函数级缺陷定位、专项合规与埋点审计、测试案例生成与自动冒烟、投产准备复核。

本仓库没有统一应用入口——每个包含 `SKILL.md` 的顶层目录都是一个独立技能，通过 `./install.sh` 安装到目标项目中使用。

## 技能总览

### 知识库、设计与编码

| 技能 | 形态 | 用途 |
|---|---|---|
| [`knowledge-wiki`](knowledge-wiki/SKILL.md) | 确定性引擎 (`kw.py`) + LLM | 搭建与保鲜仓库代码知识库（入口索引、模块×角色代码模板、按需功能知识卡、OpenWiki 叙事、依赖台账、共享本体、跨仓库工作区与 6 条架构治理规则） |
| [`design-doc-writer`](design-doc-writer/SKILL.md) | 轻协议引擎 (`dd.py`) + LLM | 拷问式需求分析与详细设计文档编写：问题台账与 frontier 轮次提问、KB 事实调研、知识卡关联、mermaid 门禁、网络调用↔时序图双向核对、ADR 三重门与 Draft/Confirmed 状态机 |
| [`code-skeleton-generator`](code-skeleton-generator/SKILL.md) | 轻协议引擎 (`sk.py`) + LLM | 将已确认（Confirmed）的详细设计文档落成可编译的代码骨架（声明 + 桩 + 单条 `// TODO`），按 `knowledge/template/` 起文件，过四道关卡（形态 → Checkstyle/ESLint 编码规矩 → 编译 → ArchUnit 架构） |

### 单元测试

| 技能 | 形态 | 用途 |
|---|---|---|
| [`java-unit-test-generator`](java-unit-test-generator/SKILL.md) | NEXT_STEP 协议 (`jaut`) + LLM | 针对单个 Java 类（或单个方法），以 JaCoCo 行覆盖率为目标迭代生成 JUnit5 + Mockito 单元测试 |
| [`batch-unit-test-generator`](batch-unit-test-generator/SKILL.md) | NEXT_STEP 协议 (`jaut`) + Subagent | 基于分支 diff 批量为多个 Java 类生成单元测试，通过 `batch-class-writer` 子代理逐类迭代并终验 |

### 代码审查与缺陷定位

| 技能 | 形态 | 用途 |
|---|---|---|
| [`code-review-p`](code-review-p/SKILL.md) | NEXT_STEP 协议 (`crp.py`) + Workflow/Subagent | 协议驱动的多角度代码审查（工作区 / 分支 / PR / 路径 / 全仓）：定向简报 → 12 角度扫描 → 对抗验证 → 补漏 → 排序报告，支持并行扇出与 `--fix` |
| [`diff-review`](diff-review/SKILL.md) | 纯提示词 (`recipes/`) | 按投入档位（`low`/`medium`/`high`/`xhigh`/`max`）审查 diff / PR / MR，支持 `--fix`、`--comment` 与 `--max-findings` |
| [`code-review`](code-review/SKILL.md) | 纯提示词 | 轻量多角度 diff 审查（`quick`/`standard`/`deep` + `--fix`），`code-review-p` 的无脚本前身 |
| [`claude-review`](claude-review/SKILL.md) | 纯提示词 | 多角度、证据核验的代码审查，输出按严重度排序的 JSON 缺陷清单 |
| [`function-bug-finder`](function-bug-finder/SKILL.md) | NEXT_STEP 协议 (`fbf.py`) + 串行 Subagent | 针对单个函数（`name` 或 `Class.method`）做三轮深度找 bug（固定审查项 → 技术踩坑项 → 终审），产出分类标签页 HTML 报告，知识库条目经用户批准后沉淀 |

### 专项审计

| 技能 | 形态 | 用途 |
|---|---|---|
| [`sensitive-log-review`](sensitive-log-review/SKILL.md) | Python 扫描流水线 (`main.py`) | 审计 Java 变更中的敏感信息日志泄露风险（日志打印、`@ToString`、敏感字段与金融分类规则），输出 HTML 报告与 CI 门禁退出码 |
| [`sensors-analyze`](sensors-analyze/SKILL.md) | 轻协议脚本 + LLM | 盘点与核对任意代码库中的埋点调用实现，确定性定位调用点与校验字段，输出可复核的 `sensors.csv` |

### 测试、冒烟与投产

| 技能 | 形态 | 用途 |
|---|---|---|
| [`test-case-generator`](test-case-generator/SKILL.md) | 轻协议引擎 (`tc.py`) + LLM | 基于需规/设计文档与真实代码生成人审可读且可冒烟执行的 Markdown 测试案例，强制两轮正交复核、需规-代码冲突仲裁与 13 项确定性确认门禁 |
| [`smoke-tester`](smoke-tester/SKILL.md) | 轻协议引擎 (`sm.py`) + 浏览器驱动 | 消费 Confirmed 测试案例对测试环境执行 UI（`agent-browser` / `playwright-mcp`）+ HTTP 混合冒烟，内置防打生产、自动登录、防假绿改判、熔断与 LIFO 数据清理 |
| [`release-prep`](release-prep/SKILL.md) | 轻协议引擎 (`rp.py`) + LLM | 基于当前分支相对 `main`/`master` 的 diff 与双层 TOML 规则集维护项目根目录 `RELEASE_TODO.md`（未完成/已完成分区、手工勾选保留、指纹漂移复核），支持可选 `post-commit` 钩子与可扩展物料生成器 |

## 快速安装

在仓库根目录运行 `./install.sh`，可将选定技能复制到目标项目对应的工具目录：

```bash
# 交互式选择目标工具、技能与目标项目目录
./install.sh

# 非交互式安装指定技能到目标项目
./install.sh <claude|qwen|qoder|opencode|all> <skill1[,skill2,...]> <project-dir>

# 示例：将 design-doc-writer 与 knowledge-wiki 安装到某项目的 .claude/
./install.sh claude design-doc-writer,knowledge-wiki /path/to/your-project
```

安装脚本会自动完成以下适配：

- 技能复制到 `<project>/.<tool>/skills/<skill-name>/`，子代理定义（如有 `agents/`）平铺到 `<project>/.<tool>/agents/`（同名覆盖前询问）。
- 预排除 `tests/`、`docs/`、`__pycache__/`、`.pytest_cache/`、运行态目录（`.pwiki/`、`.repowise/`、`.claude/`）及开发残留；若技能携带离线 `vendor/`，自动剔除仅用于测试的 wheel。
- 非 `claude` 目标自动移除 `workflows/`；为 `claude`/`opencode` 剥离 `SKILL.md` 中的 `tools:` frontmatter 行，仅为 `opencode` 剥离本次安装 `agents/*.md` 的 `tools:` 行。

> 可安装技能由 `install.sh` 中的 `INSTALLABLE_SKILLS` 显式维护；新增技能需同步登记。

## 环境依赖与测试

- **运行时**：Python 3，全部核心脚本仅依赖标准库（`release-prep` 在 Python ≥ 3.11 下核心零依赖；Python 3.8–3.10 或 `.xlsx`/`.docx` 模板生成可通过 `release-prep/install.sh` 从自带 `vendor/` 离线安装）。部分技能在执行期依赖外部工具（如 Maven/JaCoCo、Java/Checkstyle/ArchUnit/ESLint、`codegraph`、`agent-browser` 等），详见各技能 `SKILL.md`。
- **运行测试**：无根目录统一 runner，进入对应技能目录执行：

```bash
# 带 pytest 套件的 11 个技能
cd <skill-dir>
python3 -m pytest tests/

# knowledge-wiki 使用内置自检（非 pytest）
cd knowledge-wiki
python3 scripts/kw.py selftest
```

其中 `code-review`、`claude-review`、`diff-review` 为纯提示词技能，无 `tests/` 目录。

## 仓库约定与开发指南

- 各技能的完整触发词、工作流、退出码与约束见对应目录下的 `SKILL.md`、`references/` 与 `protocol/`。
- 给 AI 编码代理维护本仓库的架构说明与约束见 [`CLAUDE.md`](CLAUDE.md) 与 [`AGENTS.md`](AGENTS.md)。

## License

[MIT](LICENSE)
