# SPDX-License-Identifier: Apache-2.0
"""Comprehensive unit tests for erpforge_entra_sso pure-Python OIDC core."""

from __future__ import annotations

import ast
import base64
import json
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

# Import lib directly without loading Odoo runtime.
ADDON_ROOT = Path(__file__).resolve().parents[1]
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from lib.config import (
    BREAK_GLASS_PARAM,
    CLIENT_ID_PARAM,
    CLIENT_SECRET_PARAM,
    SSO_ONLY_PARAM,
    TENANT_ID_PARAM,
    EntraConfig,
    load_entra_config,
)
from lib.oidc import (
    BACKCHANNEL_LOGOUT_EVENT,
    EntraOIDCError,
    EntraUserCandidate,
    JWKSCache,
    build_authorization_url,
    build_pkce_pair,
    compute_s256_challenge,
    exchange_authorization_code,
    is_local_password_allowed,
    jwt_claim_names,
    match_entra_user,
    sanitize_redirect_path,
    supplement_identity_claims,
    verify_id_token,
    verify_logout_token,
)

TENANT_ID = "11111111-2222-3333-4444-555555555555"
CLIENT_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CLIENT_SECRET = "test-client-secret-not-real"
BASE_URL = "https://erp.example.com"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_to_b64url(value: int) -> str:
    length = (value.bit_length() + 7) // 8
    return _b64url(value.to_bytes(length, byteorder="big"))


def _make_rsa_keypair(kid: str = "test-kid-1") -> tuple[rsa.RSAPrivateKey, dict]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_numbers = private_key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "use": "sig",
        "kid": kid,
        "alg": "RS256",
        "n": _int_to_b64url(pub_numbers.n),
        "e": _int_to_b64url(pub_numbers.e),
    }
    return private_key, {"keys": [jwk]}


def _sign_rs256_jwt(
    private_key: rsa.RSAPrivateKey,
    claims: dict,
    *,
    kid: str = "test-kid-1",
    alg: str = "RS256",
) -> str:
    header = {"typ": "JWT", "alg": alg, "kid": kid}
    header_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header_b64}.{payload_b64}.{_b64url(signature)}"


@pytest.fixture(scope="module")
def rsa_keypair():
    return _make_rsa_keypair("kid-primary")


@pytest.fixture()
def entra_config() -> EntraConfig:
    return EntraConfig(
        tenant_id=TENANT_ID,
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        sso_only=True,
        base_url=BASE_URL,
        break_glass_enabled=False,
    )


def _valid_claims(now: float | None = None, **overrides) -> dict:
    ts = int(time.time() if now is None else now)
    claims = {
        "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
        "tid": TENANT_ID,
        "aud": CLIENT_ID,
        "sub": "sub-1234567890",
        "oid": "00000000-0000-0000-0000-000000000042",
        "preferred_username": "alice@example.com",
        "email": "alice@example.com",
        "name": "Alice A.",
        "nonce": "expected-nonce-xyz",
        "iat": ts - 10,
        "nbf": ts - 10,
        "exp": ts + 3600,
    }
    claims.update(overrides)
    return claims


# ---------------------------------------------------------------------------
# PKCE & Authorization URL
# ---------------------------------------------------------------------------


def test_pkce_s256_rfc7636_vector():
    # RFC 7636 Appendix B test vector
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    expected = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert compute_s256_challenge(verifier) == expected


def test_build_pkce_pair_properties():
    pair1 = build_pkce_pair()
    pair2 = build_pkce_pair()
    assert 43 <= len(pair1.code_verifier) <= 128
    assert pair1.code_challenge_method == "S256"
    assert pair1.code_challenge == compute_s256_challenge(pair1.code_verifier)
    assert pair1.code_verifier != pair2.code_verifier


