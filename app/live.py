"""Live operation: real time, the 4 Aug 2026 seed as base data, and everything added at runtime kept.

* load_base()   — rebuild the seed's rows at the equivalent moment of the snapshot day, move every seed timestamp onto
                  today, give seed slots date-stamped ids, generate rolling slots, and copy back everything that was
                  added at runtime (drivers, vehicles, shipments and their bookings/chats/cases, docks, outages, edited
                  facility hours). Runs at deploy, on the first request of a new day, and from the admin "reload" action.
* apply_feed()  — seed events still to happen today (ETA updates, gate/dock progress, breakdowns, new requests,
                  cancellations) are applied by the worker when their moved time arrives, through the same service
                  paths a coordinator, the gate or a driver would use.
* ensure_slots()— rolling published slots per dock from each facility's slot settings (first start, last start, length).

Product decision 2026-11-29: real time; seed moved to today; seed visible only to signed-in, linked accounts.
"""
from __future__ import annotations

import os
import re
import time
from datetime import date, datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb
from psycopg.types.range import Range

from app import booking
from app.booking import Ctx, clock_now, one, rows
from app.feasibility import IST
from app.fixture import OPS_TABLES, Builder
from app.settings import pg_kwargs, settings

BASE_DAY = date(2026, 8, 4)
SLOT_DAYS_AHEAD = 7
FEED = Ctx({"principal_id": "system:seed-feed", "role": "SYSTEM", "facility_id": None}, "seed-feed")
RT = "(SELECT shipment_id FROM ops.shipments WHERE provenance = 'RUNTIME')"

# (table, filter for rows created/edited at runtime, upsert on reload?) — restored in this order (foreign keys)
KEEP = [
    ("facilities", "provenance LIKE 'RUNTIME%%'", True),
    ("facility_policy", "facility_id IN (SELECT facility_id FROM ops.facilities WHERE provenance = 'RUNTIME')", False),
    ("facility_version", "facility_id IN (SELECT facility_id FROM ops.facilities WHERE provenance = 'RUNTIME')", False),
    ("contacts", "provenance = 'RUNTIME'", False),
    ("docks", "provenance LIKE 'RUNTIME%%'", True),
    ("drivers", "provenance LIKE 'RUNTIME%%'", True),
    ("principals", "provenance IN ('RUNTIME', 'SUPABASE_LINK')", False),
    ("shipments", "provenance = 'RUNTIME'", False),
    ("slots", "provenance = 'GENERATED'", False),
    ("outages", "provenance = 'RUNTIME'", False),
    ("eta_events", f"shipment_id IN {RT}", False),
    ("checkins", f"shipment_id IN {RT}", False),
    ("requests", f"shipment_id IN {RT}", False),
    ("quotes", f"shipment_id IN {RT}", False),
    ("appointments", f"shipment_id IN {RT}", False),
    ("holds", f"shipment_id IN {RT}", False),
    ("claims", f"shipment_id IN {RT}", False),
    ("conversations", f"shipment_id IN {RT} OR driver_id IN (SELECT driver_id FROM ops.drivers WHERE provenance LIKE 'RUNTIME%%')", False),
    ("chat_turns", "conversation_id IN (SELECT conversation_id FROM keep_conversations)", False),
    ("cases", f"shipment_id IN {RT}", False),
    ("outbox", f"shipment_id IN {RT}", False),
    ("audit_log", "true", False),
    ("idempotency", "true", False),
]
# wall-clock columns: when something was written, not a scenario time — never moved
WALL = {("audit_log", "wall_ts"), ("batch_runs", "ran_at_wall"), ("chat_turns", "created_at"), ("claims", "created_at"),
        ("claims", "released_at"), ("idempotency", "created_at"), ("jobs", "created_at"), ("jobs", "finished_at"),
        ("outbox", "created_at"), ("outbox", "delivered_at"), ("quotes", "created_at"), ("fixture_log", "built_at"),
        ("clock", "updated_at"), ("conversations", "updated_at"), ("drivers", "created_at")}


