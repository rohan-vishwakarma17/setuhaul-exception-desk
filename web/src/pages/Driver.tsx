import { FormEvent, useEffect, useRef, useState } from "react";
import { CheckCircle2, Clock, Headset, ListChecks, MapPin, Send, Truck, WifiOff } from "lucide-react";
import RichText from "../components/RichText";
import { Alert, Badge, Button, Textarea } from "../components/ui";
import { api, idemKey } from "../api";
import { cn, ist, pretty } from "../lib/utils";

type Card = { type: string; [k: string]: any };
type Turn = { turn_id: number; role: string; text: string; mode: string; cards: Card[]; at: string };
type View = {
  conversation_id: string; status: string; shipment_id: string | null; turns: Turn[];
  state: { eta: null | { local: string; end_local?: string | null; confidence?: string }; confirmed: any };
  trip: null | { trip_status: string; clock: string; latest_eta?: null | { local: string; end_local?: string | null; day?: string }; appointment: null | { status: string; dock: string; local: string; day?: string; at_risk: boolean }; pending: null | { state: string; local: string } };
  case: null | { case_id: string; status: string; due_local: string };
  model: { live_available: boolean };
};
type Trip = { shipment_id: string; order_reference: string; facility_name: string; eligible: boolean; in_yard: boolean; planned_local?: string; dock_type?: string; reefer?: boolean };

const WHO: Record<string, string> = {
  LIVE: "SetuHaul Assistant · live", REPLAY: "Assistant · replay (scripted)", TEMPLATE: "SetuHaul Assistant · fallback",
  DEGRADED: "Assistant unavailable", HUMAN: "SetuHaul coordinator",
};

function status(v: View): { text: string; variant: "confirmed" | "pending" | "escalated" | "coord" | "blocked" | "open" } {
  if (v.case && v.case.status === "IN_PROGRESS") return { text: "Coordinator working on it", variant: "coord" };
  if (v.case && v.case.status !== "RESOLVED") return { text: `With a coordinator · reply by ${v.case.due_local}`, variant: "coord" };
  const p = v.trip?.pending;
  if (p?.state === "AWAITING_WAREHOUSE") return { text: "Awaiting warehouse", variant: "pending" };
  if (p?.state === "HELD") return { text: "Held for you", variant: "pending" };
  const a = v.trip?.appointment;
  if (!a) return { text: "No booking", variant: "blocked" };
  if (a.at_risk) return { text: "Booking at risk", variant: "escalated" };
  return { text: a.status === "CONFIRMED" ? "Confirmed" : pretty(a.status), variant: a.status === "CONFIRMED" ? "confirmed" : "open" };
}

