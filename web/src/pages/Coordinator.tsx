import { useEffect, useState } from "react";
import { api, session } from "../api";
import DockTimeline from "../components/DockTimeline";

export default function Coordinator() {
  const me = session()!.me;
  const [fid, setFid] = useState(me.facility_id ?? "FAC-JAI-01");
  const [board, setBoard] = useState<any>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [detail, setDetail] = useState<any>(null);
  const [msg, setMsg] = useState("");
  const [outcome, setOutcome] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => api(`/api/coordinator/facilities/${fid}/board`).then(setBoard).catch((e) => setNote(e.message));
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, [fid]);
  useEffect(() => {
    if (!sel) { setDetail(null); return; }
    api(`/api/coordinator/cases/${sel}`).then(setDetail).catch((e) => setNote(e.message));
  }, [sel, board?.now]);

  async function act(path: string, body?: any, ok?: string) {
    setBusy(true); setNote(null);
    try { await api(path, { body: body ?? {} }); if (ok) setNote(ok); await load(); if (sel) setDetail(await api(`/api/coordinator/cases/${sel}`)); }
    catch (e: any) { setNote(e.message); } finally { setBusy(false); }
  }

  const ops = board?.ops;
  return (
    <div className="coord">
      <div className="ops-strip" role="status">
        <span><strong>{board?.now_local ?? "—"}</strong> {board?.clock_mode === "LIVE" ? "live (IST)" : "scenario time"}</span>
        <span>Last batch: {ops?.last_batch ? `${ops.last_batch.window_start} window, ${ops.last_batch.trigger_events} events` : "none yet"}</span>
        <span className={ops?.overdue_min ? "warn" : ""}>Pending jobs: {ops?.pending_jobs ?? 0}{ops?.overdue_min ? ` (overdue ${ops.overdue_min} min)` : ""}</span>
        <span className={ops?.outbox_failed ? "warn" : ""}>Failed deliveries: {ops?.outbox_failed ?? 0}</span>
        {me.role === "DEMO_ADMIN" && (
          <span className="row">
            <label className="sr-only" htmlFor="fac">Facility</label>
            <select id="fac" value={fid} onChange={(e) => { setFid(e.target.value); setSel(null); }}>
              <option value="FAC-JAI-01">Jaipur DC</option><option value="FAC-GGN-01">Gurugram</option>
            </select>
            {board?.clock_mode !== "LIVE" && <>
            <button onClick={() => act("/api/demo/clock/advance", { minutes: 5 }, "Clock +5 min")} disabled={busy}>+5 min</button>
            <button onClick={() => act("/api/demo/clock/advance", { minutes: 30 }, "Clock +30 min")} disabled={busy}>+30 min</button></>}
          </span>
        )}
      </div>
      {note && <p className="notice" role="status">{note}</p>}

      <div className="coord-grid">
        <section className="panel" aria-labelledby="nd">
          <h2 id="nd">Needs a decision</h2>
          {!board ? <p className="muted">Loading…</p> : board.needs_decision.length === 0 ? <p className="muted">Nothing waiting. Exceptions appear here first.</p> : (
            <ul className="queue">
              {board.needs_decision.map((i: any) => (
                <li key={i.case_id ?? i.hold_id ?? i.appointment_id}>
                  {i.kind === "CASE" ? (
                    <button className={`queue-item ${sel === i.case_id ? "active" : ""}`} onClick={() => setSel(i.case_id)} aria-pressed={sel === i.case_id}>
                      <span className={`pill ${i.overdue ? "pill-risk" : "pill-coord"}`}>{i.overdue ? "Overdue" : i.status === "IN_PROGRESS" ? "In progress" : "Open case"}</span>
                      <strong>{i.shipment_id}</strong> <span className="muted">{i.priority}</span>
                      <span className="q-sub">{i.trigger.replace(/_/g, " ").toLowerCase()} · due {i.due_local}</span>
                      {i.notification?.includes("FAILED") && <span className="q-sub warn">Notification: {i.notification}</span>}
                    </button>
                  ) : i.kind === "AWAITING_WAREHOUSE" ? (
                    <div className="queue-item static"><span className="pill pill-wait">Awaiting warehouse</span> <strong>{i.shipment_id}</strong>
                      <span className="q-sub">{i.dock} {i.start_local} · expires {i.expires_local}</span></div>
                  ) : (
                    <div className="queue-item static"><span className="pill pill-risk">At risk</span> <strong>{i.shipment_id}</strong> <span className="muted">{i.priority}</span>
                      <span className="q-sub">{i.dock_code} {i.start_local} · {i.at_risk_reason ?? i.quarantine_reason}</span></div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="panel wide" aria-labelledby="tl">
          <h2 id="tl">Docks today {board?.proposals_window && <span className="muted">· proposals from {board.proposals_window} batch</span>}</h2>
          {board && <DockTimeline board={board} highlight={detail?.case?.shipment_id} />}
        </section>

        <section className="panel" aria-labelledby="cd">
          <h2 id="cd">Case</h2>
          {!detail ? <p className="muted">Select a case to see its evidence.</p> : (
            <div className="case">
              <p><strong>{detail.case.case_id}</strong> · {detail.shipment.shipment_id} ({detail.shipment.priority_code}) · <span className="pill pill-coord">{detail.case.status.toLowerCase().replace("_", " ")}</span></p>
              <dl className="kv">
                <dt>Why</dt><dd>{detail.case.trigger.replace(/_/g, " ").toLowerCase()} — {detail.case.reason}</dd>
                <dt>Owner</dt><dd>{detail.case.owner_role.replace(/_/g, " ").toLowerCase()} ({detail.case.owner_principal}) · due {detail.case.due_local}</dd>
                <dt>Next action</dt><dd>{detail.case.next_action}</dd>
                <dt>Notification</dt><dd>{detail.case.notification_status}</dd>
                <dt>Load</dt><dd>{detail.shipment.required_dock_type}{detail.shipment.temperature_control_required ? " reefer" : ""} · {detail.shipment.load_weight_kg.toLocaleString()} kg · {detail.shipment.expected_unload_min} min</dd>
                <dt>Driver limits</dt><dd>{detail.driver_constraints ? JSON.stringify(detail.driver_constraints) : "none stated"}</dd>
              </dl>
              <h3>ETA provenance</h3>
              <table className="table small"><thead><tr><th>Source</th><th>ETA</th><th>Conf.</th><th>Recorded</th><th>Ref</th></tr></thead>
                <tbody>{detail.eta_provenance.map((e: any) => <tr key={e.eta_event_id}><td>{e.source_kind}</td><td>{e.eta_start}{e.eta_end && e.eta_end !== e.eta_start ? `–${e.eta_end}` : ""}</td><td>{e.confidence}</td><td>{e.recorded_ts}</td><td className="muted">{e.source_ref}</td></tr>)}</tbody></table>
              <h3>Rejected windows</h3>
              <ul className="small">{detail.rejected_options.map((b: any, i: number) => <li key={i}><strong>{b.dock} {b.local}</strong>: {b.reasons.join(", ")}{b.detail ? <span className="muted"> — {b.detail}</span> : null}</li>)}</ul>
              <h3>Bookings</h3>
              <ul className="small">{detail.appointments.map((a: any) => <li key={a.appointment_id}>{a.appointment_id} · {a.dock_code} {a.local} · {a.status}{a.is_current ? " (current)" : ""}{a.at_risk_reason ? ` · at risk: ${a.at_risk_reason}` : ""}</li>)}</ul>
              <div className="actions">
                <button onClick={() => act(`/api/coordinator/cases/${sel}/take-over`, {}, "You now own this case; the driver has been told.")} disabled={busy || detail.case.status !== "OPEN"}>Take over</button>
                {detail.case.trigger === "NO_SHOW_SUSPECTED" && detail.case.status !== "RESOLVED" ? (
                  <button onClick={() => act(`/api/coordinator/cases/${sel}/confirm-no-show`, {}, "No-show confirmed; the dock is released and the driver told.")} disabled={busy}
                    title="Marks the booking NO_SHOW and frees its dock. If the truck has arrived, resolve the case instead.">Confirm no-show</button>
                ) : null}
                <label htmlFor="m" className="sr-only">Message to driver</label>
                <textarea id="m" rows={2} maxLength={500} placeholder="Message to the driver" value={msg} onChange={(e) => setMsg(e.target.value)} />
                <button onClick={() => { act(`/api/coordinator/cases/${sel}/message`, { text: msg }, "Message sent to the driver's chat."); setMsg(""); }} disabled={busy || !msg.trim()}>Send to driver</button>
                <label htmlFor="o" className="sr-only">Outcome</label>
                <input id="o" placeholder="Outcome (closes the case)" value={outcome} onChange={(e) => setOutcome(e.target.value)} />
                <button className="ghost" onClick={() => act(`/api/coordinator/cases/${sel}/resolve`, { text: outcome }, "Case resolved.")} disabled={busy || outcome.trim().length < 3}>Resolve</button>
              </div>
              <h3>Conversation</h3>
              <ol className="small transcript">{(detail.conversation ?? []).map((t: any) => <li key={t.turn_id}><span className="muted">{t.at} {t.role.toLowerCase()}{t.mode && t.role === "ASSISTANT" ? ` (${t.mode.toLowerCase()})` : ""}:</span> {t.text}</li>)}</ol>
              <h3>Audit</h3>
              <ol className="small">{detail.audit.map((a: any, i: number) => <li key={i}><span className="muted">{a.at}</span> {a.actor} · {a.action} · {a.outcome}</li>)}</ol>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
