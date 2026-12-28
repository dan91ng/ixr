<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import "./history.css";
import { bytes, session } from "./shared";

// Download and upload over time, one column for each hour, day or month.
export interface Point { at: string; up: number; down: number }
const props = defineProps<{ points: Point[]; unit: "hour" | "day" | "month" }>();

const HEIGHT = 230, LEFT = 66, RIGHT = 8, TOP = 12, BOTTOM = 26, GAP = 2;
const box = ref<HTMLElement | null>(null);
const width = ref(700);
const chosen = ref<number | null>(null);
let watcher: ResizeObserver | undefined;
onMounted(() => {
  watcher = new ResizeObserver(([e]) => { width.value = Math.max(240, Math.floor(e.contentRect.width)); });
  watcher.observe(box.value!);
});
onUnmounted(() => watcher?.disconnect());
watch(() => props.points, () => { chosen.value = null; });

const plot = computed(() => HEIGHT - TOP - BOTTOM);
const step = computed(() => (width.value - LEFT - RIGHT) / Math.max(1, props.points.length));
const bar = computed(() => Math.max(1, Math.min(24, step.value - Math.min(4, step.value * 0.25))));
const left = (i: number) => LEFT + step.value * i + (step.value - bar.value) / 2;

// Round numbers in the unit in which they are written.
const ticks = computed(() => {
  const top = Math.max(1, ...props.points.map((p) => p.up + p.down));
  const unit = 1024 ** Math.floor(Math.log(top) / Math.log(1024));
  const size = [1, 2, 5, 10, 20, 50, 100, 200, 256, 512].find((n) => n * 4 * unit >= top) ?? 512;
  const count = Math.max(1, Math.ceil(top / (size * unit)));
  return Array.from({ length: count + 1 }, (_, i) => i * size * unit);
});
const highest = computed(() => ticks.value[ticks.value.length - 1]);
const tall = (n: number) => (n ? Math.max(1, (n / highest.value) * plot.value) : 0);
const y = (n: number) => TOP + plot.value - (n / highest.value) * plot.value;
const tick = (n: number) => (n ? bytes(n).replace(/\.00 /, " ") : "0");

const columns = computed(() => props.points.map((p, i) => {
  const x = left(i), w = bar.value, base = TOP + plot.value;
  const down = tall(p.down), gap = p.down && p.up ? GAP : 0, up = tall(p.up);
  // Round at the end of the data, straight where it stands on something.
  const shape = (bottom: number, h: number, round: boolean) => {
    const r = round ? Math.min(4, w / 2, h) : 0;
    return `M${x},${bottom}V${bottom - h + r}q0,${-r} ${r},${-r}H${x + w - r}q${r},0 ${r},${r}V${bottom}Z`;
  };
  return { down: down ? shape(base, down, !up) : "", up: up ? shape(base - down - gap, up, true) : "" };
}));

const format = (options: Intl.DateTimeFormatOptions) => {
  const f = new Intl.DateTimeFormat("sv-SE", { timeZone: session.timezone, ...options });
  return (p: Point) => f.format(new Date(p.at));
};
const long = computed(() => format(props.unit === "hour" ? { dateStyle: "short", timeStyle: "short" } : props.unit === "day" ? { dateStyle: "short" } : { year: "numeric", month: "2-digit" }));
const labels = computed(() => {
  const every = Math.max(1, Math.ceil(66 / step.value));
  return props.points.map((p, i) => ({ i, text: long.value(p).slice(props.unit === "hour" ? 11 : props.unit === "day" ? 5 : 0) })).filter(({ i }) => i % every === 0 && LEFT + step.value * (i + 0.5) < width.value - 18);
});

function point(e: PointerEvent) {
  const x = e.clientX - (e.currentTarget as Element).getBoundingClientRect().left - LEFT;
  chosen.value = x < 0 ? null : Math.min(props.points.length - 1, Math.floor(x / step.value));
}
function key(e: KeyboardEvent) {
  const way = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
  if (!way) return;
  e.preventDefault();
  chosen.value = Math.min(props.points.length - 1, Math.max(0, (chosen.value ?? (way > 0 ? -1 : props.points.length)) + way));
}
const tip = computed(() => {
  const p = chosen.value === null ? undefined : props.points[chosen.value];
  if (!p) return null;
  const middle = LEFT + step.value * (chosen.value! + 0.5);
  const right = middle > width.value / 2;
  return { p, style: right ? { right: `${width.value - middle + 10}px` } : { left: `${middle + 10}px` } };
});
const total = computed(() => props.points.reduce((n, p) => n + p.up + p.down, 0));
</script>

<template>
  <div class="chart-legend"><span><i class="down"></i>下载</span><span><i class="up"></i>上传</span></div>
  <div ref="box" class="chart">
    <svg :width="width" :height="HEIGHT" role="img" tabindex="0" :aria-label="`流量图，共 ${bytes(total)}。用左右方向键查看每一项`" @pointermove="point" @pointerdown="point" @pointerleave="chosen = null" @blur="chosen = null" @keydown="key">
      <g v-for="t in ticks" :key="t"><line class="grid-line" :x1="LEFT" :x2="width - RIGHT" :y1="y(t)" :y2="y(t)" /><text :x="LEFT - 8" :y="y(t) + 4" text-anchor="end">{{ tick(t) }}</text></g>
      <rect v-if="chosen !== null" class="band" :x="LEFT + step * chosen" :y="TOP" :width="step" :height="plot" />
      <g v-for="(c, i) in columns" :key="i"><path v-if="c.down" class="down" :d="c.down" /><path v-if="c.up" class="up" :d="c.up" /></g>
      <text v-for="l in labels" :key="l.i" :x="LEFT + step * (l.i + 0.5)" :y="HEIGHT - 8" text-anchor="middle">{{ l.text }}</text>
    </svg>
    <div v-if="tip" class="chart-tip" role="status" :style="tip.style"><b>{{ long(tip.p) }}</b><span><i class="down"></i>下载 {{ bytes(tip.p.down) }}</span><span><i class="up"></i>上传 {{ bytes(tip.p.up) }}</span><span>合计 {{ bytes(tip.p.up + tip.p.down) }}</span></div>
  </div>
  <details class="chart-table"><summary>用表格查看</summary>
    <div><table><thead><tr><th>时间</th><th>下载</th><th>上传</th><th>合计</th></tr></thead>
      <tbody><tr v-for="p in points" :key="p.at"><td>{{ long(p) }}</td><td>{{ bytes(p.down) }}</td><td>{{ bytes(p.up) }}</td><td>{{ bytes(p.up + p.down) }}</td></tr></tbody></table></div>
  </details>
</template>
