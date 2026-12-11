"""定位(输入拒收、各语言声明识别、类型名提示)、构建文件扫描、知识库的选择与合并。"""

from __future__ import annotations

import json
import shutil

import pytest

from fbf import buildfiles, config, knowledge, locate
from driver import make_repo


# ---- 输入 ----
@pytest.mark.parametrize("text,expected", [
    ("createOrder", (None, "createOrder")),
    ("OrderService.createOrder", ("OrderService", "createOrder")),
    ("OrderService::createOrder", ("OrderService", "createOrder")),
    ("Outer.Inner.name", ("Outer.Inner", "name")),
    ("  calculateTotal  ", (None, "calculateTotal")),
])
def test_合法输入(tmp_path, text, expected):
    assert locate.parse_target(text, tmp_path) == expected


@pytest.mark.parametrize("text", [
    "",                                   # 空
    "src/main/java/com/example/OrderService.java",   # 路径
    "src/",                               # 目录
    "*.java",                             # 通配符
    "OrderService.java",                  # 带扩展名
    "calculateTotal(",                    # 一段代码
    "帮我看看 calculateTotal",              # 一段话
    "OrderService.",                      # 没有函数名
    ".name",
    "OrderService<T>.name",
])
def test_只收函数名(tmp_path, text):
    with pytest.raises(locate.LocateError):
        locate.parse_target(text, tmp_path)


def test_当前目录下已存在的路径不收(tmp_path):
    (tmp_path / "calculateTotal").mkdir()
    with pytest.raises(locate.LocateError, match="已存在的路径"):
        locate.parse_target("calculateTotal", tmp_path)


# ---- 扫描 ----
def test_各语言的函数声明都认得(driver):
    assert [c["line"] for c in locate.scan(driver.repo, "apply_discount")["candidates"]] == [1]
    hit = locate.scan(driver.repo, "isNegative")["candidates"]
    assert hit[0]["type"] == "PriceRules" and hit[0]["lang"] == "jvm"
    assert [c["line"] for c in locate.scan(driver.repo, "applyDiscount")["candidates"]] == [1, 5]
    assert locate.scan(driver.repo, "applyDiscount")["candidates"][0]["lang"] == "js"


def test_重载与类型限定(driver):
    both = locate.scan(driver.repo, "calculateTotal")["candidates"]
    assert [c["line"] for c in both] == [13, 25]
    assert all(c["type"] == "OrderService" for c in both)
    assert locate.scan(driver.repo, "calculateTotal", "OrderService")["candidates"] == both
    assert locate.scan(driver.repo, "calculateTotal", "NoSuchType")["candidates"] == both   # 限定对不上就给全部
    # 调用点与字段不算声明
    assert len(locate.scan(driver.repo, "calculateTotal")["candidates"]) == 2
    assert "calculateTotal(prices, null)" in (driver.repo / both[0]["file"]).read_text(encoding="utf-8")


def test_给的是类型名时有提示素材(driver):
    found = locate.scan(driver.repo, "OrderService")
    assert found["candidates"] == [] and found["type_hits"][0]["line"] == 8
    assert locate.scan(driver.repo, "noSuchFunctionAnywhere") == {"candidates": [], "type_hits": []}


def test_非git目录也能扫(tmp_path):
    make_repo(tmp_path)
    shutil.rmtree(tmp_path / ".git")
    assert len(locate.scan(tmp_path, "calculateTotal")["candidates"]) == 2


def test_描述行(driver):
    cand = locate.scan(driver.repo, "isNegative")["candidates"][0]
    assert locate.describe(cand) == "src/main/java/com/example/PriceRules.java:6 — PriceRules — public static boolean isNegative(BigDecimal value) {"


# ---- 构建文件 ----
def test_构建文件扫描_取离锚点最近的(driver):
    declared = buildfiles.declared(driver.repo, "src/main/java/com/example/OrderService.java")
    by_name = {d["name"]: d for d in declared}
    assert set(by_name) == {"spring-boot-starter-web", "mybatis-plus-boot-starter", "spring-boot-starter-test"}
    assert by_name["mybatis-plus-boot-starter"]["version"] == "3.5.7"        # 属性替换
    assert by_name["spring-boot-starter-test"]["scope"] == "test"
    assert by_name["spring-boot-starter-web"]["group"] == "org.springframework.boot"
    assert all(d["source"] == "pom.xml" for d in declared)


