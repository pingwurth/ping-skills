#!/usr/bin/env bash
# scripts/pack-offline.sh — 构建 ping-skills Linux x86_64 离线安装包
#
# 默认输出到 <repo>/dist/offline-bundle/（已在 .gitignore 的 dist/ 中忽略）
# 包含 7 组离线包。其中 4 组是工具官方的自包含离线安装器，不由本脚本构建 —— 先把官方发布的包
# （保持原文件名，每个工具只留一个）放进 <out>/packages/，本脚本只负责校验并登记进清单：
#   1. codegraph      官方离线包（自带 Node 运行时，目标机不需要 Node/npm）
#   2. openwiki       官方离线包（better-sqlite3 按多个 Node ABI 预编译，目标机仍需 Node）
#   3. graphify       官方离线包（多 Python wheelhouse + 自带 install.sh）
#   4. agent-browser  官方离线包（二进制 + 内置 Chrome for Testing）
# 另 3 组由本脚本现打：
#   5. sk-toolchain   (archunit-1.5.1 + slf4j-api-2.0.19 + ESLint 10 缓存)
#   6. gh / glab      (GitHub CLI & GitLab CLI 静态二进制)
#   7. cli-utils      (uv + ripgrep/rg + jq 静态/通用二进制)
#
# 用法：
#   ./scripts/pack-offline.sh [--out <dir>] [--only <pkg1,pkg2>]
#
# 官方离线包的文件名示例（版本号紧跟工具名，清单里的版本就是从这儿取的）：
#   codegraph-offline-v1.6.7-linux-x64.tar.gz      openwiki-0.10.0-offline-linux-x64.tar.gz
#   graphify-0.9.129-offline-linux-x86_64.tar.gz   agent-browser-0.42.0-offline-uos20-x64.tar.gz
#
# 环境变量：
#   GITHUB_PROXY             GitHub 下载代理前缀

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
            cat <<EOF
Usage: ./scripts/pack-offline.sh [--out DIR] [--only codegraph,openwiki,graphify,sk-toolchain,agent-browser,gh,glab,cli-utils]

codegraph / openwiki / graphify / agent-browser 不在本机构建：先把工具官方的离线安装包放进 <out>/packages/
（保持原文件名，每个工具只留一个），本脚本只校验并登记进清单。--only 只重打点名的包，其余沿用现有清单。
EOF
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

# ── 官方离线包登记（codegraph / openwiki / graphify / agent-browser） ───────
# 这四个包是工具自己的自包含离线安装器，不由本脚本构建：官方包放进 packages/ 后在这里登记进清单，
# setup.sh 安装时转调包内的安装脚本。

# $1 包名，$2 文件名通配 → 输出离线包路径。必须恰好一个：几个版本堆在一起时清单会指向错的那个。
official_offline_pkg() {
    local name="$1" f listing
    local hits=()
    for f in "$OUT_DIR/packages/"$2; do      # 通配符留在引号外才会展开
        [ -f "$f" ] && hits+=("$f")
    done
    if [ "${#hits[@]}" -ne 1 ]; then
        echo "错误: $OUT_DIR/packages/ 下应当有且只有一个 $name 官方离线包（匹配 $2），实际找到 ${#hits[@]} 个。" >&2
        echo "      请把工具官方发布的离线安装包放进去（保持原文件名）后重跑。" >&2
        exit 1
    fi
    # setup.sh 靠包顶层的安装脚本转调安装，打包时就确认它在（先整份读出再匹配：pipefail 下 `tar | grep -q`
    # 会在 grep 命中时让 tar 吃 SIGPIPE）
    listing="$(tar -tzf "${hits[0]}")"
    if ! grep -qE '^[^/]+/install(-offline)?\.sh$' <<< "$listing"; then
        echo "错误: ${hits[0]} 顶层目录下没有 install.sh / install-offline.sh，不是自包含的离线安装包" >&2
        exit 1
    fi
    printf '%s' "${hits[0]}"
}

# $1 包名，$2 离线包路径，其余 key=value 并入元数据。版本号取自文件名：官方包都把它嵌在工具名后面。
add_offline_pkg() {
    local name="$1" pkg="$2" base tok ver=""
    shift 2
    base="$(basename "$pkg" .tar.gz)"
    for tok in ${base//-/ }; do
        [[ "$tok" =~ ^v?[0-9]+(\.[0-9]+)+$ ]] && { ver="$tok"; break; }
    done
    if [ -z "$ver" ]; then
        echo "错误: 从文件名里认不出 $name 的版本号: $(basename "$pkg")" >&2
        exit 1
    fi
    add_meta "$(python3 -c '
import json, sys
name, ver, rel, arch, *extra = sys.argv[1:]
print(json.dumps({"name": name, "version": ver, "file": rel, "arch": arch, **dict(kv.split("=", 1) for kv in extra)}))
' "$name" "$ver" "packages/$(basename "$pkg")" "$ARCH" ${@+"$@"})"
    ok "$name ($ver)"
}

# ── 1. codegraph（官方离线包：自带 Node 运行时） ──────────────────────
if want_pkg codegraph; then
    log "登记 codegraph 官方离线包..."
    cg_pkg="$(official_offline_pkg codegraph 'codegraph-offline-v[0-9]*-*.tar.gz')"
    add_offline_pkg codegraph "$cg_pkg"
fi

# ── 2. openwiki（官方离线包：原生模块按多个 Node ABI 预编译） ──────────
if want_pkg openwiki; then
    log "登记 openwiki 官方离线包..."
    ow_pkg="$(official_offline_pkg openwiki 'openwiki-[0-9]*-offline-*.tar.gz')"
    ow_abis="$(tar -xzOf "$ow_pkg" --wildcards '*/manifest.env' | sed -n 's/^OPENWIKI_PACK_NODE_ABIS="\(.*\)"$/\1/p')"
    [ -n "$ow_abis" ] || { echo "错误: $(basename "$ow_pkg") 的 manifest.env 里读不到 OPENWIKI_PACK_NODE_ABIS" >&2; exit 1; }
    add_offline_pkg openwiki "$ow_pkg" "node_abis=$ow_abis"
fi

# ── 3. graphify（官方离线包：多 Python wheelhouse + 自带 install.sh） ──
if want_pkg graphify; then
    log "登记 graphify 官方离线包..."
    g_pkg="$(official_offline_pkg graphify 'graphify-[0-9]*-offline-*.tar.gz')"
    add_offline_pkg graphify "$g_pkg"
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

# ── 5. agent-browser（官方离线包：二进制 + 内置 Chrome for Testing） ───
if want_pkg agent-browser; then
    log "登记 agent-browser 官方离线包..."
    ab_pkg="$(official_offline_pkg agent-browser 'agent-browser-[0-9]*-offline-*.tar.gz')"
    add_offline_pkg agent-browser "$ab_pkg"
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
