<script setup lang="ts">
import { computed } from "vue";
import { bytes } from "../shared";
import PageHead from "./PageHead.vue";
import PortForm from "./PortForm.vue";
import Rules from "./Rules.vue";
import SettingField from "./SettingField.vue";
import { app, change, sure, useAction } from "./state";

const props = defineProps<{ argument: string }>();
const ports = computed(() => app.data!.ports);
const global = computed(() => props.argument === "global");
const count = (id: number | null) => app.data!.rules.filter((r) => r.port_id === id).length;
const p = computed(() => ports.value.find((x) => String(x.id) === props.argument) ?? ports.value[0]);
// The form starts afresh when the port's settings change, not with every bit of traffic.
const formKey = computed(() => JSON.stringify({ ...p.value, grants: 0, traffic: 0 }));
const { busy, run } = useAction();
const remove = () => run(async () => {
  await sure("删除端口", `确定删除端口 ${p.value.port}（${p.value.alias}）？`, "删除端口");
  await change("DELETE", `/ports/${p.value.id}`);
});
</script>

<template>
  <section class="section">
    <PageHead title="端口与分流" hint="用户从这些 IXR 端口接入，按规则决定走哪个出口"><a class="btn" href="#/add-port">新增端口</a></PageHead>
    <div class="tabs">
      <a v-for="x in ports" :key="x.id" class="tab" :class="{ active: !global && x.id === p.id }" :href="'#/ports/' + x.id">端口 {{ x.port }} <small>{{ x.alias }} · {{ count(x.id) }} 条规则</small></a>
      <a class="tab" :class="{ active: global }" href="#/ports/global">全局规则 <small>{{ count(null) }} 条</small></a>
    </div>
    <template v-if="global">
      <div class="card"><h3>全局规则</h3><p class="hint">对所有 IXR 端口生效，先于各端口自己的规则。IX 共享入口不受影响。</p></div>
      <Rules key="global" :port-id="null" />
    </template>
    <div v-else-if="!p" class="card empty">还没有 IXR 端口。<a href="#/add-port">新增第一个</a></div>
    <template v-else>
      <div class="split">
        <div>
          <Rules :key="p.id" :port-id="p.id" />
        </div>
        <aside>
          <div class="card">
            <div class="section-head"><h3>端口设置</h3><button type="button" class="btn red compact" :disabled="busy" @click="remove">删除端口</button></div>
            <PortForm :key="formKey" :port="p" />
          </div>
          <div class="card">
            <h3>用量和授权</h3>
            <div class="node-row"><span>授权用户</span><b>{{ p.grants }} 个</b></div>
            <div class="node-row"><span>累计流量</span><b>{{ bytes(p.traffic) }}</b></div>
            <p class="hint">每个用户有自己的导入链接，在<a href="#/users">用户管理</a>里展开用户查看。</p>
          </div>
          <div class="card"><h3>VMess 导出</h3><SettingField name="entry.ixr_address" title="默认连接地址" button="保存连接地址" /></div>
        </aside>
      </div>
    </template>
  </section>
</template>
