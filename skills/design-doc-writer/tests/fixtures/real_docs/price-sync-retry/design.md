# price-sync-retry 详细设计

状态: Confirmed

## 功能概述

本特性把 `python -m inventory sync-prices` 从「单个 SKU 失败即中止整批」改为失败隔离的批量报价刷新：失败 SKU 按指数退避最多重试 3 次，重试用尽后向运维 Webhook 告警并记入失败清单，其余 SKU 照常更新并落盘。使用者是库存运维与值班人员；成功的样子：单个 SKU 的报价接口故障不再影响其它 SKU 的报价更新，失败通过告警、清单与退出码三路可见。

现状：`sync_prices` 对每个 SKU 只请求一次，任何异常直接中断整批，且 `cli.main` 中 `store.save()` 不再执行，已成功的更新也丢失（出处：`inventory/pricing.py`、`inventory/cli.py`）。

- 特性点：逐 SKU 失败隔离 / 指数退避重试（1s、2s、4s，最多重试 3 次）/ 运维 Webhook 告警 / 失败清单 `failed_skus.csv` / 退出码与 stderr 摘要
- 术语（沿用仓库 `CONTEXT.md` 的「库存项」「报价」，新增两条）：

**失败清单**:
仓库根的 `failed_skus.csv` 文件，记录最近一次同步中重试用尽仍失败的 SKU 与异常摘要。
_Avoid_: 失败报表、错误清单

**运维 Webhook**:
配置键 `alerts.webhook_url` 指向的运维侧 HTTP 端点，接收重试用尽后的失败汇总 POST。
_Avoid_: 告警接口、通知回调

- 改动面：

| 文件 | 改动 |
|---|---|
| inventory/pricing.py | 重试常量、`fetch_quote_with_retry`、`send_alert`、`sync_prices` 失败隔离改造 |
| inventory/report.py | 新增 `FAILED_COLUMNS`、`FAILED_SKUS_FILE` 常量 |
| inventory/config.py | `DEFAULTS` 新增 `alerts` 缺省对象 |
| inventory/cli.py | sync-prices 编排：落盘、写清单、告警、stderr 摘要、退出码 |
| tests/test_pricing.py | 旧中止测试按新语义改写 |

- 架构总览（下图回答：一次 sync-prices 涉及哪些部件）：

```mermaid
flowchart TD
    CLI[命令行 sync-prices] --> SYNC[报价同步 pricing]
    SYNC --> PRICE[报价接口]
    CLI --> STORE[库存 JSON 文件]
    CLI --> LIST[失败清单 failed_skus.csv]
    CLI --> HOOK[运维 Webhook]
```

结论：报价接口是唯一既有外部依赖，运维 Webhook 是新增旁路；库存文件与失败清单都是本地文件 IO。

## 核心逻辑说明

### 网络调用清单

| 调用方 | 目标（participant） | 类型 | 调用说明 |
|---|---|---|---|
| pricing.fetch_quote | 报价接口 | RPC | GET `price_api_url?sku=A-1` 获取单个库存项报价，超时 `price_api_timeout_s`（3s）；单 SKU 含重试最多 4 次请求 |
| pricing.send_alert | 运维 Webhook | RPC | POST JSON 失败汇总，超时复用 `price_api_timeout_s`（3s）；仅存在失败且 URL 已配置时调用 |

库存 JSON 文件与 `failed_skus.csv` 的读写是本地文件 IO，不是网络调用；本特性无数据库、缓存、MQ。

### 批量同步主流程

下图回答：单个 SKU 失败后批次如何继续，落盘、清单、告警与退出码各在何时产生。

```mermaid
sequenceDiagram
    participant CLI as 命令行
    participant SYNC as 报价同步
    participant PRICE as 报价接口
    participant STORE as 库存文件
    participant HOOK as 运维 Webhook
    CLI->>SYNC: sync_prices(store, root)
    loop 每个库存项
        SYNC->>PRICE: 取报价（含重试最多 4 次请求）
        PRICE-->>SYNC: 报价或失败
        alt 成功
            SYNC->>SYNC: 更新该项报价
        else 重试用尽
            SYNC->>SYNC: 记录失败 SKU 与异常摘要
        end
    end
    SYNC-->>CLI: 汇总（success_count、failed）
    CLI->>STORE: store.save() 落盘成功更新
    CLI->>CLI: 覆盖写失败清单 failed_skus.csv
    opt 存在失败且 webhook_url 已配置
        CLI->>HOOK: POST 失败汇总 JSON
        HOOK-->>CLI: 响应（失败仅 stderr 警告）
    end
    CLI->>CLI: stderr 摘要并按失败有无退出 0/1
```