def today_ist(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(IST).date()


def slot_id(dock_id: str, start: datetime) -> str:
    return f"SL-{dock_id.removeprefix('DOCK-')}-{start.astimezone(IST):%Y%m%d%H%M}"


# ------------------------------------------------------------------------------------------------ rolling slots
def ensure_slots(conn, first_day: date, last_day: date, facility_id: str | None = None) -> int:
    """Publish one slot per dock per slot length between first and last start, for each day. Idempotent; never adds a
    second slot at a time a dock already has one."""
    cur = conn.execute(
        """INSERT INTO ops.slots (slot_id, facility_id, dock_id, starts_at, ends_at, slot_status, block_reason, provenance)
           SELECT 'SL-' || replace(d.dock_id, 'DOCK-', '') || '-' || to_char(t AT TIME ZONE f.timezone, 'YYYYMMDDHH24MI'),
                  f.facility_id, d.dock_id, t, t + f.slot_minutes * interval '1 minute', 'OPEN', NULL, 'GENERATED'
           FROM ops.facilities f JOIN ops.docks d USING (facility_id)
           CROSS JOIN generate_series(%s::date, %s::date, interval '1 day') AS day
           CROSS JOIN LATERAL generate_series((day::date + f.first_slot) AT TIME ZONE f.timezone,
                                              (day::date + f.last_slot_start) AT TIME ZONE f.timezone,
                                              f.slot_minutes * interval '1 minute') AS t
           WHERE f.first_slot IS NOT NULL AND f.last_slot_start IS NOT NULL AND f.slot_minutes IS NOT NULL
             AND (%s::text IS NULL OR f.facility_id = %s)
             AND NOT EXISTS (SELECT 1 FROM ops.slots s WHERE s.dock_id = d.dock_id AND s.starts_at = t)
           ON CONFLICT (slot_id) DO NOTHING""", (first_day, last_day, facility_id, facility_id))
    return cur.rowcount


def regenerate_future_slots(conn, facility_id: str) -> dict:
    """After hours/slot length change: drop future generated slots nobody references, then publish again."""
    now = clock_now(conn)
    dropped = conn.execute("""DELETE FROM ops.slots s WHERE s.facility_id = %s AND s.provenance = 'GENERATED' AND s.starts_at > %s
                              AND NOT EXISTS (SELECT 1 FROM ops.appointments a WHERE a.slot_id = s.slot_id)
                              AND NOT EXISTS (SELECT 1 FROM ops.holds h WHERE h.slot_id = s.slot_id)
                              AND NOT EXISTS (SELECT 1 FROM ops.quotes q WHERE q.slot_id = s.slot_id)""", (facility_id, now)).rowcount
    added = ensure_slots(conn, today_ist(now), today_ist(now) + timedelta(days=SLOT_DAYS_AHEAD), facility_id)
    return {"dropped": dropped, "added": added}


# ------------------------------------------------------------------------------------------------ base load
def _columns(conn, table: str) -> list[tuple[str, str]]:
    return conn.execute("""SELECT column_name, udt_name FROM information_schema.columns WHERE table_schema = 'ops' AND table_name = %s
                           ORDER BY ordinal_position""", (table,)).fetchall()


def _pk(conn, table: str) -> list[str]:
    return [r[0] for r in conn.execute("""SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid
                                          AND a.attnum = ANY(i.indkey) WHERE i.indrelid = %s::regclass AND i.indisprimary""",
                                       (f"ops.{table}",)).fetchall()]


def _shift(conn, days: int) -> None:
    """Move every scenario timestamp of the freshly built seed rows by whole days (wall-clock columns excluded)."""
    if not days:
        return
    iv = f"interval '{int(days)} days'"
    for t in OPS_TABLES:            # all columns of a row in one statement (row checks compare them, e.g. eta_end >= eta_start)
        sets = []
        for col, udt in _columns(conn, t):
            if (t, col) in WALL:
                continue
            if udt == "timestamptz":
                sets.append(f"{col} = {col} + {iv}")
            elif udt == "tstzrange":
                sets.append(f"{col} = CASE WHEN {col} IS NULL THEN NULL ELSE tstzrange(lower({col}) + {iv}, upper({col}) + {iv}, '[)') END")
        if sets:
            conn.execute(f"UPDATE ops.{t} SET {', '.join(sets)}")


def _rename_seed_slots(conn) -> None:
    """Seed slot ids (SLOT-JAI-021) name a time only on the snapshot day; give them date-stamped ids so a booking's
    slot keeps meaning the same physical window after the next day's reload."""
    conn.execute("""CREATE TEMP TABLE slot_map ON COMMIT DROP AS
                    SELECT slot_id AS old, 'SL-' || replace(dock_id, 'DOCK-', '') || '-' || to_char(starts_at AT TIME ZONE 'Asia/Kolkata',
                           'YYYYMMDDHH24MI') AS new FROM ops.slots""")
    conn.execute("""INSERT INTO ops.slots SELECT m.new, s.facility_id, s.dock_id, s.starts_at, s.ends_at, s.slot_status, s.block_reason,
                    s.provenance FROM ops.slots s JOIN slot_map m ON m.old = s.slot_id ON CONFLICT (slot_id) DO NOTHING""")
    for t in ("appointments", "holds", "quotes"):
        conn.execute(f"UPDATE ops.{t} x SET slot_id = m.new FROM slot_map m WHERE x.slot_id = m.old")
    conn.execute("DELETE FROM ops.slots WHERE slot_id IN (SELECT old FROM slot_map) AND slot_id NOT IN (SELECT new FROM slot_map)")


def _restore(conn, table: str, upsert: bool) -> int:
    cols = [c for c, _ in _columns(conn, table)]
    col_list = ", ".join(cols)
    if table == "claims":   # a reload may have rebuilt a seed claim on a window a runtime booking already holds
        # restored claims take fresh ids: the rebuilt seed claims restart the sequence (nothing references claim_id)
        col_list = ", ".join(c for c in cols if c != "claim_id")
        n = 0
        for (cid,) in conn.execute("SELECT claim_id FROM keep_claims ORDER BY claim_id").fetchall():
            try:
                with conn.transaction():
                    conn.execute(f"INSERT INTO ops.claims ({col_list}) SELECT {col_list} FROM keep_claims WHERE claim_id = %s", (cid,))
            except psycopg.errors.ExclusionViolation:
                k = one(conn, "SELECT * FROM keep_claims WHERE claim_id = %s", cid)
                for s in rows(conn, """UPDATE ops.claims SET state = 'RELEASED', released_at = now(),
                                       note = 'displaced on base reload by runtime booking' WHERE dock_id = %s AND state = 'ACTIVE'
                                       AND during && %s AND shipment_id NOT IN """ + RT + " RETURNING appointment_id", k["dock_id"], k["during"]):
                    conn.execute("""UPDATE ops.appointments SET quarantine_reason = concat_ws('; ', quarantine_reason,
                                    'base reload: window already held by a runtime booking — coordinator review'::text)
                                    WHERE appointment_id = %s""", (s["appointment_id"],))
                conn.execute(f"INSERT INTO ops.claims ({col_list}) SELECT {col_list} FROM keep_claims WHERE claim_id = %s", (cid,))
            n += 1
        return n
    if upsert:
        pk = _pk(conn, table)
        sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in pk)
        sql = f"INSERT INTO ops.{table} ({col_list}) SELECT {col_list} FROM keep_{table} ON CONFLICT ({', '.join(pk)}) DO UPDATE SET {sets}"
    else:
        sql = f"INSERT INTO ops.{table} ({col_list}) SELECT {col_list} FROM keep_{table} ON CONFLICT DO NOTHING"
    return conn.execute(sql).rowcount


