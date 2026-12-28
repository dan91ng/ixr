<script setup lang="ts">
import { computed, ref, watch } from "vue";
import SettingInput from "./SettingInput.vue";
import { app, change, shown, typed, useAction } from "./state";

// One setting with its own save button, for the pages where the old system had it.
const props = defineProps<{ name: string; title: string; button: string }>();
const setting = computed(() => app.data!.settings.find((s) => s.key === props.name)!);
const value = ref<string | number>("");
watch(() => shown(setting.value), (v) => { value.value = v; }, { immediate: true });
const { busy, problem, run } = useAction();
const save = () => run(() => change("PUT", "/settings", { [props.name]: typed(setting.value, value.value) }), true);
</script>

<template>
  <form class="field" @submit.prevent="save">
    <label :for="name">{{ title }}</label>
    <SettingInput v-model="value" :setting="setting" />
    <span class="hint">{{ setting.help }}</span>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <button class="btn ghost" :disabled="busy">{{ button }}</button>
  </form>
</template>
