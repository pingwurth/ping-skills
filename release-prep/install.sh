#!/usr/bin/env bash
# release-prep 离线依赖安装：全部走 ./vendor 里的 wheel，绝不联网。
# 依赖面：Python >= 3.11 核心零第三方依赖（tomllib 标准库）；
#         Python 3.8~3.10 需要 tomli；生成 xlsx/docx 物料需要 openpyxl / python-docx；
#         跑 tests/ 还需要 pytest（仅当存在 tests/ 目录或传入 --with-tests 时安装）。
# 换 PYTHON 解释器：PYTHON=./venv/bin/python ./install.sh [--with-tests]
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
VENDOR=vendor

WITH_TESTS=false
if [ -d tests ]; then
  WITH_TESTS=true
fi
for arg in "$@"; do
  case "$arg" in
    --with-tests) WITH_TESTS=true ;;
    --no-tests) WITH_TESTS=false ;;
    *) echo "错误：未知参数 '$arg'（可选：--with-tests / --no-tests）" >&2; exit 2 ;;
  esac
done

"$PY" - <<'EOF' || { echo "错误：找不到可用的 ${PYTHON:-python3}（$PY）" >&2; exit 1; }
import sys
assert sys.version_info >= (3, 8), f"需要 Python >= 3.8，当前 {sys.version.split()[0]}"
EOF

ver="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
runtime_pkgs=()
if ! "$PY" -c 'import tomllib' 2>/dev/null && ! "$PY" -c 'import tomli' 2>/dev/null; then
  runtime_pkgs+=(tomli)
fi
if ! "$PY" -c 'import openpyxl' 2>/dev/null; then runtime_pkgs+=(openpyxl); fi
if ! "$PY" -c 'import docx' 2>/dev/null; then runtime_pkgs+=(python-docx); fi

test_pkgs=()
if $WITH_TESTS && ! "$PY" -c 'import pytest' 2>/dev/null; then
  test_pkgs+=(pytest)
fi

echo "Python $ver"
if [ "${#runtime_pkgs[@]}" -eq 0 ] && [ "${#test_pkgs[@]}" -eq 0 ]; then
  echo "无需安装：所需依赖均已可用。"
  exit 0
fi

"$PY" -m pip --version >/dev/null 2>&1 || { echo "错误：$PY 没有 pip 模块" >&2; exit 1; }

install_offline() {
  # 依次尝试：默认位置 → --user → --user --break-system-packages（新 Debian/PEP 668）
  "$PY" -m pip install --no-index --find-links "$VENDOR" "$@" \
    || "$PY" -m pip install --no-index --find-links "$VENDOR" --user "$@" \
    || "$PY" -m pip install --no-index --find-links "$VENDOR" --user --break-system-packages "$@"
}

# 运行依赖与测试依赖分步安装，避免测试包缺依赖阻断核心运行依赖（如 3.8~3.10 下的 tomli）
if [ "${#runtime_pkgs[@]}" -gt 0 ]; then
  echo "离线安装运行依赖：${runtime_pkgs[*]}"
  install_offline "${runtime_pkgs[@]}"
  for p in "${runtime_pkgs[@]}"; do
    case "$p" in python-docx) mod=docx ;; *) mod="$p" ;; esac
    "$PY" -c "import $mod" || { echo "错误：$p 安装后仍无法 import" >&2; exit 1; }
  done
fi

if [ "${#test_pkgs[@]}" -gt 0 ]; then
  echo "离线安装测试依赖：${test_pkgs[*]}"
  install_offline "${test_pkgs[@]}"
  for p in "${test_pkgs[@]}"; do
    "$PY" -c "import $p" || { echo "错误：$p 安装后仍无法 import" >&2; exit 1; }
  done
fi

echo "完成。"