def _fix_sequences(conn) -> None:
    for t, c in conn.execute("""SELECT table_name, column_name FROM information_schema.columns
                                WHERE table_schema = 'ops' AND column_default LIKE 'nextval%%'""").fetchall():
        conn.execute(f"SELECT setval(pg_get_serial_sequence('ops.{t}', '{c}'), GREATEST((SELECT max({c}) FROM ops.{t}), 1))")


STORY_MOMENT = datetime(2026, 8, 4, 9, 36, tzinfo=IST)     # the snapshot's "now": SHP1006 has just reported (morning fixture)


def load_base(now: datetime | None = None, anchor: bool = True) -> dict:
    """Rebuild the seed for today; keep everything added at runtime. One transaction; serialised by an advisory lock.

    anchor=True (decision 2026-11-29, "anchor to now"): the seed is rebuilt at the snapshot's 09:36 state, moved to today's
    date, and the live clock runs at now() - lag so that 09:36 is the moment of loading — every dummy driver's story is live
    whenever the base is (re)loaded. anchor=False keeps clock = real time and builds the seed as of the same time of day."""
    now = now or datetime.now(timezone.utc)
    day = today_ist(now)
    offset = (day - BASE_DAY).days
    equivalent = STORY_MOMENT if anchor else now - timedelta(days=offset)
    story_now = equivalent + timedelta(days=offset)
    lag = now - story_now
    with psycopg.connect(settings.admin_database_url, **pg_kwargs(settings.admin_database_url)) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(4242)")
        kept = {}
        has_clock = conn.execute("SELECT count(*) FROM ops.clock").fetchone()[0] > 0
        for t, flt, _ in KEEP:
            conn.execute(f"CREATE TEMP TABLE keep_{t} ON COMMIT DROP AS SELECT * FROM ops.{t} WHERE {flt if has_clock else 'false'}")
            kept[t] = conn.execute(f"SELECT count(*) FROM keep_{t}").fetchone()[0]
        b = Builder(conn, "live", equivalent)
        b.reference()
        b.shipments()
        b.appointments()
        b.requests()
        b.principals()
        _shift(conn, offset)
        _rename_seed_slots(conn)
        conn.execute("""INSERT INTO ops.vehicles (vehicle_id, carrier_id, registration, vehicle_type, max_gvw_kg, refrigerated, active, provenance)
                        SELECT vehicle_id, carrier_id, registration_number, vehicle_type_code, capacity_kg, refrigeration_capable = 1,
                               active_flag = 1, 'SEED' FROM source.vehicles ON CONFLICT (vehicle_id) DO NOTHING""")
        oldest = conn.execute("SELECT min(lower(service)) FROM keep_appointments").fetchone()[0]
        first = min(day, today_ist(oldest)) if oldest else day
        slots = ensure_slots(conn, first, day + timedelta(days=SLOT_DAYS_AHEAD))
        restored = {t: _restore(conn, t, up) for t, _, up in KEEP if kept[t]}
        _fix_sequences(conn)
        add_pii_terms(conn)
        conn.execute("""UPDATE ops.clock SET mode = 'LIVE', scenario_now = %s, fixture = 'live', base_day = %s, day_offset = %s,
                        live_lag = %s, updated_at = now() WHERE id = 1""", (story_now, day, offset, lag))
        conn.execute("UPDATE ops.facility_policy SET no_show_watch_from = %s", (story_now,))
        feed = _build_feed(conn, equivalent, offset)
        booking.audit(conn, FEED, now, "load_base", "clock", "1", "LIVE",
                      {"day": day.isoformat(), "offset_days": offset, "kept": kept, "slots_generated": slots, "feed_items": feed})
    return {"day": day.isoformat(), "offset_days": offset, "equivalent_snapshot_time": equivalent.astimezone(IST).strftime("%H:%M"),
            "story_clock_now": story_now.astimezone(IST).strftime("%H:%M"), "clock_lag_min": round(lag.total_seconds() / 60),
            "kept_runtime_rows": {k: v for k, v in kept.items() if v}, "restored": restored, "slots_generated": slots, "feed_items": feed}


