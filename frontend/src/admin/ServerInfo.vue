<script setup lang="ts">
import { onMounted, ref } from "vue";
import { call, useAction } from "./state";

const rows = ref<{ key: string; label: string; value: string }[]>([]);
const { problem, run } = useAction();
onMounted(() => run(async () => { rows.value = (await call("GET", "/server")).values; }, true));
</script>

<template>
  <div class="card">
    <div class="section-head"><h3>服务器启动配置（只读）</h3><span class="hint">在服务器的 server.toml 里修改，重启 ixr-panel 后生效</span></div>
    <p v-if="!rows.length" class="empty">{{ problem || "正在加载…" }}</p>
    <div v-for="r in rows" :key="r.key" class="node-row"><span :title="r.key">{{ r.label }}</span><b>{{ r.value }}</b></div>
  </div>
</template>
