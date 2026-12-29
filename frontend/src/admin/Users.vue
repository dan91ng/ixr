<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { STATUS, bytes, remaining, time } from "../shared";
import PageHead from "./PageHead.vue";
import UserForm from "./UserForm.vue";
import UserPanel from "./UserPanel.vue";
import { call, useAction } from "./state";

interface Row { id: number; username: string; display_name: string; status: string; used_bytes: number; quota_bytes: number | null; expires_at: string | null; port_count: number; line_count: number }
const summary = ref<{ total: number; active: number; port_grants: number; line_grants: number } | null>(null);
const list = ref<{ total: number; page_size: number; users: Row[]; system: Row[] } | null>(null);
const page = ref(1);
const typed = ref("");
const search = ref("");
const open = ref<number | null>(null);
const showSystem = ref(false); // accounts that hold old credentials; nobody signs in to them
const rows = computed(() => [...(list.value?.users ?? []), ...(showSystem.value ? list.value?.system ?? [] : [])]);
const { problem, run } = useAction();
const pages = computed(() => Math.max(1, Math.ceil((list.value?.total ?? 0) / (list.value?.page_size ?? 50))));

const load = () => run(async () => {
  const get = () => call("GET", `/users?page=${page.value}&q=${encodeURIComponent(search.value)}`);
  [summary.value, list.value] = await Promise.all([call("GET", "/users-summary"), get()]);
  if (page.value > pages.value) { page.value = pages.value; list.value = await get(); }
}, true);
function go(n: number) { page.value = n; open.value = null; load(); }
function find() { search.value = typed.value; go(1); }
const toggle = (id: number) => { open.value = open.value === id ? null : id; };
onMounted(load);
</script>

<template>
  <PageHead title="用户管理" hint="账号、流量额度、到期时间，以及能用哪些端口和线路" />
  <section class="summary">
    <div class="metric"><span>用户总数</span><b>{{ summary?.total ?? "—" }}</b></div>
    <div class="metric"><span>正常用户</span><b>{{ summary?.active ?? "—" }}</b></div>
    <div class="metric"><span>IXR 端口授权次数</span><b>{{ summary?.port_grants ?? "—" }}</b></div>
    <div class="metric"><span>IX 线路授权</span><b>{{ summary?.line_grants ?? "—" }}</b></div>
  </section>
  <section class="card"><h2>创建用户</h2><UserForm :user="null" @saved="load" /></section>

  <section class="section-head top-space"><h2>现有用户</h2><span class="hint">共 {{ list?.total ?? 0 }} 人 · 每页 {{ list?.page_size ?? 50 }} 人 · 点击展开编辑</span></section>
  <form class="actions search" @submit.prevent="find"><input v-model="typed" type="search" placeholder="搜索用户名或显示名称" aria-label="搜索用户"><button class="btn ghost">搜索</button></form>
  <div v-if="problem" class="card flash err" role="alert">{{ problem }}</div>
  <section v-if="list && !rows.length" class="card empty">{{ search ? "没有匹配的用户。" : "尚未创建用户。先在上方创建第一个用户。" }}</section>
  <section v-else-if="list" class="card flush">
    <div class="table-wrap">
      <table class="user-table">
        <thead><tr><th>用户</th><th>状态</th><th>已用流量</th><th>流量额度</th><th>剩余流量</th><th>到期时间</th><th>线路授权</th><th>操作</th></tr></thead>
        <tbody>
          <template v-for="u in rows" :key="u.id">
            <tr class="user-summary-row" :class="{ expanded: open === u.id }" @click="toggle(u.id)">
              <td><div class="user-identity"><b>{{ u.display_name }}</b><span>@{{ u.username }}</span></div></td>
              <td><span class="status" :class="u.status">{{ STATUS[u.status] }}</span></td>
              <td class="quota-value">{{ bytes(u.used_bytes) }}</td><td class="quota-value">{{ bytes(u.quota_bytes) }}</td><td class="quota-value">{{ remaining(u.used_bytes, u.quota_bytes) }}</td>
              <td class="quota-value">{{ time(u.expires_at, "长期有效") }}</td>
              <td><div class="actions"><span class="mini-pill">IXR {{ u.port_count }}</span><span class="mini-pill">IX {{ u.line_count }}</span></div></td>
              <td><button type="button" class="btn ghost compact" :aria-expanded="open === u.id" @click.stop="toggle(u.id)">{{ open === u.id ? "收起" : "编辑" }}</button></td>
            </tr>
            <tr v-if="open === u.id"><td colspan="8" class="inset"><UserPanel :id="u.id" @changed="load" /></td></tr>
          </template>
        </tbody>
      </table>
    </div>
  </section>
  <p v-if="list?.system.length" class="actions top-space"><button type="button" class="btn ghost" :aria-expanded="showSystem" @click="showSystem = !showSystem">{{ showSystem ? "收起" : "显示" }}旧系统凭证（{{ list.system.length }}）</button><span class="hint">旧系统留下的、不属于任何用户的连接凭证。确认没人使用后可以停用或删除</span></p>
  <nav class="actions top-space" aria-label="用户分页">
    <button v-if="page > 1" type="button" class="btn ghost" @click="go(page - 1)">上一页</button>
    <span class="hint">第 {{ page }} / {{ pages }} 页</span>
    <button v-if="page < pages" type="button" class="btn ghost" @click="go(page + 1)">下一页</button>
  </nav>
</template>
