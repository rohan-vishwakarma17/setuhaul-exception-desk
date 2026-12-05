import { useEffect, useState } from "react";
import { api, idemKey, session } from "../api";
import { useFacility } from "../lib/facility";

type Tab = "shipments" | "drivers" | "vehicles" | "facility";
const STEP_LABEL: Record<string, string> = { GATE_IN: "Gate in", DOCK_IN: "Dock in", UNLOAD_START: "Unload start", UNLOAD_END: "Unload end", GATE_OUT: "Gate out" };

function localInput(d: Date) {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

export default function Manage() {
  const me = session()!.me;
  const [tab, setTab] = useState<Tab>("shipments");
  const [fid, setFid] = useFacility();          // follows the facility chosen in the header
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function run<T>(fn: () => Promise<T>, ok?: (r: T) => string): Promise<T | null> {
    setBusy(true); setNote(null);
    try {
      const r: any = await fn();
      if (r && r.code && r.message) { setNote({ ok: false, text: r.message }); return null; }   // 409s come back as data
      if (ok) setNote({ ok: true, text: ok(r) });
      return r;
    } catch (e: any) { setNote({ ok: false, text: e.message }); return null; } finally { setBusy(false); }
  }

  return (
    <div className="manage">
      <header className="mb-5">
        <h1 className="text-4xl leading-none">Manage operations</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          {me.role === "REVIEWER" ? "Browse shipments, drivers, vehicles and facility settings. Editing is disabled for reviewer accounts."
            : "Maintain shipments, drivers, vehicles and facility settings."}
        </p>
      </header>
      <div className="tabs" role="tablist">
        {(["shipments", "drivers", "vehicles", "facility"] as Tab[]).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "tab active" : "tab"} onClick={() => setTab(t)}>
            {t[0].toUpperCase() + t.slice(1)}
          </button>
        ))}
        {(me.role === "DEMO_ADMIN" || me.role === "REVIEWER") && (
          <select aria-label="Facility" value={fid} onChange={(e) => setFid(e.target.value)}>
            <option value="FAC-JAI-01">Jaipur DC</option><option value="FAC-GGN-01">Gurugram</option>
          </select>
        )}
      </div>
      {note && <p className={note.ok ? "note ok" : "note err"} role="status">{note.text}</p>}
      {tab === "shipments" && <Shipments fid={fid} run={run} busy={busy} />}
      {tab === "drivers" && <Drivers run={run} busy={busy} />}
      {tab === "vehicles" && <Vehicles run={run} busy={busy} />}
      {tab === "facility" && <Facility fid={fid} run={run} busy={busy} admin={me.role === "DEMO_ADMIN"} />}
    </div>
  );
}

type Run = <T>(fn: () => Promise<T>, ok?: (r: T) => string) => Promise<T | null>;

