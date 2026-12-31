# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: B018
{
    # Store title kept short: the Odoo Apps Store asks for names of 25 characters or fewer.
    "name": "Entra ID SSO-Only Login",
    "version": "20.0.1.6.1",
    "category": "Authentication",
    "summary": "Microsoft Entra ID OIDC SSO-only login with PKCE and CLI break-glass recovery",
    "description": """
Microsoft Entra ID SSO-Only Login (ErpForge)
===========================================

Open-source (Apache-2.0) Microsoft Entra ID OpenID Connect (OIDC) SSO addon for
Odoo 20.0 Community and Enterprise.

Key features:
- Authorization Code Flow with PKCE (S256), state, and nonce validation
- Direct RS256 JWKS verification using cryptography (zero extra pip dependencies)
- Strict Entra tenant (tid), issuer (iss), audience (aud), and expiry validation
- Zero auto-signup: matches pre-provisioned active internal users and pins Entra OID
- SSO-only mode that disables local passwords, password resets, and local signup
- Safe CLI break-glass administrator recovery disabled by default with audit logging
- Optional OIDC Back-Channel Logout session invalidation
- Environment-variable-first configuration compatible with cloud secrets managers
""",
    "author": "Optivantage Solutions",
    "website": "https://github.com/Optivantage-Solutions/erpforge-entra-sso",
    "support": "security@optivantagesolutions.com",
    # Apache-2.0 (see LICENSE); Odoo module metadata only accepts its own license keys.
    "license": "Other OSI approved licence",
    "price": 0.0,
    "currency": "USD",
    "images": ["static/description/banner.png"],
    "depends": ["base", "web", "auth_signup"],
    "data": [
        "views/login_templates.xml",
        "views/branded_login_templates.xml",
        "views/res_config_settings_views.xml",
        "views/res_users_views.xml",
        "views/branded_home.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "erpforge_entra_sso/static/src/js/home_welcome.js",
            "erpforge_entra_sso/static/src/xml/home_welcome.xml",
            "erpforge_entra_sso/static/src/css/home_welcome.css",
            "erpforge_entra_sso/static/src/js/branded_home.js",
            "erpforge_entra_sso/static/src/xml/branded_home.xml",
            "erpforge_entra_sso/static/src/css/branded_home.css",
        ],
    },
    "uninstall_hook": "uninstall_hook",
    "installable": True,
    "application": False,
    "auto_install": False,
}
