"use strict";
// Plain stage-2 page; replaced by the Vue interface later. Everything is inserted as text, never as HTML.
const $ = (id) => document.getElementById(id);
const STATUS = { active: "正常", disabled: "已停用", expired: "已到期", quota_exhausted: "流量用完" };
const APPLIED = { none: "已保存", users: "已保存，用户立即生效，没有断开连接", saved: "已保存，等待应用" };
const STAGES = { queued: "排队中", applying: "正在重启 Xray 并检查", restoring: "新配置没有生效，正在恢复上一个版本" };
const VERSION_STATE = { pending: "等待应用", applied: "曾经使用", rolled_back: "已回滚" };
let state = null, page = 1;

function el(tag, props = {}, ...kids) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids.filter((k) => k !== null && k !== undefined));
  return e;
}
function toast(text) {
  $("toast").textContent = text; $("toast").hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => { $("toast").hidden = true; }, 5000);
}
async function api(method, path, body) {
  const r = await fetch("/api/admin" + path, {
    method, headers: { "Content-Type": "application/json", "X-CSRF-Token": state ? state.csrf : "" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (r.status === 401) { location.reload(); throw new Error("请重新输入访问密码"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.error?.message || `请求失败（${r.status}）`), { code: data.error?.code });
  return data;
}
function choose(text) {
  $("choice-text").textContent = text;
  $("choice").returnValue = ""; $("choice").showModal();
  return new Promise((done) => { $("choice").onclose = () => done($("choice").returnValue); });
}
// The server says when a change needs a question; nothing has been saved by then.
async function change(method, path, body) {
  const q = new URLSearchParams();
  let result;
  for (;;) {
    try { result = await api(method, path + (q.size ? "?" + q : ""), body); break; }
    catch (e) {
      if (e.code === "confirm_needed" && !q.has("confirm")) {
        if (!confirm(e.message + "。确定继续吗？")) throw e;
        q.set("confirm", "true");
      } else if (e.code === "restart_needed" && !q.has("apply")) {
        const when = await choose(e.message + "。");
        if (!when) throw e;
        q.set("apply", when);
      } else throw e;
    }
  }
  if (result.job) await follow(result.job);
  else toast(result.problem || APPLIED[result.applied]);
  await refresh();
  return result;
}
let following = null;
async function follow(id) {
  following = id;
  try {
    for (;;) {
      let job;
      // The panel itself may be restarting; keep asking.
      try { job = await api("GET", `/jobs/${id}`); } catch (e) { if (e.code) throw e; await sleep(1000); continue; }
      if (!["queued", "running"].includes(job.state)) {
        if (job.state === "succeeded") toast("已保存，Xray 已重启生效");
        else { toast(job.message); if (job.state === "failed") throw Object.assign(new Error(job.message), { done: true }); }
        return;
      }
      toast(STAGES[job.stage] || "正在应用");
      await sleep(500);
    }
  } finally { following = null; }
}
const sleep = (ms) => new Promise((r) => { setTimeout(r, ms); });
const guard = (fn) => async (ev) => {
  const b = ev?.currentTarget; if (b) b.disabled = true;
  try { await fn(); } catch (e) {
    if (e.done) await refresh().catch(() => {});
    if (!["confirm_needed", "restart_needed"].includes(e.code)) toast(e.message);
  }
  finally { if (b) b.disabled = false; }
};
const button = (text, fn, cls = "") => el("button", { type: "button", textContent: text, className: cls, onclick: guard(fn) });

function table(id, heads, rows, empty) {
  const body = rows.length ? rows.map((cells) => el("tr", {}, ...cells.map((c) =>
    Array.isArray(c) ? el("td", { className: "actions" }, ...c) : el("td", { textContent: c }))))
    : [el("tr", {}, el("td", { colSpan: heads.length, className: "muted", textContent: empty }))];
  $(id).replaceChildren(el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { textContent: h })))), el("tbody", {}, ...body));
}

