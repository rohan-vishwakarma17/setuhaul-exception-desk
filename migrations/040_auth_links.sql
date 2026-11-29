-- Hosted sign-in: a verified Supabase account (by e-mail) is linked to one demo role/scope.
-- Lives in meta.* so demo resets (which rebuild ops.*) do not drop the links. Managed by the owner only.
CREATE TABLE IF NOT EXISTS meta.auth_links (
    email text PRIMARY KEY CHECK (email = lower(email)),
    template_principal_id text NOT NULL,      -- e.g. 'driver:DRV006', 'coord:FAC-JAI-01', 'wh:FAC-GGN-01', 'admin'
    created_at timestamptz NOT NULL DEFAULT now()
);
GRANT USAGE ON SCHEMA meta TO setuhaul_app;
GRANT SELECT ON meta.auth_links TO setuhaul_app;