def test_build_authorization_url(entra_config: EntraConfig):
    pkce = build_pkce_pair()
    url = build_authorization_url(
        entra_config,
        state="state-abc",
        nonce="nonce-xyz",
        code_challenge=pkce.code_challenge,
    )
    parsed = urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "login.microsoftonline.com"
    assert parsed.path == f"/{TENANT_ID}/oauth2/v2.0/authorize"
    qs = parse_qs(parsed.query)
    assert qs["client_id"] == [CLIENT_ID]
    assert qs["response_type"] == ["code"]
    assert qs["response_mode"] == ["query"]
    assert qs["redirect_uri"] == [f"{BASE_URL}/auth_entra/callback"]
    assert qs["scope"] == ["openid profile email"]
    assert qs["state"] == ["state-abc"]
    assert qs["nonce"] == ["nonce-xyz"]
    assert qs["code_challenge"] == [pkce.code_challenge]
    assert qs["code_challenge_method"] == ["S256"]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("/odoo", "/odoo"),
        ("/odoo/action-123?debug=1", "/odoo/action-123?debug=1"),
        ("https://evil.example/phish", "/odoo"),
        ("//evil.example/phish", "/odoo"),
        ("/\\evil.example", "/odoo"),
        (None, "/odoo"),
        ("", "/odoo"),
    ],
)
def test_sanitize_redirect_path(raw, expected):
    assert sanitize_redirect_path(raw) == expected


# ---------------------------------------------------------------------------
# Token Exchange & RS256 ID Token Verification
# ---------------------------------------------------------------------------


def test_exchange_authorization_code_sends_pkce_and_secret(entra_config: EntraConfig):
    captured = {}

    class DummyResp:
        status_code = 200

        def json(self):
            return {"id_token": "a.b.c", "token_type": "Bearer"}

    def fake_post(url, data=None, headers=None, timeout=None):
        captured["url"] = url
        captured["data"] = data
        return DummyResp()

    result = exchange_authorization_code(
        entra_config,
        code="auth-code-123",
        code_verifier="verifier-456",
        http_post=fake_post,
    )
    assert result["id_token"] == "a.b.c"
    assert captured["url"] == entra_config.token_endpoint
    assert captured["data"]["code"] == "auth-code-123"
    assert captured["data"]["code_verifier"] == "verifier-456"
    assert captured["data"]["client_secret"] == CLIENT_SECRET
    assert captured["data"]["redirect_uri"] == entra_config.redirect_uri


def test_verify_id_token_valid_rs256(rsa_keypair):
    priv, jwks = rsa_keypair
    now = 1_750_000_000.0
    claims = _valid_claims(now=now)
    token = _sign_rs256_jwt(priv, claims, kid="kid-primary")
    verified = verify_id_token(
        token,
        tenant_id=TENANT_ID,
        client_id=CLIENT_ID,
        expected_nonce="expected-nonce-xyz",
        jwks=jwks,
        now=now,
    )
    assert verified["oid"] == claims["oid"]
    assert verified["preferred_username"] == "alice@example.com"


def test_verify_id_token_jwks_cache_and_key_rotation():
    priv1, jwks1 = _make_rsa_keypair("kid-old")
    priv2, jwks2 = _make_rsa_keypair("kid-new")
    fetches = []
    current_jwks = [jwks1]

    class DummyResp:
        status_code = 200

        def __init__(self, body):
            self._body = body

        def json(self):
            return self._body

    def fake_get(url, headers=None, timeout=None):
        fetches.append(url)
        return DummyResp(current_jwks[0])

    cache = JWKSCache(ttl_seconds=3600, http_get=fake_get, clock=lambda: 1000.0)
    jwks_uri = f"https://login.microsoftonline.com/{TENANT_ID}/discovery/v2.0/keys"
    now = 1_750_000_000.0

    tok1 = _sign_rs256_jwt(priv1, _valid_claims(now=now), kid="kid-old")
    verify_id_token(
        tok1,
        tenant_id=TENANT_ID,
        client_id=CLIENT_ID,
        expected_nonce="expected-nonce-xyz",
        jwks_uri=jwks_uri,
        jwks_cache=cache,
        now=now,
    )
    # Second call uses cache.
    verify_id_token(
        tok1,
        tenant_id=TENANT_ID,
        client_id=CLIENT_ID,
        expected_nonce="expected-nonce-xyz",
        jwks_uri=jwks_uri,
        jwks_cache=cache,
        now=now,
    )
    assert len(fetches) == 1

    # Entra rotates key to kid-new -> cache misses kid and refreshes once.
    current_jwks[0] = jwks2
    tok2 = _sign_rs256_jwt(priv2, _valid_claims(now=now), kid="kid-new")
    verify_id_token(
        tok2,
        tenant_id=TENANT_ID,
        client_id=CLIENT_ID,
        expected_nonce="expected-nonce-xyz",
        jwks_uri=jwks_uri,
        jwks_cache=cache,
        now=now,
    )
    assert len(fetches) == 2


