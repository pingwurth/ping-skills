# ontology + knowledge-wiki：开源社区调研（2026-12-11）

> 目的：给「ontology + knowledge-wiki 最佳实践方案」找依据。四路并行调研（代码本体与元模型、Java 抽取与图谱工具链、LLM 时代的代码知识库、企业落地模式），子代理读一手来源，主会话抽查关键引文。
>
> 核实标记：**✓** 主会话读过原文或接口；**○** 子代理读的，主会话没复核。star 数、最近推送日期是 2026-12-11 当天看到的，会过期。
>
> 配套：方案与实施计划的核心内容见 `DEVELOPERS.md` 的相关小节与 `ontology/core.json`；试点仓库的实测数据在 §7。

## 结论

1. **能干活的全是轻量 schema，OWL 推理在代码知识这个方向没有工业采用。** Kythe、SCIP、Joern、CodeQL、GitNexus、LSIF、KDM 各自的 schema 都是 protobuf / 属性图 / 关系表 / 常量 / JSON / XSD；完整的 OWL 只出现在休眠或纯论文的产物里（CodeOntology、Software Ontology、SEON）。
2. **和 knowledge-wiki 同构的系统走的是同一条路**：确定性事实层在下，LLM 叙事在上，按 diff 增量更新（CodeWiki、OpenWiki、Repowise、graphify）。
3. **knowledge-wiki 缺的三样，别人那里都有成熟形态可借**：类型化关系词表（GitNexus、CodeQL）、跨仓库实体模型（Backstage）、规则与基线冻结（jQAssistant、ArchUnit）。

## 一、代码本体与元模型（TBox 这一侧）

| 项目 | 出处 | 是什么 / schema 在哪 | 许可证、活跃度 | 核实 | 对本方案 |
|---|---|---|---|---|---|
| Kythe | https://kythe.io/docs/schema/ | 事实 + 边的图 schema：节点种类 anchor / file / package / record / interface / function / variable…，边 childof / defines / binding / ref / ref/call / extends / overrides / typed…；schema 文档是测试套件的一部分 | Apache-2.0，约 2.2k★，2026-12 仍活跃 | ○ | 借「锚点」模型：语义实体连到源码位置，区分定义与引用。图存储与服务那一套太重，不借 |
| SCIP | https://github.com/scip-code/scip | 语言无关的索引协议，schema 就一个 protobuf 文件（文档、符号串、出现处及其角色）；Java 走 scip-java | Apache-2.0，约 0.9k★，活跃 | ○ | 出现处（occurrence）模型最干净。不绑定外部格式 |
| LSIF | https://lsif.dev | JSON 的顶点与边 | 官网自述「不再积极维护，被 SCIP 取代」 | ○ | 好的交换格式也会被换掉：知识库不能硬绑别人的格式 |
| Joern CPG | https://docs.joern.io/cpgql/reference-card | 代码属性图：AST / CFG / DDG / PDG 多层叠加 | Apache-2.0，约 3.7k★ | ○ | 证明一套类型化属性图能喂很多种查询 |
| CodeQL | https://github.com/github/codeql 、https://codeql.github.com/codeql-standard-libraries/java/ | 按语言的关系库 schema；把框架入口建成一等事实（Spring 的请求映射方法、Bean、JAX-RS 资源类） | 查询库 MIT；CLI 单独授权，企业内部 CI 不能免费用 | ○ | 佐证「路由该是一等公民」。不引入 |
| CodeOntology | https://github.com/codeontology/parser | Java 源码的 OWL 本体，用 Spoon 抽取成 RDF 三元组；类到语句 / 表达式级 | GPL-3.0，约 30★，2021-10 起停更 | ○ | 不借：语句级粒度（抽 OpenJDK 8 要两个半小时）、传染性许可证、项目已死 |
| Software Ontology | https://dl.acm.org/doi/abs/10.5555/2637626.2637630 | Oberle 等的 Core Software Ontology（2006，基于 DOLCE） | 没有维护中的代码产物；简报里说的 GitHub 组织不存在 | ○ | 只是历史参考 |
| OMG KDM | https://www.omg.org/spec/KDM/ | 逆向工程的元模型（ISO/IEC 19506），CMOF + 11 个包的 XSD | 1.4 版（2016-12）之后没有新版本 | ○ | 委员会制定的元模型比它的工具生态活得久。不借 |
| FAMIX / Moose / VerveineJ | https://github.com/moosetechnology/Famix 、https://github.com/moosetechnology/VerveineJ | 语言无关的源码元模型：具名实体 + 源码锚点 + 关联实体（调用、继承、访问） | MIT，2026-12 仍活跃 | ○ | 借这个三分法 |
| GitNexus | https://github.com/abhigyanpatwari/GitNexus | 面向 AI 的代码图；节点与边类型显式列出，含 `HANDLES_ROUTE`、`EMITS_EVENT`、`FETCHES`、`ENTRY_POINT_OF`、`BINDS_EVENT_HANDLER` | 子代理读到的是 PolyForm Noncommercial；主会话查许可证时被接口限流，没核到 | ○ | 词表最接近要的东西。只借概念名，不抄 schema |
| C4 / Structurizr / LikeC4 | https://c4model.com 、https://docs.structurizr.com/dsl/language 、https://likec4.dev | 系统 / 容器 / 组件 / 代码四个抽象层级；关系带技术标签 | C4 是 CC BY 4.0 的方法，没有正式 schema | ○ | 借「系统 / 容器 / 组件」的分层用词 |
| jMolecules | https://github.com/xmolecules/jmolecules | 把 DDD 与架构风格写成 Java 注解，供 ArchUnit、jQAssistant、Spring Modulith 消费 | v1.9.0，活跃；许可证没核到 | ○ | 「注解即本体标记」：代码里明写的语义优先于启发式 |
| ArchiMate | https://www.opengroup.org/archimate-forum/archimate-overview | 企业架构建模语言，分层元模型 + XML 交换格式 | 3.2（2022-10） | ○ | 高度不对（EA 层），不借 |
| SEON、OMSAC | https://dl.acm.org/doi/10.1007/978-3-319-49004-5_34 、https://dl.acm.org/doi/10.1145/3444757.3485108 | 软件工程参考本体、微服务 OWL 本体 | 研究阶段，三元组库 | ○ | 不借 |

