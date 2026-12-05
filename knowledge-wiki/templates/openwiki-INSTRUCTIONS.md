# OpenWiki 说明（knowledge-wiki 生成的定稿；OpenWiki 只读不改）

## 输出

- 语言：{{language}}。中文叙述，代码标识符、路径、命令保持原样。
- 读者：第一次进这个仓库的工程师与 coding agent。先讲清"是什么、怎么跑起来、改之前查什么"。

## 范围

- 技术栈：{{stacks}}
- 模块：{{modules}}
- 不写这些路径（生成物、第三方、构建产物）：{{ignored}}

## 写法

- 每条事实带证据：`repo://路径#L起-L止`，证据要指向当下的代码。
- 页面之间的链接一律用相对路径（`architecture/x.md`、`../overview.md`），不要用以 `/` 开头的根绝对路径。
- 代码里能直接查到的事实（符号清单、调用关系）不要抄成散文，指向 `knowledge/entries/` 与 `knowledge/entries/entries.json`。
- 单个功能的详细设计（接口、表、组件、主干流程、和别的系统怎么来往、用了哪些中间件）在 `knowledge/cards/`；叙事页指向它，只写跨功能的内容。找卡按标签反查 `knowledge/cards/index.md`。
- 重点写代码里看不出来的东西：为什么这样设计、有哪些坑、规范是什么。现有的坑清单：{{pitfalls}}。
- 页面分类围绕系统与工作流，不要照搬源码目录。

## 候选主题（来自确定性扫描，按需取舍）

{{topics}}
