#!/usr/bin/env bash
# setup.sh — ping-skills 一键交互式安装与配置向导（参考 Hermes 安装脚本风格）
#
# 覆盖：
#   1) env-check    运行环境与 6 款编程 Agent 体检（仅检查，不改动）
#   2) cli-tools    CLI 工具与技能运行时依赖安装（公网优先，内网自动降级离线包）
#   3) skills       安装 ping-skills 到目标项目（透传 ./install.sh）
#   4) agent-config 6 款编程 Agent 自动配置 MCP / Hook / Plugin（claude/qwen/opencode/codex/grok/qoder）
#   5) git-ci-hooks 本地 Git Hooks（post-commit/pre-push）与 GitHub/GitLab CI 门禁模板
#   6) summary      汇总报告、PATH 接线与自检命令
#
# 阶段协议（对齐 Hermes）：
#   --manifest                 打印 JSON 阶段清单
#   --stage NAME               单独运行指定阶段
#   --project DIR              目标项目目录
#   --agents LIST              逗号分隔：claude,qwen,opencode,codex,grok,qoder 或 all
#   --scope user|project       Agent 配置作用域（默认交互询问；非交互默认 user）
#   --offline                  强制仅使用离线包（不联网）
#   --offline-dir DIR          指定离线包目录（默认自动探测 ./dist/offline-bundle 或 ./offline-bundle）
#   --non-interactive / -y     非交互模式，按安全默认值执行
#   --dry-run                  预览将修改的配置，不落盘
#   --force                    强制重装已存在的 CLI 工具
#   --verbose                  完整透传子命令输出

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
SKILLS_DIR="$SCRIPT_DIR/skills"
HELPER_PY="$SCRIPT_DIR/scripts/setup-helper.py"
INSTALL_SH="$SCRIPT_DIR/install.sh"

ALL_AGENTS=("claude" "qwen" "opencode" "codex" "grok" "qoder")

# ── 运行参数（可通过 CLI / 环境变量覆盖） ─────────────────────────
STAGE=""
WANT_MANIFEST=false
NON_INTERACTIVE=false
DRY_RUN=false
FORCE_INSTALL=false
VERBOSE=false
OFFLINE_ONLY=false
OFFLINE_DIR="${PING_SKILLS_OFFLINE_DIR:-}"
PROJECT_DIR=""
AGENTS_ARG=""
SCOPE_ARG=""
SETUP_LOG="${XDG_CACHE_HOME:-$HOME/.cache}/ping-skills/setup.log"
export SETUP_RUN_STAMP="${SETUP_RUN_STAMP:-$(date +%Y%m%d-%H%M%S)}"

# 运行期收集的状态（供跨阶段传递与最终汇总）
DETECTED_AGENTS=()
SELECTED_AGENTS=()
CONFIG_SCOPE=""
REPO_IS_GIT=false
REPO_HOST="other"
REPO_STACKS=""
NETWORK_ONLINE="unknown"
INSTALLED_ITEMS=()
CONFIGURED_ITEMS=()
SKIPPED_ITEMS=()
WARNINGS=()

# ── 颜色与日志（对齐 Hermes：仅 TTY 启色，尊重 NO_COLOR） ────────────
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RED=$'\033[0;31m' C_GREEN=$'\033[0;32m' C_YELLOW=$'\033[0;33m'
    C_CYAN=$'\033[0;36m' C_MAGENTA=$'\033[0;35m' C_BOLD=$'\033[1m'
    C_DIM=$'\033[2m' C_NC=$'\033[0m'
else
    C_RED="" C_GREEN="" C_YELLOW="" C_CYAN="" C_MAGENTA="" C_BOLD="" C_DIM="" C_NC=""
fi

log()         { printf '%s→%s %s\n' "$C_CYAN" "$C_NC" "$1"; }
log_success() { printf '%s✓%s %s\n' "$C_GREEN" "$C_NC" "$1"; }
log_warn()    { printf '%s⚠%s %s\n' "$C_YELLOW" "$C_NC" "$1"; WARNINGS+=("$1"); }
log_error()   { printf '%s✗%s %s\n' "$C_RED" "$C_NC" "$1" >&2; }
section()     { printf '\n%s%s── %s ──%s\n' "$C_BOLD" "$C_CYAN" "$1" "$C_NC"; }

print_banner() {
    printf '\n%s%s' "$C_MAGENTA" "$C_BOLD"
    printf '%s\n' "┌─────────────────────────────────────────────────────────────┐"
    printf '%s\n' "│             ✦ ping-skills Setup & Config Wizard             │"
    printf '%s\n' "├─────────────────────────────────────────────────────────────┤"
    printf '%s\n' "│  环境体检 · CLI 安装 · 技能部署 · 6-Agent MCP/Hook · Git/CI │"
    printf '%s\n' "└─────────────────────────────────────────────────────────────┘"
    printf '%s\n' "$C_NC"
}

usage() {
    cat <<'EOF'
Usage: ./setup.sh [options]

选项:
  --manifest                 打印 JSON 阶段清单并退出
  --stage NAME               仅运行单个阶段 (env-check|cli-tools|skills|agent-config|git-ci-hooks|summary)
  --project DIR              目标业务项目目录
  --agents LIST              目标 Agent（逗号分隔 claude,qwen,opencode,codex,grok,qoder 或 all）
  --scope user|project       Agent MCP/Hook 配置作用域（默认交互询问；非交互默认 user）
  --offline                  纯离线模式（不联网，直接从离线包安装）
  --offline-dir DIR          指定离线包目录（默认自动探测 ./dist/offline-bundle 或 ./offline-bundle）
  -y, --non-interactive      非交互模式（按安全默认值执行）
  --dry-run                  演练模式：只打印计划，不写入配置文件或执行安装
  --force                    已安装的 CLI 工具也强制重装
  --verbose                  完整打印子命令输出
  -h, --help                 显示帮助

镜像环境变量（公网优先模式自动生效）:
  PIP_INDEX_URL              自定义 PyPI 源（如公司私服或清华源）
  NPM_CONFIG_REGISTRY        自定义 npm 源（如 npmmirror / 公司私服）
  GITHUB_PROXY               GitHub 下载代理前缀（如 https://gh-proxy.com/）
  PING_SKILLS_OFFLINE_DIR    默认离线包目录
EOF
}

parse_args() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --stage|--project|--agents|--scope|--offline-dir)
                if [ $# -lt 2 ] || [ -z "$2" ] || [[ "$2" == -* ]]; then
                    log_error "$1 需要一个参数值"
                    exit 2
                fi
                case "$1" in
                    --stage) STAGE="$2" ;;
                    --project) PROJECT_DIR="$2" ;;
                    --agents) AGENTS_ARG="$2" ;;
                    --scope) SCOPE_ARG="$2" ;;
                    --offline-dir) OFFLINE_DIR="$2" ;;
                esac
                shift 2 ;;
            --manifest) WANT_MANIFEST=true; shift ;;
            --non-interactive|-y) NON_INTERACTIVE=true; shift ;;
            --dry-run) DRY_RUN=true; shift ;;
            --force) FORCE_INSTALL=true; shift ;;
            --offline) OFFLINE_ONLY=true; shift ;;
            --verbose) VERBOSE=true; shift ;;
            -h|--help) usage; exit 0 ;;
            *) log_error "未知参数: $1（使用 --help 查看用法）"; exit 2 ;;
        esac
    done
    if [ -n "$SCOPE_ARG" ] && [ "$SCOPE_ARG" != "user" ] && [ "$SCOPE_ARG" != "project" ]; then
        log_error "--scope 仅支持 user 或 project，收到: $SCOPE_ARG"
        exit 2
    fi
}

# ── 阶段清单（与主阶梯单一数据源） ──────────────────────────────────
stage_names() {
    printf '%s\n' env-check cli-tools skills agent-config git-ci-hooks summary
}

stage_record() {
    case "$1" in
        env-check)    echo "运行环境与 Agent 体检|check|false" ;;
        cli-tools)    echo "CLI 工具与技能运行时依赖安装|runtime|true" ;;
        skills)       echo "安装 ping-skills 到目标项目|skills|true" ;;
        agent-config) echo "配置 6 款编程 Agent (MCP / Hook / Plugin)|configuration|true" ;;
        git-ci-hooks) echo "配置本地 Git Hooks 与 GitHub/GitLab CI|ci|true" ;;
        summary)      echo "汇总与自检建议|summary|false" ;;
    esac
}

