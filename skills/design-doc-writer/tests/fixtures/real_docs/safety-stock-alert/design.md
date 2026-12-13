# 安全库存告警 详细设计

状态: Confirmed

> 让低于安全库存的库存项能被发现：每个 SKU 可单独配阈值，没配的用全局默认；命令行能列出、能导出 CSV 报表。

## 功能概述

本特性为纯标准库 CLI 增加安全库存告警能力：`set-safety` 子命令维护每个库存项的安全库存阈值（可清除回退全局默认），`alerts` 子命令列出低于安全库存的库存项，`export` 子命令从全量导出改为只导出低库存行作为 CSV 报表。术语沿用仓库 `CONTEXT.md`：库存项、安全库存、报价。

- 特性点：每-SKU 安全库存配置（`set-safety`，含 `--clear`）、低库存列出（`alerts`，带退出码语义）、低库存 CSV 报表（`export` 过滤）

下图说明本特性在 CLI 与本地文件之间的整体结构。

```mermaid
flowchart TD
    U[仓管用户] --> CLI[inventory CLI]
    CLI --> CFG[inventory.json 全局配置]
    CLI --> DATA[(data/inventory.json 库存数据)]
    CLI --> ALERTS[alerts 子命令]
    CLI --> EXPORT[export 子命令]
    CLI --> SET[set-safety 子命令]
    ALERTS --> OUT1[stdout JSON 清单与退出码]
    EXPORT --> OUT2[CSV 报表文件]
    SET --> DATA
```

结论：三个子命令共用同一份库存数据与全局配置，判定逻辑收敛到一个函数。

## 核心逻辑说明

### 网络调用清单

无网络调用：本特性纯本地运行，仅读写本地文件（库存数据 `data/inventory.json`、全局配置 `inventory.json`、导出的 CSV 文件），不访问报价接口等任何远程服务；数据库与缓存章节已停用。

### 阈值解析与告警判定

下图回答「一个库存项到底用哪个安全库存、算不算低库存」。

```mermaid
flowchart TD
    A[库存项] --> B{safety_stock 字段存在}
    B -- 存在 --> C[生效阈值 = safety_stock]
    B -- 缺省 --> D[生效阈值 = default_safety_stock]
    C --> E{qty 小于生效阈值}
    D --> E
    E -- 是 --> F[计入低库存清单]
    E -- 否 --> G[不计入]
```

判定语义一行：`threshold = item.get("safety_stock", cfg["default_safety_stock"])`，低库存当且仅当 `item["qty"] < threshold`（伪代码，即严格小于）。

结论：贴线（qty 等于生效阈值）不计入；显式配置 0 表示该库存项永不告警（qty 非负时）。

库存项记录结构（`data/inventory.json` 的 items 内，JSON 文件非数据库，故记此处）：

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| sku | str | 主键 | 库存项唯一标识 |
| name | str | | 名称 |
| qty | int | | 当前数量，add 累计可为负 |
| price | number / null | | 最近一次报价（sync-prices 写入） |
| safety_stock | int | 可选，取值 >= 0 | 本特性新增；缺省即回退全局 `default_safety_stock`，存量数据零迁移 |

边界行为：

| 场景 | 行为 |
|---|---|
| qty 等于生效阈值 | 不计入（严格小于，Q002） |
| safety_stock 显式为 0 | 永不告警（qty 非负时） |
| 存量记录无 safety_stock 字段 | 回退全局默认，无需迁移 |
| qty 为负 | 正常参与判定，必然计入（阈值为非负） |

### set-safety 配置维护

下图回答 `set-safety` 的校验分支与落盘方式。

```mermaid
flowchart TD
    A[set-safety 子命令] --> B{SKU 存在}
    B -- 否 --> C[INV-SAFETY-NOTFOUND 退出码 3]
    B -- 是 --> D{携带 --clear}
    D -- 是 --> E[删除 safety_stock 字段]
    D -- 否 --> F{n 为非负整数}
    F -- 否 --> G[INV-SAFETY-INVALID 退出码 3]
    F -- 是 --> H[写入 safety_stock = n]
    E --> I[整文件写回数据文件]
    H --> I
    I --> J[退出码 0]
```

结论：SKU 不存在一律报错不创建（Q007），新库存项先走 `add`；`--clear` 删除字段而非写回默认值，之后全局默认调整时该库存项恢复跟随（Q008）。

### alerts 与 export 输出主流程

下图回答两条输出路径如何复用同一判定。

```mermaid
flowchart TD
    A[alerts 或 export 子命令] --> B[加载全局配置与库存数据]
    B --> C[逐库存项阈值判定]
    C --> D[低库存清单]
    D --> E1[alerts 输出 JSON 与退出码]
    D --> E2[export 调 write_csv 写报表]
```

结论：判定只算一次、两路消费；`export` 复用既有 `report.write_csv` 与 `ALERT_COLUMNS`，仅输入行从全量换成低库存清单（Q004）。

## 接口设计

CLI 子命令（非 HTTP 接口，四列含义改写为「子命令 | 参数 | 产物 | 错误码」）：