export default function Driver() {
  const [trips, setTrips] = useState<Trip[]>([]);
  const [v, setV] = useState<View | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  async function load() {
    try {
      const t = await api<{ trips: Trip[] }>("/api/driver/trips");
      setTrips(t.trips);
      setV(await api<View>("/api/chat/conversations", { body: {} }));
    } catch (e: any) { setErr(e.message); }
  }
  useEffect(() => { load(); }, []);
  useEffect(() => {
    if (!v) return;
    const t = setInterval(async () => {
      try { setV(await api<View>(`/api/chat/conversations/${v.conversation_id}`)); } catch { /* keep last view */ }
    }, 4000);
    return () => clearInterval(t);
  }, [v?.conversation_id]);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [v?.turns.length]);
  useEffect(() => {      // a slow reply may outlive the request; once the message is stored, clear the box
    const last = v ? [...v.turns].reverse().find((t) => t.role === "DRIVER") : undefined;
    if (last && text.trim() && last.text === text.trim()) { setText(""); setErr(null); }
  }, [v?.turns.length]);

  async function send(e?: FormEvent) {
    e?.preventDefault();
    if (!v || !text.trim() || busy) return;
    setBusy(true); setErr(null);
    try {
      setV(await api<View>(`/api/chat/conversations/${v.conversation_id}/messages`, { body: { text: text.trim() }, idem: idemKey() }));
      setText("");
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  async function pickTrip(shipment_id: string) {
    setBusy(true); setErr(null);
    try {
      // bind the current chat (keeps what the driver already said); start one only if there is none
      setV(v ? await api<View>(`/api/chat/conversations/${v.conversation_id}/actions`, { body: { action: "choose_trip", shipment_id }, idem: idemKey() })
             : await api<View>("/api/chat/conversations", { body: { shipment_id } }));
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  async function act(action: string, option_number?: number) {
    if (!v || busy) return;
    setBusy(true); setErr(null);
    try { setV(await api<View>(`/api/chat/conversations/${v.conversation_id}/actions`, { body: { action, option_number }, idem: idemKey() })); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  if (!v) return <div className="border bg-card p-6 text-center text-sm text-muted-foreground" aria-live="polite">{err ?? "Loading your trip…"}</div>;

  const trip = trips.find((t) => t.shipment_id === v.shipment_id);
  const eligible = trips.filter((t) => t.eligible);
  const lastCard = [...v.turns].reverse().flatMap((t) => [...t.cards].reverse()).find((c) => ["options", "confirmed", "case", "held", "awaiting_warehouse"].includes(c.type));
  const latestOptions = lastCard?.type === "options" ? lastCard : undefined;    // buttons only on a list nothing has superseded
  const handedOff = v.status === "HANDED_OFF";
  const st = status(v);
  const appt = v.trip?.appointment;
  const eta = v.state?.eta ?? v.trip?.latest_eta;          // what the chat recorded, else the latest the backend has

  return (
    <div className="flex flex-1 flex-col gap-4">
      <section className="border bg-card/90 p-5" aria-label="Your trip">
        {trip ? (
          <>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="font-mono text-[10px] uppercase tracking-[0.2em] text-primary">My active load · {trip.order_reference}</div>
                <h1 className="mt-1 text-3xl leading-none">
                  {trip.facility_name.replace("SetuHaul ", "")}
                  {trip.dock_type && <span className="text-muted-foreground"> ({pretty(trip.dock_type)}{trip.reefer && trip.dock_type !== "REEFER" ? " reefer" : ""} bay)</span>}
                </h1>
              </div>
              <Badge variant={st.variant}>{st.text}</Badge>
            </div>
            <div className="mt-3 grid gap-2 text-xs sm:grid-cols-3">
              <div className="rounded-md bg-muted/60 px-3 py-2">
                <div className="text-[10px] uppercase text-muted-foreground">Current appointment</div>
                <div className={cn("mt-0.5 font-mono font-semibold", appt?.at_risk && "text-destructive")}>
                  {v.trip?.pending ? `${pretty(v.trip.pending.state)} · ${v.trip.pending.local}` : appt ? `${appt.dock} · ${appt.local}${appt.day && appt.day !== "today" ? ` ${appt.day}` : ""}` : "None"}
                </div>
              </div>
              <div className="rounded-md bg-muted/60 px-3 py-2">
                <div className="text-[10px] uppercase text-muted-foreground">Planned arrival</div>
                <div className="mt-0.5 font-mono">{trip.planned_local ?? "—"}</div>
              </div>
              <div className="rounded-md bg-muted/60 px-3 py-2">
                <div className="text-[10px] uppercase text-muted-foreground">Latest reported ETA</div>
                <div className="mt-0.5 font-mono font-semibold">{eta ? `${eta.local}${eta.end_local && eta.end_local !== eta.local ? `–${eta.end_local}` : ""}` : "Not reported"}</div>
              </div>
            </div>
          </>
        ) : (
          <>
            <div className="font-mono text-[10px] uppercase tracking-[0.2em] text-primary">{eligible.length} trip{eligible.length === 1 ? "" : "s"} assigned to you</div>
            <h1 className="mt-1 text-3xl leading-none">Which trip is this about?</h1>
            <div className="mt-3 grid gap-2 sm:grid-cols-2">
              {eligible.map((t) => (
                <Button key={t.shipment_id} variant="outline" className="h-auto justify-start py-2.5 text-left" onClick={() => pickTrip(t.shipment_id)} disabled={busy}>
                  <Truck className="text-primary" />
                  <span className="flex flex-col">
                    <span className="font-mono text-xs font-semibold">{t.order_reference}</span>
                    <span className="text-[11px] font-normal text-muted-foreground">{t.facility_name.replace("SetuHaul ", "")}{t.planned_local ? ` · planned ${t.planned_local}` : ""}{t.in_yard ? " · in yard" : ""}</span>
                  </span>
                </Button>
              ))}
              {eligible.length === 0 && <p className="text-sm text-muted-foreground">No open trips. Ask your coordinator if this looks wrong.</p>}
            </div>
          </>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-2 font-mono text-[11px] text-muted-foreground">
          {v.trip?.clock && <><Clock className="h-3.5 w-3.5" /> Facility time {ist(v.trip.clock)}</>}
          {!v.model.live_available && <Badge variant="escalated"><WifiOff className="h-3 w-3" /> assistant offline · buttons still work</Badge>}
        </div>
      </section>

      <section className="flex min-h-[440px] flex-1 flex-col border bg-card/90">
        <ol className="flex-1 space-y-3 overflow-y-auto p-4" aria-live="polite" aria-label="Conversation">
          {v.turns.length === 0 && (
            <li className="py-10 text-center text-sm text-muted-foreground">
              Tell us what's happening, in any language — for example “stuck in traffic, about an hour late” or “टायर पंचर, 1 घंटा लेट”.
            </li>
          )}
          {v.turns.map((t) => {
            const me = t.role === "DRIVER";
            const kind = me ? "me" : t.role === "OPERATIONS" ? "ops" : t.role === "SYSTEM" ? "sys" : "bot";
            return (
              <li key={t.turn_id}
                className={cn("bubble max-w-[88%] rounded-lg p-3.5 text-sm", kind,
                  me ? "ml-auto bg-secondary text-secondary-foreground"
                    : kind === "ops" ? "mr-auto border border-signal-coord-foreground/20 bg-signal-coord text-foreground"
                    : kind === "sys" ? "mr-auto border bg-muted/60 text-foreground"
                    : "mr-auto border bg-card text-foreground")}>
                <div className="mb-1 flex items-center justify-between gap-3 font-mono text-[10px] uppercase text-muted-foreground">
                  <span>{me ? "You" : t.role === "SYSTEM" ? "Notification" : t.role === "OPERATIONS" ? "SetuHaul coordinator" : WHO[t.mode] ?? "Assistant"}</span>
                  <span>{t.at} IST</span>
                </div>
                <p className="pre leading-relaxed"><RichText text={t.text} /></p>
                {t.cards.map((c, i) => <CardView key={i} c={c} latest={c === latestOptions} disabled={busy || handedOff} onChoose={(n) => act("choose", n)} onAct={act} />)}
              </li>
            );
          })}
          <div ref={endRef} />
        </ol>

        {err && <Alert className="mx-3 mb-2">{err}</Alert>}
        <div className="flex gap-2 border-t px-3 pt-3">
          <Button variant="outline" size="sm" className="flex-1" onClick={() => act("show_options")} disabled={busy || handedOff || !v.shipment_id}>
            <ListChecks /> Show options
          </Button>
          <Button variant="outline" size="sm" className="flex-1" onClick={() => act("ask_coordinator")} disabled={busy || handedOff || !v.shipment_id}>
            <Headset /> Ask a coordinator
          </Button>
        </div>
        <form onSubmit={send} className="sticky bottom-0 flex items-end gap-2 bg-card p-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
          <label htmlFor="msg" className="sr-only">Message</label>
          <Textarea id="msg" rows={2} maxLength={500} value={text} className="min-h-[44px] resize-none"
            placeholder={handedOff ? "Your case is with a coordinator — you can still ask about status" : "Type a message"}
            onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
          <Button type="submit" className="h-11" disabled={busy || !text.trim()}><Send /> {busy ? "Sending…" : "Send"}</Button>
        </form>
      </section>
    </div>
  );
}

function CardView({ c, latest, disabled, onChoose, onAct }: { c: Card; latest: boolean; disabled: boolean; onChoose: (n: number) => void; onAct: (a: string) => void }) {
  const box = "mt-3 rounded-md border px-3 py-2 text-xs";
  if (c.type === "options") {
    if (!c.options?.length) return <div className={cn(box, "bg-muted/40")}>No window fits right now.</div>;
    return (
      <div className="mt-3 space-y-2 border-t pt-2.5">
        <div className="font-mono text-[10px] uppercase text-muted-foreground">Available when checked at {c.checked_at} · not reserved until you choose</div>
        <ul className="space-y-1.5">
          {c.options.map((o: any) => (
            <li key={o.n} className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/40 px-3 py-2 text-xs">
              <div className="flex items-center gap-2.5">
                <span className="flex h-6 w-6 items-center justify-center rounded-full bg-primary font-mono text-[11px] text-primary-foreground" aria-hidden>{o.n}</span>
                <div>
                  <div className="font-mono font-semibold">Dock {o.dock} · {o.local}{o.day && o.day !== "today" ? ` · ${o.day}` : ""}
                    {o.plan && <Badge variant="coord" className="ml-1.5 align-middle font-sans" title="Chosen for your truck by the facility's 5-minute plan">facility plan pick</Badge>}</div>
                  {o.needs?.length > 0 && <div className="text-[11px] text-signal-pending-foreground">needs {o.needs.map(pretty).join(", ")}</div>}
                </div>
              </div>
              {latest && (
                <Button size="sm" className="h-7 px-2.5 text-[11px]" onClick={() => onChoose(o.n)} disabled={disabled} aria-label={`Choose option ${o.n}: ${o.dock} ${o.local}`}>
                  <CheckCircle2 className="h-3 w-3" /> Choose
                </Button>
              )}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  if (c.type === "confirmed") return <div className={cn(box, "border-signal-confirmed-foreground/20 bg-signal-confirmed text-signal-confirmed-foreground")}><CheckCircle2 className="mr-1 inline h-3.5 w-3.5" /><strong>Confirmed</strong> · Dock {c.dock} · {c.local}{c.day && c.day !== "today" ? ` ${c.day}` : ""}{c.replaced && <span className="opacity-80"> · replaces {c.replaced}</span>}</div>;
  if (c.type === "awaiting_warehouse") return <div className={cn(box, "border-dashed border-signal-pending-foreground/40 bg-signal-pending text-signal-pending-foreground")}><strong>Awaiting warehouse</strong> · Dock {c.dock} · {c.local} · answer due by {c.expires_local}. Your current booking stays until then.</div>;
  if (c.type === "held") return <div className={cn(box, "border-dashed border-signal-pending-foreground/40 bg-signal-pending text-signal-pending-foreground")}><strong>Held for you</strong> · Dock {c.dock} · {c.local} until {c.expires_local}{c.needs?.length ? ` · needs ${c.needs.map(pretty).join(", ")}` : ""}</div>;
  if (c.type === "case") return <div className={cn(box, "bg-signal-coord text-signal-coord-foreground")}><Headset className="mr-1 inline h-3.5 w-3.5" /><strong>Assigned to a coordinator</strong> · {c.owner_text} · case {c.case_id} · reply by {c.due_local}</div>;
  if (c.type === "refused") return <div className={cn(box, "border-destructive/30 bg-destructive/10 text-destructive")}><strong>Not available</strong> · {c.message}</div>;
  if (c.type === "degraded") return (
    <div className={cn(box, "border-destructive/30 bg-destructive/10 text-destructive")}>
      <strong>Assistant unavailable.</strong> Your trip is saved.
      <div className="mt-2 flex gap-2">
        <Button size="sm" variant="outline" onClick={() => onAct("show_options")} disabled={disabled}><MapPin /> Show options</Button>
        <Button size="sm" variant="outline" onClick={() => onAct("ask_coordinator")} disabled={disabled}><Headset /> Ask a coordinator</Button>
      </div>
    </div>
  );
  return null;
}