结论：失败 SKU 保留旧报价不动，成功更新必然落盘；先写清单再告警，告警失败不影响清单与落盘；退出码只由失败有无决定。

### 单 SKU 重试与退避

下图回答：单个 SKU 的请求何时停止、失败之间等多久。

```mermaid
flowchart TD
    A[发起报价请求] --> B{成功?}
    B -->|是| C[返回报价]
    B -->|否| D[包装为 PriceSourceError]
    D --> E{已重试 3 次?}
    E -->|否| F[退避等待 1s/2s/4s]
    F --> A
    E -->|是| G[抛出 PriceSourceError]
```

结论：任何失败（网络错误、超时、HTTP 4xx/5xx、响应缺 `price` 字段或值非法）都走同一条重试路径；第 4 次仍失败则抛出 `PriceSourceError`，由 `sync_prices` 捕获记入失败汇总。第 n 次重试前等待 1s×2^(n-1)，用 `time.sleep` 顺序阻塞；参数为 `pricing.py` 模块常量 `RETRY_MAX = 3`、`RETRY_BASE_DELAY_S = 1`，无抖动（单进程顺序调用，无并发风暴）。`fetch_quote` 本身签名与行为不变，重试与异常包装在新函数 `fetch_quote_with_retry` 内完成。

## 接口设计

**CLI 子命令（行为变更）**

| 接口名 | 形态 | 入参 | 出参 | 退出码 |
|---|---|---|---|---|
| sync-prices | CLI 子命令 | 无；读 `inventory.json` 与库存文件 | stderr 一行摘要（成功 N / 失败 M / 清单路径）；更新库存文件；写 `failed_skus.csv`；有失败且已配置时 POST 告警 | 0 / 1 / 2 |

退出码码值表：

| 码值 | 含义 | 备注 |
|---|---|---|
| 0 | 全部成功 | 无失败 SKU |
| 1 | 存在失败 | 至少一个 SKU 重试用尽；清单与告警已产出 |
| 2 | 参数错误 | argparse 既有行为，不变 |

**内部函数（inventory/pricing.py）**

| 接口名 | 签名 | 入参 | 出参 | 异常 |
|---|---|---|---|---|
| 批量报价同步 | `dict sync_prices(Store store, Path root)` | store、root | `{"success_count": int, "failed": [{"sku": str, "error": str}]}` | 不再抛 PriceSourceError（失败隔离） |
| 单 SKU 重试取报价 | `dict fetch_quote_with_retry(str sku, Path root)` | sku、root | 报价 dict | PriceSourceError（重试 3 次用尽后） |
| 发送告警 | `None send_alert(list failed, int success_count, Path root)` | failed、success_count、root | 无；失败仅 stderr 警告 | 无（内部捕获全部异常，不重试） |
| 单次取报价（既有，不变） | `dict fetch_quote(str sku, Path root)` | sku、root | 报价 dict | urllib 原始异常（由重试层包装） |

**对外 HTTP 契约**

| 接口名 | 方法与路径 | 入参 | 出参 | 错误处理 |
|---|---|---|---|---|
| 取报价（既有） | GET `price_api_url?sku=A-1` | sku 查询参数 | JSON `{"price": 12.5}` | 任何异常或脏响应 → PriceSourceError → 重试 |
| 运维告警（新增） | POST `alerts.webhook_url` | JSON 体（见下） | 任意 2xx 视为成功 | 非 2xx 或异常 → stderr 警告，不重试 |

告警载荷示例：`{"failed_skus": [{"sku": "A-1", "error": "HTTP Error 500"}], "failed_count": 1, "success_count": 2}`；`error` 为最后一次异常摘要 `str(exc)`，`failed_count` 等于 `failed_skus` 长度。

**失败清单文件契约**

| 列 | 类型 | 说明 |
|---|---|---|
| SKU | 文本 | 失败库存项的 SKU |
| ERROR | 文本 | 最后一次异常摘要，不引入新业务错误码 |

路径常量 `report.FAILED_SKUS_FILE = "failed_skus.csv"`（仓库根），列头常量 `report.FAILED_COLUMNS = ["SKU", "ERROR"]`，复用 `report.write_csv` 写入。每次运行覆盖写：全部成功时写只有表头的空文件，保证清单永远反映最近一次运行。

**新增配置**

| 配置键 | 类型 | 缺省值 | 说明 |
|---|---|---|---|
| alerts.webhook_url | 字符串 | `""`（空串） | 运维告警端点；空串跳过告警。`DEFAULTS` 新增 `"alerts": {"webhook_url": ""}` |

