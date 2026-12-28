<script setup lang="ts">
import type { Piece } from "./markdown";

defineProps<{ pieces: Piece[] }>();
</script>

<template><template v-for="(p, i) in pieces" :key="i"><b v-if="p.bold">{{ p.text }}</b><a v-else-if="p.href" :href="p.href" target="_blank" rel="noopener noreferrer">{{ p.text }}</a><template v-else>{{ p.text }}</template></template></template>
