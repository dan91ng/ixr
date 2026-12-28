<script setup lang="ts">
import { computed, ref } from "vue";
import DnsForm from "./DnsForm.vue";
import PageHead from "./PageHead.vue";
import { app, change, useAction } from "./state";

const servers = computed(() => app.data!.dns);
const { busy, run } = useAction();
const added = ref(0);
const move = (i: number, by: number) => run(async () => {
  const ids = servers.value.map((d) => d.id);
  [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
  await change("PUT", "/dns-order", { ids });
});
</script>

<template>
  <section class="section">
    <PageHead title="DNS 解析"><template #hint>从上到下依次使用，前一个没有结果才用下一个。“接管 DNS”和查询策略在<a href="#/settings">系统设置</a>里</template></PageHead>
    <div v-for="(d, i) in servers" :key="JSON.stringify(d)" class="card rule" :class="{ off: !d.enabled }">
      <DnsForm :dns="d">
        <button type="button" class="btn ghost compact" :disabled="busy || i === 0" :aria-label="`上移 ${d.address}`" @click="move(i, -1)">上移</button>
        <button type="button" class="btn ghost compact" :disabled="busy || i === servers.length - 1" :aria-label="`下移 ${d.address}`" @click="move(i, 1)">下移</button>
      </DnsForm>
    </div>
    <div class="card"><DnsForm :key="'new' + added" :dns="null" @added="added++" /></div>
  </section>
</template>
