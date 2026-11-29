import { FormEvent, useEffect, useRef, useState } from "react";
import RichText from "../components/RichText";
import { api, idemKey } from "../api";

type Card = { type: string; [k: string]: any };
type Turn = { turn_id: number; role: string; text: string; mode: string; model: string | null; cards: Card[]; guard: string | null; at: string };
type View = {
  conversation_id: string; status: string; shipment_id: string | null; turns: Turn[];
  trip: null | { trip_status: string; clock: string; appointment: any; pending: any };
  case: null | { case_id: string; status: string; owner_role: string; due_local: string };
  model: { live_available: boolean; model: string | null };
};

const MODE_LABEL: Record<string, string> = {
  LIVE: "Assistant (live model)", REPLAY: "Assistant (replay — scripted)", TEMPLATE: "Assistant (template)",
  DEGRADED: "Assistant unavailable", HUMAN: "SetuHaul coordinator",
};

function StatusPill({ v }: { v: View }) {
  if (v.case && v.case.status === "IN_PROGRESS") return <span className="pill pill-coord">A coordinator is working on this</span>;
  if (v.case && v.case.status !== "RESOLVED") return <span className="pill pill-coord">Assigned to a coordinator · reply by {v.case.due_local}</span>;
  const p = v.trip?.pending;
  if (p?.state === "AWAITING_WAREHOUSE") return <span className="pill pill-wait">Awaiting warehouse · {p.local}</span>;
  if (p?.state === "HELD") return <span className="pill pill-wait">Held for you · {p.local}</span>;
  const a = v.trip?.appointment;
  if (!a) return <span className="pill">No booking</span>;
  if (a.at_risk) return <span className="pill pill-risk">At risk · {a.dock} {a.local}</span>;
  return <span className="pill pill-ok">{a.status === "CONFIRMED" ? "Confirmed" : a.status} · {a.dock} {a.local}{a.day && a.day !== "today" ? ` ${a.day}` : ""}</span>;
}

