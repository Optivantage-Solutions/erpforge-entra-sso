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

TENANT_ID_PARAM = "erpforge_entra_sso.tenant_id"
CLIENT_ID_PARAM = "erpforge_entra_sso.client_id"
SSO_ONLY_PARAM = "erpforge_entra_sso.sso_only"
BREAK_GLASS_PARAM = "erpforge_entra_sso.break_glass_enabled"
WEB_BASE_URL_PARAM = "web.base.url"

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


def load_entra_config(
    *,
    env: Mapping[str, str] | None = None,
    get_param: Callable[[str, str], str] | None = None,
    fallback_base_url: str = "",
) -> EntraConfig:
    """Load Entra SSO config, preferring environment variables over DB parameters.

    client_secret is intentionally read from environment variables only so
    secrets are never persisted in plaintext inside ir.config_parameter.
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

    return EntraConfig(
        tenant_id=tenant_id,
        client_id=client_id,
        client_secret=client_secret,
        sso_only=sso_only,
        base_url=base_url,
        break_glass_enabled=break_glass_enabled,
    )
