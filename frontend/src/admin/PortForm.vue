<script setup lang="ts">
import { computed, reactive } from "vue";
import { type Port, change, outletOf, outletOptions, outletProblem, outletValue, useAction } from "./state";

const props = defineProps<{ port: Port | null }>();
const emit = defineEmits<{ saved: [id: number | null] }>();
const { busy, problem, run } = useAction();

const p = props.port;
const f = reactive({
  port: (p?.port ?? "") as number | "", alias: p?.alias ?? "", enabled: p?.enabled ?? true, sniffing: p?.sniffing ?? true, sniff_route_only: p?.sniff_route_only ?? true,
  outlet: p ? outletValue(p) : outletOptions("", false)[0].value,
});
const options = computed(() => outletOptions(f.outlet, false));
const warning = computed(() => outletProblem(outletOf(f.outlet)));
const save = () => run(async () => {
  const { outlet_type, outlet_id } = outletOf(f.outlet);
  const body = { port: f.port || 0, alias: f.alias, enabled: f.enabled, sniffing: f.sniffing, sniff_route_only: f.sniff_route_only, outlet_type, outlet_id };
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
    <div class="checks">
      <label class="check"><input v-model="f.sniffing" type="checkbox"> 流量嗅探（识别访问的域名）</label>
      <label v-if="f.sniffing" class="check"><input v-model="f.sniff_route_only" type="checkbox"> 只用于选路</label>
    </div>
    <p v-if="!f.sniffing" class="hint">关闭后，客户端直接用 IP 访问的流量不能再按域名匹配规则。</p>
    <p v-else-if="!f.sniff_route_only" class="hint">识别出的域名会代替客户端给出的 IP，由出口节点重新解析。</p>
    <div v-if="warning" class="note">{{ warning }}</div>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <button class="btn" :class="{ green: !p }" :disabled="busy">{{ busy ? "正在保存…" : p ? "保存端口" : "新增端口" }}</button>
  </form>
</template>
