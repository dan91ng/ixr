<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import History from "../History.vue";
import { bytes, time } from "../shared";
import UsageTable from "./UsageTable.vue";
import { call, useAction } from "./state";

interface Line { id: number; up: number; down: number; name: string; deleted: boolean }
interface Data {
  since: string | null; updated_at: string | null; ports: (Line & { port: number; rules: number; outlet: string })[]; nodes: Line[];
  users: (Line & { username: string; period: number })[];
}
type Grant = { kind: string; name: string; up: number; down: number; active: boolean };

const data = ref<Data | null>(null);
const open = ref<number | null>(null);
const grants = ref<Grant[] | null>(null);
const { busy, problem, run } = useAction();

const sum = (rows: Line[]) => rows.reduce((n, r) => n + r.up + r.down, 0);
const best = computed(() => {
  const top = [...(data.value?.ports ?? [])].sort((a, b) => b.up + b.down - a.up - a.down)[0];
  return top && top.up + top.down ? `端口 ${top.port}` : "—";
});
const ports = computed(() => (data.value?.ports ?? []).map((p) => ({ ...p, name: `端口 ${p.port}`, extra: [p.name, `${p.rules} 条`, p.outlet] })));
const users = computed(() => (data.value?.users ?? []).map((u) => ({ ...u, extra: [bytes(u.period)] })));

// The chart: of everybody, or of one user, port or node.
const DIMENSIONS = [["user", "用户"], ["port", "端口"], ["node", "出口节点"]] as const;
const dimension = ref<"user" | "port" | "node">("user");
const one = ref("");
const choices = computed(() => {
  const d = data.value;
  if (!d) return [];
  const rows = dimension.value === "user" ? d.users.map((u) => ({ ...u, name: `${u.name}（${u.username}）` })) : dimension.value === "node" ? d.nodes : d.ports.map((p) => ({ ...p, name: `${p.name}（${p.port}）` }));
  return rows.map((r) => ({ id: String(r.id), name: r.name + (r.deleted ? "（已删除）" : "") }));
});
const about = computed(() => ({ dimension: dimension.value, ...(one.value ? { id: one.value } : {}) }));
const history = (q: string) => call("GET", "/history?" + q);

const load = () => run(async () => { data.value = await call<Data>("GET", "/usage"); }, true);
async function toggle(id: number) {
  open.value = open.value === id ? null : id;
  grants.value = null;
  if (open.value === null) return;
  const r = await call<{ grants: Grant[] }>("GET", `/usage/users/${id}`).catch(() => ({ grants: [] }));
  if (open.value === id) grants.value = r.grants;
}
onMounted(load);
</script>

<template>
  <section class="section">
    <div class="section-head"><h2>流量统计</h2><span class="hint">统计更新：{{ time(data?.updated_at ?? null) }} <button type="button" class="btn ghost compact" :disabled="busy" @click="load">刷新</button></span></div>
    <div v-if="problem" class="card flash err" role="alert">{{ problem }}</div>
    <p v-if="!data && !problem" class="empty">正在加载…</p>
    <template v-if="data">
      <div class="summary">
        <div class="metric"><span>端口总流量</span><b>{{ bytes(sum(data.ports)) }}</b></div>
        <div class="metric good"><span>最常用端口</span><b>{{ best }}</b></div>
        <div class="metric"><span>出口总流量</span><b>{{ bytes(sum(data.nodes)) }}</b></div>
        <div class="metric"><span>用户总流量</span><b>{{ bytes(sum(data.users)) }}</b></div>
        <div class="metric warn"><span>计数开始</span><b class="small">{{ time(data.since) }}</b></div>
      </div>
      <div class="card">
        <div class="section-head"><h3>流量走势和排行</h3><div class="actions chart-of">
          <label>统计 <select v-model="dimension" aria-label="统计" @change="one = ''"><option v-for="[id, text] in DIMENSIONS" :key="id" :value="id">{{ text }}</option></select></label>
          <label>对象 <select v-model="one" aria-label="对象"><option value="">全部</option><option v-for="c in choices" :key="c.id" :value="c.id">{{ c.name }}</option></select></label>
        </div></div>
        <History :get="history" :about="about" :ranking="one ? '该用户各线路用量' : '用量最多'" />
      </div>
      <div class="section-head top-space"><h3>累计总量</h3></div>
      <div class="card">
        <div class="section-head"><h3>各端口流量统计</h3></div>
        <UsageTable first="监听端口" :more="['别名', '规则数', '默认出口']" :rows="ports" empty="还没有端口统计数据，产生流量后显示。" />
      </div>
      <div class="card">
        <div class="section-head"><h3>各出口流量统计</h3></div>
        <UsageTable first="出口节点" :rows="data.nodes" empty="还没有出口统计数据，产生流量后显示。" />
      </div>
      <div class="card">
        <div class="section-head"><h3>各用户流量统计</h3><span class="hint">点用户名查看各端口和线路的用量</span></div>
        <UsageTable first="用户" :more="['本周期已用']" :rows="users" empty="还没有用户。">
          <template #name="{ row }"><button type="button" class="link" :aria-expanded="open === row.id" @click="toggle(row.id)">{{ row.name }}</button></template>
          <template #after="{ row }">
            <tr v-if="open === row.id"><td colspan="6" class="inset">
              <span v-if="!grants" class="hint">正在加载…</span>
              <span v-else-if="!grants.length" class="hint">还没有授权。</span>
              <div v-else class="mini-list"><span v-for="g in grants" :key="g.kind + g.name" class="mini-pill">{{ g.kind === "port" ? "IXR" : "IX" }} · {{ g.name }}{{ g.active ? "" : "（已取消）" }}：{{ bytes(g.up + g.down) }}</span></div>
            </td></tr>
          </template>
        </UsageTable>
      </div>
      <p class="hint">额度按用户用量计算。端口和出口的数字由 Xray 另外统计，会与用户用量有出入，只供参考。</p>
    </template>
  </section>
</template>