**这一侧的失败模式**

- 委员会元模型（KDM 的 11 个 XSD 包）活得比工具生态久，今天没有东西再生成它的实例。
- 语句 / 表达式级粒度（CodeOntology）：图巨大、没有消费方、抽取要几小时。
- 格式 churn：LSIF 大约三年就被 SCIP 取代。
- 本体填充本身是研究问题（x2OMSAC）：瓶颈在抽取质量，不在 schema 优雅。
- 许可证陷阱：GitNexus（非商业）、CodeOntology（GPL）。

## 二、Java 抽取与图谱工具链（ABox 这一侧）

| 项目 | 出处 | 能抽到什么 / 怎么跑 | 许可证、活跃度 | 核实 | 当什么用 |
|---|---|---|---|---|---|
| jQAssistant | https://github.com/jQAssistant/jqassistant 、https://jqassistant.github.io/jqassistant/current/ | 字节码 + POM 扫进带标签的属性图（类型、方法、字段、注解、`INVOKES`、`EXTENDS`、`DEPENDS_ON`）；「概念」是用 Cypher 推导高层信息的规则，「约束」是检测违规的查询；CLI 或 Maven 插件；内嵌 Neo4j | GPL-3.0（LICENSE 里没有例外）；2.10.0-RC2（2026-12-09） | ○ | 精度最高的抽取器，也是「事实 + 概念 + 约束」三分法的样板。运行期不引入（GPL、内嵌图库、要 JVM）；放开标准库约束时的首选升级路径 |
| jQAssistant Spring 插件 | https://github.com/jqassistant-plugin/jqassistant-spring-plugin | 可注入对象、`@ControllerAdvice`、`@Transactional` 等概念，依赖注入与分层约束；2.0.0 起移出主发行版，要手工配置；端点路由还得自己写 Cypher | GPL-3.0，活跃 | ○ | 说明「框架语义」永远要自己补规则 |
| jQAssistant 报告插件 | https://github.com/orgs/jqassistant-plugin/repositories | PlantUML、GraphML、SARIF 等导出 | 活跃 | ○ | 导出桥的参考 |
| Joern | https://github.com/joernio/joern | CPG 多层；Java 源码前端 javasrc2cpg（基于 JavaParser），支持 delombok；可导出 graphml / graphson / neo4jcsv / dot | Apache-2.0，约 3.6k★，2026-10 仍活跃；独立的 javasrc2cpg 仓库 2021 年归档 | ○ | 不值得：偏安全研究，JVM + Scala 运维负担 |
| OpenRewrite | https://github.com/openrewrite/rewrite 、https://docs.openrewrite.org/authoring-recipes/data-tables | 带类型标注的语法树；`mvn rewrite:dryRun` 只出补丁不改源码；数据表可导出 CSV | Apache-2.0（部分解析器与配方在商业层） | ○ | 可选的第二抽取器（只读报告）；自定义表要写 Java 配方代码 |
| Spoon | https://github.com/INRIA/spoon | 源码 AST + 注解 + 变换 API | CECILL-C + MIT，支持到 Java 25 | ○ | 自己写抽取器时才用 |
| JavaParser + JavaSymbolSolver | https://github.com/javaparser/javaparser | Java 1–25 的 AST；符号求解 | LGPL-3.0 / Apache-2.0 双许可 | ○ | 同上 |
| tree-sitter-language-pack | https://pypi.org/project/tree-sitter-language-pack/ | 426 种语法的语法树；**没有符号 / 类型解析** | MIT，活跃 | ○ | 相对现有扫描器不是升级（同一个精度档），还要 pip |
| Spring Boot Actuator | https://docs.spring.io/spring-boot/reference/actuator/endpoints.html | 运行期真值：`mappings`（全部 `@RequestMapping` 路径）、`beans`、`scheduledtasks` | 随 Spring Boot | ○ | **开发期的对拍基准**。结果随 profile 与条件装配变化，一次启动不等于全量 |
| Spring Modulith | https://docs.spring.io/spring-modulith/reference/documentation.html | Documenter 出 PlantUML（UML / C4）模块图；`ApplicationModules.of(...).verify()`（基于 ArchUnit） | 随 Spring | ○ | 模块视图与「验证即保鲜」的参考 |
| ArchUnit | https://github.com/TNG/ArchUnit 、https://www.archunit.org/userguide/html/000_Index.html | 包 / 类 / 层 / 切片间的依赖检查、环检测；`FreezingArchRule` 把存量违规记进 ViolationStore，之后只报新增 | Apache-2.0，v1.5.0 | ○ | 借基线冻结。代码级分层规则归它管（本仓库 `code-skeleton-generator` 已有 ArchUnit 关卡），这里不重造 |
| scip-java | https://github.com/scip-code/scip-java | javac 插件产出 SemanticDB，精确的定义与引用 | Apache-2.0，约 0.1k★ | ○ | 与编译耦合，没有 Spring 语义。不引入 |
| Kythe | https://kythe.io | 抽取 → 索引 → 服务多段流水线 | 没核到 | ○ | 运维负担大，不引入 |
| Serena | https://github.com/oraios/serena | LSP 代理（Java 用 Eclipse JDT LS），MCP 暴露找符号、找引用 | 应用 GPL-3.0，SolidLSP MIT | ○ | 交互式导航的补充，不是批量事实源 |
| ClassGraph | https://github.com/classgraph/classgraph | 字节码级 classpath 扫描（不加载类） | 没核到 | ○ | 自己写小程序时才用 |
| codanna / cocoindex-code / universal-ctags | https://github.com/bartolli/codanna 等 | 符号、调用图、语义检索、标签 | — | ○ | 关注名单；Java 深度未证实 |

