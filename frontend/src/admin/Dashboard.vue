<script setup lang="ts">
import { computed } from "vue";
import { bytes } from "../shared";
import { app } from "./state";

const d = computed(() => app.data!);
</script>

<template>
  <section class="section">
    <div class="section-head"><h2>线路总览</h2><span class="hint">健康检测、延迟和测速正在做，下一步提供</span></div>
    <div class="summary">
      <div class="metric"><span>总出口</span><b>{{ d.nodes.length }}</b></div>
      <div class="metric good"><span>已启用</span><b>{{ d.nodes.filter((n) => n.enabled).length }}</b></div>
      <div class="metric"><span>IX 线路</span><b>{{ d.nodes.filter((n) => n.line_id).length }}</b></div>
      <div class="metric"><span>IXR 端口</span><b>{{ d.ports.length }}</b></div>
      <div class="metric"><span>统计总量</span><b>{{ bytes(d.traffic) }}</b></div>
    </div>
    <div class="card">
      <div class="section-head"><h3>出口状态</h3><a class="btn ghost" href="#/usage">查看流量统计</a></div>
      <p v-if="!d.nodes.length" class="empty">还没有出口节点。<a href="#/outlets">去新增</a></p>
      <div class="health-grid">
        <div v-for="n in d.nodes" :key="n.id" class="node-card">
          <div class="node-title"><strong>{{ n.name }}</strong><span class="status-badge" :class="n.enabled ? 'on' : 'off'">{{ n.enabled ? "已启用" : "已停用" }}</span></div>
          <div class="node-row"><span>落地地址</span><b>{{ n.address }}:{{ n.port }}</b></div>
          <div class="node-row"><span>传输</span><b>{{ n.network }}{{ n.tls ? " + TLS" : "" }}</b></div>
          <div class="node-row"><span>IX 线路</span><b>{{ n.line_id ? `已开通，${n.grants} 个授权` : "未开通" }}</b></div>
          <div class="node-row"><span>累计流量</span><b>{{ bytes(n.traffic) }}</b></div>
        </div>
      </div>
    </div>
  </section>
</template>
