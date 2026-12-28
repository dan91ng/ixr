<script setup lang="ts">
import { onMounted, ref } from "vue";
import CopyButton from "../CopyButton.vue";
import { STATUS, bytes, time } from "../shared";
import UserForm, { type UserDetail } from "./UserForm.vue";
import { call, change, sure, useAction } from "./state";

const props = defineProps<{ id: number }>();
const emit = defineEmits<{ changed: [] }>();
const user = ref<UserDetail | null>(null);
const version = ref(0); // a new form after every change, so that it shows what was really saved
const { busy, problem, run } = useAction();

const load = () => run(async () => {
  user.value = await call<UserDetail>("GET", `/users/${props.id}`);
  version.value++;
}, true);
const act = (work: () => Promise<unknown>) => run(work).then((ok) => { if (ok) { emit("changed"); load(); } });

const clear = () => act(async () => {
  await sure("清零流量", "确定清零该用户本周期的流量？累计总量会保留。", "清零流量");
  await change("POST", `/users/${props.id}/clear-usage`);
});
const token = () => act(async () => {
  await sure("重置订阅链接", "旧的订阅链接会立即失效，用户要重新导入。", "重置订阅链接");
  await change("POST", `/users/${props.id}/token`);
});
const changing = ref<number | null>(null); // the grant that gets a new UUID
const wanted = ref("");
function startUuid(id: number) { changing.value = changing.value === id ? null : id; wanted.value = ""; }
const uuid = () => act(async () => {
  await change("POST", `/grants/${changing.value}/uuid`, { uuid: wanted.value.trim() || null });
  changing.value = null;
});
const remove = () => run(async () => {
  await sure("删除用户", `确定删除用户“${user.value!.username}”？其端口和线路授权会一起解除。`, "删除用户");
  await change("DELETE", `/users/${props.id}`);
}).then((ok) => { if (ok) emit("changed"); });
onMounted(load);
</script>

<template>
  <div class="user-detail-panel">
    <p v-if="!user" class="empty">{{ problem || "正在加载…" }}</p>
    <template v-else>
      <div class="detail-head">
        <div><h3>编辑 {{ user.display_name }}</h3><div class="hint">创建于 {{ time(user.created_at) }}；最后登录 {{ time(user.last_login_at, "从未登录") }}；累计用量 {{ bytes(user.total_bytes) }}<template v-if="user.next_reset_at">；下次清零 {{ time(user.next_reset_at) }}</template></div></div>
        <span class="status" :class="user.status">{{ STATUS[user.status] }}</span>
      </div>
      <UserForm :key="version" :user="user" @saved="emit('changed'); load()" />
      <div class="divider"></div>
      <div v-if="user.note" class="note">{{ user.note }}（<a href="#/settings">去设置</a>）</div>
      <div v-if="user.subscriptions.v2ray" class="links">
        <div class="link-row"><b>VMess</b><input :value="user.subscriptions.v2ray" readonly aria-label="VMess 订阅链接"><CopyButton :text="user.subscriptions.v2ray" /></div>
        <div class="link-row"><b>Surge</b><input :value="user.subscriptions.surge" readonly aria-label="Surge 订阅链接"><CopyButton :text="user.subscriptions.surge!" /></div>
      </div>
      <details v-if="user.grants.length">
        <summary>单个节点链接（{{ user.grants.length }}）</summary>
        <div class="links">
          <template v-for="g in user.grants" :key="g.id"><div class="link-row grant"><b>{{ g.kind === "port" ? "IXR" : "IX" }} · {{ g.target }}</b><input :value="g.link ?? '暂时不可用'" readonly :aria-label="g.target + ' 的节点链接'"><CopyButton v-if="g.link" :text="g.link" /><button type="button" class="btn ghost" :disabled="busy" :aria-expanded="changing === g.id" @click="startUuid(g.id)">更换 UUID</button></div>
            <form v-if="changing === g.id" class="note" @submit.prevent="uuid">
              更换后，旧的节点链接会失效，用户更新订阅后恢复。
              <div class="line-form"><input v-model="wanted" maxlength="64" autocomplete="off" spellcheck="false" placeholder="留空则随机生成；也可以填入指定的 UUID" :aria-label="g.target + ' 的新 UUID'"><button class="btn" :disabled="busy">更换</button><button type="button" class="btn ghost" @click="changing = null">取消</button></div>
            </form>
          </template>
        </div>
      </details>
      <div class="actions top-space">
        <button type="button" class="btn ghost" :disabled="busy" @click="clear">清零流量</button>
        <button type="button" class="btn ghost" :disabled="busy" @click="token">重置订阅链接</button>
        <button type="button" class="btn red" :disabled="busy" @click="remove">删除用户</button>
      </div>
    </template>
  </div>
</template>
