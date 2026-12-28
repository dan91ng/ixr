<script setup lang="ts">
import { computed } from "vue";
import { bytes, duration, time } from "../shared";
import { type Node, STATE, app, inPool, measure, ms, outletProblem, stateOf, useAction, useFreshState } from "./state";

useFreshState();
const d = computed(() => app.data!);
const { busy, run } = useAction();
const count = (state: string) => d.value.nodes.filter((n) => stateOf(n) === state).length;
const checked = computed(() => d.value.nodes.map((n) => n.status?.checked_at ?? "").sort().pop() || null);
const pools = (n: Node) => (n.enabled ? d.value.pools.filter((p) => inPool(n, p)).map((p) => p.name).join("、") : "") || "—";
// What is blocked although nobody chose that.
const blocked = computed(() => {
  const alias = (id: number | null) => d.value.ports.find((p) => p.id === id)?.alias;
  return [
    ...d.value.ports.filter((p) => p.enabled).map((p) => ({ name: `端口“${p.alias}”的默认出口`, why: outletProblem(p) })),
    ...d.value.rules.filter((r) => r.enabled).map((r) => ({ name: r.port_id === null ? `全局规则“${r.name}”` : `端口“${alias(r.port_id)}”的规则“${r.name}”`, why: outletProblem(r) })),
  ].filter((x) => x.why);
});
</script>

<template>
  <section class="section">
    <div class="section-head"><h2>线路总览</h2><span class="hint">{{ checked ? `健康检测：${time(checked)}，${duration(checked)}前` : "健康检测：还没有结果" }}</span></div>
    <div class="summary">
      <div class="metric"><span>总出口</span><b>{{ d.nodes.length }}</b></div>
      <div class="metric good"><span>正常</span><b>{{ count("ok") }}</b></div>
      <div class="metric warn"><span>观察中</span><b>{{ count("watching") }}</b></div>
      <div class="metric bad"><span>离线</span><b>{{ count("offline") }}</b></div>
      <div class="metric"><span>统计总量</span><b>{{ bytes(d.traffic) }}</b></div>
    </div>
    <div v-if="blocked.length" class="card flash warn"><b>这些流量现在会被阻断</b><div v-for="x in blocked" :key="x.name" class="hint">{{ x.name }}：{{ x.why }}</div></div>
    <div class="card">
      <div class="section-head"><h3>出口状态</h3><div class="actions"><button type="button" class="btn" :disabled="busy || !d.nodes.length" @click="run(() => measure())">{{ busy ? "正在测速…" : "穿透测速" }}</button><a class="btn ghost" href="#/usage">查看流量统计</a></div></div>
      <p v-if="!d.nodes.length" class="empty">还没有出口节点。<a href="#/outlets">去新增</a></p>
      <div class="health-grid">
        <div v-for="n in d.nodes" :key="n.id" class="node-card">
          <div class="node-title"><strong>{{ n.name }}</strong><span class="status-badge" :class="stateOf(n)">{{ STATE[stateOf(n)] }}</span></div>
          <div class="node-row"><span>所在自动池</span><b>{{ pools(n) }}</b></div>
          <div class="node-row"><span>探测端口</span><b>{{ n.probe_port ? `127.0.0.1:${n.probe_port}` : "—" }}</b></div>
          <div class="node-row"><span>TCP 连接延迟</span><b>{{ ms(n.status?.latency_ms) }}</b></div>
          <div class="node-row"><span>实测访问延迟</span><b>{{ n.status?.exit_checked_at ? (n.status.exit_ip ? ms(n.status.exit_ms) : "不通") : "未测速" }}</b></div>
          <div class="node-row"><span>真实出口 IP</span><b>{{ n.status?.exit_ip ?? "—" }}</b></div>
          <div class="node-row"><span>最近检测</span><b>{{ time(n.status?.checked_at ?? null) }}</b></div>
          <div v-if="stateOf(n) === 'offline'" class="node-row"><span>离线时间</span><b>{{ duration(n.status!.state_since) }}</b></div>
          <div class="node-row"><span>累计流量</span><b>{{ bytes(n.traffic) }}</b></div>
        </div>
      </div>
    </div>
  </section>
</template>
