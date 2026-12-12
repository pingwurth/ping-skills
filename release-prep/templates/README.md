# 投产物料模板目录

默认情况下本目录不预置假模板——因此 `release-prep` 默认**只生成根目录的 `RELEASE_TODO.md` 清单**。

当你为某项物料放好真实模板后，每次执行完 `rp.py scan`，脚本会自动发现可用模板并提示：
在 AI 会话中会自动询问用户“是否需要帮你生成 `<物料名>`”。

## 推荐放置位置

1. **项目级模板目录（优先，推荐）**：`<目标项目>/.release-prep/templates/`
   - 随团队项目维护，升级 skill 不会覆盖。
   - 可运行 `python3 <skill>/scripts/rp.py rules --init-project --repo <目标项目>` 一键创建目录骨架。
2. **Skill 级共享模板目录（兜底）**：本目录（`<skill>/templates/`）
   - 适合跨多个项目通用的标准模板。

## 命名映射规则

脚本按以下顺序匹配物料的模板文件：

1. 若 `materials.toml`（或 `.release-prep/rules.toml`）中该物料显式声明了 `template = "文件名"`，先按该文件名在项目目录、内置目录查找（支持相对模板目录的子路径）。
2. 若未声明或显式文件不存在，则按物料 `id` 在项目目录、内置目录自动匹配 `<id>.*`（按字典序取第一个非隐藏文件），例如：
   - `release_plan.xlsx` → `版本发布准备`
   - `db_design.xlsx` → `设计更新：数据库设计`
   - `detail_design.docx` → `设计更新：详设文档`
   - `api_doc.md` → `设计更新：接口文档`
   - `review_checklist.xlsx` → `评审检查清单`
   - `sql_scripts.sql` → `SQL 脚本（DDL / DML）`
   - `config_center.xlsx` → `配置中心内容`
   - `admin_params.xlsx` → `后台管理系统参数变更`

## 内置模板占位符（`generic_text` 与 `generic_office` 共用）

未编写专用生成器脚本时，引擎内置两类开箱可用的 `{{变量名}}` 占位符填充器：
- **纯文本模板**（`generic_text`）：支持 `.md` / `.sql` / `.txt` / `.csv` / `.yml` / `.yaml` / `.json` / `.ini` / `.toml` / `.sh`。
- **Office 模板**（`generic_office`）：支持 `.xlsx`（遍历全部工作表单元格，需 `openpyxl`）与 `.docx`（遍历正文与表格段落 run，需 `python-docx`；离线安装见技能目录下 `./install.sh`）。

可用占位符：

- `{{branch}}`：当前分支名
- `{{base_ref}}`：对比基线引用
- `{{base_sha}}` / `{{head_sha}}`：基线与当前短 SHA
- `{{generated_at}}`：生成时间
- `{{material_id}}` / `{{material_name}}` / `{{category}}` / `{{format}}` / `{{owner_hint}}`：物料元信息与建议责任角色
- `{{reasons}}`：触发原因汇总（多行）
- `{{changed_files}}`：命中变更文件列表（每行 `- [status] <path> (+a/-d)`）
- `{{changed_file_list}}`：命中变更文件相对路径的逗号分隔串（在 `extracted_data` 中为原始 `list[str]`）
- `{{evidence_lines}}`：命中正则或规则的关键证据行

若需要从代码解析复杂明细并按行写入表格或定制结构，请按 `references/extending.md` 编写专用生成器脚本（放进 `.release-prep/generators/<id>.py`）。
