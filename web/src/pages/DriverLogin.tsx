import { FormEvent, useEffect, useState } from "react";
import { ArrowLeft, KeyRound, Phone, ShieldCheck, Truck } from "lucide-react";
import { api, Config, loadConfig, Principal, saveSession, supabase } from "../api";
import { Alert, Button, Input, Select } from "../components/ui";

/** Driver app sign-in: phone number + one-time code (Supabase phone auth). Drivers only. */
export default function DriverLogin({ onSignedIn }: { onSignedIn: () => void }) {
  const [cfg, setCfg] = useState<Config | null>(null);
  const [cc, setCc] = useState("+91");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [devIds, setDevIds] = useState<(Principal & { label: string })[]>([]);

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
    <div className="min-h-[100dvh] bg-background px-4 py-10 text-foreground">
      <div className="mx-auto max-w-md">
        <div className="mb-6 flex items-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-md bg-primary text-primary-foreground"><Truck className="h-5 w-5" /></span>
          <span className="font-display text-2xl font-semibold">SetuHaul</span>
        </div>
        <div className="border bg-card/90 p-7 shadow-[var(--shadow-surface)]">
          <p className="font-mono text-[10px] uppercase tracking-[0.22em] text-primary">SetuHaul Driver</p>
          <h1 className="mt-1.5 text-4xl leading-none">Mobile verification</h1>
          <p className="mt-3 text-xs leading-relaxed text-muted-foreground">
            Report a delay, see open dock windows and book one — in your own language. Sign in with your registered mobile number
            to see only your own trips.
          </p>

          {err && <Alert className="mt-4">{err}</Alert>}

          {cfg?.auth_mode === "supabase" && (!sent ? (
            <form onSubmit={send} className="mt-5 space-y-4">
              <div>
                <label htmlFor="ph" className="text-xs font-medium">Registered mobile number</label>
                <div className="mt-1.5 flex gap-2">
                  <Select aria-label="Country code" value={cc} onChange={(e) => setCc(e.target.value)} className="w-[5.5rem] font-mono">
                    <option>+91</option><option>+977</option><option>+880</option><option>+92</option><option>+94</option>
                  </Select>
                  <div className="relative flex-1">
                    <Phone className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
                    <Input id="ph" type="tel" inputMode="numeric" autoComplete="tel-national" required minLength={8} maxLength={14}
                      placeholder="98XXXXXXXX" value={phone} onChange={(e) => setPhone(e.target.value)} className="pl-9 font-mono" />
                  </div>
                </div>
              </div>
              <Button type="submit" className="w-full" disabled={busy || !phone.trim()}>{busy ? "Sending…" : "Send code"}</Button>
            </form>
          ) : (
            <form onSubmit={verify} className="mt-5 space-y-4">
              <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2 text-xs">
                <span className="font-mono font-medium">{e164()}</span>
                <button type="button" onClick={() => { setSent(false); setCode(""); setErr(null); }} className="inline-flex cursor-pointer items-center gap-1 text-primary hover:underline">
                  <ArrowLeft className="h-3 w-3" /> Use a different number
                </button>
              </div>
              <div>
                <label htmlFor="otp" className="text-xs font-medium">6-digit code sent by SMS</label>
                <div className="relative mt-1.5">
                  <KeyRound className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
                  <Input id="otp" inputMode="numeric" autoComplete="one-time-code" required minLength={6} maxLength={6}
                    value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} className="pl-9 font-mono tracking-widest" />
                </div>
              </div>
              <Button type="submit" className="w-full" disabled={busy || code.length < 6}><ShieldCheck /> {busy ? "Checking…" : "Sign in"}</Button>
            </form>
          ))}

          {cfg?.dev_signin && (
            <section className="mt-5 border-t pt-4">
              <Alert kind="info"><strong>Local development.</strong> Phone codes run on the hosted site; here, pick a driver.</Alert>
              <div className="mt-3 grid gap-1.5">
                {devIds.map((p) => (
                  <Button key={p.principal_id} variant="outline" size="sm" className="justify-start font-mono text-[11px]" onClick={() => devPick(p)} disabled={busy}>
                    {p.label}
                  </Button>
                ))}
              </div>
            </section>
          )}
        </div>
        <p className="mt-4 text-center text-xs text-muted-foreground">Coordinators sign in at <a className="text-primary underline" href="/">the coordinator portal</a>.</p>
      </div>
    </div>
  );
}
