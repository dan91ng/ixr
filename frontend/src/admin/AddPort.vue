<script setup lang="ts">
import PortForm from "./PortForm.vue";

const show = (id: number | null) => { location.hash = `#/ports/${id ?? ""}`; };
</script>

<template>
  <section class="section"><div class="card"><h2>新增 IXR 端口</h2><PortForm :port="null" @saved="show" /></div></section>
</template>
