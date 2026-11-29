"""Bearer-token verification and principal resolution.

Two issuers, one path:
  * Supabase Auth (hosted): tokens signed with the project's asymmetric keys (ES256/RS256), verified against
    https://<project>.supabase.co/auth/v1/.well-known/jwks.json, issuer <SUPABASE_URL>/auth/v1, audience
    "authenticated". If the project still uses the legacy HS256 secret, SUPABASE_LEGACY_JWT_SECRET enables it.
  * Local dev issuer ("setuhaul-local-dev", HS256): only when SETUHAUL_ENV != prod and dev auth is allowed.
    Used by tests and the local identity picker.

Identity never comes from message text or request bodies. A Supabase user gets a role only if the owner has
linked their verified e-mail to a demo role (meta.auth_links, scripts/link_user.py); the first verified sign-in
creates ops.principals(principal_id = Supabase user id) with that role and scope.
"""
from __future__ import annotations

import re

import time
from functools import lru_cache

import jwt

from app.booking import DomainError, one, rows
from app.settings import settings

DEV_ISSUER = "setuhaul-local-dev"


def mint_dev_token(sub: str, ttl_s: int = 3600) -> str:
    if settings.env == "prod" or not settings.allow_dev_auth:
        raise RuntimeError("dev tokens are disabled")
    now = int(time.time())
    claims = {"sub": sub, "aud": settings.jwt_audience, "iat": now, "exp": now + ttl_s, "role": "authenticated", "iss": DEV_ISSUER}
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=600, timeout=5)


def _supabase_key(token: str):
    """Signing key for a Supabase token (monkeypatched in tests with a locally generated key)."""
    return _jwks_client(f"{settings.supabase_url}/auth/v1/.well-known/jwks.json").get_signing_key_from_jwt(token).key


def decode(token: str) -> dict:
    try:
        header = jwt.get_unverified_header(token)
        unverified = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError as exc:
        raise DomainError("UNAUTHENTICATED", 401, "Invalid session", {"reason": type(exc).__name__})
    iss, alg = unverified.get("iss"), header.get("alg")
    opts = {"require": ["sub", "exp", "aud", "iss"]}
    try:
        if settings.supabase_url and iss == f"{settings.supabase_url}/auth/v1":
            if alg in ("ES256", "RS256"):
                key, algs = _supabase_key(token), [alg]
            elif alg == "HS256" and settings.supabase_legacy_jwt_secret:
                key, algs = settings.supabase_legacy_jwt_secret, ["HS256"]
            else:
                raise DomainError("UNAUTHENTICATED", 401, "Unsupported token algorithm", {"alg": alg})
            claims = jwt.decode(token, key, algorithms=algs, audience="authenticated", issuer=iss, options=opts)
            claims["_issuer"] = "supabase"
            return claims
        if iss == DEV_ISSUER and settings.allow_dev_auth:
            claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], audience=settings.jwt_audience,
                                issuer=DEV_ISSUER, options=opts)
            claims["_issuer"] = "dev"
            return claims
    except jwt.PyJWTError as exc:
        raise DomainError("UNAUTHENTICATED", 401, "Invalid or expired session", {"reason": type(exc).__name__})
    raise DomainError("UNAUTHENTICATED", 401, "Unknown token issuer")


def verify(conn, authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise DomainError("UNAUTHENTICATED", 401, "Sign in required")
    claims = decode(authorization.split(" ", 1)[1].strip())
    if claims["_issuer"] == "supabase":       # the link is read on every request: relinking or unlinking takes effect at once
        return _link_supabase_user(conn, claims)
    p = one(conn, "SELECT * FROM ops.principals WHERE principal_id = %s", claims["sub"])
    if p:
        return p
    raise DomainError("FORBIDDEN", 403, "No SetuHaul role for this account")


def _link_supabase_user(conn, claims: dict) -> dict:
    """Staff sign in by email (linked in meta.auth_links). Drivers sign in by phone (Supabase phone OTP): the verified
    number is matched to exactly one active driver, and a phone account can only ever be that driver."""
    email = (claims.get("email") or "").lower()
    phone = re.sub(r"\D", "", claims.get("phone") or "")
    tpl = None
    if email:
        link = one(conn, "SELECT template_principal_id FROM meta.auth_links WHERE email = %s", email)
        tpl = link and one(conn, "SELECT * FROM ops.principals WHERE principal_id = %s", link["template_principal_id"])
    if not tpl and phone:
        drivers = rows(conn, """SELECT driver_id FROM ops.drivers WHERE active AND regexp_replace(coalesce(phone, ''), '\D', '', 'g') = %s""", phone)
        if len(drivers) == 1:
            tpl = one(conn, "SELECT * FROM ops.principals WHERE principal_id = %s AND role = 'DRIVER'", f"driver:{drivers[0]['driver_id']}")
    if not tpl:
        raise DomainError("FORBIDDEN", 403, "This account is not linked to a SetuHaul role yet"
                          + (" (no active driver has this phone number)" if phone and not email else ""))
    with conn.transaction():
        conn.execute("""INSERT INTO ops.principals (principal_id, role, driver_id, facility_id, label, provenance)
                        VALUES (%s,%s,%s,%s,%s,'SUPABASE_LINK') ON CONFLICT (principal_id) DO UPDATE
                        SET role = EXCLUDED.role, driver_id = EXCLUDED.driver_id, facility_id = EXCLUDED.facility_id, label = EXCLUDED.label
                        WHERE (ops.principals.role, ops.principals.driver_id, ops.principals.facility_id)
                              IS DISTINCT FROM (EXCLUDED.role, EXCLUDED.driver_id, EXCLUDED.facility_id)""",
                     (claims["sub"], tpl["role"], tpl["driver_id"], tpl["facility_id"], tpl["label"]))
    return one(conn, "SELECT * FROM ops.principals WHERE principal_id = %s", claims["sub"])
