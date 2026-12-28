<script setup lang="ts">
import { computed } from "vue";
import { bytes } from "../shared";
import PortForm from "./PortForm.vue";
import SettingField from "./SettingField.vue";
import { app, change, sure, useAction } from "./state";

const props = defineProps<{ argument: string }>();
const ports = computed(() => app.data!.ports);
const p = computed(() => ports.value.find((x) => String(x.id) === props.argument) ?? ports.value[0]);
const { busy, run } = useAction();
const remove = () => run(async () => {
  await sure("删除端口", `确定删除端口 ${p.value.port}（${p.value.alias}）？`, "删除端口");
  await change("DELETE", `/ports/${p.value.id}`);
});
</script>

<template>
  <section class="section">
    <div class="section-head"><h2>IXR 端口路由</h2><a class="btn ghost" href="#/add-port">新增端口</a></div>
    <div v-if="!p" class="card empty">还没有 IXR 端口。<a href="#/add-port">新增第一个</a></div>
    <template v-else>
      <div class="tabs"><a v-for="x in ports" :key="x.id" class="tab" :class="{ active: x.id === p.id }" :href="'#/ports/' + x.id">端口 {{ x.port }} <small>{{ x.alias }}</small></a></div>
      <div class="split">
        <div>
          <div class="card">
            <div class="section-head"><h3>IXR 端口 {{ p.port }}</h3><button type="button" class="btn red" :disabled="busy" @click="remove">删除端口</button></div>
            <PortForm :key="JSON.stringify(p)" :port="p" />
          </div>
          <div class="card"><h3>路由规则</h3><p class="hint">按域名和 IP 分流的规则正在做，下一步提供。现在除了全局规则，这个端口的流量都走默认出口。</p></div>
        </div>
        <aside>
          <div class="card">
            <h3>用量和授权</h3>
            <div class="node-row"><span>授权用户</span><b>{{ p.grants }} 个</b></div>
            <div class="node-row"><span>累计流量</span><b>{{ bytes(p.traffic) }}</b></div>
            <p class="hint">每个用户有自己的导入链接，在<a href="#/users">用户与配额</a>里展开用户查看。</p>
          </div>
          <div class="card"><h3>VMess 导出</h3><SettingField name="entry.ixr_address" title="默认连接地址" button="保存连接地址" /></div>
        </aside>
      </div>
    </template>
  </section>
</template>
