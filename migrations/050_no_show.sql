-- No-show handling (decision recorded 2026-11-29: flag + coordinator case; a human confirms).
-- Grace is facility-local and comes from each facility's own NO_SHOW_GRACE_MIN rule; NULL = never flag automatically.
ALTER TABLE ops.facility_policy ADD COLUMN IF NOT EXISTS no_show_grace_min integer CHECK (no_show_grace_min IS NULL OR no_show_grace_min >= 0);
-- Set by the worker when slot start + grace passes with no gate-in. The booking and its dock claim stay live until a
-- coordinator confirms the no-show (status NO_SHOW, claim released) or resolves the case because the truck arrived.
ALTER TABLE ops.appointments ADD COLUMN IF NOT EXISTS no_show_suspected_at timestamptz;
-- Only grace periods that run out after this instant are watched. The fixture sets it to its build clock: before that,
-- a missing gate-in may just mean the snapshot's check-in records end (they stop at 09:30), so no no-show is inferred.
ALTER TABLE ops.facility_policy ADD COLUMN IF NOT EXISTS no_show_watch_from timestamptz;
