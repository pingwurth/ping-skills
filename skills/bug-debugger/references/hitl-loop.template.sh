#!/usr/bin/env bash
# 人机协作（HITL）交互复现采集模板脚本。
# 当冒烟失败现场受图形验证码、人工扫码或强交互页面阻断而无法纯脚本自动复现时：
#   1. 复制本模板到 <OUT_DIR>/evidence/<slug>/hitl-repro.sh 并按现场步骤修改；
#   2. 由用户在自己的终端运行：bash hitl-repro.sh <OUT_DIR>/evidence/<slug>/hitl-repro.log
#   3. 把生成的结构化日志作为受控降级的证据：
#      bd.py repro --unreproducible --evidence <日志文件> --because "<用户原话>"
#      （verify 阶段仍须补齐可无人值守跑绿的回归测试）
#
# 注意：
#   - 绝不要把本脚本登记成 `bd.py repro --cmd`：Agent 的命令通道没有交互式 stdin，脚本会直接退出，
#     verify 重跑时抓不到报错特征就会被误判成转绿。
#   - 登录凭据只在 step 里由人工自行操作，绝不用 capture 采集密码 / Token。

set -euo pipefail

if [ ! -t 0 ]; then
  echo "错误：HITL 脚本必须在交互式终端由人工执行，不能在无人值守子进程中运行。" >&2
  exit 2
fi

OUT_LOG="${1:-hitl-repro.log}"

step() {
  printf '\n>>> %s\n' "$1"
  read -r -p "    [完成后按回车继续] " _
}

capture() {
  local var="$1" question="$2" answer
  printf '\n>>> %s\n' "$question"
  read -r -p "    > " answer
  printf -v "$var" '%s' "$answer"
}

# --- 按具体冒烟现场修改以下步骤 ----------------------------------------

step "在测试环境打开目标页面并完成登录（勿把账号密码粘贴到终端）。"

capture REPRODUCED "执行触发动作后，是否复现了报错或异常表现？(yes/no)"

capture ERROR_DETAIL "粘贴关键报错文案、接口状态码或现象摘要（无则填 none）："

# --- 按具体冒烟现场修改以上步骤 ----------------------------------------

{
  printf 'TIMESTAMP=%s\n' "$(date -Iseconds)"
  printf 'REPRODUCED=%s\n' "$REPRODUCED"
  printf 'ERROR_DETAIL=%s\n' "$ERROR_DETAIL"
} > "$OUT_LOG"

printf '\n已写入结构化证据：%s\n' "$OUT_LOG"
cat "$OUT_LOG"