emit_manifest() {
    printf '%s' '{"protocol_version":1,"stages":['
    local sep="" s title cat needs
    for s in $(stage_names); do
        IFS='|' read -r title cat needs <<< "$(stage_record "$s")"
        printf '%s{"name":"%s","title":"%s","category":"%s","needs_user_input":%s}' \
            "$sep" "$s" "$title" "$cat" "$needs"
        sep=","
    done
    printf '%s\n' ']}'
}

# ── 终端探测与 run_logged（对齐 Hermes） ───────────────────────────
has_terminal() { (: </dev/tty) 2>/dev/null; }

is_interactive() {
    [ "$NON_INTERACTIVE" = false ] && has_terminal
}

quiet_output() {
    [ "$VERBOSE" = true ] && return 1
    [ -n "${CI:-}" ] && return 1
    [ -t 1 ]
}

status_line() {
    local text="  $1" width=$(( $2 - 1 ))
    [ "${#text}" -le "$width" ] || text="${text:0:width}"
    printf '\r\033[K%s%s%s' "$C_DIM" "$text" "$C_NC"
}

run_logged() {
    local may_fail=false
    if [ "${1:-}" = "--may-fail" ]; then may_fail=true; shift; fi
    local label="$1"; shift
    if [ "$DRY_RUN" = true ]; then
        log "[dry-run] $label → $*"
        return 0
    fi
    if ! quiet_output || ! { mkdir -p "${SETUP_LOG%/*}" && : >> "$SETUP_LOG"; } 2>/dev/null; then
        log "$label"
        "$@"
        return $?
    fi
    local start cols rc line shown
    start=$(( $(wc -l < "$SETUP_LOG") + 1 ))
    cols="$(tput cols 2>/dev/null)" || cols=80
    [ "${cols:-0}" -gt 20 ] 2>/dev/null || cols=80
    printf '==> %s (%s)\n' "$label" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$SETUP_LOG"
    status_line "$label" "$cols"
    "$@" </dev/null 2>&1 | {
        while IFS= read -r line || [ -n "$line" ]; do
            line="${line%$'\r'}"
            printf '%s\n' "$line" >&3
            shown="${line##*$'\r'}"
            [ -z "$shown" ] || status_line "$label: $shown" "$cols"
        done
    } 3>>"$SETUP_LOG"
    rc=${PIPESTATUS[0]}
    printf '\r\033[K'
    if [ "$rc" -ne 0 ] && [ "$may_fail" = false ]; then
        log_error "$label 失败 (exit $rc)，最近输出："
        tail -n +"$(( start + 1 ))" "$SETUP_LOG" | tail -n 20 | sed 's/^/    /' >&2
        printf '    完整日志: %s\n' "$SETUP_LOG" >&2
    fi
    return "$rc"
}

# ── 交互式提示封装 ─────────────────────────────────────────────────
# $1 prompt, $2 default ("y" or "n") -> return 0 for yes, 1 for no
ask_yes_no() {
    local prompt="$1" default="${2:-y}" hint ans=""
    if ! is_interactive; then
        [ "$default" = "y" ] && return 0 || return 1
    fi
    [ "$default" = "y" ] && hint="Y/n" || hint="y/N"
    read -rp "  $prompt [$hint]: " ans </dev/tty || ans=""
    ans="${ans:-$default}"
    case "$ans" in
        y|Y|yes|YES) return 0 ;;
        *) return 1 ;;
    esac
}

# $1 prompt, $2 default -> prints answer on stdout
ask_input() {
    local prompt="$1" default="${2:-}" ans=""
    if ! is_interactive; then
        printf '%s' "$default"
        return 0
    fi
    if [ -n "$default" ]; then
        read -rp "  $prompt [默认: $default]: " ans </dev/tty || ans=""
    else
        read -rp "  $prompt: " ans </dev/tty || ans=""
    fi
    printf '%s' "${ans:-$default}"
}

# 多选菜单：ask_multi_select TITLE DEFAULT_CSV ITEM1 ITEM2 ...
# 每项格式为 "key|label"，选中结果按空格输出到 stdout（空串表示跳过）
ask_multi_select() {
    local title="$1" default_csv="$2"
    shift 2
    local items=("$@")
    local keys=() labels=() item k l i
    for item in "${items[@]}"; do
        k="${item%%|*}"
        l="${item#*|}"
        keys+=("$k")
        labels+=("$l")
    done

    if ! is_interactive; then
        if [ "$default_csv" = "all" ]; then
            printf '%s' "${keys[*]}"
        elif [ "$default_csv" = "none" ] || [ -z "$default_csv" ]; then
            printf ''
        else
            printf '%s' "${default_csv//,/ }"
        fi
        return 0
    fi

    printf '\n%s%s%s\n' "$C_BOLD" "$title" "$C_NC" >&2
    printf '  0) none — 跳过本项\n' >&2
    printf '  a) all  — 全部\n' >&2
    for i in "${!keys[@]}"; do
        printf '  %d) %s\n' "$((i + 1))" "${labels[$i]}" >&2
    done
    local hint="回车=默认(${default_csv:-none})，多个用空格或逗号分隔"
    local choice=""
    read -rp "  请选择 [$hint]: " choice </dev/tty || choice=""
    choice="$(printf '%s' "$choice" | xargs)"

    if [ -z "$choice" ]; then
        if [ "$default_csv" = "all" ]; then
            printf '%s' "${keys[*]}"
        elif [ "$default_csv" = "none" ] || [ -z "$default_csv" ]; then
            printf ''
        else
            printf '%s' "${default_csv//,/ }"
        fi
        return 0
    fi
    if [ "$choice" = "0" ] || [ "$choice" = "none" ]; then
        printf ''
        return 0
    fi
    if [ "$choice" = "a" ] || [ "$choice" = "all" ]; then
        printf '%s' "${keys[*]}"
        return 0
    fi

    local picked=() tok
    IFS=', ' read -ra _toks <<< "$choice"
    for tok in ${_toks[@]+"${_toks[@]}"}; do
        if [[ "$tok" =~ ^[0-9]+$ ]] && (( tok >= 1 && tok <= ${#keys[@]} )); then
            picked+=("${keys[$((tok - 1))]}")
        else
            # 也允许直接输入 key 名
            for k in "${keys[@]}"; do
                if [ "$tok" = "$k" ]; then
                    picked+=("$k")
                    break
                fi
            done
        fi
    done
    printf '%s' "${picked[*]}"
}

# ── 离线包探测与校验 ────────────────────────────────────────────────
resolve_offline_dir() {
    if [ -n "$OFFLINE_DIR" ]; then
        OFFLINE_DIR="${OFFLINE_DIR/#\~/$HOME}"
        [ -d "$OFFLINE_DIR" ] && OFFLINE_DIR="$(cd "$OFFLINE_DIR" && pwd)"
        return 0
    fi
    local cand
    for cand in "$SCRIPT_DIR/dist/offline-bundle" "$SCRIPT_DIR/offline-bundle"; do
        if [ -f "$cand/manifest.json" ]; then
            OFFLINE_DIR="$cand"
            return 0
        fi
    done
}

has_offline_pkg() {
    local pkg="$1"
    [ -n "$OFFLINE_DIR" ] && [ -f "$OFFLINE_DIR/manifest.json" ] || return 1
    python3 "$HELPER_PY" verify-offline "$OFFLINE_DIR" --pkg "$pkg" >/dev/null 2>&1
}

offline_pkg_field() {
    local pkg="$1" field="$2"
    python3 -c '
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
v = (d.get("packages") or {}).get(sys.argv[2], {}).get(sys.argv[3], "")
print("" if v is None else v)
' "$OFFLINE_DIR/manifest.json" "$pkg" "$field" 2>/dev/null
}

check_network() {
    if [ "$OFFLINE_ONLY" = true ]; then
        NETWORK_ONLINE="offline"
        return 0
    fi
    if ! command -v curl >/dev/null 2>&1; then
        NETWORK_ONLINE="no"
        return 0
    fi
    if curl -fsSIL --connect-timeout 3 --max-time 5 "${NPM_CONFIG_REGISTRY:-https://registry.npmjs.org}" >/dev/null 2>&1 \
        || curl -fsSIL --connect-timeout 3 --max-time 5 "${PIP_INDEX_URL:-https://pypi.org/simple}" >/dev/null 2>&1; then
        NETWORK_ONLINE="yes"
    else
        NETWORK_ONLINE="no"
    fi
}

# ── PATH 接线（对齐 Hermes wire_shell_path，幂等） ──────────────────
SHELL_PATH_LINE='case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
SHELL_PATH_RE='^[[:space:]]*([^#[:space:]].*)?PATH=.*\.local/bin'

append_shell_path() {
    local rc="$1" line="$2" pattern="$3"
    if [ -f "$rc" ] && grep -E "$pattern" "$rc" >/dev/null 2>&1; then
        return 0
    fi
    if [ "$DRY_RUN" = true ]; then
        log "[dry-run] 追加 ~/.local/bin 到 $rc"
        return 0
    fi
    mkdir -p "$(dirname "$rc")"
    printf '\n# ping-skills CLI PATH\n%s\n' "$line" >> "$rc" || return 1
    log_success "已将 ~/.local/bin 写入 $rc"
}

wire_shell_path() {
    mkdir -p "$HOME/.local/bin"
    case ":$PATH:" in
        *":$HOME/.local/bin:"*) ;;
        *) export PATH="$HOME/.local/bin:$PATH" ;;
    esac
    local sh_name="${SHELL:-/bin/bash}"
    sh_name="${sh_name##*/}"
    case "$sh_name" in
        zsh)  append_shell_path "$HOME/.zshrc" "$SHELL_PATH_LINE" "$SHELL_PATH_RE" || true ;;
        fish) append_shell_path "$HOME/.config/fish/config.fish" 'fish_add_path "$HOME/.local/bin"' '^[[:space:]]*fish_add_path.*\.local/bin' || true ;;
        *)    append_shell_path "$HOME/.bashrc" "$SHELL_PATH_LINE" "$SHELL_PATH_RE" || true ;;
    esac
}

