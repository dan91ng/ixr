// What all pages of the administrator share: the overview, saving with its questions, and messages.
import { reactive, ref } from "vue";
import { ApiError, api, messageOf, session, sleep } from "../shared";

export interface Me { username: string; csrf: string; version: string; panel_name: string; timezone: string; monitor_url: string | null; password_min: number }
export interface Node {
  id: number; name: string; enabled: boolean; address: string; port: number; network: string; tls: boolean; probe_port: number | null;
  line_id: number | null; grants: number; traffic: number;
}
export interface Port { id: number; port: number; alias: string; enabled: boolean; outlet_type: string; outlet_id: number | null; grants: number; traffic: number }
export interface Setting { key: string; label: string; help: string; value: any; number: boolean }
export interface Overview {
  problem: string | null; waiting: number; job: number | null; nodes: Node[]; ports: Port[]; pools: { id: number; name: string }[];
  user_count: number; traffic: number; settings: Setting[];
}
interface Question { title: string; text: string; buttons: { value: string; label: string; look?: string }[]; answer: (v: string) => void }

export const app = reactive({
  me: null as Me | null,
  data: null as Overview | null,
  message: null as { text: string; bad: boolean } | null,
  question: null as Question | null,
});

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

let following = false;
async function follow(id: number) {
  following = true;
  try {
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
      if (job.state !== "queued" && job.state !== "running") return say(job.state === "succeeded" ? "已保存，Xray 已重启生效" : job.message, job.state !== "succeeded");
      say(STAGES[job.stage] ?? "正在应用…");
      await sleep(500);
    }
  } finally {
    following = false;
  }
}
export async function applyNow() {
  const r = await call("POST", "/apply");
  try { await follow(r.job); } finally { await refresh(); }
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
