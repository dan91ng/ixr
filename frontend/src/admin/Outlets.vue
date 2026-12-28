<script setup lang="ts">
import { computed, ref } from "vue";
import NodeForm from "./NodeForm.vue";
import SettingField from "./SettingField.vue";
import { type Node, app, call, change, setting, sure, useAction } from "./state";

const d = computed(() => app.data!);
const link = ref("");
const line = ref(true);
const form = ref<{ node: Record<string, any>; id: number | null; notes: string[] } | null>(null);
const { busy, problem, run } = useAction();
const row = useAction();

const importLink = () => run(async () => {
  const r = await call("POST", "/nodes/parse", { link: link.value.trim() });
  form.value = { node: r.node, id: null, notes: r.notes };
  link.value = "";
}, true);
const edit = (n: Node) => row.run(async () => { form.value = { node: await call("GET", `/nodes/${n.id}`), id: n.id, notes: [] }; });
const setLine = (n: Node) => row.run(() => change("PUT", `/nodes/${n.id}/line`, { enabled: !n.line_id }));
const remove = (n: Node) => row.run(async () => {
  await sure("删除出口", `确定删除出口“${n.name}”？`, "删除");
  await change("DELETE", `/nodes/${n.id}`);
});
</script>

<template>
  <section class="hero"><h1>统一出口管理</h1><p>监听端口 {{ setting("entry.ix_port") ?? "未设置" }} · 连接地址 {{ setting("entry.ix_address") ?? setting("entry.ixr_address") ?? "未设置" }}</p></section>
  <div class="summary top-space">
    <div class="metric"><span>全部出口</span><b>{{ d.nodes.length }}</b></div>
    <div class="metric"><span>IX 线路</span><b>{{ d.nodes.filter((n) => n.line_id).length }}</b></div>
    <div class="metric"><span>IXR 专用</span><b>{{ d.nodes.filter((n) => !n.line_id).length }}</b></div>
    <div class="metric"><span>用户</span><b>{{ d.user_count }}</b></div>
    <div class="metric"><span>监听端口</span><b>{{ setting("entry.ix_port") ?? "—" }}</b></div>
  </div>
  <div class="card">
    <div class="section-head"><h3>新增出口节点</h3><button type="button" class="btn ghost" @click="form = { node: {}, id: null, notes: [] }">手动新增</button></div>
    <form class="line-form" @submit.prevent="importLink"><input v-model="link" required placeholder="在此粘贴 vmess:// 链接…" aria-label="vmess 链接"><button class="btn" :disabled="busy">添加</button></form>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <label class="check"><input v-model="line" type="checkbox" :disabled="!setting('entry.ix_port')"> 同时加入 IX 线路</label>
    <span v-if="!setting('entry.ix_port')" class="hint">（要先在下方填写监听端口）</span>
  </div>
  <div class="card flush">
    <div class="section-head pad"><h3>全部出口节点</h3><span class="hint">IX 线路可以授权给用户</span></div>
    <div class="table-wrap">
      <table class="usage-table">
        <thead><tr><th>出口名称</th><th>落地地址</th><th>传输</th><th>状态</th><th>IX 线路</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="n in d.nodes" :key="n.id">
            <td><button type="button" class="link" @click="edit(n)">{{ n.name }}</button></td>
            <td>{{ n.address }}:{{ n.port }}</td><td>{{ n.network }}{{ n.tls ? " + TLS" : "" }}</td>
            <td><span class="status-badge" :class="n.enabled ? 'on' : 'off'">{{ n.enabled ? "已启用" : "已停用" }}</span></td>
            <td>{{ n.line_id ? `已开通 · ${n.grants} 个授权` : "未开通" }}</td>
            <td><div class="actions">
              <button type="button" class="btn ghost compact" :disabled="row.busy.value" @click="setLine(n)">{{ n.line_id ? "关闭线路" : "开通线路" }}</button>
              <button type="button" class="btn compact" :disabled="row.busy.value" @click="edit(n)">编辑</button>
              <button type="button" class="btn red compact" :disabled="row.busy.value" @click="remove(n)">删除</button>
            </div></td>
          </tr>
          <tr v-if="!d.nodes.length"><td colspan="6" class="empty">还没有出口节点，先在上方添加。</td></tr>
        </tbody>
      </table>
    </div>
  </div>
  <div class="card">
    <h3>IX 共享入口</h3>
    <div class="grid"><SettingField name="entry.ix_address" title="导出连接地址" button="保存地址" /><SettingField name="entry.ix_port" title="监听端口" button="保存端口" /></div>
    <p class="hint">修改监听端口后，请同步调整防火墙和前置转发。</p>
  </div>
  <NodeForm v-if="form" :node="form.node" :id="form.id" :notes="form.notes" :line="line && !!setting('entry.ix_port')" @close="form = null" />
</template>