// ---------- dialog ----------
// fields: {key, label, type: text|number|check|select|checks, value, options:[[value,label]]}
function ask(title, fields, onSave, extra = []) {
  const inputs = {}, message = el("p", { className: "bad" });
  const rows = fields.map((f) => {
    if (f.type === "check") {
      inputs[f.key] = el("input", { type: "checkbox", checked: !!f.value });
      return el("label", { className: "check" }, inputs[f.key], f.label);
    }
    if (f.type === "checks") {
      inputs[f.key] = f.options.map(([v, t]) => [v, el("input", { type: "checkbox", checked: f.value.includes(v) }), t]);
      return el("fieldset", {}, el("legend", { textContent: f.label }), ...(inputs[f.key].length
        ? inputs[f.key].map(([, box, t]) => el("label", { className: "check" }, box, t)) : [el("span", { className: "muted", textContent: "还没有可选项" })]));
    }
    if (f.type === "select") {
      inputs[f.key] = el("select", {}, ...f.options.map(([v, t]) => el("option", { value: v, textContent: t, selected: v === f.value })));
    } else {
      inputs[f.key] = el("input", { type: f.type || "text", value: f.value ?? "", placeholder: f.hint || "" });
    }
    return el("label", {}, f.label, inputs[f.key]);
  });
  const read = () => Object.fromEntries(fields.map((f) => {
    const i = inputs[f.key];
    if (f.type === "check") return [f.key, i.checked];
    if (f.type === "checks") return [f.key, i.filter(([, box]) => box.checked).map(([v]) => v)];
    if (f.type === "number") return [f.key, i.value === "" ? null : Number(i.value)];
    return [f.key, i.value];
  }));
  const save = el("button", { type: "submit", className: "main", textContent: "保存" });
  $("form").replaceChildren(el("h2", { textContent: title }), el("div", { className: "grid" }, ...rows), ...extra, message,
    el("div", { className: "end" }, button("取消", () => $("dialog").close()), onSave ? save : null));
  $("form").onsubmit = async (ev) => {
    ev.preventDefault(); save.disabled = true; message.textContent = "正在保存并应用…"; message.className = "muted";
    try { await onSave(read()); $("dialog").close(); }
    catch (e) { if (e.done) await refresh().catch(() => {}); message.textContent = e.message; message.className = "bad"; }
    finally { save.disabled = false; }
  };
  if (!$("dialog").open) $("dialog").showModal();
}
function copyRow(label, text) {
  const box = el("input", { value: text, readOnly: true, ariaLabel: label });
  return el("div", {}, el("span", { className: "muted", textContent: label }), el("div", { className: "copy" }, box, button("复制", async () => {
    try { await navigator.clipboard.writeText(text); } catch { box.select(); document.execCommand("copy"); }
    toast("已复制");
  })));
}

