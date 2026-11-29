import { useEffect, useState } from "react";
import RichText from "../components/RichText";
import { api, session } from "../api";

/** Coordinator view of every driver chat at the facility, live. */
export default function Conversations() {
  const me = session()!.me;
  const [fid, setFid] = useState(me.facility_id ?? "FAC-JAI-01");
  const [list, setList] = useState<any[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [v, setV] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = () => api(`/api/coordinator/facilities/${fid}/conversations`).then((r) => { setList(r.conversations); setErr(null); }).catch((e) => setErr(e.message));
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, [fid]);
  useEffect(() => {
    if (!sel) { setV(null); return; }
    const get = () => api(`/api/coordinator/conversations/${sel}`).then(setV).catch((e) => setErr(e.message));
    get(); const t = setInterval(get, 5000); return () => clearInterval(t);
  }, [sel]);

  return (
    <div className="convs">
      <aside className="conv-list" aria-label="Driver conversations">
        <div className="row">
          <strong>Driver chats</strong>
          {me.role === "DEMO_ADMIN" && (
            <select aria-label="Facility" value={fid} onChange={(e) => { setFid(e.target.value); setSel(null); }}>
              <option value="FAC-JAI-01">Jaipur DC</option><option value="FAC-GGN-01">Gurugram</option>
            </select>
          )}
        </div>
        {err && <p className="error">{err}</p>}
        {list.length === 0 && <p className="muted small">No driver chats yet. They appear here as soon as a driver writes.</p>}
        {list.map((c) => (
          <button key={c.conversation_id} className={`queue-item ${sel === c.conversation_id ? "active" : ""}`} onClick={() => setSel(c.conversation_id)}>
            <span className="row"><strong>{c.driver_name ?? c.driver_id}</strong><span className="muted small">{c.last_at}</span></span>
            <span className="small">{c.order_reference ?? "trip not chosen yet"} · {c.script !== "Latin" ? c.script + " · " : ""}{c.status}</span>
            <span className="small muted clamp">{c.last_role === "DRIVER" ? "🚚 " : "↩ "}{(c.last_text ?? "").replace(/\*\*/g, "")}</span>
            <span className="small">
              {c.eta?.local && <span className="pill">ETA {c.eta.local}</span>}
              {c.booking_status && <span className="pill pill-ok">{c.booking_status} {c.dock_code} {c.booking_start}</span>}
              {c.case_id && <span className="pill pill-risk">case {c.case_status}</span>}
              {c.pending_question && <span className="pill pill-wait">awaiting driver</span>}
            </span>
          </button>
        ))}
      </aside>
      <section className="conv-detail">
        {!v ? <p className="muted">Select a chat to see the full conversation and what the backend recorded.</p> : (
          <>
            <h2>{v.driver?.display_name ?? v.driver?.driver_id} <span className="muted small">{v.driver?.phone} · {v.shipment_id ?? "no trip chosen"}</span></h2>
            <div className="facts small">
              <span>Status <strong>{v.status}</strong></span>
              {v.state?.eta && <span>ETA <strong>{v.state.eta.local}</strong> ({v.state.eta.confidence})</span>}
              {v.state?.constraints?.earliest_start && <span>Earliest {new Date(v.state.constraints.earliest_start).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" })}</span>}
              {v.state?.constraints?.latest_finish && <span>Latest {new Date(v.state.constraints.latest_finish).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" })} ({v.state.constraints.latest_meaning})</span>}
              {v.state?.confirmed && <span>Booked <strong>{v.state.confirmed.dock} {v.state.confirmed.local}</strong></span>}
              {v.case && <span>Case <a href="#/desk">{v.case.case_id}</a> · {v.case.status} · {v.case.owner_role}</span>}
              <span>Model calls {v.model_calls} · tool calls {v.tool_calls}</span>
            </div>
            <ol className="transcript">
              {v.turns.map((t: any) => (
                <li key={t.turn_id} className={`turn turn-${t.role.toLowerCase()}`}>
                  <span className="muted small">{t.at} · {t.role}{t.mode && t.role !== "DRIVER" ? ` · ${t.mode}` : ""}{t.guard ? ` · guard ${t.guard}` : ""}</span>
                  <p><RichText text={t.text} /></p>
                  {t.tools?.length > 0 && <p className="small muted">tools: {t.tools.map((x: any) => x.tool + (x.error ? ` (${x.error})` : "")).join(", ")}</p>}
                </li>
              ))}
            </ol>
          </>
        )}
      </section>
    </div>
  );
}
