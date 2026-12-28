<script setup lang="ts">
import { ref } from "vue";
import PoolForm from "./PoolForm.vue";
import { app, useFreshState } from "./state";

useFreshState();
const added = ref(0);
</script>

<template>
  <section class="section">
    <div class="section-head"><h2>IXR 自动出口池</h2><span class="hint">每个池自动选用延迟最低的节点；节点不通时自动换下一个</span></div>
    <div class="pool-grid">
      <div v-for="p in app.data!.pools" :key="JSON.stringify(p)" class="card"><PoolForm :pool="p" /></div>
      <div class="card"><PoolForm :key="'new' + added" :pool="null" @added="added++" /></div>
    </div>
  </section>
</template>
