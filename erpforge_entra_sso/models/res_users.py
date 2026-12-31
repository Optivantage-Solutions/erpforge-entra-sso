# SPDX-License-Identifier: Apache-2.0
"""Odoo res.users integration for Microsoft Entra ID OIDC SSO-only login."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta
from typing import Any

from odoo import _, api, fields, models
from odoo.exceptions import AccessDenied
from odoo.http import request

from ..lib.config import (
    BREAK_GLASS_PARAM,
    PASSWORD_TOTP_LOGINS_PARAM,
    SSO_ONLY_STRICT_PARAM,
    STRICT_BEFORE_BREAK_GLASS_PARAM,
    EntraConfig,
    load_entra_config,
    login_in_allowlist,
    parse_login_allowlist,
    strict_credential_allowed,
)
from ..lib.log_safety import safe_login_type, short_hash
from ..lib.oidc import (
    EntraOIDCError,
    EntraUserCandidate,
    is_local_password_allowed,
    match_entra_user,
)
from .ir_http import LOGIN_MARKER

_logger = logging.getLogger(__name__)
_ONE_TIME_TOKEN_TTL_SECONDS = 60


class ResUsers(models.Model):
    _inherit = "res.users"

    entra_oid = fields.Char(
        string="Microsoft Entra Object ID",
        index=True,
        copy=False,
        groups="base.group_system",
        help="Immutable Microsoft Entra ID object identifier (oid) pinned on first SSO login.",
    )
    entra_sub = fields.Char(
        string="Microsoft Entra Subject",
        index=True,
        copy=False,
        groups="base.group_system",
        help="Application-scoped Microsoft Entra ID subject (sub) for back-channel logout.",
    )
    entra_sso_exempt = fields.Boolean(
        string="Entra SSO Break-Glass Exempt",
        default=False,
        copy=False,
        groups="base.group_system",
        help=(
            "Allow this user to authenticate with a local password ONLY when "
            "CLI/SSM break-glass mode is explicitly enabled."
        ),
    )
    entra_session_nonce = fields.Char(
        copy=False,
        groups="base.group_system",
    )
    entra_login_token_hash = fields.Char(
        copy=False,
        groups="base.group_system",
    )
    entra_login_token_exp = fields.Datetime(
        copy=False,
        groups="base.group_system",
    )

    _entra_oid_uniq = models.Constraint(
        "UNIQUE (entra_oid)",
        "Microsoft Entra Object ID must be unique per user.",
    )

    def _after_session_login(self):
        result = super()._after_session_login()
        if request:
            request.session[LOGIN_MARKER] = secrets.token_urlsafe(16)
        return result

    def _get_session_token_fields(self):
        return super()._get_session_token_fields() | {"entra_session_nonce"}

    @api.model
    def _entra_get_config(self, fallback_base_url: str = "") -> EntraConfig:
        icp = self.env["ir.config_parameter"].sudo()
        return load_entra_config(
            get_param=icp.get_str,
            fallback_base_url=fallback_base_url,
        )

    def _entra_issue_login_token(self) -> str:
        """Issue a short-lived, one-time internal token for Odoo authenticate()."""
        self.ensure_one()
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        expires_at = fields.Datetime.now() + timedelta(seconds=_ONE_TIME_TOKEN_TTL_SECONDS)
        self.sudo().write(
            {
                "entra_login_token_hash": token_hash,
                "entra_login_token_exp": expires_at,
            }
        )
        return raw_token

    @api.model
    def _entra_match_and_pin_user(self, claims: dict[str, Any]):
        """Match verified Entra ID claims to an active internal Odoo user.

        Never creates users. Pins entra_oid on first successful login.
        """
        oid = (claims.get("oid") or "").strip()
        sub = (claims.get("sub") or "").strip()
        emails = [
            v.strip()
            for v in (claims.get("preferred_username"), claims.get("email"))
            if isinstance(v, str) and v.strip()
        ]

        domain: list[Any] = []
        clauses: list[tuple[str, str, Any]] = []
        if oid:
            clauses.append(("entra_oid", "=", oid))
        for ident in emails:
            clauses.append(("login", "=ilike", ident))
            clauses.append(("email", "=ilike", ident))

        if not clauses:
            raise EntraOIDCError("No usable identity claims in token.", code="user_not_found")

        if len(clauses) == 1:
            domain = clauses
        else:
            domain = ["|"] * (len(clauses) - 1) + clauses

        records = self.sudo().with_context(active_test=False).search(domain)
        candidates = [
            EntraUserCandidate(
                uid=rec.id,
                login=rec.login or "",
                email=rec.email or None,
                active=bool(rec.active),
                share=bool(rec.share),
                entra_oid=rec.entra_oid or None,
            )
            for rec in records
        ]

        result = match_entra_user(claims, candidates, allow_portal_users=False)
        user = self.sudo().browse(result.uid)

        updates: dict[str, Any] = {}
        if result.should_pin_oid:
            updates["entra_oid"] = result.entra_oid
            _logger.info(
                "Entra SSO: pinned identity=%s to Odoo user uid=%s on first login.",
                short_hash(result.entra_oid),
                user.id,
            )
        if sub and user.entra_sub != sub:
            updates["entra_sub"] = sub
        if not user.entra_session_nonce:
            updates["entra_session_nonce"] = secrets.token_urlsafe(24)
        if updates:
            user.write(updates)

        return user

    @api.model
    def _entra_invalidate_sessions_for_claims(self, claims: dict[str, Any]) -> int:
        """Invalidate all active Odoo sessions for the user referenced in a logout token."""
        oid = (claims.get("oid") or "").strip()
        sub = (claims.get("sub") or "").strip()
        clauses: list[tuple[str, str, str]] = []
        if oid:
            clauses.append(("entra_oid", "=", oid))
        if sub:
            clauses.append(("entra_sub", "=", sub))
        if not clauses:
            return 0

        domain: list[Any] = clauses if len(clauses) == 1 else ["|"] + clauses
        users = self.sudo().with_context(active_test=False).search(domain)
        for user in users:
            user.write({"entra_session_nonce": secrets.token_urlsafe(32)})
            _logger.info(
                "Entra SSO back-channel logout: invalidated sessions for uid=%s.",
                user.id,
            )
        return len(users)

    def _login(self, credential: dict, user_agent_env: dict):
        # auth_passkey can verify webauthn without calling further _check_credentials
        # overrides, depending on module loading order. Block it at login entry as well.
        if (
            isinstance(credential, dict)
            and credential.get("type", "password") != "entra_oidc"
            and credential.get("type") != "password"
            and self.sudo()._entra_get_config().strict_sso
        ):
            _logger.warning(
                "Entra strict SSO blocked local login type=%s.",
                safe_login_type(credential.get("type")),
            )
            raise AccessDenied(
                _("Local password login is disabled. Please sign in with Microsoft.")
            )
        return super()._login(credential, user_agent_env)

    def _check_credentials(self, credential, env):
        cred_type = (
            credential.get("type", "password") if isinstance(credential, dict) else "password"
        )

        if cred_type == "entra_oidc":
            raw_token = credential.get("token")
            user = self.env.user.sudo()
            expected_hash = user.entra_login_token_hash
            expires_at = user.entra_login_token_exp
            # Always clear immediately so tokens are strictly one-time use.
            user.write({"entra_login_token_hash": False, "entra_login_token_exp": False})
            if (
                not raw_token
                or not isinstance(raw_token, str)
                or not expected_hash
                or not expires_at
                or not user.active
                or expires_at < fields.Datetime.now()
            ):
                raise AccessDenied()
            provided_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
            if not hmac.compare_digest(provided_hash, expected_hash):
                raise AccessDenied()
            return {
                "uid": self.env.uid,
                "auth_method": "entra_oidc",
                "mfa": "skip",
            }

        strict_config = self._entra_get_config()
        if strict_config.strict_sso:
            # Strict mode ignores the password allowlist and the web break-glass flag.
            # Recovery is done on the server by disabling strict mode.
            interactive = env.get("interactive", True) if isinstance(env, dict) else True
            api_key_uid = None
            if cred_type == "password" and not interactive:
                secret = credential.get("password") if isinstance(credential, dict) else None
                if isinstance(secret, str) and secret:
                    api_key_uid = self.env["res.users.apikeys"].sudo()._check_credentials(
                        scope="rpc", key=secret
                    )
            user = self.env.user.sudo()
            if strict_credential_allowed(
                credential_type=cred_type,
                interactive=interactive,
                api_key_uid=api_key_uid,
                user_uid=self.env.uid,
                user_active=bool(user.active),
                user_share=bool(user.share),
            ):
                return super()._check_credentials(credential, env)
            _logger.warning(
                "Entra strict SSO blocked local authentication for uid=%s type=%s.",
                self.env.uid,
                safe_login_type(cred_type),
            )
            raise AccessDenied(
                _("Local password login is disabled. Please sign in with Microsoft.")
            )

        if cred_type == "password":
            config = strict_config
            if config.sso_only:
                allowlist_result = self._entra_check_allowlisted_password_login(credential, env)
                if allowlist_result is not None:
                    return allowlist_result
                allowed = is_local_password_allowed(
                    sso_only=True,
                    break_glass_enabled=config.break_glass_enabled,
                    uid=self.env.uid,
                    entra_sso_exempt=bool(self.env.user.sudo().entra_sso_exempt),
                )
                if not allowed:
                    _logger.warning(
                        "Entra SSO-only mode blocked local password auth for uid=%s login=%s.",
                        self.env.uid,
                        self.env.user.sudo().login,
                    )
                    raise AccessDenied(
                        _("Local password login is disabled. Please sign in with Microsoft.")
                    )
                _logger.warning(
                    "Entra SSO BREAK-GLASS local password auth attempted for uid=%s login=%s.",
                    self.env.uid,
                    self.env.user.sudo().login,
                )

        return super()._check_credentials(credential, env)

    @api.model
    def _entra_password_totp_allowlist(self) -> frozenset[str]:
        """Return the logins allowed to use a local password with TOTP."""
        raw = self.env["ir.config_parameter"].sudo().get_str(PASSWORD_TOTP_LOGINS_PARAM, "")
        return parse_login_allowlist(raw)

    def _entra_check_allowlisted_password_login(self, credential, env):
        """Handle password-type credentials for allowlisted service accounts.

        Returns ``None`` when the allowlist does not apply, so the existing
        SSO-only / break-glass rules run unchanged. Otherwise returns the
        ``super()._check_credentials`` result or raises ``AccessDenied``.

        Rules (only while SSO-only is on and break-glass is off):
        * interactive web login: allowed only if the login is on
          ``erpforge_entra_sso.password_totp_logins`` AND the user has TOTP
          enabled; Odoo then runs the normal TOTP step.
        * non-interactive RPC (/jsonrpc, /xmlrpc): the password is never
          accepted; only a valid API key of this user is, and only if the
          login is allowlisted.
        """
        config = self._entra_get_config()
        if not config.sso_only or config.break_glass_enabled:
            return None
        user = self.env.user.sudo()
        login = user.login or ""
        if not login_in_allowlist(login, self._entra_password_totp_allowlist()):
            return None

        interactive = env.get("interactive", True) if isinstance(env, dict) else True
        ip = "n/a"
        if request:
            ip = request.httprequest.environ.get("REMOTE_ADDR", "n/a")

        if not interactive:
            secret = credential.get("password") if isinstance(credential, dict) else None
            uid = None
            if isinstance(secret, str) and secret:
                uid = self.env["res.users.apikeys"].sudo()._check_credentials(
                    scope="rpc", key=secret
                )
            if uid and uid == self.env.uid:
                _logger.info(
                    "Entra SSO allowlist: API key accepted for uid=%s login=%s from %s.",
                    self.env.uid,
                    login,
                    ip,
                )
                return super()._check_credentials(credential, env)
            _logger.warning(
                "Entra SSO allowlist: RPC password auth refused (API key required) "
                "for uid=%s login=%s from %s.",
                self.env.uid,
                login,
                ip,
            )
            raise AccessDenied(
                _("Local password login is disabled. Please sign in with Microsoft.")
            )

        if not bool(getattr(user, "totp_enabled", False)):
            _logger.warning(
                "Entra SSO allowlist: password login refused (TOTP not enabled) "
                "for uid=%s login=%s from %s.",
                self.env.uid,
                login,
                ip,
            )
            raise AccessDenied(
                _("Local password login is disabled. Please sign in with Microsoft.")
            )

        try:
            result = super()._check_credentials(credential, env)
        except AccessDenied:
            _logger.warning(
                "Entra SSO allowlist: password login FAILED for uid=%s login=%s from %s.",
                self.env.uid,
                login,
                ip,
            )
            raise
        _logger.info(
            "Entra SSO allowlist: password login accepted, TOTP required next, "
            "for uid=%s login=%s from %s.",
            self.env.uid,
            login,
            ip,
        )
        return result

    @api.model
    def _entra_enable_break_glass(self, reason: str = "CLI break-glass enabled") -> dict[str, Any]:
        """Enable temporary break-glass admin password login (CLI/SSM only).

        Remembers whether strict mode was on, so disable can restore it.
        """
        params = self.env["ir.config_parameter"].sudo()
        truthy = ("1", "true", "yes", "on")
        already_enabled = (params.get_str(BREAK_GLASS_PARAM, "false") or "").strip().lower() in truthy
        if already_enabled:
            status = self._entra_break_glass_status()
            status["no_change"] = True
            status["message"] = (
                "Break-glass is already enabled. No changes were made; "
                "the previously recorded strict mode state was kept."
            )
            return status
        strict_before = (
            params.get_str(SSO_ONLY_STRICT_PARAM, "false") or ""
        ).strip().lower() in truthy
        params.set_str(STRICT_BEFORE_BREAK_GLASS_PARAM, "true" if strict_before else "false")
        params.set_str(SSO_ONLY_STRICT_PARAM, "false")
        params.set_str(BREAK_GLASS_PARAM, "true")
        _logger.warning("Entra SSO BREAK-GLASS ENABLED via CLI: %s", reason)
        return self._entra_break_glass_status()

    @api.model
    def _entra_disable_break_glass(self) -> dict[str, Any]:
        """Disable break-glass and restore strict mode if it was on before enable."""
        params = self.env["ir.config_parameter"].sudo()
        params.set_str(BREAK_GLASS_PARAM, "false")
        prior = (params.get_str(STRICT_BEFORE_BREAK_GLASS_PARAM, "") or "").strip().lower()
        strict_now = (
            params.get_str(SSO_ONLY_STRICT_PARAM, "false") or ""
        ).strip().lower() in ("1", "true", "yes", "on")
        if strict_now:
            params.set_str(STRICT_BEFORE_BREAK_GLASS_PARAM, "")
            note = (
                "Break-glass disabled. Strict mode is already on "
                "and was left on."
            )
        elif prior == "":
            note = (
                "Strict mode was not recorded before break-glass was enabled. "
                "Check erpforge_entra_sso.sso_only_strict and set it back to true if needed."
            )
        elif prior in ("1", "true", "yes", "on"):
            params.set_str(SSO_ONLY_STRICT_PARAM, "true")
            params.set_str(STRICT_BEFORE_BREAK_GLASS_PARAM, "")
            note = "Strict mode restored."
        else:
            params.set_str(STRICT_BEFORE_BREAK_GLASS_PARAM, "")
            note = "Strict mode was off before break-glass and stays off."
        _logger.warning("Entra SSO BREAK-GLASS DISABLED via CLI. %s", note)
        status = self._entra_break_glass_status()
        status["strict_restore"] = note
        return status

    @api.model
    def _entra_break_glass_status(self) -> dict[str, Any]:
        config = self._entra_get_config()
        return {
            "is_configured": config.is_configured,
            "sso_only": config.sso_only,
            "sso_only_strict": config.strict,
            "strict_sso_effective": config.strict_sso,
            "break_glass_enabled": config.break_glass_enabled,
            "redirect_uri": config.redirect_uri,
        }
