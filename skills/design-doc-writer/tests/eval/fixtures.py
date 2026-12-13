"""评估夹具：一个合成的目标仓库 + 两份需求 + 用户剧本（persona）。

仓库 `inventory` 是一个纯 stdlib 的 Python 小库，故意留了可供调研的事实：
配置缺省值、只有一个重试都没有的外部报价接口、CSV 报表、命名规范文档、术语表。
"""
from __future__ import annotations

REPO_NAME = "inventory"

REPO_FILES = {
    "inventory/__init__.py": '"""inventory —— 小型库存管理库。"""\n\n__version__ = "0.3.0"\n',
    "inventory/config.py": '''"""配置读取：仓库根下的 inventory.json，缺省值在 DEFAULTS。"""
import json
from pathlib import Path

DEFAULTS = {
    "data_file": "data/inventory.json",
    "default_safety_stock": 10,
    "price_api_url": "https://prices.example.com/v1/quote",
    "price_api_timeout_s": 3,
}


def load_config(root: Path) -> dict:
    cfg = dict(DEFAULTS)
    path = root / "inventory.json"
    if path.is_file():
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    return cfg
''',
    "inventory/store.py": '''"""库存存储：一个 JSON 文件，整文件读写；没有并发控制。"""
import json
from pathlib import Path


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._data = {"items": {}}

    def load(self):
        if self.path.is_file():
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        return self

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")

    def add(self, sku: str, name: str, qty: int):
        item = self._data["items"].get(sku, {"sku": sku, "name": name, "qty": 0, "price": None})
        item["qty"] += qty
        item["name"] = name
        self._data["items"][sku] = item
        return item

    def items(self):
        return list(self._data["items"].values())

    def get(self, sku: str):
        return self._data["items"].get(sku)
''',
    "inventory/pricing.py": '''"""价格同步：逐个 SKU 调用外部报价接口。当前只请求一次，失败即抛错。"""
import json
import urllib.parse
import urllib.request

from .config import load_config


class PriceSourceError(Exception):
    """报价接口不可用或返回异常。"""


def fetch_quote(sku: str, root) -> dict:
    cfg = load_config(root)
    url = cfg["price_api_url"] + "?" + urllib.parse.urlencode({"sku": sku})
    with urllib.request.urlopen(url, timeout=cfg["price_api_timeout_s"]) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sync_prices(store, root) -> int:
    """给所有库存项刷新价格，返回成功条数。任何一个失败都会中断整批。"""
    ok = 0
    for item in store.items():
        quote = fetch_quote(item["sku"], root)
        item["price"] = quote["price"]
        ok += 1
    return ok
''',
    "inventory/report.py": '''"""报表导出：CSV，列头用大写蛇形。"""
import csv

ALERT_COLUMNS = ["SKU", "NAME", "QTY", "SAFETY_STOCK"]


def write_csv(path, columns, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows(rows)
''',
    "inventory/cli.py": '''"""命令行入口：python -m inventory <子命令>。

子命令：add / list / export / sync-prices
退出码：0 成功，2 参数错误（argparse）
"""
import argparse
import json
import sys
from pathlib import Path

from . import pricing, report
from .config import load_config
from .store import Store


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="inventory")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("qty", type=int)
    sub.add_parser("list")
    p = sub.add_parser("export")
    p.add_argument("csv_path")
    sub.add_parser("sync-prices")
    args = parser.parse_args(argv)

    root = Path.cwd()
    cfg = load_config(root)
    store = Store(root / cfg["data_file"]).load()
    if args.cmd == "add":
        store.add(args.sku, args.name, args.qty)
        store.save()
    elif args.cmd == "list":
        print(json.dumps(store.items(), ensure_ascii=False, indent=2))
    elif args.cmd == "export":
        rows = [[i["sku"], i["name"], i["qty"], cfg["default_safety_stock"]] for i in store.items()]
        report.write_csv(args.csv_path, report.ALERT_COLUMNS, rows)
    elif args.cmd == "sync-prices":
        pricing.sync_prices(store, root)
        store.save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
''',
    "tests/test_store.py": '''from pathlib import Path

from inventory.store import Store


def test_add_accumulates(tmp_path: Path):
    store = Store(tmp_path / "inventory.json")
    store.add("A-1", "螺丝", 3)
    store.add("A-1", "螺丝", 2)
    assert store.get("A-1")["qty"] == 5
''',
    "tests/test_report.py": '''from inventory.report import ALERT_COLUMNS, write_csv


def test_write_csv_header(tmp_path):
    path = tmp_path / "alerts.csv"
    write_csv(path, ALERT_COLUMNS, [["A-1", "螺丝", 1, 10]])
    assert path.read_text(encoding="utf-8").splitlines()[0] == "SKU,NAME,QTY,SAFETY_STOCK"
''',
    "tests/test_pricing.py": '''import pytest

from inventory import pricing


def test_sync_prices_stops_on_first_failure(tmp_path, monkeypatch):
    def boom(sku, root):
        raise pricing.PriceSourceError(sku)

    monkeypatch.setattr(pricing, "fetch_quote", boom)

    class Stub:
        def items(self):
            return [{"sku": "A-1", "price": None}]

    with pytest.raises(pricing.PriceSourceError):
        pricing.sync_prices(Stub(), tmp_path)
''',
    "inventory.json": '{\n  "default_safety_stock": 10\n}\n',
    "README.md": '''# inventory

小型库存管理库，纯标准库。

```
python -m inventory add A-1 螺丝 20
python -m inventory list
python -m inventory export alerts.csv
python -m inventory sync-prices
```

测试：`python3 -m pytest tests/`
''',
    "docs/开发规范.md": '''# 开发规范

- 函数与变量用 snake_case，类用 UpperCamelCase，常量用 UPPER_SNAKE_CASE。
- 业务错误码写成 `INV-<场景>-<原因>`，例如 `INV-EXPORT-WRITE`。
- CSV 报表的列头用 UPPER_SNAKE_CASE。
- 配置键用 snake_case，统一放在仓库根的 `inventory.json`，缺省值写在 `inventory/config.py` 的 `DEFAULTS`。
- 注释与文档用中文。
''',
    "CONTEXT.md": '''# 术语表

**库存项**:
仓库里一个 SKU 对应的一条记录，含名称、数量与最近一次报价。
_Avoid_: 物料、货品

**安全库存**:
低于它就算需要补货的数量阈值；每个 SKU 可单独配置，缺省用全局默认值。
_Avoid_: 最低库存、警戒线

**报价**:
外部报价接口返回的某个 SKU 的当前单价。
_Avoid_: 价格、单价
''',
}

