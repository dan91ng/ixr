<script setup lang="ts">
import { ref } from "vue";
import { copy } from "./shared";

const props = defineProps<{ text: string; label?: string }>();
const state = ref("");
async function run() {
  state.value = (await copy(props.text)) ? "已复制" : "复制失败，请手动选择";
  setTimeout(() => { state.value = ""; }, 1800);
}
</script>

<template><button type="button" class="btn ghost" @click="run">{{ state || label || "复制" }}</button></template>