**这一侧的失败模式**

- 落到已归档的仓库（独立的 javasrc2cpg、jQA 的 Spring 插件旧地址）就断定工具死了。
- 以为 jQAssistant 2.x 开箱就有 Spring 规则——2.0.0 起要手工加插件。
- 只读源码的扫描器（tree-sitter、正则词法）会漏**组合注解**（元注解了 `@RequestMapping` 的自定义注解）和 Lombok 生成的成员；读字节码的看得到 Lombok 产物，但丢了源码位置。
- scip-java / Kythe 在构建失败或代码生成没接进 javac 时什么都不产出。
- Actuator 的输出依赖 profile 与条件装配。
- 路由路径由常量拼出来时，任何图里的注解值都只是原始字符串，要自己做常量折叠。
- Joern 在大仓库上受 JVM 堆限制（有 OOM 的 issue，没有公开的内存数字）。

## 三、LLM 时代的代码知识库与图谱

| 项目 | 出处 | 它怎么做 | 许可证、活跃度 | 核实 | 对本方案 |
|---|---|---|---|---|---|
| KAG | https://github.com/OpenSPG/KAG | 「schema 约束的知识构建」：抽取受 schema 约束，属性归一、概念对齐、知识与原文分块互索引 | Apache-2.0，约 9.2k★，2026-11 仍活跃（仓库状态已核） | 仓库状态 ✓，README 引文 ○ | 借「先约束再抽取」。没有代码域的开源应用（只有供应链、风控、医疗），平台太重，不引入 |
| OpenSPG | https://github.com/openspg/openspg | KAG 底下的引擎：SPG schema、Builder、Reasoner | Apache-2.0，约 2.3k★，2025-07 之后没推送 | ○ | 只借概念 |
| CodeWiki | https://github.com/FSoft-AI4Code/CodeWiki | 分析器产出依赖图与产物索引，LLM「一个叶子模块一个 agent」对着图写页；`codewiki generate --update` 对比已存的图，只把 agent 派给受影响的模块 | MIT（README）；约 1.2k★，2026-06 仍有推送 | ✓ | 与 knowledge-wiki 同构，是不重写的佐证：`--update` 在 svelte 上一次增量 $0.34，全量 $21.48 |
| graphify | https://github.com/Graphify-Labs/graphify | 「代码用 tree-sitter AST 解析：确定性的，不用 LLM，什么都不离开本机」；「不是向量索引，没有 embedding」；每条连接标 `EXTRACTED`（源码里明写）或 `INFERRED`（解析推得）；god node 是枢纽节点 | Apache-2.0，约 15.7k★，2026-12 仍活跃 | ✓ | 借来源标记。它的 README 里没有「ontology」这个词 |
| AutoWiki（Factory） | https://factory.com/news/wiki | 多阶段多 agent；产物元数据里记提交号，后续运行按提交号 diff，只重生成受影响的页 | 商业产品 | ○ | 借「按提交号 diff、只重做受影响的页」 |
| OpenDeepWiki / deepwiki-open / GitDiagram / Repomix | https://github.com/AIDotNet/OpenDeepWiki 等 | LLM 为主的结构化程度不一的仓库 wiki | MIT，活跃 | ○ | 不借：没有结构化事实层，也没有引用与过期控制 |
| RepoAgent | https://github.com/OpenBMB/RepoAgent | AST 出全局结构与双向调用关系，LLM 写 docstring；git diff 增量 + pre-commit | Apache-2.0，2024-12 起停更 | ○ | 部分借（增量的外壳） |
| CodeBoarding | https://github.com/CodeBoarding/CodeBoarding | 静态分析抽代码关系，LLM 只负责命名和描述；`analysis.json`；按 `fingerprint.json` 增量 | MIT，活跃 | ○ | 「LLM 只命名不抽事实」与这里一致 |
| OntoGPT / SPIRES | https://github.com/monarch-initiative/ontogpt | 按 LinkML schema 逐类抽；「只要名字，再用 OAK 标注器把每个名字对到真实的本体」，「接不上的名字标 `AUTO:` 前缀，不猜」 | BSD-3-Clause，活跃 | ✓ | 借「不让 LLM 造标识符，接不上就标记」 |
| Text2KGBench | https://github.com/cenguix/Text2KGBench | 基准：按给定本体（概念、关系、定义域 / 值域约束）抽事实并保持忠实 | Apache-2.0，ISWC 2023 | ○ | 即使有约束，模型在定义域 / 值域上也会出错——所以抽完必须校验 |
| Graphiti | https://github.com/getzep/graphiti | 双时态知识图谱：新数据增量并入，旧事实「失效而不是删除」；自定义类型（本体）用 Pydantic 声明 | Apache-2.0，活跃 | ○ | 「失效而非删除」对应这里的过期状态 |
| GraphRAG | https://github.com/microsoft/graphrag | 社区发现 + 摘要 | MIT；README 自述「基本进入维护模式」；`update` 不处理删除 | ○ | 不借：索引贵，删除是已知缺口 |
| LightRAG | https://github.com/HKUDS/LightRAG | 轻量图谱 RAG | MIT，活跃 | ○ | 没有 schema 约束，不借 |
| CodexGraph / CodeRAG / RepoGraph | https://aclanthology.org/2025.naacl-long.7.pdf 、https://aclanthology.org/2025.emnlp-main.1187 、https://github.com/ozyyshr/RepoGraph | 把代码图当 agent 的接口或检索源 | 论文 / 研究代码 | ○ | 代码补全任务上，结构化检索稳定优于普通检索；论文正文没读，数字未核 |
| aider repo map | https://aider.chat/docs/repomap.html | tree-sitter 抽符号定义 + 文件依赖图 + 图排序，压成约 1k token 的仓库地图 | Apache-2.0 | ○ | 借「有预算的地图」；它没有公开开 / 关的消融数据 |
| agents.md | https://agents.md | README 写给人，AGENTS.md 补充 coding agent 需要的额外语境 | — | ○ | 与这里 `AGENTS.md` 路由块的做法一致 |

