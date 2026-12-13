#!/usr/bin/env bash
# install.sh — 将脚本所在目录的 skill 安装到指定项目
# 支持入参：claude, qwen, qoder, opencode, codex, grok, all
# 无入参时交互式多选，然后询问项目目录
# 可选环境变量：INSTALL_OVERWRITE=ask|yes|no（默认 ask）

set -euo pipefail

# ── 脚本所在目录与技能源码根目录 ──────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SKILLS_DIR="$SCRIPT_DIR/skills"

# ── 可选的工具列表及其对应的目录名 ────────────────────────────────
TOOLS=("claude" "qwen" "qoder" "opencode" "codex" "grok")

# ── 可安装 skill 显式 allowlist ──────────────────────────────────
# c007/c058: 旧实现"任何含 SKILL.md 的目录都算 skill"会把仓内非发布脚手架
# 静默装进目标项目; 新增 skill 必须显式登记在此(与 CLAUDE.md/AGENTS.md 的
# 技能表保持同步)。
INSTALLABLE_SKILLS=(
    "java-unit-test-generator"
    "batch-unit-test-generator"
    "sensitive-log-review"
    "sensors-analyze"
    "claude-review"
    "diff-review"
    "design-doc-writer"
    "knowledge-wiki"
    "code-skeleton-generator"
    "code-implementer"
    "function-bug-finder"
    "test-case-generator"
    "smoke-tester"
    "release-prep"
    "req-planner"
    "perf-security-review"
    "bug-debugger"
    "ask-ping"
    "improve-codebase-architecture"
    "retro"
    "pr"
)

# ── 按 allowlist 发现本仓库的可安装 skill ────────────────────────
discover_skills() {
    local skills=()
    local name
    for name in "${INSTALLABLE_SKILLS[@]}"; do
        [ -f "$SKILLS_DIR/$name/SKILL.md" ] || {
            echo "警告: allowlist 中的 $name 缺少 SKILL.md, 跳过" >&2
            continue
        }
        skills+=("$name")
    done
    # set -u 下空数组裸展开会误报 unbound(bash<4.4)
    echo ${skills[@]+"${skills[@]}"}
}

# ── 解析工具入参，返回选中的工具列表 ──────────────────────────────
parse_tools_arg() {
    local arg="$1"
    if [[ "$arg" == "all" ]]; then
        echo "${TOOLS[*]}"
        return
    fi
    # 逗号分隔或空格分隔
    local selected=()
    IFS=', ' read -ra parts <<< "$arg"
    for part in "${parts[@]}"; do
        part="$(echo "$part" | xargs)" # trim
        local found=false
        for t in "${TOOLS[@]}"; do
            if [[ "$t" == "$part" ]]; then
                found=true
                selected+=("$t")
                break
            fi
        done
        if ! $found; then
            echo "错误: 未知工具 '$part'，可选值: ${TOOLS[*]}" >&2
            exit 1
        fi
    done
    # c6f6e36 同款 set -u 防护(bash<4.4 空数组裸展开误报 unbound)
    echo ${selected[@]+"${selected[@]}"}
}