def reload_day(now: datetime | None = None, only_if_stale: bool = False) -> dict:
    """The daily reload used by the cron, the first request of a new day and the admin action: base data for today, then
    (when SETUHAUL_DEMO_CAST=1, i.e. hosted) the presentation cast rebuilt around the new story clock. A session lock
    serialises whole reloads, so two instances noticing the new day cannot build the cast twice."""
    from app import demo_cast
    with psycopg.connect(settings.admin_database_url, autocommit=True, **pg_kwargs(settings.admin_database_url)) as lock:
        lock.execute("SELECT pg_advisory_lock(4243)")
        if only_if_stale:
            c = one(lock, "SELECT base_day FROM ops.clock WHERE id = 1")
            if c and c["base_day"] and c["base_day"] >= today_ist(now):
                return {}
        cleared = 0
        if demo_cast.enabled():
            with psycopg.connect(settings.admin_database_url, **pg_kwargs(settings.admin_database_url)) as conn, conn.transaction():
                cleared = demo_cast.clear(conn)
        out = load_base(now)
        if demo_cast.enabled():
            built = demo_cast.build()
            out["demo_cast"] = {"cleared_trips": cleared, "drivers": len(built["drivers"]), "trips": len(built["trips"]),
                                "booked": sum(any(n.startswith(("CONFIRMED", "AWAITING")) for n in t["notes"]) for t in built["trips"])}
        return out


def add_pii_terms(conn) -> None:
    """Names and plates entered at runtime are masked before any model call, like the seed's."""
    conn.execute("""INSERT INTO ops.pii_terms (term, kind) SELECT DISTINCT lower(t), k FROM (
                      SELECT display_name t, 'PERSON' k FROM ops.drivers WHERE display_name IS NOT NULL
                      UNION SELECT split_part(display_name, ' ', 1), 'PERSON' FROM ops.drivers WHERE display_name IS NOT NULL
                      UNION SELECT split_part(display_name, ' ', 2), 'PERSON' FROM ops.drivers WHERE display_name IS NOT NULL
                      UNION SELECT registration, 'PLATE' FROM ops.vehicles WHERE provenance LIKE 'RUNTIME%%') x
                    WHERE length(t) >= 3 AND NOT EXISTS (SELECT 1 FROM ops.pii_terms p WHERE p.term = lower(x.t))""")


