<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import Preview from "../portal/Tutorials.vue";
import { bytes } from "../shared";
import { type FullTutorial, type TutorialText, call, drafts, say, useAction } from "./state";

const props = defineProps<{ tutorial: FullTutorial; imageBytes: number }>();
const emit = defineEmits<{ changed: [] }>();
const id = props.tutorial.id;
const { busy, problem, run } = useAction();
const area = ref<HTMLTextAreaElement | null>(null);

const saved = (): TutorialText => {
  const { title, platform, body, downloads, enabled } = props.tutorial;
  return JSON.parse(JSON.stringify({ title, platform, body, downloads, enabled }));
};
// What is typed survives a look at another page; it is gone only after saving, or when somebody says so.
const f = reactive<TutorialText>(drafts[id] ? JSON.parse(JSON.stringify(drafts[id])) : saved());
watch([f, () => props.tutorial], () => {
  if (JSON.stringify(f) === JSON.stringify(saved())) delete drafts[id];
  else drafts[id] = JSON.parse(JSON.stringify(f));
}, { deep: true });
const warn = (e: BeforeUnloadEvent) => { if (Object.keys(drafts).length) e.preventDefault(); };
onMounted(() => addEventListener("beforeunload", warn));
onUnmounted(() => removeEventListener("beforeunload", warn));

const preview = computed(() => [{ id, title: f.title || "标题", platform: f.platform || "平台", body: f.body, downloads: f.downloads }]);
const used = (name: string) => f.body.includes(`(image:${name})`);

const save = () => run(async () => {
  await call("PUT", `/tutorials/${id}`, f);
  // The panel trims what is typed; take that over, unless something was typed meanwhile.
  const sent = JSON.stringify(f);
  emit("changed");
  const stop = watch(() => props.tutorial, () => { if (JSON.stringify(f) === sent) Object.assign(f, saved()); stop(); });
  say(f.enabled ? "已保存，用户现在就能看到" : "已保存，教程没有启用，用户看不到");
}, true);
function discard() { Object.assign(f, saved()); problem.value = ""; }

// ---------- writing ----------
const TOOLS: [string, string, string][] = [
  ["小标题", "### ", "小标题"], ["步骤", "1. ", "**步骤名称**：说明"], ["列表", "- ", "内容"], ["提醒", "> ", "**提醒：** 内容"],
];
async function put(text: string, select = "") {
  const el = area.value!;
  const [a, b] = [el.selectionStart, el.selectionEnd];
  f.body = f.body.slice(0, a) + text + f.body.slice(b);
  await nextTick();
  el.focus();
  const from = select ? a + text.lastIndexOf(select) : a + text.length;
  el.setSelectionRange(from, from + select.length);
}
// On a line of its own, below the one the cursor is in.
async function putLine(line: string, select = "", gap = false) {
  const el = area.value!;
  const next = f.body.indexOf("\n", el.selectionEnd);
  const at = next < 0 ? f.body.length : next;
  el.setSelectionRange(at, at);
  const empty = !f.body.slice(f.body.lastIndexOf("\n", at - 1) + 1, at).trim();
  await put((at === 0 || empty ? "" : gap ? "\n\n" : "\n") + line, select);
}
function wrap(before: string, after: string, sample: string) {
  const el = area.value!;
  const text = f.body.slice(el.selectionStart, el.selectionEnd) || sample;
  put(before + text + after, text);
}

// ---------- pictures ----------
async function shrink(file: File): Promise<Blob> {
  const picture = await createImageBitmap(file).catch(() => { throw new Error(`无法读取图片 ${file.name}`); });
  for (const side of [1600, 1200, 900]) {
    const scale = Math.min(1, side / Math.max(picture.width, picture.height));
    const c = document.createElement("canvas");
    [c.width, c.height] = [Math.round(picture.width * scale), Math.round(picture.height * scale)];
    const ctx = c.getContext("2d")!;
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.drawImage(picture, 0, 0, c.width, c.height);
    const small = await new Promise<Blob | null>((done) => c.toBlob(done, "image/jpeg", 0.85));
    if (small && small.size <= props.imageBytes) return small;
  }
  throw new Error(`图片 ${file.name} 太大，请先缩小`);
}
async function base64(b: Blob): Promise<string> {
  return new Promise((done, fail) => {
    const r = new FileReader();
    r.onload = () => done(String(r.result).split(",")[1] ?? "");
    r.onerror = () => fail(new Error("无法读取图片"));
    r.readAsDataURL(b);
  });
}
const upload = (e: Event) => run(async () => {
  const box = e.target as HTMLInputElement;
  const files = [...(box.files ?? [])];
  box.value = "";
  try {
    for (const file of files) {
      const { name } = await call("POST", `/tutorials/${id}/images`, { data: await base64(file.size > props.imageBytes ? await shrink(file) : file) });
      const alt = file.name.replace(/\.\w+$/, "").replace(/[[\]()!*\n]/g, " ").trim() || "图片说明";
      await putLine(`![${alt}](image:${name})`, alt);
    }
    if (files.length) say("图片已放进正文，请修改图片说明并保存");
  } finally { emit("changed"); }
}, true);
const removeImage = (name: string) => run(async () => {
  await call("DELETE", `/tutorials/${id}/images/${name}`);
  emit("changed");
}, true);
</script>

