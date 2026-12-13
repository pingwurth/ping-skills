#!/usr/bin/env bash
# scripts/pack-offline.sh — 构建 ping-skills Linux x86_64 离线安装包
#
# 默认输出到 <repo>/dist/offline-bundle/（已在 .gitignore 的 dist/ 中忽略）
# 包含用户复核确认的 7 组离线包：
#   1. codegraph      (@colbymchenry/codegraph 独立包，自带 Node)
#   2. openwiki       (openwiki 安装目录，附打包机 Node 主版本标记)
#   3. graphify       (graphifyy[sql] Linux x86_64 wheelhouse)
#   4. sk-toolchain   (archunit-1.5.1 + slf4j-api-2.0.19 + ESLint 10 缓存)
#   5. agent-browser  (agent-browser 二进制与技能包，不含 Chromium)
#   6. gh / glab      (GitHub CLI & GitLab CLI 静态二进制)
#   7. cli-utils      (uv + ripgrep/rg + jq 静态/通用二进制)
#
# 用法：
#   ./scripts/pack-offline.sh [--out <dir>] [--only <pkg1,pkg2>]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
HELPER_PY="$SCRIPT_DIR/setup-helper.py"

OUT_DIR="$REPO_ROOT/dist/offline-bundle"
ONLY_PKGS=""
ARCH="linux-x64"
GH_PROXY="${GITHUB_PROXY:-}"

while [ $# -gt 0 ]; do
    case "$1" in
        --out)  OUT_DIR="$2"; shift 2 ;;
        --only) ONLY_PKGS="$2"; shift 2 ;;
        -h|--help)
            echo "Usage: ./scripts/pack-offline.sh [--out DIR] [--only codegraph,openwiki,graphify,sk-toolchain,agent-browser,gh,glab,cli-utils]"
            exit 0 ;;
        *) echo "错误: 未知参数 $1" >&2; exit 2 ;;
    esac
done

want_pkg() {
    local name="$1"
    [ -z "$ONLY_PKGS" ] && return 0
    case ",$ONLY_PKGS," in *",$name,"*) return 0 ;; *) return 1 ;; esac
}

log() { printf '→ %s\n' "$1"; }
ok()  { printf '✓ %s\n' "$1"; }
warn(){ printf '⚠ %s\n' "$1" >&2; }

mkdir -p "$OUT_DIR/packages"
WORK_TMP="$(mktemp -d)"
trap 'rm -rf "$WORK_TMP"' EXIT

META_ITEMS=()
add_meta() {
    # $1 json object string
    META_ITEMS+=("$1")
}

dl_fetch() {
    # $1 url, $2 output_file (or "-" for stdout)
    local url="$1" out="$2" max_t=25
    [ "$out" != "-" ] && max_t=180
    local args=(-fsSL --retry 1 --retry-delay 2 --connect-timeout 10 --max-time "$max_t")
    [ "$out" != "-" ] && args+=(-o "$out")
    if curl "${args[@]}" "$url" 2>/dev/null; then
        return 0
    fi
    # 某些代理对部分站点（如 gitlab.com）会中断 TLS，失败时尝试直连兜底
    env -u http_proxy -u https_proxy -u all_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
        curl "${args[@]}" "$url" 2>/dev/null
}

gh_latest_tag() {
    local repo="$1" tag="" hdr=""
    # 优先走无速率限制的 /releases/latest 重定向头（对齐 Hermes）
    hdr="$(curl -fsSI --connect-timeout 8 --max-time 15 "${GH_PROXY}https://github.com/$repo/releases/latest" 2>/dev/null \
        || env -u http_proxy -u https_proxy -u all_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
            curl -fsSI --connect-timeout 8 --max-time 15 "${GH_PROXY}https://github.com/$repo/releases/latest" 2>/dev/null || true)"
    tag="$(printf '%s\n' "$hdr" | tr -d '\r' | sed -n 's#^[Ll]ocation:.*/releases/tag/\([^/]*\)$#\1#p' | tail -n 1)"
    if [ -z "$tag" ]; then
        tag="$(dl_fetch "${GH_PROXY}https://api.github.com/repos/$repo/releases/latest" - \
            | python3 -c 'import json,sys; print(json.load(sys.stdin).get("tag_name",""))' 2>/dev/null || true)"
    fi
    printf '%s' "$tag"
}