# ── 版本辅助函数 ────────────────────────────────────────────────────
ver_ge() {
    # $1 current (e.g. 3.12.1), $2 min (e.g. 3.9)
    python3 -c '
import re, sys
def parse(s): return tuple(int(x) for x in re.findall(r"\d+", s)[:3])
sys.exit(0 if parse(sys.argv[1]) >= parse(sys.argv[2]) else 1)
' "$1" "$2" 2>/dev/null
}

normalize_project_dir() {
    if [ -z "$PROJECT_DIR" ]; then return 0; fi
    PROJECT_DIR="${PROJECT_DIR/#\~/$HOME}"
    if [ -d "$PROJECT_DIR" ]; then
        PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"
    else
        log_warn "项目目录不存在: $PROJECT_DIR（将跳过项目级步骤）"
        PROJECT_DIR=""
        return 0
    fi
    local info
    if info="$(python3 "$HELPER_PY" detect-repo --repo "$PROJECT_DIR" 2>/dev/null)"; then
        REPO_IS_GIT="$(python3 -c 'import json,sys; print("true" if json.loads(sys.argv[1])["is_git"] else "false")' "$info")"
        REPO_HOST="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["host"])' "$info")"
        REPO_STACKS="$(python3 -c 'import json,sys; print(",".join(json.loads(sys.argv[1])["stacks"]))' "$info")"
    fi
}

parse_agents_arg() {
    SELECTED_AGENTS=()
    if [ -z "$AGENTS_ARG" ]; then
        SELECTED_AGENTS=(${DETECTED_AGENTS[@]+"${DETECTED_AGENTS[@]}"})
        return 0
    fi
    if [ "$AGENTS_ARG" = "all" ]; then
        SELECTED_AGENTS=("${ALL_AGENTS[@]}")
        return 0
    fi
    local part a ok
    IFS=', ' read -ra _parts <<< "$AGENTS_ARG"
    for part in ${_parts[@]+"${_parts[@]}"}; do
        ok=false
        for a in "${ALL_AGENTS[@]}"; do
            if [ "$a" = "$part" ]; then
                SELECTED_AGENTS+=("$a"); ok=true; break
            fi
        done
        if [ "$ok" = false ]; then
            log_error "未知 Agent '$part'，可选值: ${ALL_AGENTS[*]}"
            exit 2
        fi
    done
}

# ══════════════════════════════════════════════════════════════════
# 阶段 1: env-check — 运行环境与 6 款 Agent 体检（仅检查不改动）
# ══════════════════════════════════════════════════════════════════
_check_runtime_row() {
    local name="$1" cmd="$2" min_ver="$3" impact="$4" ver=""
    if ! command -v "$cmd" >/dev/null 2>&1; then
        printf '  %s✗%s %-10s %-18s %s\n' "$C_YELLOW" "$C_NC" "$name" "未安装" "影响: $impact"
        return 1
    fi
    case "$cmd" in
        java)    ver="$(java -version 2>&1 | head -n1 | sed -E 's/.*"([^"]+)".*/\1/')" ;;
        python3) ver="$(python3 --version 2>&1 | awk '{print $2}')" ;;
        node)    ver="$(node --version 2>&1 | sed 's/^v//')" ;;
        mvn)     ver="$(mvn --version 2>&1 | head -n1 | awk '{print $3}')" ;;
        git)     ver="$(git --version 2>&1 | awk '{print $3}')" ;;
        *)       ver="$("$cmd" --version 2>&1 | head -n1 | grep -Eo '[0-9]+\.[0-9]+(\.[0-9]+)?' | head -n1)" ;;
    esac
    ver="${ver:-已安装}"
    if [ -n "$min_ver" ] && [[ "$ver" =~ ^[0-9] ]] && ! ver_ge "$ver" "$min_ver"; then
        printf '  %s⚠%s %-10s %-18s %s\n' "$C_YELLOW" "$C_NC" "$name" "$ver (< $min_ver)" "建议升级，影响: $impact"
        return 1
    fi
    printf '  %s✓%s %-10s %-18s %s\n' "$C_GREEN" "$C_NC" "$name" "$ver" "$impact"
    return 0
}

