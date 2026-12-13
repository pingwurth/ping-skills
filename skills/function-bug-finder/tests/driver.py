"""端到端驱动: 真起子进程跑 fbf.py, 提交物由脚本按当前状态现造(不调用 LLM)。

两种剧本:
    plain —— 候选反复重复(考察去重与来源累加), 补漏两轮全空, 提议 1 条知识
    rich  —— 候选各不相同, 裁决混合, 有一个验证单元子代理失败, 补漏第 2 轮有新发现
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
ENTRY = SKILL_DIR / "scripts" / "fbf.py"
BEGIN, END = ":::NEXT_STEP_BEGIN:::", ":::NEXT_STEP_END:::"
ANGLES = ["A", "C", "D", "E", "F", "G", "T"]
ANCHOR = "src/main/java/com/example/OrderService.java"
HELPER = "src/main/java/com/example/PriceRules.java"

JAVA = '''package com.example;

import java.math.BigDecimal;
import java.text.SimpleDateFormat;
import java.util.List;

@Service
public class OrderService {
    private SimpleDateFormat fmt = new SimpleDateFormat("yyyy-MM-dd");
    private BigDecimal rate = new BigDecimal(0.1);
    private int count;

    public BigDecimal calculateTotal(List<BigDecimal> prices, String coupon) {
        BigDecimal total = BigDecimal.ZERO;
        for (BigDecimal p : prices) {
            total = total.add(p.multiply(rate));
        }
        if (coupon != null) {
            total = total.divide(new BigDecimal(coupon));
        }
        count++;
        return total.setScale(2, BigDecimal.ROUND_HALF_UP);
    }

    public BigDecimal calculateTotal(List<BigDecimal> prices) {
        return calculateTotal(prices, null);
    }
}
'''
HELPER_JAVA = '''package com.example;

import java.math.BigDecimal;

public class PriceRules {
    public static boolean isNegative(BigDecimal value) {
        return value.doubleValue() < 0;
    }
}
'''
POM = '''<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.example</groupId><artifactId>demo</artifactId><version>1.0.0</version>
  <properties><mp.version>3.5.7</mp.version></properties>
  <dependencies>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId><version>3.2.0</version></dependency>
    <dependency><groupId>com.baomidou</groupId><artifactId>mybatis-plus-boot-starter</artifactId><version>${mp.version}</version></dependency>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-test</artifactId><scope>test</scope></dependency>
  </dependencies>
</project>
'''
TS = '''export function applyDiscount(price: number, rate: number): number {
  return price * (1 - rate);
}

export function applyDiscount(price: number) {
  return applyDiscount(price, 0);
}
'''
PY = '''def apply_discount(price, rate=0):
    """按比例打折。"""
    return price * (1 - rate)
'''
XSS = '<script>alert(1)</script> </pre> "q" & amp'
CATS = ["logic", "boundary", "data", "time", "concurrency", "transaction", "error-resource",
        "io", "security", "performance", "contract"]
SEVS = ["P0", "P1", "P2", "P3"]
CONFS = [0.9, 0.3, 0.75, 0.6]
SUMS = ["合计金额漏算了优惠券", "空指针没有被拦住", "折扣率用了浮点数", "过期时间按本地时区比较",
        "计数器被并发请求覆盖", "扣款与入账不在同一个事务", "异常被吞掉没有日志", "查询没有走索引",
        "手机号明文写进日志", "循环里逐条查询数据库", "返回值含义与调用方理解不一致", "商除不尽时抛出异常",
        "小数位被截断成整数", "日期格式化对象被共用", "分页偏移为负数", "缓存键没有带租户",
        "越权读取他人订单", "配置开关只在入口判断了一次"]
BRIEF = ("## 函数做什么\n计算合计。\n\n## 声明与怀疑\n注释说会四舍五入。\n\n"
         "## 定向检查\n- divide 是否带精度与舍入方式\n- rate 的构造方式\n- count 的并发安全\n\n"
         "## 红线\n未找到。\n\n## 角度优先级\n1. D\n2. A\n")


def make_repo(root: Path) -> Path:
    """带已知缺陷的夹具仓库(Java / TS / Python); 返回 Java 文件路径。"""
    java = root / "src" / "main" / "java" / "com" / "example"
    java.mkdir(parents=True)
    (java / "OrderService.java").write_text(JAVA, encoding="utf-8")
    (java / "PriceRules.java").write_text(HELPER_JAVA, encoding="utf-8")
    (root / "pom.xml").write_text(POM, encoding="utf-8")
    ts = root / "src" / "main" / "ts"
    ts.mkdir(parents=True)
    (ts / "pricing.ts").write_text(TS, encoding="utf-8")
    py = root / "src" / "main" / "python"
    py.mkdir(parents=True)
    (py / "discount.py").write_text(PY, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init"], check=True)
    return java / "OrderService.java"


class Driver:
    def __init__(self, repo: Path, home: Path, rich: bool = False):
        self.repo, self.home, self.rich = Path(repo), Path(home), rich
        self.env = {**os.environ, "FBF_HOME": str(home)}
        self.run_dir = None
        self.payload = None
        self.trace: list = []
        self.payloads: list = []      # 每次调用收到的协议负载(协议契约测试用)
        self.answers = {"locate": ("pick", "1"), "drift": ("continue_stale", None),
                        "knowledge": ("use_all", None)}

    # ---- 子进程 ----
    def raw(self, *args, cwd=None):
        proc = subprocess.run([sys.executable, "-B", str(ENTRY), *map(str, args)],
                              cwd=str(cwd or self.repo), capture_output=True, text=True, env=self.env)
        return proc.returncode, proc.stdout, proc.stderr

    @staticmethod
    def payload_of(out: str) -> dict:
        assert out.count(BEGIN) == 1 and out.count(END) == 1, f"协议块要恰好一个:\n{out[-800:]}"
        return json.loads(re.search(re.escape(BEGIN) + r"\n(.*?)\n" + re.escape(END), out, re.S).group(1))

    def call(self, *args):
        rc, out, err = self.raw(*args)
        self.payload = self.payload_of(out)
        self.payloads.append(self.payload)
        return rc, self.payload

    # ---- 状态 ----
    @property
    def state(self) -> dict:
        return json.loads((self.run_dir / "state.json").read_text(encoding="utf-8"))

    @property
    def step(self) -> dict:
        return self.payload["next_step"]

    def _locate_run_dir(self) -> None:
        step = self.step
        params = step.get("submit", {}).get("params") or (step.get("resume") or [{}])[0].get("params") or []
        if "--run-dir" in params:
            self.run_dir = Path(params[params.index("--run-dir") + 1])

    def start(self, fn: str, *extra):
        rc, _ = self.call("start", "--function", fn, *extra)
        self._locate_run_dir()
        return rc, self.payload

    def start_anchored(self, fn: str = "OrderService.calculateTotal", pick: str = "1"):
        """start; 遇到同名声明追问就按编号选一个, 停在 chain 这一步。"""
        rc, _ = self.start(fn)
        if self.step["type"] == "ask_user" and self.pending_key() == "locate":
            rc, _ = self.step_once(answer=("pick", pick))
        assert self.step["type"] == "do_work" and self.step["context"]["kind"] == "chain", self.payload
        return rc

    # ---- 推进一步 ----
    def submit_step(self, step: dict, data=None):
        """按 do_work 步骤写提交物并提交; data 缺省用剧本现造。"""
        out_path = Path(step["output"])
        kind = step["context"]["kind"]
        if data is None:
            data = self.scripted(kind)
        out_path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=1),
                            encoding="utf-8")
        rc, _ = self.call(*step["submit"]["params"])
        return rc, self.payload

    def step_once(self, data=None, answer=None):
        step = self.step
        kind = step.get("context", {}).get("kind", "")
        if step["type"] == "run_script":
            rc, _ = self.call(*step["params"])
        elif step["type"] == "do_work":
            rc, _ = self.submit_step(step, data)
        elif step["type"] == "ask_user":
            choice, value = answer or self.answers[self.pending_key()]
            option = next(o for o in step["resume"] if o["option"] == choice)
            params = [p.replace("<编号,逗号分隔>", str(value)).replace("<编号>", str(value)) if value else p
                      for p in option["params"]]
            rc, _ = self.call(*params)
        else:
            raise AssertionError(f"不能推进的步骤: {step['type']}")
        self.trace.append((step["type"], kind, rc))
        return rc, self.payload

    def pending_key(self) -> str:
        """追问的键; 当前协议块是错误说明(没有选项)时返回空串。"""
        params = (self.step.get("resume") or [{}])[0].get("params") or []
        return params[params.index("--key") + 1] if "--key" in params else ""

    def refresh(self):
        """提交被拒之后, 像真实流程那样 resume 取回当前步骤。"""
        return self.call("resume", "--run-dir", str(self.run_dir))

    def run_until(self, stop=None, limit: int = 400):
        """逐步推进到 finish 或 stop(步骤) 为真; 返回最后一次的 (rc, payload)。"""
        for _ in range(limit):
            if self.step["type"] == "finish" or (stop and stop(self.step)):
                return self.payload["exit_code"], self.payload
            self.step_once()
        raise AssertionError("步数超限, 没有收敛")

    def run_to_finish(self):
        rc, payload = self.run_until()
        assert self.step["type"] == "finish", payload
        return rc, payload

    def kinds(self) -> list:
        return [kind for t, kind, rc in self.trace if t == "do_work"]

    # ---- 剧本 ----
    def anchor_file(self) -> Path:
        return self.repo / self.state["anchor"]["file"]

    def start_line(self) -> int:
        lines = self.anchor_file().read_text(encoding="utf-8").splitlines()
        return next(i for i, line in enumerate(lines, 1)
                    if "calculateTotal(List<BigDecimal> prices, String coupon)" in line)

    def candidate(self, offset: int, summary: str, severity="P1", cat="data", conf=0.8, file=None, via=None):
        anchor = self.state["anchor"]
        cand = {"file": file or anchor["file"], "line": self.start_line() + offset if file is None else 6,
                "summary": summary, "failure_scenario": 'prices=[10.00], coupon="3" → 接口 500',
                "evidence": "total = total.divide(new BigDecimal(coupon));", "confidence": conf,
                "severity": severity, "category": cat}
        if self.rich:
            cand["failure_scenario"] += " " + XSS
        if via:
            cand["via"] = via
        return cand

    A = (7, "divide 没有传精度与舍入方式, 商除不尽时抛运行时异常", "P1", "data", 0.9)
    B = (7, "除法商除不尽时抛出运行时异常", "P2", "data", 0.6)
    C = (2, "new BigDecimal(0.1) 得到的是二进制浮点的精确展开, 费率不是 0.1", "P2", "data", 0.8)
    D = (8, "count++ 在并发请求下丢失更新", "P2", "concurrency", 0.55)

    def scripted(self, kind: str):
        st = self.state
        cur = st["cursor"]
        if kind == "chain":
            start = self.start_line()
            lines = self.anchor_file().read_text(encoding="utf-8").split("\n")
            ind = len(lines[start - 1]) - len(lines[start - 1].lstrip())
            end = next(i for i in range(start + 1, len(lines) + 1)
                       if lines[i - 1].strip() == "}" and len(lines[i - 1]) - len(lines[i - 1].lstrip()) == ind)
            return {"anchor_range": {"start": start, "end": end}, "summary": "Controller → calculateTotal → BigDecimal",
                    "nodes": [{"label": "OrderService.calculateTotal", "file": st["anchor"]["file"], "line": start,
                               "role": "anchor", "depth": 0, "note": "目标函数"},
                              {"label": "OrderService.calculateTotal(1)", "file": st["anchor"]["file"],
                               "line": start + 12, "role": "caller", "depth": 1, "note": "重载入口"}],
                    "edges": [{"from": "OrderService.calculateTotal(1)", "to": "OrderService.calculateTotal", "kind": "call"}],
                    "depth_limited": [], "unresolved": [], "tech": []}
        if kind == "check":
            examined = [{"where": st["anchor"]["file"] + ":19", "note": "divide 缺精度"}]
            if st["phase"] == "checklist":
                if self.rich:
                    idx = cur["item_index"]
                    return {"status": "found", "examined": examined,
                            "candidates": [self.candidate(1 + idx % 10, SUMS[idx % len(SUMS)],
                                                          SEVS[idx % 4], CATS[idx % 11], CONFS[idx % 4])],
                            "tech": [], "files_add": []}
                if cur["item_index"] == 1:
                    return {"status": "clean", "examined": examined, "candidates": [], "tech": [], "files_add": []}
                return {"status": "found", "examined": examined, "candidates": [self.candidate(*self.A)],
                        "tech": [], "files_add": []}
            return {"status": "found", "examined": examined, "candidates": [self.candidate(*self.B)], "tech": [], "files_add": []}
        if kind == "stack":
            declared = [d["name"] for d in st["stack"]["declared"]]
            items = [{"name": "spring-boot", "kind": "framework", "version": "3.2.0", "usage": "used",
                      "evidence": "pom.xml:8", "aliases": ["org.springframework.boot:spring-boot-starter-web"],
                      "declared_from": "pom.xml"},
                     {"name": "mybatis-plus", "kind": "orm", "version": "3.5.7", "usage": "declared",
                      "aliases": ["com.baomidou:mybatis-plus-boot-starter", "mp"], "declared_from": "pom.xml"},
                     {"name": "java", "kind": "language", "usage": "used", "evidence": "pom.xml:1"}]
            if self.rich:
                items.append({"name": "hutool", "kind": "util", "usage": "used", "evidence": "OrderService.java:18"})
            ignored = [{"name": name, "reason": "测试专用"} for name in declared
                       if not name.endswith(("starter-web", "mybatis-plus-boot-starter"))]
            return {"items": items, "ignored": ignored}
        if kind == "pitfalls":
            return {"items": [{"id": "hutool-str-empty", "tech": ["hutool"], "title": "hutool 示例条目",
                               "pitfall": "示例坑", "check": ["找调用", "看判空", "对照文档"], "category": "logic", "source": "示例出处"}]}
        if kind == "brief":
            return BRIEF
        if kind == "candidates":
            key = ANGLES[cur["item_index"]] if st["phase"] == "sweep" else "GAP"
            examined = [{"where": st["anchor"]["file"] + ":15", "note": "构造方式"}]
            if key == "GAP":
                if self.rich and cur["round"] == 2:
                    return {"angle": key, "status": "found", "examined": examined,
                            "candidates": [self.candidate(self.D[0], "补漏找到: count++ 非原子", self.D[2], self.D[3], self.D[4])]}
                return {"angle": key, "status": "clean", "examined": examined, "candidates": []}
            if self.rich:
                found = {"A": self.C, "D": self.C, "F": self.A, "T": self.D}
                if key in found:
                    return {"angle": key, "status": "found", "examined": examined,
                            "candidates": [self.candidate(*found[key])]}
                return {"angle": key, "status": "clean", "examined": examined, "candidates": []}
            table = {"A": [self.C], "C": [], "D": [self.C], "E": [], "F": [self.A], "G": [], "T": [self.D]}
            cands = [self.candidate(*spec) for spec in table[key]]
            return {"angle": key, "status": "found" if cands else "clean", "examined": examined, "candidates": cands}
        if kind == "verdicts":
            unit = next(u for u in cur["verify_units"] if not u["done"])
            if self.rich and unit["key"] == "b-001":
                return {"unit": unit["key"], "status": "agent_failed", "note": "验证子代理超时", "votes": []}
            by_id = {c["id"]: c for c in st["candidates"]}
            order = ["CONFIRMED", "PLAUSIBLE", "REFUTED", "CONFIRMED", "PLAUSIBLE"]
            votes = []
            for cid in unit["ids"]:
                verdict = order[int(cid[1:]) % 5] if self.rich else "CONFIRMED"
                severity = by_id[cid]["severity"]
                if not self.rich and by_id[cid]["summary"].startswith("count"):
                    severity = "P1"          # 单视角把 P2 判成 P1 → 触发补视角
                votes.append({"id": cid, "lens": unit["lens"], "verdict": verdict,
                              "evidence": "rate = new BigDecimal(0.1); // 引证", "severity": severity})
            return {"unit": unit["key"], "votes": votes}
        if kind == "details":
            kept = [c for c in st["candidates"] if c.get("kept")]
            new = [] if self.rich else [{"for": "checklist", "entry": {
                "id": "rate-construction", "title": "费率的构造方式", "statement": "看费率是怎么构造的。",
                "how": ["找构造调用"], "category": "data", "source": "本轮终审"}}]
            return {"details": [{"id": c["id"], "title": "标题 " + c["id"], "fix": "改用 BigDecimal.valueOf"} for c in kept],
                    "summary_bullets": ["先修费率", "除法要带精度", "终审补上了并发问题"],
                    "open_questions": ["费率从哪来"], "residual_risks": ["没跑并发测试"], "testing_gaps": [],
                    "new_knowledge": new}
        raise AssertionError(kind)