@pytest.mark.parametrize(
    "override,expected_code",
    [
        ({"iss": "https://login.microsoftonline.com/other-tenant/v2.0"}, "invalid_iss"),
        ({"tid": "99999999-9999-9999-9999-999999999999"}, "invalid_tid"),
        ({"aud": "wrong-client-id"}, "invalid_aud"),
        ({"aud": [CLIENT_ID, "other-aud"], "azp": "other-aud"}, "invalid_aud"),
        ({"nonce": "wrong-nonce"}, "invalid_nonce"),
        ({"exp": 1_749_999_000}, "token_expired"),
        ({"nbf": 1_750_000_500}, "token_not_yet_valid"),
        ({"iat": 1_750_000_500}, "invalid_iat"),
        ({"oid": ""}, "missing_oid"),
        ({"oid": None}, "missing_oid"),
    ],
)
def test_verify_id_token_rejects_bad_claims(rsa_keypair, override, expected_code):
    priv, jwks = rsa_keypair
    now = 1_750_000_000.0
    claims = _valid_claims(now=now, **override)
    token = _sign_rs256_jwt(priv, claims, kid="kid-primary")
    with pytest.raises(EntraOIDCError) as exc_info:
        verify_id_token(
            token,
            tenant_id=TENANT_ID,
            client_id=CLIENT_ID,
            expected_nonce="expected-nonce-xyz",
            jwks=jwks,
            now=now,
        )
    assert exc_info.value.code == expected_code


def test_verify_id_token_rejects_tampered_payload(rsa_keypair):
    priv, jwks = rsa_keypair
    now = 1_750_000_000.0
    token = _sign_rs256_jwt(priv, _valid_claims(now=now), kid="kid-primary")
    header_b64, _, sig_b64 = token.split(".")
    tampered_claims = _valid_claims(now=now, preferred_username="admin@example.com")
    tampered_payload_b64 = _b64url(json.dumps(tampered_claims).encode("utf-8"))
    tampered_token = f"{header_b64}.{tampered_payload_b64}.{sig_b64}"
    with pytest.raises(EntraOIDCError) as exc_info:
        verify_id_token(
            tampered_token,
            tenant_id=TENANT_ID,
            client_id=CLIENT_ID,
            expected_nonce="expected-nonce-xyz",
            jwks=jwks,
            now=now,
        )
    assert exc_info.value.code == "invalid_signature"


def test_verify_id_token_rejects_wrong_signing_key(rsa_keypair):
    _, jwks = rsa_keypair
    attacker_priv, _ = _make_rsa_keypair("kid-primary")
    now = 1_750_000_000.0
    token = _sign_rs256_jwt(attacker_priv, _valid_claims(now=now), kid="kid-primary")
    with pytest.raises(EntraOIDCError) as exc_info:
        verify_id_token(
            token,
            tenant_id=TENANT_ID,
            client_id=CLIENT_ID,
            expected_nonce="expected-nonce-xyz",
            jwks=jwks,
            now=now,
        )
    assert exc_info.value.code == "invalid_signature"


@pytest.mark.parametrize("bad_alg", ["none", "None", "HS256", "RS384"])
def test_verify_id_token_rejects_non_rs256_alg(rsa_keypair, bad_alg):
    _, jwks = rsa_keypair
    now = 1_750_000_000.0
    header = {"typ": "JWT", "alg": bad_alg, "kid": "kid-primary"}
    h_b64 = _b64url(json.dumps(header).encode("utf-8"))
    p_b64 = _b64url(json.dumps(_valid_claims(now=now)).encode("utf-8"))
    forged = f"{h_b64}.{p_b64}.{_b64url(b"fake")}"
    with pytest.raises(EntraOIDCError) as exc_info:
        verify_id_token(
            forged,
            tenant_id=TENANT_ID,
            client_id=CLIENT_ID,
            expected_nonce="expected-nonce-xyz",
            jwks=jwks,
            now=now,
        )
    assert exc_info.value.code == "invalid_alg"


