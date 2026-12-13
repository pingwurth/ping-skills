import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.Dependency;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.importer.ClassFileImporter;
import com.tngtech.archunit.lang.ArchCondition;
import com.tngtech.archunit.lang.ArchRule;
import com.tngtech.archunit.lang.ConditionEvents;
import com.tngtech.archunit.lang.EvaluationResult;
import com.tngtech.archunit.lang.SimpleConditionEvent;
import com.tngtech.archunit.library.GeneralCodingRules;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Deque;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.classes;

/**
 * code-skeleton-generator 的架构关卡（DIP-1 / DIP-2 / SRP-8 / BASE-5 / DIP-3）。
 *
 * 由 sk.py 按 rules/rules.json 渲染到 <WORKSPACE>/docs/agentspace/code-skeleton-generator/gen/ArchGate.java，
 * 用 ArchUnit 的 Plain Java 用法跑在编译产物上，不改宿主仓库的 pom，也不往里写测试：
 *   java -cp archunit.jar:slf4j-api.jar ArchGate.java <classes 目录,逗号分隔> <计划内的类,全限定名,逗号分隔> <启用的规则 id,逗号分隔>
 * 输出：没进范围的计划类每个一行 MISS\t<包名.类名>（有才出，先于 SCOPE）；SCOPE\t<导入的类数>\t<进了范围的计划类数（不同的顶层类）>；
 * 每条违规一行 VIOL\t<规则 id>\t<说明>，一条规则没违规时一行 PASS\t<规则 id>，末行 SUMMARY\t<违规数>；
 * 自己写的规则在说明末尾带「 @ 包名.类名」（违规所在的那个类），sk.py 拿它对回计划里的文件；
 * 一个类都导入不到、或计划内的类一个都不在编译产物里时只输出一行 ERROR\t<原因>。
 * 退出码：0 = 没有违规，1 = 有违规，2 = 出错（绝不能把「什么都没查到」报成通过）。说明文字里的 (Xxx.java:12) 由 sk.py 对回计划里的文件。
 *
 * 写规则的三条硬规矩（都是实测踩出来的，别改回去）：
 *  1. 自定义 ArchCondition 只能挂在 classes().that(..).should(..) 上。挂 noClasses() 时条件会被取反，违规全被吞掉、静默通过。
 *  2. that() 一个类都没匹配到时 ArchUnit 默认抛错，所以每条规则都要 allowEmptyShould(true)。
 *  3. GeneralCodingRules.* 是现成的 ArchRule，直接当规则用，不能再塞进 should()。
 */
public class ArchGate {
    static final String[] CONTROLLER = new String[] {{controller_annotations}};
    static final String[] SERVICE = new String[] {{service_annotations}};
    static final String[] PERSISTENCE_PKG = new String[] {{persistence_packages}};
    static final String[] PERSISTENCE_ANNOTATION = new String[] {{persistence_annotations}};
    static final String IMPL_SUFFIX = {{impl_suffix}};

    static boolean annotated(JavaClass jc, String... types) {
        for (String type : types) {
            // 元注解也认：@RestController 自己就标着 @Controller
            if (jc.isAnnotatedWith(type) || jc.isMetaAnnotatedWith(type)) {
                return true;
            }
        }
        return false;
    }

    /** 类所在的顶层类：嵌套类、匿名类跟外层同一个身份（controller 里的匿名类也是 controller）。 */
    static JavaClass topOf(JavaClass jc) {
        while (!jc.isTopLevelClass()) {
            JavaClass enclosing = jc.getEnclosingClass().orElse(jc);
            if (enclosing == jc) {
                break;
            }
            jc = enclosing;
        }
        return jc;
    }

    /** 顶层类的简单名：com.x.Outer$Inner$1 → Outer。 */
    static String topName(JavaClass jc) {
        String name = jc.getName();
        return name.substring(name.lastIndexOf('.') + 1).split("\\$")[0];
    }

    /**
     * 数组类的名字归到元素类型。ArchUnit 给数组类的名字是 JVM 描述符（[Lcom.x.X;、[[Lcom.x.X;），
     * 不是 com.x.X[]：按描述符剥，老写法也兼容。
     */
    static String elementName(JavaClass jc) {
        if (jc.isArray()) {
            return jc.getBaseComponentType().getName();
        }
        return jc.getName().replaceAll("\\[\\]+$", "");
    }