BRIEFS = {
    "stock-alert": {
        "title": "库存预警",
        "text": ("仓库里的库存低于安全库存时要能被发现：每个 SKU 可以单独配安全库存，没配的用全局默认值；"
                 "要能在命令行里列出低于安全库存的 SKU，并导出成 CSV 报表。最好还能通知到人。"),
        "persona": [
            {"match": "邮件|短信|站内信|通知到人|推送", "answer": "本期不做任何通知，能在命令行查、能导出 CSV 就行"},
            {"match": "Excel|xlsx|PDF", "answer": "不做，只出 CSV"},
            {"match": "多语言|国际化|i18n", "defer": "下个版本再定"},
        ],
    },
    "price-retry": {
        "title": "价格同步重试与告警",
        "text": ("现在 `python -m inventory sync-prices` 只要有一个 SKU 的报价接口失败，整批就中止了。"
                 "希望失败的 SKU 按指数退避重试、最多 3 次；重试用尽后调用运维 Webhook"
                 "（配置里新增 alerts.webhook_url）告警，并把失败的 SKU 写成一份清单；其它 SKU 照常更新。"),
        "persona": [
            {"match": "邮件", "answer": "不做邮件，只用 Webhook"},
            {"match": "消息队列|MQ|Kafka", "answer": "不引入消息队列，保持简单"},
            {"match": "缓存", "answer": "不缓存"},
        ],
    },
}
