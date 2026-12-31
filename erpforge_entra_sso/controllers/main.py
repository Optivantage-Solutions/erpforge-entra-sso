# SPDX-License-Identifier: Apache-2.0
"""HTTP controllers for Microsoft Entra ID OIDC SSO-only authentication."""

from __future__ import annotations

import hmac
import logging
import re
import secrets
import time
from urllib.parse import urlencode

import odoo
from odoo import SUPERUSER_ID, _

try:
    # auth_signup owns /web/signup and /web/reset_password; extend it when installed.
    from odoo.addons.auth_signup.controllers.main import AuthSignupHome as Home
except ImportError:  # pragma: no cover - auth_signup is optional
    from odoo.addons.web.controllers.home import Home
from odoo.addons.web.controllers.session import Session
from odoo.addons.web.controllers.utils import _get_login_redirect_url, ensure_db
from odoo.exceptions import AccessDenied
from odoo.http import Controller, request, request_var, route
from odoo.http.router import db_filter
from odoo.http.session import authenticate
from werkzeug.wrappers import Response

from ..lib.branding import (
    classify_callback_error,
    classify_match_error,
)
from ..lib.config import login_in_allowlist
from ..lib.log_safety import (
    install_access_log_filters,
    protected_oauth_log_scope,
    provider_error_log,
    redact_query_strings,
    remember_mapping,
    remember_secrets,
    safe_error_code,
    short_hash,
)
from ..lib.oidc import (
    EntraOIDCError,
    JWKSCache,
    build_authorization_url,
    build_pkce_pair,
    exchange_authorization_code,
    sanitize_redirect_path,
    supplement_identity_claims,
    verify_id_token,
    verify_logout_token,
)

_logger = logging.getLogger(__name__)
install_access_log_filters(lambda: request_var.get(None))
_JWKS_CACHE = JWKSCache()
_SESSION_FLOW_KEY = "entra_oidc_flow"
_FLOW_MAX_AGE_SECONDS = 600

_ERROR_MESSAGES: dict[str, str] = {
    "not_configured": "Microsoft sign-in is not configured yet. Contact your administrator.",
    "state_mismatch": "Your sign-in session expired or was invalid. Please try again.",
    "entra_denied": "Microsoft sign-in was cancelled or denied.",
    "token_failed": "Could not verify your Microsoft sign-in. Please try again.",
    "unauthorized": "Your Microsoft account is not authorized to access this workspace.",
    "inactive": "Your user account is inactive. Contact your administrator.",
    "password_disabled": "Local password login and reset are disabled. Sign in with Microsoft.",
}


def _login_error_redirect(error_code: str) -> Response:
    query = urlencode({"entra_error": error_code})
    resp = request.redirect(f"/web/login?{query}", 303)
    resp.autocorrect_location_header = False
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _branding_company():
    """Company whose branding is shown: the website's company for this host when
    the website module is installed, otherwise the main company."""
    env = request.env
    company = None
    website = getattr(request, "website", None)
    if website is not None:
        try:
            company = website.sudo().company_id
        except AttributeError:  # pragma: no cover - defensive
            company = None
    if not company:
        company = env.ref("base.main_company", raise_if_not_found=False)
    if not company:
        company = env["res.company"].sudo().search([], order="id", limit=1)
    return company.sudo()


def _branded_page_active(config) -> bool:
    """Branded page replaces the login card while SSO-only hides the local form."""
    if not config.sso_only:
        return False
    return not (config.break_glass_enabled and not config.strict_sso)


def _render_branded(template: str, status: int = 200, **extra):
    company = _branding_company()
    values = {"branding": company._entra_login_branding()}
    values.update(extra)
    resp = request.render(template, values)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _signin_error_page(kind: str, detail: str = ""):
    """Friendly error page. The failure kind and details are only logged."""
    _logger.warning(
        "Entra SSO sign-in failed: kind=%s detail=%s", kind, redact_query_strings(detail)[:200]
    )
    return _render_branded("erpforge_entra_sso.branded_signin_error")