# ── 1. codegraph ────────────────────────────────────────────────────
if want_pkg codegraph; then
    log "打包 codegraph..."
    cg_ver_dir=""
    if [ -L "$HOME/.codegraph/current" ] && [ -d "$HOME/.codegraph/current" ]; then
        cg_ver_dir="$(readlink -f "$HOME/.codegraph/current")"
    elif [ -d "$HOME/.codegraph/versions" ]; then
        cg_ver_dir="$(find "$HOME/.codegraph/versions" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -n1)"
    fi
    if [ -z "$cg_ver_dir" ] || [ ! -x "$cg_ver_dir/bin/codegraph" ]; then
        echo "错误: 未在本机 ~/.codegraph/versions 找到已安装的 codegraph" >&2
        exit 1
    fi
    cg_ver="$(basename "$cg_ver_dir")"
    tar -C "$(dirname "$cg_ver_dir")" -czf "$OUT_DIR/packages/codegraph-$ARCH.tar.gz" "$cg_ver"
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"codegraph","version":sys.argv[1],"file":sys.argv[2],"arch":sys.argv[3]}))' \
        "$cg_ver" "packages/codegraph-$ARCH.tar.gz" "$ARCH")"
    ok "codegraph ($cg_ver)"
fi

# ── 2. openwiki ─────────────────────────────────────────────────────
if want_pkg openwiki; then
    log "打包 openwiki..."
    ow_dir="$HOME/.local/share/openwiki"
    if [ ! -f "$ow_dir/package.json" ] || [ ! -f "$ow_dir/dist/cli/cli.js" ]; then
        echo "错误: 未在本机 ~/.local/share/openwiki 找到 openwiki 安装目录" >&2
        exit 1
    fi
    ow_ver="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version","unknown"))' "$ow_dir/package.json")"
    ow_node_major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo "")"
    tar -C "$ow_dir" -czf "$OUT_DIR/packages/openwiki-$ARCH.tar.gz" .
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"openwiki","version":sys.argv[1],"file":sys.argv[2],"arch":sys.argv[3],"node_major":sys.argv[4]}))' \
        "$ow_ver" "packages/openwiki-$ARCH.tar.gz" "$ARCH" "$ow_node_major")"
    ok "openwiki ($ow_ver, node_major=$ow_node_major)"
fi

# ── 3. graphify (wheels) ────────────────────────────────────────────
if want_pkg graphify; then
    log "打包 graphifyy[sql] wheels..."
    g_stage="$WORK_TMP/graphify"
    mkdir -p "$g_stage/wheels"
    pip_args=(download "graphifyy[sql]" --dest "$g_stage/wheels")
    [ -n "${PIP_INDEX_URL:-}" ] && pip_args+=(-i "$PIP_INDEX_URL")
    python3 -m pip "${pip_args[@]}" >/dev/null
    g_ver="$(graphify --version 2>/dev/null | awk '{print $2}' || echo "latest")"
    tar -C "$g_stage" -czf "$OUT_DIR/packages/graphify-wheels.tar.gz" wheels
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"graphify","version":sys.argv[1],"file":sys.argv[2],"arch":sys.argv[3]}))' \
        "$g_ver" "packages/graphify-wheels.tar.gz" "$ARCH")"
    ok "graphify wheels ($g_ver)"
fi

# ── 4. sk-toolchain (ArchUnit + slf4j + ESLint 10) ──────────────────
if want_pkg sk-toolchain; then
    log "打包 code-skeleton-generator 工具链 (ArchUnit + slf4j + ESLint 10)..."
    sk_stage="$WORK_TMP/sk-toolchain"
    mkdir -p "$sk_stage/tools"
    rules_json="$REPO_ROOT/skills/code-skeleton-generator/rules/rules.json"
    python3 - "$rules_json" "$sk_stage/tools" <<'PY'