    /** 顶层类的全限定名：com.x.Outer$Inner$1、com.x.Outer[] → com.x.Outer。计划里的类按它对，不同包里的同名类才混不到一起。 */
    static String topQualifiedName(JavaClass jc) {
        return elementName(jc).split("\\$", 2)[0];
    }

    static final DescribedPredicate<JavaClass> IS_CONTROLLER = new DescribedPredicate<JavaClass>("是 controller") {
        @Override
        public boolean test(JavaClass jc) {
            return annotated(topOf(jc), CONTROLLER);
        }
    };

    static final DescribedPredicate<JavaClass> NOT_CONTROLLER = new DescribedPredicate<JavaClass>("不是 controller") {
        @Override
        public boolean test(JavaClass jc) {
            return !annotated(topOf(jc), CONTROLLER);
        }
    };

    // 包名用 ArchUnit 自己的「..包名..」写法：被依赖的类可能是没导入的桩，只有类型名，所以包名和注解两头都认
    static final DescribedPredicate<JavaClass> IN_PERSISTENCE_PKG = JavaClass.Predicates.resideInAnyPackage(PERSISTENCE_PKG);

    static final DescribedPredicate<JavaClass> IS_PERSISTENCE = new DescribedPredicate<JavaClass>("属于数据访问层") {
        @Override
        public boolean test(JavaClass jc) {
            return annotated(jc, PERSISTENCE_ANNOTATION) || IN_PERSISTENCE_PKG.test(jc);
        }
    };

    static final ArchCondition<JavaClass> NOT_DEPEND_ON_IMPL = new ArchCondition<JavaClass>("不依赖具体实现类") {
        @Override
        public void check(JavaClass item, ConditionEvents events) {
            for (Dependency dependency : item.getDirectDependenciesFromSelf()) {
                JavaClass target = dependency.getTargetClass();
                // 自身代理（@Lazy private XxxServiceImpl self;）是 Spring 事务自调用的惯用写法，不算违规。
                // 「自身」按全限定名比：不同包里的同名 Impl（各模块各有一份 XxxServiceImpl）互相依赖是真的违规
                // 数组字段有两种依赖：「depends on component type <X>」（目标是元素类型）与「has type <[LX;>」（目标是数组类，
                // 接口 / 枚举判定在它身上永远是 false）。只判前一种：每个数组字段必有它，一个字段也只报一次
                if (target.isArray()) {
                    continue;
                }
                String element = elementName(target);
                // 以 Impl 结尾的接口 / 枚举不是「具体实现类」，不报
                if (element.substring(element.lastIndexOf('.') + 1).endsWith(IMPL_SUFFIX)
                        && !target.isInterface() && !target.isEnum()
                        && !topQualifiedName(target).equals(topQualifiedName(item))) {
                    events.add(SimpleConditionEvent.violated(dependency,
                            dependency.getDescription() + " @ " + topQualifiedName(dependency.getOriginClass())));
                }
            }
        }
    };

    static final ArchCondition<JavaClass> IMPLEMENT_AN_INTERFACE = new ArchCondition<JavaClass>("实现接口") {
        @Override
        public void check(JavaClass item, ConditionEvents events) {
            if (!item.isInterface() && item.getAllRawInterfaces().isEmpty()) {
                events.add(SimpleConditionEvent.violated(item, item.getDescription() + " 没有实现任何接口 in ("
                        + topName(item) + ".java:0) @ " + topQualifiedName(item)));
            }
        }
    };

    /** 依赖方向：满足 source 的类，不得依赖满足 target 的类。 */
    static ArchCondition<JavaClass> notDependOn(final DescribedPredicate<JavaClass> target, String description) {
        return new ArchCondition<JavaClass>(description) {
            @Override
            public void check(JavaClass item, ConditionEvents events) {
                for (Dependency dependency : item.getDirectDependenciesFromSelf()) {
                    if (target.test(dependency.getTargetClass())) {
                        events.add(SimpleConditionEvent.violated(dependency,
                                dependency.getDescription() + " @ " + topQualifiedName(dependency.getOriginClass())));
                    }
                }
            }
        };
    }

    static final int MAX_CYCLE_DEPTH = 12;

