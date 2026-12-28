<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import CopyButton from "../CopyButton.vue";
import History from "../History.vue";
import { ApiError, FORMATS, STATUS, type Subscriptions, api, bytes, messageOf, remaining, session, time } from "../shared";
import Tutorials from "./Tutorials.vue";
import type { Tutorial } from "./markdown";

interface Me {
  csrf: string; panel_name: string; timezone: string; password_min: number; username: string; display_name: string; status: string;
  used_bytes: number; quota_bytes: number | null; expires_at: string | null; next_reset_at: string | null; last_login_at: string | null;
  port_count: number; line_count: number; note: string | null; subscriptions: Subscriptions;
  nodes: { id: number; kind: string; name: string; address: string; port: number; uuid: string; link: string }[]; tutorials: Tutorial[];
}
const BLOCKED: Record<string, string> = {
  disabled: "账户已被管理员停用，节点凭证暂不开放。",
  expired: "账户已经到期，请联系管理员续期。",
  quota_exhausted: "本周期流量额度已经用完，请联系管理员重置或增加额度。",
};

const me = ref<Me | null>(null);
const loading = ref(true);
const busy = ref(false);
const problem = ref("");
const login = reactive({ username: "", password: "" });
const profile = reactive({ display_name: "", current_password: "", new_password: "", confirm_password: "" });
const saved = reactive({ ok: true, text: "" });

const percent = computed(() => {
  const m = me.value;
  return m && m.quota_bytes ? Math.min(100, (m.used_bytes / m.quota_bytes) * 100) : 0;
});

async function load() {
  try {
    const m = await api<Me>("GET", "/portal/me");
    session.csrf = m.csrf;
    session.timezone = m.timezone;
    profile.display_name = m.display_name;
    me.value = m;
    problem.value = "";
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) me.value = null;
    else problem.value = messageOf(e);
  } finally {
    loading.value = false;
  }
}
async function signIn() {
  busy.value = true;
  problem.value = "";
  try {
    await api("POST", "/auth/login", login);
    login.password = "";
    await load();
  } catch (e) {
    problem.value = messageOf(e);
  } finally {
    busy.value = false;
  }
}
const history = (q: string) => api("GET", "/portal/history?" + q);
async function signOut() {
  await api("POST", "/auth/logout").catch(() => {});
  me.value = null;
  saved.text = "";
}
async function saveProfile() {
  busy.value = true;
  try {
    await api("PUT", "/portal/profile", profile);
    Object.assign(profile, { current_password: "", new_password: "", confirm_password: "" });
    await load();
    Object.assign(saved, { ok: true, text: "账户设置已保存" });
  } catch (e) {
    if (e instanceof ApiError && e.code === "signed_out") me.value = null;
    Object.assign(saved, { ok: false, text: messageOf(e) });
  } finally {
    busy.value = false;
  }
}
onMounted(load);
</script>