<template>
  <form @submit.prevent="save">
    <div class="grid">
      <div class="field"><label :for="`t${id}t`">标题</label><input :id="`t${id}t`" v-model="f.title" required maxlength="64"></div>
      <div class="field"><label :for="`t${id}p`">适用平台</label><input :id="`t${id}p`" v-model="f.platform" required maxlength="64"></div>
    </div>

    <h4>下载按钮</h4>
    <div v-for="(d, i) in f.downloads" :key="i" class="download-row">
      <input v-model="d.label" required maxlength="64" placeholder="按钮文字，例如 下载 APK" :aria-label="`第 ${i + 1} 个按钮的文字`">
      <input v-model.trim="d.url" type="url" required maxlength="500" placeholder="https://…" :aria-label="`第 ${i + 1} 个按钮的链接`">
      <button type="button" class="btn ghost compact" @click="f.downloads.splice(i, 1)">去掉</button>
    </div>
    <button type="button" class="btn ghost compact" :disabled="f.downloads.length >= 10" @click="f.downloads.push({ label: '', url: '' })">添加下载按钮</button>

    <h4><label :for="`t${id}b`">正文</label></h4>
    <div class="actions">
      <button v-for="[text, mark, sample] in TOOLS" :key="text" type="button" class="btn ghost compact" @click="putLine(mark + sample, sample, text !== '步骤' && text !== '列表')">{{ text }}</button>
      <button type="button" class="btn ghost compact" @click="wrap('**', '**', '文字')">加粗</button>
      <button type="button" class="btn ghost compact" @click="wrap('[', '](https://)', '链接文字')">链接</button>
      <label class="btn compact file" :class="{ busy }">上传图片<input type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple :disabled="busy" @change="upload"></label>
    </div>
    <div class="field top-space"><textarea :id="`t${id}b`" ref="area" v-model="f.body" rows="16" maxlength="50000" /></div>
    <p class="hint">第一段文字和紧跟着的第一张图片显示在最上面。小标题后面紧跟列表时，会变成可以展开的“常见问题”。超过 1 MB 的图片会自动缩小。</p>

    <template v-if="tutorial.images.length">
      <h4>图片</h4>
      <div class="image-grid">
        <div v-for="x in tutorial.images" :key="x.name" class="image-card">
          <img :src="`/api/admin/tutorials/${id}/images/${x.name}`" :alt="x.name" loading="lazy">
          <div class="hint">{{ bytes(x.size) }} · {{ used(x.name) ? "正文在用" : "没有用到" }}</div>
          <div class="actions">
            <button v-if="!used(x.name)" type="button" class="btn ghost compact" @click="putLine(`![图片说明](image:${x.name})`, '图片说明')">放进正文</button>
            <button v-if="!used(x.name)" type="button" class="btn red compact" :disabled="busy" @click="removeImage(x.name)">删除</button>
          </div>
        </div>
      </div>
    </template>

    <label class="check top-space"><input v-model="f.enabled" type="checkbox"> 启用（用户能看到）</label>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <div class="actions">
      <button class="btn" :disabled="busy">{{ busy ? "请稍等…" : "保存" }}</button>
      <button v-if="drafts[id]" type="button" class="btn ghost" :disabled="busy" @click="discard">放弃修改</button>
    </div>
  </form>
  <h4>预览（用户看到的样子）</h4>
  <Preview :items="preview" base="/api/admin" />
</template>
