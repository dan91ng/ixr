<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { bytes, sleep, time } from "../shared";
import PageHead from "./PageHead.vue";
import SettingField from "./SettingField.vue";
import { app, call, refresh, say, sure, useAction } from "./state";

interface Backup { id: number; filename: string; size: number; automatic: boolean; sha256: string; created_at: string }
const data = ref<{ ready: boolean; problem: string | null; password_set_at: string | null; password_min: number; backups: Backup[] } | null>(null);
const f = reactive({ current_password: "", new_password: "", confirm_password: "" });
const changing = ref(false);
const list = useAction();
const form = useAction();

const load = async () => { data.value = await call("GET", "/backups"); await refresh(); };
const save = () => form.run(async () => {
  await call("POST", "/backups/password", f);
  Object.assign(f, { current_password: "", new_password: "", confirm_password: "" });
  changing.value = false;
  say("备份密码已保存");
  await load();
  for (let i = 0; i < 20 && !data.value!.backups.length && !data.value!.problem; i++) { await sleep(500); await load(); } // the first one follows at once
}, true);
const now = () => list.run(async () => { await call("POST", "/backups"); say("备份已生成"); await load(); });
const remove = (b: Backup) => list.run(async () => {
  await sure("删除备份", `删除 ${time(b.created_at)} 的备份？删除后无法找回。`, "删除");
  await call("DELETE", `/backups/${b.id}`);
  await load();
});
onMounted(() => list.run(load));
</script>

<template>
  <section class="section">
    <PageHead title="数据备份"><button type="button" class="btn" :disabled="list.busy.value || !data?.ready" @click="now">{{ list.busy.value ? "请稍等…" : "立即备份" }}</button></PageHead>
    <div v-if="data?.problem" class="card flash err" role="alert">{{ data.problem }}</div>
    <div class="split">
      <div>
        <div class="card flush"><div class="table-wrap">
          <table class="usage-table short">
            <thead><tr><th>时间</th><th>方式</th><th>大小</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="b in data?.backups ?? []" :key="b.id">
                <td>{{ time(b.created_at) }}<div class="hint">{{ b.filename }}</div></td><td>{{ b.automatic ? "自动" : "手动" }}</td><td class="quota-value">{{ bytes(b.size) }}</td>
                <td><div class="actions"><a class="btn ghost compact" :href="`/api/admin/backups/${b.id}/file`" download>下载</a><button type="button" class="btn red compact" :disabled="list.busy.value" @click="remove(b)">删除</button></div></td>
              </tr>
              <tr v-if="!data?.backups.length"><td colspan="4" class="empty">{{ data ? (data.ready ? "还没有备份。" : "设置备份密码后，会马上生成第一份备份，以后每天自动备份。") : list.problem.value || "正在加载…" }}</td></tr>
            </tbody>
          </table>
        </div></div>
        <div class="card">
          <h3>怎样恢复</h3>
          <p>在服务器上用 root 执行下面的命令，按提示输入备份密码。恢复前会先验证备份，并保存现在的数据库；失败会自动退回。</p>
          <div class="link-row secret"><input value="/opt/ixr/restore.sh /var/lib/ixr/backups/备份文件名" readonly aria-label="恢复命令"></div>
          <p class="hint">换了服务器时：先在新服务器上安装 IXR，把下载的备份文件传上去，再执行同样的命令。两步验证需要重新设置。</p>
        </div>
      </div>
      <div>
        <div v-if="data" class="card">
          <h3>备份密码</h3>
          <template v-if="data.ready && !changing">
            <p class="hint">设置于 {{ time(data.password_set_at) }}。更早的备份要用当时的密码打开。</p>
            <button type="button" class="btn ghost" @click="changing = true">更换备份密码</button>
          </template>
          <form v-else @submit.prevent="save">
            <div class="note">忘记备份密码就无法恢复，没有别的办法。请把它保存在服务器以外的地方。</div>
            <input class="hidden" :value="app.me!.username" autocomplete="username" readonly tabindex="-1" aria-hidden="true">
            <div class="field"><label for="b1">登录密码</label><input id="b1" v-model="f.current_password" type="password" autocomplete="current-password" required></div>
            <div class="field"><label for="b2">备份密码（至少 {{ data.password_min }} 位）</label><input id="b2" v-model="f.new_password" type="password" autocomplete="new-password" required :minlength="data.password_min"></div>
            <div class="field"><label for="b3">再输入一次备份密码</label><input id="b3" v-model="f.confirm_password" type="password" autocomplete="new-password" required></div>
            <div v-if="form.problem.value" class="problem" role="alert">{{ form.problem.value }}</div>
            <div class="actions"><button class="btn" :disabled="form.busy.value">{{ form.busy.value ? "正在保存…" : "保存备份密码" }}</button><button v-if="changing" type="button" class="btn ghost" @click="changing = false">取消</button></div>
          </form>
        </div>
        <div class="card">
          <h3>自动备份</h3>
          <SettingField name="backup.hour" title="每天几点备份" button="保存" />
          <SettingField name="backup.keep" title="保留最近几份自动备份" button="保存" />
        </div>
        <div class="card"><p class="hint">备份只存在这台服务器上。服务器坏了，备份也会一起丢失，请定期下载一份到自己的电脑。</p></div>
      </div>
    </div>
  </section>
</template>