| 子命令 | 参数 | 产物 | 错误码 |
|---|---|---|---|
| alerts | 无 | stdout 打印低库存库存项 JSON 数组（字段 sku、name、qty、price、safety_stock，其中 safety_stock 为生效阈值）；退出码见下表 | — |
| export | csv_path | 低库存 CSV 报表，列头 `SKU,NAME,QTY,SAFETY_STOCK`（沿用 `ALERT_COLUMNS`） | — |
| set-safety | sku, n（int）或 sku 加 --clear | 库存项阈值更新并落盘；--clear 删除字段 | INV-SAFETY-NOTFOUND / INV-SAFETY-INVALID |

签名：`low_stock(items: list[dict], default_threshold: int) -> list[dict]`（新增 `inventory/alerts.py`，供 alerts 与 export 复用）；`Store.set_safety(sku: str, n: int) -> dict`；`Store.clear_safety(sku: str) -> dict`。

退出码码值表（全命令一致，写进各子命令 `--help`）：

| 码值 | 枚举名 | 含义 | 备注 |
|---|---|---|---|
| 0 | OK | 执行成功；alerts 无低库存 | 既有约定 |
| 1 | ALERTS_FOUND | alerts 存在低库存 | grep 风格，Q005 |
| 2 | USAGE | 参数错误（argparse） | 既有约定 |
| 3 | BIZ_ERROR | 业务错误（错误码见下表） | 本特性新增 |

业务错误码码值表（遵循 `docs/开发规范.md` 的 `INV-<场景>-<原因>`）：

| 错误码 | 场景 | 含义 | 备注 |
|---|---|---|---|
| INV-SAFETY-NOTFOUND | set-safety | SKU 不存在 | 报错不创建（Q007） |
| INV-SAFETY-INVALID | set-safety | n 为负数 | 非整数由 argparse 以退出码 2 拦截 |

未列入的运行时异常（如数据文件损坏）维持现状：未捕获异常、非零退出，不在本特性范围内新增处理。

## 非功能性设计

**容量**：库存项百级以内，单 JSON 文件整文件读写为既有形态，本特性不引入并发控制（沿用 `store.py` 现状）。

**性能**：全量内存遍历判定，毫秒级完成，无性能预算问题。

**安全**：CSV 报表只含 SKU、名称、数量与生效阈值，不含报价，无敏感信息外泄面。

**可观测**：`alerts` 退出码即机器可读信号（1 表示存在低库存），供 cron 与脚本直接判断。

## TDD 测试用例

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 阈值回退全局默认 | 记录无 safety_stock 字段，全局默认 10，qty 9 | 判定 | 计入低库存 | 核心逻辑说明 |
| TC-002 | 边界：贴线 | qty 等于生效阈值 10 | 判定 | 不计入 | 核心逻辑说明 |
| TC-003 | 每-SKU 覆盖优先 | safety_stock 为 3，qty 4，全局默认 10 | 判定 | 不计入 | 核心逻辑说明 |
| TC-004 | set-safety 正常设置 | SKU A-1 存在 | set-safety A-1 5 | 字段写入并落盘，退出码 0 | 接口设计 |
| TC-005 | set-safety SKU 不存在 | SKU X-9 缺失 | set-safety X-9 5 | INV-SAFETY-NOTFOUND，退出码 3 | 接口设计 |
| TC-006 | set-safety 负数 | n 为 -1 | set-safety A-1 -1 | INV-SAFETY-INVALID，退出码 3 | 接口设计 |
| TC-007 | 清除覆盖 | A-1 已有 safety_stock 字段 | set-safety A-1 --clear | 字段删除，判定回退全局默认 | 核心逻辑说明 |
| TC-008 | alerts 有低库存 | 存在低于阈值的库存项 | 运行 alerts | JSON 清单含该项，退出码 1 | 接口设计 |
| TC-009 | alerts 无低库存 | 全部库存项不低于阈值 | 运行 alerts | 空数组，退出码 0 | 接口设计 |
| TC-010 | export 只导低库存 | 3 个库存项中 1 项低于阈值 | export alerts.csv | CSV 表头 `SKU,NAME,QTY,SAFETY_STOCK` 加 1 行数据 | 接口设计 |
| TC-011 | 显式阈值 0 | safety_stock 为 0，qty 0 | 判定 | 不计入 | 核心逻辑说明 |

## 决策与 ADR 索引

| ADR | 标题 | 关联问题 |
|---|---|---|
| — | 本期不做通知，范围收窄为命令行列出与 CSV 导出 | Q001 |
| — | 告警判定用严格小于（qty 小于生效阈值） | Q002 |
| — | 每-SKU 阈值存库存项记录，set-safety 子命令维护 | Q003 |
| — | 新增 alerts 子命令；export 改为只导出低库存行 | Q004 |
| — | alerts 有低库存时退出码 1 | Q005 |
| — | set-safety 对不存在 SKU 报错不创建 | Q007 |
| — | set-safety --clear 清除覆盖、回退全局默认 | Q008 |