**这一侧的失败模式**

- 先自由抽取再清洗（OpenIE 式）：KAG 的立项动机就是这种噪声。
- 让 LLM 起的名字当持久状态、又没有签名约束：graphify 的社区标签在重新聚类后作废。
- 通用 god node 会污染枢纽排名，graphify 要靠 `--exclude-hubs` 压掉。
- 图数据库 + 向量库 + 社区摘要这一套又重又贵，旗舰项目都进了维护模式。

## 四、企业落地模式与标准

| 项目 / 来源 | 出处 | 要点 | 核实 | 对本方案 |
|---|---|---|---|---|
| Backstage 软件目录 | https://backstage.io/docs/features/software-catalog/descriptor-format 、https://backstage.io/docs/features/software-catalog/creating-the-catalog-graph/ | 实体种类 Component / API / Resource / System / Domain / Group / User；关系 `ownedBy`、`partOf`、`dependsOn`、`providesApi`、`consumesApi`；「捕捉人的心智模型，不该当成最终真源」；「建议只用自动化生成初稿，之后让人手工维护」 | 关键两句 ✓ | **借词表，不借平台**：声明归人，关系机器推 |
| Backstage TechDocs | https://backstage.io/docs/features/techdocs | 文档即代码，Markdown 放在仓库里 | ○ | 与这里一致 |
| 目录腐烂 | https://lunartech.ai/blog/building-an-internal-developer-platform | 「陈旧或不全的目录数据很快侵蚀信任；一旦开发者不再信任目录，他们就不再使用」 | ○ | 声明类元数据要自动化提议、人来确认，体检要报漂移 |
| Hogan 等《Knowledge Graphs》 | https://arxiv.org/abs/2003.02320 | ACM CSUR 2021 的综述：「查询改写足以支持轻量本体语言上的完整推理」，表算法式的描述逻辑推理「通常不用于大规模数据」 | ○（引文经二手摘要） | 轻量 schema + 查询改写，就是这里的做法 |
| SHACL / SKOS / JSON-LD | https://www.w3.org/TR/shacl 、https://github.com/RDFLib | 约束、受控词表、序列化 | ○ | 只借「形状校验」和「受控词表」两个想法，用 JSON 实现 |
| Palantir Foundry Ontology | https://palantir.com/docs/foundry/ontology/overview | 对象类型、链接类型、动作类型；「把现有数据源映射成本体里的对象、属性和链接」 | ○ | 借「数据源同步成类型化对象」。表示是私有的，没有标准导出 |
| OpenSPG / TypeDB / TerminusDB | https://github.com/openspg/openspg 等 | 类型化图数据库 | ○ | 不换平台；TerminusDB「schema 跟数据一起进版本库」是对的 |
| OSLC | https://open-services.net | 跨工具链接需求 / 测试 / 代码的 RDF 规范，不复制数据 | OASIS Core v3.0（2020），采用面窄 | ○ | 只留「跨工具的类型化链接」这一个想法 |
| ISO/IEC/IEEE 42010、arc42 | https://iso.org/standard/50508.html 、https://arc42.org/overview | 架构描述的概念模型；12 节的务实模板 | ○ | 卡片骨架与术语的来源 |
| Semantic MediaWiki | https://semantic-mediawiki.org/wiki/Help:Semantic_templates | 页面里的结构化标注经模板与表单承载，`#ask` 查询 | ○ | 「模板承载结构化」：卡片骨架就是这件事；它的教训是属性页全局类型会漂移 |
| OpenAPI → 知识图 | https://link.springer.com/article/10.1186/s40537-022-00600-8 、https://github.com/Open-MBEE/openapi-graph-extractor | 从契约文件派生接口实体 | ○ | 契约是实例来源：这里的 Feign 契约、proto 文件同理 |
| ContextMapper | https://github.com/ContextMapper/context-mapper-dsl | 限界上下文与上下文映射的 DSL | Apache-2.0，Eclipse 插件已停 | ○ | 记法参考；业务域用 JSON 规则 + 人确认 |
| OpenWiki | https://github.com/langchain-ai/openwiki | 「有据论断」指向带版本、带哈希的源码证据（`repo://src/server.ts#L40-L82`） | ○ | 与卡片的证据指纹同构 |
| Repowise | https://github.com/repowise-dev/repowise 、https://repowise.dev/guides/auto-wiki | 依赖图 + git 历史 + 决策；自动 wiki 引用精确的源码行段、按页打新鲜度分 | AGPL-3.0 | ○ | 同构，佐证不重写 |
| 文档过期检测 | https://dl.acm.org/doi/10.1109/ICSE55347.2025.00035 、https://chrisparnin.me/pdf/docable_FSE_20.pdf | 代码与注释不一致的检测与修正；可执行证据判断教程是否失效 | ○ | 内容指纹、行段锚点、论断级证据是已知有效的做法 |

