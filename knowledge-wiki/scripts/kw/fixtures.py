"""自检用的样例与夹具仓文件（纯数据，没有逻辑）。"""

from __future__ import annotations




JAVA_SAMPLE = """package demo;

/** Web 配置。 */
public class WebConfig {
    private static final String KEEP_CONST = "KEEP_CONST";

    static {
        System.out.println("BIZ_STATIC");
    }

    // 业务入口
    @GetMapping(value = "/ping",
            produces = "application/json")
    public String ping(@RequestParam String name) {
        Runnable r = () -> { System.out.println("BIZ_LAMBDA"); };
        new Thread(r).start();
        return "BIZ_RETURN";
    }

    void plain() { int x = 1; }

    abstract static class Base {
        abstract void noop();
    }
}
"""


TS_SAMPLE = """/** 支持插件。 */
export const KEEP_CONST = 1;

/** 路由装配。 */
export const pingRoutes: FastifyPluginCallback = (app) => {
  app.get("/ping", async (req, reply) => {
    const r = await BIZ_HANDLER();
    return reply.send(r);
  });
  app.post("/ping", async (req, reply) =>
    sendEnvelope(reply, 503, { code: "WIRING_EXPR" }),
  );
};

/** 帮助函数。 */
export function helper(a: string): string {
  return BIZ_HELPER + a;
}

export const arrow = (a: number) => BIZ_ARROW + a;

interface Shape {
  kind: string;
}
"""


RUST_SAMPLE = """//! 模块说明。
use std::collections::BTreeMap;

/// 取数。
#[tauri::command]
pub fn get_items(state: State<'_, AppState>) -> Vec<String> {
    let m: BTreeMap<&str, &'static str> = BTreeMap::new();
    let s = "it's a 'quoted' { brace";
    println!("{}", BIZ_RUST);
    items(&state).into_iter().map(|x| format!("{x}")).collect()
}

fn items(state: &AppState) -> Vec<String> { vec![BIZ_ITEMS] }

struct Config {
    name: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn t_get_items() {
        assert_eq!(BIZ_TESTMOD, get_items(State::new()).len());
    }
}
"""


GO_SAMPLE = """// Package transport 装配。
package transport

type Server struct {
\tHandler http.Handler
}

// New 装配路由。
func New(h *Handlers) *Server {
\tmux := http.NewServeMux()
\tmux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
\t\tw.Write([]byte("BIZ_ANON"))
\t})
\tmux.HandleFunc("GET /items", wrap(h.Items))
\treturn &Server{Handler: withToken(mux)}
}

// withToken 加令牌闸。
func withToken(next http.Handler) http.Handler {
\treturn http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
\t\tif r.Header.Get("X-Token") != BIZ_TOKEN {
\t\t\tw.WriteHeader(401)
\t\t\treturn
\t\t}
\t\tnext.ServeHTTP(w, r)
\t})
}
"""


PY_SAMPLE = '''"""模块说明。"""
from typing import Annotated

KEEP_CONST = 1


@router.get("/ping")
async def ping(
    q: Annotated[str, Query(alias="q")] = "x: y",
) -> dict:
    """返回 pong。"""
    check(BIZ_BODY)
    return {"ok": True}


def helper():
    return BIZ_HELPER


def tail():  # type: ignore[no-untyped-def]
    return BIZ_TAIL
'''


VUE_SAMPLE = """<template>
  <view>{{ BIZ_TEMPLATE }}</view>
</template>

<script setup lang="ts">
import { useStats } from "../composables/useStats";
import type { Row } from "../types";

/** 行。 */
interface State {
  rows: Row[];
}

/** 报表页。 */
defineOptions({ name: "ReportsView" })

const props = defineProps<{
  id: number
}>()
const rows = ref(BIZ_ROWS);
const title = ref('')
await load(BIZ_AWAIT);
onMounted(() => {
  BIZ_MOUNTED;
});

/** 取数。 */
async function load() {
  return fetch(BIZ_FETCH);
}

const reset = () => {
  BIZ_RESET;
};
</script>

<style scoped lang="scss">
.reports { color: BIZ_COLOR; }
</style>
"""