# ------------------------------------------------------------------------------------------------ seed feed
def _build_feed(conn, eq: datetime, offset: int) -> int:
    conn.execute("DELETE FROM ops.seed_feed")
    sh = timedelta(days=offset)
    items: list[tuple[str, str, datetime, dict]] = []
    for e in rows(conn, "SELECT eta_update_id, shipment_id, created_at FROM source.eta_updates WHERE created_at > %s", eq):
        items.append((f"ETA:{e['eta_update_id']}", "ETA", e["created_at"] + sh, {"id": e["eta_update_id"]}))
    for s in rows(conn, """SELECT shipment_id, updated_at FROM source.shipments s WHERE latest_eta_ts IS DISTINCT FROM original_eta_ts
                           AND NOT EXISTS (SELECT 1 FROM source.eta_updates e WHERE e.shipment_id = s.shipment_id) AND updated_at > %s""", eq):
        items.append((f"LATEST:{s['shipment_id']}", "LATEST", s["updated_at"] + sh, {"shipment_id": s["shipment_id"]}))
    for k in rows(conn, "SELECT * FROM source.facility_checkins"):
        for col, kind in (("gate_in_ts", "GATE_IN"), ("dock_in_ts", "DOCK_IN"), ("unload_start_ts", "UNLOAD_START"),
                          ("unload_end_ts", "UNLOAD_END"), ("gate_out_ts", "GATE_OUT")):
            if k[col] and k[col] > eq:
                items.append((f"{kind}:{k['shipment_id']}", kind, k[col] + sh, {"shipment_id": k["shipment_id"]}))
    for e in rows(conn, "SELECT dock_event_id, created_at FROM source.dock_status_events WHERE created_at > %s", eq):
        items.append((f"OUTAGE:{e['dock_event_id']}", "OUTAGE", e["created_at"] + sh, {"id": e["dock_event_id"]}))
    for s in rows(conn, "SELECT shipment_id, actual_departure_ts FROM source.shipments WHERE actual_departure_ts > %s", eq):
        items.append((f"DEPART:{s['shipment_id']}", "DEPART", s["actual_departure_ts"] + sh, {"shipment_id": s["shipment_id"]}))
    for a in rows(conn, "SELECT * FROM source.appointments"):
        if a["booked_at"] > eq:
            items.append((f"APPT_NEW:{a['appointment_id']}", "APPT_NEW", a["booked_at"] + sh, {"id": a["appointment_id"]}))
        if a["confirmed_at"] and a["confirmed_at"] > eq:
            items.append((f"APPT_CONFIRM:{a['appointment_id']}", "APPT_CONFIRM", a["confirmed_at"] + sh, {"id": a["appointment_id"]}))
        if a["appointment_status"] in ("CANCELLED", "REJECTED", "COMPLETED") and a["updated_at"] > eq:
            when = a["cancelled_at"] or a["updated_at"]
            items.append((f"APPT_END:{a['appointment_id']}", "APPT_END", when + sh, {"id": a["appointment_id"]}))
            if a["cancellation_reason"] == "Shipment cancelled":
                items.append((f"SHIP_CANCEL:{a['shipment_id']}", "SHIP_CANCEL", when + sh, {"shipment_id": a["shipment_id"]}))
    for x in rows(conn, "SELECT exception_id, reported_at FROM source.driver_exceptions WHERE shipment_id IS NOT NULL AND reported_at > %s", eq):
        items.append((f"REQUEST:{x['exception_id']}", "REQUEST", x["reported_at"] + sh, {"id": x["exception_id"]}))
    # NO_SHOW rows in the snapshot (APT1018 at 12:35) are deliberately not replayed: the no-show policy flags and a
    # coordinator decides (docs/03 D12 addendum).
    for fid, kind, due, payload in items:
        conn.execute("INSERT INTO ops.seed_feed (feed_id, kind, due_at, payload) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                     (fid, kind, due, Jsonb(payload)))
    return len(items)


def apply_feed(conn, now: datetime, limit: int = 40) -> int:
    """Apply due seed events (idempotent; each in its own savepoint; a failure is recorded, not retried forever)."""
    if conn.execute("SELECT mode FROM ops.clock WHERE id = 1").fetchone()[0] != "LIVE":
        return 0
    offset = timedelta(days=conn.execute("SELECT day_offset FROM ops.clock WHERE id = 1").fetchone()[0] or 0)
    due = rows(conn, """SELECT * FROM ops.seed_feed WHERE applied_at IS NULL AND due_at <= %s ORDER BY due_at, feed_id
                        LIMIT %s FOR UPDATE SKIP LOCKED""", now, limit)
    for f in due:
        try:
            with conn.transaction():
                result = HANDLERS[f["kind"]](conn, f["payload"], offset, now) or "applied"
        except Exception as exc:          # recorded and visible in ops status; the rest of the feed continues
            result = f"ERROR: {type(exc).__name__}: {str(exc)[:200]}"
        conn.execute("UPDATE ops.seed_feed SET applied_at = %s, result = %s WHERE feed_id = %s", (now, result, f["feed_id"]))
    return len(due)


def _shipment_facility(conn, sid: str) -> str:
    return one(conn, "SELECT destination_facility_id AS f FROM ops.shipments WHERE shipment_id = %s", sid)["f"]


def _h_eta(conn, p, off, now):
    from app.worker import enqueue_batch
    e = one(conn, "SELECT * FROM source.eta_updates WHERE eta_update_id = %s", p["id"])
    m = one(conn, """SELECT m.chat_message_id, m.message_ts FROM source.chat_messages m JOIN source.chat_threads t USING (thread_id)
                     WHERE m.sender_type = 'DRIVER' AND m.is_duplicate = 0 AND t.shipment_id = %s AND m.extracted_eta_ts = %s
                       AND abs(extract(epoch FROM m.message_ts - %s)) <= 600 LIMIT 1""", e["shipment_id"], e["declared_eta_ts"], e["created_at"])
    precision, start, end = "POINT", e["declared_eta_ts"], e["declared_eta_ts"]
    rng = re.search(r"between (\d{1,2}):(\d{2}) and (\d{1,2}):(\d{2})", e["note"] or "")
    if rng:
        h1, m1, h2, m2 = map(int, rng.groups())
        precision = "RANGE"
        start = e["declared_eta_ts"].astimezone(IST).replace(hour=h1, minute=m1)
        end = e["declared_eta_ts"].astimezone(IST).replace(hour=h2, minute=m2)
    observed = m["message_ts"] if m else e["created_at"]
    conn.execute("INSERT INTO ops.eta_events VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'SEED_FEED') ON CONFLICT DO NOTHING",
                 (e["eta_update_id"], e["shipment_id"], e["source_type"], precision, start + off, end + off, e["confidence_code"],
                  (m["message_ts"] + off) if m else None, observed + off, e["created_at"] + off,
                  f"eta_updates.{e['eta_update_id']}" + (f"; chat_messages.{m['chat_message_id']}" if m else "; no driver message (A04)"),
                  e["note"]))
    enqueue_batch(conn, _shipment_facility(conn, e["shipment_id"]), now, f"ETA:{e['eta_update_id']}")


def _h_latest(conn, p, off, now):
    s = one(conn, "SELECT shipment_id, latest_eta_ts, updated_at FROM source.shipments WHERE shipment_id = %s", p["shipment_id"])
    conn.execute("""INSERT INTO ops.eta_events VALUES (%s,%s,'UNRECORDED_FIELD','POINT',%s,%s,'UNKNOWN',NULL,%s,%s,
                    'shipments.latest_eta_ts (author unrecorded)', 'v_latest_eta labels this ORIGINAL_PLAN/HIGH (A02)','SEED_FEED')
                    ON CONFLICT DO NOTHING""", (f"LATEST-{s['shipment_id']}", s["shipment_id"], s["latest_eta_ts"] + off,
                                                s["latest_eta_ts"] + off, s["updated_at"] + off, s["updated_at"] + off))


CHECKIN_COL = {"GATE_IN": "gate_in_ts", "DOCK_IN": "dock_in_ts", "UNLOAD_START": "unload_start_ts", "UNLOAD_END": "unload_end_ts",
               "GATE_OUT": "gate_out_ts"}


def _h_checkin(kind):
    def h(conn, p, off, now):
        from app.worker import enqueue_batch
        sid = p["shipment_id"]
        k = one(conn, "SELECT * FROM source.facility_checkins WHERE shipment_id = %s", sid)
        return record_checkin(conn, FEED, sid, kind, k[CHECKIN_COL[kind]] + off, dock_id=k["actual_dock_id"], queue_state=k["queue_state"],
                              provenance="SEED_FEED", enqueue=enqueue_batch)
    return h


def record_checkin(conn, ctx: Ctx, sid: str, step: str, at: datetime, dock_id: str | None = None, queue_state: str | None = None,
                   provenance: str = "RUNTIME", enqueue=None) -> str:
    """Gate/dock progress for one truck (gate system, coordinator or seed feed). Moves shipment and booking state with it."""
    s = one(conn, "SELECT * FROM ops.shipments WHERE shipment_id = %s FOR UPDATE", sid)
    if not s:
        raise booking.DomainError("UNKNOWN_SHIPMENT", 404, "No such shipment")
    k = one(conn, "SELECT * FROM ops.checkins WHERE shipment_id = %s FOR UPDATE", sid)
    if step == "GATE_IN":
        if k:
            return "already gated in"
        conn.execute("INSERT INTO ops.checkins VALUES (%s,%s,%s,NULL,NULL,NULL,NULL,%s,NULL,%s)",
                     (sid, s["destination_facility_id"], at, queue_state or "WAITING", provenance))
        conn.execute("UPDATE ops.shipments SET current_status = 'WAITING' WHERE shipment_id = %s AND current_status <> 'CANCELLED'", (sid,))
    else:
        if not k:
            raise booking.DomainError("NOT_GATED_IN", 409, "Record the gate-in first")
        col = CHECKIN_COL[step]
        if k[col]:
            return f"{step} already recorded"
        conn.execute(f"UPDATE ops.checkins SET {col} = %s, actual_dock_id = COALESCE(%s, actual_dock_id), queue_state = %s WHERE shipment_id = %s",
                     (at, dock_id if step == "DOCK_IN" else None,
                      {"DOCK_IN": "IN_DOCK", "UNLOAD_START": "UNLOADING", "UNLOAD_END": "UNLOADED", "GATE_OUT": "DEPARTED"}[step], sid))
        if step == "DOCK_IN":
            conn.execute("UPDATE ops.shipments SET current_status = 'IN_DOCK' WHERE shipment_id = %s", (sid,))
            conn.execute("""UPDATE ops.appointments SET status = 'IN_PROGRESS' WHERE shipment_id = %s AND is_current
                            AND status IN ('CONFIRMED','PENDING_CONFIRMATION')""", (sid,))
        if step == "GATE_OUT":
            conn.execute("UPDATE ops.shipments SET current_status = 'COMPLETED' WHERE shipment_id = %s", (sid,))
            done = rows(conn, """UPDATE ops.appointments SET status = 'COMPLETED' WHERE shipment_id = %s AND is_current
                                 AND status IN ('CONFIRMED','PENDING_CONFIRMATION','IN_PROGRESS') RETURNING appointment_id""", sid)
            for a in done:
                conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE appointment_id = %s AND state = 'ACTIVE'",
                             (a["appointment_id"],))
    booking.bump(conn, s["destination_facility_id"])
    booking.audit(conn, ctx, at, "checkin", "shipment", sid, step, {"dock_id": dock_id})
    if enqueue:
        enqueue(conn, s["destination_facility_id"], at, f"CHECKIN:{sid}:{step}")
    return step.lower()