import hashlib, json, os, shutil, sys
from pathlib import Path

rules = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["tools"]
out = Path(sys.argv[2])
home = Path.home()
cache = Path(os.environ.get("SK_HOME") or os.environ.get("XDG_CACHE_HOME") or (home / ".cache")) / "code-skeleton-generator"

def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

for key in ("archunit", "slf4j"):
    spec = rules[key]
    cands = [cache / "tools" / spec["file"], home / ".m2" / "repository" / spec["m2"]]
    picked = next((c for c in cands if c.is_file() and sha256(c) == spec["sha256"]), None)
    if not picked:
        sys.exit(f"错误: 找不到 SHA256 匹配的 {spec['file']}（请先运行 sk.py tools --install）")
    shutil.copy2(picked, out / spec["file"])
PY
    sk_node="${SK_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}}/code-skeleton-generator/node"
    if [ ! -f "$sk_node/.pinned" ] || [ ! -d "$sk_node/node_modules" ]; then
        echo "错误: 未找到 ~/.cache/code-skeleton-generator/node（请先运行 sk.py tools --install）" >&2
        exit 1
    fi
    cp -a "$sk_node" "$sk_stage/node"
    tar -C "$sk_stage" -czf "$OUT_DIR/packages/sk-toolchain-$ARCH.tar.gz" tools node
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"sk-toolchain","version":"archunit-1.5.1+eslint-10","file":sys.argv[1],"arch":sys.argv[2]}))' \
        "packages/sk-toolchain-$ARCH.tar.gz" "$ARCH")"
    ok "sk-toolchain (archunit-1.5.1 + slf4j-api-2.0.19 + eslint-10)"
fi

# ── 5. agent-browser ────────────────────────────────────────────────
if want_pkg agent-browser; then
    log "打包 agent-browser（不含 Chromium）..."
    ab_dir="$HOME/.local/opt/agent-browser"
    if [ ! -x "$ab_dir/bin/agent-browser" ]; then
        echo "错误: 未在本机 ~/.local/opt/agent-browser 找到 agent-browser" >&2
        exit 1
    fi
    ab_ver="$("$ab_dir/bin/agent-browser" --version 2>/dev/null | awk '{print $2}' || echo "unknown")"
    tar -C "$ab_dir" -czf "$OUT_DIR/packages/agent-browser-$ARCH.tar.gz" .
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"agent-browser","version":sys.argv[1],"file":sys.argv[2],"arch":sys.argv[3]}))' \
        "$ab_ver" "packages/agent-browser-$ARCH.tar.gz" "$ARCH")"
    ok "agent-browser ($ab_ver)"
fi

# ── 6. gh & glab（静态 Go 二进制） ──────────────────────────────────
if want_pkg gh; then
    log "打包 gh (GitHub CLI)..."
    gh_stage="$WORK_TMP/gh"
    mkdir -p "$gh_stage/bin"
    gh_bin="$(command -v gh || true)"
    if [ -n "$gh_bin" ] && file -L "$gh_bin" | grep -qi "statically linked"; then
        cp -L "$gh_bin" "$gh_stage/bin/gh"
        gh_ver="$("$gh_bin" --version | head -n1 | awk '{print $3}')"
    else
        gh_tag="$(gh_latest_tag cli/cli)"
        gh_ver="${gh_tag#v}"
        curl -fsSL "${GH_PROXY}https://github.com/cli/cli/releases/download/${gh_tag}/gh_${gh_ver}_linux_amd64.tar.gz" \
            -o "$WORK_TMP/gh_dl.tar.gz"
        tar -xzf "$WORK_TMP/gh_dl.tar.gz" -C "$WORK_TMP"
        cp "$WORK_TMP/gh_${gh_ver}_linux_amd64/bin/gh" "$gh_stage/bin/gh"
    fi
    chmod +x "$gh_stage/bin/gh"
    tar -C "$gh_stage" -czf "$OUT_DIR/packages/gh-$ARCH.tar.gz" bin/gh
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"gh","version":sys.argv[1],"file":sys.argv[2],"arch":sys.argv[3]}))' \
        "$gh_ver" "packages/gh-$ARCH.tar.gz" "$ARCH")"
    ok "gh ($gh_ver)"
