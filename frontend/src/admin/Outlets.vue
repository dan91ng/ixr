<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { copy, duration, time } from "../shared";
import Lines from "./Lines.vue";
import NodeForm from "./NodeForm.vue";
import NodeTests from "./NodeTests.vue";
import SettingField from "./SettingField.vue";
import { type Node, STATE, app, call, change, inPool, measure, ms, say, setting, stateOf, useAction, useFreshState } from "./state";

const d = computed(() => app.data!);
const link = ref("");
const line = ref(true);
const form = ref<{ node: Record<string, any>; id: number | null; notes: string[] } | null>(null);
const { busy, problem, run } = useAction();
const row = useAction();
const history = ref<number | null>(null); // whose test results are open
const opened = computed(() => d.value.nodes.find((n) => n.id === history.value));

useFreshState();
const probing = useAction();
const probe = (n?: Node) => probing.run(() => measure(n));
const stale = (n: Node) => Date.now() - Date.parse(n.status!.exit_checked_at!) > setting("health.ip_cache_seconds") * 1000;
function uses(n: Node): string {
  const by = (o: { outlet_type: string; outlet_id: number | null }) => o.outlet_type === "node" && o.outlet_id === n.id;
  const direct = d.value.ports.filter(by).map((p) => `端口“${p.alias}”`).concat(d.value.rules.filter(by).map((r) => `规则“${r.name}”`));
  return direct.concat(n.enabled ? d.value.pools.filter((p) => inPool(n, p)).map((p) => `池 ${p.name}`) : []).join("、");
}

