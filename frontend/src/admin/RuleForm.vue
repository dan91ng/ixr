<script setup lang="ts">
import { computed, reactive } from "vue";
import { type Rule, change, outletOf, outletOptions, outletProblem, outletValue, sure, useAction } from "./state";

const props = defineProps<{ rule: Rule | null; portId: number | null }>();
const emit = defineEmits<{ added: [] }>();
const { busy, problem, run } = useAction();
const r = props.rule;
const id = `rule-${r?.id ?? "new"}`;
const f = reactive({
  name: r?.name ?? "", enabled: r?.enabled ?? true, match_all: r?.match_all ?? false, domains: r?.domains.join("\n") ?? "",
  ips: r?.ips.join("\n") ?? "", outlet: r ? outletValue(r) : outletOptions("", true)[0].value,
});
const options = computed(() => outletOptions(f.outlet, true));
const warning = computed(() => (f.enabled ? outletProblem(outletOf(f.outlet)) : ""));
const rows = (n: number | undefined) => Math.min(12, Math.max(4, (n ?? 0) + 1));

const save = () => run(async () => {
  const { outlet, ...rest } = f;
  if (f.match_all) rest.domains = rest.ips = "";
  await change(r ? "PUT" : "POST", r ? `/rules/${r.id}` : "/rules", { ...rest, port_id: props.portId, ...outletOf(outlet) });
  if (!r) emit("added");
}, true);
const remove = () => run(async () => {
  await sure("删除规则", `确定删除规则“${r!.name}”？`, "删除");
  await change("DELETE", `/rules/${r!.id}`);
}, true);
</script>

<template>
  <form @submit.prevent="save">
    <div class="section-head">
      <h3>{{ r ? r.name : "新增规则" }} <span v-if="r && !r.enabled" class="status-badge off">已停用</span></h3>
      <div v-if="r" class="actions"><slot /><button type="button" class="btn red compact" :disabled="busy" @click="remove">删除</button></div>
    </div>
    <div class="grid top-space">
      <div class="field"><label :for="id + 'n'">规则名称</label><input :id="id + 'n'" v-model="f.name" required maxlength="64"></div>
      <div class="field"><label :for="id + 'o'">出口</label><select :id="id + 'o'" v-model="f.outlet"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.text }}</option></select></div>
      <div class="field"><label :for="id + 'd'">域名匹配</label><textarea :id="id + 'd'" v-model="f.domains" :disabled="f.match_all" :rows="rows(r?.domains.length)" spellcheck="false" placeholder="每行一个，例如 domain:chatgpt.com 或 geosite:google" /></div>
      <div class="field"><label :for="id + 'i'">IP 匹配，可留空</label><textarea :id="id + 'i'" v-model="f.ips" :disabled="f.match_all" :rows="rows(r?.ips.length)" spellcheck="false" placeholder="每行一个，例如 geoip:telegram 或 1.1.1.1/32" /></div>
    </div>
    <div class="checks">
      <label class="check"><input v-model="f.enabled" type="checkbox"> 启用</label>
      <label class="check"><input v-model="f.match_all" type="checkbox"> 匹配全部流量</label>
    </div>
    <p v-if="f.domains.trim() && f.ips.trim() && !f.match_all" class="hint">域名和 IP 都填写时，两个条件要同时满足。要“满足任意一个”，请分成两条规则。</p>
    <div v-if="warning" class="note">{{ warning }}</div>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <button class="btn" :class="{ green: !r }" :disabled="busy">{{ busy ? "正在保存…" : r ? "保存规则" : "添加规则并应用" }}</button>
  </form>
</template>