**这一侧的失败模式**

- 目录腐烂是信任失败，不是数据失败。
- 描述文件与代码漂移：人不再编辑 `catalog-info.yaml` 时，它悄悄与代码分叉。
- 本体过度设计：完整 OWL 推理很少在大规模场景下使用，超出需要的建模带来「伪精度」。
- 私有本体锁定：Palantir 的类型没有标准导出。
- 规范与现实的缺口：没有哪个标准来源讲怎么对齐「契约推出的依赖图」与「运行期观察到的依赖图」。

## 五、社区共识

1. 轻量 schema 当数据；不上 OWL、推理器、三元组库。（§一、Hogan）
2. 声明与抽取分开：归属、业务域这类归人声明；调用、发布、读写这类关系由机器从代码推。（Backstage、Palantir）
3. 确定性事实层在下，LLM 叙事在上。（CodeWiki、graphify、CodeBoarding、aider）
4. 每条事实带证据锚点和来源标记。（Kythe / SCIP / FAMIX 的锚点；graphify 的 `EXTRACTED` / `INFERRED`；OpenWiki 的有据论断）
5. LLM 只在受控词表里挑名字，接不上就标记，不猜；抽完必须校验。（OntoGPT、KAG、Text2KGBench）
6. 保鲜按 diff：产物记版本，变了才重做受影响的部分。（CodeWiki、AutoWiki、Graphiti）
7. 治理 = 约束 + 基线冻结。（jQAssistant、ArchUnit、Spring Modulith）
8. 粒度止于方法 / 字段 / 路由，不下到语句。（§一的失败模式）

