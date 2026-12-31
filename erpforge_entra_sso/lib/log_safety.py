# SPDX-License-Identifier: Apache-2.0
"""Keep OAuth secrets and raw query strings out of server logs."""

from __future__ import annotations

import contextvars
import functools
import hashlib
import logging
import re
from urllib.parse import parse_qsl, quote, quote_plus

_KNOWN_ERRORS = frozenset({
    "access_denied",
    "ambiguous_user",
    "consent_required",
    "interaction_required",
    "invalid_alg",
    "invalid_aud",
    "invalid_client",
    "invalid_exp",
    "invalid_grant",
    "invalid_iat",
    "invalid_iss",
    "invalid_jwk",
    "invalid_logout_token",
    "invalid_nbf",
    "invalid_nonce",
    "invalid_request",
    "invalid_scope",
    "invalid_signature",
    "invalid_tid",
    "invalid_token",
    "jwks_http_error",
    "jwks_invalid",
    "jwks_missing",
    "jwks_network",
    "login_required",
    "missing_id_token",
    "missing_nonce",
    "missing_oid",
    "not_configured",
    "oidc_error",
    "server_error",
    "temporarily_unavailable",
    "token_exchange_failed",
    "token_expired",
    "token_invalid",
    "token_network",
    "token_not_yet_valid",
    "unauthorized_client",
    "unknown_kid",
    "unsupported_jwk",
    "unsupported_response_type",
    "user_inactive",
    "user_not_found",
    "user_not_internal",
})

_SENSITIVE_NAMES = frozenset({
    "access_token",
    "code",
    "code_verifier",
    "error_description",
    "id_token",
    "logout_token",
    "nonce",
    "refresh_token",
    "session_state",
    "state",
    "token",
})

_AUTH_PATHS = ("/auth_entra/callback", "/auth_entra/backchannel_logout")
_context: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar(
    "erpforge_entra_log_secrets", default=None
)
_request_provider = None


def short_hash(value) -> str:
    if value is None or value == "":
        return "none"
    return hashlib.sha256(str(value).encode("utf-8", errors="replace")).hexdigest()[:10]


def safe_error_code(code) -> str:
    """Return a known error code, or a generic label with a short hash."""
    if isinstance(code, str) and code in _KNOWN_ERRORS:
        return code
    return f"other#{short_hash(code)}"


def safe_login_type(value) -> str:
    if isinstance(value, str) and value in {"password", "webauthn", "totp", "entra_oidc"}:
        return value
    return "other"


def provider_error_log(error, description) -> str:
    result = f"error={safe_error_code(error)}"
    match = re.search(r"\bAADSTS[0-9]{4,8}\b", str(description or ""))
    if match:
        result += f" provider_code={match.group(0)}"
    return result


def _current_request():
    if _request_provider is None:
        return None
    try:
        return _request_provider()
    except (LookupError, RuntimeError):
        return None


def _scope(create: bool = False) -> set[str] | None:
    current = _current_request()
    if current is not None:
        path = getattr(getattr(current, "httprequest", None), "path", "") or ""
        if path.rstrip("/") in _AUTH_PATHS:
            scope = getattr(current, "_erpforge_entra_log_secrets", None)
            if scope is None and create:
                scope = set()
                current._erpforge_entra_log_secrets = scope
            if scope is not None:
                return scope
    return _context.get()


def remember_secrets(*values) -> None:
    scope = _scope()
    if scope is None:
        return
    for value in values:
        if isinstance(value, str) and value:
            scope.add(value)
            scope.add(quote(value, safe=""))
            scope.add(quote_plus(value))


def remember_mapping(mapping) -> None:
    if not hasattr(mapping, "get"):
        return
    for name in _SENSITIVE_NAMES:
        value = mapping.get(name)
        if isinstance(value, (list, tuple)):
            remember_secrets(*value)
        else:
            remember_secrets(value)


