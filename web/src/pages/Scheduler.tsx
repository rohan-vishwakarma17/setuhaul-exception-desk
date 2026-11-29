import { useEffect, useState } from "react";
import { CheckCircle2, Play, ShieldCheck, SlidersHorizontal, XCircle } from "lucide-react";
import { api } from "../api";
import { Alert, Badge, Button, Eyebrow } from "../components/ui";
import { FACILITIES, useFacility } from "../lib/facility";
import { cn, pretty } from "../lib/utils";

export default function Scheduler() {
  const [tab, setTab] = useState<"integrity" | "plan">("integrity");
  const [fid] = useFacility();
  return (
    <div className="space-y-6">
      <header className="border-b pb-5">
        <Eyebrow>Capacity integrity &amp; facility sequencing · {FACILITIES[fid] ?? fid}</Eyebrow>
        <h1 className="mt-1 text-4xl leading-none sm:text-5xl">Integrity &amp; Scheduler</h1>
      </header>
      <div className="inline-flex border bg-card" role="tablist">
        {([["integrity", "Booking integrity", ShieldCheck], ["plan", "Facility sequence (5-min batch)", SlidersHorizontal]] as const).map(([k, label, Icon]) => (
          <button key={k} role="tab" aria-selected={tab === k} type="button" onClick={() => setTab(k)}
            className={cn("inline-flex cursor-pointer items-center gap-1.5 px-4 py-2 text-xs font-medium", tab === k ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground")}>
            <Icon className="h-4 w-4" /> {label}
          </button>
        ))}
      </div>
      {tab === "integrity" ? <Integrity fid={fid} /> : <Plan fid={fid} />}
    </div>
  );
}

function Integrity({ fid }: { fid: string }) {
  const [r, setR] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const run = async () => {
    setBusy(true); setErr(null);
    try { setR(await api(`/api/coordinator/facilities/${fid}/integrity`)); } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  useEffect(() => { setR(null); run(); }, [fid]);
  const ev = r?.race_evidence;
  const l7 = r?.last_7_days;

  return (
    <div className="space-y-5">
      <section className="border bg-card/80 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold">Live database checks</h2>
            <p className="mt-0.5 max-w-2xl text-xs text-muted-foreground">
              The same SQL invariants every automated test asserts, run against the production database now. Dock time is
              claimed under a dock lock and a PostgreSQL exclusion constraint, so two bookings can never overlap.
            </p>
          </div>
          <Button size="sm" onClick={run} disabled={busy}><Play className="h-4 w-4" /> {busy ? "Checking…" : "Run checks now"}</Button>
        </div>
        {err && <Alert className="mt-3">{err}</Alert>}
        {r && (
          <>
            <ul className="mt-4 grid gap-2 sm:grid-cols-2">
              {r.checks.map((c: any) => (
                <li key={c.name} className={cn("flex items-start gap-2 rounded-md border px-3 py-2 text-xs", c.pass ? "border-signal-open/30 bg-signal-open/5" : "border-destructive/40 bg-destructive/10")}>
                  {c.pass ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-signal-open" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />}
                  <span><span className="font-medium">{c.text}</span><br /><span className="font-mono text-[10px] text-muted-foreground">{c.name} · {c.violations} violation{c.violations === 1 ? "" : "s"}</span></span>
                </li>
              ))}
            </ul>
            <p className="mt-2 font-mono text-[10px] text-muted-foreground">checked {new Date(r.checked_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })} IST</p>
          </>
        )}
      </section>

      {l7 && (
        <section className="ledger-strip grid grid-cols-2 divide-y sm:grid-cols-5 sm:divide-x sm:divide-y-0">
          {[["Confirmed", l7.confirmed, "text-signal-confirmed-foreground"], ["Refused: window just taken", l7.refused_window_taken, "text-destructive"],
            ["Refused: rules", l7.refused_other, "text-destructive"], ["Held", l7.held, "text-signal-pending-foreground"],
            ["Awaiting warehouse", l7.awaiting_warehouse, "text-signal-pending-foreground"]].map(([k, v, cls]) => (
            <div key={k as string} className="px-5 py-4">
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">{k} · 7 days</div>
              <div className={cn("mt-1 font-display text-3xl font-semibold tabular-nums", cls as string)}>{v as number}</div>
            </div>
          ))}
        </section>
      )}

      {ev && (
        <section className="border bg-card/80">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b px-5 py-3">
            <div>
              <h2 className="text-base font-semibold">Recorded race proof — 10 drivers, 1 window</h2>
              <p className="text-xs text-muted-foreground">Recorded evidence from <span className="font-mono">{ev.source}</span>; not re-run against the hosted database (it would create real bookings).</p>
            </div>
            <Badge variant={ev.all_passed ? "open" : "escalated"}>{ev.all_passed ? `${ev.runs.length}/${ev.runs.length} runs passed` : "failures"}</Badge>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="bg-secondary/50 text-left font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
                <tr><th className="px-4 py-2">Run</th><th className="px-4 py-2">Recorded</th><th className="px-4 py-2">Target</th><th className="px-4 py-2">Confirmed</th><th className="px-4 py-2">Truthful refusals</th><th className="px-4 py-2">Latency ms</th><th className="px-4 py-2">Checks</th></tr>
              </thead>
              <tbody>
                {ev.runs.map((x: any) => (
                  <tr key={x.run} className="border-t">
                    <td className="px-4 py-2 font-mono">{x.run}</td><td className="px-4 py-2 font-mono">{x.at.replace("T", " ")}</td><td className="px-4 py-2 font-mono">{x.target_slot}</td>
                    <td className="px-4 py-2 font-semibold text-signal-open">{x.confirmed}</td><td className="px-4 py-2">{x.refused}</td>
                    <td className="px-4 py-2 font-mono">{x.latency_ms[0]}–{x.latency_ms[1]}</td>
                    <td className="px-4 py-2"><Badge variant={x.passed ? "open" : "escalated"}>{x.checks_passed}/{x.checks_total}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="border-t px-5 py-3 text-xs text-muted-foreground">
            <span className="font-semibold text-foreground">What a losing driver is told: </span>“{ev.runs[0].loser_message}”
            <div className="mt-2 flex flex-wrap gap-1">{ev.checks.map((c: string) => <Badge key={c} variant="secondary" className="font-mono font-normal">{c}</Badge>)}</div>
          </div>
        </section>
      )}
    </div>
  );
}

function Plan({ fid }: { fid: string }) {
  const [p, setP] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const run = async () => {
    setBusy(true); setErr(null);
    try { setP(await api(`/api/coordinator/facilities/${fid}/plan`)); } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  useEffect(() => { setP(null); run(); }, [fid]);

  const metric = (k: string, label: string) => (
    <tr key={k} className="border-t">
      <td className="px-4 py-2">{label}</td>
      <td className="px-4 py-2 font-mono">{p.fcfs.metrics[k] ?? "—"}</td>
      <td className={cn("px-4 py-2 font-mono font-semibold", (p.priority_ageing.metrics[k] ?? 0) < (p.fcfs.metrics[k] ?? 0) && "text-signal-open")}>{p.priority_ageing.metrics[k] ?? "—"}</td>
    </tr>
  );

  return (
    <div className="space-y-5">
      <section className="border bg-card/80 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold">Open requests, planned two ways</h2>
            <p className="mt-0.5 max-w-3xl text-xs text-muted-foreground">
              Every open rebooking request at this facility, sequenced by first-come-first-served and by priority with bounded ageing
              (+1 level per 30 min waited, capped at HIGH), using the same feasibility function as booking. Trucks already unloading are
              fixed. <strong>Proposals only</strong> — nothing is booked; drivers still choose and the booking service commits.
            </p>
          </div>
          <Button size="sm" onClick={run} disabled={busy}><Play className="h-4 w-4" /> {busy ? "Planning…" : "Re-plan now"}</Button>
        </div>
        {err && <Alert className="mt-3">{err}</Alert>}
      </section>

      {p && (p.fcfs.jobs.length === 0 ? (
        <Alert kind="info">No open rebooking requests at this facility right now. They appear when a driver reports a delay or asks for a new window.</Alert>
      ) : (
        <>
          <section className="border bg-card/80">
            <table className="w-full text-xs">
              <thead className="bg-secondary/50 text-left font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
                <tr><th className="px-4 py-2">Metric</th><th className="px-4 py-2">FCFS</th><th className="px-4 py-2">Priority + ageing</th></tr>
              </thead>
              <tbody>
                {metric("requests", "Requests")}{metric("served", "Served")}{metric("unserved", "Unserved")}
                {metric("weighted_delay_min", "Weighted delay (min)")}{metric("mean_delay_min", "Mean delay (min)")}
                {metric("priority_violations", "Priority violations")}{metric("changes_to_current", "Changes to current bookings")}
              </tbody>
            </table>
          </section>
          <div className="grid gap-5 xl:grid-cols-2">
            {(["priority_ageing", "fcfs"] as const).map((k) => (
              <section key={k} className="border bg-card/80">
                <div className="border-b px-4 py-2.5 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">{k === "fcfs" ? "First come, first served" : "Priority + ageing (used by the batch)"}</div>
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead className="text-left font-mono text-[10px] uppercase text-muted-foreground"><tr><th className="px-3 py-1.5">#</th><th className="px-3 py-1.5">Shipment</th><th className="px-3 py-1.5">Priority</th><th className="px-3 py-1.5">Ready</th><th className="px-3 py-1.5">Proposal</th><th className="px-3 py-1.5">Delay</th><th className="px-3 py-1.5">Why</th></tr></thead>
                    <tbody>
                      {p[k].jobs.map((j: any) => (
                        <tr key={j.shipment_id} className="border-t">
                          <td className="px-3 py-1.5 font-mono">{j.position}</td>
                          <td className="px-3 py-1.5 font-mono font-semibold">{j.shipment_id}</td>
                          <td className="px-3 py-1.5">{j.priority}{j.effective_priority !== undefined && j.effective_priority !== null ? <span className="text-muted-foreground"> (eff {j.effective_priority})</span> : null}</td>
                          <td className="px-3 py-1.5 font-mono">{j.ready}</td>
                          <td className="px-3 py-1.5 font-mono">{j.outcome === "PROPOSED" ? `${j.dock} ${j.local}` : <span className="text-destructive">unserved</span>}</td>
                          <td className="px-3 py-1.5 font-mono">{j.delay_min ?? "—"}</td>
                          <td className="px-3 py-1.5 text-[11px] text-muted-foreground">{(j.reason_codes ?? []).map(pretty).join(", ")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            ))}
          </div>
          {p.differences.length > 0 && (
            <section className="border bg-card/80 p-4 text-xs">
              <div className="mb-2 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Where the policies disagree</div>
              <ul className="space-y-1">{p.differences.map((d: any) => <li key={d.shipment_id}><span className="font-mono font-semibold">{d.shipment_id}</span>: FCFS {d.fcfs} → priority {d.priority_ageing}</li>)}</ul>
            </section>
          )}
          {p.priority_ageing.priority_violations?.length > 0 && <Alert kind="info">Priority policy still has {p.priority_ageing.priority_violations.length} violation(s) — usually an unavoidable drop recorded with its reason.</Alert>}
        </>
      ))}
    </div>
  );
}