VUE_OPTIONS_SAMPLE = """<template>
  <view>{{ BIZ_TEMPLATE }}</view>
</template>
<script>
import Dialog from "./Dialog";

/** 列表页。 */
export default {
  name: "UserList",
  components: { Dialog },
  props: { visible: Boolean },
  data() {
    return { list: BIZ_DATA };
  },
  watch: {
    visible(val) {
      this.$refs.dialog.show(BIZ_WATCH);
    }
  },
  methods: {
    /** 查询。 */
    query() {
      return BIZ_QUERY;
    }
  },
};
</script>
"""

ROUTE_SAMPLE = """// 路由
const routes = [
  { path: '/a', redirect: '/a/b' }, /* 注释里的 { path: '/x' } 不算 */
  { path: '/d', redirect: (to) => ({ path: '/a', query: to.query }) },
  {
    path: '/a',
    component: Layout,
    meta: { title: '模块 A' },
    children: [
      { path: 'b', component: () => import('@/views/a/b.vue') },
      { path: '', component: PageB },
      { path: 'c', component: (resolve) => require(['@/views/a/c.vue'], resolve) },
    ],
  },
  { path: `/c/${x}`, component: X },
];
const white = /\\/login(\\/)?/.test(to.path);
"""

FIXTURE = {
    "README.md": "# fixture\n",
    "Makefile": "help:\n\t@echo hi\n",
    "AGENTS.md": "# 原有说明\n\n保持不动。\n",
    "CLAUDE.md": "# 原有 CLAUDE.md\n",
    "svc/build.gradle.kts": 'plugins { id("org.springframework.boot") version "3.5.0") }\n',
    "svc/src/main/java/demo/api/PingController.java": """package demo.api;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

/** Ping 入口。 */
@RestController
public class PingController {
    private final PingService service;

    public PingController(PingService service) {
        this.service = service;
    }

    /** 回 pong。 */
    @GetMapping("/ping")
    public String ping() {
        return service.pong() + "BIZ_CONTROLLER";
    }

    private String helper() {
        return "BIZ_HELPER";
    }
}
""",
    "svc/src/main/java/demo/grpc/DemoGrpc.java": """package demo.grpc;

/** 模拟 proto 生成物的 gRPC 基类。 */
public final class DemoGrpc {

    /** 服务基类。 */
    public abstract static class DemoImplBase {

        /** RPC 桩。 */
        public void rpc(io.grpc.stub.StreamObserver<String> responseObserver) {
            throw new UnsupportedOperationException();
        }

        public final io.grpc.BindableService bindService() {
            throw new UnsupportedOperationException();
        }
    }
}
""",
    "svc/src/main/java/demo/api/DemoGrpcService.java": """package demo.api;

import demo.grpc.DemoGrpc;

/** gRPC 入口。 */
public class DemoGrpcService extends DemoGrpc.DemoImplBase {

    /** 处理 RPC。 */
    @Override
    public void rpc(io.grpc.stub.StreamObserver<String> responseObserver) {
        responseObserver.onNext("BIZ_GRPC");
        responseObserver.onCompleted();
    }

    private String helper() {
        return "BIZ_GRPC_HELPER";
    }
}
""",
    "svc/src/main/java/demo/api/PingService.java": """package demo.api;

import org.springframework.stereotype.Service;

/** 业务服务。 */
@Service
public class PingService {
    public String pong() {
        return "pong";
    }
}
""",
    "svc/src/main/java/demo/api/VersionService.java": """package demo.api;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 版本服务：Service 里的第二个，带着 PingService 没有的注解。 */
@Service
public class VersionService {

    /** 当前版本。 */
    @Transactional
    public String version() {
        return "v1";
    }
}
""",
    "svc/src/main/java/demo/model/Version.java": """package demo.model;

/** 版本号：顶层 record，登记表的默认角色不认它。 */
public record Version(String number) {
}
""",
    "svc/src/test/java/demo/infra/config/WebConfigTest.java": """package demo.infra.config;

class WebConfigTest {
    void t() {
        int x = BIZ_TESTCASE;
    }
}
""",
    "svc/src/main/java/demo/infra/config/WebConfig.java": """package demo.infra.config;

import org.springframework.context.annotation.Configuration;

/** Web 配置。 */
@Configuration
public class WebConfig {
    void wire() {
        int x = BIZ_WIRE;
    }
}
""",
    "svc/src/test/java/demo/api/PingControllerTest.java": """package demo.api;

class PingControllerTest {
    void t() {
        PingService s = new PingService();
        s.pong();
    }
}
""",
    "web/package.json": '{"name": "web", "dependencies": {"fastify": "^5.0.0"}}\n',
    "web/src/routes/ping.ts": """import type { FastifyPluginCallback } from "fastify";

/** Ping 路由。 */
export const pingRoutes: FastifyPluginCallback = (app) => {
  app.get("/ping", async (req, reply) => {
    return reply.send({ ok: "BIZ_ROUTE" });
  });
  app.get("/stats", stats);
};

/** 统计。 */
async function stats() {
  return BIZ_STATS_HANDLER;
}
""",
    "web/src/plugins/support.ts": """/** 支持插件。 */
export const support: FastifyPluginCallback = (app) => {
  void app.decorate("x", BIZ_PLUGIN);
};
""",
    "web/src/lib/util.ts": """// 工具函数——这些 .get() 不是路由注册：
// const v = headers.get("panel"); const o = byLayer.get("orders");
/** 文档示例也算数吗：scope.get('/orders', ...) 只是散文。 */
export function pick(map: Map<string, string>): string | undefined {
  return map.get("panel");
}
""",
    "ui/package.json": '{"name": "ui", "dependencies": {"react": "^19.0.0", "react-router-dom": "^7.0.0"}}\n',
    "ui/src/router.tsx": """import { createBrowserRouter, Routes, Route } from "react-router-dom";
import OrdersPage from "./pages/OrdersPage";
import SettingsPage from "./pages/SettingsPage";

export const router = createBrowserRouter([
  { path: "/", element: <OrdersPage /> },
  { path: "/settings", element: <SettingsPage /> },
]);

/** 旧式写法：路由注册在组件里。 */
export function LegacyRoutes() {
  const home = BIZ_HOME;
  return (
    <Routes>
      <Route path="/legacy" element={<OrdersPage />} />
    </Routes>
  );
}
""",
    "ui/src/pages/OrdersPage.tsx": """import { useOrders } from "../hooks/useOrders";

/** 订单页。 */
export default function OrdersPage() {
  const orders = useOrders();
  return <ul>{orders.map((o) => <li key={o.id}>{BIZ_PAGE}</li>)}</ul>;
}
""",
    "ui/src/pages/SettingsPage.tsx": """/** 设置页。 */
export default function SettingsPage() {
  return BIZ_SETTINGS;
}
""",
    "ui/src/router/index.js": """/** 只有 history，没有路由：不是漏识别。 */
export const history = createBrowserHistory();
""",
    "ui/src/hooks/useOrders.ts": """import { main } from "../../../bot/src/index";

/** 取订单。 */
export function useOrders() {
  main();
  return fetch("/api/orders" + BIZ_QUERY);
}
""",
    "ui/src/api/client.ts": """/** 接口客户端。 */
export function get(path: string) {
  return fetch(BIZ_URL + path);
}
""",
    "admin/package.json": '{"name": "admin", "dependencies": {"vue": "^3.5.0", "vue-router": "^4.4.0"}}\n',
    "admin/tsconfig.json": '{\n  // 别名\n  "compilerOptions": {\n    "paths": { "@/*": ["./src/*"] },\n  },\n}\n',
    "admin/src/router/index.ts": """import { createRouter, createWebHistory } from "vue-router";
import DashboardView from "../views/DashboardView.vue";

/** 路由表。 */
export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", name: "Dashboard", meta: { title: "仪表盘" }, component: DashboardView },
    { path: "/settings", component: () => import("@/views/SettingsView.vue") },
    { path: "https://example.com/docs", component: DashboardView },
    {
      path: "/account",
      component: DashboardView,
      children: [{ path: "profile", component: () => import("../views/ProfileView.vue") }],
    },
  ],
});
""",
    "admin/src/views/DashboardView.vue": """<script setup lang="ts">
import { useStats } from "../composables/useStats";

/** 仪表盘。 */
const stats = useStats(BIZ_STATS);
</script>

<template>
  <h1>{{ BIZ_TITLE }}</h1>
</template>
""",
    "admin/src/views/SettingsView.vue": """<script setup lang="ts">
/** 设置页。 */
const theme = BIZ_THEME;
</script>

<template>
  <p>{{ theme }}</p>
</template>
""",
    "admin/src/views/ProfileView.vue": """<script setup lang="ts">
/** 个人资料页。 */
const profile = BIZ_PROFILE;
</script>

<template>
  <p>{{ profile }}</p>
</template>
""",
    "admin/src/views/ReportsView.vue": """<script setup lang="ts">
import { useStats } from "../composables/useStats";

/** 报表页：路由由后端菜单下发，不在路由表里。 */
const rows = BIZ_REPORTS;
</script>

<template>
  <p>{{ rows }}</p>
</template>
""",
    "admin/src/views/ReportsForm.vue": """<script setup lang="ts">
/** 报表的表单，不是页面。 */
const form = BIZ_REPORTS_FORM;
</script>

<template>
  <p>{{ form }}</p>
</template>
""",
    "admin/src/routes.ts": """/** 兜底路由：对象不在数组里，路由表读不到，靠兜底正则补。 */
export const fallback = { path: "/fallback", component: DashboardView };

/** 守卫里的跳转目标不是路由。 */
export function guard(next) {
  next({ path: "/fallback" });
}
""",
    "admin/src/composables/useStats.ts": """/** 取统计。 */
export function useStats() {
  return fetch("/api/stats" + BIZ_STATS_QUERY);
}
""",
    "admin/src/views/build/index.vue": """<script setup lang="ts">
/** 构建记录页：目录恰好叫 build，不是产物。 */
const rows = BIZ_BUILD_PAGE;
</script>

<template>
  <p>{{ rows }}</p>
</template>
""",
    "internal/tsconfig/package.json": '{"name": "@demo/tsconfig", "files": []}\n',
    "bot/package.json": '{"name": "bot", "dependencies": {"discord.js": "^14.0.0"}}\n',
    "bot/src/index.ts": """/** 机器人入口：登记表里没有这个栈。 */
export const main = () => BIZ_BOT;

export const app = createRouter();

app.all("/hook", (c) => BIZ_BOT_HOOK);
""",
    "bot/src/server.ts": """/** 没登记的框架的接口：靠兜底正则扫出来的候选，同样不该悄悄消失。 */
export const router = makeRouter();

router.get("/bot/items", (ctx) => {
  ctx.body = BIZ_BOT_ROUTE;
});
""",
    "misc/package.json": '{"name": "misc"}\n',
    "misc/hook.go": """package misc

import "net/http"

// 没登记的那个模块里的接口。
func Hook(mux *http.ServeMux) {
\tmux.HandleFunc("GET /tool/hook", func(w http.ResponseWriter, _ *http.Request) {
\t\tw.Write([]byte("BIZ_MISC_HOOK"))
\t})
}
""",
    "inherited/package.json": '{"name": "inherited", "dependencies": {"@demo/web-starter": "^1.0.0"}}\n',
    "inherited/src/routes.ts": """import { Router } from "express";

/** 依赖由公司的脚手架带进来：自己的清单里没有 express。 */
export const r = Router();

r.get("/inherited/items", (req, res) => {
  res.send(BIZ_INHERITED);
});
""",
    "gateway/package.json": '{"name": "gateway", "dependencies": {"express": "^4.21.0", "@koa/router": "^12.0.0"}}\n',
    "gateway/src/app.js": """import express from "express";

/** Express 应用。 */
export const app = express();

app.get("/g/users", (req, res) => res.json(BUSINESS_USERS));
""",
    "gateway/src/koa.ts": """import Router from "@koa/router";

/** Koa 路由。 */
const router = new Router();

router.get("/k/items", (ctx) => {
  ctx.body = BIZ_KOA;
});
""",
    "gateway/src/client.js": """/** 前端式的接口封装：没有导入框架，.get("/…") 不是路由。 */
export const api = { get: () => request.get("/users") };
""",
    "ssr/package.json": '{"name": "ssr", "dependencies": {"fastify": "^5.0.0", "vue": "^3.5.0", "vue-router": "^4.4.0"}}\n',
    "ssr/tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}\n',
    "ssr/src/router.ts": """import { createRouter } from "vue-router";

/** 前端路由。 */
export const router = createRouter({
  routes: [{ path: "/ssr", component: () => import("@/views/Home.vue") }],
});
""",
    "ssr/src/server.ts": """/** 服务端：接口与前端路由在同一个包里。 */
export const api = async (app: FastifyInstance) => {
  app.get("/api/ping", async () => ({ ok: BIZ_SSR_PING }));
};
""",
    "ssr/src/api.ts": """/** 同一个包里另一种写法的接口：不是页面。 */
export const app = new Hono();

app.all("/api/any", (c) => c.text(BIZ_SSR_ANY));
""",
    "ssr/src/views/Home.vue": """<script setup lang="ts">
/** 首页。 */
const title = BIZ_SSR_HOME;
</script>

<template>
  <p>{{ title }}</p>
</template>
""",
    "umi/package.json": '{"name": "umi", "dependencies": {"react": "^19.0.0", "umi": "^4.0.0"}}\n',
    "umi/config/routes.ts": """/* eslint-disable */
// https://umijs.org/docs/guides/routes
/** umi 的路由配置。 */
export default [
  { path: "/user", routes: [{ name: "login", path: "/user/login", component: "./user/login" }] },
  { path: "/welcome", name: "welcome", component: "./Welcome" },
  { path: "/", redirect: "/welcome" },
];
""",
    "umi/src/pages/Welcome/index.tsx": """/** 欢迎页。 */
export default function Welcome() {
  return <h1>{BIZ_WELCOME}</h1>;
}
""",
    "umi/src/pages/user/login.tsx": """import { Form } from "./components/Form";

/** 登录页。 */
export default function Login() {
  return BIZ_UMI_LOGIN;
}
""",
    "umi/src/widgets/package.json": '{"name": "@demo/widgets", "main": "src/index.ts"}\n',
    "umi/src/widgets/router.ts": """// 依赖声明在上一层（umi/package.json）：这个包自己没声明依赖
export default [{ path: "/w", element: <Panel /> }];
""",
    "umi/src/widgets/Panel.tsx": """/** 面板页。 */
export const Panel = () => BIZ_PANEL;
""",
    "umi/src/pages/user/components/Form.tsx": """export const Form = () => BIZ_UMI_FORM;
""",
    "edge/package.json": '{"name": "edge", "dependencies": {"hono": "^4.0.0"}}\n',
    "edge/src/index.ts": """/** 边缘函数的接口（Hono）。 */
import { Hono } from "hono";

export const app = new Hono();

app.get("/api/hello", (c) => c.text(BIZ_EDGE));

const api = new Hono();
api.get("/api/v2", (c) => c.text(BIZ_EDGE2));
""",
    "mini/package.json": '{"name": "mini", "dependencies": {"@dcloudio/uni-app": "^3.0.0", "vue": "^3.4.0"}}\n',
    "mini/src/pages.json": """{
  // 页面清单
  "pages": [{ "path": "pages/index/index", "style": { "navigationBarTitleText": "首页" } }],
  "subPackages": [{ "root": "pages-order", "pages": [{ "path": "list" }] }],
}
""",
    "mini/src/pages/index/index.vue": """<script setup lang="ts">
/** 首页。 */
const title = BIZ_MINI;
</script>

<template>
  <view>{{ title }}</view>
</template>
""",
    "mini/src/pages-order/list.vue": """<script setup lang="ts">
import { load } from "../composables/load";

/** 订单列表。 */
const rows = load(BIZ_MINI_ROWS);
</script>

<template>
  <view>{{ rows }}</view>
</template>
""",
    "mini/src/pages-order/components/row.vue": """<template>
  <view>{{ BIZ_MINI_ROW }}</view>
</template>
""",
    "mini/src/composables/load.ts": """/** 取数。 */
export function load() {
  return uni.request({ url: BIZ_MINI_URL });
}
""",
    "mini/src/uni_modules/uni-badge/package.json": '{"name": "@dcloudio/uni-badge"}\n',
    "mini/src/uni_modules/uni-badge/uni-badge.vue": """<template>
  <view>{{ BIZ_UNI_MODULE }}</view>
</template>
""",
    "shop/package.json": '{"name": "shop", "dependencies": {"next": "^15.0.0", "react": "^19.0.0"}}\n',
    "shop/app/cart/page.tsx": """/** 购物车页。 */
export default function CartPage() {
  return <h1>{BIZ_CART}</h1>;
}
""",
    "shop/app/(group)/info/page.tsx": """/* 路由分组目录带括号：链接里要转义 */

/** 信息页。 */
export default function InfoPage() {
  return BIZ_INFO;
}
""",
    "shop/app/cart/route.ts": """/** 购物车接口。 */
export async function GET() {
  return Response.json(BIZ_CART_API);
}
""",
    "portal/package.json": '{"name": "portal", "dependencies": {"nuxt": "^3.13.0"}}\n',
    "portal/pages/about.vue": """<script setup lang="ts">
/** 关于页。 */
const version = BIZ_ABOUT;
</script>

<template>
  <p>{{ version }}</p>
</template>
""",
    "app/src-tauri/tauri.conf.json": '{"identifier": "demo.app"}\n',
    "app/src-tauri/Cargo.toml": "[package]\nname = \"app\"\n",
    "app/src-tauri/src/commands.rs": """//! 命令。
use tauri::State;

/// 取数：给界面的全部条目，取不到就给空的。
#[tauri::command]
pub fn get_items() -> Vec<String> {
    vec!["BIZ_RUST"]
}
""",
    "app/src/ipc.ts": """import { invoke } from "@tauri-apps/api/core";

/** 取数（上游调用点用例：入口名在别的文件里出现，所在函数另有调用方）。 */
export function loadItems(): Promise<string[]> {
  return invoke("get_items");
}

/** 页面装配。 */
export function mountPage(): void {
  void loadItems();
}
""",
    "api/go.mod": "module demo/api\n\ngo 1.22\n",
    "api/transport.go": """package api

import "net/http"

type Server struct {
\tHandler http.Handler
}

// New 装配。
func New() *Server {
\tmux := http.NewServeMux()
\tmux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
\t\tw.Write([]byte("BIZ_GO"))
\t})
\treturn &Server{Handler: mux}
}
""",
    "py/pyproject.toml": '[project]\nname = "py"\ndependencies = ["fastapi"]\n',
    "py/app/api/tasks.py": '''from fastapi import APIRouter

router = APIRouter()


@router.get("/tasks")
async def list_tasks() -> dict:
    """列表。"""
    return {"ok": "BIZ_PY"}
''',
    "py/libs/helpers/pyproject.toml": '[project]\nname = "helpers"\n',
    "py/libs/helpers/api.py": '''from fastapi import APIRouter

router = APIRouter()


@router.get("/helper")
async def helper() -> dict:
    """子包里的接口。"""
    return {"ok": BIZ_HELPER_PKG}
''',
    "proto/demo/v1/demo.proto": 'syntax = "proto3";\npackage demo.v1;\n\n// 服务。\nservice DemoService {\n  rpc Ping(PingRequest) returns (PingResponse);\n}\n',
    "db/migrations/V1__init.sql": "-- 初始化\nCREATE TABLE t (id int);\n",
    "openapi/openapi.yaml": "openapi: 3.0.0\npaths:\n  /ping:\n    get:\n      operationId: ping\n",
}
