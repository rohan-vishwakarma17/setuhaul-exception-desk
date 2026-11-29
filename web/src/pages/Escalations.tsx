import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Hand, Send, UserX } from "lucide-react";
import RichText from "../components/RichText";
import { api } from "../api";
import { Alert, Badge, Button, Eyebrow, Input, Textarea } from "../components/ui";
import { FACILITIES, isReviewer, useFacility } from "../lib/facility";
import { cn, pretty } from "../lib/utils";

type Filter = "open" | "all" | "resolved";

export default function Escalations() {
  const [fid] = useFacility();
  const [cases, setCases] = useState<any[] | null>(null);
  const [watch, setWatch] = useState<any[]>([]);
  const [filter, setFilter] = useState<Filter>("open");
  const [openId, setOpenId] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = async () => {
    try {
      const [c, b] = await Promise.all([api(`/api/coordinator/facilities/${fid}/cases`), api(`/api/coordinator/facilities/${fid}/board`)]);
      setCases(c.cases); setWatch(b.needs_decision.filter((i: any) => i.kind !== "CASE")); setErr(null);
    } catch (e: any) { setErr(e.message); }
  };
  useEffect(() => { setCases(null); load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [fid]);

  const list = (cases ?? []).filter((c) => filter === "all" || (filter === "open" ? c.status !== "RESOLVED" : c.status === "RESOLVED"));
  const nOpen = (cases ?? []).filter((c) => c.status !== "RESOLVED").length;

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-3 border-b pb-5 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <Eyebrow>Fail safely · {FACILITIES[fid] ?? fid}</Eyebrow>
          <h1 className="mt-1 text-4xl leading-none sm:text-5xl">Exceptions</h1>
        </div>
        <div className="flex border bg-card">
          {(["open", "all", "resolved"] as const).map((t) => (
            <button key={t} type="button" onClick={() => setFilter(t)}
              className={filter === t ? "cursor-pointer bg-primary px-3.5 py-1.5 font-mono text-[11px] font-semibold text-primary-foreground"
                : "cursor-pointer px-3.5 py-1.5 font-mono text-[11px] text-muted-foreground hover:text-foreground"}>
              {t === "open" ? `Open (${nOpen})` : t === "all" ? `All (${cases?.length ?? 0})` : "Resolved"}
            </button>
          ))}
        </div>
      </header>

      <div className="border-l-2 border-primary bg-card/60 px-4 py-3 text-xs text-muted-foreground">
        <strong className="font-mono uppercase tracking-wider text-foreground">Human takeover triggers · </strong>
        no safe window for the truck, driver asks for a person, unresponsive driver after two reminders, suspected no-show,
        emergencies. Each case has an owner and a due time; displacing a confirmed truck is never automatic.
      </div>

      {err && <Alert>{err}</Alert>}

      {watch.length > 0 && (
        <section className="border bg-card/80">
          <div className="border-b px-5 py-2.5 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Watching — no case yet</div>
          <ul className="divide-y">
            {watch.map((i) => (
              <li key={i.hold_id ?? i.appointment_id} className="flex flex-wrap items-center gap-2 px-5 py-2.5 text-xs">
                {i.kind === "AWAITING_WAREHOUSE"
                  ? <><Badge variant="pending">Awaiting warehouse</Badge><span className="font-mono font-semibold">{i.shipment_id}</span><span className="text-muted-foreground">{i.dock} {i.start_local} · expires {i.expires_local}</span></>
                  : <><Badge variant="escalated">At risk</Badge><span className="font-mono font-semibold">{i.shipment_id}</span><span className="text-muted-foreground">{i.priority_code ?? i.priority} · {i.dock_code} {i.start_local} · {i.at_risk_reason ?? i.quarantine_reason}</span></>}
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="divide-y border bg-card/80">
        {cases === null && <p className="p-6 text-sm text-muted-foreground">Loading cases…</p>}
        {list.map((c) => <CaseRow key={c.case_id} c={c} open={openId === c.case_id} onToggle={() => setOpenId(openId === c.case_id ? null : c.case_id)} onChanged={load} />)}
        {cases !== null && list.length === 0 && (
          <div className="flex items-center gap-2 p-6 text-sm text-muted-foreground">
            <AlertTriangle className="h-4 w-4" /> {filter === "open" ? "Nothing waiting. New exceptions appear here first." : "No cases match this filter."}
          </div>
        )}
      </div>
    </div>
  );
}

function CaseRow({ c, open, onToggle, onChanged }: { c: any; open: boolean; onToggle: () => void; onChanged: () => void }) {
  const badge = c.status === "RESOLVED" ? <Badge variant="open">Resolved</Badge>
    : c.overdue ? <Badge variant="escalated">Overdue</Badge>
    : c.status === "IN_PROGRESS" ? <Badge variant="coord">In progress</Badge> : <Badge variant="escalated">Awaiting coordinator</Badge>;
  return (
    <article className="p-5 sm:p-6">
      <button type="button" onClick={onToggle} className="flex w-full cursor-pointer items-start justify-between gap-3 text-left" aria-expanded={open}>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs font-semibold text-primary">{c.case_id}</span>
            {badge}
            <Badge variant="outline">{pretty(c.trigger)}</Badge>
            <span className="font-mono text-xs text-muted-foreground">{c.shipment_id} · {c.priority} · opened {c.opened_local}{c.opened_day !== "today" ? ` ${c.opened_day}` : ""}</span>
          </div>
          <h2 className="mt-2 text-base font-semibold sm:text-lg">{c.reason}</h2>
          <p className="mt-1 text-xs text-muted-foreground">
            {c.status === "RESOLVED" ? <>Outcome: {c.outcome}</> : <>Next: {c.next_action} · due {c.due_local}{c.due_day !== "today" ? ` ${c.due_day}` : ""} · notification {pretty(c.notification)}</>}
          </p>
        </div>
        {open ? <ChevronDown className="mt-1 h-4 w-4 shrink-0" /> : <ChevronRight className="mt-1 h-4 w-4 shrink-0" />}
      </button>
      {open && <CaseDetail id={c.case_id} onChanged={onChanged} />}
    </article>
  );
}

function CaseDetail({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [d, setD] = useState<any>(null);
  const [msg, setMsg] = useState("");
  const [outcome, setOutcome] = useState("");
  const [note, setNote] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const get = () => api(`/api/coordinator/cases/${id}`).then(setD).catch((e) => setNote({ kind: "error", text: e.message }));
  useEffect(() => { get(); }, [id]);

  async function act(path: string, body: any, ok: string) {
    setBusy(true); setNote(null);
    try { await api(path, { body }); setNote({ kind: "ok", text: ok }); await get(); onChanged(); }
    catch (e: any) { setNote({ kind: "error", text: e.message }); } finally { setBusy(false); }
  }

  if (!d) return <p className="mt-4 text-xs text-muted-foreground">{note?.text ?? "Loading evidence…"}</p>;
  const s = d.shipment, k = d.case;
  const resolved = k.status === "RESOLVED";

  return (
    <div className="mt-4 space-y-4">
      <div className="grid gap-3 text-xs md:grid-cols-2">
        <div className="rounded-md bg-muted/50 p-3">
          <div className="font-semibold">System feasibility proof</div>
          {d.rejected_options.length === 0 ? <p className="mt-1 text-muted-foreground">No rejected windows recorded for this case.</p> : (
            <ul className="mt-1 space-y-1 text-muted-foreground">
              {d.rejected_options.map((b: any, i: number) => <li key={i}>{b.dock && b.dock !== "-" && <><span className="font-mono font-semibold text-foreground">{b.dock} {b.local}</span>: </>}{b.reasons.map(pretty).join(", ")}{b.detail ? ` — ${b.detail}` : ""}</li>)}
            </ul>
          )}
        </div>
        <div className="rounded-md bg-muted/50 p-3">
          <div className="font-semibold">Load &amp; constraints</div>
          <p className="mt-1 leading-relaxed text-muted-foreground">
            {s.priority_code} · {pretty(s.required_dock_type)}{s.temperature_control_required && s.required_dock_type !== "REEFER" ? " reefer" : ""} · {s.load_weight_kg.toLocaleString()} kg · {s.expected_unload_min} min unload.
            {" "}Driver limits: {d.driver_constraints ? Object.entries(d.driver_constraints).filter(([, v]) => v).map(([k2, v]) => `${pretty(k2)} ${String(v).length > 20 ? new Date(String(v)).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" }) : v}`).join(" · ") || "none" : "none stated"}.
          </p>
        </div>
      </div>

      <div className="grid gap-3 text-xs lg:grid-cols-2">
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">ETA provenance</div>
          <table className="w-full border text-[11px]">
            <thead className="bg-secondary/60 text-left font-mono text-[10px] uppercase text-muted-foreground"><tr><th className="px-2 py-1">Source</th><th className="px-2 py-1">ETA</th><th className="px-2 py-1">Conf.</th><th className="px-2 py-1">Recorded</th></tr></thead>
            <tbody>{d.eta_provenance.map((e: any) => <tr key={e.eta_event_id} className="border-t"><td className="px-2 py-1">{e.source_kind}</td><td className="px-2 py-1 font-mono">{e.eta_start}{e.eta_end && e.eta_end !== e.eta_start ? `–${e.eta_end}` : ""}</td><td className="px-2 py-1">{e.confidence}</td><td className="px-2 py-1 font-mono">{e.recorded_ts}</td></tr>)}</tbody>
          </table>
        </div>
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Bookings</div>
          <ul className="space-y-1">
            {d.appointments.map((a: any) => (
              <li key={a.appointment_id} className={cn("rounded border px-2 py-1", a.is_current && "border-primary/40 bg-accent/40")}>
                <span className="font-mono">{a.appointment_id}</span> · {a.dock_code} {a.local} · {pretty(a.status)}{a.is_current ? " (current)" : ""}{a.at_risk_reason ? <span className="text-destructive"> · at risk: {a.at_risk_reason}</span> : null}
              </li>
            ))}
          </ul>
        </div>
      </div>

      {d.conversation?.length > 0 && (
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Driver conversation</div>
          <ol className="max-h-64 space-y-1.5 overflow-y-auto rounded-md border bg-background/60 p-3 text-xs">
            {d.conversation.map((t: any) => (
              <li key={t.turn_id}><span className="font-mono text-[10px] text-muted-foreground">{t.at} {t.role.toLowerCase()}{t.mode && t.role === "ASSISTANT" ? ` (${t.mode.toLowerCase()})` : ""}:</span> <RichText text={t.text} /></li>
            ))}
          </ol>
        </div>
      )}

      {note && <Alert kind={note.kind}>{note.text}</Alert>}

      {!resolved && isReviewer() && <p className="border-t pt-3 text-xs text-muted-foreground">Coordinator actions (take over, message, resolve) are hidden for read-only reviewers.</p>}
      {!resolved && !isReviewer() && (
        <div className="space-y-3 border-t pt-4">
          <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={() => act(`/api/coordinator/cases/${id}/take-over`, {}, "You now own this case; the driver has been told.")} disabled={busy || k.status !== "OPEN"}>
              <Hand className="h-3.5 w-3.5" /> Take over
            </Button>
            {k.trigger === "NO_SHOW_SUSPECTED" && (
              <Button size="sm" variant="destructive" onClick={() => act(`/api/coordinator/cases/${id}/confirm-no-show`, {}, "No-show confirmed; the dock is released and the driver told.")} disabled={busy}
                title="Marks the booking NO_SHOW and frees its dock. If the truck has arrived, resolve the case instead.">
                <UserX className="h-3.5 w-3.5" /> Confirm no-show
              </Button>
            )}
          </div>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Textarea rows={2} maxLength={500} placeholder="Message to the driver (appears in their chat)" value={msg} onChange={(e) => setMsg(e.target.value)} aria-label={`Message to driver for ${id}`} />
            <Button size="sm" variant="secondary" className="sm:h-auto" onClick={async () => { await act(`/api/coordinator/cases/${id}/message`, { text: msg }, "Message sent to the driver's chat."); setMsg(""); }} disabled={busy || !msg.trim()}>
              <Send className="h-3.5 w-3.5" /> Send to driver
            </Button>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Input placeholder="Decision / outcome (closes the case)" value={outcome} onChange={(e) => setOutcome(e.target.value)} aria-label={`Outcome for ${id}`} />
            <Button size="sm" variant="outline" className="h-9" onClick={() => act(`/api/coordinator/cases/${id}/resolve`, { text: outcome }, "Case resolved.")} disabled={busy || outcome.trim().length < 3}>
              <CheckCircle2 className="h-3.5 w-3.5" /> Resolve
            </Button>
          </div>
        </div>
      )}

      <details className="text-xs">
        <summary className="cursor-pointer font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Audit trail ({d.audit.length})</summary>
        <ol className="mt-2 space-y-0.5">{d.audit.map((a: any, i: number) => <li key={i}><span className="font-mono text-muted-foreground">{a.at}</span> {a.actor} · {a.action} · {a.outcome}</li>)}</ol>
      </details>
    </div>
  );
}
