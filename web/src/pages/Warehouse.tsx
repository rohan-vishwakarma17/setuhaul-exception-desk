import { useEffect, useState } from "react";
import { api, idemKey } from "../api";

export default function Warehouse() {
  const [data, setData] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = () => api("/api/warehouse/inbox").then(setData).catch((e) => setMsg(e.message));
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, []);

  async function respond(hold_id: string, decision: string) {
    setBusy(true);
    try {
      const r = await api(`/api/warehouse/holds/${hold_id}/respond`, { body: { decision }, idem: idemKey() });
      setMsg(r.message ?? `${decision === "APPROVE" ? "Approved" : "Rejected"}: ${r.outcome}`);
    } catch (e: any) { setMsg(e.message); } finally { setBusy(false); load(); }
  }
  async function bounce(hold_id: string) {
    setBusy(true);
    try { const r = await api(`/api/warehouse/requests/${hold_id}/simulate-delivery-failure`, { body: {} }); setMsg(`Delivery failure simulated; case ${r.case_id} opened.`); }
    catch (e: any) { setMsg(e.message); } finally { setBusy(false); load(); }
  }

  return (
    <div className="warehouse">
      <p className="sandbox-banner" role="note"><strong>SIMULATED</strong> warehouse inbox. No e-mail is sent; responses here are sandbox acknowledgements, labelled as such in the audit log.</p>
      {msg && <p className="notice" role="status">{msg}</p>}
      {!data ? <p className="muted">Loading…</p> : (
        <table className="table">
          <caption>Slot requests for {data.facility_id} · scenario time {data.now_local}</caption>
          <thead><tr><th>Request</th><th>Shipment</th><th>Window</th><th>Respond by</th><th>State</th><th>Delivery</th><th>Actions</th></tr></thead>
          <tbody>
            {data.items.length === 0 && <tr><td colSpan={7} className="muted">No requests yet.</td></tr>}
            {data.items.map((i: any) => (
              <tr key={i.hold_id}>
                <td>{i.hold_id}</td><td>{i.shipment_id}</td><td>{i.dock_code} {i.local}</td><td>{i.respond_by_local}</td>
                <td><span className={`pill ${i.effective_state === "AWAITING_WAREHOUSE" ? "pill-wait" : i.effective_state === "CONFIRMED" ? "pill-ok" : "pill-risk"}`}>{i.effective_state.replace("_", " ").toLowerCase()}</span></td>
                <td>{i.delivery_state?.toLowerCase()}</td>
                <td className="row">
                  {i.effective_state === "AWAITING_WAREHOUSE" && <>
                    <button onClick={() => respond(i.hold_id, "APPROVE")} disabled={busy}>Approve</button>
                    <button onClick={() => respond(i.hold_id, "REJECT")} disabled={busy}>Reject</button>
                    <button className="ghost" onClick={() => bounce(i.hold_id)} disabled={busy}>Simulate bounce</button>
                  </>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