def _h_outage(conn, p, off, now):
    e = one(conn, """SELECT d.*, f.close_time FROM source.dock_status_events d JOIN source.docks k USING (dock_id)
                     JOIN source.facilities f USING (facility_id) WHERE d.dock_event_id = %s""", p["id"])
    end = e["event_end_ts"] or e["event_start_ts"].astimezone(IST).replace(hour=e["close_time"].hour, minute=e["close_time"].minute)
    rng = Range(e["event_start_ts"] + off, end + off, "[)")
    d = one(conn, "SELECT * FROM ops.docks WHERE dock_id = %s", e["dock_id"])
    if one(conn, "SELECT 1 AS x FROM ops.outages WHERE outage_id = %s", e["dock_event_id"]):
        return "already recorded"
    booking.record_outage(conn, FEED, d, rng, e["reason"], kind=e["event_type"], oid=e["dock_event_id"], provenance="SEED_FEED")
    conn.execute("""UPDATE ops.slots SET slot_status = 'BLOCKED', block_reason = %s WHERE dock_id = %s AND tstzrange(starts_at, ends_at, '[)') && %s""",
                 (e["reason"], e["dock_id"], rng))


def _h_depart(conn, p, off, now):
    conn.execute("UPDATE ops.shipments SET current_status = 'IN_TRANSIT' WHERE shipment_id = %s AND current_status = 'ASSIGNED'",
                 (p["shipment_id"],))


