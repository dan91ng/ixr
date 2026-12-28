<script setup lang="ts">
import { computed } from "vue";
import "./history.css";
import { bytes } from "./shared";

// Who used most: a name, a bar and the amount. Lines and ports of one user say which of the two they are.
export interface Row { id: number; name: string; deleted: boolean; up: number; down: number; kind?: string }
const props = defineProps<{ rows: Row[]; stacked?: boolean }>();
const most = computed(() => { const r = props.rows[0]; return r ? r.up + r.down : 1; });
</script>

<template>
  <ol class="ranking" :class="{ stacked }"><li v-for="r in rows" :key="r.id">
    <span class="who">{{ r.kind ? (r.kind === "port" ? "IXR · " : "IX · ") : "" }}{{ r.name }}{{ r.deleted ? (r.kind ? "（已取消）" : "（已删除）") : "" }}</span>
    <span class="track"><i :style="{ width: `${Math.max(1, ((r.up + r.down) / most) * 100)}%` }"></i></span><b>{{ bytes(r.up + r.down) }}</b>
  </li></ol>
</template>