const importLink = () => run(async () => {
  const r = await call("POST", "/nodes/parse", { link: link.value.trim() });
  form.value = { node: r.node, id: null, notes: r.notes };
  link.value = "";
}, true);
// UUIDs are fetched only when asked for.
const uuids = reactive<Record<number, string>>({});
const uuid = async (n: Node) => (await call("GET", `/nodes/${n.id}`)).id as string;
const showUuid = (n: Node) => row.run(async () => { if (uuids[n.id]) delete uuids[n.id]; else uuids[n.id] = await uuid(n); });
const copied = async (text: string, what: string) => { const ok = await copy(text); say(ok ? `已复制${what}` : "复制失败，请手动选择", !ok); };
const copyUuid = (n: Node) => row.run(async () => copied(await uuid(n), `“${n.name}”的落地 UUID`));
const copyLink = (n: Node) => row.run(async () => copied((await call("GET", `/nodes/${n.id}/link`)).link, `“${n.name}”的落地链接`));
const edit = (n: Node) => row.run(async () => { delete uuids[n.id]; form.value = { node: await call("GET", `/nodes/${n.id}`), id: n.id, notes: [] }; });
const setLine = (n: Node) => row.run(() => change("PUT", `/nodes/${n.id}/line`, { enabled: !n.line_id }));
// The panel answers with a question that says what else will be affected.
const remove = (n: Node) => row.run(() => change("DELETE", `/nodes/${n.id}`));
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
    <div class="section-head pad"><h3>全部出口节点</h3><div class="actions"><span class="hint">IXR 服务器到落地节点的配置，点“落地配置”修改</span><button type="button" class="btn" :disabled="probing.busy.value || !d.nodes.length" @click="probe()">{{ probing.busy.value ? "正在测速…" : "穿透测速" }}</button></div></div>
    <div class="table-wrap">
      <table class="usage-table outlet-table">
        <thead><tr><th>出口名称</th><th>落地地址</th><th>状态</th><th>真实出口 IP</th><th>落地 UUID</th><th>IX 线路</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="n in d.nodes" :key="n.id">
            <td><div class="user-identity"><button type="button" class="link" @click="edit(n)">{{ n.name }}</button><span class="wrap">{{ uses(n) || "未被使用" }}</span></div></td>
            <td><div class="user-identity"><b>{{ n.address }}:{{ n.port }}</b><span>vmess · {{ n.network }}{{ n.tls ? " + TLS" : "" }} · 探测端口 {{ n.probe_port ?? "—" }}</span><span v-if="n.status?.resolved_ip && n.status.resolved_ip !== n.address">解析为 {{ n.status.resolved_ip }}</span></div></td>
            <td><div class="user-identity"><div><span class="status-badge" :class="stateOf(n)">{{ STATE[stateOf(n)] }}</span></div><span>TCP {{ ms(n.status?.latency_ms) }}</span>
              <button type="button" class="link small" :class="{ bad: n.test && !n.test.ok }" :aria-label="n.name + ' 的可用性记录'" :title="n.test ? `最近一次测试 ${time(n.test.at)}` : ''" @click="history = n.id">{{ !n.test ? "可用性记录" : !n.test.ok ? "打不开测试地址" : n.test.rate == null ? "可用" : `可用 ${n.test.rate.toFixed(n.test.rate === 100 ? 0 : 1)}%` }}</button></div></td>
            <td>
              <div v-if="n.status?.exit_checked_at" class="user-identity">
                <b>{{ n.status.exit_ip ?? "获取超时或不通" }}</b>
                <div v-if="n.status.exit_ip && n.status.resolved_ip"><span class="status-badge" :class="n.status.exit_ip === n.status.resolved_ip ? 'ok' : 'watching'">{{ n.status.exit_ip === n.status.resolved_ip ? "一致" : "不一致" }}</span></div>
                <span :title="time(n.status.exit_checked_at)">{{ n.status.exit_ip ? `访问 ${ms(n.status.exit_ms)} · ` : "" }}{{ duration(n.status.exit_checked_at) }}前{{ stale(n) ? "（已过期）" : "" }}</span>
              </div>
              <span v-else class="hint">未测速</span>
            </td>
            <td><div class="user-identity"><code>{{ uuids[n.id] ?? "••••••••" }}</code><span class="actions">
              <button type="button" class="link" :disabled="row.busy.value" @click="showUuid(n)">{{ uuids[n.id] ? "隐藏" : "显示" }}</button>
              <button type="button" class="link" :disabled="row.busy.value" @click="copyUuid(n)">复制</button>
            </span></div></td>
            <td>{{ n.line_id ? `已开通${n.line_name ? `（${n.line_name}）` : ""} · ${n.grants} 个授权` : "未开通" }}</td>
            <td><div class="actions">
              <button type="button" class="btn compact" :disabled="row.busy.value" @click="edit(n)">落地配置</button>
              <button type="button" class="btn ghost compact" :disabled="probing.busy.value || !n.enabled" @click="probe(n)">测速</button>
              <button type="button" class="btn ghost compact" :disabled="row.busy.value" @click="copyLink(n)">复制落地链接</button>
              <button type="button" class="btn ghost compact" :disabled="row.busy.value" @click="setLine(n)">{{ n.line_id ? "关闭线路" : "开通线路" }}</button>
              <button type="button" class="btn red compact" :disabled="row.busy.value" @click="remove(n)">删除</button>
            </div></td>
          </tr>
          <tr v-if="!d.nodes.length"><td colspan="7" class="empty">还没有出口节点，先在上方添加。</td></tr>
        </tbody>
      </table>
    </div>
    <p class="hint pad">“不一致”表示访问外网时用的 IP 和落地地址解析出的 IP 不同，中转或多 IP 的机器属于正常情况。“可用”是最近 24 小时经过节点打开测试地址的成功率，点开看记录，只用于显示和通知，不影响选路。</p>
  </div>
  <Lines />
  <div class="card">
    <h3>IX 共享入口</h3>
    <div class="grid"><SettingField name="entry.ix_address" title="导出连接地址" button="保存地址" /><SettingField name="entry.ix_port" title="监听端口" button="保存端口" /></div>
    <p class="hint">修改监听端口后，请同步调整防火墙和前置转发。</p>
  </div>
  <NodeForm v-if="form" :node="form.node" :id="form.id" :notes="form.notes" :line="line && !!setting('entry.ix_port')" @close="form = null" />
  <NodeTests v-if="opened" :key="opened.id" :node="opened" @close="history = null" />
</template>
