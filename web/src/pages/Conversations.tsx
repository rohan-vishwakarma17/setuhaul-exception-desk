import { useEffect, useState } from "react";
import { MessageSquareText } from "lucide-react";
import RichText from "../components/RichText";
import { api } from "../api";
import { Alert, Badge, Eyebrow } from "../components/ui";
import { FACILITIES, useFacility } from "../lib/facility";
import { cn, ist, pretty } from "../lib/utils";

/** Coordinator view of every driver chat at the facility, live — with what the backend recorded from it. */
export default function Conversations() {
  const [fid] = useFacility();
  const [list, setList] = useState<any[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [v, setV] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = () => api(`/api/coordinator/facilities/${fid}/conversations`).then((r) => { setList(r.conversations); setErr(null); }).catch((e) => setErr(e.message));
  useEffect(() => { setList(null); setSel(null); load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, [fid]);
  useEffect(() => {
    if (!sel) { setV(null); return; }
    const get = () => api(`/api/coordinator/conversations/${sel}`).then(setV).catch((e) => setErr(e.message));
    get(); const t = setInterval(get, 5000); return () => clearInterval(t);
  }, [sel]);

  return (
    <div className="space-y-6">
      <header className="border-b pb-5">
        <Eyebrow>Live · {FACILITIES[fid] ?? fid} · any language</Eyebrow>
        <h1 className="mt-1 text-4xl leading-none sm:text-5xl">Driver chats</h1>
      </header>
      {err && <Alert>{err}</Alert>}
      <div className="grid gap-6 lg:grid-cols-[minmax(280px,380px)_1fr]">
        <aside className="h-fit max-h-[75vh] overflow-y-auto border bg-card" aria-label="Driver conversations">
          {list === null && <p className="p-4 text-sm text-muted-foreground">Loading…</p>}
          {list?.length === 0 && <p className="p-4 text-sm text-muted-foreground">No driver chats yet. They appear here as soon as a driver writes.</p>}
          {list?.map((c) => (
            <button key={c.conversation_id} type="button" onClick={() => setSel(c.conversation_id)} aria-pressed={sel === c.conversation_id}
              className={cn("block w-full cursor-pointer border-b px-4 py-3 text-left transition-colors last:border-0",
                sel === c.conversation_id ? "bg-accent shadow-[inset_3px_0_0_var(--primary)]" : "hover:bg-muted/40")}>
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-sm font-semibold">{c.driver_name ?? c.driver_id}</span>
                <span className="font-mono text-[10px] text-muted-foreground">{c.last_at}</span>
              </div>
              <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">
                {c.order_reference ?? "trip not chosen yet"}{c.script && c.script !== "Latin" ? ` · ${c.script}` : ""} · {pretty(c.status)}
              </div>
              <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">{c.last_role === "DRIVER" ? "🚚 " : "↩ "}{(c.last_text ?? "").replace(/\*\*/g, "")}</p>
              <div className="mt-1.5 flex flex-wrap gap-1">
                {c.eta?.local && <Badge variant="secondary">ETA {c.eta.local}</Badge>}
                {c.booking_status && <Badge variant="confirmed">{pretty(c.booking_status)} {c.dock_code} {c.booking_start}</Badge>}
                {c.case_id && <Badge variant="escalated">case {pretty(c.case_status)}</Badge>}
                {c.pending_question && <Badge variant="pending">awaiting driver</Badge>}
              </div>
            </button>
          ))}
        </aside>

        <section className="min-w-0 border bg-card">
          {!v ? (
            <div className="flex h-full min-h-[300px] flex-col items-center justify-center gap-2 p-6 text-center text-sm text-muted-foreground">
              <MessageSquareText className="h-6 w-6" /> Select a chat to see the full conversation and what the backend recorded.
            </div>
          ) : (
            <>
              <div className="border-b px-5 py-4">
                <h2 className="text-lg font-semibold">{v.driver?.display_name ?? v.driver?.driver_id}
                  <span className="ml-2 font-mono text-xs font-normal text-muted-foreground">{v.driver?.phone} · {v.shipment_id ?? "no trip chosen"}</span></h2>
                <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2 xl:grid-cols-4">
                  <Fact k="Status" v={pretty(v.status)} />
                  <Fact k="Recorded ETA" v={v.state?.eta ? `${v.state.eta.local}${v.state.eta.confidence ? ` (${pretty(v.state.eta.confidence)})` : ""}` : "—"} />
                  <Fact k="Driver limits" v={[v.state?.constraints?.earliest_start && `after ${ist(v.state.constraints.earliest_start)}`,
                    v.state?.constraints?.latest_finish && `by ${ist(v.state.constraints.latest_finish)} (${pretty(v.state.constraints.latest_meaning)})`].filter(Boolean).join(" · ") || "none"} />
                  <Fact k="Booked" v={v.state?.confirmed ? `${v.state.confirmed.dock} ${v.state.confirmed.local}` : "—"} />
                </div>
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 font-mono text-[10px] text-muted-foreground">
                  {v.case && <span>Case <a className="text-primary underline" href="#/escalations">{v.case.case_id}</a> · {pretty(v.case.status)} · {pretty(v.case.owner_role)}</span>}
                  <span>Model calls {v.model_calls} · tool calls {v.tool_calls}</span>
                </div>
              </div>
              <ol className="max-h-[60vh] space-y-3 overflow-y-auto p-4">
                {v.turns.map((t: any) => (
                  <li key={t.turn_id} className={cn("max-w-[85%] rounded-lg border p-3 text-sm", t.role === "DRIVER" ? "ml-auto bg-secondary" : t.role === "OPERATIONS" ? "bg-signal-coord" : t.role === "SYSTEM" ? "bg-muted/60" : "bg-card")}>
                    <div className="mb-1 font-mono text-[10px] uppercase text-muted-foreground">{t.at} · {t.role}{t.mode && t.role !== "DRIVER" ? ` · ${t.mode}` : ""}{t.guard ? ` · guard ${t.guard}` : ""}</div>
                    <p className="pre leading-relaxed"><RichText text={t.text} /></p>
                    {t.tools?.length > 0 && <p className="mt-1.5 font-mono text-[10px] text-muted-foreground">tools: {t.tools.map((x: any) => x.tool + (x.error ? ` (${x.error})` : "")).join(", ")}</p>}
                  </li>
                ))}
              </ol>
            </>
          )}
        </section>
      </div>
    </div>
  );
}

function Fact({ k, v }: { k: string; v: string }) {
  return (
    <div className="rounded-md bg-muted/60 px-3 py-2">
      <div className="text-[10px] uppercase text-muted-foreground">{k}</div>
      <div className="mt-0.5 font-mono font-semibold">{v}</div>
    </div>
  );
}
