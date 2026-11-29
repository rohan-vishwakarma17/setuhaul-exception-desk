"""Environment-driven settings. Local defaults only; hosted values come from the host's secret store."""
from __future__ import annotations

import os
from dataclasses import dataclass

LOCAL_DEV_SECRET = "local-dev-only-not-a-secret-0123456789abcdef"


@dataclass(frozen=True)
class Settings:
    env: str
    database_url: str          # application role (least privilege)
    admin_database_url: str    # owner: migrations, import, fixture builds
    jwt_secret: str
    jwt_audience: str
    jwt_issuer: str | None
    race_barrier: bool
    supabase_url: str | None          # https://<project>.supabase.co  (hosted Auth)
    supabase_publishable_key: str | None   # browser-safe key, sent to the UI
    supabase_legacy_jwt_secret: str | None  # only if the project still signs with the legacy HS256 secret
    allow_dev_auth: bool              # local dev issuer + identity picker (never in prod)

    @staticmethod
    def load() -> "Settings":
        env = os.environ.get("SETUHAUL_ENV", "dev")
        db = os.environ.get("SETUHAUL_DB", "setuhaul")
        port = os.environ.get("PGPORT", "54329")
        secret = os.environ.get("SETUHAUL_JWT_SECRET", LOCAL_DEV_SECRET)
        if env == "prod" and secret == LOCAL_DEV_SECRET:
            raise RuntimeError("SETUHAUL_JWT_SECRET must be set in prod")
        return Settings(
            env=env,
            database_url=os.environ.get("DATABASE_URL",
                                        f"postgresql://setuhaul_app:local-dev-only@localhost:{port}/{db}"),
            admin_database_url=os.environ.get("ADMIN_DATABASE_URL", f"postgresql://postgres@localhost:{port}/{db}"),
            jwt_secret=secret,
            jwt_audience=os.environ.get("SETUHAUL_JWT_AUDIENCE", "authenticated"),
            jwt_issuer=os.environ.get("SETUHAUL_JWT_ISSUER") or None,
            race_barrier=os.environ.get("SETUHAUL_RACE_BARRIER") == "1" and env != "prod",
            supabase_url=(os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL") or "").rstrip("/") or None,
            # accepted names for the same browser-safe key (Supabase dashboard / Vercel integration naming)
            supabase_publishable_key=(os.environ.get("SUPABASE_PUBLISHABLE_KEY") or os.environ.get("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY")
                                      or os.environ.get("SUPABASE_ANON_KEY") or None),
            supabase_legacy_jwt_secret=os.environ.get("SUPABASE_LEGACY_JWT_SECRET") or None,
            allow_dev_auth=env != "prod" and os.environ.get("SETUHAUL_ALLOW_DEV_AUTH", "1") == "1",
        )


def pg_kwargs(url: str) -> dict:
    """Supabase's transaction pooler (Supavisor, port 6543) does not support prepared statements: disable them there."""
    return {"prepare_threshold": None} if ":6543/" in url or os.environ.get("PG_NO_PREPARE") == "1" else {}


def _load_dotenv() -> None:
    """Read .env for local runs without overriding real environment variables."""
    from pathlib import Path
    f = Path(__file__).resolve().parent.parent / ".env"
    if f.exists() and os.environ.get("SETUHAUL_ENV") != "test":
        for line in f.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if v.strip():
                    os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()
settings = Settings.load()
