// What all pages of the administrator share: the overview, saving with its questions, and messages.
import { onUnmounted, reactive, ref } from "vue";
import { ApiError, api, messageOf, session, sleep } from "../shared";

export interface Me { username: string; csrf: string; version: string; panel_name: string; timezone: string; monitor_url: string | null; password_min: number; totp: boolean; recovery_codes: number }
export interface Node {
  id: number; name: string; enabled: boolean; address: string; port: number; network: string; tls: boolean; probe_port: number | null;
  line_id: number | null; line_name: string | null; line_order: number; grants: number; traffic: number; status: Status | null;
  test: { ok: boolean; ms: number | null; at: string; count: number; rate: number | null; hours: (number | null)[] } | null;
}
export interface Status {
  state: "unknown" | "ok" | "watching" | "offline"; state_since: string | null; latency_ms: number | null; checked_at: string | null;
  resolved_ip: string | null; exit_ip: string | null; exit_ms: number | null; exit_checked_at: string | null;
}
export interface Pool { id: number; name: string; keyword: string; is_system: boolean; member_ids: number[]; fallback_node_id: number | null; test_url: string | null }
export interface Rule {
  id: number; port_id: number | null; name: string; enabled: boolean; match_all: boolean; domains: string[]; ips: string[];
  outlet_type: string; outlet_id: number | null; outlet_ip: string | null;
}
export interface Dns { id: number; address: string; domains: string[]; skip_fallback: boolean; enabled: boolean; outlet_type: string; outlet_id: number | null }
export interface Port { id: number; port: number; alias: string; enabled: boolean; outlet_type: string; outlet_id: number | null; grants: number; traffic: number; sniffing: boolean; sniff_route_only: boolean }
export interface Setting {
  key: string; group: string; label: string; help: string; optional: boolean; value: any;
  kind: "text" | "number" | "switch" | "choice" | "list" | "numbers" | "lines"; min?: number; max?: number; options?: string[];
}
export interface Overview {
  problem: string | null; waiting: number; job: number | null; nodes: Node[]; ports: Port[]; pools: Pool[]; rules: Rule[]; dns: Dns[]; local_ips: string[];
  backup: { ready: boolean; last_at: string | null; problem: string | null };
  user_count: number; traffic: number; settings: Setting[];
}
export interface TutorialText { title: string; platform: string; body: string; downloads: { label: string; url: string }[]; enabled: boolean }
export interface FullTutorial extends TutorialText { id: number; images: { name: string; size: number }[] }
interface Question { title: string; text: string; buttons: { value: string; label: string; look?: string }[]; answer: (v: string) => void }

export const app = reactive({
  me: null as Me | null,
  data: null as Overview | null,
  message: null as { text: string; bad: boolean } | null,
  question: null as Question | null,
});

// Tutorials with changes that are not saved yet, by number.
export const drafts = reactive<Record<number, TutorialText>>({});

export class Cancelled extends Error {}

let hide = 0;
export function say(text: string, bad = false) {
  app.message = { text, bad };
  clearTimeout(hide);
  hide = window.setTimeout(() => { app.message = null; }, bad ? 9000 : 5000);
}

export function ask(title: string, text: string, buttons: Question["buttons"]): Promise<string> {
  return new Promise((done) => {
    app.question = { title, text, buttons, answer: (v) => { app.question = null; done(v); } };
  });
}
export async function sure(title: string, text: string, label: string) {
  if (!(await ask(title, text, [{ value: "yes", label, look: "red" }]))) throw new Cancelled();
}

export async function call<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  try {
    return await api<T>(method, "/admin" + path, body);
  } catch (e) {
    if (e instanceof ApiError && e.code === "signed_out") { app.me = null; app.data = null; }
    throw e;
  }
}

export async function load() {
  const me = await call<Me>("GET", "/me");
  session.csrf = me.csrf;
  session.timezone = me.timezone;
  await refresh();
  app.me = me;
}
export async function refresh() {
  app.data = await call<Overview>("GET", "/overview");
  if (app.data.job && !following) follow(app.data.job).catch((e) => say(messageOf(e), true)).then(refresh).catch(() => {});
}
export const setting = (key: string) => app.data?.settings.find((s) => s.key === key)?.value ?? null;

const SAVED: Record<string, string> = { none: "已保存", users: "已保存，立即生效，没有断开任何连接", saved: "已保存，等待应用" };
const STAGES: Record<string, string> = { applying: "正在重启 Xray 并检查…", restoring: "新配置没有生效，正在恢复上一个版本…" };

// Saves a change. The panel says when it has a question first; nothing has been saved by then.
export async function change(method: string, path: string, body?: unknown, apply = ""): Promise<{ id: number | null; applied: string }> {
  const q = new URLSearchParams(apply ? { apply } : {});
  for (;;) {
    try {
      const r = await call(method, path + (q.size ? "?" + q : ""), body);
      try {
        if (r.job) await follow(r.job);
        else if (r.problem) say(r.problem, true);
        else if (apply !== "later") say(SAVED[r.applied]);
      } finally {
        await refresh().catch(() => {});
      }
      return r;
    } catch (e) {
      const code = e instanceof ApiError ? e.code : "";
      if (code === "confirm_needed" && !q.has("confirm")) {
        await sure("请确认", messageOf(e) + "。", "继续");
        q.set("confirm", "true");
      } else if (code === "restart_needed" && !q.has("apply")) {
        const when = await ask("需要重启 Xray", messageOf(e) + "。", [{ value: "later", label: "先保存，稍后一起应用", look: "ghost" }, { value: "now", label: "立即应用" }]);
        if (!when) throw new Cancelled();
        q.set("apply", when);
      } else throw e;
    }
  }
}

