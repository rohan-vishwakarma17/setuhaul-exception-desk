-- Read-only REVIEWER role (brief §6: a reviewer can explore without altering other reviewers' cases).
-- Reviewers see every coordinator view for every facility; the API refuses any non-GET request from them.
DO $$
DECLARE c text;
BEGIN
  SELECT conname INTO c FROM pg_constraint
   WHERE conrelid = 'ops.principals'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%DEMO_ADMIN%';
  IF c IS NOT NULL THEN EXECUTE format('ALTER TABLE ops.principals DROP CONSTRAINT %I', c); END IF;
END $$;
ALTER TABLE ops.principals ADD CONSTRAINT principals_role_check
  CHECK (role IN ('DRIVER','COORDINATOR','WAREHOUSE','DEMO_ADMIN','REVIEWER'));
INSERT INTO ops.principals VALUES ('reviewer','REVIEWER',NULL,NULL,'Reviewer (read-only)','DEV_IDENTITY')
  ON CONFLICT (principal_id) DO NOTHING;