def protected_oauth_log_scope(function):
    """Track OAuth values for the request so later error logs can redact them."""

    @functools.wraps(function)
    def wrapper(self, *args, **kwargs):
        token = _context.set(set())
        scope = None
        try:
            current = _current_request()
            if current is not None:
                scope = _scope(create=True)
            if scope is None:
                scope = _context.get()
            # Make remember_secrets use the request-owned set when there is one.
            if scope is not None:
                _context.set(scope)

            remember_mapping(kwargs)
            if current is not None:
                http = getattr(current, "httprequest", None)
                raw = getattr(http, "query_string", b"") or b""
                if isinstance(raw, bytes):
                    query = raw.decode("utf-8", errors="replace")
                else:
                    query = str(raw)
                remember_secrets(query)
                for name, value in parse_qsl(query, keep_blank_values=False):
                    if name.lower() in _SENSITIVE_NAMES:
                        remember_secrets(value)
                params = getattr(current, "params", None)
                remember_mapping(params)
                if hasattr(params, "getlist"):
                    for name in _SENSITIVE_NAMES:
                        remember_secrets(*params.getlist(name))
                session = getattr(current, "session", None)
                if hasattr(session, "get"):
                    flow = session.get("entra_oidc_flow")
                    if isinstance(flow, dict):
                        remember_mapping(flow)
            return function(self, *args, **kwargs)
        finally:
            _context.reset(token)

    return wrapper


_AUTH_QUERY = re.compile(r"(/auth_entra/[^\s?\"'#\x1b]*)\?[^\s\"'\x1b]*")
_QUERY = re.compile(r"\?[A-Za-z0-9_.%\[\]-]+=[^\s\"'\x1b]*")
_PARAM_NAMES = re.compile(
    r"(?:^|[?&])(?:code|state|nonce|access_token|refresh_token|id_token|"
    r"logout_token|session_state|code_verifier|error_description)=",
    re.IGNORECASE,
)


def redact_query_strings(text: str) -> str:
    text = _AUTH_QUERY.sub(r"\1", text)

    def replace(match):
        value = match.group(0)
        return "?[redacted]" if _PARAM_NAMES.search(value) else value

    return _QUERY.sub(replace, text)


def _redact(text: str, scope: set[str] | None = None) -> str:
    if scope:
        # Replace longer values first so overlapping values leave no fragments.
        alternatives = sorted(scope, key=len, reverse=True)
        pattern = "|".join(re.escape(value) for value in alternatives)
        text = re.sub(pattern, "[redacted]", text)
    return redact_query_strings(text)


class AccessLogFilter(logging.Filter):
    """Redact OAuth values from Odoo and Werkzeug server logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        scope = _scope()
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - leave malformed records to logging
            message = None
        if message is not None:
            redacted = _redact(message, scope)
            if redacted != message:
                record.msg = redacted
                record.args = ()

        for name in ("http_request_line", "colored_message", "http_headers"):
            value = getattr(record, name, None)
            if isinstance(value, str):
                setattr(record, name, _redact(value, scope))
            elif name == "http_headers" and value:
                try:
                    cleaned = []
                    for key, item in value:
                        if isinstance(item, bytes):
                            # Preserve arbitrary bytes in logged headers.
                            text = item.decode("utf-8", errors="surrogateescape")
                            item = _redact(text, scope).encode(
                                "utf-8", errors="surrogateescape"
                            )
                        elif isinstance(item, str):
                            item = _redact(item, scope)
                        cleaned.append((key, item))
                    setattr(record, name, cleaned)
                except (TypeError, ValueError, UnicodeError):
                    setattr(record, name, ())

        if scope and record.exc_info:
            formatter = logging.Formatter()
            original = formatter.formatException(record.exc_info)
            redacted = _redact(original, scope)
            if redacted != original:
                record.exc_info = (
                    RuntimeError,
                    RuntimeError(redacted),
                    None,
                )
                record.exc_text = redacted
        if scope and isinstance(record.stack_info, str):
            record.stack_info = _redact(record.stack_info, scope)
        return True


_FILTER = AccessLogFilter()


def install_access_log_filters(request_provider=None) -> None:
    global _request_provider
    if request_provider is not None:
        _request_provider = request_provider

    # Filter every logger, including Odoo's request, database and HTTP client
    # logs, while an OAuth callback or back-channel logout request is active.
    current = logging.Logger.handle
    if not getattr(current, "_erpforge_entra_redaction", False):

        @functools.wraps(current)
        def handle(self, record):
            if _scope() is not None or self.name in {
                "odoo.http.server",
                "odoo.http.server.headers",
                "werkzeug",
            }:
                _FILTER.filter(record)
            return current(self, record)

        handle._erpforge_entra_redaction = True
        logging.Logger.handle = handle
