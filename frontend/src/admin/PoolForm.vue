<script setup lang="ts">
import { computed, reactive } from "vue";
import { type Node, type Pool, STATE, app, change, inPool, ms, stateOf, sure, useAction } from "./state";

const props = defineProps<{ pool: Pool | null }>();
const emit = defineEmits<{ added: [] }>();
const { busy, problem, run } = useAction();
const p = props.pool;
const id = `pool-${p?.id ?? "new"}`;
const f = reactive({ name: p?.name ?? "", keyword: p?.keyword ?? "", member_ids: [...(p?.member_ids ?? [])], fallback_node_id: p?.fallback_node_id ?? null, test_url: p?.test_url ?? "" });

const nodes = computed(() => app.data!.nodes);
const byKeyword = (n: Node) => inPool(n, { keyword: f.keyword, is_system: false, member_ids: [] });
const members = computed(() => nodes.value.filter((n) => n.enabled && inPool(n, { ...f, is_system: !!p?.is_system })));
const users = computed(() => {
  const by = (o: { outlet_type: string; outlet_id: number | null }) => o.outlet_type === "pool" && o.outlet_id === p?.id;
  return [...app.data!.ports.filter(by).map((x) => `端口“${x.alias}”`), ...app.data!.rules.filter(by).map((x) => `规则“${x.name}”`)].join("、");
});

const save = () => run(async () => {
  await change(p ? "PUT" : "POST", p ? `/pools/${p.id}` : "/pools", f);
  if (!p) emit("added");
}, true);
const remove = () => run(async () => {
  await sure("删除自动池", `确定删除自动池“${p!.name}”？`, "删除");
  await change("DELETE", `/pools/${p!.id}`);
}, true);
</script>

<template>
  <form @submit.prevent="save">
    <div class="section-head"><h3>{{ p ? p.name : "新增 IXR 自动出口池" }}</h3><span class="hint">{{ members.length }} 个候选出口</span></div>
    <p v-if="p" class="hint">{{ users ? "用于：" + users : "还没有端口或规则使用它" }}</p>
    <template v-if="p?.is_system">
      <p class="hint">系统自带，总是包含全部启用的节点。</p>
      <div class="mini-list"><span v-for="n in members" :key="n.id" class="mini-pill">{{ n.name }} · {{ ms(n.status?.latency_ms) }}</span></div>
    </template>
    <template v-else>
      <div class="grid top-space">
        <div class="field"><label :for="id + 'n'">池名称</label><input :id="id + 'n'" v-model="f.name" required maxlength="64"></div>
        <div class="field"><label :for="id + 'k'">自动包含关键词</label><input :id="id + 'k'" v-model="f.keyword" maxlength="64" placeholder="例如 DN42；留空则只使用下面勾选的出口"></div>
      </div>
      <p class="hint">名称中包含关键词的节点会自动加入，以后新增的也算。</p>
      <div class="ports-title">手动加入出口</div>
      <div class="ports">
        <label v-for="n in nodes" :key="n.id" class="port" :class="{ owned: inPool(n, { ...f, is_system: false }) }">
          <input v-model="f.member_ids" type="checkbox" :value="n.id">
          <span>{{ n.name }}<small>{{ byKeyword(n) ? "关键词自动包含" : "手动可选" }} · {{ STATE[stateOf(n)] }} · {{ ms(n.status?.latency_ms) }}</small></span>
        </label>
      </div>
    </template>
    <div class="field top-space"><label :for="id + 'f'">全部节点都不通时</label><select :id="id + 'f'" v-model="f.fallback_node_id">
      <option :value="null">阻断</option><option v-for="n in nodes" :key="n.id" :value="n.id">仍然走 {{ n.name }}</option>
    </select></div>
    <div v-if="!p?.is_system" class="field"><label :for="id + 't'">内部检测地址</label><input :id="id + 't'" v-model="f.test_url" maxlength="500" placeholder="可以留空"><span class="hint">定时经过池里每个节点打开它，打不开时提醒你，不影响选路。可以填网址，或 tcp://IP:53（DNS 服务器）</span></div>
    <div v-if="!members.length" class="note">池里没有节点，匹配的流量会被阻断</div>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <div class="actions"><button class="btn" :class="{ green: !p }" :disabled="busy">{{ busy ? "正在保存…" : p ? "保存这个自动池" : "添加自动池" }}</button>
      <button v-if="p && !p.is_system" type="button" class="btn red" :disabled="busy" @click="remove">删除自动池</button></div>
  </form>
</template>
