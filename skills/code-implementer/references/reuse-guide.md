# 基础设施复用核查与 `reuse-plan.json` 规范

## 1. 什么先找复用，什么直接实现

遵循核心边界：**确定性极高的「小方法 / 工具类 / 业务无关逻辑」先找现成复用，没有就直接实现；业务强相关逻辑不要乱跨领域复用。**

| 类别 | 处理原则 | 典型示例 |
|---|---|---|
| **必查复用** | 先查 `knowledge/infra.md` / `infra.json`（无 wiki 时看 `im.py` 降级扫描结果）及已引入公共库（Hutool / Commons / Guava / MapStruct / dayjs / lodash-es / VueUse） | 日期格式化、字符串/集合判空与分组、分页/Bean 拷贝、金额精度换算、加解密与脱敏、分布式锁/缓存封装、统一异常断言、前端请求封装与防抖节流 |
| **没有就直接实现** | 复用清单确认没有现成实现时，直接写成当前类的私有小方法，**不为只有 1 处调用的逻辑顺手造通用框架** | 本特性专属的字段拼装、一次性格式转换 |
| **禁止乱复用** | 不同业务域看似相似但演进方向独立的规则，宁可各自清晰表达，不强行耦合 | 订单审批流 vs 请假审批流、不同业务的状态校验 |

## 2. `reuse-plan.json` 格式

写到 `<WORKSPACE>/docs/agentspace/code-implementer/reuse-plan.json` 后跑 `im.py plan --batch <path> -o <OUT_DIR>`：

```json
{
  "extra_files": [
    {
      "path": "src/main/java/com/demo/export/ExportStrategyHelper.java",
      "action": "create",
      "reason": "拆出导出格式组装逻辑，避免 ExportServiceImpl 超过 SRP-1/SRP-2 阈值"
    }
  ],
  "skeleton_gaps": [
    "详设 D009 要求提供下载链接过期校验，骨架未生成对应私有辅助方法，将在 B02 中补齐"
  ],
  "batches": [
    {
      "id": "B01",
      "title": "常量、枚举与数据层基础能力",
      "files": [
        "src/main/java/com/demo/export/ExportTaskStatusEnum.java",
        "src/main/java/com/demo/export/ExportTaskMapper.java"
      ],
      "todos": ["T001"],
      "design_ids": ["D003", "D004"],
      "req_ids": ["R001"],
      "split_notes": ["枚举方法保持单行查表"],
      "comment_points": ["状态枚举说明终态不可逆转"],
      "reuse": [
        {
          "symbol": "DateUtils.formatDay",
          "path": "src/main/java/com/demo/util/DateUtils.java",
          "usage": "生成导出文件名日期后缀"
        }
      ],
      "implement_directly": [
        {
          "what": "导出任务状态合法迁移判定表",
          "reason": "属于本特性领域状态机，业务强相关，直接写在状态枚举中"
        }
      ]
    }
  ]
}
```

### 脚本强制校验规则
- 每个从骨架抽取出的 `T001..Txxx` 必须且只能被认领一次（不得漏认领、不得重复认领）。
- `reuse` 中若填了 `path`，该文件必须真实存在于目标仓库内；若填了 `library`，须命中仓库依赖中已识别的公共库。
- `guard` 关卡会核验每个声明了 `reuse` 的符号是否真的出现在对应批次的源码文件中（防“计划写了复用、编码又手写一遍”）。
- `extra_files` 严禁包含 `pom.xml`、`package.json` 等构建配置文件。
