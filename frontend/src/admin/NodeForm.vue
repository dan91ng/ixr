<script setup lang="ts">
import { reactive } from "vue";
import Modal from "./Modal.vue";
import { change, useAction } from "./state";

const props = defineProps<{ node: Record<string, any>; id: number | null; notes: string[]; line: boolean }>();
const emit = defineEmits<{ close: [] }>();
const { busy, problem, run } = useAction();

const f = reactive({
  name: "", address: "", port: 443 as number | "", id: "", security: "auto", network: "tcp", header_type: "none", host: "", path: "", tls: false, sni: "",
  fingerprint: "", cert_sha256: "", enabled: true, probe_port: null as number | "" | null, ...props.node, alpn: (props.node.alpn ?? []).join(","),
});
const withLine = reactive({ on: props.line });

async function save() {
  const body = {
    ...f, port: f.port || 0, probe_port: f.probe_port || null,
    alpn: f.alpn.split(",").map((x: string) => x.trim()).filter(Boolean),
  };
  const done = await run(async () => {
    if (props.id) return change("PUT", `/nodes/${props.id}`, body);
    if (!withLine.on) return change("POST", "/nodes", body);
    // Both changes together need only one restart.
    const { id } = await change("POST", "/nodes", body, "later");
    emit("close");
    return change("PUT", `/nodes/${id}/line`, { enabled: true });
  });
  if (done) emit("close");
}
</script>

<template>
  <Modal :title="id ? '编辑出口：' + node.name : '新增出口'" wide @close="emit('close')">
    <div v-for="n in notes" :key="n" class="note">注意：{{ n }}</div>
    <form @submit.prevent="save">
      <div class="grid four">
        <div class="field"><label for="n1">出口名称</label><input id="n1" v-model="f.name" required maxlength="64"></div>
        <div class="field"><label for="n2">落地地址</label><input id="n2" v-model="f.address" required></div>
        <div class="field"><label for="n3">端口</label><input id="n3" v-model.number="f.port" type="number" min="1" max="65535" required></div>
        <div class="field"><label for="n4">UUID</label><input id="n4" v-model="f.id" required autocomplete="off"></div>
        <div class="field"><label for="n5">加密方式</label><select id="n5" v-model="f.security"><option>auto</option><option>aes-128-gcm</option><option>chacha20-poly1305</option></select></div>
        <div class="field"><label for="n6">传输</label><select id="n6" v-model="f.network"><option>tcp</option><option>ws</option><option>grpc</option></select></div>
        <div v-if="f.network === 'tcp'" class="field"><label for="n7">伪装类型</label><select id="n7" v-model="f.header_type"><option>none</option><option>http</option></select></div>
        <div class="field"><label for="n8">伪装域名 host</label><input id="n8" v-model="f.host"></div>
        <div class="field"><label for="n9">路径 / gRPC 服务名</label><input id="n9" v-model="f.path"></div>
        <div class="field"><label for="n10">探测端口</label><input id="n10" v-model.number="f.probe_port" type="number" min="1" max="65535" placeholder="留空自动分配"></div>
        <template v-if="f.tls">
          <div class="field"><label for="n11">SNI</label><input id="n11" v-model="f.sni"></div>
          <div class="field"><label for="n12">ALPN（逗号分隔）</label><input id="n12" v-model="f.alpn"></div>
          <div class="field"><label for="n13">TLS 指纹</label><input id="n13" v-model="f.fingerprint" placeholder="例如 chrome"></div>
          <div class="field"><label for="n14">证书 SHA256 指纹</label><input id="n14" v-model="f.cert_sha256"></div>
        </template>
      </div>
      <div class="checks">
        <label class="check"><input v-model="f.tls" type="checkbox"> 使用 TLS</label>
        <label class="check"><input v-model="f.enabled" type="checkbox"> 启用</label>
        <label v-if="!id" class="check"><input v-model="withLine.on" type="checkbox"> 同时加入 IX 线路</label>
      </div>
      <div v-if="problem" class="problem" role="alert">{{ problem }}</div>
      <div class="end"><button type="button" class="btn ghost" @click="emit('close')">取消</button><button class="btn" :disabled="busy">{{ busy ? "正在保存…" : "保存" }}</button></div>
    </form>
  </Modal>
</template>
