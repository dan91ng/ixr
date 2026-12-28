<script setup lang="ts">
import { onMounted, ref } from "vue";
import { time } from "../shared";
import PageHead from "./PageHead.vue";
import { call, change, sure, useAction } from "./state";

interface Revision { id: number; created_at: string; actor: string; summary: string; state: string }
const STATE: Record<string, string> = { pending: "等待应用", applied: "曾经使用", rolled_back: "已回滚" };
const data = ref<{ current: number | null; revisions: Revision[] } | null>(null);
const { busy, problem, run } = useAction();

const load = () => run(async () => { data.value = await call("GET", "/revisions"); }, true);
const restore = (r: Revision) => run(async () => {
  await sure("恢复版本", `恢复到版本 ${r.id}？之后的配置修改会被撤销，用户不受影响。`, "恢复");
  await change("POST", `/revisions/${r.id}/restore`);
}).then((ok) => { if (ok) load(); });
onMounted(load);
</script>

<template>
  <section class="section">
    <PageHead title="配置历史" hint="节点、线路、端口和入口设置的每次修改都会留下一个版本，可以恢复；用户和授权不在版本里" />
    <div class="card flush"><div class="table-wrap">
      <table class="usage-table">
        <thead><tr><th>版本</th><th>时间</th><th>内容</th><th>操作人</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="r in data?.revisions ?? []" :key="r.id">
            <td>{{ r.id }}</td><td>{{ time(r.created_at) }}</td><td>{{ r.summary }}</td><td>{{ r.actor }}</td><td>{{ r.id === data!.current ? "正在使用" : STATE[r.state] }}</td>
            <td><button v-if="r.id !== data!.current && r.state !== 'pending'" type="button" class="btn ghost compact" :disabled="busy" @click="restore(r)">恢复到此版本</button></td>
          </tr>
          <tr v-if="!data?.revisions.length"><td colspan="6" class="empty">{{ problem || (data ? "还没有版本。" : "正在加载…") }}</td></tr>
        </tbody>
      </table>
    </div></div>
  </section>
</template>
