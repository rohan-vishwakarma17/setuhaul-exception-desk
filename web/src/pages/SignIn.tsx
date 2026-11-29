import { FormEvent, useEffect, useState } from "react";
import { api, Config, loadConfig, Principal, saveSession, supabase } from "../api";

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
  location.hash = p.role === "DRIVER" ? "#/driver" : p.role === "WAREHOUSE" ? "#/warehouse" : "#/coordinator";
}

export default function SignIn() {
  const [cfg, setCfg] = useState<Config | null>(null);
  const [ids, setIds] = useState<(Principal & { label: string })[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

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

  async function signInSupabase(e: FormEvent) {
    e.preventDefault();
    setBusy("supabase"); setErr(null);
    try {
      const client = await supabase();
      const { data, error } = await client!.auth.signInWithPassword({ email: email.trim(), password });
      if (error || !data.session) throw new Error(error?.message ?? "Sign-in failed");
      const me = await api<Principal>("/api/me", { token: data.session.access_token });
      saveSession({ mode: "supabase", me });
      route(me);
    } catch (e: any) {
      setErr(e.code === "FORBIDDEN" ? "Signed in, but this account isn't linked to a SetuHaul role yet. Ask the administrator to link it." : e.message);
      await (await supabase())?.auth.signOut();
    } finally { setBusy(null); setPassword(""); }
  }

  const groups: [string, string][] = [["DRIVER", "Drivers (phone view)"], ["COORDINATOR", "Coordinators"], ["WAREHOUSE", "Warehouse sandbox"], ["DEMO_ADMIN", "Demo"]];
  return (
    <main className="signin">
      <h1>SetuHaul exception desk</h1>
      <p className="lede">Drivers report delays in plain language; coordinators see who needs a decision. Every booking is decided by code and checked by the database.</p>
      {err && <p className="error" role="alert">{err}</p>}
      {!cfg && !err && <p className="muted">Loading…</p>}

      {cfg?.auth_mode === "supabase" && (
        <section aria-labelledby="sb">
          <h2 id="sb">Sign in</h2>
          <form className="signin-form" onSubmit={signInSupabase}>
            <label htmlFor="em">E-mail</label>
            <input id="em" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
            <label htmlFor="pw">Password</label>
            <input id="pw" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            <button type="submit" disabled={!!busy}>{busy === "supabase" ? "Signing in…" : "Sign in"}</button>
          </form>
          <p className="muted small">Accounts are managed in Supabase Auth; each is linked by the administrator to one demo role with synthetic data.</p>
        </section>
      )}

      {cfg?.dev_signin && (
        <>
          <p className="notice" role="note"><strong>Local development sign-in.</strong> Synthetic identities, tokens from a local development issuer. Disabled in production.</p>
          {groups.map(([role, title]) => {
            const list = ids.filter((i) => i.role === role);
            if (!list.length) return null;
            return (
              <section key={role} aria-labelledby={`g-${role}`}>
                <h2 id={`g-${role}`}>{title}</h2>
                <div className="id-grid">
                  {list.map((p) => (
                    <button key={p.principal_id} className="id-card" onClick={() => chooseDev(p)} disabled={!!busy}>
                      <span className="id-name">{p.role === "DRIVER" ? `Driver ${p.driver_id}` : p.label}</span>
                      <span className="id-blurb">{BLURB[p.principal_id] ?? ""}</span>
                      {busy === p.principal_id && <span className="muted">Signing in…</span>}
                    </button>
                  ))}
                </div>
              </section>
            );
          })}
        </>
      )}
    </main>
  );
}