function Shipments({ fid, run, busy }: { fid: string; run: Run; busy: boolean }) {
  const [list, setList] = useState<any[]>([]);
  const [drivers, setDrivers] = useState<any[]>([]);
  const [vehicles, setVehicles] = useState<any[]>([]);
  const [opts, setOpts] = useState<{ sid: string; options: any[]; blocked: any[] } | null>(null);
  const [f, setF] = useState<any>({ load_weight_kg: 8000, expected_unload_min: 45, priority_code: "NORMAL",
    planned_arrival: localInput(new Date(Date.now() + 3 * 3600e3)), temperature_control_required: false });
  const load = () => api(`/api/admin/facilities/${fid}/shipments`).then((r) => setList(r.shipments)).catch(() => {});
  useEffect(() => {
    load();
    api("/api/admin/drivers").then((r) => setDrivers(r.drivers.filter((d: any) => d.active))).catch(() => {});
    api("/api/admin/vehicles").then((r) => setVehicles(r.vehicles.filter((v: any) => v.active))).catch(() => {});
  }, [fid]);

  async function create(e: React.FormEvent) {
    e.preventDefault();
    const body = { ...f, destination_facility_id: fid, planned_arrival: new Date(f.planned_arrival).toISOString(),
      load_weight_kg: Number(f.load_weight_kg), expected_unload_min: Number(f.expected_unload_min),
      verified_gvw_kg: f.verified_gvw_kg ? Number(f.verified_gvw_kg) : null };
    const r = await run(() => api("/api/admin/shipments", { body }), (r: any) => `Created ${r.shipment_id} (${r.order_reference}), needs a ${r.required_dock_type} dock. Find slots to book it.`);
    if (r) load();
  }
  async function find(sid: string) {
    const r: any = await run(() => api(`/api/driver/trips/${sid}/options`, { body: { limit: 5 } }));
    if (r) setOpts({ sid, options: r.options, blocked: r.earlier_windows_blocked ?? [] });
  }
  async function book(quote: string) {
    const r = await run(() => api(`/api/driver/quotes/${quote}/select`, { body: { commit: true }, idem: idemKey() }),
      (r: any) => r.message ?? `${r.outcome}: ${r.dock} ${r.local}`);
    if (r) { setOpts(null); load(); }
  }
  const step = (sid: string, s: string) => run(() => api(`/api/admin/shipments/${sid}/checkin`, { body: { step: s } }), () => `${STEP_LABEL[s]} recorded for ${sid}.`).then(load);
  const cancel = (sid: string) => {
    const reason = prompt(`Cancel ${sid}? Reason:`);
    if (reason) run(() => api(`/api/admin/shipments/${sid}/cancel`, { body: { reason } }), () => `${sid} cancelled; its dock time is released.`).then(load);
  };
  const next = (s: any) => !s.gate_in_ts ? "GATE_IN" : !s.dock_in_ts ? "DOCK_IN" : !s.gate_out_ts ? (s.current_status === "IN_DOCK" ? "GATE_OUT" : null) : null;

  return (
    <section>
      <details className="card" open={list.length === 0}>
        <summary><strong>New shipment</strong></summary>
        <form className="grid-form" onSubmit={create}>
          <label>Driver<select required value={f.driver_id ?? ""} onChange={(e) => setF({ ...f, driver_id: e.target.value })}>
            <option value="" disabled>Choose…</option>
            {drivers.map((d) => <option key={d.driver_id} value={d.driver_id}>{d.driver_id}{d.display_name ? ` · ${d.display_name}` : ""}</option>)}
          </select></label>
          <label>Vehicle<select required value={f.vehicle_id ?? ""} onChange={(e) => setF({ ...f, vehicle_id: e.target.value })}>
            <option value="" disabled>Choose…</option>
            {vehicles.map((v) => <option key={v.vehicle_id} value={v.vehicle_id}>{v.registration} · {v.vehicle_type}{v.max_gvw_kg ? ` · ${v.max_gvw_kg.toLocaleString()} kg` : ""}{v.refrigerated ? " · reefer" : ""}</option>)}
          </select></label>
          <label>Planned arrival<input type="datetime-local" required value={f.planned_arrival} onChange={(e) => setF({ ...f, planned_arrival: e.target.value })} /></label>
          <label>Load (kg)<input type="number" min={100} max={45000} required value={f.load_weight_kg} onChange={(e) => setF({ ...f, load_weight_kg: e.target.value })} /></label>
          <label>Unload (min)<input type="number" min={15} max={240} required value={f.expected_unload_min} onChange={(e) => setF({ ...f, expected_unload_min: e.target.value })} /></label>
          <label>Priority<select value={f.priority_code} onChange={(e) => setF({ ...f, priority_code: e.target.value })}>
            {["CRITICAL", "HIGH", "NORMAL", "LOW"].map((p) => <option key={p}>{p}</option>)}</select></label>
          <label>Verified gross weight (kg)<input type="number" min={1000} max={60000} placeholder="optional" value={f.verified_gvw_kg ?? ""} onChange={(e) => setF({ ...f, verified_gvw_kg: e.target.value })} /></label>
          <label className="check"><input type="checkbox" checked={f.temperature_control_required} onChange={(e) => setF({ ...f, temperature_control_required: e.target.checked })} /> Temperature controlled</label>
          <p className="muted small">Without a verified gross weight a booking can be held but not confirmed. Heavy and reefer docks are chosen from the load.</p>
          <button disabled={busy}>Create shipment</button>
        </form>
      </details>

      {opts && (
        <div className="card">
          <h3>Slots for {opts.sid}</h3>
          {opts.options.length === 0 ? <p>No feasible window. Check the reasons below or open a case.</p> : (
            <ul className="options">{opts.options.map((o) => (
              <li key={o.quote_id}><strong>{o.dock}</strong> {o.local} <span className="muted">· {o.label}</span>
                <button onClick={() => book(o.quote_id)} disabled={busy}>Book</button></li>))}</ul>)}
          {opts.blocked.length > 0 && <details><summary className="small">Earlier windows that don't fit</summary>
            <ul className="small">{opts.blocked.slice(0, 8).map((b, i) => <li key={i}>{b.dock} {b.local}: {b.reasons.join(", ")}</li>)}</ul></details>}
          <button className="ghost" onClick={() => setOpts(null)}>Close</button>
        </div>
      )}

      <div className="table-wrap">
        <table>
          <thead><tr><th>Shipment</th><th>Driver</th><th>Planned → latest ETA</th><th>Booking</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody>{list.map((s) => (
            <tr key={s.shipment_id}>
              <td><strong>{s.shipment_id}</strong><br /><span className="muted small">{s.order_reference} · {s.priority_code} · {s.load_weight_kg.toLocaleString()} kg {s.required_dock_type}{s.provenance === "RUNTIME" ? " · added" : ""}</span></td>
              <td>{s.driver_id}{s.driver_name ? <><br /><span className="muted small">{s.driver_name}</span></> : null}</td>
              <td>{s.original_eta_ts_local}
                {s.latest_eta_ts_local && <><br /><strong>→ {s.latest_eta_ts_local}</strong> <span className="muted small">{s.latest_eta_source === "DRIVER_DECLARED" ? "from driver chat" : s.latest_eta_source?.toLowerCase().replace(/_/g, " ")}</span></>}
                {(s.req_earliest_local || s.req_latest_local) && <><br /><span className="small">driver limits: {s.req_earliest_local ? `after ${s.req_earliest_local.slice(-5)}` : ""}{s.req_earliest_local && s.req_latest_local ? ", " : ""}{s.req_latest_local ? `by ${s.req_latest_local.slice(-5)}` : ""}</span></>}
              </td>
              <td>{s.appointment_id ? <>{s.dock_code} {s.appt_start_local}<br /><span className="muted small">{s.appointment_status}</span>
                {s.at_risk_reason && <><br /><span className="pill pill-risk small">at risk: {s.at_risk_reason}</span></>}</> : <span className="muted">none</span>}</td>
              <td>{s.current_status}{s.gate_in_ts_local ? <><br /><span className="muted small">gate in {s.gate_in_ts_local}</span></> : null}</td>
              <td className="row">
                {!["CANCELLED", "COMPLETED", "IN_DOCK"].includes(s.current_status) && <button onClick={() => find(s.shipment_id)} disabled={busy}>Find slots</button>}
                {next(s) && <button className="ghost" onClick={() => step(s.shipment_id, next(s)!)} disabled={busy}>{STEP_LABEL[next(s)!]}</button>}
                {!["CANCELLED", "COMPLETED"].includes(s.current_status) && <button className="ghost" onClick={() => cancel(s.shipment_id)} disabled={busy}>Cancel</button>}
              </td>
            </tr>))}</tbody>
        </table>
      </div>
    </section>
  );
}

