"""Build the runtime schema (ops.*) from source.* as knowable at an injected clock.

Only rows recorded at or before the clock are used. Where the snapshot overwrote a row after the
clock, the earlier state is derived and the difference is written to ops.fixture_log. Legacy
conflicts are represented conservatively and flagged, never deleted or "fixed".

  python -m app.fixture --fixture morning           # 09:36, SHP1006 has just reported
  python -m app.fixture --fixture morning --extra race10
"""
from __future__ import annotations

import argparse
import re
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.range import Range

from app.settings import pg_kwargs, settings

IST = timezone(timedelta(hours=5, minutes=30))
ACTIVE = ("PENDING_CONFIRMATION", "CONFIRMED", "IN_PROGRESS")
PRIORITY_RANK = {"CRITICAL": 4, "HIGH": 3, "NORMAL": 2, "LOW": 1}

FIXTURES = {
    "early0825": datetime(2026, 8, 4, 8, 25, tzinfo=IST), # SHP1003 at the gate 40 min early (MSG012, EXC007)
    "msg001": datetime(2026, 8, 4, 9, 34, tzinfo=IST),    # MSG001 arrives
    "morning": datetime(2026, 8, 4, 9, 36, tzinfo=IST),   # after ETA006 and the MSG015 retry
    "batch0955": datetime(2026, 8, 4, 9, 55, tzinfo=IST), # four delayed trucks compete; APT1014A pending
    "evening": datetime(2026, 8, 4, 16, 30, tzinfo=IST),  # SHP1015 reefer escalation
}

# Demo assumptions (docs/01 ledger). Labelled; not client facts.
POLICY = {
    "FAC-JAI-01": dict(authority="COMPANY_OPERATED", gate_to_dock_min=15, exit_allowance_min=10, hold_ttl_min=5,
                       warehouse_window_min=30, provenance="ASSUMPTION: product decision 2026-11-28 (docs/01 §1.10)"),
    "FAC-GGN-01": dict(authority="THIRD_PARTY", gate_to_dock_min=15, exit_allowance_min=10, hold_ttl_min=5,
                       warehouse_window_min=30, provenance="ASSUMPTION: product decision 2026-11-28 (docs/01 §1.10)"),
}
# Synthetic verified gross vehicle weights so a commit is demonstrable (U03). Invented, labelled.
SYNTHETIC_GVW = {"SHP1006": 13500, "SHP1012": 14000, "SHP1013": 23500, "SHP1021": 12000}

RACE_ORIGINAL_SLOTS = ["SLOT-JAI-008", "SLOT-JAI-009", "SLOT-JAI-010", "SLOT-JAI-022", "SLOT-JAI-023",
                       "SLOT-JAI-024", "SLOT-JAI-036", "SLOT-JAI-037", "SLOT-JAI-038", "SLOT-JAI-050"]
RACE_TARGET_SLOT = "SLOT-JAI-021"   # D2 14:00-15:00, feasible for every race contender
OPS_TABLES = ["chat_turns", "conversations", "cases", "jobs", "batch_runs", "contacts", "pii_terms", "requests", "race_barrier", "principals", "audit_log", "outbox", "idempotency", "claims", "holds", "quotes",
              "appointments", "outages", "eta_events", "checkins", "shipments", "drivers", "slots", "docks",
              "facility_version", "facility_policy", "facilities", "fixture_log", "clock"]


