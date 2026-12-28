<script setup lang="ts">
import { computed, ref } from "vue";
import RuleForm from "./RuleForm.vue";
import { app, change, useAction } from "./state";

const props = defineProps<{ portId: number | null }>();
const rules = computed(() => app.data!.rules.filter((r) => r.port_id === props.portId));
const { busy, run } = useAction();
const added = ref(0);
const move = (i: number, by: number) => run(async () => {
  const ids = rules.value.map((r) => r.id);
  [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
  await change("PUT", "/rules-order", { port_id: props.portId, ids });
});
</script>

<template>
  <div v-if="!rules.length" class="card empty">{{ portId === null ? "没有全局规则。" : "这个端口还没有自己的规则，除了全局规则，流量都走默认出口。" }}</div>
  <div v-for="(r, i) in rules" :key="JSON.stringify(r)" class="card rule" :class="{ off: !r.enabled }">
    <RuleForm :rule="r" :port-id="portId">
      <button type="button" class="btn ghost compact" :disabled="busy || i === 0" :aria-label="`上移 ${r.name}`" @click="move(i, -1)">上移</button>
      <button type="button" class="btn ghost compact" :disabled="busy || i === rules.length - 1" :aria-label="`下移 ${r.name}`" @click="move(i, 1)">下移</button>
    </RuleForm>
  </div>
  <div class="card"><RuleForm :key="'new' + added" :rule="null" :port-id="portId" @added="added++" /></div>
</template>
