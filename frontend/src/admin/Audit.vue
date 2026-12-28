<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { time } from "../shared";
import PageHead from "./PageHead.vue";
import { call, useAction } from "./state";

interface Entry { id: number; at: string; actor: string; ip: string | null; action: string; target: string; success: boolean; lines: string[] }
const data = ref<{ total: number; page_size: number; days: number; entries: Entry[]; actions: { value: string; text: string }[] } | null>(null);
const EMPTY = { since: "", until: "", who: "", what: "", action: "", result: "" };
const typed = reactive({ ...EMPTY });
const used = ref({ ...EMPTY }); // what the list shows, while the form may already say something else
const page = ref(1);
const { busy, problem, run } = useAction();
const pages = computed(() => Math.max(1, Math.ceil((data.value?.total ?? 0) / (data.value?.page_size ?? 50))));
const query = computed(() => new URLSearchParams(Object.entries(used.value).filter(([, v]) => v)).toString());

const load = () => run(async () => {
  const get = () => call("GET", `/audit?page=${page.value}&${query.value}`);
  data.value = await get();
  if (page.value > pages.value) { page.value = pages.value; data.value = await get(); }
}, true);
function go(n: number) { page.value = n; load(); }
function find() { used.value = { ...typed }; go(1); }
function reset() { Object.assign(typed, EMPTY); find(); }
onMounted(load);
</script>

<template>
  <section class="section">
    <PageHead title="操作日志" :hint="`保留 ${data?.days ?? 365} 天，不能修改或删除`" />
    <form class="card" @submit.prevent="find">
      <div class="grid four">
        <div class="field"><label for="a1">从哪天开始</label><input id="a1" v-model="typed.since" type="date"></div>
        <div class="field"><label for="a2">到哪天为止</label><input id="a2" v-model="typed.until" type="date"></div>
        <div class="field"><label for="a3">操作人或来源 IP</label><input id="a3" v-model="typed.who"></div>
        <div class="field"><label for="a4">对象名称</label><input id="a4" v-model="typed.what" placeholder="例如用户名、节点名"></div>
        <div class="field"><label for="a5">动作</label><select id="a5" v-model="typed.action"><option value="">全部</option><option v-for="a in data?.actions ?? []" :key="a.value" :value="a.value">{{ a.text }}</option></select></div>
        <div class="field"><label for="a6">结果</label><select id="a6" v-model="typed.result"><option value="">全部</option><option value="ok">成功</option><option value="failed">失败</option></select></div>
      </div>
      <div class="actions"><button class="btn" :disabled="busy">筛选</button><button type="button" class="btn ghost" :disabled="busy" @click="reset">清空条件</button><a class="btn ghost" :href="'/api/admin/audit.csv?' + query" download>导出 CSV</a></div>
    </form>
    <div v-if="problem" class="card flash err" role="alert">{{ problem }}</div>
    <div class="card flush"><div class="table-wrap">
      <table class="usage-table">
        <thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="e in data?.entries ?? []" :key="e.id">
            <td class="quota-value">{{ time(e.at) }}</td>
            <td><div class="user-identity"><b>{{ e.actor }}</b><span v-if="e.ip">{{ e.ip }}</span></div></td>
            <td class="quota-value">{{ e.action }}</td><td class="wrap">{{ e.target || "—" }}</td>
            <td><span class="status-badge" :class="e.success ? 'ok' : 'offline'">{{ e.success ? "成功" : "失败" }}</span></td>
            <td class="wrap detail"><div v-for="(l, i) in e.lines" :key="i">{{ l }}</div></td>
          </tr>
          <tr v-if="!data?.entries.length"><td colspan="6" class="empty">{{ data ? "没有符合条件的记录。" : "正在加载…" }}</td></tr>
        </tbody>
      </table>
    </div></div>
    <nav class="actions top-space" aria-label="记录分页">
      <button v-if="page > 1" type="button" class="btn ghost" :disabled="busy" @click="go(page - 1)">上一页</button>
      <span class="hint">第 {{ page }} / {{ pages }} 页，共 {{ data?.total ?? 0 }} 条</span>
      <button v-if="page < pages" type="button" class="btn ghost" :disabled="busy" @click="go(page + 1)">下一页</button>
    </nav>
  </section>
</template>
