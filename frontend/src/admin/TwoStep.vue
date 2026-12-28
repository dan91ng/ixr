<script setup lang="ts">
import { encode } from "uqr";
import { computed, reactive, ref } from "vue";
import CopyButton from "../CopyButton.vue";
import { app, call, load, say, useAction } from "./state";

type Wish = "begin" | "off" | "recovery-codes";
const WISHES: Record<Wish, string> = { begin: "重新绑定", off: "停用两步验证", "recovery-codes": "重新生成恢复码" };
const on = computed(() => app.me!.totp);
const wish = ref<Wish | null>(null);
const f = reactive({ current_password: "", code: "" });
const setup = ref<{ secret: string; uri: string } | null>(null);
const typed = ref("");
const codes = ref<string[]>([]);
const { busy, problem, run } = useAction();

const qr = computed(() => {
  if (!setup.value) return null;
  const { data, size } = encode(setup.value.uri, { border: 3 });
  return { size, path: data.map((row, y) => row.map((dark, x) => (dark ? `M${x} ${y}h1v1h-1z` : "")).join("")).join("") };
});

function want(w: Wish | null) {
  wish.value = w;
  problem.value = "";
  Object.assign(f, { current_password: "", code: "" });
}
const go = () => run(async () => {
  const w = wish.value!;
  const r = await call("POST", `/totp/${w}`, f);
  want(null);
  if (w === "begin") { setup.value = r; typed.value = ""; return; }
  codes.value = r.recovery_codes ?? [];
  say(w === "off" ? "两步验证已停用" : "已生成新的恢复码，旧的不能再用");
  await load();
}, true);
const confirm = () => run(async () => {
  codes.value = (await call("POST", "/totp/confirm", { code: typed.value })).recovery_codes;
  setup.value = null;
  say("两步验证已启用，其他地方的登录已退出");
  await load();
}, true);
</script>

<template>
  <div class="card narrow">
    <div class="section-head"><h2>两步验证</h2><span class="status-badge" :class="on ? 'on' : 'off'">{{ on ? "已启用" : "未启用" }}</span></div>

    <template v-if="codes.length">
      <div class="note">恢复码只显示这一次。手机丢了或换了，可以用它代替验证码登录，每个只能用一次。请保存在安全的地方。</div>
      <ul class="codes"><li v-for="c in codes" :key="c">{{ c }}</li></ul>
      <div class="actions"><CopyButton :text="codes.join('\n')" label="复制全部恢复码" /><button type="button" class="btn" @click="codes = []">我已保存</button></div>
    </template>

    <form v-else-if="setup && qr" @submit.prevent="confirm">
      <p>1. 用手机上的验证器扫描二维码，例如 Google Authenticator、Microsoft Authenticator 或 1Password。</p>
      <svg class="qr" :viewBox="`0 0 ${qr.size} ${qr.size}`" shape-rendering="crispEdges" role="img" aria-label="两步验证二维码"><rect width="100%" height="100%" fill="#fff" /><path :d="qr.path" fill="#000" /></svg>
      <details><summary>不能扫码？手动输入密钥</summary><div class="link-row secret"><input :value="setup.secret" readonly aria-label="密钥" spellcheck="false"><CopyButton :text="setup.secret" /></div></details>
      <div class="field top-space"><label for="tc">2. 输入验证器显示的 6 位数字</label><input id="tc" v-model.trim="typed" inputmode="numeric" autocomplete="one-time-code" maxlength="7" required></div>
      <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
      <div class="actions"><button class="btn" :disabled="busy">确认</button><button type="button" class="btn ghost" :disabled="busy" @click="setup = null; problem = ''">取消</button></div>
    </form>

    <form v-else-if="wish" @submit.prevent="go">
      <h3 v-if="on">{{ WISHES[wish] }}</h3>
      <input class="hidden" :value="app.me!.username" autocomplete="username" readonly tabindex="-1" aria-hidden="true">
      <div class="field top-space"><label for="tp">当前密码</label><input id="tp" v-model="f.current_password" type="password" autocomplete="current-password" required></div>
      <div v-if="on" class="field"><label for="tn">验证码或恢复码</label><input id="tn" v-model.trim="f.code" autocomplete="one-time-code" required></div>
      <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
      <div class="actions"><button class="btn" :class="{ red: wish === 'off' }" :disabled="busy">{{ wish === "off" ? "停用" : "继续" }}</button><button type="button" class="btn ghost" :disabled="busy" @click="want(null)">取消</button></div>
    </form>

    <template v-else-if="on">
      <p class="hint">登录时除了密码，还需要手机验证器上的 6 位数字。还剩 {{ app.me!.recovery_codes }} 个恢复码。</p>
      <div v-if="app.me!.recovery_codes < 3" class="note">恢复码快用完了，请重新生成。</div>
      <div class="actions"><button type="button" class="btn ghost" @click="want('recovery-codes')">重新生成恢复码</button><button type="button" class="btn ghost" @click="want('begin')">重新绑定</button><button type="button" class="btn red" @click="want('off')">停用</button></div>
    </template>
    <template v-else>
      <p class="hint">启用后，登录时除了密码，还需要手机验证器上的 6 位数字。别人知道密码也进不来。</p>
      <button type="button" class="btn" @click="want('begin')">启用两步验证</button>
    </template>
  </div>
</template>