stage_env_check() {
    section "阶段 1/6 · 运行环境与 Agent 体检（只读检查）"
    resolve_offline_dir
    check_network

    printf '\n%s基础运行时（仅检查，不自动安装）：%s\n' "$C_BOLD" "$C_NC"
    _check_runtime_row "git"     "git"     ""      "全技能版本与 diff 基线（必需）" || true
    _check_runtime_row "python3" "python3" "3.9"   "全部脚本型技能核心引擎（推荐 ≥ 3.11 零三方依赖）" || true
    _check_runtime_row "curl"    "curl"    ""      "公网下载工具" || true
    _check_runtime_row "java"    "java"    "21"    "sensitive-log-review / code-skeleton-generator (Checkstyle 13.7)" || true
    _check_runtime_row "mvn"     "mvn"     ""      "Java 单测与骨架编译（可选）" || true
    _check_runtime_row "node"    "node"    "22.22" "openwiki / ESLint 10 骨架规则（可选）" || true
    _check_runtime_row "npm"     "npm"     ""      "openwiki / ESLint 10 工具链（可选）" || true

    printf '\n%s6 款编程 Agent 探测（仅检查，不自动安装）：%s\n' "$C_BOLD" "$C_NC"
    DETECTED_AGENTS=()
    local a v cfg_hint
    for a in "${ALL_AGENTS[@]}"; do
        if command -v "$a" >/dev/null 2>&1; then
            v="$("$a" --version 2>/dev/null | head -n1 | cut -c1-40)"
            DETECTED_AGENTS+=("$a")
            printf '  %s✓%s %-10s %s\n' "$C_GREEN" "$C_NC" "$a" "${v:-已安装}"
        else
            cfg_hint=""
            case "$a" in
                claude)   [ -d "$HOME/.claude" ] && cfg_hint="（存在 ~/.claude 目录）" ;;
                qwen)     [ -d "$HOME/.qwen" ] && cfg_hint="（存在 ~/.qwen 目录）" ;;
                opencode) [ -d "$HOME/.config/opencode" ] && cfg_hint="（存在 ~/.config/opencode）" ;;
                codex)    [ -d "$HOME/.codex" ] && cfg_hint="（存在 ~/.codex 目录）" ;;
                grok)     [ -d "$HOME/.grok" ] && cfg_hint="（存在 ~/.grok 目录）" ;;
                qoder)    [ -d "$HOME/.qoder" ] && cfg_hint="（存在 ~/.qoder 目录）" ;;
            esac
            printf '  %s-%s %-10s 未在 PATH 检出 %s\n' "$C_DIM" "$C_NC" "$a" "$cfg_hint"
        fi
    done

    printf '\n%s网络与离线包状态：%s\n' "$C_BOLD" "$C_NC"
    if [ "$OFFLINE_ONLY" = true ]; then
        log "模式：纯离线（--offline）"
    elif [ "$NETWORK_ONLINE" = "yes" ]; then
        log_success "公网连通：正常（公网优先，失败自动降级离线包）"
    else
        log_warn "公网不可达或受限：将自动降级使用离线包"
    fi
    if [ -n "$OFFLINE_DIR" ] && [ -f "$OFFLINE_DIR/manifest.json" ]; then
        log_success "已发现离线包：$OFFLINE_DIR"
    else
        log "未发现本地离线包（可在联网机运行 ./scripts/pack-offline.sh 构建 dist/offline-bundle/）"
    fi

    if [ -z "$PROJECT_DIR" ] && is_interactive; then
        printf '\n'
        PROJECT_DIR="$(ask_input "请输入要配置的目标项目目录（留空则仅做本机全局工具与 Agent 配置）" "")"
    fi
    normalize_project_dir
    if [ -n "$PROJECT_DIR" ]; then
        log_success "目标项目：$PROJECT_DIR（git=$REPO_IS_GIT, host=$REPO_HOST, stacks=${REPO_STACKS:-unknown}）"
    fi
}

# ══════════════════════════════════════════════════════════════════
# 阶段 2: cli-tools — CLI 工具与技能运行时依赖安装（公网优先 + 离线降级）
# ══════════════════════════════════════════════════════════════════
_extract_tar_verified() {
    local pkg="$1" dest="$2"
    if ! has_offline_pkg "$pkg"; then
        return 1
    fi
    local rel
    rel="$(offline_pkg_field "$pkg" file)"
    local archive="$OFFLINE_DIR/$rel"
    mkdir -p "$dest"
    run_logged "离线解包 $pkg → $dest" tar -o -xzf "$archive" -C "$dest"
}

_install_cli_utils() {
    if [ "$FORCE_INSTALL" = false ] && command -v uv >/dev/null 2>&1 && command -v rg >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
        log_success "uv / rg / jq 均已安装，跳过"
        SKIPPED_ITEMS+=("cli-utils(已存在)")
        return 0
    fi
    if [ "$OFFLINE_ONLY" = false ] && [ "$NETWORK_ONLINE" = "yes" ]; then
        if ! command -v uv >/dev/null 2>&1; then
            run_logged --may-fail "在线安装 uv" bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh' && {
                INSTALLED_ITEMS+=("uv(online)")
            } || true
        fi
    fi
    # 缺任一工具或离线模式时，尝试从离线包补齐
    if [ "$FORCE_INSTALL" = true ] || ! command -v uv >/dev/null 2>&1 || ! command -v rg >/dev/null 2>&1 || ! command -v jq >/dev/null 2>&1; then
        if _extract_tar_verified "cli-utils" "$HOME/.local"; then
            chmod +x "$HOME/.local/bin/uv" "$HOME/.local/bin/uvx" "$HOME/.local/bin/rg" "$HOME/.local/bin/jq" 2>/dev/null || true
            INSTALLED_ITEMS+=("cli-utils:uv/rg/jq(offline)")
            log_success "已从离线包安装 uv / rg / jq → ~/.local/bin/"
            return 0
        fi
        log_warn "uv/rg/jq 未完整安装（无离线包，请通过系统包管如 apt/brew 安装 ripgrep jq）"
    fi
}

_install_codegraph() {
    if [ "$FORCE_INSTALL" = false ] && command -v codegraph >/dev/null 2>&1; then
        log_success "codegraph 已安装 ($(codegraph --version 2>/dev/null | head -n1))，跳过"
        SKIPPED_ITEMS+=("codegraph(已存在)")
        return 0
    fi
    if [ "$OFFLINE_ONLY" = false ] && [ "$NETWORK_ONLINE" = "yes" ] && command -v npm >/dev/null 2>&1; then
        if run_logged --may-fail "在线安装 @colbymchenry/codegraph" npm install -g @colbymchenry/codegraph; then
            INSTALLED_ITEMS+=("codegraph(online)")
            log_success "codegraph 在线安装完成"
            return 0
        fi
        log_warn "codegraph 在线安装失败，尝试离线包降级..."
    fi
    if _extract_tar_verified "codegraph" "$HOME/.codegraph/versions"; then
        if [ "$DRY_RUN" = false ]; then
            local ver_dir
            ver_dir="$(find "$HOME/.codegraph/versions" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -n1)"
            if [ -n "$ver_dir" ] && [ -x "$ver_dir/bin/codegraph" ]; then
                ln -sfn "$ver_dir" "$HOME/.codegraph/current"
                mkdir -p "$HOME/.local/bin"
                ln -sfn "$ver_dir/bin/codegraph" "$HOME/.local/bin/codegraph"
            fi
        fi
        INSTALLED_ITEMS+=("codegraph(offline)")
        log_success "codegraph 离线安装完成 → ~/.local/bin/codegraph"
        return 0
    fi
    log_warn "codegraph 安装未完成：既无公网 npm 可用，也未找到有效离线包"
}

_install_openwiki() {
    if [ "$FORCE_INSTALL" = false ] && command -v openwiki >/dev/null 2>&1; then
        log_success "openwiki 已安装，跳过"
        SKIPPED_ITEMS+=("openwiki(已存在)")
        return 0
    fi
    if ! command -v node >/dev/null 2>&1; then
        log_warn "跳过 openwiki：未检测到 node（要求 Node >= 22.22）"
        SKIPPED_ITEMS+=("openwiki(缺Node)")
        return 0
    fi
    if [ "$OFFLINE_ONLY" = false ] && [ "$NETWORK_ONLINE" = "yes" ] && command -v npm >/dev/null 2>&1; then
        if run_logged --may-fail "在线安装 openwiki" npm install -g openwiki; then
            INSTALLED_ITEMS+=("openwiki(online)")
            log_success "openwiki 在线安装完成"
            return 0
        fi
        log_warn "openwiki 在线安装失败，尝试离线包降级..."
    fi
    if _extract_tar_verified "openwiki" "$HOME/.local/share/openwiki"; then
        if [ "$DRY_RUN" = false ]; then
            local node_bin cur_major pkg_major
            node_bin="$(command -v node)"
            cur_major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo "")"
            pkg_major="$(offline_pkg_field openwiki node_major)"
            if [ -n "$pkg_major" ] && [ -n "$cur_major" ] && [ "$cur_major" != "$pkg_major" ]; then
                log_warn "openwiki 离线包构建于 Node $pkg_major，当前为 Node $cur_major（如遇原生模块 ABI 报错请切换对应 Node 版本或设置 OPENWIKI_NODE）"
            fi
            mkdir -p "$HOME/.local/bin"
            cat > "$HOME/.local/bin/openwiki" <<EOF
#!/bin/sh
exec "\${OPENWIKI_NODE:-$node_bin}" "\$HOME/.local/share/openwiki/dist/cli/cli.js" "\$@"
EOF
            chmod +x "$HOME/.local/bin/openwiki"
        fi
        INSTALLED_ITEMS+=("openwiki(offline)")
        log_success "openwiki 离线安装完成 → ~/.local/bin/openwiki"
        return 0
    fi
    log_warn "openwiki 安装未完成：需要联网 npm 或有效离线包"
}

