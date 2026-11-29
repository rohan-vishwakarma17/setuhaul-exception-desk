import { FormEvent, useEffect, useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, Clock, FastForward, MessageSquareText, Search, ShieldCheck, Warehouse } from "lucide-react";
import { api, idemKey, session } from "../api";
import { buildCells, DockScheduleBoard, type Cell } from "../components/DockScheduleBoard";
import { Alert, Badge, Button, Eyebrow, Input } from "../components/ui";
import { FACILITIES, isReviewer, useFacility } from "../lib/facility";
import { cn, pretty } from "../lib/utils";

const STATUS_BADGE: Record<string, { v: any; t: string }> = {
  progress: { v: "completed", t: "UNLOADING" }, confirmed: { v: "confirmed", t: "CONFIRMED" }, risk: { v: "escalated", t: "AT RISK" },
  pending: { v: "pending", t: "PENDING" }, quarantined: { v: "blocked", t: "QUARANTINED" }, blocked: { v: "blocked", t: "BLOCKED" },
  past: { v: "blocked", t: "PAST" }, open: { v: "open", t: "OPEN" },
};

export default function ControlTower() {
  const me = session()!.me;
  const [fid] = useFacility();
  const [board, setBoard] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [filter, setFilter] = useState("ALL");
  const [sel, setSel] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => api(`/api/coordinator/facilities/${fid}/board`).then((b) => { setBoard(b); setErr(null); }).catch((e) => setErr(e.message));
  useEffect(() => { setBoard(null); setSel(null); load(); const t = setInterval(load, 8000); return () => clearInterval(t); }, [fid]);

  const cells = useMemo(() => (board ? buildCells(board) : new Map<string, Cell>()), [board]);
  const selected = sel ? cells.get(sel) : undefined;
  useEffect(() => {      // default selection: the first open window from now
    if (!sel && cells.size && board) {
      const now = new Date(board.now).getTime();
      const open = [...cells.values()].filter((c) => c.status === "open").sort((a, b) => a.slot.s_at.localeCompare(b.slot.s_at));
      setSel((open.find((c) => new Date(c.slot.s_at).getTime() >= now) ?? open[0])?.slot.slot_id ?? null);
    }
  }, [cells.size]);

  async function advance(minutes: number) {
    setBusy(true);
    try { await api("/api/demo/clock/advance", { body: { minutes } }); await load(); } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  if (!board) return <p className="text-sm text-muted-foreground" aria-live="polite">{err ?? "Loading the dock board…"}</p>;

  const all = [...cells.values()];
  const confirmed = all.filter((c) => c.status === "confirmed" || c.status === "progress").length;
  const pending = new Set(board.claims.filter((c: any) => c.kind === "HOLD" || c.appt_status === "PENDING_CONFIRMATION").map((c: any) => c.shipment_id)).size;
  const open = all.filter((c) => c.status === "open").length;
  const cases = board.needs_decision.filter((i: any) => i.kind === "CASE").length;
  const atRisk = board.needs_decision.filter((i: any) => i.kind === "AT_RISK").length;
  const ops = board.ops;
  const types = ["ALL", ...new Set<string>(board.docks.map((d: any) => d.dock_type))];

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <Eyebrow>{FACILITIES[fid] ?? fid} · {board.clock_mode === "LIVE" ? "live" : "scenario clock"} · {board.now_local} IST</Eyebrow>
          <h1 className="mt-1 text-4xl leading-none sm:text-5xl">Control Tower</h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {me.role === "DEMO_ADMIN" && board.clock_mode !== "LIVE" && <>
            <Button variant="outline" size="sm" onClick={() => advance(5)} disabled={busy}><FastForward className="h-3.5 w-3.5" /> +5 min</Button>
            <Button variant="outline" size="sm" onClick={() => advance(30)} disabled={busy}><FastForward className="h-3.5 w-3.5" /> +30 min</Button>
          </>}
          <Button size="sm" asChild><a href="#/scheduler"><ShieldCheck className="h-3.5 w-3.5" /> Integrity &amp; scheduler</a></Button>
        </div>
      </header>

      {err && <Alert>{err} — showing the last loaded board.</Alert>}

      <section className="ledger-strip grid grid-cols-2 divide-y lg:grid-cols-4 lg:divide-x lg:divide-y-0">
        <Kpi icon={<CheckCircle2 className="mb-2 h-5 w-5 text-signal-confirmed-foreground" />} label="Booked windows today" value={confirmed} cls="text-signal-confirmed-foreground"
          sub={`${board.in_progress.length} unloading now`} />
        <Kpi icon={<Clock className="mb-2 h-5 w-5 text-signal-pending-foreground" />} label="Holds & pending" value={pending} cls="text-signal-pending-foreground"
          sub={fid === "FAC-GGN-01" ? "warehouse approves ≤ 30 min" : "5-min hold, then commit"} />
        <Kpi icon={<Warehouse className="mb-2 h-5 w-5 text-signal-open" />} label="Open windows left" value={open} cls="text-signal-open"
          sub={`${board.docks.length} bays · from ${board.now_local}`} />
        <Kpi icon={<AlertTriangle className="mb-2 h-5 w-5 text-destructive" />} label="Needs a decision" value={cases + atRisk} cls="text-destructive"
          sub={`${cases} case${cases === 1 ? "" : "s"} · ${atRisk} at risk`} href="#/escalations" />
      </section>

      <div className="flex flex-wrap gap-x-6 gap-y-1 border-l-2 border-primary bg-card/60 px-4 py-2 font-mono text-[11px] text-muted-foreground" role="status">
        <span>Last facility batch: {ops?.last_batch ? `${ops.last_batch.window_start} window · ${ops.last_batch.trigger_events} events` : "none yet"}</span>
        <span className={cn(ops?.overdue_min && "text-destructive")}>Pending jobs: {ops?.pending_jobs ?? 0}{ops?.overdue_min ? ` (overdue ${ops.overdue_min} min)` : ""}</span>
        <span className={cn(ops?.outbox_failed && "text-destructive")}>Failed deliveries: {ops?.outbox_failed ?? 0}</span>
        {board.proposals_window && <span>Batch proposals from {board.proposals_window}: {board.proposals.length}</span>}
      </div>

      <section className="grid gap-6 xl:grid-cols-[1fr_380px]">
        <div className="min-w-0 space-y-3">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold">Dock schedule</h2>
              <p className="mt-0.5 text-xs text-muted-foreground">Published windows today · every cell is live from the booking database</p>
            </div>
            <div className="flex items-center border bg-card">
              {types.map((t) => (
                <button key={t} type="button" onClick={() => setFilter(t)}
                  className={filter === t ? "cursor-pointer bg-primary px-3 py-1.5 font-mono text-[11px] font-semibold text-primary-foreground"
                    : "cursor-pointer px-3 py-1.5 font-mono text-[11px] text-muted-foreground transition-colors hover:text-foreground"}>
                  {t === "ALL" ? "All" : pretty(t)}
                </button>
              ))}
            </div>
          </div>
          <DockScheduleBoard board={board} cells={cells} filter={filter} selected={sel} onSelect={setSel} facilityName={FACILITIES[fid] ?? fid} />
        </div>
        {selected && <Inspector key={selected.slot.slot_id} cell={selected} fid={fid} onBooked={load} openCases={cases} />}
      </section>
    </div>
  );
}