def test_多种构建文件(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"dependencies": {"vue": "^3.4.0", "pinia": "^2.1.0"},
                                                      "devDependencies": {"vite": "^5.0.0"}}), encoding="utf-8")
    (tmp_path / "go.mod").write_text("module demo\n\ngo 1.22\n\nrequire (\n\tgithub.com/redis/go-redis/v9 v9.5.1\n)\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("flask==3.0.0\n# 注释\nrequests>=2.31\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["pydantic>=2.6", "httpx"]\n', encoding="utf-8")
    declared = buildfiles.declared(tmp_path, "x.py")
    by_name = {d["name"]: d for d in declared}
    assert by_name["vue"]["version"] == "^3.4.0" and by_name["vite"]["scope"] == "dev"
    assert by_name["github.com/redis/go-redis/v9"]["version"] == "v9.5.1"
    assert by_name["flask"]["version"] == "==3.0.0" and by_name["requests"]["version"] == ">=2.31"
    assert by_name["pydantic"]["version"] == ">=2.6" and by_name["httpx"]["version"] == ""
    assert len(declared) == 8


# ---- 知识库 ----
def _entry(pid, tech=("java",), **extra):
    return {"id": pid, "title": f"标题 {pid}", "pitfall": "坑", "check": ["查", "看", "对"], "category": "logic",
            "source": "出处", "tech": list(tech), **extra}


def test_条目校验():
    assert knowledge.validate_entry("pitfalls", _entry("ok-one"), "e") == []
    bad = knowledge.validate_entry("pitfalls", {**_entry("Bad_Id"), "category": "nope", "check": []}, "e")
    assert any("id" in m for m in bad) and any("category" in m for m in bad) and any("check" in m for m in bad)
    checklist = {"id": "c-one", "title": "t", "statement": "s", "how": ["h"], "category": "logic", "source": "x"}
    assert knowledge.validate_entry("checklist", checklist, "e") == []
    stripped = {k: v for k, v in checklist.items() if k not in ("statement", "how")}
    assert knowledge.validate_entry("checklist", stripped, "e") == [
        "e.statement 必须是非空字符串", "e.how 必须是非空数组"]
    word = config.BANNED_PROMPT_WORDS[0]
    assert any("禁用词" in m for m in knowledge.validate_entry("pitfalls", _entry("has-word", pitfall=word + "成立"), "e"))
    assert knowledge.validate_entry("pitfalls", _entry("no-versions", versions=""), "e") == []


def test_按技术键选踩坑项():
    pitfalls = [_entry("a", ["redis", "jedis"]), _entry("b", ["mybatis-plus", "mp"]), _entry("c", ["spring-boot"])]
    used = [{"name": "Redis", "aliases": ["lettuce"]}, {"name": "MP", "aliases": []}, {"name": "go", "aliases": []}]
    selected, uncovered = knowledge.select_pitfalls(pitfalls, used)
    assert [e["id"] for e in selected] == ["a", "b"]            # 大小写与别名归一后命中
    assert [i["name"] for i in uncovered] == ["go"]              # 没有任何条目覆盖的技术
    assert knowledge.select_pitfalls(pitfalls, [used[2]])[0] == []


def test_合并幂等_同id覆盖_带出处(tmp_path, monkeypatch):
    monkeypatch.setenv("FBF_HOME", str(tmp_path))
    knowledge.merge_learned("pitfalls", [_entry("one"), _entry("two", tech=["kotlin"])], {"run": "r1"})
    path = knowledge.learned_path("pitfalls")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert [e["id"] for e in data["pitfalls"]] == ["one", "two"]
    assert data["pitfalls"][0]["origin"] == {"run": "r1"}
    # 再合并一次: one 改了内容(覆盖)、two 原样(不重复)、three 新增
    knowledge.merge_learned("pitfalls", [{**_entry("one"), "title": "新标题"}, _entry("two", tech=["kotlin"]),
                                         _entry("three")], {"run": "r2"})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert [e["id"] for e in data["pitfalls"]] == ["one", "three", "two"]
    assert data["pitfalls"][0]["title"] == "新标题" and data["pitfalls"][1]["origin"] == {"run": "r2"}
    assert not list(tmp_path.rglob("*.tmp"))                    # 原子写, 不留临时文件
    with pytest.raises(knowledge.KnowledgeError):
        knowledge.merge_learned("pitfalls", [{"id": "Bad"}], {})
    # 坏文件直接报错, 不静默跳过
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(knowledge.KnowledgeError):
        knowledge.load_effective("pitfalls")


def test_基线与已学同id时基线优先(driver, monkeypatch):
    monkeypatch.setenv("FBF_HOME", str(driver.home))
    home = driver.home / "knowledge"
    home.mkdir(parents=True)
    (home / "tech-pitfalls.json").write_text(json.dumps(
        {"version": 1, "pitfalls": [_entry("jdk-boxed-identity-compare", title="x"), _entry("learned-one")]},
        ensure_ascii=False), encoding="utf-8")
    info = knowledge.load_effective("pitfalls")
    assert info["collisions"] == 1 and info["learned"] == 1
    assert [e["id"] for e in info["entries"]][-1] == "learned-one"
