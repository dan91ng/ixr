<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { time } from "../shared";
import PageHead from "./PageHead.vue";
import SettingInput from "./SettingInput.vue";
import { app, call, change, say, shown, sure, typed, useAction } from "./state";

const all = computed(() => app.data!.settings.filter((s) => s.key.startsWith("notify.")));
const events = computed(() => all.value.filter((s) => s.kind === "switch"));
const others = computed(() => all.value.filter((s) => s.kind !== "switch"));
const values = reactive<Record<string, any>>(Object.fromEntries(all.value.map((s) => [s.key, shown(s)])));

const state = ref<{ hint: string | null; readable: boolean; chat: string | null; problem: string | null; last_sent: string | null } | null>(null);
const token = ref("");
const bot = useAction();
const form = useAction();
const load = async () => { state.value = await call("GET", "/telegram"); };
const saveToken = () => bot.run(async () => {
  await call("PUT", "/telegram", { token: token.value });
  token.value = "";
  await load();
  say("令牌已保存");
}, true);
const remove = () => bot.run(async () => {
  await sure("移除机器人", "移除后不再发送任何通知。", "移除");
  await call("DELETE", "/telegram");
  await load();
  say("已移除");
}, true);
const test = () => bot.run(async () => {
  await call("POST", "/telegram/test");
  await load();
  say("测试消息已发出，请到 Telegram 查看");
}, true);
const save = () => form.run(async () => {
  const changed = all.value.filter((s) => values[s.key] !== shown(s));
  if (!changed.length) throw new Error("没有需要保存的修改");
  await change("PUT", "/settings", Object.fromEntries(changed.map((s) => [s.key, typed(s, values[s.key])])));
  for (const s of all.value) values[s.key] = shown(s);
  await load();
}, true);
onMounted(() => bot.run(load, true));
</script>

<template>
  <section class="section">
    <PageHead title="消息通知" hint="通过 Telegram 只发给你，不接收任何命令" />
    <div v-if="state?.problem" class="card flash err" role="alert"><b>通知没有发出去：{{ state.problem }}。</b>会自动重试。</div>
    <div class="card">
      <h3>机器人</h3>
      <ol class="hint steps"><li>在 Telegram 里找 @BotFather，发送 /newbot，按提示创建机器人，得到令牌。</li><li>给你的机器人随便发一句话，否则它不能给你发消息。</li><li>把令牌填在这里，在下方填写接收会话，保存后发一条测试消息。</li></ol>
      <p v-if="state?.hint">当前令牌：<code>••••••{{ state.hint }}</code><template v-if="state.last_sent">，最近一次发送 {{ time(state.last_sent) }}</template></p>
      <div v-if="state && !state.readable" class="note">这个令牌是在另一台服务器上保存的，请重新填写。</div>
      <form class="line-form" @submit.prevent="saveToken"><input v-model="token" type="password" autocomplete="off" required :placeholder="state?.hint ? '填入新的令牌来替换' : '粘贴机器人令牌'" aria-label="机器人令牌"><button class="btn" :disabled="bot.busy.value">保存令牌</button></form>
      <div v-if="bot.problem.value" class="problem" role="alert">{{ bot.problem.value }}</div>
      <div v-if="state?.hint" class="actions top-space"><button type="button" class="btn ghost" :disabled="bot.busy.value || !state.chat" @click="test">发送测试消息</button><button type="button" class="btn red" :disabled="bot.busy.value" @click="remove">移除机器人</button><span v-if="!state.chat" class="hint">先在下方填写并保存接收会话</span></div>
    </div>
    <form class="card" @submit.prevent="save">
      <h3>发给谁、发什么</h3>
      <div class="checks"><label v-for="s in events" :key="s.key" class="check" :title="s.help"><input v-model="values[s.key]" type="checkbox"> {{ s.label }}</label></div>
      <div class="grid top-space">
        <div v-for="s in others" :key="s.key" class="field"><label :for="s.key">{{ s.label }}</label><SettingInput v-model="values[s.key]" :setting="s" /><span class="hint">{{ s.help }}</span></div>
      </div>
      <p class="hint">不知道自己的会话编号时，在 Telegram 里给 @userinfobot 发一句话，它会告诉你。</p>
      <div v-if="form.problem.value" class="problem" role="alert">{{ form.problem.value }}</div>
      <button class="btn" :disabled="form.busy.value">{{ form.busy.value ? "正在保存…" : "保存" }}</button>
    </form>
  </section>
</template>
