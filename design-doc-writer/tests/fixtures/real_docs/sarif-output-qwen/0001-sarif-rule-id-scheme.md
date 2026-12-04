# SARIF ruleId 采用每发现类别一规则 + 三档 level

sensitive-log-review 新增 SARIF 2.1.0 输出供 GitHub Code Scanning 上传，ruleId 是告警身份的一部分，上线后改动会使既有告警断链。决定按 8 个发现类别各设一条固定规则（SLR001…SLR008），level 分三档：高置信门禁类（violation/sensitive/tostring_sensitive/analyze）为 error，规范类（tostring/unqualified/miss_comments）为 warning，低置信 low 为 note；命中 tag 细节保留在 message 文本中。放弃按命中 tag 细分规则的方案：规则数随敏感词典增删膨胀且不稳定，每次词典维护都会造成告警身份漂移。

Status: accepted

## Considered Options
- 方案 A：每发现类别一条规则（SLR001…SLR008）+ 三档 level（选它：规则集稳定，词典增删不影响 ruleId，CI 可按 level 过滤与设告警策略）
- 方案 B：按命中 tag 细分规则（如 SENSITIVE:cardno 一规则）（弃：规则数随词典膨胀，词典维护即告警断链）

## Consequences
- 正面：ruleId 契约稳定，跨 commit / 跨词典版本告警跟踪不断链；level 与门禁置信分层一致。
- 负面/代价：同一类别下不同敏感词无法在 GitHub 侧按规则分策略，只能靠 message 文本与 level 区分。
