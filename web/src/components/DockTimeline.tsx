const START = 6 * 60, END = 22 * 60;
const pct = (hm: string) => {
  const [h, m] = hm.split(":").map(Number);
  return Math.max(0, Math.min(100, ((h * 60 + m - START) / (END - START)) * 100));
};

type Bar = { key: string; s: string; e: string; cls: string; label: string; title: string };

export default function DockTimeline({ board, highlight }: { board: any; highlight?: string }) {
  const hours = Array.from({ length: 17 }, (_, i) => 6 + i);
  const now = board.now_local as string;
  return (
    <div className="timeline" role="table" aria-label="Dock occupancy by time">
      <div className="tl-row tl-head" role="row">
        <span className="tl-dock" role="columnheader">Dock</span>
        <span className="tl-track" role="columnheader">
          {hours.map((h) => <span key={h} className="tl-hour" style={{ left: `${pct(`${h}:00`)}%` }}>{String(h).padStart(2, "0")}</span>)}
        </span>
      </div>
      {board.docks.map((d: any) => {
        const bars: Bar[] = [];
        for (const o of board.outages.filter((x: any) => x.dock_id === d.dock_id))
          bars.push({ key: o.outage_id, s: o.s, e: o.e, cls: "bar-out", label: o.kind.toLowerCase(), title: `${o.outage_id} ${o.kind} ${o.s}–${o.e}: ${o.reason}` });
        for (const c of board.claims.filter((x: any) => x.dock_id === d.dock_id)) {
          const cls = c.state === "QUARANTINED" ? "bar-quar" : c.kind === "HOLD" ? (c.hold_state === "AWAITING_WAREHOUSE" ? "bar-wait" : "bar-hold")
            : c.appt_status === "PENDING_CONFIRMATION" ? "bar-wait" : c.appt_status === "IN_PROGRESS" ? "bar-prog" : c.at_risk_reason ? "bar-risk" : "bar-conf";
          const what = c.state === "QUARANTINED" ? "quarantined legacy booking" : c.kind === "HOLD" ? (c.hold_state ?? "hold").toLowerCase() : (c.appt_status ?? "").toLowerCase();
          bars.push({ key: `${c.appointment_id ?? c.hold_id}-${c.s}`, s: c.s, e: c.e, cls: `${cls}${highlight && c.shipment_id === highlight ? " bar-hl" : ""}`,
            label: c.shipment_id?.replace("SHP", "") ?? "", title: `${c.shipment_id} ${what} ${c.s}–${c.e}${c.at_risk_reason ? ` · at risk: ${c.at_risk_reason}` : ""}` });
        }
        for (const p of board.proposals.filter((x: any) => x.dock === d.dock_code)) {
          const [s, e] = p.local.split("–");
          bars.push({ key: `p-${p.shipment_id}`, s, e, cls: `bar-prop${highlight === p.shipment_id ? " bar-hl" : ""}`, label: `${p.shipment_id.replace("SHP", "")}?`,
            title: `Proposed by the facility batch (not booked): ${p.shipment_id} ${p.local} · ${p.reason_codes.join(", ")}` });
        }
        return (
          <div className="tl-row" role="row" key={d.dock_id}>
            <span className="tl-dock" role="rowheader"><strong>{d.dock_code}</strong> <span className="muted">{d.dock_type.toLowerCase()} · {(d.max_vehicle_weight_kg / 1000).toFixed(0)} t</span></span>
            <span className="tl-track" role="cell">
              {bars.map((b) => (
                <span key={b.key} className={`bar ${b.cls}`} style={{ left: `${pct(b.s)}%`, width: `${Math.max(0.8, pct(b.e) - pct(b.s))}%` }} title={b.title} aria-label={b.title}>
                  <span className="bar-label">{b.label}</span>
                </span>
              ))}
              <span className="tl-now" style={{ left: `${pct(now)}%` }} aria-hidden />
            </span>
          </div>
        );
      })}
      <ul className="legend" aria-label="Legend">
        <li><span className="bar bar-conf" /> confirmed</li><li><span className="bar bar-risk" /> confirmed, at risk</li>
        <li><span className="bar bar-prog" /> unloading</li><li><span className="bar bar-wait" /> pending / awaiting warehouse</li>
        <li><span className="bar bar-hold" /> held</li><li><span className="bar bar-prop" /> batch proposal (not booked)</li>
        <li><span className="bar bar-out" /> outage</li><li><span className="bar bar-quar" /> quarantined legacy</li>
      </ul>
    </div>
  );
}