# ---------------------------------------------------------------------------
# Back-Channel Logout Token Verification
# ---------------------------------------------------------------------------


def test_verify_logout_token_valid_and_rejections(rsa_keypair):
    priv, jwks = rsa_keypair
    now = 1_750_000_000.0
    base_logout = {
        "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
        "tid": TENANT_ID,
        "aud": CLIENT_ID,
        "iat": int(now) - 5,
        "oid": "00000000-0000-0000-0000-000000000042",
        "events": {BACKCHANNEL_LOGOUT_EVENT: {}},
    }
    valid_tok = _sign_rs256_jwt(priv, base_logout, kid="kid-primary")
    claims = verify_logout_token(
        valid_tok, tenant_id=TENANT_ID, client_id=CLIENT_ID, jwks=jwks, now=now
    )
    assert claims["oid"] == base_logout["oid"]

    # Must reject logout token containing nonce
    with_nonce = _sign_rs256_jwt(priv, {**base_logout, "nonce": "nope"}, kid="kid-primary")
    with pytest.raises(EntraOIDCError) as exc1:
        verify_logout_token(
            with_nonce, tenant_id=TENANT_ID, client_id=CLIENT_ID, jwks=jwks, now=now
        )
    assert exc1.value.code == "invalid_logout_token"

    # Must reject logout token missing backchannel-logout event
    no_event = _sign_rs256_jwt(priv, {**base_logout, "events": {}}, kid="kid-primary")
    with pytest.raises(EntraOIDCError) as exc2:
        verify_logout_token(
            no_event, tenant_id=TENANT_ID, client_id=CLIENT_ID, jwks=jwks, now=now
        )
    assert exc2.value.code == "invalid_logout_token"


# ---------------------------------------------------------------------------
# User Matching & Zero Auto-Signup
# ---------------------------------------------------------------------------


def test_match_entra_user_by_pinned_oid():
    users = [
        EntraUserCandidate(
            uid=10,
            login="alice@example.com",
            email="alice@example.com",
            active=True,
            share=False,
            entra_oid="oid-alice",
        )
    ]
    res = match_entra_user({"oid": "oid-alice", "preferred_username": "renamed@example.com"}, users)
    assert res.uid == 10
    assert res.should_pin_oid is False


def test_match_entra_user_first_login_case_insensitive_and_pins_oid():
    users = [
        EntraUserCandidate(
            uid=11,
            login="Alice@Example.com",
            email="alice@example.com",
            active=True,
            share=False,
            entra_oid=None,
        )
    ]
    res = match_entra_user(
        {"oid": "oid-new-alice", "preferred_username": "ALICE@example.com"},
        users,
    )
    assert res.uid == 11
    assert res.should_pin_oid is True
    assert res.entra_oid == "oid-new-alice"


def test_match_entra_user_rejects_unknown_user():
    users = [
        EntraUserCandidate(
            uid=12,
            login="bob@example.com",
            email="bob@example.com",
            active=True,
            share=False,
            entra_oid=None,
        )
    ]
    with pytest.raises(EntraOIDCError) as exc_info:
        match_entra_user(
            {"oid": "oid-stranger", "preferred_username": "stranger@example.com"},
            users,
        )
    assert exc_info.value.code == "user_not_found"


def test_match_entra_user_rejects_inactive_user():
    users = [
        EntraUserCandidate(
            uid=13,
            login="former@example.com",
            email="former@example.com",
            active=False,
            share=False,
            entra_oid="oid-former",
        )
    ]
    with pytest.raises(EntraOIDCError) as exc_info:
        match_entra_user({"oid": "oid-former", "preferred_username": "former@example.com"}, users)
    assert exc_info.value.code == "user_inactive"