`load_config` 为浅合并：用户配置的 `alerts` 对象整体替换缺省对象；当前 `alerts` 下仅一个键，无部分合并问题。不含 `alerts` 的旧配置文件不受影响（向后兼容）。

## 非功能性设计

**容量**：库存项量级为几十到几百；最坏单个失败 SKU 耗时 ≈ 4×3s 超时 + 7s 退避 ≈ 19s，整批时长随失败 SKU 数线性增长；顺序请求，无并发。

**性能**：单请求超时复用 `price_api_timeout_s`（3s）；退避用 `time.sleep` 阻塞等待，CLI 批处理任务可接受，无线上接口 P99 预算。

**安全**：`alerts.webhook_url` 可能含令牌，不得出现在 stderr 与日志中；清单与告警载荷仅含 SKU 与异常摘要，无敏感字段；URL 构造沿用既有 `urlencode`。

**可观测**：stderr 一行摘要（成功 N / 失败 M / 清单路径）与 Webhook 失败警告；重试过程不逐次打日志；失败清单与告警载荷即审计面。

## TDD 测试用例

既有 `test_sync_prices_stops_on_first_failure` 断言旧的中止语义，随新语义改写为 TC-003；测试沿用 pytest + monkeypatch + tmp_path 惯例，打桩 `fetch_quote`、`urlopen` 与 `time.sleep`。

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 全部成功 | 3 个库存项，报价接口全部成功 | 执行 sync-prices | 报价全部更新并落盘；退出 0；failed_skus.csv 只有表头 SKU,ERROR；无告警调用 | 核心逻辑说明、接口设计 |
| TC-002 | 重试后成功 | A-1 前 2 次失败、第 3 次成功 | 执行 sync-prices | A-1 报价更新；共 3 次请求；sleep 依次记录 1s、2s；退出 0 | 核心逻辑说明 |
| TC-003 | 重试用尽失败隔离 | A-1 连续 4 次失败，A-2 成功 | 执行 sync-prices | A-2 落盘、A-1 保留旧报价；清单含 A-1 与异常摘要；退出 1；stderr 摘要成功 1 / 失败 1 | 核心逻辑说明、接口设计 |
| TC-004 | 告警载荷正确 | 存在失败且 webhook_url 已配置 | 执行 sync-prices | POST 体的 failed_skus、failed_count、success_count 与失败一致；超时 3s | 接口设计 |
| TC-005 | 告警失败不影响主流程 | Webhook 调用抛异常 | 执行 sync-prices | 清单照常落盘、成功项照常保存、stderr 警告、退出 1 | 核心逻辑说明、非功能性设计 |
| TC-006 | 未配置跳过告警 | alerts.webhook_url 为空串且存在失败 | 执行 sync-prices | 无告警 HTTP 调用；清单照常写 | 接口设计 |
| TC-007 | 脏响应按失败处理 | 响应缺 price 字段 | 执行 sync-prices | 包装为 PriceSourceError 并重试，用尽后入失败清单 | 核心逻辑说明 |
| TC-008 | 全部成功覆盖旧清单 | 上次运行清单有记录，本次全部成功 | 执行 sync-prices | failed_skus.csv 被覆盖为只有表头 | 核心逻辑说明 |
| TC-009 | 空库存边界 | 库存项为空 | 执行 sync-prices | success_count 为 0、failed 为空；退出 0；只有表头的清单；无告警 | 核心逻辑说明、接口设计 |

## 决策与 ADR 索引

| ADR | 标题 | 关联问题 |
|---|---|---|
| — | 重试语义：首次失败后最多重试 3 次，单 SKU 最多 4 次请求，退避间隔 1s/2s/4s | Q001 |
| — | 任何失败一律重试（网络错误/超时/HTTP 4xx/5xx/脏响应），统一包装为 PriceSourceError | Q002 |
| — | 退避基础延迟 1s、倍率 2、无抖动；参数为模块常量 RETRY_MAX、RETRY_BASE_DELAY_S，不新增配置键 | Q003 |
| — | Webhook POST JSON（failed_skus/failed_count/success_count）；超时复用 price_api_timeout_s；失败不重试、stderr 警告后继续；缺省空串跳过告警但仍写清单 | Q004 |
| — | 失败清单复用 report.write_csv，列头 SKU,ERROR；固定路径仓库根 failed_skus.csv；每次运行覆盖写，全部成功时写只有表头的空文件 | Q005 |
| — | 存在失败 SKU 返回 1、全部成功返回 0；stderr 一行摘要；重试不逐次打日志；既有中止测试改写 | Q006 |

六项决策均为可逆的小取舍，未过 ADR 三重门，不写 ADR。
