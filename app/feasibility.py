"""The one feasibility function. Used for options, selection, commit, approval and the scheduler.

check() returns a per-rule verdict for one shipment on one dock interval [start, start + unload).
  FAIL        - cannot be offered (physical, rule or authority-free hard constraint)
  UNRESOLVED  - may be shown with the uncertainty labelled, but cannot be committed
  PASS / INFO - satisfied / informational
Human approval cannot turn a FAIL on INTERVAL_FREE, DOCK_TYPE, CARGO_WEIGHT or DOCK_OUTAGE into a PASS.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
CLOSED_STATUSES = ("CANCELLED", "COMPLETED", "IN_DOCK")
MEANINGS = ("GATE_OUT", "UNLOAD_END", "UNLOAD_START", "UNKNOWN")


@dataclass
class Constraints:
    earliest_start: datetime | None = None
    latest_finish: datetime | None = None
    latest_meaning: str = "UNKNOWN"

    def to_json(self) -> dict:
        return {"earliest_start": self.earliest_start.isoformat() if self.earliest_start else None,
                "latest_finish": self.latest_finish.isoformat() if self.latest_finish else None,
                "latest_meaning": self.latest_meaning}

    @staticmethod
    def from_json(d: dict | None) -> "Constraints":
        d = d or {}
        p = lambda v: datetime.fromisoformat(v) if v else None  # noqa: E731
        m = d.get("latest_meaning") or "UNKNOWN"
        if m not in MEANINGS:
            raise ValueError(f"latest_meaning must be one of {MEANINGS}")
        return Constraints(p(d.get("earliest_start")), p(d.get("latest_finish")), m)


@dataclass
class Release:
    release_at: datetime | None
    basis: datetime | None
    source_kind: str
    confidence: str
    precision: str
    ref: str
    observed: bool


@dataclass
class Rule:
    code: str
    status: str
    detail: str


@dataclass
class Verdict:
    shipment_id: str
    dock_id: str
    dock_code: str
    slot_id: str | None
    start: datetime
    end: datetime
    rules: list[Rule] = field(default_factory=list)

    @property
    def showable(self) -> bool:
        return all(r.status != "FAIL" for r in self.rules)

    @property
    def committable(self) -> bool:
        return all(r.status not in ("FAIL", "UNRESOLVED") for r in self.rules)

    def failing(self) -> list[str]:
        return [r.code for r in self.rules if r.status == "FAIL"]

    def unresolved(self) -> list[str]:
        return [r.code for r in self.rules if r.status == "UNRESOLVED"]

    def to_json(self) -> dict:
        return {"shipment_id": self.shipment_id, "dock_id": self.dock_id, "dock_code": self.dock_code, "slot_id": self.slot_id,
                "start": self.start.isoformat(), "end": self.end.isoformat(), "showable": self.showable,
                "committable": self.committable, "rules": [asdict(r) for r in self.rules]}


def hm(d: datetime | None) -> str:
    return d.astimezone(IST).strftime("%H:%M") if d else "-"


def day_label(d: datetime, now: datetime) -> str:
    """'today' / 'tomorrow' / 'Tue 01 Dec' relative to the clock (live or scenario), in facility local time."""
    delta = (d.astimezone(IST).date() - now.astimezone(IST).date()).days
    return "today" if delta == 0 else "tomorrow" if delta == 1 else "yesterday" if delta == -1 else d.astimezone(IST).strftime("%a %d %b")


class Snapshot:
    """All state for one facility at the scenario clock, read in one transaction."""

    def __init__(self, conn, facility_id: str, clock: datetime):
        self.clock, self.facility_id = clock, facility_id
        def q(sql, *a):
            cur = conn.execute(sql, a)
            names = [d.name for d in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]
        self.facility = q("SELECT * FROM ops.facilities WHERE facility_id = %s", facility_id)[0]
        self.policy = q("SELECT * FROM ops.facility_policy WHERE facility_id = %s", facility_id)[0]
        self.version = q("SELECT version FROM ops.facility_version WHERE facility_id = %s", facility_id)[0]["version"]
        self.docks = {d["dock_id"]: d for d in q("SELECT * FROM ops.docks WHERE facility_id = %s", facility_id)}
        self.slots = q("SELECT * FROM ops.slots WHERE facility_id = %s ORDER BY starts_at", facility_id)
        self.slot_at = {(s["dock_id"], s["starts_at"]): s for s in self.slots}
        self.outages = q("SELECT o.* FROM ops.outages o JOIN ops.docks d USING (dock_id) WHERE d.facility_id = %s", facility_id)
        # Live claims. A hold past its authoritative expiry no longer occupies capacity, swept or not.
        self.claims = q("""SELECT c.*, h.expires_at, h.state AS hold_state FROM ops.claims c LEFT JOIN ops.holds h USING (hold_id)
                           WHERE c.facility_id = %s AND c.state = 'ACTIVE'
                             AND (c.hold_id IS NULL OR h.expires_at > %s)""", facility_id, clock)
        self.shipments = {s["shipment_id"]: s for s in q("SELECT * FROM ops.shipments WHERE destination_facility_id = %s", facility_id)}
        self.checkins = {k["shipment_id"]: k for k in q("SELECT * FROM ops.checkins WHERE facility_id = %s", facility_id)}
        self.etas: dict[str, list[dict]] = {}
        for e in q("""SELECT e.* FROM ops.eta_events e JOIN ops.shipments s USING (shipment_id)
                      WHERE s.destination_facility_id = %s AND e.recorded_ts <= %s ORDER BY e.recorded_ts, e.eta_event_id""",
                   facility_id, clock):
            self.etas.setdefault(e["shipment_id"], []).append(e)
        self.current_appt = {a["shipment_id"]: a for a in q(
            """SELECT * FROM ops.appointments WHERE facility_id = %s AND is_current
               AND status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')""", facility_id)}

    # ------------------------------------------------------------------ release time (decision 3)
    def release(self, sid: str) -> Release:
        allowance = timedelta(minutes=self.policy["gate_to_dock_min"])
        k = self.checkins.get(sid)
        if k and k["gate_in_ts"] and k["gate_in_ts"] <= self.clock:
            return Release(k["gate_in_ts"] + allowance, k["gate_in_ts"], "GATE_OBSERVED", "HIGH", "POINT", "checkins.gate_in_ts", True)
        events = [e for e in self.etas.get(sid, []) if e["source_kind"] != "PLAN"]
        if events:
            e = events[-1]
            if e["precision"] == "DELAY_ONLY" or e["eta_start"] is None:
                return Release(None, None, e["source_kind"], "UNKNOWN", "DELAY_ONLY", e["eta_event_id"], False)
            basis = e["eta_end"] if e["precision"] == "RANGE" else e["eta_start"]
            return Release(basis + allowance, basis, e["source_kind"], e["confidence"], e["precision"], e["eta_event_id"], False)
        plan = self.shipments[sid]["original_eta_ts"]
        return Release(plan + allowance, plan, "PLAN", "MEDIUM", "POINT", "shipments.original_eta_ts", False)

    def in_progress(self) -> list[tuple[str, datetime, datetime, str]]:
        """Trucks in a dock without an observed unload end: fixed work with a conservative end."""
        out = []
        buf = timedelta(minutes=self.policy["in_progress_buffer_min"])
        for sid, k in self.checkins.items():
            if k["dock_in_ts"] and not k["unload_end_ts"] and k["actual_dock_id"]:
                unload = timedelta(minutes=self.shipments[sid]["expected_unload_min"])
                expected = (k["unload_start_ts"] or k["dock_in_ts"]) + unload
                out.append((k["actual_dock_id"], k["dock_in_ts"], max(expected, self.clock + buf), sid))
        return out

    # ------------------------------------------------------------------ the feasibility check (decision 4)
    def check(self, sid: str, dock_id: str, start: datetime, cons: Constraints | None = None,
              ignore_hold_id: str | None = None) -> Verdict:
        cons = cons or Constraints()
        s, d, pol = self.shipments.get(sid), self.docks.get(dock_id), self.policy
        if s is None or d is None:
            raise KeyError("shipment or dock not in this facility snapshot")
        end = start + timedelta(minutes=s["expected_unload_min"])
        slot = self.slot_at.get((dock_id, start))
        v = Verdict(sid, dock_id, d["dock_code"], slot["slot_id"] if slot else None, start, end)
        add = lambda code, ok, detail, soft=False: v.rules.append(  # noqa: E731
            Rule(code, "PASS" if ok else ("UNRESOLVED" if soft else "FAIL"), detail))

        add("SHIPMENT_STATE", s["current_status"] not in CLOSED_STATUSES, f"shipment {s['current_status']}")
        add("FACILITY_MATCH", s["destination_facility_id"] == d["facility_id"], f"{s['destination_facility_id']} vs {d['facility_id']}")
        need = s["required_dock_type"]
        type_ok = need == "ANY" or need == d["dock_type"] or not pol["exact_dock_type"]
        if s["temperature_control_required"] and not d["supports_refrigerated"]:
            type_ok = False
        if pol["heavy_threshold_kg"] and s["load_weight_kg"] > pol["heavy_threshold_kg"] and d["dock_type"] != "HEAVY":
            type_ok = False
        add("DOCK_TYPE", type_ok, f"needs {need}{' reefer' if s['temperature_control_required'] else ''}; dock {d['dock_code']} is {d['dock_type']}")
        add("CARGO_WEIGHT", s["load_weight_kg"] <= d["max_vehicle_weight_kg"],
            f"cargo {s['load_weight_kg']:,} kg vs dock vehicle limit {d['max_vehicle_weight_kg']:,} kg")
        gvw = s["verified_gvw_kg"]
        if gvw is None:
            v.rules.append(Rule("GROSS_WEIGHT", "UNRESOLVED", "gross vehicle weight not verified (cargo alone cannot prove it)"))
        else:
            add("GROSS_WEIGHT", gvw <= d["max_vehicle_weight_kg"], f"verified GVW {gvw:,} kg ({s['gvw_provenance'] or 'verified'})")

        rel = self.release(sid)
        if rel.release_at is None:
            v.rules.append(Rule("RELEASE", "UNRESOLVED", "arrival time unknown (delay without a usable ETA)"))
        else:
            add("RELEASE", start >= rel.release_at,
                f"ready {hm(rel.release_at)} = {rel.source_kind} {hm(rel.basis)} + {pol['gate_to_dock_min']} min gate-to-dock")
        add("ETA_CONFIDENCE", rel.confidence in ("HIGH", "MEDIUM") and rel.precision != "DELAY_ONLY",
            f"{rel.source_kind} {rel.precision} confidence {rel.confidence} ({rel.ref})", soft=True)
        add("NOT_IN_PAST", start >= self.clock, f"clock {hm(self.clock)}")
        if cons.earliest_start:
            add("DRIVER_EARLIEST", start >= cons.earliest_start, f"driver earliest {hm(cons.earliest_start)}")

        local = start.astimezone(IST)
        open_at = local.replace(hour=self.facility["open_time"].hour, minute=self.facility["open_time"].minute, second=0)
        close_at = local.replace(hour=self.facility["close_time"].hour, minute=self.facility["close_time"].minute, second=0)
        add("FACILITY_HOURS", start >= open_at and end <= close_at,
            f"open {self.facility['open_time']:%H:%M}-{self.facility['close_time']:%H:%M}, service {hm(start)}-{hm(end)}")
        if pol["last_new_start"]:
            lt = local.time().replace(tzinfo=None)
            ok = lt <= pol["last_new_start"] if pol["last_start_inclusive"] else lt < pol["last_new_start"]
            add("LAST_NEW_START", ok, f"facility last new start {pol['last_new_start']:%H:%M} (later needs manual approval)")

        if cons.latest_finish:
            exit_ = timedelta(minutes=pol["exit_allowance_min"])
            L = cons.latest_finish
            tests = {"UNLOAD_START": start <= L, "UNLOAD_END": end <= L, "GATE_OUT": end + exit_ <= L}
            m = cons.latest_meaning
            if m in tests:
                add("DRIVER_LATEST", tests[m], f"{m.lower()} by {hm(L)}")
            elif tests["GATE_OUT"]:
                v.rules.append(Rule("DRIVER_LATEST", "UNRESOLVED", f"fits even as gate-out by {hm(L)}, but meaning not confirmed"))
            elif tests["UNLOAD_START"]:
                v.rules.append(Rule("DRIVER_LATEST", "UNRESOLVED", f"fits only if {hm(L)} is a start time, not a finish"))
            else:
                add("DRIVER_LATEST", False, f"cannot finish by {hm(L)} under any meaning")

        add("SLOT_PUBLISHED", slot is not None and slot["slot_status"] == "OPEN",
            "published open window" if slot and slot["slot_status"] == "OPEN"
            else (f"slot {slot['slot_status']}: {slot['block_reason']}" if slot else "not on the published grid"))
        hits = [o for o in self.outages if o["dock_id"] == dock_id and o["during"].lower < end and start < o["during"].upper]
        add("DOCK_OUTAGE", not hits, "; ".join(f"{o['outage_id']} {o['kind']} {hm(o['during'].lower)}-{hm(o['during'].upper)}" for o in hits) or "none")
        own = self.current_appt.get(sid)
        clash = [c for c in self.claims if c["dock_id"] == dock_id and c["during"].lower < end and start < c["during"].upper
                 and c["shipment_id"] != sid and (ignore_hold_id is None or c["hold_id"] != ignore_hold_id)]
        add("INTERVAL_FREE", not clash, "; ".join(
            f"{c['kind'].lower()} {hm(c['during'].lower)}-{hm(c['during'].upper)}" for c in clash) or "no active claim overlaps")
        busy = [x for x in self.in_progress() if x[0] == dock_id and x[1] < end and start < x[2] and x[3] != sid]
        add("IN_PROGRESS_PROTECTED", not busy, "; ".join(f"truck unloading until ≥ {hm(x[2])}" for x in busy) or "none")
        if own and own["dock_id"] == dock_id and own["service"].lower == start:
            v.rules.append(Rule("SAME_AS_CURRENT", "FAIL", "this is the current booking"))
        return v

    def candidates(self, sid: str, cons: Constraints | None = None, limit: int = 3,
                   window_hours: float = 6) -> tuple[list[Verdict], list[Verdict]]:
        """Published windows for this shipment from its release time. Returns (showable, rejected)."""
        rel = self.release(sid)
        lo = max(self.clock, rel.release_at or self.clock, (cons.earliest_start if cons and cons.earliest_start else self.clock))
        lo_floor = lo.replace(minute=0, second=0)
        hi = lo + timedelta(hours=window_hours)
        ok, bad = [], []
        for sl in self.slots:
            if sl["starts_at"] < lo_floor or sl["starts_at"] > hi:
                continue
            v = self.check(sid, sl["dock_id"], sl["starts_at"], cons)
            (ok if v.showable else bad).append(v)
        ok.sort(key=lambda v: (v.start, not v.committable, v.dock_code))
        return ok[:limit], bad