function Kpi({ icon, label, value, sub, cls, href }: { icon: React.ReactNode; label: string; value: number; sub: string; cls: string; href?: string }) {
  const body = (
    <>
      <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">{icon}{label}</div>
      <div className="mt-1.5 flex items-baseline gap-2.5">
        <span className={cn("font-display text-4xl font-semibold tabular-nums", cls)}>{value}</span>
        <span className="font-mono text-[11px] text-muted-foreground">{sub}</span>
      </div>
    </>
  );
  return href ? <a href={href} className="px-4 py-4 transition-colors hover:bg-muted/40 sm:px-5">{body}</a> : <div className="px-4 py-4 sm:px-5">{body}</div>;
}

function Inspector({ cell, fid, onBooked, openCases }: { cell: Cell; fid: string; onBooked: () => void; openCases: number }) {
  const { slot, dock, claim, outage, proposal } = cell;
  const [sid, setSid] = useState(proposal?.shipment_id ?? "");
  const [ships, setShips] = useState<any[]>([]);
  const [check, setCheck] = useState<any>(null);
  const [result, setResult] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const b = STATUS_BADGE[cell.status];
  const bookable = cell.status === "open";
  const ro = isReviewer();

  useEffect(() => {
    if (!bookable) return;
    api(`/api/admin/facilities/${fid}/shipments`).then((r) => setShips((r.shipments ?? r).filter((s: any) => !["CANCELLED", "COMPLETED"].includes(s.current_status)))).catch(() => {});
  }, [fid, bookable]);

  async function runCheck(e?: FormEvent) {
    e?.preventDefault();
    if (!sid.trim()) return;
    setBusy(true); setErr(null); setResult(null);
    try { setCheck(await api(`/api/coordinator/facilities/${fid}/slots/${slot.slot_id}/check`, { body: { shipment_id: sid.trim() } })); }
    catch (e: any) { setErr(e.message); setCheck(null); } finally { setBusy(false); }
  }

  async function book() {
    if (!check?.quote_id) return;
    setBusy(true); setErr(null);
    try { setResult(await api(`/api/driver/quotes/${check.quote_id}/select`, { body: { commit: true }, idem: idemKey() })); onBooked(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }

  return (
    <aside className="flex flex-col border border-t-2 border-t-primary bg-card">
      <div className="border-b px-5 py-4">
        <div className="flex items-center justify-between gap-2">
          <span className="font-mono text-[11px] text-primary">{slot.slot_id}</span>
          <Badge variant={b.v}>{b.t}</Badge>
        </div>
        <h3 className="mt-1.5 font-display text-2xl leading-tight">Dock {dock.dock_code} · {slot.s}–{slot.e}</h3>
        <div className="mt-1 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">
          {pretty(dock.dock_type)} bay · vehicles ≤ {dock.max_vehicle_weight_kg.toLocaleString()} kg
        </div>
      </div>

      <div className="flex-1 space-y-5 px-5 py-4">
        <dl className="space-y-2.5 text-xs">
          <Row k="Shipment" v={claim?.shipment_id ? `${claim.shipment_id}${claim.order_reference ? ` · ${claim.order_reference}` : ""}` : "Unassigned"} mono />
          <Row k="Driver" v={claim?.driver_name ?? "—"} />
          {claim && <Row k="Booking" v={`${claim.kind === "HOLD" ? `hold · ${pretty(claim.hold_state)}` : pretty(claim.appt_status)} · ${claim.s}–${claim.e}${claim.priority_code ? ` · ${claim.priority_code}` : ""}`} />}
          {claim?.at_risk_reason && <Row k="At risk" v={claim.at_risk_reason} danger />}
          <Row k="Facility event" v={outage ? `${pretty(outage.kind)} ${outage.s}–${outage.e}: ${outage.reason}` : slot.status !== "OPEN" ? `${pretty(slot.status)}${slot.block_reason ? `: ${slot.block_reason}` : ""}` : "Normal operating capacity"} />
          {proposal && <Row k="Batch proposal" v={`${proposal.shipment_id} · ${proposal.reason_codes.join(", ")} (not booked)`} />}
        </dl>

        {bookable ? (
          <div className="space-y-2.5 border-t pt-4">
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Feasibility check · same rules as the commit</div>
            <form onSubmit={runCheck} className="flex gap-2">
              <Input list="tower-ships" value={sid} onChange={(e) => { setSid(e.target.value); setCheck(null); setResult(null); }}
                placeholder="Shipment ID (e.g. SHP1012)" aria-label="Shipment ID" className="font-mono text-xs" />
              <datalist id="tower-ships">
                {ships.map((s) => <option key={s.shipment_id} value={s.shipment_id}>{s.order_reference} · {s.driver_name ?? s.driver_id} · {pretty(s.required_dock_type)}</option>)}
              </datalist>
              <Button type="submit" size="sm" variant="secondary" className="h-9" disabled={busy || !sid.trim() || ro} title={ro ? "Read-only reviewer access" : undefined}><Search className="h-3.5 w-3.5" /> Check</Button>
            </form>
            {err && <Alert>{err}</Alert>}
            {check && (
              <div className="border bg-background/60 p-3 text-xs">
                <div className={cn("font-mono text-[11px] font-semibold", check.committable ? "text-signal-open" : check.showable ? "text-signal-pending-foreground" : "text-destructive")}>
                  {check.committable ? "FEASIBLE · SAFE TO BOOK" : check.showable ? "FEASIBLE · NEEDS " + check.rules.filter((r: any) => r.status === "UNRESOLVED").map((r: any) => pretty(r.code)).join(", ").toUpperCase()
                    : "INFEASIBLE · BLOCKED BY RULES"}
                </div>
                <ul className="mt-2 space-y-1">
                  {check.rules.map((r: any) => (
                    <li key={r.code} className="flex gap-2 text-[11px]">
                      <span className={cn("w-[74px] shrink-0 font-mono font-semibold", r.status === "PASS" ? "text-signal-open" : r.status === "FAIL" ? "text-destructive" : "text-signal-pending-foreground")}>{r.status}</span>
                      <span><span className="font-medium">{pretty(r.code)}</span> <span className="text-muted-foreground">— {r.detail}</span></span>
                    </li>
                  ))}
                </ul>
                {check.quote_id && !result && (
                  <Button size="sm" className="mt-3 w-full" onClick={book} disabled={busy}>
                    <CheckCircle2 className="h-3.5 w-3.5" /> {check.committable ? `Book ${check.shipment_id} here` : `Request ${check.shipment_id} here`}
                  </Button>
                )}
                {result && (
                  <Alert kind={result.outcome === "REFUSED" ? "error" : "ok"} className="mt-3">
                    <strong>{pretty(result.outcome)}</strong>{result.message ? ` — ${result.message}` : ""}
                    {result.next_option && <> Next option: {result.next_option.dock} {result.next_option.local}.</>}
                    {result.outcome !== "REFUSED" && " The driver's chat is notified by the backend."}
                  </Alert>
                )}
              </div>
            )}
          </div>
        ) : (
          <p className="border-t pt-4 text-xs text-muted-foreground">
            {cell.status === "past" ? "This window has passed." : claim ? "Occupied. Rebooking happens from the driver's chat or an exception case — confirmed trucks are never displaced automatically." : "Not bookable while blocked."}
          </p>
        )}
      </div>

      <div className="grid grid-cols-2 divide-x border-t text-xs">
        <a href="#/conversations" className="flex items-center justify-center gap-1.5 py-3 text-muted-foreground transition-colors hover:bg-muted/40 hover:text-foreground">
          <MessageSquareText className="h-3.5 w-3.5" /> Driver chats
        </a>
        <a href="#/escalations" className="flex items-center justify-center gap-1.5 py-3 text-muted-foreground transition-colors hover:bg-muted/40 hover:text-foreground">
          <AlertTriangle className="h-3.5 w-3.5" /> Exceptions ({openCases})
        </a>
      </div>
    </aside>
  );
}

function Row({ k, v, mono, danger }: { k: string; v: string; mono?: boolean; danger?: boolean }) {
  return (
    <div className="flex justify-between gap-3 border-b border-border/50 pb-2">
      <dt className="shrink-0 font-mono uppercase text-muted-foreground">{k}</dt>
      <dd className={cn("text-right", mono && "font-mono font-semibold", danger && "text-destructive")}>{v}</dd>
    </div>
  );
}