function Drivers({ run, busy }: { run: Run; busy: boolean }) {
  const [list, setList] = useState<any[]>([]);
  const [f, setF] = useState<any>({});
  const load = () => api("/api/admin/drivers").then((r) => setList(r.drivers)).catch(() => {});
  useEffect(() => { load(); }, []);
  async function create(e: React.FormEvent) {
    e.preventDefault();
    const r = await run(() => api("/api/admin/drivers", { body: f }),
      (r: any) => `Added ${r.driver_id}.${r.sign_in_linked ? " They can sign in with that email once their Supabase account exists." : " Add an email to let them sign in."}`);
    if (r) { setF({}); load(); }
  }
  const toggle = (d: any) => run(() => api(`/api/admin/drivers/${d.driver_id}`, { method: "PATCH", body: { active: !d.active } }), () => `${d.driver_id} ${d.active ? "deactivated" : "reactivated"}.`).then(load);
  return (
    <section>
      <form className="card grid-form" onSubmit={create}>
        <strong>New driver</strong>
        <label>Name<input required minLength={2} maxLength={80} value={f.display_name ?? ""} onChange={(e) => setF({ ...f, display_name: e.target.value })} /></label>
        <label>Phone<input required minLength={6} maxLength={20} value={f.phone ?? ""} onChange={(e) => setF({ ...f, phone: e.target.value })} /></label>
        <label>Carrier<input maxLength={20} placeholder="e.g. CAR001 (optional)" value={f.carrier_id ?? ""} onChange={(e) => setF({ ...f, carrier_id: e.target.value })} /></label>
        <label>Sign-in email<input type="email" maxLength={120} placeholder="optional" value={f.email ?? ""} onChange={(e) => setF({ ...f, email: e.target.value })} /></label>
        <button disabled={busy}>Add driver</button>
      </form>
      <div className="table-wrap"><table>
        <thead><tr><th>Driver</th><th>Name</th><th>Phone</th><th>Sign-in</th><th>Open trips</th><th></th></tr></thead>
        <tbody>{list.map((d) => (
          <tr key={d.driver_id} className={d.active ? "" : "muted"}>
            <td><strong>{d.driver_id}</strong>{d.carrier_id ? <span className="muted small"> · {d.carrier_id}</span> : null}</td>
            <td>{d.display_name ?? <span className="muted">seed (name not copied)</span>}</td><td>{d.phone ?? "—"}</td>
            <td>{d.email ?? "—"}</td><td>{d.open_trips}</td>
            <td><button className="ghost" onClick={() => toggle(d)} disabled={busy}>{d.active ? "Deactivate" : "Reactivate"}</button></td>
          </tr>))}</tbody>
      </table></div>
    </section>
  );
}

