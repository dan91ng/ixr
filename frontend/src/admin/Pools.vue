<script setup lang="ts">
import { app } from "./state";
</script>

<template>
  <section class="section">
    <div class="section-head"><h2>IXR 自动出口池</h2><span class="hint">编辑成员和关键词正在做，下一步提供</span></div>
    <div class="grid"><div v-for="p in app.data!.pools" :key="p.id" class="card"><h3>{{ p.name }}</h3><p class="hint">{{ app.data!.ports.filter((x) => x.outlet_type === "pool" && x.outlet_id === p.id).length }} 个端口以它为默认出口</p></div></div>
  </section>
</template>