// ---------- nodes ----------
function nodeForm(node, id, notes = []) {
  const n = { security: "auto", network: "tcp", header_type: "none", alpn: [], enabled: true, port: 443, ...node };
  const same = (...v) => v.map((x) => [x, x]);
  ask(id ? "编辑节点" : "新增节点", [
    { key: "name", label: "名称", value: n.name }, { key: "address", label: "地址", value: n.address },
    { key: "port", label: "端口", type: "number", value: n.port }, { key: "id", label: "UUID", value: n.id },
    { key: "security", label: "加密方式", type: "select", value: n.security, options: same("auto", "aes-128-gcm", "chacha20-poly1305") },
    { key: "network", label: "传输", type: "select", value: n.network, options: same("tcp", "ws", "grpc") },
    { key: "header_type", label: "伪装类型（仅 tcp）", type: "select", value: n.header_type, options: same("none", "http") },
    { key: "host", label: "伪装域名 host", value: n.host }, { key: "path", label: "路径 path / gRPC 服务名", value: n.path },
    { key: "sni", label: "SNI", value: n.sni }, { key: "alpn", label: "ALPN（逗号分隔）", value: n.alpn.join(",") },
    { key: "fingerprint", label: "TLS 指纹", value: n.fingerprint }, { key: "cert_sha256", label: "证书 SHA256 指纹", value: n.cert_sha256 },
    { key: "probe_port", label: "探测端口", type: "number", value: n.probe_port, hint: "留空自动分配" },
    { key: "tls", label: "使用 TLS", type: "check", value: n.tls }, { key: "enabled", label: "启用", type: "check", value: n.enabled },
  ], (v) => change(id ? "PUT" : "POST", id ? `/nodes/${id}` : "/nodes",
    { ...v, port: v.port ?? 0, alpn: v.alpn.split(",").map((x) => x.trim()).filter(Boolean) }),
  notes.map((t) => el("p", { className: "bad", textContent: "注意：" + t })));
}
function importForm() {
  ask("从链接导入", [{ key: "link", label: "vmess:// 链接", value: "" }], async (v) => {
    const r = await api("POST", "/nodes/parse", v);
    // Reopen as the node form once this dialog has closed.
    setTimeout(() => nodeForm(r.node, null, r.notes));
  });
}
// ---------- ports ----------
function portForm(p = { port: "", alias: "", enabled: true, outlet_type: "pool", outlet_id: null }) {
  const pools = state.pools.map((x) => [`pool:${x.id}`, `池：${x.name}`]);
  const nodes = state.nodes.map((x) => [`node:${x.id}`, `节点：${x.name}`]);
  const value = p.outlet_type === "block" ? "block:" : p.outlet_id ? `${p.outlet_type}:${p.outlet_id}` : pools[0][0];
  ask(p.id ? "编辑端口" : "新增端口", [
    { key: "port", label: "端口号", type: "number", value: p.port }, { key: "alias", label: "别名（用户能看到）", value: p.alias },
    { key: "outlet", label: "默认出口", type: "select", value, options: [...pools, ...nodes, ["block:", "阻断"]] },
    { key: "enabled", label: "启用", type: "check", value: p.enabled },
  ], (v) => {
    const [outlet_type, oid] = v.outlet.split(":");
    return change(p.id ? "PUT" : "POST", p.id ? `/ports/${p.id}` : "/ports",
      { port: v.port ?? 0, alias: v.alias, enabled: v.enabled, outlet_type, outlet_id: oid ? Number(oid) : null });
  });
}
// ---------- users ----------
async function userForm(id) {
  const u = id ? await api("GET", `/users/${id}`) : { username: "", display_name: "", enabled: true, port_ids: [], line_ids: [] };
  const extra = [];
  if (id) {
    if (u.note) extra.push(el("p", { className: "bad", textContent: u.note }));
    if (u.subscriptions.v2ray) extra.push(copyRow("V2Ray 订阅链接", u.subscriptions.v2ray), copyRow("Surge 订阅链接", u.subscriptions.surge));
    for (const g of u.grants) {
      if (g.link) extra.push(copyRow(g.name, g.link));
      extra.push(button(`更换“${g.target}”的 UUID`, async () => {
        if (!confirm("旧链接会失效，确定吗？")) return;
        await change("POST", `/grants/${g.id}/uuid`, {}); await userForm(id);
      }));
    }
    extra.push(el("p", {}, button("重置订阅链接", async () => {
      if (!confirm("旧订阅链接会立即失效，确定吗？")) return;
      await change("POST", `/users/${id}/token`); await userForm(id);
    }, "danger")));
  }
  ask(id ? "用户详情" : "新增用户", [
    { key: "username", label: "用户名", value: u.username }, { key: "display_name", label: "显示名", value: u.display_name },
    { key: "enabled", label: "启用", type: "check", value: u.enabled },
    { key: "port_ids", label: "可用端口", type: "checks", value: u.port_ids, options: state.ports.map((p) => [p.id, `${p.alias}（${p.port}）`]) },
    { key: "line_ids", label: "可用线路", type: "checks", value: u.line_ids, options: state.nodes.filter((n) => n.line_id).map((n) => [n.line_id, n.name]) },
  ], (v) => change(id ? "PUT" : "POST", id ? `/users/${id}` : "/users", v), extra);
}

