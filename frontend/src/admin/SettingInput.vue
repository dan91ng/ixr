<script setup lang="ts">
import type { Setting } from "./state";

// The right kind of input for a setting; what it may contain is checked by the panel.
defineProps<{ setting: Setting }>();
const value = defineModel<any>({ required: true });
</script>

<template>
  <input v-if="setting.kind === 'number'" :id="setting.key" v-model.number="value" type="number" :min="setting.min" :max="setting.max" :required="!setting.optional">
  <label v-else-if="setting.kind === 'switch'" class="check"><input :id="setting.key" v-model="value" type="checkbox"> 开启</label>
  <select v-else-if="setting.kind === 'choice'" :id="setting.key" v-model="value"><option v-for="o in setting.options" :key="o" :value="o">{{ o }}</option></select>
  <textarea v-else-if="setting.kind === 'list' || setting.kind === 'numbers'" :id="setting.key" v-model="value" rows="3" placeholder="每行一个" />
  <textarea v-else-if="setting.kind === 'lines'" :id="setting.key" v-model="value" rows="8" spellcheck="false" wrap="off" />
  <input v-else :id="setting.key" v-model.trim="value">
</template>