def test_match_entra_user_never_rebinds_existing_oid():
    users = [
        EntraUserCandidate(
            uid=14,
            login="carol@example.com",
            email="carol@example.com",
            active=True,
            share=False,
            entra_oid="oid-original-carol",
        )
    ]
    with pytest.raises(EntraOIDCError) as exc_info:
        match_entra_user(
            {"oid": "oid-different-person", "preferred_username": "carol@example.com"},
            users,
        )
    assert exc_info.value.code == "user_not_found"


# ---------------------------------------------------------------------------
# SSO-Only Password Blocking & Break-Glass Policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sso_only,break_glass,uid,exempt,expected",
    [
        (False, False, 10, False, True),
        (True, False, 10, False, False),
        (True, False, 2, False, False),
        (True, False, 10, True, False),
        (True, True, 10, False, False),
        (True, True, 2, False, True),
        (True, True, 10, True, True),
    ],
)
def test_is_local_password_allowed(sso_only, break_glass, uid, exempt, expected):
    assert (
        is_local_password_allowed(
            sso_only=sso_only,
            break_glass_enabled=break_glass,
            uid=uid,
            entra_sso_exempt=exempt,
        )
        is expected
    )


# ---------------------------------------------------------------------------
# Config Loading & Addon Integrity
# ---------------------------------------------------------------------------


def test_load_entra_config_env_precedence_and_secret_env_only():
    db_params = {
        TENANT_ID_PARAM: "db-tenant",
        CLIENT_ID_PARAM: "db-client",
        SSO_ONLY_PARAM: "false",
        BREAK_GLASS_PARAM: "true",
        "web.base.url": "https://db.example.com",
    }
    cfg = load_entra_config(
        env={
            "ERPFORGE_ENTRA_TENANT_ID": TENANT_ID,
            "ERPFORGE_ENTRA_CLIENT_ID": CLIENT_ID,
            "ERPFORGE_ENTRA_CLIENT_SECRET": CLIENT_SECRET,
            "ERPFORGE_ENTRA_SSO_ONLY": "true",
            "ERPFORGE_ENTRA_BASE_URL": BASE_URL,
        },
        get_param=lambda k, d="": db_params.get(k, d),
    )
    assert cfg.is_configured is True
    assert cfg.tenant_id == TENANT_ID
    assert cfg.client_id == CLIENT_ID
    assert cfg.client_secret == CLIENT_SECRET
    assert cfg.sso_only is True
    assert cfg.base_url == BASE_URL
    assert cfg.break_glass_enabled is True

    # Force-disable break-glass via env var
    cfg_locked = load_entra_config(
        env={"ERPFORGE_ENTRA_BREAK_GLASS_DISABLE": "true"},
        get_param=lambda k, d="": db_params.get(k, d),
    )
    assert cfg_locked.break_glass_enabled is False
    assert cfg_locked.is_configured is False  # no client_secret in env


def _db_params_with_secret(secret: str | None) -> dict[str, str]:
    params = {
        TENANT_ID_PARAM: TENANT_ID,
        CLIENT_ID_PARAM: CLIENT_ID,
        SSO_ONLY_PARAM: "true",
        "web.base.url": BASE_URL,
    }
    if secret is not None:
        params[CLIENT_SECRET_PARAM] = secret
    return params


def test_client_secret_env_takes_precedence_over_system_parameter():
    params = _db_params_with_secret("db-client-secret-not-real")
    cfg = load_entra_config(
        env={"ERPFORGE_ENTRA_CLIENT_SECRET": CLIENT_SECRET},
        get_param=lambda k, d="": params.get(k, d),
    )
    assert cfg.client_secret == CLIENT_SECRET
    assert cfg.is_configured is True


def test_client_secret_falls_back_to_system_parameter_when_env_unset():
    params = _db_params_with_secret("  db-client-secret-not-real  ")
    cfg = load_entra_config(env={}, get_param=lambda k, d="": params.get(k, d))
    assert cfg.client_secret == "db-client-secret-not-real"
    assert cfg.is_configured is True


