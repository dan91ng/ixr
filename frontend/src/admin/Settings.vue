<script setup lang="ts">
import { reactive } from "vue";
import { app, change, load, useAction } from "./state";

const values = reactive<Record<string, any>>(Object.fromEntries(app.data!.settings.map((s) => [s.key, s.value ?? ""])));
const { busy, problem, run } = useAction();
const save = () => run(async () => {
  const changed = app.data!.settings.filter((s) => values[s.key] !== (s.value ?? ""));
  if (!changed.length) throw new Error("没有需要保存的修改");
  await change("PUT", "/settings", Object.fromEntries(changed.map((s) => [s.key, values[s.key] === "" ? null : values[s.key]])));
  await load(); // the name and the time zone are shown everywhere
}, true);
</script>

<template>
  <section class="section">
    <div class="section-head"><h2>系统设置</h2></div>
    <form class="card" @submit.prevent="save">
      <div class="grid">
        <div v-for="s in app.data!.settings" :key="s.key" class="field">
          <label :for="s.key">{{ s.label }}</label>
          <input v-if="s.number" :id="s.key" v-model.number="values[s.key]" type="number" min="1" max="65535">
          <input v-else :id="s.key" v-model.trim="values[s.key]">
          <span class="hint">{{ s.help }}</span>
        </div>
      </div>
      <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
      <button class="btn" :disabled="busy">{{ busy ? "正在保存…" : "保存设置" }}</button>
    </form>
  </section>
</template>
