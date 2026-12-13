// 本地 ESLint 规则（骨架形态）。sk.py 渲染 eslint.config.mjs 时把本文件原样拼在配置前面，
// 再在 plugins 里登记为 skeleton，规则名即 skeleton/todo-in-body、skeleton/stub-only。
// 本文件没有 export，不是模块：只是被拼接的一段源码。
// 构造函数不算（Java 侧也不查 CTOR_DEF：只做依赖赋值的构造函数没有 TODO）；
// 类属性上的箭头函数（handleChange = () => {...}）同理，它们不是「方法」。对象字面量里的函数（setup() {...}）照算。
const isNotAMethod = (node) => {
  const p = node.parent;
  return (
    !!p && ((p.type === "MethodDefinition" && p.kind === "constructor") || p.type === "PropertyDefinition")
  );
};

const skeletonPlugin = {
  rules: {
    // SKEL-1：有函数体的函数恰好一条行注释 TODO（写主干逻辑）。与 Java 侧同口径：
    // 只认行注释（块注释里的 TODO 不算），而且一条 TODO 只归它所在的最内层函数（函数套函数、lambda 里的是里层自己的）；
    // 构造函数与类属性上的箭头函数不算
    "todo-in-body": {
      meta: {
        type: "problem",
        schema: [],
        messages: { todo: "SKEL-1：函数体里要恰好一条 TODO 注释，写清本函数的主干逻辑" },
      },
      create(context) {
        const sourceCode = context.sourceCode;
        const fns = [];
        // 类方法、对象属性、Vue <script setup> 里的函数，它们的值都是这三种节点之一，所以只登记这三种
        const collect = (node) => {
          if (node.body && node.body.type === "BlockStatement" && !isNotAMethod(node)) fns.push(node);
        };
        return {
          "FunctionDeclaration, FunctionExpression, ArrowFunctionExpression": collect,
          "Program:exit"() {
            // 要等所有函数都见过了才能判断「最内层」，所以攒到最后一起算
            const todos = sourceCode
              .getAllComments()
              .filter((c) => c.type === "Line" && c.value.includes("TODO"));
            for (const fn of fns) {
              const [start, end] = fn.body.range;
              const own = todos.filter((c) => {
                if (c.range[0] < start || c.range[1] > end) return false;
                return !fns.some(
                  (other) =>
                    other !== fn &&
                    other.body.range[0] >= start &&
                    other.body.range[1] <= end &&
                    c.range[0] >= other.body.range[0] &&
                    c.range[1] <= other.body.range[1],
                );
              });
              if (own.length !== 1) context.report({ node: fn, messageId: "todo" });
            }
          },
        };
      },
    },
    // SKEL-2：函数体语句超过 max 条只提醒（骨架阶段疑似写了实现）
    "stub-only": {
      meta: {
        type: "suggestion",
        schema: [{ anyOf: [{ type: "object", properties: { max: { type: "number" } }, additionalProperties: false }, { type: "number" }] }],
        messages: { stub: "SKEL-2：函数体超过 {{max}} 条语句，骨架阶段疑似写了实现" },
      },
      create(context) {
        // 选项就是阈值本身（sk.py 渲染成 [严重度, 2]）；给了对象也认 { max }
        const first = context.options[0];
        const max = typeof first === "number" ? first : (first?.max ?? 2);   // {max: 0} 是合法语义（任何有体函数都提醒）
        const check = (node) => {
          if (!node.body || node.body.type !== "BlockStatement" || isNotAMethod(node)) return;
          if (node.body.body.length > max) context.report({ node, messageId: "stub", data: { max } });
        };
        return { "FunctionDeclaration, FunctionExpression, ArrowFunctionExpression": check };
      },
    },
  },
};
