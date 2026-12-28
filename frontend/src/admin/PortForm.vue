<script setup lang="ts">
import { computed, reactive } from "vue";
import { type Port, app, change, useAction } from "./state";

const props = defineProps<{ port: Port | null }>();
const emit = defineEmits<{ saved: [id: number | null] }>();
const { busy, problem, run } = useAction();

const options = computed(() => [
  ...app.data!.pools.map((x) => ({ value: `pool:${x.id}`, text: `${x.name}（IXR 自动出口池）` })),
  ...app.data!.nodes.map((x) => ({ value: `node:${x.id}`, text: x.name + (x.enabled ? "" : "（已停用）") })),
  { value: "block:", text: "阻断" },
]);
const p = props.port;
const f = reactive({
  port: (p?.port ?? "") as number | "", alias: p?.alias ?? "", enabled: p?.enabled ?? true,
  outlet: p ? `${p.outlet_type}:${p.outlet_id ?? ""}` : options.value[0].value,
});
const save = () => run(async () => {
  const [outlet_type, id] = f.outlet.split(":");
  const body = { port: f.port || 0, alias: f.alias, enabled: f.enabled, outlet_type, outlet_id: id ? Number(id) : null };
  const r = await change(p ? "PUT" : "POST", p ? `/ports/${p.id}` : "/ports", body);
  emit("saved", r.id);
}, true);
</script>

<template>
  <form @submit.prevent="save">
    <div class="grid">
      <div class="field"><label for="p1">监听端口</label><input id="p1" v-model.number="f.port" type="number" min="1" max="65535" required></div>
      <div class="field"><label for="p2">导出别名（用户能看到）</label><input id="p2" v-model="f.alias" required maxlength="64"></div>
      <div class="field"><label for="p3">默认出口</label><select id="p3" v-model="f.outlet"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.text }}</option></select></div>
      <div class="field"><label>状态</label><label class="check"><input v-model="f.enabled" type="checkbox"> 启用端口</label></div>
    </div>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <button class="btn" :class="{ green: !p }" :disabled="busy">{{ busy ? "正在保存…" : p ? "保存端口" : "新增端口" }}</button>
  </form>
</template>