def test_client_secret_falls_back_to_system_parameter_when_env_whitespace():
    params = _db_params_with_secret("db-client-secret-not-real")
    cfg = load_entra_config(
        env={"ERPFORGE_ENTRA_CLIENT_SECRET": "   "},
        get_param=lambda k, d="": params.get(k, d),
    )
    assert cfg.client_secret == "db-client-secret-not-real"
    assert cfg.is_configured is True


def test_client_secret_missing_everywhere_is_unconfigured():
    for db_secret in (None, "", "   "):
        params = _db_params_with_secret(db_secret)
        cfg = load_entra_config(env={}, get_param=lambda k, d="", p=params: p.get(k, d))
        assert cfg.client_secret == ""
        assert cfg.is_configured is False
    cfg_no_params = load_entra_config(env={}, get_param=None)
    assert cfg_no_params.client_secret == ""
    assert cfg_no_params.is_configured is False


def test_config_repr_redacts_client_secret():
    params = _db_params_with_secret("db-client-secret-not-real")
    cfg = load_entra_config(env={}, get_param=lambda k, d="": params.get(k, d))
    assert cfg.client_secret == "db-client-secret-not-real"
    for text in (repr(cfg), str(cfg), f"{cfg}"):
        assert "db-client-secret-not-real" not in text
        assert "***" in text
    empty = load_entra_config(env={}, get_param=None)
    assert "***" not in repr(empty)


def test_addon_manifest_and_xml_views_valid():
    manifest_text = (ADDON_ROOT / "__manifest__.py").read_text(encoding="utf-8")
    manifest = ast.literal_eval(manifest_text)
    assert manifest["license"] == "Other OSI approved licence"
    assert manifest["version"].startswith("20.0.")
    assert "web" in manifest["depends"]
    for rel in manifest["data"]:
        xml_path = ADDON_ROOT / rel
        assert xml_path.exists(), f"Missing view file: {rel}"
        ET.parse(xml_path)


# ---------------------------------------------------------------------------
# Account picker prompt (v20.0.1.2.0)
# ---------------------------------------------------------------------------


def _prompt_of(url: str) -> list[str] | None:
    return parse_qs(urlsplit(url).query).get("prompt")


def test_authorization_url_includes_select_account_by_default(entra_config: EntraConfig):
    url = build_authorization_url(
        entra_config, state="s", nonce="n", code_challenge="c"
    )
    assert _prompt_of(url) == ["select_account"]


@pytest.mark.parametrize("prompt", ["none", "NONE", "", "   "])
def test_authorization_url_omits_prompt_when_disabled(entra_config: EntraConfig, prompt: str):
    url = build_authorization_url(
        entra_config, state="s", nonce="n", code_challenge="c", prompt=prompt
    )
    assert _prompt_of(url) is None


def test_authorization_url_uses_explicit_prompt(entra_config: EntraConfig):
    url = build_authorization_url(
        entra_config, state="s", nonce="n", code_challenge="c", prompt="login"
    )
    assert _prompt_of(url) == ["login"]


def test_config_prompt_defaults_to_select_account():
    cfg = load_entra_config(env={}, get_param=None)
    assert cfg.prompt == "select_account"


def test_config_prompt_from_env():
    cfg = load_entra_config(env={"ERPFORGE_ENTRA_PROMPT": "login"}, get_param=None)
    assert cfg.prompt == "login"
    cfg_none = load_entra_config(env={"ERPFORGE_ENTRA_PROMPT": "none"}, get_param=None)
    assert cfg_none.prompt == ""
    cfg_empty = load_entra_config(env={"ERPFORGE_ENTRA_PROMPT": ""}, get_param=None)
    assert cfg_empty.prompt == ""


def test_config_prompt_from_system_parameter_and_env_precedence():
    params = {"erpforge_entra_sso.prompt": "consent"}
    cfg = load_entra_config(env={}, get_param=lambda k, d="": params.get(k, d))
    assert cfg.prompt == "consent"
    cfg2 = load_entra_config(
        env={"ERPFORGE_ENTRA_PROMPT": "select_account"},
        get_param=lambda k, d="": {"erpforge_entra_sso.prompt": "login"}.get(k, d),
    )
    assert cfg2.prompt == "select_account"
    cfg3 = load_entra_config(env={"ERPFORGE_ENTRA_PROMPT": "bogus"}, get_param=None)
    assert cfg3.prompt == "select_account"