// Waits for the end of a job, saying meanwhile what it does.
async function finished(id: number, doing: (stage: string) => string) {
  for (;;) {
    let job;
    try {
      job = await call("GET", `/jobs/${id}`);
    } catch (e) { // the panel itself may be restarting: keep asking
      if (e instanceof ApiError && e.code !== "offline" && e.status < 500) throw e;
      await sleep(1000);
      continue;
    }
    if (job.state === "failed") throw new Error(job.message);
    if (job.state !== "queued" && job.state !== "running") return job;
    say(doing(job.stage));
    await sleep(500);
  }
}
let following = false;
async function follow(id: number) {
  following = true;
  try {
    const job = await finished(id, (stage) => STAGES[stage] ?? "正在应用…");
    say(job.state === "succeeded" ? "已保存，Xray 已重启生效" : job.message, job.state !== "succeeded");
  } finally {
    following = false;
  }
}
export async function applyNow() {
  const r = await call("POST", "/apply");
  try { await follow(r.job); } finally { await refresh(); }
}

// Through one node or all of them, to see which address they leave from and how long it takes.
export async function measure(node?: Node) {
  const { job } = await call("POST", "/probe", { node_id: node?.id ?? null });
  try { say((await finished(job, () => "正在测速，请稍等…")).message); } finally { await refresh(); }
}
// For pages that show the state of the nodes.
export function useFreshState() {
  const timer = window.setInterval(() => { if (!document.hidden) refresh().catch(() => {}); }, 30000);
  onUnmounted(() => clearInterval(timer));
}

// Nodes with a line, in the order in which users see them.
export const openLines = () => app.data!.nodes.filter((n) => n.line_id).sort((a, b) => a.line_order - b.line_order || a.line_id! - b.line_id!);

export const STATE: Record<string, string> = { ok: "正常", watching: "观察中", offline: "离线", unknown: "未检测", disabled: "已停用" };
export const stateOf = (n: Node) => (n.enabled ? n.status?.state ?? "unknown" : "disabled");
export const ms = (v: number | null | undefined) => (v == null ? "—" : `${v} ms`);
export const inPool = (n: Node, p: Pick<Pool, "keyword" | "is_system" | "member_ids">) =>
  p.is_system || p.member_ids.includes(n.id) || (!!p.keyword.trim() && n.name.toLowerCase().includes(p.keyword.trim().toLowerCase()));

export type Outlet = Pick<Rule, "outlet_type" | "outlet_id"> & { outlet_ip?: string | null };
export const outletValue = (o: Outlet) => `${o.outlet_type}:${o.outlet_ip ?? o.outlet_id ?? ""}`;
export function outletOf(value: string) {
  const [outlet_type, rest] = value.split(":");
  const local = outlet_type === "local_ip";
  return { outlet_type, outlet_id: rest && !local ? Number(rest) : null, outlet_ip: local ? rest : null };
}
export function outletOptions(chosen: string, local: boolean) {
  const d = app.data!;
  const all = [
    ...d.pools.map((x) => ({ value: `pool:${x.id}`, text: `${x.name}（自动选路）` })),
    ...d.nodes.map((x) => ({ value: `node:${x.id}`, text: x.name + (x.enabled ? "" : "（已停用）") })),
    ...(local ? d.local_ips.map((x) => ({ value: `local_ip:${x}`, text: `Local IP ${x}（本机直出）` })) : []),
    { value: "block:", text: "阻断" },
  ];
  if (chosen && !all.some((x) => x.value === chosen)) all.push({ value: chosen, text: `${chosen.split(":")[1]}（已不存在）` });
  return all;
}
// Why traffic for this outlet is blocked although nobody asked for that.
export function outletProblem(o: Outlet): string {
  const d = app.data!;
  if (o.outlet_type === "node" && !d.nodes.find((x) => x.id === o.outlet_id)?.enabled) return "出口节点已停用，匹配的流量会被阻断";
  const pool = d.pools.find((x) => x.id === o.outlet_id);
  if (o.outlet_type === "pool" && !(pool && d.nodes.some((x) => x.enabled && inPool(x, pool)))) return "池里没有节点，匹配的流量会被阻断";
  if (o.outlet_type === "local_ip" && !d.local_ips.includes(o.outlet_ip ?? "")) return "本机已没有这个 IP，匹配的流量无法发出";
  return "";
}

// Settings as they are typed in, and back.
export const shown = (s: Setting) => (Array.isArray(s.value) ? s.value.join("\n") : s.value ?? "");
export function typed(s: Setting, v: any) {
  if (s.kind === "lines") return String(v).split("\n").map((x) => x.trim()).filter(Boolean);
  if (s.kind !== "list" && s.kind !== "numbers") return v === "" ? null : v;
  const items = String(v).split(/[\s,，]+/).filter(Boolean);
  return s.kind === "numbers" ? items.map((x) => (/^\d+$/.test(x) ? Number(x) : x)) : items;
}

// For buttons and forms: busy while it runs, and the reason if it did not work.
export function useAction() {
  const busy = ref(false);
  const problem = ref("");
  async function run(work: () => Promise<unknown>, quiet = false): Promise<boolean> {
    if (busy.value) return false;
    busy.value = true;
    problem.value = "";
    try {
      await work();
      return true;
    } catch (e) {
      if (!(e instanceof Cancelled)) {
        problem.value = messageOf(e);
        if (!quiet) say(problem.value, true);
      }
      return false;
    } finally {
      busy.value = false;
    }
  }
  return { busy, problem, run };
}
