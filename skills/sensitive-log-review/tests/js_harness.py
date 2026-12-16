"""在 node 里执行 report.html 内联脚本的最小 DOM 桩，用来验证报告的浏览器端行为；没有 node 时由调用方 skip。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

NODE = shutil.which("node")

_STUB = """
const els = {};
function el(id) {
  return els[id] ??= {
    style: {}, dataset: {}, classList: { add() {}, remove() {} }, textContent: "", value: "", _h: "", themed: 0,
    set innerHTML(v) { this._h = v; }, get innerHTML() { return this._h; },
    addEventListener(type, fn) { this["on_" + type] = fn; },
    setAttribute() { this.themed++; },
    getAttribute() { return null; },
  };
}
const made = [];
globalThis.document = {
  getElementById: el,
  createElement: () => { const e = el("created" + made.length); made.push(e); return e; },
  addEventListener(type, fn) { this["on_" + type] = fn; },   // 事件处理函数留待测试触发
  documentElement: el("html"),
  body: { appendChild() {}, removeChild() {} },
  execCommand: () => true,
};
globalThis.window = { isSecureContext: false };
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.matchMedia = () => ({ matches: false });
globalThis.navigator = {};
"""


def run_report_js(html: str, tail: str, workdir: Path) -> dict:
    """执行 html 的内联脚本后接着执行 tail；返回 tail 用 process.stdout.write 输出的 JSON 对象。"""
    harness = workdir / "harness.js"
    harness.write_text(
        _STUB + html.split("<script>", 1)[1].rsplit("</script>", 1)[0] + tail, encoding="utf-8",
    )
    result = subprocess.run([NODE, str(harness)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)