def _h_ship_cancel(conn, p, off, now):
    sid = p["shipment_id"]
    conn.execute("UPDATE ops.shipments SET current_status = 'CANCELLED' WHERE shipment_id = %s", (sid,))
    for h in rows(conn, "UPDATE ops.holds SET state = 'RELEASED', decided_at = %s, decided_by = 'system:seed-feed' "
                        "WHERE shipment_id = %s AND state IN ('HELD','AWAITING_WAREHOUSE') RETURNING hold_id", now, sid):
        conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE hold_id = %s AND state = 'ACTIVE'", (h["hold_id"],))
    conn.execute("UPDATE ops.requests SET state = 'RESOLVED' WHERE shipment_id = %s AND state IN ('OPEN','ESCALATED')", (sid,))
    booking.bump(conn, _shipment_facility(conn, sid))


def _h_appt_new(conn, p, off, now):
    a = one(conn, """SELECT a.*, sl.facility_id, sl.dock_id, sl.slot_start_ts, sl.slot_end_ts, s.load_weight_kg, d.max_vehicle_weight_kg
                     FROM source.appointments a JOIN source.appointment_slots sl USING (slot_id) JOIN source.shipments s USING (shipment_id)
                     JOIN source.docks d ON d.dock_id = sl.dock_id WHERE a.appointment_id = %s""", p["id"])
    if one(conn, "SELECT 1 AS x FROM ops.appointments WHERE appointment_id = %s", a["appointment_id"]):
        return "already present"
    if one(conn, f"""SELECT 1 AS x FROM ops.appointments WHERE shipment_id = %s AND is_current
                     AND status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') AND provenance = 'RUNTIME'""", a["shipment_id"]):
        return "skipped: the shipment was rebooked at runtime"
    start, end = a["slot_start_ts"] + off, a["slot_end_ts"] + off
    conn.execute("""UPDATE ops.appointments SET is_current = false WHERE shipment_id = %s AND is_current""", (a["shipment_id"],))
    conn.execute("""INSERT INTO ops.appointments (appointment_id, shipment_id, facility_id, dock_id, slot_id, service, status, is_current,
                    booking_source, booked_at, provenance) VALUES (%s,%s,%s,%s,%s,%s,'PENDING_CONFIRMATION',true,%s,%s,'SEED_FEED')""",
                 (a["appointment_id"], a["shipment_id"], a["facility_id"], a["dock_id"], slot_id(a["dock_id"], start),
                  Range(start, end, "[)"), a["booking_source"], a["booked_at"] + off))
    if a["load_weight_kg"] > a["max_vehicle_weight_kg"]:
        conn.execute("UPDATE ops.appointments SET quarantine_reason = %s WHERE appointment_id = %s",
                     (f"WEIGHT: {a['load_weight_kg']} kg cargo > dock limit {a['max_vehicle_weight_kg']} kg (A06)", a["appointment_id"]))
    try:
        with conn.transaction():
            conn.execute("""INSERT INTO ops.claims (facility_id, dock_id, during, kind, state, shipment_id, appointment_id, note)
                            VALUES (%s,%s,%s,'APPOINTMENT','ACTIVE',%s,%s,'seed feed: legacy request window')""",
                         (a["facility_id"], a["dock_id"], Range(start, end, "[)"), a["shipment_id"], a["appointment_id"]))
    except psycopg.errors.ExclusionViolation:
        conn.execute("UPDATE ops.appointments SET quarantine_reason = concat_ws('; ', quarantine_reason, %s::text) WHERE appointment_id = %s",
                     ("same dock window already held by another active booking (A09)", a["appointment_id"]))
        return "quarantined: window already held"
    booking.bump(conn, a["facility_id"])


