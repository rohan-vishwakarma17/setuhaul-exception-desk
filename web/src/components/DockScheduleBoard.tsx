import { useState } from "react";
import { Snowflake, Truck, Weight } from "lucide-react";
import { cn, pretty } from "../lib/utils";

export type CellStatus = "progress" | "confirmed" | "risk" | "pending" | "quarantined" | "blocked" | "past" | "open";

export type Cell = {
  slot: any; dock: any; status: CellStatus; label: string; title: string;
  claim?: any; outage?: any; proposal?: any;
};

const overlap = (a0: number, a1: number, b0: number, b1: number) => a0 < b1 && b0 < a1;
const t = (iso?: string) => (iso ? new Date(iso).getTime() : NaN);

/** Turn the live board (slots, claims, outages, proposals) into one cell per published window. */
export function buildCells(board: any): Map<string, Cell> {
  const now = t(board.now);
  const cells = new Map<string, Cell>();
  for (const s of board.slots ?? []) {
    const dock = board.docks.find((d: any) => d.dock_id === s.dock_id);
    if (!dock) continue;
    const s0 = t(s.s_at), s1 = t(s.e_at);
    const claim = board.claims.find((c: any) => c.dock_id === s.dock_id && overlap(s0, s1, t(c.s_at), t(c.e_at)));
    const outage = board.outages.find((o: any) => o.dock_id === s.dock_id && overlap(s0, s1, t(o.s_at), t(o.e_at)));
    const proposal = board.proposals.find((p: any) => p.dock === dock.dock_code && p.local.split("–")[0] === s.s);
    let status: CellStatus = "open";
    if (claim) {
      status = claim.state === "QUARANTINED" ? "quarantined"
        : claim.kind === "HOLD" || claim.appt_status === "PENDING_CONFIRMATION" ? "pending"
        : claim.appt_status === "IN_PROGRESS" ? "progress"
        : claim.at_risk_reason ? "risk" : "confirmed";
    } else if (outage || s.status !== "OPEN") status = "blocked";
    else if (s1 <= now) status = "past";
    const label = claim?.shipment_id ? claim.shipment_id.replace(/^SHP/, "") : status === "open" ? (proposal ? "?" : "+") : "";
    const what = claim ? `${claim.shipment_id} · ${claim.kind === "HOLD" ? pretty(claim.hold_state ?? "hold") : pretty(claim.appt_status)}`
      : outage ? `${pretty(outage.kind)}: ${outage.reason}` : s.status !== "OPEN" ? pretty(s.status) : status === "past" ? "past" : "open";
    cells.set(s.slot_id, { slot: s, dock, status, label, claim, outage, proposal, title: `${dock.dock_code} · ${s.s}–${s.e} · ${what}` });
  }
  return cells;
}

function cellClass(c: Cell, selected: boolean) {
  const base = "relative flex h-12 min-w-0 flex-col items-center justify-center rounded-sm border p-0 font-mono text-[11px] transition-all duration-150 hover:-translate-y-0.5 cursor-pointer select-none";
  const ring = selected ? "slot-backlit z-10 -translate-y-0.5" : "";
  switch (c.status) {
    case "progress": return cn(base, "border-signal-completed bg-signal-completed font-semibold text-signal-completed-foreground", ring);
    case "confirmed": return cn(base, "border-signal-confirmed bg-signal-confirmed font-semibold text-signal-confirmed-foreground", ring);
    case "risk": return cn(base, "border-destructive/50 bg-destructive/12 font-semibold text-destructive", ring);
    case "pending": return cn(base, "border-dashed border-signal-pending-foreground/50 bg-signal-pending font-semibold text-signal-pending-foreground", ring);
    case "quarantined": return cn(base, "border-muted-foreground/40 bg-muted font-medium text-muted-foreground", ring);
    case "blocked": return cn(base, "hatch-blocked border-border text-signal-blocked-foreground", ring);
    case "past": return cn(base, "border-border/50 bg-muted/40 text-muted-foreground/40", ring);
    default: return cn(base, "border-border/70 bg-card text-signal-open/70 hover:border-signal-open hover:bg-accent hover:text-signal-open", ring);
  }
}

