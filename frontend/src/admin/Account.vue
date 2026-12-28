<script setup lang="ts">
import { reactive } from "vue";
import PageHead from "./PageHead.vue";
import TwoStep from "./TwoStep.vue";
import { app, call, say, useAction } from "./state";

const f = reactive({ current_password: "", new_password: "", confirm_password: "" });
const { busy, problem, run } = useAction();
const save = () => run(async () => {
  await call("POST", "/password", f);
  Object.assign(f, { current_password: "", new_password: "", confirm_password: "" });
  say("密码已修改，其他地方的登录已退出");
}, true);
</script>

<template>
  <section class="section">
    <PageHead title="账号安全" />
    <div class="pool-grid">
    <form class="card" @submit.prevent="save">
      <h2>修改密码</h2>
      <input class="hidden" :value="app.me!.username" autocomplete="username" readonly tabindex="-1" aria-hidden="true">
      <div class="field"><label for="c">当前密码</label><input id="c" v-model="f.current_password" type="password" autocomplete="current-password" required></div>
      <div class="field"><label for="n">新密码</label><input id="n" v-model="f.new_password" type="password" autocomplete="new-password" required :minlength="app.me!.password_min"></div>
      <div class="field"><label for="r">确认新密码</label><input id="r" v-model="f.confirm_password" type="password" autocomplete="new-password" required></div>
      <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
      <button class="btn" :disabled="busy">保存新密码</button>
    </form>
    <TwoStep />
    </div>
  </section>
</template>
