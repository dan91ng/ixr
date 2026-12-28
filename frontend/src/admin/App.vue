<script setup lang="ts">
import { type Component, computed, onMounted, onUnmounted, reactive, ref } from "vue";
import { ApiError, api, messageOf } from "../shared";
import Account from "./Account.vue";
import AddPort from "./AddPort.vue";
import Audit from "./Audit.vue";
import Backups from "./Backups.vue";
import Dashboard from "./Dashboard.vue";
import DnsServers from "./DnsServers.vue";
import Modal from "./Modal.vue";
import Notify from "./Notify.vue";
import Outlets from "./Outlets.vue";
import Pools from "./Pools.vue";
import Ports from "./Ports.vue";
import Revisions from "./Revisions.vue";
import Settings from "./Settings.vue";
import Tutorials from "./Tutorials.vue";
import Usage from "./Usage.vue";
import Users from "./Users.vue";
import { app, applyNow, load, useAction } from "./state";

const PAGES: Record<string, Component> = {
  dashboard: Dashboard, usage: Usage, outlets: Outlets, ports: Ports, pools: Pools, "add-port": AddPort, users: Users,
  settings: Settings, versions: Revisions, account: Account, dns: DnsServers, audit: Audit, backups: Backups, tutorials: Tutorials,
  notify: Notify,
};
const MENU: [string, [string, string][]][] = [
  ["概览", [["dashboard", "总览"], ["usage", "流量统计"]]],
  ["线路", [["outlets", "出口节点"], ["ports", "端口与分流"], ["pools", "自动选路"], ["dns", "DNS 解析"]]],
  ["用户", [["users", "用户管理"], ["tutorials", "使用教程"]]],
  ["系统", [["settings", "系统设置"], ["notify", "消息通知"], ["backups", "数据备份"], ["versions", "配置历史"], ["audit", "操作日志"]]],
];

const route = ref("dashboard");
const argument = ref("");
const menu = ref(false); // on a phone the menu is folded away
const here = computed(() => (route.value === "add-port" ? "ports" : route.value));
const closeMenu = (e: MouseEvent) => { if ((e.target as Element).closest("a, button")) menu.value = false; };
function readRoute() {
  const [name, arg = ""] = location.hash.replace(/^#\/?/, "").split("/");
  route.value = name in PAGES ? name : "dashboard";
  argument.value = arg;
  scrollTo(0, 0);
}
readRoute();

const loading = ref(true);
const problem = ref("");
const login = reactive({ username: "", password: "", code: "" });
const second = ref(false); // the password was right, now the code
const { busy, run } = useAction();
const applying = useAction();

async function open() {
  try {
    await load();
    problem.value = "";
  } catch (e) {
    problem.value = e instanceof ApiError && e.status === 401 ? "" : messageOf(e);
  } finally {
    loading.value = false;
  }
}
function startOver() { second.value = false; problem.value = login.password = login.code = ""; }
const signIn = () => run(async () => {
  try {
    await api("POST", "/auth/admin/login", login);
  } catch (e) {
    problem.value = messageOf(e);
    if (e instanceof ApiError && e.code === "code_needed") { second.value = true; problem.value = ""; }
    login.code = "";
    return;
  }
  startOver();
  await open();
}, true);
async function signOut() {
  await api("POST", "/auth/admin/logout").catch(() => {});
  app.me = null;
  app.data = null;
}
onMounted(() => { addEventListener("hashchange", readRoute); open(); });
onUnmounted(() => removeEventListener("hashchange", readRoute));
</script>

<template>
  <div v-if="loading" class="login-page"><p>正在打开…</p></div>

  <div v-else-if="!app.me || !app.data" class="login-page">
    <form class="box" @submit.prevent="signIn">
      <h1>登录后台</h1>
      <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
      <template v-if="!second">
        <div class="field"><label for="u">用户名</label><input id="u" v-model="login.username" autocomplete="username" required autofocus></div>
        <div class="field"><label for="p">密码</label><input id="p" v-model="login.password" type="password" autocomplete="current-password" required></div>
      </template>
      <template v-else>
        <p class="hint">打开手机验证器，输入 6 位数字。手机不在身边时，可以输入一个恢复码。</p>
        <div class="field"><label for="s">验证码</label><input id="s" v-model.trim="login.code" autocomplete="one-time-code" required @vue:mounted="({ el }: any) => el.focus()"></div>
      </template>
      <button class="btn" :disabled="busy">{{ busy ? "正在登录…" : "登录" }}</button>
      <button v-if="second" type="button" class="btn ghost" @click="startOver">返回</button>
      <div class="foot"><a href="/">用户页面</a></div>
    </form>
  </div>

  <div v-else class="shell">
    <header class="top"><span class="brand">{{ app.me.panel_name }}</span><button type="button" class="btn ghost" aria-controls="menu" :aria-expanded="menu" @click="menu = !menu">菜单</button></header>
    <aside id="menu" class="side" :class="{ open: menu }" @click="closeMenu">
      <div class="brand">{{ app.me.panel_name }}</div>
      <nav aria-label="主菜单">
        <section v-for="[group, items] in MENU" :key="group">
          <div class="nav-parent">{{ group }}</div>
          <a v-for="[id, text] in items" :key="id" :href="'#/' + id" :class="{ active: here === id }" :aria-current="here === id ? 'page' : undefined">{{ text }}</a>
        </section>
        <section>
          <div class="nav-parent">打开</div>
          <a href="/" target="_blank" rel="noopener">用户页面</a>
          <a v-if="app.me.monitor_url" :href="app.me.monitor_url" target="_blank" rel="noopener noreferrer">监控</a>
        </section>
      </nav>
      <div class="me">
        <div><a :class="{ active: route === 'account' }" href="#/account">账号安全</a><button type="button" @click="signOut">退出登录</button></div>
        <p>{{ app.me.username }} · {{ app.me.version }}</p>
      </div>
    </aside>
    <main class="main">
      <div v-if="app.data.problem" class="card flash err" role="alert"><div class="section-head"><b>{{ app.data.problem }}</b><button type="button" class="btn compact" :disabled="applying.busy.value" @click="applying.run(applyNow)">重新应用</button></div></div>
      <div v-if="app.data.waiting && !app.data.job" class="card flash warn" role="status"><div class="section-head"><b>有 {{ app.data.waiting }} 项修改已保存但还没有生效，应用时现有连接会断开几秒。</b><button type="button" class="btn compact" :disabled="applying.busy.value" @click="applying.run(applyNow)">立即应用</button></div></div>
      <div v-if="app.data.backup.problem && route !== 'backups'" class="card flash err" role="alert"><div class="section-head"><b>{{ app.data.backup.problem }}</b><a class="link" href="#/backups">查看</a></div></div>
      <div v-else-if="!app.data.backup.ready && route !== 'backups'" class="card flash warn" role="status"><div class="section-head"><b>还没有设置备份密码，现在没有自动备份。</b><a class="link" href="#/backups">去设置</a></div></div>
      <component :is="PAGES[route]" :argument="argument" />
    </main>
  </div>

  <Modal v-if="app.question" :title="app.question.title" @close="app.question.answer('')">
    <p>{{ app.question.text }}</p>
    <div class="end"><button type="button" class="btn ghost" @click="app.question.answer('')">取消</button><button v-for="b in app.question.buttons" :key="b.value" type="button" class="btn" :class="b.look" @click="app.question.answer(b.value)">{{ b.label }}</button></div>
  </Modal>
  <div v-if="app.message" class="toast" :class="{ bad: app.message.bad }" role="status">{{ app.message.text }}</div>
</template>