## 六、借 / 不借

**借：** 轻量 schema（JSON）｜声明与抽取分开｜证据锚点 + 来源（`extracted` / `inferred` / `declared`）｜不让 LLM 造标识符｜约束 + 基线冻结｜按 diff 保鲜｜Backstage 的词表（System / Domain / Component / API / Resource）｜入口是一等公民（CodeQL、GitNexus）。

**不借：** OWL / RDF / SHACL / 推理器｜图数据库（Neo4j、TypeDB、TerminusDB）｜运行期的 pip 或 JVM 依赖｜用 LLM 抽事实｜别人的交换格式（SCIP、LSIF）｜Backstage 平台｜Palantir 的动作类型｜Page Forms。

## 七、试点仓库实测（yudao-cloud 克隆，只读探针）

环境：`~/.cache/kw-yudao-20261130/wt`，CodeGraph 索引 197,125 个节点、114,126 条可信调用边、28,596 条弱边；登记表 330 个功能；主代码 7,400 个 Java 文件。探针只读：`codegraph.open_graph` 以 `mode=ro` 打开索引，其余是现成的 `cards.check_registry` 与 `Graph.closure`。

| 探针 | 结果 |
|---|---|
| Feign 契约 | 50 个接口、154 个契约方法（源码里 51 处 `@FeignClient`） |
| 功能 → 调出的契约（入口处理函数沿可信调用边走 3 层） | 330 个功能里 120 个有，共 286 条；首次够到的深度 1 / 2 / 3 层 = 73 / 97 / 116 |
| 契约 → 调用方 | 指向契约方法的调用边 1,125 条；`AdminUserApi.getUserMap` 174 处、13 个模块 |
| 与手写卡片对拍 | `system-user` 卡片第 10 节写「`getUserMap` 174 处、十四个微服务」——调用处数一致，模块数差的一个是 `trade`（它调的是别的方法）；卡片写调出 `ConfigApi.getConfigValueByKey`，探针一致 |
| Mapper → 表 | 607 个 Mapper 接口，584 个的泛型实参能解析到 `@TableName` 的类；243 个功能能走到带表的 Mapper |
| 表与卡片对拍 | `system-user` 触达 5 张表（`AdminUserDO`、`DeptDO`、`PostDO`、`UserPostDO`、`UserRoleDO`），是卡片第 3 节那 2 张的超集，多出的是只读引用 |
| 治理发现 | 24 个契约方法没有任何调用方（如 `TenantCommonApi.getTenantIdList`、`FileApi.createFile`、`SseSenderApi.send` 的四个重载） |
| 入口召回（粗） | `src/main` 下方法级映射注解 3,566 处，http_route 入口 3,599 条 |

