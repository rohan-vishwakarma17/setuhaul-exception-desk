import { FormEvent, useEffect, useState } from "react";
import { api, Config, loadConfig, Principal, saveSession, supabase } from "../api";

/** Driver app sign-in: phone number + one-time code (Supabase phone auth). Drivers only. */
export default function DriverLogin({ onSignedIn }: { onSignedIn: () => void }) {
  const [cfg, setCfg] = useState<Config | null>(null);
  const [cc, setCc] = useState("+91");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [devIds, setDevIds] = useState<(Principal & { label: string; phone?: string })[]>([]);

  useEffect(() => {
    loadConfig().then((c) => {
      setCfg(c);
      if (c.dev_signin) api<{ identities: (Principal & { label: string })[] }>("/api/dev/identities")
        .then((r) => setDevIds(r.identities.filter((i) => i.role === "DRIVER"))).catch(() => {});
    }).catch((e) => setErr(e.message));
  }, []);

  const e164 = () => cc.replace(/[^\d+]/g, "") + phone.replace(/\D/g, "").replace(/^0+/, "");

  async function send(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr(null);
    try {
      const { error } = await (await supabase())!.auth.signInWithOtp({ phone: e164(), options: { shouldCreateUser: true } });
      if (error) throw new Error(error.message);
      setSent(true);
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  async function verify(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr(null);
    try {
      const client = (await supabase())!;
      const { data, error } = await client.auth.verifyOtp({ phone: e164(), token: code.trim(), type: "sms" });
      if (error || !data.session) throw new Error(error?.message ?? "That code didn't work");
      const me = await api<Principal>("/api/me", { token: data.session.access_token });
      if (me.role !== "DRIVER") { await client.auth.signOut(); throw new Error("This page is for drivers only."); }
      saveSession({ mode: "supabase", me });
      onSignedIn();
    } catch (e: any) {
      setErr(e.code === "FORBIDDEN" ? "This number isn't registered to an active driver. Ask your coordinator to add you." : e.message);
      await (await supabase())?.auth.signOut();
    } finally { setBusy(false); setCode(""); }
  }

  async function devPick(p: Principal) {
    setBusy(true); setErr(null);
    try {
      const { token } = await api<{ token: string }>("/api/dev/token", { body: { principal_id: p.principal_id } });
      saveSession({ mode: "dev", token, me: p });
      onSignedIn();
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  return (
    <main className="driver-login">
      <h1>SetuHaul Driver</h1>
      <p className="lede">Report a delay, see open dock slots and book one — in your own language.</p>
      {err && <p className="error" role="alert">{err}</p>}
      {cfg?.auth_mode === "supabase" && (!sent ? (
        <form className="signin-form" onSubmit={send}>
          <label htmlFor="ph">Mobile number</label>
          <div className="row">
            <select aria-label="Country code" value={cc} onChange={(e) => setCc(e.target.value)}>
              <option>+91</option><option>+977</option><option>+880</option><option>+92</option><option>+94</option>
            </select>
            <input id="ph" type="tel" inputMode="numeric" autoComplete="tel-national" required minLength={8} maxLength={14}
              placeholder="98XXXXXXXX" value={phone} onChange={(e) => setPhone(e.target.value)} />
          </div>
          <button type="submit" disabled={busy}>{busy ? "Sending…" : "Send code"}</button>
        </form>
      ) : (
        <form className="signin-form" onSubmit={verify}>
          <label htmlFor="otp">Code sent to {e164()}</label>
          <input id="otp" inputMode="numeric" autoComplete="one-time-code" required minLength={6} maxLength={6}
            value={code} onChange={(e) => setCode(e.target.value)} />
          <button type="submit" disabled={busy}>{busy ? "Checking…" : "Sign in"}</button>
          <button type="button" className="link" onClick={() => { setSent(false); setCode(""); }}>Use a different number</button>
        </form>
      ))}
      {cfg?.dev_signin && (
        <section>
          <p className="notice" role="note"><strong>Local development.</strong> Phone OTP runs on the hosted site; here, pick a driver.</p>
          <div className="id-grid">
            {devIds.map((p) => (
              <button key={p.principal_id} className="id-card" onClick={() => devPick(p)} disabled={busy}>
                <span className="id-name">{p.label}</span>
              </button>
            ))}
          </div>
        </section>
      )}
      <p className="muted small">Coordinators sign in at <a href="/">the coordinator portal</a>.</p>
    </main>
  );
}