export function DockScheduleBoard({ board, cells, filter, selected, onSelect, facilityName }: {
  board: any; cells: Map<string, Cell>; filter: string; selected: string | null; onSelect: (id: string) => void; facilityName: string;
}) {
  const [hover, setHover] = useState<Cell | null>(null);
  const docks = board.docks.filter((d: any) => filter === "ALL" || d.dock_type === filter);
  const starts: string[] = [...new Set<string>((board.slots ?? []).map((s: any) => s.s))].sort();
  const byKey = new Map<string, Cell>();
  for (const c of cells.values()) byKey.set(`${c.dock.dock_id}|${c.slot.s}`, c);
  const cols = `100px repeat(${Math.max(starts.length, 1)}, minmax(38px, 1fr))`;
  const nowIdx = starts.findIndex((s) => s > board.now_local) - 1;

  return (
    <div className="overflow-x-auto border bg-card">
      <div style={{ minWidth: 100 + starts.length * 42 }}>
        <div className="flex min-h-10 items-center justify-between gap-4 border-b bg-secondary/50 px-4 py-2 text-xs">
          <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">{facilityName} · today</span>
          <span className="truncate font-mono text-[11px] text-foreground" aria-live="polite">
            {hover ? hover.title : board.docks.map((d: any) => `${d.dock_code} ${pretty(d.dock_type)}`).join(" · ")}
          </span>
        </div>
        <div className="p-4">
          {starts.length === 0 ? <p className="text-sm text-muted-foreground">No published windows for today at this facility.</p> : (
            <>
              <div className="grid gap-1 pb-2.5 text-center" style={{ gridTemplateColumns: cols }}>
                <div className="text-left font-mono text-[10px] uppercase text-muted-foreground">Bay</div>
                {starts.map((s, i) => (
                  <div key={s} className={cn("font-mono text-[10px] text-muted-foreground", i === nowIdx && "font-semibold text-primary")}>
                    {s.endsWith(":00") ? s.slice(0, 2) : s}
                    {i === nowIdx && <div className="mx-auto mt-0.5 h-1 w-1 rounded-full bg-primary" title={`now ${board.now_local}`} />}
                  </div>
                ))}
              </div>
              <div className="space-y-1.5">
                {docks.map((d: any) => (
                  <div key={d.dock_id} className="grid items-center gap-1" style={{ gridTemplateColumns: cols }}>
                    <div className="pr-2">
                      <div className="flex items-center gap-1.5 font-mono text-xs font-semibold leading-none">
                        {d.dock_type === "REEFER" ? <Snowflake className="h-3.5 w-3.5 text-signal-confirmed-foreground" />
                          : d.dock_type === "HEAVY" ? <Weight className="h-3.5 w-3.5 text-signal-pending-foreground" />
                          : <Truck className="h-3.5 w-3.5 text-primary" />}
                        {d.dock_code}
                      </div>
                      <div className="mt-1 whitespace-nowrap text-[10px] uppercase tracking-wider text-muted-foreground">{pretty(d.dock_type)} · {(d.max_vehicle_weight_kg / 1000).toFixed(0)} t</div>
                    </div>
                    {starts.map((s) => {
                      const c = byKey.get(`${d.dock_id}|${s}`);
                      if (!c) return <div key={s} className="h-12" />;
                      return (
                        <button key={c.slot.slot_id} type="button" onClick={() => onSelect(c.slot.slot_id)} onMouseEnter={() => setHover(c)} onMouseLeave={() => setHover(null)}
                          aria-label={c.title} aria-pressed={selected === c.slot.slot_id} title={c.title} className={cellClass(c, selected === c.slot.slot_id)}>
                          {c.status === "pending" && <span className="absolute right-1 top-1 h-1.5 w-1.5 animate-pulse rounded-full bg-signal-pending-foreground" />}
                          {c.proposal && c.status === "open" && <span className="absolute inset-0.5 rounded-sm border border-dotted border-signal-coord-foreground" />}
                          <span>{c.label}</span>
                          {c.outage && <span className={cn("absolute bottom-0 left-0 right-0 h-1.5 rounded-b", c.outage.kind === "MAINTENANCE" ? "hatch-maintenance" : "hatch-breakdown")} />}
                        </button>
                      );
                    })}
                  </div>
                ))}
              </div>
            </>
          )}
          <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 border-t pt-3 text-[11px] text-muted-foreground">
            <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 bg-signal-completed" /> Unloading</span>
            <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 bg-signal-confirmed" /> Confirmed</span>
            <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 border border-destructive/50 bg-destructive/12" /> At risk</span>
            <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 border border-dashed border-signal-pending-foreground/50 bg-signal-pending" /> Held / awaiting warehouse</span>
            <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 border border-dotted border-signal-coord-foreground" /> Batch proposal (not booked)</span>
            <span className="inline-flex items-center gap-1.5"><span className="hatch-blocked h-2.5 w-2.5 border" /> Blocked / outage</span>
            <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 border bg-muted" /> Quarantined legacy</span>
            <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 border bg-card" /> Open</span>
          </div>
        </div>
      </div>
    </div>
  );
}
