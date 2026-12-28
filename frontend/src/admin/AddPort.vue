<script setup lang="ts">
import PageHead from "./PageHead.vue";
import PortForm from "./PortForm.vue";

const show = (id: number | null) => { location.hash = `#/ports/${id ?? ""}`; };
</script>

<template>
  <section class="section"><PageHead title="新增端口"><a class="btn ghost" href="#/ports">返回</a></PageHead><div class="card"><PortForm :port="null" @saved="show" /></div></section>
</template>
