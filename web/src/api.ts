import { createClient, SupabaseClient } from "@supabase/supabase-js";

export type Principal = { principal_id: string; role: string; driver_id: string | null; facility_id: string | null; label?: string };
export type Config = { auth_mode: "supabase" | "dev"; supabase_url: string | null; supabase_publishable_key: string | null; dev_signin: boolean; env: string };
type Session = { mode: "dev" | "supabase"; token?: string; me: Principal };

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public detail?: unknown) {
    super(message);
  }
}

const KEY = "setuhaul.session";
let config: Config | null = null;
let sb: SupabaseClient | null = null;

export async function loadConfig(): Promise<Config> {
  if (!config) config = await (await fetch("/api/config")).json();
  return config!;
}

export async function supabase(): Promise<SupabaseClient | null> {
  const c = await loadConfig();
  if (!c.supabase_url || !c.supabase_publishable_key) return null;
  sb ??= createClient(c.supabase_url, c.supabase_publishable_key, { auth: { persistSession: true, storage: window.sessionStorage } });
  return sb;
}

export function session(): Session | null {
  const raw = sessionStorage.getItem(KEY);
  return raw ? JSON.parse(raw) : null;
}

export function saveSession(s: Session) {
  sessionStorage.setItem(KEY, JSON.stringify(s));
}

export async function signOut() {
  const s = session();
  sessionStorage.removeItem(KEY);
  if (s?.mode === "supabase") await (await supabase())?.auth.signOut();
  location.hash = "#/";
}

export function idemKey(): string {
  return crypto.randomUUID();
}

async function bearer(): Promise<string | null> {
  const s = session();
  if (!s) return null;
  if (s.mode === "dev") return s.token ?? null;
  const { data } = (await (await supabase())?.auth.getSession()) ?? { data: { session: null } };
  return data.session?.access_token ?? null;          // supabase-js refreshes the token when needed
}

export async function api<T = any>(path: string, opts: { method?: string; body?: unknown; idem?: string; token?: string } = {}): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const tok = opts.token ?? (await bearer());
  if (tok) headers.Authorization = `Bearer ${tok}`;
  if (opts.idem) headers["Idempotency-Key"] = opts.idem;
  const res = await fetch(path, { method: opts.method ?? (opts.body ? "POST" : "GET"), headers, body: opts.body ? JSON.stringify(opts.body) : undefined });
  const text = await res.text();
  let data: any = null;
  try { data = text ? JSON.parse(text) : null; }
  catch { throw new ApiError(res.status, "SERVER_ERROR", res.ok ? "Unexpected response from the server." : `Something went wrong on our side (${res.status}). Your trip and booking were not changed — please try again.`); }
  if (!res.ok && res.status !== 409 && res.status !== 202) {
    if (res.status === 401 && !opts.token) signOut();
    throw new ApiError(res.status, data?.code ?? "ERROR", data?.message ?? `Request failed (${res.status})`, data?.detail);
  }
  return data as T;
}
