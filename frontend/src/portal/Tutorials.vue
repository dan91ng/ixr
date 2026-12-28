<script setup lang="ts">
import { computed, nextTick, ref } from "vue";
import Pieces from "./Pieces.vue";
import "./tutorials.css";
import { type Block, type Picture, type Tutorial, parse, safeUrl } from "./markdown";

const props = defineProps<{ items: Tutorial[]; base?: string }>(); // base: where the pictures come from
const chosen = ref(props.items[0].id);
const large = ref<Picture | null>(null);
const closer = ref<HTMLButtonElement | null>(null);

const t = computed(() => props.items.find((x) => x.id === chosen.value) ?? props.items[0]);
// The first paragraph and the first picture form the header, like on the old page. A heading and its list become a fold-out.
const parts = computed(() => {
  const blocks = parse(t.value, props.base);
  const lead = blocks[0]?.kind === "text" ? blocks.shift() : undefined;
  const cover = blocks[0]?.kind === "pictures" && blocks[0].pictures.length === 1 ? (blocks.shift() as { pictures: Picture[] }).pictures[0] : undefined;
  const body: (Block | { kind: "fold"; heading: Block; inside: Block })[] = [];
  for (let i = 0; i < blocks.length; i++) {
    if (blocks[i].kind === "heading" && blocks[i + 1]?.kind === "list") body.push({ kind: "fold", heading: blocks[i], inside: blocks[++i] });
    else body.push(blocks[i]);
  }
  return { lead, cover, body };
});
async function enlarge(p: Picture) {
  large.value = p;
  await nextTick();
  closer.value?.focus();
}
const short = (x: Tutorial) => (/android|安卓/i.test(x.platform + x.title) ? "安卓 · " : /windows/i.test(x.platform) ? "Windows · " : "") + x.title.split(" ")[0];
</script>

<template>
  <section class="card tutorial-card">
    <div class="section-head"><h2>客户端使用教程</h2><span class="hint">点击图片可以放大</span></div>
    <div class="tutorial-tabs" role="tablist">
      <button v-for="x in items" :key="x.id" type="button" role="tab" class="tutorial-tab" :class="{ 'is-active': x.id === t.id }" :aria-selected="x.id === t.id" @click="chosen = x.id">{{ short(x) }}</button>
    </div>
    <div class="tutorial-panel" role="tabpanel">
      <div class="tutorial-hero">
        <div>
          <span class="tutorial-badge">{{ t.platform }}</span>
          <h3>{{ t.title }}</h3>
          <p v-if="parts.lead && 'pieces' in parts.lead"><Pieces :pieces="parts.lead.pieces" /></p>
          <div class="tutorial-actions">
            <a v-for="(d, i) in t.downloads.filter((d) => safeUrl(d.url))" :key="d.url" class="btn" :class="i ? 'light' : 'primary'" :href="d.url" target="_blank" rel="noopener noreferrer">{{ d.label }}</a>
          </div>
        </div>
        <button v-if="parts.cover" type="button" class="picture" @click="enlarge(parts.cover)"><img :src="parts.cover.src" :alt="parts.cover.alt"></button>
      </div>
      <template v-for="(b, i) in parts.body" :key="i">
        <ol v-if="b.kind === 'steps'" class="tutorial-steps"><li v-for="(x, k) in b.items" :key="k"><div><Pieces :pieces="x" /></div></li></ol>
        <div v-else-if="b.kind === 'pictures'" class="tutorial-shots">
          <figure v-for="p in b.pictures" :key="p.src"><button type="button" class="picture" @click="enlarge(p)"><img :src="p.src" :alt="p.alt" loading="lazy"></button><figcaption>{{ p.alt }}</figcaption></figure>
        </div>
        <details v-else-if="b.kind === 'fold'" class="tutorial-faq">
          <summary><Pieces v-if="'pieces' in b.heading" :pieces="b.heading.pieces" /></summary>
          <ul v-if="'items' in b.inside"><li v-for="(x, k) in b.inside.items" :key="k"><Pieces :pieces="x" /></li></ul>
        </details>
        <ul v-else-if="b.kind === 'list'"><li v-for="(x, k) in b.items" :key="k"><Pieces :pieces="x" /></li></ul>
        <h3 v-else-if="b.kind === 'heading'"><Pieces :pieces="b.pieces" /></h3>
        <div v-else-if="b.kind === 'note'" class="tutorial-note"><div><Pieces :pieces="b.pieces" /></div></div>
        <p v-else-if="b.kind === 'text'"><Pieces :pieces="b.pieces" /></p>
      </template>
    </div>
    <div v-if="large" class="tutorial-lightbox" role="dialog" aria-modal="true" :aria-label="large.alt" @click="large = null" @keydown.esc="large = null">
      <button ref="closer" type="button" class="tutorial-lightbox-close" aria-label="关闭">×</button>
      <img :src="large.src" :alt="large.alt">
      <div class="tutorial-lightbox-caption">{{ large.alt }}</div>
    </div>
  </section>
</template>
