<script setup lang="ts">
import { computed, reactive } from "vue";
import { type Dns, change, outletOf, outletOptions, outletProblem, outletValue, sure, useAction } from "./state";

const props = defineProps<{ dns: Dns | null }>();
const emit = defineEmits<{ added: [] }>();
const { busy, problem, run } = useAction();
const d = props.dns;
const id = `dns-${d?.id ?? "new"}`;
const options = computed(() => outletOptions(f.outlet, false).filter((o) => o.value !== "block:"));
const f = reactive({
  address: d?.address ?? "", domains: d?.domains.join("\n") ?? "", skip_fallback: d?.skip_fallback ?? false, enabled: d?.enabled ?? true,
  outlet: d ? outletValue(d) : outletOptions("", false)[0].value,
});
const warning = computed(() => (f.enabled ? outletProblem(outletOf(f.outlet)).replace("匹配的流量", "它的查询") : ""));

const save = () => run(async () => {
  const { outlet, ...rest } = f;
  const { outlet_type, outlet_id } = outletOf(outlet);
  await change(d ? "PUT" : "POST", d ? `/dns/${d.id}` : "/dns", { ...rest, outlet_type, outlet_id });
  if (!d) emit("added");
}, true);
const remove = () => run(async () => {
  await sure("删除 DNS 服务器", `确定删除 ${d!.address}？`, "删除");
  await change("DELETE", `/dns/${d!.id}`);
}, true);
</script>

<template>
  <form @submit.prevent="save">
    <div class="section-head">
      <h3>{{ d ? d.address : "新增 DNS 服务器" }} <span v-if="d && !d.enabled" class="status-badge off">已停用</span></h3>
      <div v-if="d" class="actions"><slot /><button type="button" class="btn red compact" :disabled="busy" @click="remove">删除</button></div>
    </div>
    <div class="grid top-space">
      <div class="field"><label :for="id + 'a'">地址</label><input :id="id + 'a'" v-model.trim="f.address" required spellcheck="false" placeholder="例如 https://1.1.1.1/dns-query 或 1.1.1.1"></div>
      <div class="field"><label :for="id + 'o'">查询从哪里出去</label><select :id="id + 'o'" v-model="f.outlet"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.text }}</option></select></div>
      <div class="field span"><label :for="id + 'd'">优先用于这些域名，可留空</label><textarea :id="id + 'd'" v-model="f.domains" rows="3" spellcheck="false" placeholder="每行一个，例如 domain:dn42；留空表示不挑域名" /></div>
    </div>
    <div class="checks">
      <label class="check"><input v-model="f.enabled" type="checkbox"> 启用</label>
      <label class="check"><input v-model="f.skip_fallback" type="checkbox"> 只用于上面这些域名</label>
    </div>
    <div v-if="warning" class="note">{{ warning }}</div>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <button class="btn" :class="{ green: !d }" :disabled="busy">{{ busy ? "正在保存…" : d ? "保存" : "添加 DNS 服务器" }}</button>
  </form>
</template>