class Builder:
    def __init__(self, conn: psycopg.Connection, name: str, clock: datetime):
        self.c, self.name, self.clock = conn, name, clock

    def log(self, kind: str, entity: str, eid: str, detail: str) -> None:
        self.c.execute("INSERT INTO ops.fixture_log (fixture, clock, kind, entity, entity_id, detail) VALUES (%s,%s,%s,%s,%s,%s)",
                       (self.name, self.clock, kind, entity, eid, detail))

    def rows(self, sql: str, *args) -> list[dict]:
        cur = self.c.execute(sql, args)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    # ------------------------------------------------------------------ reference data
    def reference(self) -> None:
        clock = self.clock
        self.c.execute("TRUNCATE " + ", ".join(f"ops.{t}" for t in OPS_TABLES) + " RESTART IDENTITY CASCADE")
        self.c.execute("INSERT INTO ops.clock (id, scenario_now, fixture) VALUES (1, %s, %s)", (clock, self.name))
        self.c.execute("""INSERT INTO ops.facilities SELECT facility_id, facility_name, timezone, open_time, close_time, 'SEED'
                          FROM source.facilities""")
        # Slot generation settings read from the seed's own published slots (first start, last start, usual length).
        self.c.execute("""UPDATE ops.facilities f SET first_slot = x.first, last_slot_start = x.last, slot_minutes = x.mins
                          FROM (SELECT facility_id, min((slot_start_ts AT TIME ZONE 'Asia/Kolkata')::time) AS first,
                                       max((slot_start_ts AT TIME ZONE 'Asia/Kolkata')::time) AS last,
                                       mode() WITHIN GROUP (ORDER BY extract(epoch FROM slot_end_ts - slot_start_ts) / 60)::int AS mins
                                FROM source.appointment_slots GROUP BY facility_id) x WHERE x.facility_id = f.facility_id""")
        rules = {(r["facility_id"], r["rule_type"]): r["rule_value"] for r in self.rows(
            "SELECT facility_id, rule_type, rule_value FROM source.facility_rules WHERE active_flag = 1")}
        for fid, p in POLICY.items():
            last = rules.get((fid, "LAST_NEW_START_TIME"))
            heavy = rules.get((fid, "HEAVY_DOCK_REQUIRED_KG"))
            grace = rules.get((fid, "NO_SHOW_GRACE_MIN"))      # facility-local: JAI RULE002 30, GGN RULE006 20
            self.c.execute("""INSERT INTO ops.facility_policy (facility_id, authority, gate_to_dock_min, exit_allowance_min,
                              hold_ttl_min, warehouse_window_min, last_new_start, last_start_inclusive, heavy_threshold_kg,
                              no_show_grace_min, no_show_watch_from, provenance)
                              VALUES (%s,%s,%s,%s,%s,%s,%s,true,%s,%s,%s,%s)""",
                           (fid, p["authority"], p["gate_to_dock_min"], p["exit_allowance_min"], p["hold_ttl_min"],
                            p["warehouse_window_min"], last, int(heavy) if heavy else None, int(grace) if grace else None,
                            self.clock, p["provenance"]))
            self.c.execute("INSERT INTO ops.facility_version (facility_id) VALUES (%s)", (fid,))
        self.c.execute("""INSERT INTO ops.docks SELECT dock_id, facility_id, dock_code, dock_type, supports_refrigerated = 1,
                          max_vehicle_weight_kg, 'SEED' FROM source.docks""")
        later_events = self.rows("SELECT * FROM source.dock_status_events WHERE created_at > %s", clock)
        for s in self.rows("SELECT * FROM source.appointment_slots ORDER BY slot_id"):
            status, prov = s["slot_status"], "SEED"
            if status == "BLOCKED" and any(e["dock_id"] == s["dock_id"] and e["event_start_ts"] < s["slot_end_ts"]
                                           and (e["event_end_ts"] or s["slot_end_ts"]) > s["slot_start_ts"] for e in later_events):
                status, prov = "OPEN", "SEED_DERIVED"
                self.log("DERIVED_STATE", "slots", s["slot_id"], "BLOCKED by a dock event recorded after the clock; OPEN at clock")
            self.c.execute("INSERT INTO ops.slots VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                           (s["slot_id"], s["facility_id"], s["dock_id"], s["slot_start_ts"], s["slot_end_ts"], status,
                            s["block_reason"] if status == "BLOCKED" else None, prov))
        # Names and phones are copied so drivers can sign in by phone and coordinators can recognise them (seen only by
        # signed-in, linked accounts; masked before any model call). Phones normalised to E.164.
        self.c.execute("""INSERT INTO ops.drivers (driver_id, carrier_id, provenance, display_name, phone, active)
                          SELECT driver_id, carrier_id, 'SEED', driver_name, '+' || regexp_replace(phone, '[^0-9]', '', 'g'),
                                 driver_status = 'ACTIVE' FROM source.drivers""")

    # ------------------------------------------------------------------ shipments, check-ins, ETAs, outages
    def shipments(self) -> None:
        clock = self.clock
        cancels = {r["shipment_id"]: r["cancelled_at"] for r in self.rows(
            "SELECT shipment_id, cancelled_at FROM source.appointments WHERE cancellation_reason = 'Shipment cancelled'")}
        for s in self.rows("SELECT * FROM source.shipments ORDER BY shipment_id"):
            status, prov = s["current_status"], "SEED"
            if s["updated_at"] > clock:
                departed = s["actual_departure_ts"] and s["actual_departure_ts"] <= clock
                if status == "CANCELLED" and (s["shipment_id"] not in cancels or cancels[s["shipment_id"]] > clock):
                    status = "IN_TRANSIT" if departed else "ASSIGNED"
                elif status == "IN_TRANSIT" and not departed:
                    status = "ASSIGNED"
                if status != s["current_status"]:
                    prov = "SEED_DERIVED"
                    self.log("DERIVED_STATE", "shipments", s["shipment_id"],
                             f"snapshot {s['current_status']} written {s['updated_at'].astimezone(IST):%H:%M}; {status} at clock")
            gvw = SYNTHETIC_GVW.get(s["shipment_id"])
            self.c.execute("""INSERT INTO ops.shipments VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                           (s["shipment_id"], s["order_reference"], s["driver_id"], s["vehicle_id"], s["destination_facility_id"],
                            s["load_weight_kg"], s["required_dock_type"], s["temperature_control_required"] == 1,
                            s["priority_code"], PRIORITY_RANK[s["priority_code"]], s["expected_unload_min"], status,
                            s["original_eta_ts"], gvw, "SYNTHETIC:gvw-demo (invented, for a demonstrable commit)" if gvw else None, prov))
            if gvw:
                self.log("SYNTHETIC", "shipments", s["shipment_id"], f"verified_gvw_kg={gvw} is synthetic")

        for k in self.rows("SELECT * FROM source.facility_checkins"):
            if not k["gate_in_ts"] or k["gate_in_ts"] > clock:
                self.log("EXCLUDED_LATER", "checkins", k["shipment_id"], "gate-in after clock")
                continue
            f = {c: (k[c] if k[c] and k[c] <= clock else None) for c in ("dock_in_ts", "unload_start_ts", "unload_end_ts", "gate_out_ts")}
            self.c.execute("INSERT INTO ops.checkins VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                           (k["shipment_id"], k["facility_id"], k["gate_in_ts"], f["dock_in_ts"], f["unload_start_ts"],
                            f["unload_end_ts"], f["gate_out_ts"], k["queue_state"],
                            k["actual_dock_id"] if f["dock_in_ts"] else None, "SEED" if k["updated_at"] <= clock else "SEED_DERIVED"))

        # ETA events: plan, recorded driver updates, and the unlabelled latest_eta_ts field (audit A02)
        msgs = self.rows("""SELECT m.chat_message_id, m.message_ts, m.extracted_eta_ts, t.shipment_id FROM source.chat_messages m
                            JOIN source.chat_threads t USING (thread_id) WHERE m.sender_type = 'DRIVER' AND m.is_duplicate = 0""")
        for s in self.rows("SELECT shipment_id, original_eta_ts, created_at FROM source.shipments"):
            self.c.execute("""INSERT INTO ops.eta_events VALUES (%s,%s,'PLAN','POINT',%s,%s,'MEDIUM',NULL,%s,%s,'shipments.original_eta_ts',
                              'original plan', 'SEED')""",
                           (f"PLAN-{s['shipment_id']}", s["shipment_id"], s["original_eta_ts"], s["original_eta_ts"], s["created_at"], s["created_at"]))
        for e in self.rows("SELECT * FROM source.eta_updates ORDER BY created_at"):
            if e["created_at"] > clock:
                self.log("EXCLUDED_LATER", "eta_updates", e["eta_update_id"], f"recorded {e['created_at'].astimezone(IST):%H:%M}")
                continue
            m = next((m for m in msgs if m["shipment_id"] == e["shipment_id"] and m["extracted_eta_ts"] == e["declared_eta_ts"]
                      and abs((m["message_ts"] - e["created_at"]).total_seconds()) <= 600), None)
            precision, start, end = "POINT", e["declared_eta_ts"], e["declared_eta_ts"]
            rng = re.search(r"between (\d{1,2}):(\d{2}) and (\d{1,2}):(\d{2})", e["note"] or "")
            if rng:
                h1, m1, h2, m2 = map(int, rng.groups())
                precision = "RANGE"
                start = e["declared_eta_ts"].astimezone(IST).replace(hour=h1, minute=m1)
                end = e["declared_eta_ts"].astimezone(IST).replace(hour=h2, minute=m2)
                self.log("DERIVED_STATE", "eta_updates", e["eta_update_id"], f"range {h1}:{m1:02d}-{h2}:{m2:02d} restored from note (A03)")
            self.c.execute("INSERT INTO ops.eta_events VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'SEED')",
                           (e["eta_update_id"], e["shipment_id"], e["source_type"], precision, start, end, e["confidence_code"],
                            m["message_ts"] if m else None, m["message_ts"] if m else e["created_at"], e["created_at"],
                            f"eta_updates.{e['eta_update_id']}" + (f"; chat_messages.{m['chat_message_id']}" if m else "; no driver message (A04)"),
                            e["note"]))
        for s in self.rows("""SELECT s.shipment_id, s.latest_eta_ts, s.updated_at FROM source.shipments s
                              WHERE s.latest_eta_ts IS DISTINCT FROM s.original_eta_ts
                                AND NOT EXISTS (SELECT 1 FROM source.eta_updates e WHERE e.shipment_id = s.shipment_id)"""):
            if s["updated_at"] > clock:
                continue
            self.c.execute("""INSERT INTO ops.eta_events VALUES (%s,%s,'UNRECORDED_FIELD','POINT',%s,%s,'UNKNOWN',NULL,%s,%s,
                              'shipments.latest_eta_ts (author unrecorded)', 'v_latest_eta labels this ORIGINAL_PLAN/HIGH (A02)','SEED')""",
                           (f"LATEST-{s['shipment_id']}", s["shipment_id"], s["latest_eta_ts"], s["latest_eta_ts"], s["updated_at"], s["updated_at"]))
            self.log("FLAG", "eta_events", f"LATEST-{s['shipment_id']}", "unlabelled latest_eta_ts imported as UNRECORDED_FIELD/UNKNOWN (A02)")

        for e in self.rows("SELECT d.*, f.close_time FROM source.dock_status_events d JOIN source.docks k USING (dock_id) JOIN source.facilities f USING (facility_id)"):
            if e["created_at"] > clock:
                self.log("EXCLUDED_LATER", "dock_status_events", e["dock_event_id"], f"recorded {e['created_at'].astimezone(IST):%H:%M}")
                continue
            end = e["event_end_ts"] or e["event_start_ts"].astimezone(IST).replace(hour=e["close_time"].hour, minute=e["close_time"].minute)
            self.c.execute("INSERT INTO ops.outages VALUES (%s,%s,%s,%s,%s,%s,'SEED')",
                           (e["dock_event_id"], e["dock_id"], e["event_type"], Range(e["event_start_ts"], end, "[)"), e["reason"], e["created_at"]))

    # ------------------------------------------------------------------ appointments and claims
    def appointments(self) -> None:
        clock = self.clock
        rows = self.rows("""SELECT a.*, sl.facility_id, sl.dock_id, sl.slot_start_ts, sl.slot_end_ts, s.expected_unload_min,
                                   s.load_weight_kg, d.max_vehicle_weight_kg
                            FROM source.appointments a JOIN source.appointment_slots sl USING (slot_id)
                            JOIN source.shipments s USING (shipment_id) JOIN source.docks d ON d.dock_id = sl.dock_id
                            ORDER BY a.booked_at, a.appointment_id""")
        active = []
        for a in rows:
            status, current, prov, note = a["appointment_status"], a["is_current"] == 1, "SEED", None
            if a["booked_at"] > clock:
                self.log("EXCLUDED_LATER", "appointments", a["appointment_id"], f"booked {a['booked_at'].astimezone(IST):%H:%M}")
                continue
            if a["updated_at"] > clock and status in ("CANCELLED", "NO_SHOW", "REJECTED", "COMPLETED"):
                status = "CONFIRMED" if a["confirmed_at"] and a["confirmed_at"] <= clock else "PENDING_CONFIRMATION"
                current, prov = True, "SEED_DERIVED"
                note = f"snapshot {a['appointment_status']} written {a['updated_at'].astimezone(IST):%H:%M}; {status} at clock"
                self.log("DERIVED_STATE", "appointments", a["appointment_id"], note)
            slot = Range(a["slot_start_ts"], a["slot_end_ts"], "[)")
            self.c.execute("""INSERT INTO ops.appointments (appointment_id, shipment_id, facility_id, dock_id, slot_id, service, status,
                              is_current, booking_source, booked_at, confirmed_at, cancelled_at, cancellation_reason, provenance)
                              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                           (a["appointment_id"], a["shipment_id"], a["facility_id"], a["dock_id"], a["slot_id"], slot, status, current,
                            a["booking_source"], a["booked_at"], a["confirmed_at"] if a["confirmed_at"] and a["confirmed_at"] <= clock else None,
                            a["cancelled_at"] if status == "CANCELLED" else None,
                            a["cancellation_reason"] if status == "CANCELLED" else None, prov))
            if status in ACTIVE:
                active.append(a)
                if a["load_weight_kg"] > a["max_vehicle_weight_kg"]:
                    self.flag_appt(a["appointment_id"], f"WEIGHT: {a['load_weight_kg']} kg cargo > dock limit {a['max_vehicle_weight_kg']} kg (A06)")

        # Pass 1: claim the promised slot window, oldest booking first. A physical clash = quarantine (A09).
        for a in active:
            try:
                with self.c.transaction():
                    self.c.execute("""INSERT INTO ops.claims (facility_id, dock_id, during, kind, state, shipment_id, appointment_id, note)
                                      VALUES (%s,%s,%s,'APPOINTMENT','ACTIVE',%s,%s,'legacy slot window')""",
                                   (a["facility_id"], a["dock_id"], Range(a["slot_start_ts"], a["slot_end_ts"], "[)"), a["shipment_id"], a["appointment_id"]))
            except psycopg.errors.ExclusionViolation:
                self.c.execute("""INSERT INTO ops.claims (facility_id, dock_id, during, kind, state, shipment_id, appointment_id, note)
                                  VALUES (%s,%s,%s,'APPOINTMENT','QUARANTINED',%s,%s,'overlaps an older active booking')""",
                               (a["facility_id"], a["dock_id"], Range(a["slot_start_ts"], a["slot_end_ts"], "[)"), a["shipment_id"], a["appointment_id"]))
                self.c.execute("UPDATE ops.appointments SET quarantine_reason = %s WHERE appointment_id = %s",
                               ("same dock window already held by an older active booking (A09)", a["appointment_id"]))
                self.log("QUARANTINED", "appointments", a["appointment_id"], "clashes with an older active booking on the same dock window")
        # Pass 2: extend to the full unloading interval where it overruns the slot; if that clashes, keep the slot and flag (A07).
        for a in active:
            end = a["slot_start_ts"] + timedelta(minutes=a["expected_unload_min"])
            if end <= a["slot_end_ts"]:
                continue
            claim = self.c.execute("SELECT claim_id FROM ops.claims WHERE appointment_id = %s AND state = 'ACTIVE'", (a["appointment_id"],)).fetchone()
            if not claim:
                continue
            try:
                with self.c.transaction():
                    self.c.execute("UPDATE ops.claims SET during = %s, note = 'legacy: extended to full unload interval' WHERE claim_id = %s",
                                   (Range(a["slot_start_ts"], end, "[)"), claim[0]))
                    self.c.execute("UPDATE ops.appointments SET service = %s WHERE appointment_id = %s",
                                   (Range(a["slot_start_ts"], end, "[)"), a["appointment_id"]))
            except psycopg.errors.ExclusionViolation:
                self.flag_appt(a["appointment_id"], f"SPILL: {a['expected_unload_min']} min unload overruns the slot into another booking (A07)")

        # At-risk: confirmed but unreachable (A12) or on a dock with an outage (A08)
        for r in self.rows("""SELECT a.appointment_id, a.shipment_id, lower(a.service) AS st, upper(a.service) AS en FROM ops.appointments a
                              WHERE a.status IN ('CONFIRMED','PENDING_CONFIRMATION')"""):
            if self.c.execute("SELECT 1 FROM ops.outages o JOIN ops.appointments a ON a.dock_id = o.dock_id WHERE a.appointment_id = %s AND o.during && a.service",
                              (r["appointment_id"],)).fetchone():
                self.at_risk(r["appointment_id"], "dock outage overlaps this booking")
            eta = self.c.execute("""SELECT COALESCE(eta_end, eta_start) FROM ops.eta_events WHERE shipment_id = %s AND source_kind <> 'PLAN'
                                    ORDER BY recorded_ts DESC LIMIT 1""", (r["shipment_id"],)).fetchone()
            arrived = self.c.execute("SELECT 1 FROM ops.checkins WHERE shipment_id = %s", (r["shipment_id"],)).fetchone()
            if eta and not arrived and eta[0] >= r["en"]:
                self.at_risk(r["appointment_id"], f"declared ETA {eta[0].astimezone(IST):%H:%M} is after the booked window")
        # No-show grace already past at the build clock: the snapshot's check-ins may simply end earlier, so this is
        # recorded as unobserved, never inferred as a no-show (the worker watches only expiries after this clock).
        for r in self.rows("""SELECT a.appointment_id, lower(a.service) AS st, p.no_show_grace_min AS g FROM ops.appointments a
                              JOIN ops.facility_policy p USING (facility_id)
                              WHERE a.is_current AND a.status = 'CONFIRMED' AND p.no_show_grace_min IS NOT NULL
                                AND lower(a.service) + p.no_show_grace_min * interval '1 minute' <= %s
                                AND NOT EXISTS (SELECT 1 FROM ops.checkins k WHERE k.shipment_id = a.shipment_id)""", self.clock):
            self.log("UNOBSERVED", "appointments", r["appointment_id"],
                     f"no gate-in recorded by {(r['st'] + timedelta(minutes=r['g'])).astimezone(IST):%H:%M}; snapshot check-ins may end earlier — no-show not inferred")

    def flag_appt(self, appt: str, reason: str) -> None:
        self.c.execute("UPDATE ops.appointments SET quarantine_reason = concat_ws('; ', quarantine_reason, %s::text) WHERE appointment_id = %s", (reason, appt))
        self.log("FLAG", "appointments", appt, reason)

    def at_risk(self, appt: str, reason: str) -> None:
        self.c.execute("UPDATE ops.appointments SET at_risk_reason = concat_ws('; ', at_risk_reason, %s::text) WHERE appointment_id = %s", (reason, appt))

    def requests(self) -> None:
        for x in self.rows("""SELECT * FROM source.driver_exceptions WHERE shipment_id IS NOT NULL ORDER BY reported_at"""):
            if x["reported_at"] > self.clock:
                continue
            state = "DUPLICATE" if x["exception_status"] == "DUPLICATE" else (
                "ESCALATED" if x["exception_status"] == "ESCALATED" else "OPEN")
            self.c.execute("""INSERT INTO ops.requests VALUES (%s,%s,'FAC-JAI-01',%s,%s,%s,'UNKNOWN',%s,%s,%s,'SEED')""",
                           (x["exception_id"], x["shipment_id"], x["reported_at"], x["earliest_acceptable_ts"],
                            x["latest_acceptable_ts"], x["exception_type"], state, f"driver_exceptions.{x['exception_id']}"))

    # ------------------------------------------------------------------ principals and synthetic extras
    def principals(self) -> None:
        self.c.execute("""INSERT INTO ops.principals SELECT 'driver:' || driver_id, 'DRIVER', driver_id, NULL,
                          driver_id || COALESCE(' · ' || display_name, '') || COALESCE(' · ' || phone, ''), 'DEV_IDENTITY' FROM ops.drivers""")
        for fid in POLICY:
            self.c.execute("INSERT INTO ops.principals VALUES (%s,'COORDINATOR',NULL,%s,%s,'DEV_IDENTITY')", (f"coord:{fid}", fid, f"Coordinator {fid}"))
            self.c.execute("INSERT INTO ops.principals VALUES (%s,'WAREHOUSE',NULL,%s,%s,'DEV_IDENTITY')", (f"wh:{fid}", fid, f"Warehouse sandbox {fid}"))
        self.c.execute("INSERT INTO ops.principals VALUES ('admin','DEMO_ADMIN',NULL,NULL,'Demo admin','DEV_IDENTITY')")
        self.c.execute("INSERT INTO ops.principals VALUES ('reviewer','REVIEWER',NULL,NULL,'Reviewer (read-only)','DEV_IDENTITY')")
        self.c.execute("""INSERT INTO ops.contacts SELECT contact_id, facility_id, contact_role, email IS NOT NULL,
                          CASE contact_role WHEN 'WAREHOUSE_COORDINATOR' THEN 1 WHEN 'SHIFT_MANAGER' THEN 2
                               WHEN 'NIGHT_SHIFT_COORDINATOR' THEN 3 ELSE 9 END, 'SEED (names/emails not copied)'
                          FROM source.facility_contacts WHERE active_flag = 1""")
        self.c.execute("""INSERT INTO ops.pii_terms SELECT DISTINCT lower(t), k FROM (
                            SELECT driver_name t, 'PERSON' k FROM source.drivers
                            UNION SELECT split_part(driver_name, ' ', 1), 'PERSON' FROM source.drivers
                            UNION SELECT split_part(driver_name, ' ', 2), 'PERSON' FROM source.drivers
                            UNION SELECT contact_name, 'PERSON' FROM source.facility_contacts WHERE contact_name <> 'Vacant Position'
                            UNION SELECT registration_number, 'PLATE' FROM source.vehicles
                            UNION SELECT licence_number, 'LICENCE' FROM source.drivers) x WHERE length(t) >= 3""")

    def race10(self) -> None:
        tag = "SYNTHETIC:race10"
        slots = {r["slot_id"]: r for r in self.rows("SELECT * FROM ops.slots WHERE slot_id = ANY(%s)", RACE_ORIGINAL_SLOTS)}
        for i, slot_id in enumerate(RACE_ORIGINAL_SLOTS, start=1):
            drv, shp, apt = f"DRV-SYN-{i:02d}", f"SHP-SYN-{i:02d}", f"APT-SYN-{i:02d}"
            sl = slots[slot_id]
            self.c.execute("INSERT INTO ops.drivers VALUES (%s,'CAR001',%s)", (drv, tag))
            self.c.execute("INSERT INTO ops.principals VALUES (%s,'DRIVER',%s,NULL,%s,%s)", (f"driver:{drv}", drv, drv, tag))
            self.c.execute("""INSERT INTO ops.shipments VALUES (%s,%s,%s,%s,'FAC-JAI-01',9000,'STANDARD',false,'NORMAL',2,45,'IN_TRANSIT',%s,
                              15000,%s,%s)""",
                           (shp, f"ORD-SYN-{i:02d}", drv, f"VEH-SYN-{i:02d}", sl["starts_at"], tag + " (verified GVW invented)", tag))
            self.c.execute("""INSERT INTO ops.eta_events VALUES (%s,%s,'DRIVER_DECLARED','POINT',%s,%s,'HIGH',%s,%s,%s,'synthetic','race fixture',%s)""",
                           (f"ETA-SYN-{i:02d}", shp, self.clock.replace(hour=12, minute=30), self.clock.replace(hour=12, minute=30),
                            self.clock, self.clock, self.clock, tag))
            self.c.execute("""INSERT INTO ops.appointments (appointment_id, shipment_id, facility_id, dock_id, slot_id, service, status, is_current,
                              booking_source, booked_at, confirmed_at, provenance)
                              VALUES (%s,%s,'FAC-JAI-01',%s,%s,%s,'CONFIRMED',true,'PLANNER',%s,%s,%s)""",
                           (apt, shp, sl["dock_id"], slot_id, Range(sl["starts_at"], sl["ends_at"], "[)"), self.clock, self.clock, tag))
            self.c.execute("""INSERT INTO ops.claims (facility_id, dock_id, during, kind, state, shipment_id, appointment_id, note)
                              VALUES ('FAC-JAI-01',%s,%s,'APPOINTMENT','ACTIVE',%s,%s,%s)""",
                           (sl["dock_id"], Range(sl["starts_at"], sl["ends_at"], "[)"), shp, apt, tag))
        self.log("SYNTHETIC", "fixture", "race10",
                 "10 synthetic drivers/shipments (9 t, 45 min, release 12:45) each with an original booking 15:00-18:00; "
                 f"all can use {RACE_TARGET_SLOT}. Differences from seed: invented identities, uniform loads, verified GVW invented.")


def build(name: str = "morning", extras: tuple[str, ...] = (), clock: datetime | None = None) -> datetime:
    clock = clock or FIXTURES[name]
    with psycopg.connect(settings.admin_database_url, **pg_kwargs(settings.admin_database_url)) as conn:
        with conn.transaction():
            b = Builder(conn, name, clock)
            b.reference()
            b.shipments()
            b.appointments()
            b.requests()
            b.principals()
            for x in extras:
                getattr(b, x)()
    return clock


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default="morning", choices=sorted(FIXTURES))
    ap.add_argument("--extra", action="append", default=[], choices=["race10"])
    a = ap.parse_args()
    clock = build(a.fixture, tuple(a.extra))
    print(f"fixture {a.fixture} built at clock {clock.isoformat()} extras={a.extra}")


if __name__ == "__main__":
    main()
