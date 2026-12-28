<script setup lang="ts">
import { computed } from "vue";
import { bytes } from "../shared";

export interface Row { id: number; name: string; up: number; down: number; deleted?: boolean; extra?: string[] }
const props = defineProps<{ first: string; more?: string[]; rows: Row[]; empty: string }>();

const total = computed(() => props.rows.reduce((n, r) => n + r.up + r.down, 0));
const sorted = computed(() => [...props.rows].sort((a, b) => b.up + b.down - a.up - a.down));
const share = (r: Row) => (total.value ? ((r.up + r.down) / total.value) * 100 : 0);
</script>

<template>
  <p v-if="!rows.length" class="hint">{{ empty }}</p>
  <div v-else class="table-wrap">
    <table class="usage-table">
      <thead><tr><th>{{ first }}</th><th>使用占比</th><th>总量</th><th>上传</th><th>下载</th><th v-for="m in more" :key="m">{{ m }}</th></tr></thead>
      <tbody>
        <template v-for="r in sorted" :key="r.id">
          <tr>
            <td><slot name="name" :row="r"><b>{{ r.name }}</b></slot><span v-if="r.deleted" class="hint">（已删除）</span></td>
            <td><div class="bar"><i :style="{ width: share(r) + '%' }"></i></div><span class="hint">{{ share(r).toFixed(1) }}%</span></td>
            <td>{{ bytes(r.up + r.down) }}</td><td>{{ bytes(r.up) }}</td><td>{{ bytes(r.down) }}</td>
            <td v-for="(x, i) in r.extra" :key="i">{{ x }}</td>
          </tr>
          <slot name="after" :row="r" />
        </template>
      </tbody>
    </table>
  </div>
</template>