# ---------------------------------------------------------------------------
# Missing oid claim recovery (v20.0.1.2.0)
# ---------------------------------------------------------------------------


def test_verify_id_token_can_allow_missing_oid(rsa_keypair):
    priv, jwks = rsa_keypair
    claims = _valid_claims()
    claims.pop("oid")
    token = _sign_rs256_jwt(priv, claims, kid="kid-primary")
    verified = verify_id_token(
        token,
        tenant_id=TENANT_ID,
        client_id=CLIENT_ID,
        expected_nonce="expected-nonce-xyz",
        jwks=jwks,
        require_oid=False,
    )
    assert "oid" not in verified
    with pytest.raises(EntraOIDCError) as exc_info:
        verify_id_token(
            token,
            tenant_id=TENANT_ID,
            client_id=CLIENT_ID,
            expected_nonce="expected-nonce-xyz",
            jwks=jwks,
        )
    assert exc_info.value.code == "missing_oid"


def test_supplement_takes_oid_from_verified_access_token(rsa_keypair):
    priv, jwks = rsa_keypair
    id_claims = _valid_claims()
    id_claims.pop("oid")
    id_claims.pop("preferred_username")
    now = int(time.time())
    access = _sign_rs256_jwt(
        priv,
        {
            "tid": TENANT_ID,
            "aud": "00000003-0000-0000-c000-000000000000",
            "sub": "graph-pairwise-sub",
            "oid": "00000000-0000-0000-0000-000000000099",
            "preferred_username": "bob@example.com",
            "exp": now + 3600,
        },
        kid="kid-primary",
    )
    merged = supplement_identity_claims(
        id_claims, access_token=access, tenant_id=TENANT_ID, jwks=jwks
    )
    assert merged["oid"] == "00000000-0000-0000-0000-000000000099"
    assert merged["preferred_username"] == "bob@example.com"


def test_supplement_rejects_access_token_from_other_tenant_and_falls_back_to_sub(rsa_keypair):
    priv, jwks = rsa_keypair
    id_claims = _valid_claims()
    id_claims.pop("oid")
    access = _sign_rs256_jwt(
        priv,
        {
            "tid": "99999999-9999-9999-9999-999999999999",
            "sub": "x",
            "oid": "attacker-oid",
            "exp": int(time.time()) + 3600,
        },
        kid="kid-primary",
    )
    merged = supplement_identity_claims(
        id_claims, access_token=access, tenant_id=TENANT_ID, jwks=jwks
    )
    assert merged["oid"] == "sub:" + id_claims["sub"]


def test_supplement_rejects_access_token_with_bad_signature_and_falls_back_to_sub(rsa_keypair):
    _priv, jwks = rsa_keypair
    other_priv, _ = _make_rsa_keypair("kid-primary")
    id_claims = _valid_claims()
    id_claims.pop("oid")
    access = _sign_rs256_jwt(
        other_priv,
        {"tid": TENANT_ID, "oid": "forged-oid", "exp": int(time.time()) + 3600},
        kid="kid-primary",
    )
    merged = supplement_identity_claims(
        id_claims, access_token=access, tenant_id=TENANT_ID, jwks=jwks
    )
    assert merged["oid"] == "sub:" + id_claims["sub"]


def test_supplement_keeps_existing_oid(rsa_keypair):
    _, jwks = rsa_keypair
    claims = _valid_claims()
    merged = supplement_identity_claims(
        claims, access_token=None, tenant_id=TENANT_ID, jwks=jwks
    )
    assert merged["oid"] == claims["oid"]


def test_supplement_without_oid_or_sub_raises(rsa_keypair):
    _, jwks = rsa_keypair
    claims = _valid_claims()
    claims.pop("oid")
    claims.pop("sub")
    with pytest.raises(EntraOIDCError) as exc_info:
        supplement_identity_claims(claims, access_token=None, tenant_id=TENANT_ID, jwks=jwks)
    assert exc_info.value.code == "missing_oid"