_install_graphify() {
    if [ "$FORCE_INSTALL" = false ] && command -v graphify >/dev/null 2>&1; then
        log_success "graphify 已安装 ($(graphify --version 2>/dev/null | head -n1))，跳过"
        SKIPPED_ITEMS+=("graphify(已存在)")
        return 0
    fi
    if [ "$OFFLINE_ONLY" = false ] && [ "$NETWORK_ONLINE" = "yes" ]; then
        if command -v uv >/dev/null 2>&1; then
            if run_logged --may-fail "在线安装 graphifyy[sql] (uv tool)" uv tool install --force "graphifyy[sql]"; then
                INSTALLED_ITEMS+=("graphify(online)")
                log_success "graphify 在线安装完成"
                return 0
            fi
        elif command -v python3 >/dev/null 2>&1; then
            if run_logged --may-fail "在线安装 graphifyy[sql] (pip)" python3 -m pip install --user "graphifyy[sql]"; then
                INSTALLED_ITEMS+=("graphify(online)")
                log_success "graphify 在线安装完成"
                return 0
            fi
        fi
        log_warn "graphify 在线安装失败，尝试离线包降级..."
    fi
    if has_offline_pkg "graphify"; then
        if [ "$DRY_RUN" = true ]; then
            log "[dry-run] 离线安装 graphifyy[sql] wheels"
            return 0
        fi
        local tmp_w
        tmp_w="$(mktemp -d)"
        if _extract_tar_verified "graphify" "$tmp_w"; then
            local ok=false
            if command -v uv >/dev/null 2>&1; then
                local py_bin
                py_bin="$(command -v python3 2>/dev/null || echo python3)"
                if run_logged --may-fail "离线安装 graphify (uv tool)" \
                    uv tool install --force --no-index --find-links "$tmp_w/wheels" --python "$py_bin" "graphifyy[sql]"; then
                    ok=true
                fi
            fi
            if [ "$ok" = false ] && command -v python3 >/dev/null 2>&1; then
                if run_logged --may-fail "离线安装 graphify (pip)" \
                    python3 -m pip install --no-index --find-links "$tmp_w/wheels" --user "graphifyy[sql]" \
                    || python3 -m pip install --no-index --find-links "$tmp_w/wheels" --user --break-system-packages "graphifyy[sql]"; then
                    ok=true
                fi
            fi
            rm -rf "$tmp_w"
            if [ "$ok" = true ]; then
                INSTALLED_ITEMS+=("graphify(offline)")
                log_success "graphify 离线安装完成"
                return 0
            fi
        else
            rm -rf "$tmp_w"
        fi
    fi
    log_warn "graphify 安装未完成：请检查网络或提供 graphify 离线 wheelhouse"
}

_install_sk_toolchain() {
    local sk_cache="${SK_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}}/code-skeleton-generator"
    local sk_py="$SKILLS_DIR/code-skeleton-generator/scripts/sk.py"
    if [ "$FORCE_INSTALL" = false ] && [ -f "$sk_cache/tools/archunit-1.5.1.jar" ] && [ -f "$sk_cache/node/.pinned" ]; then
        log_success "code-skeleton-generator 工具链已就绪 ($sk_cache)，跳过"
        SKIPPED_ITEMS+=("sk-toolchain(已存在)")
        return 0
    fi
    if [ "$OFFLINE_ONLY" = false ] && [ "$NETWORK_ONLINE" = "yes" ] && [ -f "$sk_py" ]; then
        if run_logged --may-fail "在线自举 code-skeleton-generator 工具链" python3 "$sk_py" tools --install --repo "${PROJECT_DIR:-$SCRIPT_DIR}"; then
            INSTALLED_ITEMS+=("sk-toolchain(online)")
            log_success "code-skeleton-generator 工具链安装完成"
            return 0
        fi
        log_warn "sk.py tools --install 失败，尝试离线包降级..."
    fi
    if _extract_tar_verified "sk-toolchain" "$sk_cache"; then
        INSTALLED_ITEMS+=("sk-toolchain(offline)")
        log_success "code-skeleton-generator 工具链离线解包完成 → $sk_cache"
        return 0
    fi
    log_warn "code-skeleton-generator 工具链未就绪（可稍后运行 python3 skills/code-skeleton-generator/scripts/sk.py tools --install）"
}

_install_release_prep_deps() {
    local rp_install="$SKILLS_DIR/release-prep/install.sh"
    [ -x "$rp_install" ] || [ -f "$rp_install" ] || return 0
    if run_logged --may-fail "安装 release-prep 仓内离线依赖" bash "$rp_install" --no-tests; then
        INSTALLED_ITEMS+=("release-prep-deps(bundled)")
        log_success "release-prep 离线依赖检查/安装完成"
    else
        log_warn "release-prep 离线依赖安装失败（Python >= 3.11 纯扫描仍可正常运行）"
    fi
}

_install_agent_browser() {
    if [ "$FORCE_INSTALL" = false ] && command -v agent-browser >/dev/null 2>&1; then
        log_success "agent-browser 已安装 ($(agent-browser --version 2>/dev/null | head -n1))，跳过"
        SKIPPED_ITEMS+=("agent-browser(已存在)")
        return 0
    fi
    if [ "$OFFLINE_ONLY" = false ] && [ "$NETWORK_ONLINE" = "yes" ] && command -v npm >/dev/null 2>&1; then
        if run_logged --may-fail "在线安装 agent-browser" npm install -g agent-browser; then
            INSTALLED_ITEMS+=("agent-browser(online)")
            log_success "agent-browser 在线安装完成"
            return 0
        fi
        log_warn "agent-browser 在线安装失败，尝试离线包降级..."
    fi
    if _extract_tar_verified "agent-browser" "$HOME/.local/opt/agent-browser"; then
        if [ "$DRY_RUN" = false ] && [ -x "$HOME/.local/opt/agent-browser/bin/agent-browser" ]; then
            mkdir -p "$HOME/.local/bin"
            ln -sfn "$HOME/.local/opt/agent-browser/bin/agent-browser" "$HOME/.local/bin/agent-browser"
        fi
        INSTALLED_ITEMS+=("agent-browser(offline)")
        log_success "agent-browser 离线安装完成 → ~/.local/bin/agent-browser（UI 冒烟可复用本机 Chrome）"
        return 0
    fi
    log_warn "agent-browser 未安装（纯 HTTP 冒烟不受影响，UI 冒烟可改用 playwright-mcp）"
}

_install_gh_glab() {
    local need_gh=false need_glab=false
    if [ "$FORCE_INSTALL" = true ] || ! command -v gh >/dev/null 2>&1; then need_gh=true; fi
    if [ "$FORCE_INSTALL" = true ] || ! command -v glab >/dev/null 2>&1; then need_glab=true; fi
    if [ "$need_gh" = false ] && [ "$need_glab" = false ]; then
        log_success "gh 与 glab 均已安装，跳过"
        SKIPPED_ITEMS+=("gh/glab(已存在)")
        return 0
    fi
    if [ "$need_gh" = true ]; then
        if _extract_tar_verified "gh" "$HOME/.local"; then
            chmod +x "$HOME/.local/bin/gh" 2>/dev/null || true
            INSTALLED_ITEMS+=("gh(offline)")
            log_success "gh 已安装 → ~/.local/bin/gh"
        else
            log_warn "gh 未安装且无离线包（请用系统包管安装 gh 或打包离线包）"
        fi
    fi
    if [ "$need_glab" = true ]; then
        if _extract_tar_verified "glab" "$HOME/.local"; then
            chmod +x "$HOME/.local/bin/glab" 2>/dev/null || true
            INSTALLED_ITEMS+=("glab(offline)")
            log_success "glab 已安装 → ~/.local/bin/glab"
        else
            log_warn "glab 未安装且无离线包（请用系统包管安装 glab 或打包离线包）"
        fi
    fi
}