fi

if want_pkg glab; then
    log "打包 glab (GitLab CLI)..."
    glab_stage="$WORK_TMP/glab"
    mkdir -p "$glab_stage/bin"
    glab_bin="$(command -v glab || true)"
    if [ -n "$glab_bin" ] && file -L "$glab_bin" | grep -qi "statically linked"; then
        cp -L "$glab_bin" "$glab_stage/bin/glab"
        glab_ver="$("$glab_bin" --version | head -n1 | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n1)"
    else
        # GitLab 官方 API 获取最新 release 的 linux_amd64.tar.gz（代理不通时自动直连兜底）
        glab_info="$(dl_fetch "https://gitlab.com/api/v4/projects/gitlab-org%2Fcli/releases/permalink/latest" - \
            | python3 -c '
import json, sys
d = json.load(sys.stdin)
tag = d.get("tag_name", "")
url = ""
for link in (d.get("assets") or {}).get("links") or []:
    u = link.get("direct_asset_url") or link.get("url") or ""
    if u.endswith("linux_amd64.tar.gz"):
        url = u; break
print(tag + "|" + url)
')"
        glab_tag="${glab_info%%|*}"
        glab_url="${glab_info#*|}"
        glab_ver="${glab_tag#v}"
        if [ -z "$glab_url" ]; then
            echo "错误: 无法解析 glab linux_amd64.tar.gz 下载链接" >&2
            exit 1
        fi
        dl_fetch "$glab_url" "$WORK_TMP/glab_dl.tar.gz"
        mkdir -p "$WORK_TMP/glab_unpacked"
        tar -xzf "$WORK_TMP/glab_dl.tar.gz" -C "$WORK_TMP/glab_unpacked"
        glab_found="$(find "$WORK_TMP/glab_unpacked" -type f -name glab | head -n1)"
        cp "$glab_found" "$glab_stage/bin/glab"
    fi
    chmod +x "$glab_stage/bin/glab"
    tar -C "$glab_stage" -czf "$OUT_DIR/packages/glab-$ARCH.tar.gz" bin/glab
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"glab","version":sys.argv[1],"file":sys.argv[2],"arch":sys.argv[3]}))' \
        "${glab_ver:-latest}" "packages/glab-$ARCH.tar.gz" "$ARCH")"
    ok "glab (${glab_ver:-latest})"
fi