方法上的两个事实：

- **契约接口要读源码认。** 索引的注解表里有 225 种注解简名（含 `Service`、`TableName`、`Cacheable`），但没有 `FeignClient`——带参数的多行注解没进注解表。契约方法的调用边倒是全的。
- **Mapper 到表的绑定要另读声明头。** `roles.type_decls` 给出的 `supers` 不带类型实参（`BaseMapperX`，不是 `BaseMapperX<AdminUserDO>`）。

**台账落地后的复核（同日晚，`kw.py ledger` 在同一个克隆上的结果，11.8 秒）。** 上表是只读探针的粗数，有三处被台账纠正：

| 项 | 探针 | 台账 | 差在哪 |
|---|---|---|---|
| 契约方法 | 154 | 127 | 探针按方法名记路由，把不带路由的 27 个成员（`FileApi.createFile(String)` 这类 default 重载、辅助方法）也算进去了 |
| 功能 → 调出的契约 | 120 个功能、286 条边 | 99 个功能、236 条边 | 探针数的是「到达的路径」，台账按边去重；台账还把接口方法 → 实现这一跳算成分发、不多占一层 |
| 没有调用方的契约方法 | 24 | 没有功能调到 54、无人调用 1、调用边没连上 12 | 探针只看了调用边：default 重载转调、测试里的调用、框架分发的调用方都没分清。真正无人调用的只有 `DictDataApi.validateDictTypeExists` |