stage_cli_tools() {
    section "阶段 2/6 · CLI 工具与技能运行时依赖安装"
    resolve_offline_dir
    [ "$NETWORK_ONLINE" = "unknown" ] && check_network
    wire_shell_path

    local picked
    picked="$(ask_multi_select \
        "请选择要安装/补齐的 CLI 工具与依赖（已安装项默认跳过，--force 可重装）：" \
        "cli-utils,codegraph,sk-toolchain,release-prep,agent-browser,gh-glab" \
        "cli-utils|uv + rg + jq（Python 工具安装器与脚本加速）" \
        "codegraph|codegraph（knowledge-wiki / 单测技能必需）" \
        "openwiki|openwiki（knowledge-wiki 叙事层，需 Node >= 22.22）" \
        "graphify|graphify（knowledge-wiki --map 图谱）" \
        "sk-toolchain|code-skeleton-generator 工具链（ArchUnit + slf4j + ESLint 10）" \
        "release-prep|release-prep 仓内离线依赖（tomli / openpyxl / python-docx）" \
        "agent-browser|agent-browser（smoke-tester UI 自动化 CLI）" \
        "gh-glab|gh + glab（GitHub / GitLab PR·MR 评论 CLI）")"

    if [ -z "$picked" ]; then
        log "已跳过 CLI 工具安装"
        return 0
    fi
    local item
    for item in $picked; do
        case "$item" in
            cli-utils)     _install_cli_utils ;;
            codegraph)     _install_codegraph ;;
            openwiki)      _install_openwiki ;;
            graphify)      _install_graphify ;;
            sk-toolchain)  _install_sk_toolchain ;;
            release-prep)  _install_release_prep_deps ;;
            agent-browser) _install_agent_browser ;;
            gh-glab)       _install_gh_glab ;;
        esac
    done
}

# ══════════════════════════════════════════════════════════════════
# 阶段 3: skills — 部署 ping-skills 到目标项目（透传 ./install.sh）
# ══════════════════════════════════════════════════════════════════
stage_skills() {
    section "阶段 3/6 · 部署 ping-skills 到目标项目"
    if [ -z "$PROJECT_DIR" ]; then
        log "未指定目标项目目录，跳过技能复制（稍后可随时运行 ./install.sh）"
        SKIPPED_ITEMS+=("skills(无目标项目)")
        return 0
    fi
    parse_agents_arg
    if [ "${#SELECTED_AGENTS[@]}" -eq 0 ]; then
        local def_a="claude"
        local picked_a
        picked_a="$(ask_multi_select "请选择要部署技能的目标 Agent：" "$def_a" \
            "claude|Claude Code (.claude/skills)" \
            "qwen|Qwen Code (.qwen/skills)" \
            "opencode|OpenCode (.opencode/skills)" \
            "codex|Codex CLI (.agents/skills + .codex/agents)" \
            "grok|Grok CLI (.grok/skills)" \
            "qoder|Qoder (.qoder/skills)")"
        read -ra SELECTED_AGENTS <<< "$picked_a"
    fi
    if [ "${#SELECTED_AGENTS[@]}" -eq 0 ]; then
        log "未选择任何 Agent，跳过技能复制"
        return 0
    fi

    local bundle="main15"
    local skills_csv=""
    if is_interactive; then
        printf '\n%s请选择技能组合：%s\n' "$C_BOLD" "$C_NC"
        printf '  1) 全部 15 个主推技能（推荐）\n'
        printf '  2) 轻量审查与发版包（diff-review, perf-security-review, sensitive-log-review, function-bug-finder, release-prep）\n'
        printf '  3) 测试与排障包（java/batch-unit-test-generator, test-case-generator, smoke-tester, bug-debugger）\n'
        printf '  4) 知识库 + 需求设计编码包（knowledge-wiki, req-planner, design-doc-writer, code-skeleton-generator, code-implementer）\n'
        printf '  5) 全部 17 个技能（含 claude-review, sensors-analyze）\n'
        printf '  0) 跳过本阶段\n'
        local pick=""
        read -rp "  请输入编号 [默认: 1]: " pick </dev/tty || pick=""
        case "${pick:-1}" in
            0) log "跳过技能部署"; return 0 ;;
            1) bundle="main15" ;;
            2) bundle="review" ;;
            3) bundle="test" ;;
            4) bundle="delivery" ;;
            5) bundle="all17" ;;
            *) bundle="main15" ;;
        esac
    fi

    case "$bundle" in
        main15)   skills_csv="knowledge-wiki,req-planner,design-doc-writer,code-skeleton-generator,code-implementer,java-unit-test-generator,batch-unit-test-generator,diff-review,function-bug-finder,perf-security-review,sensitive-log-review,test-case-generator,smoke-tester,bug-debugger,release-prep" ;;
        review)   skills_csv="diff-review,perf-security-review,sensitive-log-review,function-bug-finder,release-prep" ;;
        test)     skills_csv="java-unit-test-generator,batch-unit-test-generator,test-case-generator,smoke-tester,bug-debugger" ;;
        delivery) skills_csv="knowledge-wiki,req-planner,design-doc-writer,code-skeleton-generator,code-implementer" ;;
        all17)    skills_csv="java-unit-test-generator,batch-unit-test-generator,sensitive-log-review,sensors-analyze,claude-review,diff-review,design-doc-writer,knowledge-wiki,code-skeleton-generator,code-implementer,function-bug-finder,test-case-generator,smoke-tester,release-prep,req-planner,perf-security-review,bug-debugger" ;;
    esac

    local overwrite="no"
    if ask_yes_no "若目标项目已存在同名技能，是否覆盖更新？" "n"; then
        overwrite="yes"
    fi
    local agents_csv
    agents_csv="$(IFS=,; echo "${SELECTED_AGENTS[*]}")"
    if [ "$DRY_RUN" = true ]; then
        log "[dry-run] INSTALL_OVERWRITE=$overwrite $INSTALL_SH $agents_csv <$bundle> $PROJECT_DIR"
        CONFIGURED_ITEMS+=("skills:$agents_csv(dry-run)")
        return 0
    fi
    if INSTALL_OVERWRITE="$overwrite" run_logged "安装技能 ($bundle) → $agents_csv" \
        bash "$INSTALL_SH" "$agents_csv" "$skills_csv" "$PROJECT_DIR"; then
        CONFIGURED_ITEMS+=("skills:$bundle -> $agents_csv")
        log_success "技能部署完成 ($agents_csv)"
    fi
}

# ══════════════════════════════════════════════════════════════════
# 阶段 4: agent-config — 6 款编程 Agent 自动配置 MCP / Hook / Plugin
# ══════════════════════════════════════════════════════════════════
_sync_external_skill() {
    local skill_src="$1" skill_name="$2" agent="$3" scope="$4"
    [ -d "$skill_src" ] || return 0
    local dest_base=""
    if [ "$scope" = "project" ]; then
        case "$agent" in
            codex) dest_base="$PROJECT_DIR/.agents/skills" ;;
            *)     dest_base="$PROJECT_DIR/.$agent/skills" ;;
        esac
    else
        case "$agent" in
            codex)    dest_base="$HOME/.agents/skills" ;;
            opencode) dest_base="$HOME/.config/opencode/skills" ;;
            *)        dest_base="$HOME/.$agent/skills" ;;
        esac
    fi
    local dest="$dest_base/$skill_name"
    if [ -d "$dest" ]; then
        return 0
    fi
    if [ "$DRY_RUN" = true ]; then
        log "[dry-run] 同步外部技能 $skill_name → $dest"
        return 0
    fi
    mkdir -p "$dest_base"
    cp -r "$skill_src" "$dest"
    log_success "已同步 $skill_name skill → $dest"
}