export default function Driver() {
  const [trips, setTrips] = useState<any[]>([]);
  const [v, setV] = useState<View | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  async function load() {
    try {
      const t = await api<{ trips: any[] }>("/api/driver/trips");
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
    }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  async function act(action: string, option_number?: number) {
    if (!v || busy) return;
    setBusy(true); setErr(null);
    try { setV(await api<View>(`/api/chat/conversations/${v.conversation_id}/actions`, { body: { action, option_number }, idem: idemKey() })); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  if (!v) return <div className="driver"><p className="muted" aria-live="polite">{err ?? "Loading your trip…"}</p></div>;
  const trip = trips.find((t) => t.shipment_id === v.shipment_id);
  const lastCard = [...v.turns].reverse().flatMap((t) => [...t.cards].reverse()).find((c) => ["options", "confirmed", "case", "awaiting_warehouse"].includes(c.type));
  const latestOptions = lastCard?.type === "options" ? lastCard : undefined;   // buttons only on a list nothing has superseded
  const handedOff = v.status === "HANDED_OFF";

  return (
    <div className="driver">
      <section className="trip-card" aria-label="Your trip">
        {trip ? (
          <>
            <div className="trip-line"><strong>{trip.order_reference}</strong><span className="muted">{trip.facility_name}</span></div>
            <StatusPill v={v} />
          </>
        ) : (
          <>
            <div className="trip-line"><strong>{trips.filter((t) => t.eligible).length} trips today</strong><span className="muted">Which one is this about?</span></div>
            <div className="row">
              {trips.filter((t) => t.eligible).map((t) => (
                <button key={t.shipment_id} className="ghost" onClick={() => pickTrip(t.shipment_id)} disabled={busy}>
                  {t.order_reference} · {t.facility_name.replace("SetuHaul ", "")}{t.in_yard ? " (in yard)" : ""}
                </button>
              ))}
            </div>
          </>
        )}
        <div className="clock muted">Facility time {v.trip?.clock ? new Date(v.trip.clock).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" }) : "—"}
          {!v.model.live_available && <span className="tag">assistant offline</span>}</div>
      </section>

      <ol className="chat" aria-live="polite" aria-label="Conversation">
        {v.turns.length === 0 && <li className="empty muted">Tell us what's happening — for example “stuck in traffic, about an hour late”.</li>}
        {v.turns.map((t) => (
          <li key={t.turn_id} className={`bubble ${t.role === "DRIVER" ? "me" : t.role === "OPERATIONS" ? "ops" : t.role === "SYSTEM" ? "sys" : "bot"}`}>
            {t.role !== "DRIVER" && <span className="who-label">{t.role === "SYSTEM" ? "Notification" : MODE_LABEL[t.mode] ?? t.mode}</span>}
            <p className="pre"><RichText text={t.text} /></p>
            {t.cards.map((c, i) => <CardView key={i} c={c} latest={c === latestOptions} disabled={busy || handedOff} onChoose={(n) => act("choose", n)} onAct={act} />)}
            <span className="at">{t.at}</span>
          </li>
        ))}
        <div ref={endRef} />
      </ol>

      {err && <p className="error" role="alert">{err}</p>}
      <div className="quick">
        <button onClick={() => act("show_options")} disabled={busy || handedOff || !v.shipment_id}>Show options</button>
        <button onClick={() => act("ask_coordinator")} disabled={busy || handedOff || !v.shipment_id}>Ask a coordinator</button>
      </div>
      <form className="composer" onSubmit={send}>
        <label htmlFor="msg" className="sr-only">Message</label>
        <textarea id="msg" rows={2} maxLength={500} value={text} placeholder={handedOff ? "Your case is with a coordinator — you can still ask about status" : "Type a message"}
          onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) send(); }} />
        <button type="submit" disabled={busy || !text.trim()}>{busy ? "Sending…" : "Send"}</button>
      </form>
    </div>
  );
}

function CardView({ c, latest, disabled, onChoose, onAct }: { c: Card; latest: boolean; disabled: boolean; onChoose: (n: number) => void; onAct: (a: string) => void }) {
  if (c.type === "options") {
    if (!c.options.length) return <div className="card card-none">No window fits right now.</div>;
    return (
      <div className="card">
        <div className="card-head">Available when checked at {c.checked_at} · not reserved until you choose</div>
        <ul className="options">
          {c.options.map((o: any) => (
            <li key={o.n} className="option">
              <span className="opt-n" aria-hidden>{o.n}</span>
              <span className="opt-main"><strong>{o.dock}</strong> {o.local}{o.day && o.day !== "today" ? ` · ${o.day}` : ""}{o.needs?.length ? <em className="needs"> · needs {o.needs.join(", ").toLowerCase().replace(/_/g, " ")}</em> : null}</span>
              {latest && <button onClick={() => onChoose(o.n)} disabled={disabled} aria-label={`Choose option ${o.n}: ${o.dock} ${o.local}`}>Choose</button>}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  if (c.type === "confirmed") return <div className="card card-ok"><strong>Confirmed</strong> · {c.dock} {c.local}{c.replaced && <span className="muted"> · replaces {c.replaced}</span>}</div>;
  if (c.type === "awaiting_warehouse") return <div className="card card-wait"><strong>Awaiting warehouse</strong> · {c.dock} {c.local} · answer due by {c.expires_local}. Your current booking stays until then.</div>;
  if (c.type === "held") return <div className="card card-wait"><strong>Held for you</strong> · {c.dock} {c.local} until {c.expires_local}{c.needs?.length ? ` · needs ${c.needs.join(", ").toLowerCase()}` : ""}</div>;
  if (c.type === "case") return <div className="card card-coord"><strong>Assigned to a coordinator</strong> · {c.owner_text} · case {c.case_id} · reply by {c.due_local}</div>;
  if (c.type === "refused") return <div className="card card-risk"><strong>Not available</strong> · {c.message}</div>;
  if (c.type === "degraded") return (
    <div className="card card-risk"><strong>Assistant unavailable.</strong> Your trip is saved.
      <div className="row"><button onClick={() => onAct("show_options")} disabled={disabled}>Show options</button><button onClick={() => onAct("ask_coordinator")} disabled={disabled}>Ask a coordinator</button></div>
    </div>
  );
  return null;
}