# ── 交互式选择工具（支持多选） ──────────────────────────────────────
# 菜单提示输出到 stderr，仅最终结果输出到 stdout（供命令替换捕获）
prompt_tools() {
    echo "" >&2
    echo "请选择要安装的目标工具：" >&2
    echo "  1) all        — 全部" >&2
    for i in "${!TOOLS[@]}"; do
        echo "  $((i+2))) ${TOOLS[$i]}" >&2
    done
    echo "" >&2
    read -rp "输入编号，多个用空格分隔（如 1 或 2 3）: " choice </dev/tty
    if [[ -z "$choice" ]]; then
        echo "错误: 未选择任何工具" >&2
        exit 1
    fi
    # 如果选了 all
    if [[ "$choice" == "1" ]] || [[ "$choice" == "all" ]]; then
        echo "${TOOLS[*]}"
        return
    fi
    local selected=()
    IFS=', ' read -ra nums <<< "$choice"
    for num in "${nums[@]}"; do
        num="$(echo "$num" | xargs)"
        if [[ "$num" =~ ^[0-9]+$ ]] && (( num >= 2 && num <= ${#TOOLS[@]}+1 )); then
            selected+=("${TOOLS[$((num-2))]}")
        else
            echo "警告: 忽略无效选项 '$num'" >&2
        fi
    done
    if [[ ${#selected[@]} -eq 0 ]]; then
        echo "错误: 未选择任何有效工具" >&2
        exit 1
    fi
    echo "${selected[@]}"
}

# ── 交互式选择 skill（支持多选） ──────────────────────────────────
# 菜单提示输出到 stderr，仅最终结果输出到 stdout（供命令替换捕获）
prompt_skills() {
    local skills=("$@")
    echo "" >&2
    echo "请选择要安装的 skill：" >&2
    echo "  1) all — 全部" >&2
    for i in "${!skills[@]}"; do
        echo "  $((i+2))) ${skills[$i]}" >&2
    done
    echo "" >&2
    read -rp "输入编号，多个用空格分隔（如 1 或 2 3）: " choice </dev/tty
    if [[ -z "$choice" ]]; then
        echo "错误: 未选择任何 skill" >&2
        exit 1
    fi
    if [[ "$choice" == "1" ]] || [[ "$choice" == "all" ]]; then
        echo "${skills[@]}"
        return
    fi
    local selected=()
    IFS=', ' read -ra nums <<< "$choice"
    for num in "${nums[@]}"; do
        num="$(echo "$num" | xargs)"
        if [[ "$num" =~ ^[0-9]+$ ]] && (( num >= 2 && num <= ${#skills[@]}+1 )); then
            selected+=("${skills[$((num-2))]}")
        else
            echo "警告: 忽略无效选项 '$num'" >&2
        fi
    done
    if [[ ${#selected[@]} -eq 0 ]]; then
        echo "错误: 未选择任何有效 skill" >&2
        exit 1
    fi
    echo "${selected[@]}"
}

# ── 删除 .md 文件中第一个出现的 `tools: .*` 行 ──────────────────────
remove_first_tools_line() {
    local file="$1"
    [ -f "$file" ] || return 0
    # 仅删除第一个匹配行（兼容 macOS 和 Linux）
    # GNU sed 支持 0,addr 范围；macOS sed 不支持，使用 perl 替代
    if sed --version &>/dev/null; then
        sed -i '0,/^tools: .*/{/^tools: .*/d}' "$file"
    else
        perl -i -ne 'print unless !$done && /^tools: .*/ && ($done = 1)' "$file"
    fi
}

# ── 按工具解析目标 skills / agents 目录 ─────────────────────────────
tool_skills_dir() {
    local tool="$1" project_dir="$2"
    if [[ "$tool" == "codex" ]]; then
        echo "$project_dir/.agents/skills"
    else
        echo "$project_dir/.$tool/skills"
    fi
}

tool_agents_dir() {
    local tool="$1" project_dir="$2"
    echo "$project_dir/.$tool/agents"
}

# ── 覆盖策略判定（INSTALL_OVERWRITE=ask|yes|no） ────────────────────
should_overwrite() {
    local prompt="$1"
    case "${INSTALL_OVERWRITE:-ask}" in
        yes|y|Y|1|true) return 0 ;;
        no|n|N|0|false) return 1 ;;
    esac
    local ans=""
    # 无 tty（CI/脚本调用）时 read 失败不致命：默认不覆盖，走跳过路径（F20）
    read -rp "$prompt" ans </dev/tty || true
    [[ "$ans" == "y" || "$ans" == "Y" ]]
}

# ── 安装单个 skill 到指定工具的目录 ──────────────────────────────────
install_skill() {
    local skill_name="$1"
    local tool="$2"
    local project_dir="$3"
    local need_strip_tools="$4" # true/false

    local src="$SKILLS_DIR/$skill_name"
    local target_base
    target_base="$(tool_skills_dir "$tool" "$project_dir")"
    local target="$target_base/$skill_name"

    # 检查源目录是否存在
    if [[ ! -d "$src" ]]; then
        echo "  警告: skill 目录不存在 '$src'，跳过" >&2
        return
    fi

    # 检查目标是否已存在同名 skill
    if [[ -d "$target" ]]; then
        if ! should_overwrite "  目标已存在 '$target'，是否覆盖？(y/N): "; then
            echo "  跳过 $skill_name（已存在）"
            return
        fi
        rm -rf "$target"
    fi

    # 预排除复制(F49): 排除树自始至终不落盘 —— cp -r 先全量写入再删除是
    # 双倍 I/O(NFS/慢盘上可感), 且每个新运行时目录在 denylist 补丁之前都会
    # 先泄漏进目标项目。tar 双侧 --exclude 模式匹配任意路径分量上的同名
    # 文件/目录, 与原 find -name 语义一致(无 xargs 拆路径风险, c007 类不复发)。
    # （tests 缓存与 docs 仓库内文档；.pwiki/.repowise/.claude 是运行态与
    # 本地配置；问题.txt/trigger-eval.json 是 skill 根开发残留 —— F22）
    local excluded=(tests __pycache__ .pytest_cache docs .pwiki .repowise .claude
        test.log 问题.txt trigger-eval.json)
    local excl_args=()
    local name
    for name in "${excluded[@]}"; do
        excl_args+=(--exclude "$name")
    done
    mkdir -p "$target"
    tar -C "$src" -cf - "${excl_args[@]}" . | tar -C "$target" -xf -
    # tests/ 已被排除，若技能携带离线 vendor/，顺带剔除仅用于跑 tests/ 的测试 wheel，仅保留运行时依赖 wheel
    if [[ -d "$target/vendor" ]]; then
        rm -f "$target/vendor"/pytest-*.whl \
              "$target/vendor"/pluggy-*.whl \
              "$target/vendor"/iniconfig-*.whl \
              "$target/vendor"/packaging-*.whl \
              "$target/vendor"/pygments-*.whl \
              "$target/vendor"/colorama-*.whl \
              "$target/vendor"/exceptiongroup-*.whl
    fi
    echo "  已复制 $skill_name -> $target"

    # workflows/ 只有带 Workflow 工具的宿主（claude）用得上
    if [[ "$tool" != "claude" ]]; then
        rm -rf "$target/workflows"
    fi

    # 如果不是 qoder/qwen，删除 SKILL.md 中第一个 tools: 行
    if $need_strip_tools; then
        local skill_md="$target/SKILL.md"
        if [[ -f "$skill_md" ]]; then
            remove_first_tools_line "$skill_md"
            echo "  已移除 $skill_md 中的 tools 行"
        fi
    fi

    # 处理 agents 目录（如果存在）——平铺进共享的 .<tool>/agents/，同名覆盖前先询问
    local agents_src="$src/agents"
    if [[ -d "$agents_src" ]]; then
        local agents_target
        agents_target="$(tool_agents_dir "$tool" "$project_dir")"
        mkdir -p "$agents_target"
        local md_file agent_file stripped_any=false
        for md_file in "$agents_src"/*.md; do
            [[ -f "$md_file" ]] || continue
            agent_file="$agents_target/$(basename "$md_file")"
            if [[ -f "$agent_file" ]]; then
                if ! should_overwrite "  agents 已存在 '$(basename "$md_file")'，是否覆盖？(y/N): "; then
                    echo "  跳过 $(basename "$md_file")（已存在）"
                    continue
                fi
            fi
            cp "$md_file" "$agent_file"
            # 仅 opencode 删除本次 cp 过去的 agent 文件的第一个 tools: 行
            # （claude/qwen/qoder 的 agent frontmatter 支持 tools，保留作为硬限制）
            # F02: 只处理上面 cp 过去的文件——共享 agents/ 目录里还有用户自己的
            # agent, 旧实现对整个目录 find 会把它们的 tools 白名单一并剥掉
            if [[ "$tool" == "opencode" ]]; then
                remove_first_tools_line "$agent_file"
                stripped_any=true
            fi
        done
        echo "  已复制 agents -> $agents_target"
        if $stripped_any; then
            echo "  已移除本次安装的 agents/*.md 中的 tools 行"
        fi
    fi
}

# ══════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════

# 第一步：确定要安装的工具
# F19: 先落变量再解析——命令替换里 parse_tools_arg 对未知工具的 exit 1
# 会带着 set -e 终止脚本(报错文案由子 shell 直接打到 stderr); 而空/纯空白
# 入参解析出空列表时在此显式报错, 不再静默"什么都没装还打印安装完成"
selected_tools=()
if [[ $# -ge 1 ]]; then
    tools_raw="$(parse_tools_arg "$1")"
    if [[ -z "$tools_raw" ]]; then
        echo "错误: 未从入参 '$1' 解析出任何工具，可选值: ${TOOLS[*]}" >&2
        exit 1
    fi
    read -ra selected_tools <<< "$tools_raw"
else
    tools_raw="$(prompt_tools)"
    if [[ -z "$tools_raw" ]]; then
        echo "错误: 未选择任何工具" >&2
        exit 1
    fi
    read -ra selected_tools <<< "$tools_raw"
fi

# 第二步：选择要安装的 skill
all_skills=()
read -ra all_skills <<< "$(discover_skills)"

if [[ ${#all_skills[@]} -eq 0 ]]; then
    echo "错误: 在 '$SKILLS_DIR' 中未找到任何含 SKILL.md 的 skill 目录" >&2
    exit 1
fi

selected_skills=()
if [[ $# -ge 2 ]]; then
    # 第二个参数指定 skill（可选）；空入参报错而非静默空跑（F19 同类）
    IFS=', ' read -ra selected_skills <<< "$2"
    if [[ ${#selected_skills[@]} -eq 0 ]]; then
        echo "错误: 未从入参 '$2' 解析出任何 skill，可选值: ${all_skills[*]}" >&2
        exit 1
    fi
else
    skills_raw="$(prompt_skills "${all_skills[@]}")"
    if [[ -z "$skills_raw" ]]; then
        echo "错误: 未选择任何 skill" >&2
        exit 1
    fi
    read -ra selected_skills <<< "$skills_raw"
fi
# 入参指定的 skill 必须真实存在——否则只会逐个"目录不存在,跳过"后照样成功
for skill in "${selected_skills[@]}"; do
    if [[ ! -f "$SKILLS_DIR/$skill/SKILL.md" ]]; then
        echo "错误: 未知 skill '$skill'，可选值: ${all_skills[*]}" >&2
        exit 1
    fi
done

# 第三步：询问项目目录
echo ""
if [[ $# -ge 3 ]]; then
    project_dir="$3"
else
    read -rp "请输入项目目录路径: " project_dir
fi

# 验证项目目录
if [[ -z "$project_dir" ]]; then
    echo "错误: 项目目录不能为空" >&2
    exit 1
fi

# 支持 ~ 展开
project_dir="${project_dir/#\~/$HOME}"

if [[ ! -d "$project_dir" ]]; then
    # 无 tty（CI/脚本调用）时 read 失败不致命：默认不创建，走取消路径（F20 同族）
    create_dir=""
    read -rp "目录 '$project_dir' 不存在，是否创建？(y/N): " create_dir || true
    if [[ "$create_dir" == "y" || "$create_dir" == "Y" ]]; then
        mkdir -p "$project_dir"
    else
        echo "已取消" >&2
        exit 1
    fi
fi

# 转为绝对路径
project_dir="$(cd "$project_dir" && pwd)"

# 第四步：执行安装
echo ""
echo "═══════════════════════════════════════════════════"
echo " 工具: ${selected_tools[*]}"
echo " Skills: ${selected_skills[*]}"
echo " 项目目录: $project_dir"
echo "═══════════════════════════════════════════════════"
echo ""

for tool in "${selected_tools[@]}"; do
    # qoder 和 qwen 保留 tools 行；claude / opencode / codex / grok 需要删除
    need_strip=true
    if [[ "$tool" == "qoder" || "$tool" == "qwen" ]]; then
        need_strip=false
    fi

    if [[ "$tool" == "codex" ]]; then
        echo "▶ 安装到 .agents/skills/ & .codex/agents/ (codex) ..."
    else
        echo "▶ 安装到 .$tool/ ..."
    fi
    for skill in "${selected_skills[@]}"; do
        install_skill "$skill" "$tool" "$project_dir" "$need_strip"
    done
    echo ""
done

echo "✅ 安装完成！"
