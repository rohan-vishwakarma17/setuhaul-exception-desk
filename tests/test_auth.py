"""Supabase-style token verification with a locally generated ES256 key standing in for the project's JWKS.
Proves: signature, issuer, audience, expiry and algorithm checks; e-mail-linked role creation; unlinked = 403;
dev issuer refused when dev auth is off. (A real hosted project is exercised by scripts/supabase_check.py.)"""
import dataclasses
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app import auth, fixture
from app.booking import DomainError
from tests.conftest import q

PROJECT = "https://test-proj.supabase.co"
KEY = ec.generate_private_key(ec.SECP256R1())
OTHER = ec.generate_private_key(ec.SECP256R1())


def token(key=KEY, **over):
    now = int(time.time())
    claims = {"sub": "5b1e8f3a-0000-4000-8000-00000000d006", "aud": "authenticated", "iss": f"{PROJECT}/auth/v1",
              "exp": now + 600, "iat": now, "email": "Rohan+Driver@Example.com", "role": "authenticated", **over}
    return jwt.encode(claims, key, algorithm="ES256", headers={"kid": "test"})


@pytest.fixture
def supabase(monkeypatch, db):
    fixture.build("morning")
    db.execute("DELETE FROM meta.auth_links")
    monkeypatch.setattr(auth, "settings", dataclasses.replace(auth.settings, supabase_url=PROJECT))
    monkeypatch.setattr(auth, "_supabase_key", lambda t: KEY.public_key())
    yield
    db.execute("DELETE FROM meta.auth_links")


def test_linked_supabase_user_gets_role(supabase, db):
    db.execute("INSERT INTO meta.auth_links VALUES ('rohan+driver@example.com', 'driver:DRV006')")
    p = auth.verify(db, f"Bearer {token()}")
    assert (p["role"], p["driver_id"], p["provenance"]) == ("DRIVER", "DRV006", "SUPABASE_LINK")
    assert auth.verify(db, f"Bearer {token()}")["principal_id"] == p["principal_id"]   # idempotent
    fixture.build("morning")                                                            # demo reset keeps the link
    assert auth.verify(db, f"Bearer {token()}")["driver_id"] == "DRV006"


def test_relinking_or_unlinking_takes_effect_on_the_next_request(supabase, db):
    """Found on the hosted site: the role was copied at first sign-in and never re-read."""
    db.execute("""INSERT INTO meta.auth_links VALUES ('rohan+driver@example.com', 'driver:DRV006')
                  ON CONFLICT (email) DO UPDATE SET template_principal_id = 'driver:DRV006'""")
    assert auth.verify(db, f"Bearer {token()}")["driver_id"] == "DRV006"
    db.execute("UPDATE meta.auth_links SET template_principal_id = 'coord:FAC-JAI-01' WHERE email = 'rohan+driver@example.com'")
    p = auth.verify(db, f"Bearer {token()}")
    assert (p["role"], p["facility_id"], p["driver_id"]) == ("COORDINATOR", "FAC-JAI-01", None)
    db.execute("DELETE FROM meta.auth_links WHERE email = 'rohan+driver@example.com'")
    with pytest.raises(DomainError) as e:
        auth.verify(db, f"Bearer {token()}")
    assert e.value.http == 403


def test_unlinked_supabase_user_is_forbidden(supabase, db):
    with pytest.raises(DomainError) as e:
        auth.verify(db, f"Bearer {token(email='someone@else.example')}")
    assert e.value.http == 403
    assert not q(db, "SELECT 1 FROM ops.principals WHERE provenance = 'SUPABASE_LINK'")


@pytest.mark.parametrize("bad", [
    {"key": OTHER},                                    # wrong signature
    {"aud": "anon"},                                    # wrong audience
    {"exp": int(time.time()) - 5},                      # expired
    {"iss": "https://evil.supabase.co/auth/v1"},        # foreign project
])
def test_bad_supabase_tokens_rejected(supabase, db, bad):
    db.execute("INSERT INTO meta.auth_links VALUES ('rohan+driver@example.com', 'driver:DRV006')")
    key = bad.pop("key", KEY)
    with pytest.raises(DomainError) as e:
        auth.verify(db, f"Bearer {token(key=key, **bad)}")
    assert e.value.http == 401


def test_hs256_claiming_supabase_without_legacy_secret_rejected(supabase, db):
    forged = jwt.encode({"sub": "x", "aud": "authenticated", "iss": f"{PROJECT}/auth/v1", "exp": int(time.time()) + 60},
                        "attacker-guess-0123456789abcdef0123456789", algorithm="HS256")
    with pytest.raises(DomainError) as e:
        auth.verify(db, f"Bearer {forged}")
    assert e.value.http == 401


def test_dev_issuer_refused_when_dev_auth_off(monkeypatch, db):
    tok = auth.mint_dev_token("driver:DRV006")
    monkeypatch.setattr(auth, "settings", dataclasses.replace(auth.settings, allow_dev_auth=False))
    with pytest.raises(DomainError) as e:
        auth.verify(db, f"Bearer {tok}")
    assert e.value.http == 401


def test_phone_sign_in_maps_to_that_driver_only(supabase, db):
    """Driver chat page: Supabase phone OTP. The verified number selects exactly one active driver; never a staff role."""
    p = auth.verify(db, f"Bearer {token(sub='5b1e8f3a-0000-4000-8000-0000000000aa', email='', phone='919000010006')}")
    assert (p["role"], p["driver_id"]) == ("DRIVER", "DRV006")
    with pytest.raises(DomainError) as e:
        auth.verify(db, f"Bearer {token(sub='5b1e8f3a-0000-4000-8000-0000000000ab', email='', phone='919999999999')}")
    assert e.value.http == 403 and "no active driver" in e.value.message
    db.execute("UPDATE ops.drivers SET active = false WHERE driver_id = 'DRV007'")
    try:
        with pytest.raises(DomainError):
            auth.verify(db, f"Bearer {token(sub='5b1e8f3a-0000-4000-8000-0000000000ac', email='', phone='919000010007')}")
    finally:
        db.execute("UPDATE ops.drivers SET active = true WHERE driver_id = 'DRV007'")
