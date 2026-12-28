<script setup lang="ts">
// The top of every page: what it is called, a line about it, and on the right what can be done.
defineProps<{ title: string; hint?: string }>();
</script>

<template>
  <header class="page-head">
    <div><h1>{{ title }}</h1><p v-if="hint || $slots.hint" class="hint"><slot name="hint">{{ hint }}</slot></p></div>
    <div v-if="$slots.default" class="actions"><slot /></div>
  </header>
</template>
