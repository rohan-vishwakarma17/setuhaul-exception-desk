-- Anchor-to-now (decision 2026-11-29): in LIVE mode the clock is now() - live_lag, so the snapshot's 09:36 'story moment'
-- is the moment the base data was loaded, then advances in real time. (060 also carries this for fresh databases.)
ALTER TABLE ops.clock ADD COLUMN IF NOT EXISTS live_lag interval NOT NULL DEFAULT '0';
