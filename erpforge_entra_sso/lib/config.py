# SPDX-License-Identifier: Apache-2.0
"""Environment-first configuration loader for ErpForge Entra ID SSO."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass

ENV_TENANT_ID = "ERPFORGE_ENTRA_TENANT_ID"
ENV_CLIENT_ID = "ERPFORGE_ENTRA_CLIENT_ID"
ENV_CLIENT_SECRET = "ERPFORGE_ENTRA_CLIENT_SECRET"
ENV_SSO_ONLY = "ERPFORGE_ENTRA_SSO_ONLY"
ENV_BASE_URL = "ERPFORGE_ENTRA_BASE_URL"
ENV_BREAK_GLASS_DISABLE = "ERPFORGE_ENTRA_BREAK_GLASS_DISABLE"
ENV_PROMPT = "ERPFORGE_ENTRA_PROMPT"
ENV_ENVIRONMENT_LABEL = "ERPFORGE_ENVIRONMENT_LABEL"
ENV_ENVIRONMENT_BANNER = "ERPFORGE_ENVIRONMENT_BANNER"
ENV_BLOCK_OUTGOING_MAIL = "ERPFORGE_BLOCK_OUTGOING_MAIL"

TENANT_ID_PARAM = "erpforge_entra_sso.tenant_id"
CLIENT_ID_PARAM = "erpforge_entra_sso.client_id"
CLIENT_SECRET_PARAM = "erpforge_entra_sso.client_secret"
SSO_ONLY_PARAM = "erpforge_entra_sso.sso_only"
BREAK_GLASS_PARAM = "erpforge_entra_sso.break_glass_enabled"
PASSWORD_TOTP_LOGINS_PARAM = "erpforge_entra_sso.password_totp_logins"
PROMPT_PARAM = "erpforge_entra_sso.prompt"
SSO_ONLY_STRICT_PARAM = "erpforge_entra_sso.sso_only_strict"
STRICT_BEFORE_BREAK_GLASS_PARAM = "erpforge_entra_sso.strict_before_break_glass"

DEFAULT_PROMPT = "select_account"
ALLOWED_PROMPTS = frozenset({"select_account", "login", "consent", "none"})
WEB_BASE_URL_PARAM = "web.base.url"
ENVIRONMENT_LABEL_PARAM = "erpforge_entra_sso.environment_label"
ENVIRONMENT_BANNER_PARAM = "erpforge_entra_sso.environment_banner"
BLOCK_OUTGOING_MAIL_PARAM = "erpforge_entra_sso.block_outgoing_mail"
DATABASE_NEUTRALIZED_PARAM = "database.is_neutralized"

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off", ""})


def parse_bool(value: str | bool | None, *, default: bool = False) -> bool:
    """Parse a boolean flag from an environment variable or config parameter."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    normalized = str(value).strip().lower()
    if normalized in _TRUTHY:
        return True
    if normalized in _FALSY:
        return False
    return default


