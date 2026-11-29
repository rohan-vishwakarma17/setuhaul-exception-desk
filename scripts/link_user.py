"""Link a Supabase account (by verified e-mail) to a demo role. Owner connection; never exposed via the API.

  python scripts/link_user.py you+driver@example.com driver:DRV006
  python scripts/link_user.py you+coord@example.com coord:FAC-JAI-01
  python scripts/link_user.py --list
  python scripts/link_user.py --remove you+driver@example.com

Templates: driver:DRV001..DRV015, coord:FAC-JAI-01, coord:FAC-GGN-01, wh:FAC-JAI-01, wh:FAC-GGN-01, admin.
"""
from __future__ import annotations

import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.settings import pg_kwargs, settings  # noqa: E402


def main(argv: list[str]) -> int:
    with psycopg.connect(settings.admin_database_url, autocommit=True, **pg_kwargs(settings.admin_database_url)) as c:
        if argv[:1] == ["--list"]:
            for email, tpl in c.execute("SELECT email, template_principal_id FROM meta.auth_links ORDER BY 1"):
                print(f"{email} -> {tpl}")
            return 0
        if argv[:1] == ["--remove"] and len(argv) == 2:
            c.execute("DELETE FROM meta.auth_links WHERE email = %s", (argv[1].lower(),))
            c.execute("DELETE FROM ops.principals WHERE provenance = 'SUPABASE_LINK' AND principal_id NOT IN "
                      "(SELECT principal_id FROM ops.conversations) AND principal_id NOT IN (SELECT principal_id FROM ops.holds)")
            print(f"unlinked {argv[1].lower()}")
            return 0
        if len(argv) != 2:
            print(__doc__)
            return 2
        email, tpl = argv[0].lower(), argv[1]
        if not c.execute("SELECT 1 FROM ops.principals WHERE principal_id = %s AND provenance = 'DEV_IDENTITY'", (tpl,)).fetchone():
            print(f"unknown template {tpl}")
            return 2
        c.execute("""INSERT INTO meta.auth_links (email, template_principal_id) VALUES (%s,%s)
                     ON CONFLICT (email) DO UPDATE SET template_principal_id = EXCLUDED.template_principal_id""", (email, tpl))
        print(f"linked {email} -> {tpl} (takes effect at the account's next sign-in)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
