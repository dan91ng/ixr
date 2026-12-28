<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import TutorialForm from "./TutorialForm.vue";
import PageHead from "./PageHead.vue";
import { type FullTutorial, call, drafts, say, sure, useAction } from "./state";

const data = ref<{ image_bytes: number; tutorials: FullTutorial[] } | null>(null);
const open = ref<number | null>(null);
const fresh = reactive({ title: "", platform: "" });
const list = useAction();
const adding = useAction();

const load = async () => { data.value = await call("GET", "/tutorials"); };
const toggle = (id: number) => { open.value = open.value === id ? null : id; };
const add = () => adding.run(async () => {
  const { id } = await call("POST", "/tutorials", fresh);
  Object.assign(fresh, { title: "", platform: "" });
  await load();
  open.value = id;
  say("教程已创建，现在用户还看不到。写好后请勾选“启用”");
}, true);
const move = (i: number, by: number) => list.run(async () => {
  const ids = data.value!.tutorials.map((t) => t.id);
  [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
  await call("PUT", "/tutorials-order", { ids });
  await load();
});
const remove = (t: FullTutorial) => list.run(async () => {
  await sure("删除教程", `删除“${t.title}”和它的图片？删除后无法找回。只是不想让用户看到时，可以停用它。`, "删除");
  await call("DELETE", `/tutorials/${t.id}`);
  delete drafts[t.id];
  say("教程已删除");
  await load();
});
onMounted(() => list.run(load));
</script>

<template>
  <section class="section">
    <PageHead title="使用教程" hint="显示在用户页面，按这里的顺序排列。保存后立即生效" />
    <div v-if="!data" class="card empty">{{ list.problem.value || "正在加载…" }}</div>
    <div v-else-if="!data.tutorials.length" class="card empty">还没有教程，用户页面不会显示教程这一栏。</div>
    <div v-for="(t, i) in data?.tutorials ?? []" :key="t.id" class="card rule" :class="{ off: !t.enabled && open !== t.id }">
      <div class="section-head">
        <h3>{{ t.title }} <span class="mini-pill">{{ t.platform }}</span> <span v-if="!t.enabled" class="status-badge off">已停用</span> <span v-if="drafts[t.id]" class="status-badge watching">有未保存的修改</span></h3>
        <div class="actions">
          <button type="button" class="btn ghost compact" :disabled="list.busy.value || i === 0" :aria-label="`上移 ${t.title}`" @click="move(i, -1)">上移</button>
          <button type="button" class="btn ghost compact" :disabled="list.busy.value || i === data!.tutorials.length - 1" :aria-label="`下移 ${t.title}`" @click="move(i, 1)">下移</button>
          <button type="button" class="btn compact" :aria-expanded="open === t.id" @click="toggle(t.id)">{{ open === t.id ? "收起" : "编辑" }}</button>
          <button type="button" class="btn red compact" :disabled="list.busy.value" @click="remove(t)">删除</button>
        </div>
      </div>
      <TutorialForm v-if="open === t.id" :tutorial="t" :image-bytes="data!.image_bytes" @changed="load" />
    </div>
    <form class="card" @submit.prevent="add">
      <h3>新增教程</h3>
      <div class="grid">
        <div class="field"><label for="nt">标题</label><input id="nt" v-model.trim="fresh.title" required maxlength="64" placeholder="例如 Shadowrocket 基础使用"></div>
        <div class="field"><label for="np">适用平台</label><input id="np" v-model.trim="fresh.platform" required maxlength="64" placeholder="例如 iOS 15+"></div>
      </div>
      <div v-if="adding.problem.value" class="problem" role="alert">{{ adding.problem.value }}</div>
      <button class="btn green" :disabled="adding.busy.value">创建并开始编写</button>
    </form>
  </section>
</template>