function Vehicles({ run, busy }: { run: Run; busy: boolean }) {
  const [list, setList] = useState<any[]>([]);
  const [f, setF] = useState<any>({ vehicle_type: "32FT_SXL", refrigerated: false });
  const load = () => api("/api/admin/vehicles").then((r) => setList(r.vehicles)).catch(() => {});
  useEffect(() => { load(); }, []);
  async function create(e: React.FormEvent) {
    e.preventDefault();
    const r = await run(() => api("/api/admin/vehicles", { body: { ...f, max_gvw_kg: f.max_gvw_kg ? Number(f.max_gvw_kg) : null } }), (r: any) => `Added ${r.vehicle_id} (${r.registration}).`);
    if (r) { setF({ vehicle_type: "32FT_SXL", refrigerated: false }); load(); }
  }
  return (
    <section>
      <form className="card grid-form" onSubmit={create}>
        <strong>New vehicle</strong>
        <label>Registration<input required minLength={4} maxLength={15} value={f.registration ?? ""} onChange={(e) => setF({ ...f, registration: e.target.value })} /></label>
        <label>Type<input required value={f.vehicle_type} onChange={(e) => setF({ ...f, vehicle_type: e.target.value })} /></label>
        <label>Capacity (kg)<input type="number" min={1000} max={60000} value={f.max_gvw_kg ?? ""} onChange={(e) => setF({ ...f, max_gvw_kg: e.target.value })} /></label>
        <label>Carrier<input maxLength={20} value={f.carrier_id ?? ""} onChange={(e) => setF({ ...f, carrier_id: e.target.value })} /></label>
        <label className="check"><input type="checkbox" checked={f.refrigerated} onChange={(e) => setF({ ...f, refrigerated: e.target.checked })} /> Refrigerated</label>
        <button disabled={busy}>Add vehicle</button>
      </form>
      <div className="table-wrap"><table>
        <thead><tr><th>Vehicle</th><th>Registration</th><th>Type</th><th>Capacity</th><th>Reefer</th></tr></thead>
        <tbody>{list.map((v) => (
          <tr key={v.vehicle_id}><td><strong>{v.vehicle_id}</strong>{v.provenance === "RUNTIME" ? <span className="muted small"> · added</span> : null}</td>
            <td>{v.registration}</td><td>{v.vehicle_type}</td><td>{v.max_gvw_kg?.toLocaleString() ?? "—"}</td><td>{v.refrigerated ? "yes" : "no"}</td></tr>))}</tbody>
      </table></div>
    </section>
  );
}