stage_agent_config() {
    section "阶段 4/6 · 配置编程 Agent (MCP / Hook / Plugin)"
    parse_agents_arg

    local def_agents_csv="claude"
    if [ "${#SELECTED_AGENTS[@]}" -gt 0 ]; then
        def_agents_csv="$(IFS=,; echo "${SELECTED_AGENTS[*]}")"
    elif [ "${#DETECTED_AGENTS[@]}" -gt 0 ]; then
        def_agents_csv="$(IFS=,; echo "${DETECTED_AGENTS[*]}")"
    fi

    if [ -z "$AGENTS_ARG" ]; then
        local picked_a
        picked_a="$(ask_multi_select \
            "请选择要自动配置 MCP / Hook / Plugin 的编程 Agent（已自动预选本机检出项）：" \
            "$def_agents_csv" \
            "claude|Claude Code (~/.claude.json + ~/.claude/settings.json)" \
            "qwen|Qwen Code (~/.qwen/settings.json)" \
            "opencode|OpenCode (~/.config/opencode/opencode.json + plugins/)" \
            "codex|Codex CLI (~/.codex/config.toml + hooks.json)" \
            "grok|Grok CLI (~/.grok/config.toml + hooks/)" \
            "qoder|Qoder (~/.qoder/mcp.json + settings.json)")"
        SELECTED_AGENTS=()
        [ -n "$picked_a" ] && read -ra SELECTED_AGENTS <<< "$picked_a"
    fi

    if [ "${#SELECTED_AGENTS[@]}" -eq 0 ]; then
        log "未选择任何 Agent，跳过 Agent 配置"
        return 0
    fi

    if [ -n "$SCOPE_ARG" ]; then
        CONFIG_SCOPE="$SCOPE_ARG"
    elif [ -n "$PROJECT_DIR" ] && is_interactive; then
        printf '\n%s选择配置作用域：%s\n  1) user    — 用户全局（所有项目通用，推荐）\n  2) project — 仅当前项目 (%s)\n' \
            "$C_BOLD" "$C_NC" "$PROJECT_DIR"
        local sc=""
        read -rp "  请输入编号 [默认: 1]: " sc </dev/tty || sc=""
        [ "${sc:-1}" = "2" ] && CONFIG_SCOPE="project" || CONFIG_SCOPE="user"
    else
        CONFIG_SCOPE="user"
    fi
    if [ "$CONFIG_SCOPE" = "project" ] && [ -z "$PROJECT_DIR" ]; then
        log_warn "--scope project 需要 --project，已回退为 user 全局作用域"
        CONFIG_SCOPE="user"
    fi

    # 1) MCP 选择
    local def_mcp="codegraph"
    command -v openwiki >/dev/null 2>&1 && def_mcp="$def_mcp,openwiki"
    local picked_mcp
    picked_mcp="$(ask_multi_select \
        "请选择要接入的 MCP Server：" \
        "$def_mcp" \
        "codegraph|codegraph（代码图谱探索，knowledge-wiki 与单测强依赖）" \
        "openwiki|openwiki（仓库叙事文档 MCP）" \
        "playwright|playwright-mcp（smoke-tester UI 冒烟备选）")"

    # 2) Hook 选择
    local picked_hooks
    picked_hooks="$(ask_multi_select \
        "请选择要接入的 Agent Hook（均只读、不改代码）：" \
        "kw-freshness" \
        "kw-freshness|knowledge-wiki SessionStart 只读保鲜提醒（无漂移静默）" \
        "codegraph-prompt|codegraph UserPromptSubmit 上下文提示钩子")"

    # 3) 外部 Skill / Plugin 同步
    local want_ext_skills=false
    if [ -d "$HOME/.local/share/openwiki/skills" ] || [ -d "$HOME/.claude/skills/graphify" ]; then
        if ask_yes_no "是否将已装工具自带的 openwiki/graphify skill 同步给所选 Agent？" "y"; then
            want_ext_skills=true
        fi
    fi

    local kw_path="$SKILLS_DIR/knowledge-wiki/scripts/kw.py"
    local mcp_csv hooks_csv agent dry_flag=() proj_flag=()
    mcp_csv="$(echo "$picked_mcp" | tr ' ' ',')"
    hooks_csv="$(echo "$picked_hooks" | tr ' ' ',')"
    [ "$DRY_RUN" = true ] && dry_flag=(--dry-run)
    [ "$CONFIG_SCOPE" = "project" ] && proj_flag=(--project "$PROJECT_DIR")

    for agent in "${SELECTED_AGENTS[@]}"; do
        log "正在配置 $agent（scope=$CONFIG_SCOPE）..."

        # MCP：优先让 codegraph / openwiki 原生安装器接线，其余走 setup-helper.py 幂等合并
        if [ -n "$mcp_csv" ]; then
            local remaining_mcp=() srv
            for srv in $picked_mcp; do
                if [ "$DRY_RUN" = false ] && [ "$srv" = "codegraph" ] && command -v codegraph >/dev/null 2>&1 \
                    && [[ "$agent" == "claude" || "$agent" == "opencode" || "$agent" == "codex" ]]; then
                    local loc="global"
                    [ "$CONFIG_SCOPE" = "project" ] && loc="local"
                    if (cd "${PROJECT_DIR:-$HOME}" && run_logged --may-fail "codegraph 原生接线 → $agent" \
                        codegraph install -t "$agent" -l "$loc" -y); then
                        CONFIGURED_ITEMS+=("mcp:$agent:codegraph(native)")
                        continue
                    fi
                fi
                if [ "$DRY_RUN" = false ] && [ "$srv" = "openwiki" ] && command -v openwiki >/dev/null 2>&1 \
                    && [[ "$agent" == "claude" || "$agent" == "opencode" || "$agent" == "codex" ]]; then
                    local ow_args=(integrations install "$agent")
                    [ "$CONFIG_SCOPE" = "project" ] && ow_args+=(--project "$PROJECT_DIR")
                    if run_logged --may-fail "openwiki 原生接线 → $agent" openwiki "${ow_args[@]}"; then
                        CONFIGURED_ITEMS+=("mcp:$agent:openwiki(native)")
                        continue
                    fi
                fi
                remaining_mcp+=("$srv")
            done
            if [ "${#remaining_mcp[@]}" -gt 0 ]; then
                local rem_csv
                rem_csv="$(IFS=,; echo "${remaining_mcp[*]}")"
                local out
                if out="$(python3 "$HELPER_PY" configure-mcp \
                    --agent "$agent" --scope "$CONFIG_SCOPE" --servers "$rem_csv" \
                    ${proj_flag[@]+"${proj_flag[@]}"} ${dry_flag[@]+"${dry_flag[@]}"})"; then
                    log_success "MCP ($rem_csv) → $out"
                    CONFIGURED_ITEMS+=("mcp:$agent:$rem_csv")
                else
                    log_warn "$agent MCP 配置失败（已保留原文件未改动）"
                fi
            fi
        fi

        # Hooks
        if [ -n "$hooks_csv" ]; then
            local hout
            if hout="$(python3 "$HELPER_PY" configure-hook \
                --agent "$agent" --scope "$CONFIG_SCOPE" --hooks "$hooks_csv" \
                --kw-path "$kw_path" ${proj_flag[@]+"${proj_flag[@]}"} ${dry_flag[@]+"${dry_flag[@]}"})"; then
                log_success "Hook ($hooks_csv) → $hout"
                CONFIGURED_ITEMS+=("hook:$agent:$hooks_csv")
            else
                log_warn "$agent Hook 配置失败（已保留原文件未改动）"
            fi
        fi

        # Plugin / 外部 Skill 同步（针对没有原生 openwiki 集成的 qwen/qoder/grok）
        if [ "$want_ext_skills" = true ]; then
            if [[ "$agent" == "qwen" || "$agent" == "qoder" || "$agent" == "grok" ]]; then
                [ -d "$HOME/.local/share/openwiki/skills/openwiki" ] && \
                    _sync_external_skill "$HOME/.local/share/openwiki/skills/openwiki" "openwiki" "$agent" "$CONFIG_SCOPE"
                [ -d "$HOME/.claude/skills/graphify" ] && \
                    _sync_external_skill "$HOME/.claude/skills/graphify" "graphify" "$agent" "$CONFIG_SCOPE"
            fi
        fi

        # 只读展示当前 Agent 的插件生态状态（不强装无关第三方插件）
        if [ "$VERBOSE" = true ]; then
            case "$agent" in
                claude|qwen|codex|grok)
                    command -v "$agent" >/dev/null 2>&1 && "$agent" plugin list 2>/dev/null | head -n5 || true ;;
                opencode)
                    command -v opencode >/dev/null 2>&1 && opencode plugin list 2>/dev/null | head -n5 || true ;;
            esac
        fi
    done
}

