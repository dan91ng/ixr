// Used by both pages: talking to the panel, and how numbers and times are written.
import { reactive } from "vue";

export class ApiError extends Error {
  constructor(message: string, readonly code: string, readonly field: string | null, readonly status: number) {
    super(message);
  }
}

export const session = reactive({ csrf: "", timezone: "Asia/Shanghai" });

export async function api<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  let r: Response;
  try {
    r = await fetch("/api" + path, {
      method, headers: { "Content-Type": "application/json", "X-CSRF-Token": session.csrf },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("连接不上面板，请检查网络后重试", "offline", null, 0);
  }
  const data = await r.json().catch(() => null);
  if (!r.ok) {
    const e = data?.error;
    throw new ApiError(e?.message ?? `请求失败（${r.status}）`, e?.code ?? "http", e?.field ?? null, r.status);
  }
  return data as T;
}

export const messageOf = (e: unknown) => (e instanceof Error ? e.message : String(e));
export const sleep = (ms: number) => new Promise((done) => setTimeout(done, ms));

export const GB = 1024 ** 3;
export function bytes(n: number | null): string {
  if (n === null) return "不限额";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0;
  while (n >= 1023.5 && i < units.length - 1) { n /= 1024; i++; }
  return `${i === 0 || n >= 100 ? Math.round(n) : n.toFixed(2)} ${units[i]}`;
}
export const remaining = (used: number, quota: number | null) => bytes(quota === null ? null : Math.max(0, quota - used));

export function time(iso: string | null, empty = "—"): string {
  if (!iso) return empty;
  return new Intl.DateTimeFormat("sv-SE", { timeZone: session.timezone, dateStyle: "short", timeStyle: "short" }).format(new Date(iso));
}
export function duration(from: string | null): string {
  if (!from) return "—";
  const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(from)) / 60000));
  const [d, h, m] = [Math.floor(minutes / 1440), Math.floor(minutes / 60) % 24, minutes % 60];
  return d ? `${d} 天 ${h} 小时` : h ? `${h} 小时 ${m} 分钟` : `${m} 分钟`;
}

// Formats of the subscription, as users know the programs.
export const FORMATS = [["v2ray", "VMess"], ["surge", "Surge"], ["clash", "Clash"], ["sing-box", "sing-box"]] as const;
export type Subscriptions = Partial<Record<(typeof FORMATS)[number][0], string>>;

export const STATUS: Record<string, string> = { active: "正常", disabled: "已停用", quota_exhausted: "额度耗尽", expired: "已到期" };

export async function copy(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch { // not https, or not allowed
    const box = document.createElement("textarea");
    box.value = text;
    document.body.append(box);
    box.select();
    const ok = document.execCommand("copy");
    box.remove();
    return ok;
  }
}