# ── 7. cli-utils: uv + rg (musl static) + jq (static) ───────────────
if want_pkg cli-utils; then
    log "打包 cli-utils (uv + rg + jq 静态二进制)..."
    cu_stage="$WORK_TMP/cli-utils"
    mkdir -p "$cu_stage/bin"

    # uv (优先下载 musl 静态版，失败则退回本机 uv)
    uv_ver="local"
    if uv_tag="$(gh_latest_tag astral-sh/uv)" && [ -n "$uv_tag" ]; then
        if dl_fetch "${GH_PROXY}https://github.com/astral-sh/uv/releases/download/${uv_tag}/uv-x86_64-unknown-linux-musl.tar.gz" \
            "$WORK_TMP/uv.tar.gz"; then
            mkdir -p "$WORK_TMP/uv_unpacked"
            tar -xzf "$WORK_TMP/uv.tar.gz" -C "$WORK_TMP/uv_unpacked"
            cp "$(find "$WORK_TMP/uv_unpacked" -type f -name uv | head -n1)" "$cu_stage/bin/uv"
            uvx_f="$(find "$WORK_TMP/uv_unpacked" -type f -name uvx | head -n1 || true)"
            [ -n "$uvx_f" ] && cp "$uvx_f" "$cu_stage/bin/uvx"
            uv_ver="$uv_tag"
        fi
    fi
    if [ ! -f "$cu_stage/bin/uv" ] && command -v uv >/dev/null 2>&1; then
        cp -L "$(command -v uv)" "$cu_stage/bin/uv"
        command -v uvx >/dev/null 2>&1 && cp -L "$(command -v uvx)" "$cu_stage/bin/uvx"
        uv_ver="$(uv --version | awk '{print $2}')"
    fi

    # ripgrep (musl 静态版，避免目标机缺 libpcre2)
    rg_ver="local"
    if rg_tag="$(gh_latest_tag BurntSushi/ripgrep)" && [ -n "$rg_tag" ]; then
        if dl_fetch "${GH_PROXY}https://github.com/BurntSushi/ripgrep/releases/download/${rg_tag}/ripgrep-${rg_tag}-x86_64-unknown-linux-musl.tar.gz" \
            "$WORK_TMP/rg.tar.gz"; then
            mkdir -p "$WORK_TMP/rg_unpacked"
            tar -xzf "$WORK_TMP/rg.tar.gz" -C "$WORK_TMP/rg_unpacked"
            cp "$(find "$WORK_TMP/rg_unpacked" -type f -name rg | head -n1)" "$cu_stage/bin/rg"
            rg_ver="$rg_tag"
        fi
    fi
    if [ ! -f "$cu_stage/bin/rg" ] && command -v rg >/dev/null 2>&1; then
        warn "rg musl 下载失败，退回本机动态链接版 rg"
        cp -L "$(command -v rg)" "$cu_stage/bin/rg"
        rg_ver="$(rg --version | head -n1 | awk '{print $2}')"
    fi

    # jq (官方静态 jq-linux-amd64，避免目标机缺 libjq.so.1 / libonig.so.5)
    jq_ver="local"
    if jq_tag="$(gh_latest_tag jqlang/jq)" && [ -n "$jq_tag" ]; then
        if dl_fetch "${GH_PROXY}https://github.com/jqlang/jq/releases/download/${jq_tag}/jq-linux-amd64" \
            "$cu_stage/bin/jq"; then
            jq_ver="$jq_tag"
        fi
    fi
    if [ ! -f "$cu_stage/bin/jq" ] && command -v jq >/dev/null 2>&1; then
        warn "jq 静态版下载失败，退回本机动态链接版 jq"
        cp -L "$(command -v jq)" "$cu_stage/bin/jq"
        jq_ver="$(jq --version | sed 's/^jq-//')"
    fi

    chmod +x "$cu_stage/bin"/*
    tar -C "$cu_stage" -czf "$OUT_DIR/packages/cli-utils-$ARCH.tar.gz" bin
    add_meta "$(python3 -c 'import json,sys; print(json.dumps({"name":"cli-utils","version":sys.argv[1],"file":sys.argv[2],"arch":sys.argv[3]}))' \
        "uv:${uv_ver}+rg:${rg_ver}+jq:${jq_ver}" "packages/cli-utils-$ARCH.tar.gz" "$ARCH")"
    ok "cli-utils (uv=$uv_ver, rg=$rg_ver, jq=$jq_ver)"
fi

# ── 生成 manifest.json / SHA256SUMS / README.txt ────────────────────
meta_file="$WORK_TMP/meta.json"
python3 - "$meta_file" "${META_ITEMS[@]}" <<'PY'
import json, sys
out = sys.argv[1]
items = [json.loads(x) for x in sys.argv[2:]]
with open(out, "w", encoding="utf-8") as fh:
    json.dump(items, fh, ensure_ascii=False, indent=2)
PY

python3 "$HELPER_PY" build-manifest --bundle-dir "$OUT_DIR" --meta-json "$meta_file" --arch "$ARCH" >/dev/null
ok "已生成 $OUT_DIR/manifest.json 与 SHA256SUMS"
printf '\n产物总览：\n'
ls -lh "$OUT_DIR/packages/"
du -sh "$OUT_DIR"