function Facility({ fid, run, busy, admin }: { fid: string; run: Run; busy: boolean; admin: boolean }) {
  const [s, setS] = useState<any>(null);
  const [h, setH] = useState<any>({});
  const [d, setD] = useState<any>({ dock_type: "STANDARD", max_vehicle_weight_kg: 20000 });
  const [o, setO] = useState<any>({ kind: "BREAKDOWN", start: localInput(new Date()), end: localInput(new Date(Date.now() + 2 * 3600e3)) });
  const load = () => api(`/api/admin/facilities/${fid}/setup`).then((r) => {
    setS(r); setH({ first_slot: r.facility.first_slot, last_slot_start: r.facility.last_slot_start, slot_minutes: r.facility.slot_minutes });
    setO((x: any) => ({ ...x, dock_id: x.dock_id ?? r.docks[0]?.dock_id }));
  }).catch(() => {});
  useEffect(() => { load(); }, [fid]);
  if (!s) return <p className="muted">Loading…</p>;
  return (
    <section className="facility-grid">
      <form className="card grid-form" onSubmit={(e) => { e.preventDefault(); run(() => api(`/api/admin/facilities/${fid}/hours`, { method: "PUT", body: { ...h, slot_minutes: Number(h.slot_minutes) } }), (r: any) => `Slots republished: ${r.added} added, ${r.dropped} unused future slots removed.`).then(load); }}>
        <strong>{s.facility.facility_name} · slot hours</strong>
        <label>First slot<input type="time" required value={h.first_slot ?? ""} onChange={(e) => setH({ ...h, first_slot: e.target.value })} /></label>
        <label>Last slot starts<input type="time" required value={h.last_slot_start ?? ""} onChange={(e) => setH({ ...h, last_slot_start: e.target.value })} /></label>
        <label>Slot length (min)<input type="number" min={15} max={240} required value={h.slot_minutes ?? 60} onChange={(e) => setH({ ...h, slot_minutes: e.target.value })} /></label>
        <p className="muted small">Booked slots are kept; only unused future slots are regenerated.</p>
        <button disabled={busy}>Save hours</button>
      </form>
      <form className="card grid-form" onSubmit={(e) => { e.preventDefault(); run(() => api(`/api/admin/facilities/${fid}/docks`, { body: { ...d, max_vehicle_weight_kg: Number(d.max_vehicle_weight_kg) } }), (r: any) => `Added ${r.dock_id}; ${r.slots_published} slots published.`).then(load); }}>
        <strong>Docks</strong>
        <ul className="small">{s.docks.map((k: any) => <li key={k.dock_id}>{k.dock_code} · {k.dock_type}{k.supports_refrigerated ? " · reefer" : ""} · ≤ {k.max_vehicle_weight_kg.toLocaleString()} kg{k.provenance === "RUNTIME" ? " · added" : ""}</li>)}</ul>
        <label>Code<input required maxLength={8} value={d.dock_code ?? ""} onChange={(e) => setD({ ...d, dock_code: e.target.value })} /></label>
        <label>Type<select value={d.dock_type} onChange={(e) => setD({ ...d, dock_type: e.target.value })}>{["STANDARD", "HEAVY", "REEFER"].map((t) => <option key={t}>{t}</option>)}</select></label>
        <label>Max vehicle weight (kg)<input type="number" min={1000} max={80000} value={d.max_vehicle_weight_kg} onChange={(e) => setD({ ...d, max_vehicle_weight_kg: e.target.value })} /></label>
        <button disabled={busy}>Add dock</button>
      </form>
      <form className="card grid-form" onSubmit={(e) => { e.preventDefault(); run(() => api("/api/admin/outages", { body: { ...o, start: new Date(o.start).toISOString(), end: new Date(o.end).toISOString() } }), (r: any) => `Outage ${r.outage_id} recorded; ${r.stale_holds.length} holds invalidated, ${r.at_risk_appointments.length} bookings flagged.`).then(load); }}>
        <strong>Outages</strong>
        <ul className="small">{s.outages.length === 0 ? <li className="muted">none upcoming</li> : s.outages.map((x: any) => <li key={x.outage_id}>{x.dock_code} {x.local} · {x.kind} · {x.reason}</li>)}</ul>
        <label>Dock<select value={o.dock_id ?? ""} onChange={(e) => setO({ ...o, dock_id: e.target.value })}>{s.docks.map((k: any) => <option key={k.dock_id} value={k.dock_id}>{k.dock_code}</option>)}</select></label>
        <label>Kind<select value={o.kind} onChange={(e) => setO({ ...o, kind: e.target.value })}>{["BREAKDOWN", "MAINTENANCE", "CAPACITY_REDUCTION"].map((t) => <option key={t}>{t}</option>)}</select></label>
        <label>From<input type="datetime-local" required value={o.start} onChange={(e) => setO({ ...o, start: e.target.value })} /></label>
        <label>Until<input type="datetime-local" required value={o.end} onChange={(e) => setO({ ...o, end: e.target.value })} /></label>
        <label>Reason<input required minLength={3} maxLength={200} value={o.reason ?? ""} onChange={(e) => setO({ ...o, reason: e.target.value })} /></label>
        <button disabled={busy}>Record outage</button>
      </form>
      {admin && (
        <div className="card">
          <strong>Base data</strong>
          <p className="small muted">Rebuilds the seed for today. Everything added here (drivers, vehicles, shipments and their bookings, docks, hours, outages) is kept. Runs automatically on the first request of each day.</p>
          <button className="ghost" disabled={busy} onClick={() => confirm("Reload today's base data?") && run(() => api("/api/admin/base/reload", { body: {} }), (r: any) => `Base data reloaded for ${r.day}; ${r.feed_items} seed events queued for later today.` + (r.demo_cast ? ` Presentation cast: ${r.demo_cast.trips} trips rebuilt for ${r.demo_cast.drivers} drivers.` : ""))}>Reload base data</button>
        </div>
      )}
    </section>
  );
}
