<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import TrafficChart, { type Point } from "./TrafficChart.vue";
import "./history.css";
import { bytes, messageOf, session } from "./shared";

// Usage in a span of time: the chart and who used most. `about` says of what, `get` asks the panel.
interface Row { id: number; name: string; deleted: boolean; up: number; down: number; kind?: string }
interface Data { unit: "hour" | "day" | "month"; points: Point[]; up: number; down: number; ranking: Row[] }
const props = defineProps<{ get: (query: string) => Promise<Data>; about?: Record<string, string>; ranking: string; start?: string }>();

const RANGES = [["24h", "24 小时"], ["7d", "7 天"], ["30d", "30 天"], ["custom", "自定义"]];
const range = ref(props.start ?? "24h");
const day = (back: number) => new Intl.DateTimeFormat("sv-SE", { timeZone: session.timezone }).format(Date.now() - back * 864e5);
const dates = reactive({ since: day(13), until: day(0) });
const data = ref<Data | null>(null);
const problem = ref("");
const busy = ref(false);
let latest = 0;

async function load() {
  const mine = ++latest;
  busy.value = true;
  try {
    const q = new URLSearchParams({ ...props.about, range: range.value, ...(range.value === "custom" ? dates : {}) });
    const answer = await props.get(q.toString());
    if (mine === latest) { data.value = answer; problem.value = ""; }
  } catch (e) {
    if (mine === latest) problem.value = messageOf(e);
  } finally {
    if (mine === latest) busy.value = false;
  }
}
function choose(r: string) { range.value = r; load(); }
const most = computed(() => { const r = data.value?.ranking[0]; return r ? r.up + r.down : 1; });
watch(() => JSON.stringify(props.about), load);
onMounted(load);
defineExpose({ load });
</script>

<template>
  <div class="history" :aria-busy="busy">
    <div class="ranges" role="group" aria-label="时间范围"><button v-for="[id, text] in RANGES" :key="id" type="button" :class="{ on: range === id }" :aria-pressed="range === id" @click="choose(id)">{{ text }}</button></div>
    <form v-if="range === 'custom'" class="dates" @submit.prevent="load">
      <label>从 <input v-model="dates.since" type="date" required :max="dates.until"></label><label>到 <input v-model="dates.until" type="date" required :max="day(0)"></label><button type="submit" :disabled="busy">查看</button>
    </form>
    <p v-if="problem" class="history-problem" role="alert">{{ problem }}</p>
    <template v-if="data">
      <p class="sums"><b>{{ bytes(data.up + data.down) }}</b><span>下载 {{ bytes(data.down) }} · 上传 {{ bytes(data.up) }}</span></p>
      <TrafficChart :points="data.points" :unit="data.unit" />
      <template v-if="data.ranking.length">
        <h4>{{ ranking }}</h4>
        <ol class="ranking"><li v-for="r in data.ranking" :key="r.id">
          <span class="who">{{ r.kind ? (r.kind === "port" ? "IXR · " : "IX · ") : "" }}{{ r.name }}{{ r.deleted ? (r.kind ? "（已取消）" : "（已删除）") : "" }}</span>
          <span class="track"><i :style="{ width: `${Math.max(1, ((r.up + r.down) / most) * 100)}%` }"></i></span><b>{{ bytes(r.up + r.down) }}</b>
        </li></ol>
      </template>
      <p v-else-if="!data.up && !data.down" class="none">这段时间没有流量。</p>
    </template>
    <p v-else-if="!problem" class="none">正在加载…</p>
  </div>
</template>
