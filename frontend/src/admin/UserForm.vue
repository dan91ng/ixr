<script setup lang="ts">
import { computed, reactive } from "vue";
import { GB, type Subscriptions } from "../shared";
import { app, change, openLines, useAction } from "./state";

export interface UserDetail {
  id: number; username: string; display_name: string; enabled: boolean; status: string; quota_bytes: number | null; expires_local: string | null;
  reset_mode: string; reset_value: number | null; next_reset_at: string | null; port_ids: number[]; line_ids: number[]; note: string | null;
  has_password: boolean; system: boolean; created_at: string; last_login_at: string | null; total_bytes: number; subscriptions: Subscriptions;
  grants: { id: number; kind: string; target: string; total_bytes: number; name?: string; link?: string }[];
}
const props = defineProps<{ user: UserDetail | null }>();
const emit = defineEmits<{ saved: [] }>();
const { busy, problem, run } = useAction();

const MODES = [["none", "不自动清零"], ["monthly_day", "每月固定日期"], ["monthly_created", "每月，按创建日期"], ["weekly", "每周"], ["every_n_days", "每隔几天"]];
const DAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const u = props.user;
const prefix = u ? `u${u.id}` : "new";
const inGb = u?.quota_bytes ? Number((u.quota_bytes / GB).toFixed(2)) : "";
const start = () => ({
  username: u?.username ?? "", display_name: u?.display_name ?? "", password: "", quota: inGb as number | "", expires: u?.expires_local ?? "",
  enabled: u?.enabled ?? true, reset_mode: u?.reset_mode ?? "none", reset_value: (u?.reset_value ?? 1) as number | "",
  port_ids: [...(u?.port_ids ?? [])], line_ids: [...(u?.line_ids ?? [])],
});
const f = reactive(start());
const lines = computed(openLines);
const others = (count: number, own: boolean) => count - (own ? 1 : 0);

const save = () => run(async () => {
  const body: Record<string, unknown> = {
    username: f.username, display_name: f.display_name, password: f.password, enabled: f.enabled, expires_at: f.expires || null,
    reset_mode: f.reset_mode, reset_value: ["none", "monthly_created"].includes(f.reset_mode) ? null : f.reset_value || 0,
    port_ids: f.port_ids, line_ids: f.line_ids,
  };
  if (f.quota !== inGb) body.quota_bytes = f.quota === "" ? null : Math.round(f.quota * GB); // untouched: keep the exact value
  await change(u ? "PUT" : "POST", u ? `/users/${u.id}` : "/users", body);
  if (!u) Object.assign(f, start());
  emit("saved");
}, true);
</script>

<template>
  <form @submit.prevent="save">
    <div class="grid four">
      <div class="field"><label :for="prefix + 'a'">用户名</label><input :id="prefix + 'a'" v-model="f.username" required minlength="3" maxlength="64" autocomplete="off"></div>
      <div class="field"><label :for="prefix + 'b'">显示名称</label><input :id="prefix + 'b'" v-model="f.display_name" maxlength="64" placeholder="可留空"></div>
      <div class="field"><label :for="prefix + 'c'">{{ u ? "新密码" : "初始密码" }}</label><input :id="prefix + 'c'" v-model="f.password" type="password" :required="!u" :minlength="app.me!.password_min" autocomplete="new-password" :placeholder="!u ? '' : u.has_password ? '留空则不修改' : '还没有密码，不能登录'"></div>
      <div class="field"><label :for="prefix + 'd'">流量额度（GB）</label><input :id="prefix + 'd'" v-model.number="f.quota" type="number" min="0.01" step="0.01" placeholder="留空表示不限额"></div>
      <div class="field"><label :for="prefix + 'e'">到期时间</label><input :id="prefix + 'e'" v-model="f.expires" type="datetime-local"></div>
      <div class="field"><label :for="prefix + 'f'">自动清零流量</label><select :id="prefix + 'f'" v-model="f.reset_mode"><option v-for="[v, t] in MODES" :key="v" :value="v">{{ t }}</option></select></div>
      <div v-if="f.reset_mode === 'monthly_day'" class="field"><label :for="prefix + 'g'">几号</label><input :id="prefix + 'g'" v-model.number="f.reset_value" type="number" min="1" max="31" required></div>
      <div v-if="f.reset_mode === 'weekly'" class="field"><label :for="prefix + 'g'">周几</label><select :id="prefix + 'g'" v-model.number="f.reset_value"><option v-for="(t, i) in DAYS" :key="t" :value="i + 1">{{ t }}</option></select></div>
      <div v-if="f.reset_mode === 'every_n_days'" class="field"><label :for="prefix + 'g'">间隔天数</label><input :id="prefix + 'g'" v-model.number="f.reset_value" type="number" min="1" required></div>
      <div class="field"><label>账户状态</label><label class="check"><input v-model="f.enabled" type="checkbox"> 启用用户</label></div>
    </div>
    <div class="ports-title">{{ u ? "" : "分配 " }}IXR 共享端口</div>
    <p v-if="!app.data!.ports.length" class="hint">还没有 IXR 端口。<a href="#/add-port">去新增</a></p>
    <div class="ports">
      <label v-for="p in app.data!.ports" :key="p.id" class="port" :class="{ owned: f.port_ids.includes(p.id) }">
        <input v-model="f.port_ids" type="checkbox" :value="p.id">
        <span><b>{{ p.alias }}</b><small>端口 {{ p.port }}{{ u?.port_ids.includes(p.id) ? " · 当前用户已授权" : " · 可共享" }}{{ others(p.grants, !!u?.port_ids.includes(p.id)) > 0 ? ` · 另有 ${others(p.grants, !!u?.port_ids.includes(p.id))} 个用户` : "" }}</small></span>
      </label>
    </div>
    <div class="ports-title">{{ u ? "" : "分配 " }}IX 共享线路</div>
    <p v-if="!lines.length" class="hint">还没有开通 IX 线路。<a href="#/outlets">去开通</a></p>
    <div class="ports">
      <label v-for="n in lines" :key="n.id" class="port" :class="{ owned: f.line_ids.includes(n.line_id!) }">
        <input v-model="f.line_ids" type="checkbox" :value="n.line_id">
        <span><b>{{ n.line_name ?? n.name }}</b><small>{{ n.line_name ? `节点 ${n.name}` : "共享入口" }}{{ u?.line_ids.includes(n.line_id!) ? " · 当前用户" : " · 可共享" }}{{ others(n.grants, !!u?.line_ids.includes(n.line_id!)) > 0 ? ` · 另有 ${others(n.grants, !!u?.line_ids.includes(n.line_id!))} 个用户` : "" }}</small></span>
      </label>
    </div>
    <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
    <button class="btn" :class="{ green: !u }" :disabled="busy">{{ busy ? "正在保存…" : u ? "保存用户设置" : "创建用户" }}</button>
  </form>
</template>