# ══════════════════════════════════════════════════════════════════
# 阶段 5: git-ci-hooks — 本地 Git Hooks + GitHub / GitLab CI 模板
# ══════════════════════════════════════════════════════════════════
stage_git_ci_hooks() {
    section "阶段 5/6 · 本地 Git Hooks 与 GitHub / GitLab CI 配置"
    if [ -z "$PROJECT_DIR" ] || [ "$REPO_IS_GIT" != "true" ]; then
        log "未指定有效的 Git 仓库目录，跳过 Git / CI Hook 配置"
        SKIPPED_ITEMS+=("git-ci-hooks(非Git仓库)")
        return 0
    fi

    local dry_flag=()
    [ "$DRY_RUN" = true ] && dry_flag=(--dry-run)

    # 1) 本地 Git Hooks
    local picked_git_hooks
    picked_git_hooks="$(ask_multi_select \
        "请选择要安装到目标仓库的本地 Git Hooks（支持 PING_SKILLS_SKIP_HOOK=1 临时跳过）：" \
        "post-commit" \
        "post-commit|post-commit：release-prep 自动刷新投产清单（委托 rp.py hook install）" \
        "pre-push-psr|pre-push 接入 perf-security-review 性能/安全红线扫描" \
        "pre-push-slr|pre-push 接入 sensitive-log-review 敏感日志扫描" \
        "pre-push-kw|pre-push 接入 knowledge-wiki rules 架构规则检查")"

    local pre_push_gates=() gh_item
    for gh_item in $picked_git_hooks; do
        case "$gh_item" in
            post-commit)
                local rp_py="$SKILLS_DIR/release-prep/scripts/rp.py"
                if [ "$DRY_RUN" = true ]; then
                    log "[dry-run] python3 $rp_py hook install --repo $PROJECT_DIR"
                    CONFIGURED_ITEMS+=("git-hook:post-commit(dry-run)")
                elif run_logged --may-fail "安装 release-prep post-commit hook" \
                    python3 "$rp_py" hook install --repo "$PROJECT_DIR"; then
                    CONFIGURED_ITEMS+=("git-hook:post-commit(release-prep)")
                    log_success "已安装 release-prep post-commit hook"
                fi
                ;;
            pre-push-psr) pre_push_gates+=("psr") ;;
            pre-push-slr) pre_push_gates+=("slr") ;;
            pre-push-kw)  pre_push_gates+=("kw-rules") ;;
        esac
    done

    if [ "${#pre_push_gates[@]}" -gt 0 ]; then
        local g_csv
        g_csv="$(IFS=,; echo "${pre_push_gates[*]}")"
        local out
        if out="$(python3 "$HELPER_PY" install-git-hook \
            --repo "$PROJECT_DIR" --skills-root "$SKILLS_DIR" --gates "$g_csv" \
            ${dry_flag[@]+"${dry_flag[@]}"})"; then
            log_success "pre-push hook → $out"
            CONFIGURED_ITEMS+=("git-hook:pre-push($g_csv)")
        fi
    fi

    # 2) GitHub Actions / GitLab CI 模板
    local def_ci="none"
    case "$REPO_HOST" in
        github) def_ci="github" ;;
        gitlab) def_ci="gitlab" ;;
    esac
    local picked_ci
    picked_ci="$(ask_multi_select \
        "请选择要生成的 CI 门禁流水线模板（探测到仓库平台: $REPO_HOST，绝不覆盖已有 .gitlab-ci.yml）：" \
        "$def_ci" \
        "github|GitHub Actions (.github/workflows/ping-skills-gates.yml)" \
        "gitlab|GitLab CI (.gitlab/ci/ping-skills.yml，通过 include 接入)")"

    if [ -n "$picked_ci" ]; then
        local plat="both"
        case "$picked_ci" in
            "github") plat="github" ;;
            "gitlab") plat="gitlab" ;;
            *)        plat="both" ;;
        esac
        local picked_gates
        picked_gates="$(ask_multi_select \
            "请选择 CI 模板中启用的确定性门禁（零 AI Token 消耗）：" \
            "psr,slr,kw-rules" \
            "psr|perf-security-review（性能/SQL/安全/DDL/API 破坏性变更）" \
            "slr|sensitive-log-review（金融 Java 敏感日志合规）" \
            "sk-rules|code-skeleton-generator rules（编码规矩与架构守卫）" \
            "kw-rules|knowledge-wiki rules（架构依赖红线，纯 JSON 无需索引）" \
            "kw-refresh|knowledge-wiki refresh --check（主干/定时保鲜检查）")"
        if [ -n "$picked_gates" ]; then
            local ci_csv init_root=()
            ci_csv="$(echo "$picked_gates" | tr ' ' ',')"
            if [[ "$plat" == "gitlab" || "$plat" == "both" ]] && [ ! -f "$PROJECT_DIR/.gitlab-ci.yml" ]; then
                if ask_yes_no "仓库尚无 .gitlab-ci.yml，是否一并生成并 include .gitlab/ci/ping-skills.yml？" "y"; then
                    init_root=(--init-root-ci)
                fi
            fi
            local cout
            if cout="$(python3 "$HELPER_PY" render-ci \
                --repo "$PROJECT_DIR" --platform "$plat" --gates "$ci_csv" \
                ${init_root[@]+"${init_root[@]}"} ${dry_flag[@]+"${dry_flag[@]}"})"; then
                log_success "CI 模板生成完成 → $cout"
                CONFIGURED_ITEMS+=("ci:$plat($ci_csv)")
            fi
        fi
    fi
}

# ══════════════════════════════════════════════════════════════════
# 阶段 6: summary — 汇总与自检建议
# ══════════════════════════════════════════════════════════════════
stage_summary() {
    section "阶段 6/6 · 安装配置汇总"
    printf '  已安装工具: %s\n' "${INSTALLED_ITEMS[*]:-（无新增）}"
    printf '  已完成配置: %s\n' "${CONFIGURED_ITEMS[*]:-（无改动）}"
    printf '  已跳过项目: %s\n' "${SKIPPED_ITEMS[*]:-（无）}"
    if [ "${#WARNINGS[@]}" -gt 0 ]; then
        printf '\n%s注意/告警 (%d 项)：%s\n' "$C_YELLOW" "${#WARNINGS[@]}" "$C_NC"
        local w
        for w in "${WARNINGS[@]}"; do
            printf '  - %s\n' "$w"
        done
    fi

    # PATH 重载提示
    case ":$PATH:" in
        *":$HOME/.local/bin:"*) ;;
        *)
            local rc="source ~/.bashrc"
            case "${SHELL##*/}" in
                zsh)  rc="source ~/.zshrc" ;;
                fish) rc="source ~/.config/fish/config.fish" ;;
            esac
            printf '\n'
            log "请重新打开终端或执行 \`$rc\` 使 ~/.local/bin 生效"
            ;;
    esac

    printf '\n%s推荐自检命令：%s\n' "$C_BOLD" "$C_NC"
    printf '  python3 "%s/sensitive-log-review/scripts/slr.py" doctor\n' "$SKILLS_DIR"
    printf '  python3 "%s/code-skeleton-generator/scripts/sk.py" tools\n' "$SKILLS_DIR"
    printf '  python3 "%s/smoke-tester/scripts/sm.py" doctor\n' "$SKILLS_DIR"
    printf '  完整日志：%s\n\n' "$SETUP_LOG"
    log_success "ping-skills 初始化配置完成！"
}

run_stage() {
    case "$1" in
        env-check)    stage_env_check ;;
        cli-tools)    stage_cli_tools ;;
        skills)       stage_skills ;;
        agent-config) stage_agent_config ;;
        git-ci-hooks) stage_git_ci_hooks ;;
        summary)      stage_summary ;;
        *) log_error "未知阶段: $1（可选: $(stage_names | tr '\n' ' ')）"; exit 2 ;;
    esac
}

# ── 主入口（支持被测试脚本 source 复用函数） ────────────────────────
main() {
    parse_args "$@"
    if [ "$WANT_MANIFEST" = true ]; then
        emit_manifest
        exit 0
    fi
    trap 'printf "\n"; log_warn "用户中断安装 (Ctrl-C)，已安全退出"; exit 130' INT
    trap 'log_warn "收到终止信号，已退出"; exit 143' TERM

    if [ -n "$STAGE" ]; then
        normalize_project_dir
        run_stage "$STAGE"
        exit 0
    fi

    print_banner
    local s
    for s in $(stage_names); do
        run_stage "$s"
    done
}

if [ "${BASH_SOURCE[0]:-$0}" = "$0" ]; then
    main "$@"
fi