其余实测：契约 50、数据表 574、主题 7、缓存 23、系统 25；边 = 提供契约 111、写表 782、读表 1319、用缓存 29；330 个功能里 263 个有依赖边、261 个碰到表。`system-user` 与手写卡片对得上（调出 `ConfigApi.getConfigValueByKey` 在 `AdminUserServiceImpl.java:553`）。22 条随机边人工核对，解出来的 19 条证据行都是真调用点或注解，3 条是 `unresolved:` 的主题名（变量）。

## 八、已知盲区

- **组合注解。** 自定义的、元注解了 `@RequestMapping` 的注解，源码级扫描认不出（jQAssistant 的 Spring 插件也有同一个 issue）。试点仓库没查过占比，公司仓库摸底时要专门查。
- **索引的注解表不全。** `@FeignClient` 完全没有；缓存注解只进了 79 个（源码里约 101 处）。所以事实抽取一律读源码，索引只用来取结构和调用边。
- **调用边是启发式的。** Java 的调用边靠名字和类型解析，会有错边、漏边；3 层之外够不到。
- **Lombok 生成的成员没有源码。** 引擎在模板层已经单列成 `generated` 计数；台账不受影响（台账到方法级）。
- **运行期才知道的事实。** 条件装配、反射、配置驱动的开关，静态扫描看不到；需要时用 Actuator 当对拍基准。
- **入口索引按方法名记契约的路由。** `entries.feign_triggers` 以方法名为键，重载的契约方法共用最后一个重载的路由，入口索引页上第二个重载的路由是错的。这是 0.3.14 起就有的问题，这次没改（改了入口索引的产物会变，要单独做并对拍）；台账自己按成员算路由。
- **同名方法一多，索引连不上边。** `SseSenderApi.send`、`WebSocketSenderApi.send` 各有 4 个重载，源码里到处在调，索引里一条调用边都没有；`AdminUserApi.selectById` 与 MyBatis-Plus 的 `selectById` 撞名，也一样。台账把它们单列成 `unlinked`，不算无人调用——这类契约的调用方要靠文本搜或读代码。
- **接口 → 实现在索引里占一条边。** 控制器调服务，索引记成「控制器 → 服务接口方法 → 实现方法」两跳，`call_depth: 3` 实际只剩两层。台账把这一跳算成分发；入口索引页的「深层可达」与 brief 的上游仍按跳数算。
- **主题名多半解不出来。** 试点仓库 3 处发布点全是 `kafkaTemplate.send(topic, …)` 这类变量，或 `redisMQTemplate.send(message)` 这种主题写在消息类上的写法；现有配方（取第 0 个字符串实参）对不上，都记成 `unresolved:`。订阅侧靠注解解得出来（7 个主题）。公司仓库摸底时要看消息框架的写法再定配方。
- **外部系统只到客户端类型。** `RestTemplate`、`WebClient`、`HttpUtil` 各一个节点，没有 URL 与服务名；要细到「调了哪个外部系统」，得按客户端的写法再加配方。
- **缓存名常量类不叫 `*Constants`。** 芋道的 `RedisKeyConstants` 是靠 static import 用的，第一版解不出来（32 处里 27 处）；现在按文件里的 import 找到类现读常量表。同包又不 import、又不叫这个名的常量类仍解不出来。

## 九、没查清的

- GitNexus、jMolecules 的许可证（GitHub 接口限流）。
- Spring Modulith、Kythe、ClassGraph、universal-ctags 的许可证没在页面上读到。
- Joern 在大仓库上的内存占用只有 issue 里的轶事证据。
- 代码图谱对 agent 问答（不是代码补全）的增益：RepoGraph、CodexGraph 的数字在论文里，没读正文；aider 没有公开仓库地图的消融。
- Backstage 的关系由哪些处理器推导、拼接节奏与真实漂移的关系，只有轶事证据。
- AutoWiki 有同名的学术论文与商业产品，这次只读了产品页。