// ---------- page ----------
async function refreshUsers() {
  const r = await api("GET", `/users?page=${page}&q=${encodeURIComponent($("search").value)}`);
  table("users", ["用户名", "显示名", "状态", "授权数", ""], r.users.map((u) => [u.username, u.display_name, STATUS[u.status], u.grants, [
    button("详情", () => userForm(u.id)),
    button("删除", async () => { if (confirm(`删除用户“${u.username}”？其授权会全部解除。`)) await change("DELETE", `/users/${u.id}`); }, "danger")]]),
  $("search").value ? "没有找到匹配的用户" : "还没有用户");
  $("count").textContent = `共 ${r.total} 个用户`;
  $("prev").disabled = page <= 1; $("next").disabled = page * r.page_size >= r.total;
}
async function refresh() {
  state = await api("GET", "/overview");
  const conf = Object.fromEntries(state.settings.map((s) => [s.key, s]));
  $("panel").textContent = conf["system.panel_name"].value; $("version").textContent = state.version;
  $("problem").hidden = !state.problem; $("problem-text").textContent = state.problem || "";
  $("waiting").hidden = !state.waiting || !!state.job; $("waiting-text").textContent = `有 ${state.waiting} 项修改已保存但还没有生效，应用时现有连接会断开几秒。`;
  if (state.job && !following) follow(state.job).then(refresh, (e) => { toast(e.message); return refresh(); });
  $("settings").replaceChildren(...state.settings.map((s) => el("label", { title: s.help }, s.label,
    el("input", { id: s.key, type: s.number ? "number" : "text", value: s.value ?? "", placeholder: s.help }))));
  table("nodes", ["名称", "地址", "传输", "状态", "线路", "授权", ""], state.nodes.map((n) => [
    n.name, `${n.address}:${n.port}`, n.network + (n.tls ? " + TLS" : ""), n.enabled ? "启用" : "停用", n.line_id ? "已开通" : "未开通", n.grants, [
      button(n.line_id ? "关闭线路" : "开通线路", () => change("PUT", `/nodes/${n.id}/line`, { enabled: !n.line_id })),
      button("编辑", async () => nodeForm(await api("GET", `/nodes/${n.id}`), n.id)),
      button("删除", async () => { if (confirm(`删除节点“${n.name}”？`)) await change("DELETE", `/nodes/${n.id}`); }, "danger")]]), "还没有节点");
  const outlet = (p) => p.outlet_type === "block" ? "阻断" : (p.outlet_type === "pool" ? state.pools : state.nodes).find((x) => x.id === p.outlet_id)?.name ?? "未知";
  table("ports", ["端口", "别名", "默认出口", "状态", "授权", ""], state.ports.map((p) => [p.port, p.alias, outlet(p), p.enabled ? "启用" : "停用", p.grants, [
    button("编辑", () => portForm(p)),
    button("删除", async () => { if (confirm(`删除端口“${p.alias}”？`)) await change("DELETE", `/ports/${p.id}`); }, "danger")]]), "还没有端口");
  await Promise.all([refreshUsers(), refreshRevisions()]);
}
async function refreshRevisions() {
  const r = await api("GET", "/revisions");
  table("revisions", ["版本", "时间", "内容", "状态", ""], r.revisions.map((v) => [v.id, new Date(v.created_at).toLocaleString("zh-CN"), v.summary,
    v.id === r.current ? "正在使用" : VERSION_STATE[v.state], v.id === r.current || v.state === "pending" ? [] : [
      button("恢复到此版本", async () => { if (confirm(`恢复到版本 ${v.id}？之后的配置修改会被撤销，用户不受影响。`)) await change("POST", `/revisions/${v.id}/restore`); })]]), "还没有版本");
}
const applyNow = guard(async () => { const r = await api("POST", "/apply"); await follow(r.job); await refresh(); });
$("apply").onclick = applyNow; $("retry").onclick = applyNow;
$("save-settings").onclick = guard(() => change("PUT", "/settings", Object.fromEntries(state.settings.map((s) => {
  const v = $(s.key).value.trim();
  return [s.key, v === "" ? null : s.number ? Number(v) : v];
}))));
$("add-node").onclick = () => nodeForm({});
$("import-node").onclick = importForm;
$("add-port").onclick = () => portForm();
$("add-user").onclick = guard(() => userForm());
$("prev").onclick = guard(async () => { page -= 1; await refreshUsers(); });
$("next").onclick = guard(async () => { page += 1; await refreshUsers(); });
$("search").oninput = () => { clearTimeout(refreshUsers.t); refreshUsers.t = setTimeout(guard(async () => { page = 1; await refreshUsers(); }), 300); };
refresh().catch((e) => toast(e.message));