@dataclass(frozen=True)
class EntraConfig:
    """Resolved runtime configuration for Microsoft Entra ID OIDC."""

    tenant_id: str
    client_id: str
    client_secret: str
    sso_only: bool
    base_url: str
    break_glass_enabled: bool
    prompt: str = DEFAULT_PROMPT
    strict: bool = False

    @property
    def strict_sso(self) -> bool:
        """Strict mode: Microsoft only in the browser, API keys only for RPC."""
        return self.sso_only and self.strict

    def __repr__(self) -> str:
        """Return a debug representation with the client secret redacted."""
        secret = "'***'" if self.client_secret else "''"
        return (
            f"EntraConfig(tenant_id={self.tenant_id!r}, client_id={self.client_id!r}, "
            f"client_secret={secret}, sso_only={self.sso_only!r}, "
            f"base_url={self.base_url!r}, break_glass_enabled={self.break_glass_enabled!r}, "
            f"prompt={self.prompt!r})"
        )

    @property
    def is_configured(self) -> bool:
        """Return True when tenant, client ID, and client secret are all present."""
        return bool(self.tenant_id and self.client_id and self.client_secret)

    @property
    def redirect_uri(self) -> str:
        """Return the exact OIDC redirect URI registered in Entra ID."""
        return f"{self.base_url.rstrip('/')}/auth_entra/callback"

    @property
    def authorize_endpoint(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/authorize"

    @property
    def token_endpoint(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token"

    @property
    def jwks_uri(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys"

    @property
    def issuer(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"


def resolve_prompt(raw: str | None) -> str:
    """Return the OIDC prompt value to send to Microsoft.

    Defaults to ``select_account`` so Microsoft always shows the account picker
    instead of silently reusing whichever account the browser is signed into.
    ``none`` (or an explicit empty value) omits the prompt parameter.
    Unknown values fall back to the default.
    """
    if raw is None:
        return DEFAULT_PROMPT
    value = str(raw).strip().lower()
    if value == "":
        return ""
    if value in ALLOWED_PROMPTS:
        return "" if value == "none" else value
    return DEFAULT_PROMPT


def strict_credential_allowed(
    *,
    credential_type: str,
    interactive: bool,
    api_key_uid: int | None,
    user_uid: int,
    user_active: bool,
    user_share: bool,
) -> bool:
    """Decide local credential access in strict mode. Entra OIDC is handled separately."""
    return bool(
        credential_type == "password"
        and not interactive
        and api_key_uid
        and api_key_uid == user_uid
        and user_active
        and not user_share
    )


def load_entra_config(
    *,
    env: Mapping[str, str] | None = None,
    get_param: Callable[[str, str], str] | None = None,
    fallback_base_url: str = "",
) -> EntraConfig:
    """Load Entra SSO config, preferring environment variables over DB parameters.

    The client secret is read from ``ERPFORGE_ENTRA_CLIENT_SECRET`` first. When
    that environment variable is unset or blank, it falls back to the
    ``erpforge_entra_sso.client_secret`` system parameter, which lets hosts
    without custom environment variables (such as Odoo.sh) configure SSO.
    The secret is never included in repr or status output.
    """
    source_env = os.environ if env is None else env

    def _param(key: str, default: str = "") -> str:
        if get_param is None:
            return default
        val = get_param(key, default)
        return "" if val is None else str(val)

    tenant_id = (source_env.get(ENV_TENANT_ID) or _param(TENANT_ID_PARAM, "")).strip()
    client_id = (source_env.get(ENV_CLIENT_ID) or _param(CLIENT_ID_PARAM, "")).strip()
    client_secret = (source_env.get(ENV_CLIENT_SECRET) or "").strip()
    if not client_secret:
        client_secret = _param(CLIENT_SECRET_PARAM, "").strip()

    raw_sso_only = source_env.get(ENV_SSO_ONLY)
    if raw_sso_only is not None and raw_sso_only.strip() != "":
        sso_only = parse_bool(raw_sso_only, default=False)
    else:
        sso_only = parse_bool(_param(SSO_ONLY_PARAM, "false"), default=False)

    base_url = (
        source_env.get(ENV_BASE_URL)
        or _param(WEB_BASE_URL_PARAM, "")
        or fallback_base_url
    ).strip().rstrip("/")

    if parse_bool(source_env.get(ENV_BREAK_GLASS_DISABLE), default=False):
        break_glass_enabled = False
    else:
        break_glass_enabled = parse_bool(_param(BREAK_GLASS_PARAM, "false"), default=False)

    if ENV_PROMPT in source_env:
        prompt = resolve_prompt(source_env.get(ENV_PROMPT))
    else:
        param_prompt = _param(PROMPT_PARAM, "")
        prompt = resolve_prompt(param_prompt if param_prompt.strip() else None)

    return EntraConfig(
        tenant_id=tenant_id,
        client_id=client_id,
        client_secret=client_secret,
        sso_only=sso_only,
        base_url=base_url,
        break_glass_enabled=break_glass_enabled,
        prompt=prompt,
        strict=parse_bool(_param(SSO_ONLY_STRICT_PARAM, "false"), default=False),
    )


def parse_login_allowlist(raw: str | None) -> frozenset[str]:
    """Parse the comma-separated password+TOTP login allowlist.

    Entries are stripped and compared case-insensitively (Odoo logins are
    matched case-insensitively at sign-in). Empty or unset means no allowlist.
    """
    if not raw:
        return frozenset()
    return frozenset(part.strip().casefold() for part in str(raw).split(",") if part.strip())


def login_in_allowlist(login: str | None, allowlist: frozenset[str]) -> bool:
    """Return True when ``login`` is explicitly listed in ``allowlist``."""
    if not login or not allowlist:
        return False
    return str(login).strip().casefold() in allowlist


def is_outgoing_mail_blocked(
    *,
    env: Mapping[str, str] | None = None,
    get_param: Callable[[str, str], str] | None = None,
) -> bool:
    """Return True when outgoing SMTP mail must be blocked at the code level.

    Env var ERPFORGE_BLOCK_OUTGOING_MAIL takes precedence, then system
    parameter erpforge_entra_sso.block_outgoing_mail, then Odoo's
    database.is_neutralized flag (fail-closed for neutralized copies).
    """
    source_env = os.environ if env is None else env

    def _param(key: str, default: str = "") -> str:
        if get_param is None:
            return default
        val = get_param(key, default)
        return "" if val is None else str(val)

    raw_env = source_env.get(ENV_BLOCK_OUTGOING_MAIL)
    if raw_env is not None and raw_env.strip() != "":
        return parse_bool(raw_env, default=False)
    raw_param = _param(BLOCK_OUTGOING_MAIL_PARAM, "")
    if raw_param.strip() != "":
        return parse_bool(raw_param, default=False)
    return parse_bool(_param(DATABASE_NEUTRALIZED_PARAM, "false"), default=False)


def resolve_environment_banner(
    *,
    display_name: str = "",
    env: Mapping[str, str] | None = None,
    get_param: Callable[[str, str], str] | None = None,
) -> dict[str, str | bool]:
    """Resolve reusable, config-driven non-production ribbon and label settings.

    Returns {"active": False, "label": "", "banner_text": "", "is_neutralized": False}
    on live production databases where no environment label or neutralization is set.
    """
    source_env = os.environ if env is None else env

    def _param(key: str, default: str = "") -> str:
        if get_param is None:
            return default
        val = get_param(key, default)
        return "" if val is None else str(val)

    is_neutralized = parse_bool(_param(DATABASE_NEUTRALIZED_PARAM, "false"), default=False)
    raw_label = (
        source_env.get(ENV_ENVIRONMENT_LABEL)
        or _param(ENVIRONMENT_LABEL_PARAM, "")
    ).strip()
    if not raw_label and is_neutralized:
        raw_label = "Staging"
    if not raw_label:
        return {
            "active": False,
            "label": "",
            "banner_text": "",
            "is_neutralized": is_neutralized,
        }

    custom_banner = (
        source_env.get(ENV_ENVIRONMENT_BANNER)
        or _param(ENVIRONMENT_BANNER_PARAM, "")
    ).strip()
    if custom_banner:
        banner_text = custom_banner
    else:
        target = f" OF {display_name.strip().upper()}" if display_name and display_name.strip() else ""
        mail_note = (
            " — OUTGOING MAIL BLOCKED"
            if is_outgoing_mail_blocked(env=source_env, get_param=get_param)
            else ""
        )
        banner_text = f"{raw_label.upper()} — TEST COPY{target} — NOT LIVE{mail_note}"

    return {
        "active": True,
        "label": raw_label,
        "banner_text": banner_text,
        "is_neutralized": is_neutralized,
    }
