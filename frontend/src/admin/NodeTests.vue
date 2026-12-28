<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { time } from "../shared";
import Modal from "./Modal.vue";
import { type Node, call, measure, ms, useAction } from "./state";

// What came of opening the test address through one node, recently.
interface Test { id: number; at: string; ok: boolean; ms: number | null; problem: string | null; doubtful: boolean; pool: string | null }
const props = defineProps<{ node: Node }>();
const emit = defineEmits<{ close: [] }>();
const data = ref<{ url: string; days: number; tests: Test[] } | null>(null);
const { busy, problem, run } = useAction();
const load = async () => { data.value = await call("GET", `/nodes/${props.node.id}/tests`); };
const again = () => run(async () => { await measure(props.node); await load(); }, true);
const recent = computed(() => (data.value?.tests ?? []).filter((t) => !t.pool).slice(0, 60).reverse());
const average = computed(() => {
  const good = recent.value.filter((t) => t.ms !== null);
  return good.length ? Math.round(good.reduce((n, t) => n + t.ms!, 0) / good.length) : null;
});
onMounted(() => run(load, true));
</script>

<template>
  <Modal :title="'可用性记录：' + node.name" wide @close="emit('close')">
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <p v-if="!data && !problem" class="empty">正在加载…</p>
    <template v-if="data">
      <p class="hint">经过这个节点打开 {{ data.url }}。结果只用于显示和通知，不影响自动选路。记录保留 {{ data.days }} 天。</p>
      <div class="summary">
        <div class="metric"><span>24 小时成功率</span><b>{{ node.test?.rate == null ? "—" : node.test.rate.toFixed(1) + "%" }}</b></div>
        <div class="metric"><span>近期平均延迟</span><b>{{ ms(average) }}</b></div>
      </div>
      <div v-if="recent.length" class="ticks top-space" role="img" :aria-label="`最近 ${recent.length} 次中成功 ${recent.filter((t) => t.ok).length} 次`"><i v-for="t in recent" :key="t.id" :class="t.ok ? 'ok' : t.doubtful ? 'watching' : 'offline'" :title="`${time(t.at)} ${t.ok ? ms(t.ms) : t.problem}`"></i></div>
      <div class="table-wrap top-space tests"><table>
        <thead><tr><th>时间</th><th>结果</th><th>延迟</th><th>地址</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="t in data.tests" :key="t.id"><td class="quota-value">{{ time(t.at) }}</td><td><span class="status-badge" :class="t.ok ? 'ok' : t.doubtful ? 'watching' : 'offline'">{{ t.ok ? "成功" : "失败" }}</span></td><td class="quota-value">{{ ms(t.ms) }}</td><td>{{ t.pool ? `自动池 ${t.pool}` : "测试地址" }}</td><td>{{ t.problem ?? "" }}{{ t.doubtful ? "（所有节点同时失败，不计入成功率）" : "" }}</td></tr>
          <tr v-if="!data.tests.length"><td colspan="5" class="empty">还没有记录。</td></tr>
        </tbody>
      </table></div>
    </template>
    <div class="end"><button type="button" class="btn ghost" @click="emit('close')">关闭</button><button type="button" class="btn" :disabled="busy || !node.enabled" @click="again">{{ busy ? "请稍等…" : "现在测试" }}</button></div>
  </Modal>
</template>
