# 双轮独立正交复核与增量复核口径

## 1. 为什么拆成两轮独立复核且放在规范检查前

- **Round 1（代码 vs 详设一致性）**：聚焦工程落地精确度——接口签名、HTTP 路径、入出参约束、错误码、状态迁移边、表字段/索引、缓存键/TTL/失效时机、网络调用时序、UI 状态与权限、`TC-xxx` 分支与 ADR 约束是否与详设分毫不差。
- **Round 2（代码 vs 需规全覆盖，独立于详设）**：刻意不喂详设文档，直接拿需规/PRD 倒查真实代码——专门拦截“详设本身漏掉了某条需规，导致骨架和代码跟着一起漏”的双盲问题，同时反向检查 `OUT` 范围未被越界偷做、`_Avoid_` 禁用术语未混入代码、业务决策 `Qxxx` 全部兑现。
- **Delta 增量复核（精修后自动触发）**：只有当规范/架构精修阶段实际改动了代码文件时才触发，仅复验被改文件关联的 `Dxxx`/`Rxxx` 义务项，确保拆方法、抽常量、修 Checkstyle 时没有把业务分支改丢。

## 2. 确定性防漂移保障

1. **原子义务账本**：`init` 先将两份文档拆成 `D001..D0nn` 与 `R001..R0mm`；自由格式文档可用 `im.py obligations --batch` 补充，确保 H2/H3 章节无一跳漏。
2. **硬探针先行（`im.py probe`）**：提前用纯 Python 扫全仓核对路由、表名、缓存键、权限串与 `_Avoid_` 词，未命中直接标 `[PROBE_MISS]` 置顶进审查 prompt。
3. **分批新鲜子代理（≤ 12 条/批）与强次序锁**：必须先通过 `im.py review-next --round <1|2|delta>` 落盘独立 prompt 并登记 `active_batch_ids`，再派只读子代理 `impl-reviewer` 审查提交；禁止越阶段或跳过 `review-next` 直接 `review-submit`。
4. **文档指纹守卫（`doc-drift`）**：`review-next` / `review-submit` / `check --stage full` / `finish` 均复算详设与需规的 SHA-256 指纹；中途修改文档将拦截（exit 1），须经核对后用 `im.py init --reset` 重建义务账本。
5. **同轮次跨批与双向回检**：每条 `MATCH` 绑定其证据文件与同 `plan` 批次同伴文件的快照哈希；同轮后续批次改码会自动标脏前批受影响项；Round 2 改码触发 Round 1 受影响 `Dxxx` 回检，Round 1 回检改码同样对称触发 Round 2 受影响 `Rxxx` 回检。
6. **4 重盘面验真（`im.py review-submit`）**：
   - 本批全部 `item_id` 一条不漏、不多、不重；
   - 每条 `MATCH` 必须带 ≥ 1 条目标实现文件白名单内的真实源码 `evidence`（禁止引用设计/需规文档自身），脚本亲自读盘核对 `quote` 在 `[line_start-2, line_end+2]` 中逐字存在；
   - 命中 `[PROBE_MISS]` 或 `[AVOID_HIT]` 却标 `MATCH` 的项若无非空 `probe_override_reason` 直接拒收；
   - `DOC_CONFLICT` 自动落入偏差仲裁表标 `待仲裁`，未由用户 `im.py resolve` 拍板前禁止进入下一阶段或收工（裁决 `code` 会自动回退到对应复核阶段并标脏该项，含 `delta` 轮次）。

## 3. 提交 JSON 格式（`review-submit --batch`）

```json
{
  "round": "1",
  "items": [
    {
      "item_id": "D001",
      "verdict": "MATCH",
      "evidence": [
        {
          "file": "src/main/java/com/demo/ExportController.java",
          "line_start": 18,
          "line_end": 24,
          "quote": "@PostMapping(\"/api/exports\")"
        }
      ],
      "probe_override_reason": "",
      "detail": "Controller 路由、入参 ExportCreateReqVO 与返回 taskId 与详设一致",
      "fix_hint": ""
    },
    {
      "item_id": "D002",
      "verdict": "MISSING",
      "evidence": [
        {
          "file": "src/main/java/com/demo/ExportServiceImpl.java",
          "line_start": 30,
          "line_end": 42,
          "quote": "public Long createExport(ExportCreateReqVO req)"
        }
      ],
      "probe_override_reason": "",
      "detail": "缺少同一订单未完成任务判重检查（详设要求返回 409）",
      "fix_hint": "在 insert 前按 orderId + status in (PENDING, RUNNING) 查询并抛 409 业务异常"
    }
  ]
}
```