<template>
  <div v-if="loading" class="login-page"><p class="loading">正在打开…</p></div>

  <div v-else-if="!me" class="login-page">
    <form class="box" @submit.prevent="signIn">
      <div class="brand">IXR CLOUD</div>
      <h1>线路服务中心</h1>
      <p>登录后查看流量、有效期和可用节点</p>
      <div v-if="problem" class="error" role="alert">{{ problem }}</div>
      <div class="field"><label for="u">用户名</label><input id="u" v-model="login.username" autocomplete="username" required autofocus></div>
      <div class="field"><label for="p">密码</label><input id="p" v-model="login.password" type="password" autocomplete="current-password" required></div>
      <button class="submit" :disabled="busy">{{ busy ? "正在登录…" : "登录" }}</button>
      <div class="foot"><span>账号由管理员开通</span><a href="/admin">管理后台</a></div>
    </form>
  </div>

  <main v-else class="wrap">
    <section class="hero">
      <div class="top">
        <div><div class="brand">{{ me.panel_name }}</div><h1>{{ me.display_name }}</h1><p>@{{ me.username }}</p></div>
        <button class="logout" type="button" @click="signOut">退出登录</button>
      </div>
      <span class="status" :class="me.status">{{ STATUS[me.status] }}</span>
    </section>

    <div v-if="problem" class="card notice blocked spaced" role="alert">{{ problem }}</div>
    <section class="grid">
      <div class="card metric"><span>已用流量</span><b>{{ bytes(me.used_bytes) }}</b></div>
      <div class="card metric"><span>流量额度</span><b>{{ bytes(me.quota_bytes) }}</b></div>
      <div class="card metric"><span>剩余流量</span><b>{{ remaining(me.used_bytes, me.quota_bytes) }}</b></div>
      <div v-if="me.quota_bytes" class="card wide">
        <div class="section-head"><h3>额度使用进度</h3><b>{{ percent.toFixed(1) }}%</b></div>
        <div class="progress"><i :style="{ width: percent + '%' }"></i></div>
        <p v-if="me.next_reset_at" class="hint">下次自动清零：{{ time(me.next_reset_at) }}</p>
      </div>
      <div class="card metric small"><span>到期时间</span><b>{{ time(me.expires_at, "长期有效") }}</b></div>
      <div class="card metric small"><span>线路授权</span><b>IXR {{ me.port_count }} · IX {{ me.line_count }}</b></div>
      <div class="card metric small"><span>最后登录</span><b>{{ time(me.last_login_at) }}</b></div>
    </section>

    <section class="card spaced">
      <div class="section-head"><h2>用量记录</h2><span class="hint">只有你自己能看到</span></div>
      <History class="spaced" :get="history" ranking="各线路用量" start="7d" />
    </section>

    <section v-if="me.status !== 'active'" class="card notice blocked spaced" role="alert">
      <h3>{{ STATUS[me.status] }}</h3><p>{{ BLOCKED[me.status] }}</p>
    </section>

    <section class="card account-card">
      <div class="section-head"><h2>账户设置</h2><span class="hint">修改任何内容都需要输入当前密码</span></div>
      <div v-if="saved.text" class="profile-message" :class="saved.ok ? 'success' : 'error'" role="status">{{ saved.text }}</div>
      <form class="account-form" @submit.prevent="saveProfile">
        <div class="field"><label for="dn">显示名称</label><input id="dn" v-model="profile.display_name" maxlength="64" required></div>
        <div class="field"><label for="un">用户名</label><input id="un" :value="me.username" readonly></div>
        <div class="field full"><label for="cp">当前密码</label><input id="cp" v-model="profile.current_password" type="password" autocomplete="current-password" required></div>
        <div class="field"><label for="np">新密码</label><input id="np" v-model="profile.new_password" type="password" autocomplete="new-password" :placeholder="`留空则不修改，至少 ${me.password_min} 位`"></div>
        <div class="field"><label for="rp">确认新密码</label><input id="rp" v-model="profile.confirm_password" type="password" autocomplete="new-password"></div>
        <div class="full"><button class="btn save" :disabled="busy">保存账户设置</button></div>
      </form>
    </section>

    <template v-if="me.status === 'active'">
      <section class="card">
        <div class="section-head"><h2>订阅链接</h2><span class="hint">链接等同于账号凭证，请勿转发</span></div>
        <div v-if="me.subscriptions.v2ray" class="links">
          <div v-for="[f, name] in FORMATS" :key="f" class="link-row"><b>{{ name }}</b><input :value="me.subscriptions[f]" readonly :aria-label="name + ' 订阅链接'"><CopyButton :text="me.subscriptions[f]!" /></div>
          <p class="hint">v2rayN、v2rayNG、小火箭用 VMess；Clash、Mihomo、Stash 用 Clash；sing-box 需要 1.12 或更新的版本。</p>
        </div>
        <p v-else class="hint">管理员还没有填写面板公网地址，订阅链接暂时不可用。</p>
      </section>

      <Tutorials v-if="me.tutorials.length" :items="me.tutorials" />

      <section class="card spaced">
        <div class="section-head"><h2>可用节点</h2><span class="hint">{{ me.nodes.length }} 个</span></div>
        <p v-if="me.note" class="empty">{{ me.note }}</p>
        <p v-else-if="!me.nodes.length" class="empty">暂时没有分配节点，请联系管理员。</p>
        <div class="nodes">
          <article v-for="n in me.nodes" :key="n.id" class="node">
            <h3>{{ n.name }}</h3>
            <div class="node-meta"><span>{{ n.address }}:{{ n.port }}</span><span>VMess / TCP</span><span>{{ n.kind === "line" ? "IX 共享线路" : "IXR 共享端口" }}</span></div>
            <textarea :value="n.link" readonly :aria-label="n.name + ' 的节点链接'"></textarea>
            <div class="node-foot"><span class="hint uuid">{{ n.uuid }}</span><CopyButton :text="n.link" label="复制节点" /></div>
          </article>
        </div>
      </section>
    </template>
  </main>
</template>
