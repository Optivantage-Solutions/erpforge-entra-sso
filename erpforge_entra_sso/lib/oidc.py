# SPDX-License-Identifier: Apache-2.0
"""Pure-Python Microsoft Entra ID OIDC, PKCE, JWKS/RS256, and SSO policy core.

Uses only the Python standard library plus cryptography and requests,
both of which ship inside the official Odoo 20.0 Community runtime image.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .config import EntraConfig

OIDC_SCOPE = "openid profile email"
BACKCHANNEL_LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
DEFAULT_CLOCK_SKEW_SECONDS = 60
DEFAULT_JWKS_TTL_SECONDS = 3600
DEFAULT_HTTP_TIMEOUT_SECONDS = 15
DEFAULT_ADMIN_UID = 2


class EntraOIDCError(Exception):
    """Raised when OIDC protocol, token, signature, or claim verification fails."""

    def __init__(self, message: str, *, code: str = "oidc_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PKCEPair:
    """RFC 7636 PKCE verifier and S256 challenge pair."""

    code_verifier: str
    code_challenge: str
    code_challenge_method: str = "S256"


@dataclass(frozen=True)
class EntraUserCandidate:
    """Lightweight representation of an Odoo user for pure-Python matching."""

    uid: int
    login: str
    email: str | None
    active: bool
    share: bool
    entra_oid: str | None


@dataclass(frozen=True)
class UserMatchResult:
    """Outcome of matching verified Entra ID token claims to an Odoo user."""

    uid: int
    login: str
    should_pin_oid: bool
    entra_oid: str


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment:
        raise EntraOIDCError("Invalid base64url segment.", code="invalid_token")
    pad = "=" * ((4 - len(segment) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(segment + pad)
    except Exception as exc:
        raise EntraOIDCError("Malformed base64url encoding.", code="invalid_token") from exc


def compute_s256_challenge(code_verifier: str) -> str:
    """Compute the RFC 7636 S256 PKCE code challenge for a verifier."""
    if not (43 <= len(code_verifier) <= 128):
        raise ValueError("PKCE code_verifier must be between 43 and 128 characters.")
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return _b64url_encode(digest)


def build_pkce_pair() -> PKCEPair:
    """Generate a cryptographically random PKCE verifier and S256 challenge."""
    # 64 random bytes -> 86 base64url characters (well within RFC 7636 43..128 bounds).
    verifier = secrets.token_urlsafe(64)
    return PKCEPair(
        code_verifier=verifier,
        code_challenge=compute_s256_challenge(verifier),
    )


def sanitize_redirect_path(redirect: str | None, *, default: str = "/odoo") -> str:
    """Allow only safe relative redirect paths to prevent open redirects."""
    if not redirect:
        return default
    candidate = redirect.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return default
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return default
    return candidate


def build_authorization_url(
    config: EntraConfig,
    *,
    state: str,
    nonce: str,
    code_challenge: str,
    scope: str = OIDC_SCOPE,
    prompt: str | None = "select_account",
) -> str:
    """Build the Microsoft Entra ID v2.0 OIDC authorization URL with PKCE S256."""
    if not config.tenant_id or not config.client_id:
        raise EntraOIDCError("Entra tenant_id and client_id are required.", code="not_configured")
    if not config.base_url:
        raise EntraOIDCError("Base URL is required to build redirect_uri.", code="not_configured")
    params: dict[str, str] = {
        "client_id": config.client_id,
        "response_type": "code",
        "redirect_uri": config.redirect_uri,
        "response_mode": "query",
        "scope": scope,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    # Default to select_account so Microsoft shows the account picker instead of
    # silently reusing the browser's current Microsoft session. "none" or an
    # empty string omits the parameter.
    if prompt and prompt.strip() and prompt.strip().lower() != "none":
        params["prompt"] = prompt.strip()
    return f"{config.authorize_endpoint}?{urlencode(params)}"


def exchange_authorization_code(
    config: EntraConfig,
    *,
    code: str,
    code_verifier: str,
    timeout: int = DEFAULT_HTTP_TIMEOUT_SECONDS,
    http_post: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Exchange an authorization code + PKCE verifier at Entra token endpoint."""
    if not config.is_configured:
        raise EntraOIDCError("Entra OIDC is not fully configured.", code="not_configured")
    if not code or not code_verifier:
        raise EntraOIDCError("Missing authorization code or PKCE verifier.", code="invalid_request")

    poster = requests.post if http_post is None else http_post
    payload = {
        "client_id": config.client_id,
        "client_secret": config.client_secret,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config.redirect_uri,
        "code_verifier": code_verifier,
        "scope": OIDC_SCOPE,
    }
    try:
        response = poster(
            config.token_endpoint,
            data=payload,
            headers={"Accept": "application/json"},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise EntraOIDCError(
            "Failed to contact Entra token endpoint.", code="token_network"
        ) from exc

    if response.status_code != 200:
        raise EntraOIDCError(
            f"Entra token endpoint returned HTTP {response.status_code}.",
            code="token_exchange_failed",
        )

    try:
        body = response.json()
    except ValueError as exc:
        raise EntraOIDCError(
            "Entra token endpoint returned invalid JSON.", code="token_invalid"
        ) from exc

    if not isinstance(body, dict) or not body.get("id_token"):
        raise EntraOIDCError(
            "Entra token response did not contain an id_token.", code="missing_id_token"
        )
    return body


def _rsa_public_key_from_jwk(jwk: Mapping[str, Any]) -> rsa.RSAPublicKey:
    """Construct a cryptography RSAPublicKey from an RSA JWK dict."""
    if jwk.get("kty") != "RSA":
        raise EntraOIDCError("Unsupported JWK key type; expected RSA.", code="unsupported_jwk")
    n_bytes = _b64url_decode(str(jwk.get("n", "")))
    e_bytes = _b64url_decode(str(jwk.get("e", "")))
    if not n_bytes or not e_bytes:
        raise EntraOIDCError("RSA JWK missing modulus or exponent.", code="invalid_jwk")
    n_int = int.from_bytes(n_bytes, byteorder="big")
    e_int = int.from_bytes(e_bytes, byteorder="big")
    return rsa.RSAPublicNumbers(e_int, n_int).public_key()


def _parse_jwt_parts(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    """Decode JWT header, payload, signing input bytes, and signature bytes."""
    if not isinstance(token, str):
        raise EntraOIDCError("JWT must be a string.", code="invalid_token")
    parts = token.split(".")
    if len(parts) != 3:
        raise EntraOIDCError(
            "JWT must contain exactly three dot-separated segments.", code="invalid_token"
        )
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EntraOIDCError(
            "JWT header or payload is not valid UTF-8 JSON.", code="invalid_token"
        ) from exc
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise EntraOIDCError("JWT header and payload must be JSON objects.", code="invalid_token")
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    signature = _b64url_decode(sig_b64)
    return header, payload, signing_input, signature


class JWKSCache:
    """Thread-safe TTL cache for Entra ID JWKS documents with key-rotation refresh."""

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_JWKS_TTL_SECONDS,
        timeout: int = DEFAULT_HTTP_TIMEOUT_SECONDS,
        http_get: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._timeout = timeout
        self._http_get = requests.get if http_get is None else http_get
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}

    def get_jwks(self, jwks_uri: str, *, force_refresh: bool = False) -> dict[str, Any]:
        now = self._clock()
        if not force_refresh:
            with self._lock:
                cached = self._entries.get(jwks_uri)
                if cached is not None and (now - cached[0]) < self._ttl_seconds:
                    return cached[1]

        try:
            response = self._http_get(
                jwks_uri,
                headers={"Accept": "application/json"},
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise EntraOIDCError("Failed to fetch Entra JWKS.", code="jwks_network") from exc

        if response.status_code != 200:
            raise EntraOIDCError(
                f"Entra JWKS endpoint returned HTTP {response.status_code}.",
                code="jwks_http_error",
            )
        try:
            jwks = response.json()
        except ValueError as exc:
            raise EntraOIDCError(
                "Entra JWKS endpoint returned invalid JSON.", code="jwks_invalid"
            ) from exc
        if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
            raise EntraOIDCError("Entra JWKS payload missing keys list.", code="jwks_invalid")

        with self._lock:
            self._entries[jwks_uri] = (self._clock(), jwks)
        return jwks

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def _select_jwk(jwks: Mapping[str, Any], kid: str | None) -> Mapping[str, Any] | None:
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        return None
    for key in keys:
        if not isinstance(key, Mapping):
            continue
        if key.get("kty") != "RSA":
            continue
        if kid is not None and key.get("kid") != kid:
            continue
        use = key.get("use")
        if use is not None and use != "sig":
            continue
        return key
    return None


def _verify_rs256_jwt(
    token: str,
    *,
    jwks: Mapping[str, Any] | None = None,
    jwks_uri: str | None = None,
    jwks_cache: JWKSCache | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify RS256 signature of a JWT against a JWKS dict or cached JWKS URI."""
    header, payload, signing_input, signature = _parse_jwt_parts(token)

    alg = header.get("alg")
    if alg != "RS256":
        raise EntraOIDCError(
            f"Unsupported JWT algorithm {alg!r}; only RS256 is permitted.",
            code="invalid_alg",
        )

    kid = header.get("kid")
    if kid is not None and not isinstance(kid, str):
        raise EntraOIDCError("JWT kid header must be a string.", code="invalid_token")

    jwk: Mapping[str, Any] | None = None
    if jwks is not None:
        jwk = _select_jwk(jwks, kid)
    elif jwks_uri and jwks_cache is not None:
        doc = jwks_cache.get_jwks(jwks_uri, force_refresh=False)
        jwk = _select_jwk(doc, kid)
        if jwk is None:
            # Key may have rotated; force one refresh.
            doc = jwks_cache.get_jwks(jwks_uri, force_refresh=True)
            jwk = _select_jwk(doc, kid)
    else:
        raise EntraOIDCError(
            "Either jwks or (jwks_uri + jwks_cache) is required.", code="jwks_missing"
        )

    if jwk is None:
        raise EntraOIDCError("No matching RSA signing key found in JWKS.", code="unknown_kid")

    public_key = _rsa_public_key_from_jwk(jwk)
    try:
        public_key.verify(
            signature,
            signing_input,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature as exc:
        raise EntraOIDCError(
            "JWT RS256 signature verification failed.", code="invalid_signature"
        ) from exc

    return header, payload


def _validate_common_claims(
    claims: Mapping[str, Any],
    *,
    tenant_id: str,
    client_id: str,
    now: float,
    clock_skew: int,
    require_exp: bool = True,
) -> None:
    """Validate iss, tid, aud, exp, nbf, and iat claims."""
    expected_iss = f"https://login.microsoftonline.com/{tenant_id}/v2.0"
    iss = claims.get("iss")
    if not isinstance(iss, str) or not hmac.compare_digest(iss, expected_iss):
        raise EntraOIDCError(
            "Token issuer (iss) does not match configured tenant.", code="invalid_iss"
        )

    tid = claims.get("tid")
    if not isinstance(tid, str) or not hmac.compare_digest(tid, tenant_id):
        raise EntraOIDCError(
            "Token tenant (tid) does not match configured tenant.", code="invalid_tid"
        )

    aud = claims.get("aud")
    if isinstance(aud, str):
        aud_ok = hmac.compare_digest(aud, client_id)
    elif isinstance(aud, list):
        aud_ok = any(isinstance(a, str) and hmac.compare_digest(a, client_id) for a in aud)
        if aud_ok and len(aud) > 1:
            azp = claims.get("azp")
            if not isinstance(azp, str) or not hmac.compare_digest(azp, client_id):
                aud_ok = False
    else:
        aud_ok = False
    if not aud_ok:
        raise EntraOIDCError(
            "Token audience (aud) does not match configured client.", code="invalid_aud"
        )

    exp = claims.get("exp")
    if require_exp:
        if not isinstance(exp, (int, float)) or isinstance(exp, bool):
            raise EntraOIDCError("Token missing numeric exp claim.", code="invalid_exp")
        if now > float(exp) + clock_skew:
            raise EntraOIDCError("Token has expired.", code="token_expired")
    elif exp is not None:
        if not isinstance(exp, (int, float)) or isinstance(exp, bool):
            raise EntraOIDCError("Token has invalid exp claim.", code="invalid_exp")
        if now > float(exp) + clock_skew:
            raise EntraOIDCError("Token has expired.", code="token_expired")

    nbf = claims.get("nbf")
    if nbf is not None:
        if not isinstance(nbf, (int, float)) or isinstance(nbf, bool):
            raise EntraOIDCError("Token has invalid nbf claim.", code="invalid_nbf")
        if float(nbf) - clock_skew > now:
            raise EntraOIDCError("Token is not yet valid (nbf).", code="token_not_yet_valid")

    iat = claims.get("iat")
    if iat is not None:
        if not isinstance(iat, (int, float)) or isinstance(iat, bool):
            raise EntraOIDCError("Token has invalid iat claim.", code="invalid_iat")
        if float(iat) - clock_skew > now:
            raise EntraOIDCError("Token issued-at (iat) is in the future.", code="invalid_iat")


def verify_id_token(
    id_token: str,
    *,
    tenant_id: str,
    client_id: str,
    expected_nonce: str,
    jwks: Mapping[str, Any] | None = None,
    jwks_uri: str | None = None,
    jwks_cache: JWKSCache | None = None,
    now: float | None = None,
    clock_skew: int = DEFAULT_CLOCK_SKEW_SECONDS,
    require_oid: bool = True,
) -> dict[str, Any]:
    """Verify an Entra ID OIDC ID token RS256 signature and required claims.

    When ``require_oid`` is False, a missing ``oid`` claim does not fail
    verification; the caller must then supply the object id from another
    verified source (see ``supplement_identity_claims``).
    """
    if not expected_nonce:
        raise EntraOIDCError("Expected nonce is required.", code="missing_nonce")

    _, claims = _verify_rs256_jwt(
        id_token,
        jwks=jwks,
        jwks_uri=jwks_uri,
        jwks_cache=jwks_cache,
    )

    current_time = time.time() if now is None else now
    _validate_common_claims(
        claims,
        tenant_id=tenant_id,
        client_id=client_id,
        now=current_time,
        clock_skew=clock_skew,
        require_exp=True,
    )

    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not hmac.compare_digest(nonce, expected_nonce):
        raise EntraOIDCError("Token nonce mismatch.", code="invalid_nonce")

    oid = claims.get("oid")
    if (not isinstance(oid, str) or not oid.strip()) and require_oid:
        raise EntraOIDCError("Token missing required oid claim.", code="missing_oid")

    return claims


def jwt_claim_names(token: str | None) -> list[str]:
    """Return the claim names (never values) of a JWT payload, for safe diagnostics."""
    if not isinstance(token, str) or token.count(".") != 2:
        return []
    try:
        _, payload, _, _ = _parse_jwt_parts(token)
    except EntraOIDCError:
        return []
    return sorted(str(k) for k in payload)


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def supplement_identity_claims(
    claims: dict[str, Any],
    *,
    access_token: str | None,
    tenant_id: str,
    jwks: Mapping[str, Any] | None = None,
    jwks_uri: str | None = None,
    jwks_cache: JWKSCache | None = None,
    now: float | None = None,
    clock_skew: int = DEFAULT_CLOCK_SKEW_SECONDS,
) -> dict[str, Any]:
    """Ensure verified ID-token claims carry a stable user identifier.

    Some Entra ID tokens arrive without ``oid`` (and sometimes without
    ``preferred_username``). The access token issued in the same token response
    for Microsoft Graph normally carries ``oid``. When the ID token lacks
    ``oid``, verify that access token's RS256 signature against the tenant JWKS,
    check its tenant and expiry (the access token comes from the same token
    response, so it belongs to the same sign-in). Then copy ``oid`` (and missing
    ``preferred_username`` / ``email``) from it.

    If no verified ``oid`` is available, fall back to the ID token ``sub``,
    which is immutable and unique to this application. Raises
    ``missing_oid`` only when neither identifier exists.
    """
    merged = dict(claims)
    if _has_text(merged.get("oid")):
        return merged

    id_sub = merged.get("sub")
    if isinstance(access_token, str) and access_token.count(".") == 2:
        try:
            _, at_claims = _verify_rs256_jwt(
                access_token,
                jwks=jwks,
                jwks_uri=jwks_uri,
                jwks_cache=jwks_cache,
            )
            current_time = time.time() if now is None else now
            tid = at_claims.get("tid")
            exp = at_claims.get("exp")
            tenant_ok = isinstance(tid, str) and hmac.compare_digest(tid, tenant_id)
            exp_ok = (
                isinstance(exp, (int, float))
                and not isinstance(exp, bool)
                and current_time <= float(exp) + clock_skew
            )
            # The access token comes from the same token response as the ID token,
            # but its sub is pairwise for the resource (Microsoft Graph), so it is
            # not compared with the ID token sub.
            if tenant_ok and exp_ok:
                if _has_text(at_claims.get("oid")):
                    merged["oid"] = str(at_claims["oid"]).strip()
                for key in ("preferred_username", "email", "upn"):
                    if not _has_text(merged.get(key)) and _has_text(at_claims.get(key)):
                        merged[key] = at_claims[key]
        except EntraOIDCError:
            pass

    if not _has_text(merged.get("oid")):
        if _has_text(id_sub):
            merged["oid"] = "sub:" + str(id_sub).strip()
        else:
            raise EntraOIDCError(
                "Token missing required oid claim and no subject identifier.",
                code="missing_oid",
            )
    return merged


def verify_logout_token(
    logout_token: str,
    *,
    tenant_id: str,
    client_id: str,
    jwks: Mapping[str, Any] | None = None,
    jwks_uri: str | None = None,
    jwks_cache: JWKSCache | None = None,
    now: float | None = None,
    clock_skew: int = DEFAULT_CLOCK_SKEW_SECONDS,
) -> dict[str, Any]:
    """Verify an Entra ID OIDC Back-Channel Logout token (OIDC BCL 1.0)."""
    _, claims = _verify_rs256_jwt(
        logout_token,
        jwks=jwks,
        jwks_uri=jwks_uri,
        jwks_cache=jwks_cache,
    )

    current_time = time.time() if now is None else now
    _validate_common_claims(
        claims,
        tenant_id=tenant_id,
        client_id=client_id,
        now=current_time,
        clock_skew=clock_skew,
        require_exp=False,
    )

    if "nonce" in claims:
        raise EntraOIDCError(
            "Logout token MUST NOT contain a nonce claim.", code="invalid_logout_token"
        )

    events = claims.get("events")
    if not isinstance(events, Mapping) or BACKCHANNEL_LOGOUT_EVENT not in events:
        raise EntraOIDCError(
            "Logout token missing backchannel-logout event claim.", code="invalid_logout_token"
        )

    if not any(isinstance(claims.get(k), str) and claims[k].strip() for k in ("oid", "sub", "sid")):
        raise EntraOIDCError(
            "Logout token must contain at least one of oid, sub, or sid.",
            code="invalid_logout_token",
        )

    return claims


def _normalize_identifier(value: str | None) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def match_entra_user(
    claims: Mapping[str, Any],
    candidates: Iterable[EntraUserCandidate],
    *,
    allow_portal_users: bool = False,
) -> UserMatchResult:
    """Match verified Entra ID claims to a pre-provisioned active Odoo user.

    Matching order:
    1. Exact match on entra_oid == claims["oid"] (inactive pinned users are rejected
       rather than falling through).
    2. Case-insensitive match on login or email against verified preferred_username
       or email claims among unpinned users. Ambiguous matches are rejected.
    3. Never auto-creates users; raises EntraOIDCError(code="user_not_found").
    """
    oid = claims.get("oid")
    if not isinstance(oid, str) or not oid.strip():
        raise EntraOIDCError("Missing Entra oid claim.", code="missing_oid")
    oid = oid.strip()

    all_users = list(candidates)

    # 1. Exact OID match takes precedence.
    oid_matches = [u for u in all_users if u.entra_oid == oid]
    if oid_matches:
        if len(oid_matches) > 1:
            raise EntraOIDCError(
                "Multiple Odoo users share the same Entra OID.", code="ambiguous_user"
            )
        user = oid_matches[0]
        if not user.active:
            raise EntraOIDCError("Matched Odoo user is inactive.", code="user_inactive")
        if user.share and not allow_portal_users:
            raise EntraOIDCError(
                "Portal/share users are not permitted for internal Entra SSO.",
                code="user_not_internal",
            )
        return UserMatchResult(uid=user.uid, login=user.login, should_pin_oid=False, entra_oid=oid)

    # 2. First-login match by verified preferred_username or email (case-insensitive).
    claim_identifiers = {
        ident
        for ident in (
            _normalize_identifier(claims.get("preferred_username")),
            _normalize_identifier(claims.get("email")),
        )
        if ident
    }
    if not claim_identifiers:
        raise EntraOIDCError(
            "Entra token lacks email/preferred_username for first-login matching.",
            code="user_not_found",
        )

    matched: list[EntraUserCandidate] = []
    for user in all_users:
        if user.entra_oid:
            # Already pinned to a different Entra OID — never rebind silently.
            continue
        user_identifiers = {
            ident
            for ident in (_normalize_identifier(user.login), _normalize_identifier(user.email))
            if ident
        }
        if claim_identifiers & user_identifiers:
            matched.append(user)

    if not matched:
        raise EntraOIDCError(
            "No matching Odoo user account exists for this Microsoft account.",
            code="user_not_found",
        )
    if len(matched) > 1:
        raise EntraOIDCError(
            "Ambiguous first-login match across multiple Odoo users.", code="ambiguous_user"
        )

    user = matched[0]
    if not user.active:
        raise EntraOIDCError("Matched Odoo user is inactive.", code="user_inactive")
    if user.share and not allow_portal_users:
        raise EntraOIDCError(
            "Portal/share users are not permitted for internal Entra SSO.",
            code="user_not_internal",
        )

    return UserMatchResult(uid=user.uid, login=user.login, should_pin_oid=True, entra_oid=oid)


def is_local_password_allowed(
    *,
    sso_only: bool,
    break_glass_enabled: bool,
    uid: int,
    entra_sso_exempt: bool,
    admin_uid: int = DEFAULT_ADMIN_UID,
) -> bool:
    """Return True if local password authentication is permitted for this user.

    When sso_only is True, local passwords are blocked for everyone unless
    break-glass is explicitly enabled AND the user is either the designated
    admin (uid == 2) or explicitly flagged entra_sso_exempt.
    """
    if not sso_only:
        return True
    if not break_glass_enabled:
        return False
    return uid == admin_uid or bool(entra_sso_exempt)