    /** SRP-8：计划内的包之间不许有循环依赖。节点是包，边是「甲包里有个计划类依赖乙包里的计划类」。
     *  只看计划里的类：跨包的环一定至少经过两个计划里的类。
     *  不用 ArchUnit 的 slices：它按包名切，包名是「包含」关系时（com.x 与 com.x.controller）基包里的类不进任何切片，环就漏了。 */
    static ArchCondition<JavaClass> noPackageCycles(final JavaClasses scope) {
        return new ArchCondition<JavaClass>("计划内的包之间无循环依赖") {
            private final List<Cycle> cycles = packageCycles(scope);
            private final Set<String> reported = ConcurrentHashMap.newKeySet();  // 嵌套类跟外层同一个身份，一个类一条环只报一次

            @Override
            public void check(JavaClass item, ConditionEvents events) {
                String node = topQualifiedName(item);
                String pkg = packageOf(node);
                Set<String> targets = new HashSet<>();    // 这个类依赖到的、别的计划包
                for (Dependency dependency : item.getDirectDependenciesFromSelf()) {
                    targets.add(packageOf(topQualifiedName(dependency.getTargetClass())));
                }
                for (Cycle cycle : cycles) {
                    if (!cycle.packages.contains(pkg) || !targets.contains(cycle.nextAfter(pkg))) {
                        continue;
                    }
                    if (reported.add(node + " @" + cycle)) {
                        events.add(SimpleConditionEvent.violated(item,
                                "计划内的包成环：" + cycle + "（本类所在包 " + pkg + " 依赖了 " + cycle.nextAfter(pkg) + "） @ " + node));
                    }
                }
            }
        };
    }

    static String packageOf(String qualifiedName) {
        int dot = qualifiedName.lastIndexOf('.');
        return dot < 0 ? "" : qualifiedName.substring(0, dot);
    }

    /** 一条环：按顺序排列的包，最后一个包依赖回第一个。 */
    static final class Cycle {
        final List<String> packages;

        Cycle(List<String> packages) {
            this.packages = Collections.unmodifiableList(new ArrayList<>(packages));
        }

        String nextAfter(String pkg) {
            int at = packages.indexOf(pkg);
            return at < 0 ? null : packages.get((at + 1) % packages.size());
        }

        @Override
        public String toString() {
            return String.join(" → ", packages) + " → " + packages.get(0);
        }
    }

    /** 在计划类所在的包上找环：每条简单环经由它编号最小的包恰好找到一次。 */
    static List<Cycle> packageCycles(JavaClasses scope) {
        Map<String, String> packageOfNode = new LinkedHashMap<>();
        for (JavaClass jc : scope) {
            packageOfNode.put(topQualifiedName(jc), packageOf(topQualifiedName(jc)));
        }
        List<String> nodes = new ArrayList<>(new LinkedHashSet<>(packageOfNode.values()));
        Map<String, Set<String>> edges = new LinkedHashMap<>();
        for (JavaClass jc : scope) {
            String from = packageOfNode.get(topQualifiedName(jc));
            for (Dependency dependency : jc.getDirectDependenciesFromSelf()) {
                String to = packageOfNode.get(topQualifiedName(dependency.getTargetClass()));
                if (to != null && !to.equals(from)) {
                    edges.computeIfAbsent(from, k -> new LinkedHashSet<>()).add(to);
                }
            }
        }
        List<Cycle> cycles = new ArrayList<>();
        for (int start = 0; start < nodes.size(); start++) {
            walk(nodes.get(start), start, nodes, edges,
                    new ArrayDeque<>(Collections.singletonList(nodes.get(start))), cycles);
        }
        return cycles;
    }

    /** 从起点出发走简单路径，走回起点就是找到了一条环。只走编号不小于起点的包：这样每条环只从它最小的那个包起算一次。 */
    static void walk(String current, int start, List<String> nodes, Map<String, Set<String>> edges,
                     Deque<String> path, List<Cycle> cycles) {
        if (path.size() > MAX_CYCLE_DEPTH) {
            return;
        }
        for (String next : edges.getOrDefault(current, Collections.emptySet())) {
            if (next.equals(nodes.get(start))) {
                cycles.add(new Cycle(new ArrayList<>(path)));
            } else if (nodes.indexOf(next) > start && !path.contains(next)) {
                path.addLast(next);
                walk(next, start, nodes, edges, path, cycles);
                path.removeLast();
            }
        }
    }

    static final DescribedPredicate<JavaClass> IS_SERVICE = new DescribedPredicate<JavaClass>("带 @Service") {
        @Override
        public boolean test(JavaClass jc) {
            return !jc.isInterface() && annotated(topOf(jc), SERVICE);
        }
    };