class EntraSSOHome(Home):
    """Extend Odoo login, signup, and password reset routes for SSO-only enforcement."""

    @route("/web/login", type="http", auth="none", readonly=False)
    def web_login(self, redirect=None, **kw):
        ensure_db()
        users_model = request.env["res.users"].sudo()
        config = users_model._entra_get_config(
            fallback_base_url=request.httprequest.url_root,
        )

        posted_login = (request.params.get("login") or "").strip()
        allowlist = users_model._entra_password_totp_allowlist()
        posted_allowlisted = login_in_allowlist(posted_login, allowlist)

        if request.httprequest.method == "POST" and config.strict_sso:
            _logger.warning(
                "Entra strict SSO rejected POST /web/login from %s.",
                request.httprequest.environ.get("REMOTE_ADDR", "unknown"),
            )
            return _login_error_redirect("password_disabled")

        if (
            request.httprequest.method == "POST"
            and config.sso_only
            and not config.break_glass_enabled
            and not posted_allowlisted
        ):
            _logger.warning(
                "Entra SSO-only mode rejected POST /web/login from %s.",
                request.httprequest.environ.get("REMOTE_ADDR", "unknown"),
            )
            return _login_error_redirect("password_disabled")

        if (
            request.httprequest.method == "GET"
            and _branded_page_active(config)
            and not request.session.uid
        ):
            safe_redirect = sanitize_redirect_path(redirect, default="")
            login_url = "/auth_entra/login"
            if safe_redirect:
                login_url = f"{login_url}?{urlencode({'redirect': safe_redirect})}"
            return _render_branded("erpforge_entra_sso.branded_login", entra_login_url=login_url)

        response = super().web_login(redirect=redirect, **kw)
        if hasattr(response, "qcontext") and isinstance(response.qcontext, dict):
            safe_redirect = sanitize_redirect_path(redirect, default="")
            login_url = "/auth_entra/login"
            if safe_redirect:
                login_url = f"{login_url}?{urlencode({'redirect': safe_redirect})}"
            response.qcontext["entra_sso_enabled"] = config.is_configured
            response.qcontext["entra_sso_only"] = config.sso_only
            response.qcontext["entra_break_glass"] = (
                config.break_glass_enabled and not config.strict_sso
            )
            service_requested = request.params.get("service") == "1"
            response.qcontext["entra_service_link"] = bool(
                config.sso_only
                and not config.strict_sso
                and not config.break_glass_enabled
                and allowlist
            )
            response.qcontext["entra_service_form"] = bool(
                config.sso_only
                and not config.strict_sso
                and not config.break_glass_enabled
                and allowlist
                and (service_requested or posted_allowlisted)
            )
            response.qcontext["entra_login_url"] = login_url
            entra_error = request.params.get("entra_error")
            if entra_error and not response.qcontext.get("error"):
                response.qcontext["error"] = _(
                    _ERROR_MESSAGES.get(entra_error, _ERROR_MESSAGES["token_failed"])
                )
        if hasattr(response, "headers"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @route("/web/reset_password", type="http", auth="public", website=True, sitemap=False)
    def web_auth_reset_password(self, *args, **kw):
        ensure_db()
        config = request.env["res.users"].sudo()._entra_get_config()
        if config.sso_only:
            _logger.warning("Entra SSO-only mode blocked /web/reset_password request.")
            return _login_error_redirect("password_disabled")
        parent = getattr(super(), "web_auth_reset_password", None)
        if callable(parent):
            return parent(*args, **kw)
        return request.redirect("/web/login", 303)

    @route("/web/signup", type="http", auth="public", website=True, sitemap=False)
    def web_auth_signup(self, *args, **kw):
        ensure_db()
        config = request.env["res.users"].sudo()._entra_get_config()
        if config.sso_only:
            _logger.warning("Entra SSO-only mode blocked /web/signup request.")
            return _login_error_redirect("password_disabled")
        parent = getattr(super(), "web_auth_signup", None)
        if callable(parent):
            return parent(*args, **kw)
        return request.redirect("/web/login", 303)


class EntraSSOSession(Session):
    """Refuse browser session creation by password in strict SSO mode."""

    @route("/web/session/authenticate", type="jsonrpc", auth="none", readonly=False)
    def authenticate(self, db, login, password, base_location=None):
        if db and db_filter([db]):
            registry = odoo.modules.registry.Registry(db)
            with registry.cursor() as cr:
                env = odoo.api.Environment(cr, SUPERUSER_ID, {})
                config = env["res.users"]._entra_get_config()
            if config.strict_sso:
                _logger.warning(
                    "Entra strict SSO rejected POST /web/session/authenticate from %s.",
                    request.httprequest.environ.get("REMOTE_ADDR", "unknown"),
                )
                raise AccessDenied(
                    _("Local password login is disabled. Please sign in with Microsoft.")
                )
        return super().authenticate(db, login, password, base_location=base_location)


class EntraSSOController(Controller):
    """Microsoft Entra ID OIDC Authorization Code + PKCE and Back-Channel Logout routes."""

    @route("/auth_entra/login", type="http", auth="none", methods=["GET"], sitemap=False)
    def entra_login(self, redirect=None, **kw):
        ensure_db()
        config = request.env["res.users"].sudo()._entra_get_config(
            fallback_base_url=request.httprequest.url_root,
        )
        if not config.is_configured:
            _logger.error("Entra SSO login requested but Entra OIDC is not configured.")
            if _branded_page_active(config):
                return _signin_error_page("generic", "not configured")
            return _login_error_redirect("not_configured")

        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        pkce = build_pkce_pair()
        safe_redirect = sanitize_redirect_path(redirect, default="/odoo")

        request.session[_SESSION_FLOW_KEY] = {
            "state": state,
            "nonce": nonce,
            "code_verifier": pkce.code_verifier,
            "redirect": safe_redirect,
            "created_at": time.time(),
        }

        auth_url = build_authorization_url(
            config,
            state=state,
            nonce=nonce,
            code_challenge=pkce.code_challenge,
            prompt=config.prompt,
        )
        # local=False keeps the external Microsoft URL (Odoo strips scheme/host by default).
        resp = request.redirect(auth_url, 302, local=False)
        resp.autocorrect_location_header = False
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @route(
        "/auth_entra/callback",
        type="http",
        auth="none",
        methods=["GET"],
        sitemap=False,
        readonly=False,
    )
    @protected_oauth_log_scope
    def entra_callback(self, code=None, state=None, error=None, error_description=None, **kw):
        ensure_db()
        # Always pop flow state immediately so it is strictly one-time use.
        flow = request.session.pop(_SESSION_FLOW_KEY, None)

        if error:
            safe_error = provider_error_log(error, error_description)
            _logger.warning("Entra SSO callback returned an error: %s", safe_error)
            if _branded_page_active(
                request.env["res.users"].sudo()._entra_get_config()
            ):
                return _signin_error_page(
                    classify_callback_error(error, error_description),
                    f"identity provider error: {safe_error}",
                )
            return _login_error_redirect("entra_denied")

        if not isinstance(flow, dict) or not state or not code:
            _logger.warning("Entra SSO callback missing session flow, state, or code.")
            if _branded_page_active(request.env["res.users"].sudo()._entra_get_config()):
                return _signin_error_page("generic", "missing session flow, state, or code")
            return _login_error_redirect("state_mismatch")

        expected_state = flow.get("state")
        expected_nonce = flow.get("nonce")
        code_verifier = flow.get("code_verifier")
        created_at = flow.get("created_at", 0)
        safe_redirect = sanitize_redirect_path(flow.get("redirect"), default="/odoo")

        if (
            not isinstance(expected_state, str)
            or not isinstance(expected_nonce, str)
            or not isinstance(code_verifier, str)
            or not hmac.compare_digest(state, expected_state)
            or (time.time() - float(created_at)) > _FLOW_MAX_AGE_SECONDS
        ):
            _logger.warning("Entra SSO callback failed state or TTL validation.")
            if _branded_page_active(request.env["res.users"].sudo()._entra_get_config()):
                return _signin_error_page("generic", "state or TTL validation failed")
            return _login_error_redirect("state_mismatch")

        users_model = request.env["res.users"].with_user(SUPERUSER_ID)
        config = users_model._entra_get_config(
            fallback_base_url=request.httprequest.url_root,
        )
        if not config.is_configured:
            _logger.error("Entra SSO callback received but Entra OIDC is not configured.")
            if _branded_page_active(config):
                return _signin_error_page("generic", "not configured")
            return _login_error_redirect("not_configured")

        try:
            token_data = exchange_authorization_code(
                config,
                code=code,
                code_verifier=code_verifier,
            )
            remember_mapping(token_data)
            claims = verify_id_token(
                token_data["id_token"],
                tenant_id=config.tenant_id,
                client_id=config.client_id,
                expected_nonce=expected_nonce,
                jwks_uri=config.jwks_uri,
                jwks_cache=_JWKS_CACHE,
                require_oid=False,
            )
            remember_mapping(claims)
            if not (isinstance(claims.get("oid"), str) and claims.get("oid", "").strip()):
                claims = supplement_identity_claims(
                    claims,
                    access_token=token_data.get("access_token"),
                    tenant_id=config.tenant_id,
                    jwks_uri=config.jwks_uri,
                    jwks_cache=_JWKS_CACHE,
                )
                source = (
                    "subject"
                    if str(claims.get("oid", "")).startswith("sub:")
                    else "access_token"
                )
                _logger.warning(
                    "Entra SSO ID token had no oid claim; used %s identifier instead.",
                    source,
                )
        except EntraOIDCError as exc:
            error_code = safe_error_code(exc.code)
            _logger.warning("Entra SSO token verification failed (%s).", error_code)
            if _branded_page_active(config):
                return _signin_error_page("generic", f"token verification failed ({error_code})")
            return _login_error_redirect("token_failed")

        try:
            user = users_model._entra_match_and_pin_user(claims)
            one_time_token = user._entra_issue_login_token()
            remember_secrets(one_time_token)
            request.env.cr.commit()
        except EntraOIDCError as exc:
            error_code = safe_error_code(exc.code)
            _logger.warning(
                "Entra SSO user match rejected (%s) for identity=%s.",
                error_code,
                short_hash(claims.get("oid")),
            )
            if _branded_page_active(config):
                return _signin_error_page(
                    classify_match_error(exc.code), f"user match ({error_code})"
                )
            if exc.code == "user_inactive":
                return _login_error_redirect("inactive")
            return _login_error_redirect("unauthorized")

        try:
            credential = {
                "type": "entra_oidc",
                "login": user.login,
                "token": one_time_token,
            }
            auth_info = authenticate(request.session, request.env, credential)
        except AccessDenied:
            _logger.warning("Entra SSO authenticate() denied for uid=%s.", user.id)
            if _branded_page_active(config):
                return _signin_error_page("generic", "authenticate denied")
            return _login_error_redirect("unauthorized")

        _logger.info(
            "Entra SSO login succeeded for uid=%s identity=%s.",
            auth_info["uid"],
            short_hash(claims.get("oid")),
        )
        target = _get_login_redirect_url(auth_info["uid"], safe_redirect)
        resp = request.redirect(target, 303)
        resp.autocorrect_location_header = False
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @route(
        "/auth_entra/backchannel_logout",
        type="http",
        auth="none",
        methods=["POST"],
        csrf=False,
        sitemap=False,
        readonly=False,
    )
    @protected_oauth_log_scope
    def entra_backchannel_logout(self, **kw):
        ensure_db()
        logout_token = request.params.get("logout_token")
        if not logout_token:
            return Response(
                "Missing logout_token", status=400, headers={"Cache-Control": "no-store"}
            )

        users_model = request.env["res.users"].with_user(SUPERUSER_ID)
        config = users_model._entra_get_config(
            fallback_base_url=request.httprequest.url_root,
        )
        if not config.is_configured:
            return Response(
                "Entra SSO not configured", status=400, headers={"Cache-Control": "no-store"}
            )

        try:
            claims = verify_logout_token(
                logout_token,
                tenant_id=config.tenant_id,
                client_id=config.client_id,
                jwks_uri=config.jwks_uri,
                jwks_cache=_JWKS_CACHE,
            )
        except EntraOIDCError as exc:
            _logger.warning(
                "Entra SSO back-channel logout rejected (%s).", safe_error_code(exc.code)
            )
            return Response(
                "Invalid logout_token", status=400, headers={"Cache-Control": "no-store"}
            )

        remember_mapping(claims)
        users_model._entra_invalidate_sessions_for_claims(claims)
        request.env.cr.commit()
        return Response("", status=200, headers={"Cache-Control": "no-store"})


class EntraBrandingAssets(Controller):
    """Public logo for the branded sign-in page."""

    @route(
        "/erpforge_entra_sso/brand/logo",
        type="http",
        auth="none",
        methods=["GET"],
        sitemap=False,
    )
    def brand_logo(self, company=None, **kw):
        ensure_db()
        not_found = Response(
            "Not Found", status=404, headers={"Cache-Control": "no-store"}
        )
        value = str(company) if company is not None else ""
        if not re.fullmatch(r"[1-9][0-9]{0,9}", value):
            return not_found
        company_id = int(value)
        if company_id > 2147483647:
            return not_found
        target = _branding_company()
        if not target or target.id != company_id:
            return not_found
        logo = target._entra_login_logo_bytes()
        if logo is None:
            from odoo.tools.misc import file_path

            path = file_path("erpforge_entra_sso/static/src/img/placeholder-logo.svg")
            raw = Path_read(path)
            mimetype = "image/svg+xml"
        else:
            raw, mimetype = logo
        return Response(
            raw,
            status=200,
            headers={
                "Content-Type": mimetype,
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            },
        )


def Path_read(path):
    with open(path, "rb") as handle:
        return handle.read()
