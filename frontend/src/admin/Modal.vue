<script setup lang="ts">
import { onMounted, ref } from "vue";

defineProps<{ title: string; wide?: boolean }>();
defineEmits<{ close: [] }>();
const box = ref<HTMLDialogElement | null>(null);
onMounted(() => box.value?.showModal());
</script>

<template>
  <dialog ref="box" :class="{ wide }" :aria-label="title" @cancel.prevent="$emit('close')">
    <h3>{{ title }}</h3>
    <slot />
  </dialog>
</template>