    public static void main(String[] args) {
        String[] classDirs = args[0].split(",");
        final Set<String> names = new HashSet<>(Arrays.asList(args[1].split(",")));
        String[] enabled = args[2].split(",");

        JavaClasses all = new ClassFileImporter().importPaths(classDirs);
        JavaClasses scope = all.that(new DescribedPredicate<JavaClass>("声明在计划文件里的类") {
            @Override
            public boolean test(JavaClass jc) {
                return names.contains(topQualifiedName(jc));
            }
        });
        if (all.isEmpty() || scope.isEmpty()) {
            // 目录不存在时 importPaths 不报错、只是给个空集合：这里必须喊出来，不然「什么都没查到」会被当成通过
            System.out.println("ERROR\t" + (all.isEmpty()
                    ? "编译产物目录里一个类都没有：" + args[0]
                    : "计划内的类一个都不在编译产物里（" + args[0] + "）：先过编译关卡，或用 --classes 指对输出目录"));
            System.exit(2);
        }
        // 对账口径：SCOPE 的「计划内 N 个」数的是进了范围的不同顶层类（嵌套类、匿名类跟着外层算一个），
        // sk.py 拿它比计划条数——不然一个计划类的嵌套类能顶替一个真缺的计划类。没进范围的逐个点名（MISS），先于 SCOPE
        Set<String> present = new HashSet<>();
        for (JavaClass jc : scope) {
            present.add(topQualifiedName(jc));
        }
        List<String> wanted = new ArrayList<>(names);
        Collections.sort(wanted);
        for (String name : wanted) {
            if (!present.contains(name)) {
                System.out.println("MISS\t" + name);
            }
        }
        System.out.println("SCOPE\t" + all.size() + "\t" + present.size());

        Map<String, List<ArchRule>> rules = new LinkedHashMap<>();
        List<ArchRule> dip1 = new ArrayList<>();
        dip1.add(classes().that(IS_CONTROLLER).should(notDependOn(IS_PERSISTENCE, "controller 不依赖数据访问层"))
                .because("DIP-1 分层方向").allowEmptyShould(true));
        dip1.add(classes().that(NOT_CONTROLLER).should(notDependOn(IS_CONTROLLER, "其他类不依赖 controller"))
                .because("DIP-1 分层方向").allowEmptyShould(true));
        rules.put("DIP-1", dip1);
        List<ArchRule> dip2 = new ArrayList<>();
        dip2.add(classes().should(NOT_DEPEND_ON_IMPL).because("DIP-2 面向接口").allowEmptyShould(true));
        dip2.add(classes().that(IS_SERVICE).should(IMPLEMENT_AN_INTERFACE).because("DIP-2 面向接口").allowEmptyShould(true));
        rules.put("DIP-2", dip2);
        rules.put("SRP-8", Arrays.asList(classes().should(noPackageCycles(scope)).because("SRP-8 包间无环").allowEmptyShould(true)));
        // GeneralCodingRules.* 是现成的 ArchRule，直接当规则用（不能再塞进 should()）；它的 that() 子句是「访问了标准流的类」，
        // 没有类访问时就是零匹配，同样要 allowEmptyShould(true)
        rules.put("BASE-5", Arrays.asList(GeneralCodingRules.NO_CLASSES_SHOULD_ACCESS_STANDARD_STREAMS.allowEmptyShould(true)));
        rules.put("DIP-3", Arrays.asList(GeneralCodingRules.NO_CLASSES_SHOULD_USE_FIELD_INJECTION.allowEmptyShould(true)));

        int violations = 0;
        for (String id : enabled) {
            List<ArchRule> parts = rules.get(id);
            if (parts == null) {
                System.out.println("NOTE\t" + id + "\t没有这条规则");
                continue;
            }
            int before = violations;
            for (ArchRule rule : parts) {
                EvaluationResult result = rule.evaluate(scope);
                for (String detail : result.getFailureReport().getDetails()) {
                    System.out.println("VIOL\t" + id + "\t" + detail.replace("\n", " "));
                    violations++;
                }
            }
            if (violations == before) {
                System.out.println("PASS\t" + id);
            }
        }
        System.out.println("SUMMARY\t" + violations);
        System.exit(violations == 0 ? 0 : 1);
    }
}
