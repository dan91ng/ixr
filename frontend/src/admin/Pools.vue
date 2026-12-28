<script setup lang="ts">
import { ref } from "vue";
import PageHead from "./PageHead.vue";
import PoolForm from "./PoolForm.vue";
import { app, useFreshState } from "./state";

useFreshState();
const added = ref(0);
</script>

<template>
  <section class="section">
    <PageHead title="自动选路" hint="每个自动池选用延迟最低的节点；节点不通时自动换下一个" />
    <div class="pool-grid">
      <div v-for="p in app.data!.pools" :key="JSON.stringify(p)" class="card"><PoolForm :pool="p" /></div>
      <div class="card"><PoolForm :key="'new' + added" :pool="null" @added="added++" /></div>
    </div>
  </section>
</template>
