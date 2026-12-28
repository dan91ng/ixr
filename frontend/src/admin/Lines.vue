<script setup lang="ts">
import { computed, reactive } from "vue";
import { type Node, change, openLines, useAction } from "./state";

const lines = computed(openLines);
const typed = reactive<Record<number, string>>({}); // names being changed, by line
const { busy, run } = useAction();
const changed = (n: Node) => n.line_id! in typed && typed[n.line_id!].trim() !== (n.line_name ?? "");

const save = (n: Node) => run(async () => {
  await change("PUT", `/lines/${n.line_id}`, { name: typed[n.line_id!] });
  delete typed[n.line_id!];
});
const move = (i: number, by: number) => run(async () => {
  const ids = lines.value.map((n) => n.line_id!);
  [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
  await change("PUT", "/lines-order", { ids });
});
</script>

<template>
  <div class="card">
    <div class="section-head"><h3>IX 线路名称和顺序</h3><span class="hint">用户按这里的名称和顺序看到线路，修改不会断开连接</span></div>
    <p v-if="!lines.length" class="empty">还没有开通线路。</p>
    <form v-for="(n, i) in lines" :key="n.line_id!" class="line-row" @submit.prevent="save(n)">
      <span class="user-identity"><b>{{ n.line_name ?? n.name }}</b><span>节点 {{ n.name }}</span></span>
      <input :value="typed[n.line_id!] ?? n.line_name ?? ''" maxlength="64" placeholder="留空则使用节点名" :aria-label="`${n.name} 的线路名称`" @input="typed[n.line_id!] = ($event.target as HTMLInputElement).value">
      <span class="actions">
        <button class="btn compact" :disabled="busy || !changed(n)">保存名称</button>
        <button type="button" class="btn ghost compact" :disabled="busy || i === 0" :aria-label="`上移 ${n.name}`" @click="move(i, -1)">上移</button>
        <button type="button" class="btn ghost compact" :disabled="busy || i === lines.length - 1" :aria-label="`下移 ${n.name}`" @click="move(i, 1)">下移</button>
      </span>
    </form>
  </div>
</template>