def _h_appt_confirm(conn, p, off, now):
    conn.execute("""UPDATE ops.appointments SET status = 'CONFIRMED', confirmed_at = %s WHERE appointment_id = %s AND is_current
                    AND status = 'PENDING_CONFIRMATION'""", (now, p["id"]))


def _h_appt_end(conn, p, off, now):
    a = one(conn, "SELECT * FROM source.appointments WHERE appointment_id = %s", p["id"])
    cur = one(conn, "SELECT status, is_current FROM ops.appointments WHERE appointment_id = %s FOR UPDATE", a["appointment_id"])
    if not cur or not cur["is_current"]:
        return "no longer current (replaced at runtime)"
    conn.execute("""UPDATE ops.appointments SET status = %s, is_current = false, cancelled_at = %s, cancellation_reason = %s
                    WHERE appointment_id = %s""", (a["appointment_status"], now if a["appointment_status"] == "CANCELLED" else None,
                                                   a["cancellation_reason"], a["appointment_id"]))
    conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE appointment_id = %s AND state = 'ACTIVE'",
                 (a["appointment_id"],))
    booking.bump(conn, _shipment_facility(conn, a["shipment_id"]))


def _h_request(conn, p, off, now):
    x = one(conn, "SELECT * FROM source.driver_exceptions WHERE exception_id = %s", p["id"])
    state = "DUPLICATE" if x["exception_status"] == "DUPLICATE" else ("ESCALATED" if x["exception_status"] == "ESCALATED" else "OPEN")
    sh = lambda v: v + off if v else None  # noqa: E731
    conn.execute("""INSERT INTO ops.requests VALUES (%s,%s,'FAC-JAI-01',%s,%s,%s,'UNKNOWN',%s,%s,%s,'SEED_FEED') ON CONFLICT DO NOTHING""",
                 (x["exception_id"], x["shipment_id"], sh(x["reported_at"]), sh(x["earliest_acceptable_ts"]), sh(x["latest_acceptable_ts"]),
                  x["exception_type"], state, f"driver_exceptions.{x['exception_id']}"))


HANDLERS = {"ETA": _h_eta, "LATEST": _h_latest, "GATE_IN": _h_checkin("GATE_IN"), "DOCK_IN": _h_checkin("DOCK_IN"),
            "UNLOAD_START": _h_checkin("UNLOAD_START"), "UNLOAD_END": _h_checkin("UNLOAD_END"), "GATE_OUT": _h_checkin("GATE_OUT"),
            "OUTAGE": _h_outage, "DEPART": _h_depart, "SHIP_CANCEL": _h_ship_cancel, "APPT_NEW": _h_appt_new,
            "APPT_CONFIRM": _h_appt_confirm, "APPT_END": _h_appt_end, "REQUEST": _h_request}


_last_maintain = 0.0
MAINTAIN_EVERY_S = float(os.environ.get("SETUHAUL_MAINTAIN_EVERY_S", "20"))


def maintain(force: bool = False) -> dict:
    """Called from the worker tick: reload on a new day, keep slots rolling, apply due seed events. Runs as the owner
    (the seed feed reads source.*, which the least-privilege app role cannot); at most every MAINTAIN_EVERY_S per process."""
    global _last_maintain
    if not force and time.monotonic() - _last_maintain < MAINTAIN_EVERY_S:
        return {}
    _last_maintain = time.monotonic()
    with psycopg.connect(settings.admin_database_url, **pg_kwargs(settings.admin_database_url)) as conn:
        c = one(conn, "SELECT mode, base_day FROM ops.clock WHERE id = 1")
        if not c or c["mode"] != "LIVE":
            return {}
        if c["base_day"] and c["base_day"] < today_ist():
            return {"reloaded": reload_day(only_if_stale=True)}
        with conn.transaction():
            now = clock_now(conn)
            applied = apply_feed(conn, now)
            far = conn.execute("SELECT max(starts_at) FROM ops.slots").fetchone()[0]
            added = 0
            if not far or today_ist(far) < today_ist(now) + timedelta(days=SLOT_DAYS_AHEAD):
                added = ensure_slots(conn, today_ist(now), today_ist(now) + timedelta(days=SLOT_DAYS_AHEAD))
        return {"feed_applied": applied, "slots_added": added}
