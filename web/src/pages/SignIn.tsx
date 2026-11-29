import { FormEvent, useEffect, useState } from "react";
import { Truck } from "lucide-react";
import { api, Config, loadConfig, Principal, saveSession, supabase } from "../api";
import { Alert, Button, Input } from "../components/ui";

const BLURB: Record<string, string> = {
  "driver:DRV006": "SHP1006 · inbound to Jaipur, booked D4 10:00",
  "driver:DRV015": "SHP1015 · reefer, evening arrival",
  "driver:DRV004": "Two trips today (THR010)",
  "driver:DRV001": "SHP1017 · asking about options",
  "driver:DRV008": "SHP1019 · cancelled trip",
  "driver:DRV013": "SHP1013 · uncertain ETA",
  "driver:DRV014": "SHP1014 · critical, 21 t load",
  "driver:DRV012": "SHP1012 · tyre repaired",
  "coord:FAC-JAI-01": "Jaipur DC workbench",
  "coord:FAC-GGN-01": "Gurugram cross-dock workbench",
  "wh:FAC-GGN-01": "Simulated warehouse inbox (third-party approval)",
  "wh:FAC-JAI-01": "Simulated warehouse inbox",
  admin: "Clock control, all facilities",
};

function route(p: Principal) {
  location.hash = p.role === "DRIVER" ? "#/driver" : p.role === "WAREHOUSE" ? "#/warehouse" : "#/tower";
}

export default function SignIn() {
  const [cfg, setCfg] = useState<Config | null>(null);
  const [ids, setIds] = useState<(Principal & { label: string })[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [creating, setCreating] = useState(false);
  const [info, setInfo] = useState<string | null>(null);

  useEffect(() => {
    loadConfig().then((c) => {
      setCfg(c);
      if (c.dev_signin) api<{ identities: (Principal & { label: string })[] }>("/api/dev/identities").then((r) => setIds(r.identities)).catch(() => {});
    }).catch((e) => setErr(e.message));
  }, []);

  async function chooseDev(p: Principal) {
    setBusy(p.principal_id); setErr(null);
    try {
      const { token } = await api<{ token: string }>("/api/dev/token", { body: { principal_id: p.principal_id } });
      saveSession({ mode: "dev", token, me: p });
      route(p);
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  async function signUpSupabase(e: FormEvent) {
    e.preventDefault();
    setBusy("supabase"); setErr(null); setInfo(null);
    try {
      const { data, error } = await (await supabase())!.auth.signUp({ email: email.trim(), password });
      if (error) throw new Error(error.message);
      if (!data.session) { setInfo("Account created. Confirm the e-mail Supabase sent you, then sign in."); setCreating(false); return; }
      await signInSupabase();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  async function signInSupabase(e?: FormEvent) {
    e?.preventDefault();
    setBusy("supabase"); setErr(null);
    try {
      const client = await supabase();
      const { data, error } = await client!.auth.signInWithPassword({ email: email.trim(), password });
      if (error || !data.session) throw new Error(error?.message ?? "Sign-in failed");
      const me = await api<Principal>("/api/me", { token: data.session.access_token });
      if (me.role === "DRIVER") throw Object.assign(new Error("Drivers use the driver app at /driver (phone sign-in)."), { code: "DRIVER" });
      saveSession({ mode: "supabase", me });
      route(me);
    } catch (e: any) {
      setErr(e.code === "FORBIDDEN" ? "Signed in, but this e-mail isn't linked to a SetuHaul driver or coordinator yet. Ask your coordinator to add you with this e-mail." : e.message);
      await (await supabase())?.auth.signOut();
    } finally { setBusy(null); setPassword(""); }
  }

  const groups: [string, string][] = [["COORDINATOR", "Coordinators"], ["WAREHOUSE", "Warehouse sandbox"], ["REVIEWER", "Reviewer (read-only)"], ["DEMO_ADMIN", "Demo"]];
  return (
    <div className="min-h-screen bg-background px-4 py-10 text-foreground">
      <main className="mx-auto max-w-4xl">
        <div className="mb-6 flex items-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-md bg-primary text-primary-foreground"><Truck className="h-5 w-5" /></span>
          <span className="font-display text-2xl font-semibold">SetuHaul</span>
        </div>
        <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-primary">Coordinator portal</p>
        <h1 className="mt-1 text-4xl leading-none sm:text-5xl">Dock &amp; driver exception desk</h1>
        <p className="mt-3 max-w-2xl text-sm text-muted-foreground">Drivers report delays in plain language; coordinators see who needs a decision. Every booking is decided by code and checked by the database.</p>
        {err && <Alert className="mt-4 max-w-md">{err}</Alert>}
        {!cfg && !err && <p className="mt-4 text-sm text-muted-foreground">Loading…</p>}

        {cfg?.auth_mode === "supabase" && (
          <section aria-labelledby="sb" className="mt-6 max-w-md border bg-card/90 p-7 shadow-[var(--shadow-surface)]">
            <h2 id="sb" className="text-lg font-semibold">{creating ? "Create account" : "Sign in"}</h2>
            {info && <Alert kind="info" className="mt-3">{info}</Alert>}
            <form className="mt-4 space-y-3" onSubmit={creating ? signUpSupabase : signInSupabase}>
              <div>
                <label htmlFor="em" className="text-xs font-medium">E-mail</label>
                <Input id="em" className="mt-1.5" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
              <div>
                <label htmlFor="pw" className="text-xs font-medium">Password</label>
                <Input id="pw" className="mt-1.5" type="password" autoComplete={creating ? "new-password" : "current-password"} required minLength={creating ? 8 : undefined} value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              <Button type="submit" className="w-full" disabled={!!busy}>{busy === "supabase" ? "Please wait…" : creating ? "Create account" : "Sign in"}</Button>
            </form>
            <p className="mt-4 text-xs text-muted-foreground">Coordinator and warehouse accounts are set up by the administrator. <strong>Drivers:</strong> use the <a className="text-primary underline" href="/driver">driver app</a> with your phone number.</p>
          </section>
        )}

        {cfg?.dev_signin && (
          <div className="mt-6 space-y-5">
            <Alert kind="info"><strong>Local development sign-in.</strong> Synthetic identities, tokens from a local development issuer. Disabled in production.</Alert>
            {groups.map(([role, title]) => {
              const list = ids.filter((i) => i.role === role);
              if (!list.length) return null;
              return (
                <section key={role} aria-labelledby={`g-${role}`}>
                  <h2 id={`g-${role}`} className="mb-2 font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">{title}</h2>
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                    {list.map((p) => (
                      <button key={p.principal_id} type="button" onClick={() => chooseDev(p)} disabled={!!busy}
                        className="copper-card flex cursor-pointer flex-col items-start gap-1 border bg-card p-3 text-left disabled:opacity-50">
                        <span className="text-sm font-semibold">{p.role === "DRIVER" ? `Driver ${p.driver_id}` : p.label}</span>
                        <span className="text-xs text-muted-foreground">{BLURB[p.principal_id] ?? ""}</span>
                        {busy === p.principal_id && <span className="text-xs text-muted-foreground">Signing in…</span>}
                      </button>
                    ))}
                  </div>
                </section>
              );
            })}
          </div>
        )}
      </main>
    </div>
  );
}