def test_jwt_claim_names_returns_names_only(rsa_keypair):
    priv, _ = rsa_keypair
    token = _sign_rs256_jwt(priv, {"oid": "secret-value", "sub": "s"}, kid="kid-primary")
    assert jwt_claim_names(token) == ["oid", "sub"]
    assert jwt_claim_names("not-a-jwt") == []
    assert jwt_claim_names(None) == []


def test_login_template_button_is_link_outside_form():
    xml = (ADDON_ROOT / "views" / "login_templates.xml").read_text(encoding="utf-8")
    root = ET.fromstring(xml)
    anchors = [a for a in root.iter("a") if "Sign in with Microsoft" in "".join(a.itertext())]
    assert anchors, "Microsoft sign-in link missing"
    for a in anchors:
        assert a.get("role") == "button"
        assert "disabled" not in a.attrib
        assert "t-att-href" in a.attrib
    # The primary SSO card is inserted before the local login form, not inside it.
    assert 'position="before"' in xml


# ---------------------------------------------------------------------------
# Password + TOTP login allowlist (v20.0.1.3.0)
# ---------------------------------------------------------------------------

from lib.config import (
    PASSWORD_TOTP_LOGINS_PARAM,
    login_in_allowlist,
    parse_login_allowlist,
)


def test_password_totp_logins_param_name_and_default_empty():
    assert PASSWORD_TOTP_LOGINS_PARAM == "erpforge_entra_sso.password_totp_logins"
    assert parse_login_allowlist(None) == frozenset()
    assert parse_login_allowlist("") == frozenset()
    assert parse_login_allowlist("  , ,") == frozenset()


def test_parse_login_allowlist_splits_and_normalizes():
    assert parse_login_allowlist(" Optivantage-Assistant , other ") == frozenset(
        {"optivantage-assistant", "other"}
    )


def test_allowlist_matching_rules():
    allow = parse_login_allowlist("optivantage-assistant")
    # listed login matches, case-insensitively and ignoring surrounding spaces
    assert login_in_allowlist("optivantage-assistant", allow)
    assert login_in_allowlist(" Optivantage-Assistant ", allow)
    # non-listed users, including admin, never match
    assert not login_in_allowlist("admin", allow)
    assert not login_in_allowlist("dov@optivantagesolutions.com", allow)
    assert not login_in_allowlist("", allow)
    assert not login_in_allowlist(None, allow)
    # empty allowlist matches nobody
    assert not login_in_allowlist("optivantage-assistant", parse_login_allowlist(""))
    # partial matches are not accepted
    assert not login_in_allowlist("optivantage", allow)
    assert not login_in_allowlist("optivantage-assistant2", allow)


def test_break_glass_rules_unchanged_for_admin():
    # With SSO-only on and break-glass off, admin (uid 2) is still refused.
    assert not is_local_password_allowed(
        sso_only=True, break_glass_enabled=False, uid=2, entra_sso_exempt=False
    )
    assert is_local_password_allowed(
        sso_only=True, break_glass_enabled=True, uid=2, entra_sso_exempt=False
    )


def test_login_template_service_account_link_and_form():
    xml = (ADDON_ROOT / "views" / "login_templates.xml").read_text(encoding="utf-8")
    assert "Service account sign-in" in xml
    assert "/web/login?service=1" in xml
    assert "entra_service_link and not entra_service_form" in xml
    assert "or entra_service_form" in xml


def test_controller_only_lets_allowlisted_post_through():
    src = (ADDON_ROOT / "controllers" / "main.py").read_text(encoding="utf-8")
    assert "and not posted_allowlisted" in src
    assert "_entra_password_totp_allowlist" in src


def test_models_require_totp_and_api_key_only_for_rpc():
    src = (ADDON_ROOT / "models" / "res_users.py").read_text(encoding="utf-8")
    assert "totp_enabled" in src
    assert "res.users.apikeys" in src
    assert "if not config.sso_only or config.break_glass_enabled:" in src
