<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import Ranking, { type Row } from "../Ranking.vue";
import TrafficChart, { type Point } from "../TrafficChart.vue";
import { bytes, duration, messageOf, session, time } from "../shared";
import PageHead from "./PageHead.vue";
import { type Node, STATE, app, call, inPool, measure, ms, outletProblem, stateOf, useAction, useFreshState } from "./state";

useFreshState();
const d = computed(() => app.data!);
const { busy, run } = useAction();
const count = (state: string) => d.value.nodes.filter((n) => stateOf(n) === state).length;
const checked = computed(() => d.value.nodes.map((n) => n.status?.checked_at ?? "").sort().pop() || null);
const pools = (n: Node) => (n.enabled ? d.value.pools.filter((p) => inPool(n, p)).map((p) => p.name).join("、") : "");
const trouble = computed(() => [["offline", "离线"], ["watching", "观察中"]].filter(([s]) => count(s)).map(([s, text]) => `${count(s)} 个${text}`).join("，"));
const HOUR = (x: number | null) => (x === null ? "none" : x === 1 ? "ok" : x === 0 ? "offline" : "watching");
// What is blocked although nobody chose that.
const blocked = computed(() => {
  const alias = (id: number | null) => d.value.ports.find((p) => p.id === id)?.alias;
  return [
    ...d.value.ports.filter((p) => p.enabled).map((p) => ({ name: `端口“${p.alias}”的默认出口`, why: outletProblem(p) })),
    ...d.value.rules.filter((r) => r.enabled).map((r) => ({ name: r.port_id === null ? `全局规则“${r.name}”` : `端口“${alias(r.port_id)}”的规则“${r.name}”`, why: outletProblem(r) })),
  ].filter((x) => x.why);
});

// Usage of all users: the last 24 hours, and today.
interface Moved { unit: "hour" | "day" | "month"; points: Point[]; up: number; down: number; ranking: Row[] }
const recent = ref<Moved | null>(null);
const today = ref<Moved | null>(null);
const problem = ref("");
async function look() {
  const day = new Intl.DateTimeFormat("sv-SE", { timeZone: session.timezone }).format(Date.now());
  const get = (q: string) => call<Moved>("GET", "/history?dimension=user&range=" + q);
  try {
    [recent.value, today.value] = await Promise.all([get("24h"), get(`custom&since=${day}&until=${day}`)]);
    problem.value = "";
  } catch (e) { problem.value = messageOf(e); }
}
const timer = window.setInterval(() => { if (!document.hidden) look(); }, 300000);
onMounted(look);
onUnmounted(() => clearInterval(timer));
</script>

<template>
  <section class="section">
    <PageHead title="总览" :hint="checked ? `${Date.now() - Date.parse(checked) < 60000 ? '刚刚' : duration(checked) + '前'}检测过节点` : '还没有检测过节点'">
      <button type="button" class="btn" :disabled="busy || !d.nodes.length" @click="run(() => measure())">{{ busy ? "正在测速…" : "全部测速" }}</button>
    </PageHead>
    <div v-if="blocked.length" class="card flash warn"><b>这些流量现在会被阻断</b><div v-for="x in blocked" :key="x.name" class="hint">{{ x.name }}：{{ x.why }}</div></div>
    <div class="summary">
      <div class="metric"><span>正常节点</span><b>{{ count("ok") }} <em>共 {{ d.nodes.length }} 个</em></b></div>
      <div class="metric"><span>用户</span><b>{{ d.user_count }}</b></div>
      <div class="metric"><span>今日流量</span><b>{{ today ? bytes(today.up + today.down) : "—" }}</b></div>
      <div class="metric"><span>累计流量</span><b>{{ bytes(d.traffic) }}</b></div>
    </div>
    <div class="overview">
      <div class="card">
        <div class="section-head"><h2>最近 24 小时流量</h2><a class="hint" href="#/usage">查看更多</a></div>
        <TrafficChart v-if="recent" :points="recent.points" :unit="recent.unit" />
        <p v-else class="empty">{{ problem || "正在加载…" }}</p>
      </div>
      <div class="card">
        <div class="section-head"><h2>今日用量最多</h2></div>
        <Ranking v-if="today?.ranking.length" stacked :rows="today.ranking.slice(0, 6)" />
        <p v-else class="empty">{{ today ? "今天还没有流量。" : problem || "正在加载…" }}</p>
      </div>
    </div>
    <div class="card flush">
      <div class="section-head pad"><h2>节点状态</h2><span class="hint">{{ trouble }}</span></div>
      <p v-if="!d.nodes.length" class="empty">还没有出口节点。<a href="#/outlets">去新增</a></p>
      <div v-else class="table-wrap"><table class="usage-table">
        <thead><tr><th>节点</th><th>状态</th><th>延迟</th><th>24 小时可用</th><th>真实出口 IP</th><th>累计流量</th></tr></thead>
        <tbody>
          <tr v-for="n in d.nodes" :key="n.id">
            <td><div class="user-identity"><b>{{ n.name }}</b><span v-if="pools(n)" class="wrap">自动池：{{ pools(n) }}</span></div></td>
            <td><div class="user-identity"><span class="status-badge" :class="stateOf(n)" :title="`最近检测 ${time(n.status?.checked_at ?? null)}`">{{ STATE[stateOf(n)] }}</span><span v-if="stateOf(n) === 'offline'">已离线 {{ duration(n.status!.state_since) }}</span></div></td>
            <td class="quota-value"><div class="user-identity"><b>{{ ms(n.status?.latency_ms) }}</b><span>{{ n.status?.exit_checked_at ? (n.status.exit_ip ? `访问外网 ${ms(n.status.exit_ms)}` : "访问外网不通") : "未测速" }}</span></div></td>
            <td><div v-if="n.test?.hours" class="user-identity"><div class="ticks hours" role="img" :aria-label="`${n.name} 最近 24 小时的可用情况`"><i v-for="(x, i) in n.test.hours" :key="i" :class="HOUR(x)"></i></div><span>{{ n.test.rate == null ? "还没有结果" : `${n.test.rate.toFixed(n.test.rate === 100 ? 0 : 1)}%` }}</span></div><template v-else>—</template></td>
            <td class="quota-value">{{ n.status?.exit_ip ?? "—" }}</td>
            <td class="quota-value">{{ bytes(n.traffic) }}</td>
          </tr>
        </tbody>
      </table></div>
    </div>
  </section>
</template>
