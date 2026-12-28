<script setup lang="ts">
import { computed, reactive } from "vue";
import PageHead from "./PageHead.vue";
import ServerInfo from "./ServerInfo.vue";
import SettingInput from "./SettingInput.vue";
import { app, change, load, shown, typed, useAction } from "./state";

const all = computed(() => app.data!.settings.filter((s) => !s.key.startsWith("notify."))); // these have a page of their own
const groups = computed(() => [...new Set(all.value.map((s) => s.group))]);
const values = reactive<Record<string, any>>(Object.fromEntries(all.value.map((s) => [s.key, shown(s)])));
const { busy, problem, run } = useAction();
const save = () => run(async () => {
  const changed = all.value.filter((s) => values[s.key] !== shown(s));
  if (!changed.length) throw new Error("没有需要保存的修改");
  await change("PUT", "/settings", Object.fromEntries(changed.map((s) => [s.key, typed(s, values[s.key])])));
  await load(); // the name and the time zone are shown everywhere
  for (const s of all.value) values[s.key] = shown(s); // as the panel has tidied it
}, true);
</script>

<template>
  <section class="section">
    <PageHead title="系统设置" />
    <form @submit.prevent="save">
      <div v-for="g in groups" :key="g" class="card">
        <h3>{{ g }}</h3>
        <div class="grid">
          <div v-for="s in all.filter((x) => x.group === g)" :key="s.key" class="field" :class="{ span: s.kind === 'lines' }">
            <label :for="s.key">{{ s.label }}</label>
            <SettingInput v-model="values[s.key]" :setting="s" />
            <span class="hint">{{ s.help }}</span>
          </div>
        </div>
      </div>
      <div class="card save-bar">
        <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
        <button class="btn" :disabled="busy">{{ busy ? "正在保存…" : "保存设置" }}</button>
      </div>
    </form>
    <ServerInfo />
  </section>
</template>
