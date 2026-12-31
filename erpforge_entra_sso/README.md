# ErpForge Entra ID SSO (`erpforge_entra_sso`)

Open-source (**Apache-2.0**) Odoo 20.0 Community addon for **Microsoft Entra ID OpenID Connect (OIDC) SSO-only login**.

## Features

- **Authorization Code Flow + PKCE (`S256`)** with one-time `state` and `nonce` stored server-side in the Odoo session.
- **Zero extra pip dependencies**: verifies RS256 ID tokens and logout tokens directly against Entra JWKS using `cryptography` and `requests`, both preinstalled in the official Odoo 20.0 Community runtime image.
- **Strict claim validation**: validates `iss`, `tid`, `aud`, `exp`, `nbf`, `iat`, `nonce`, and `oid`, and rejects non-`RS256` tokens (including `alg: none`).
- **Zero auto-signup**: matches pre-provisioned active internal Odoo users by `entra_oid` (or case-insensitive `login`/`email` on first sign-in, pinning `entra_oid` immediately). Unknown or inactive users are rejected with an audit log.
- **SSO-only mode**: blocks local password authentication in `res.users._check_credentials`, hides the local login form and saved-user switcher on `/web/login`, and disables `/web/reset_password` and `/web/signup`.
- **Safer OAuth server logs**: Sign-in logs record the reason, error code and, when needed, a short hash. Odoo's HTTP access logs omit the query strings of Microsoft sign-in and logout requests.
- **CLI/SSM break-glass recovery**: disabled by default; an operator with host/container shell access can temporarily enable local password login for `admin` (`uid=2`) or an `entra_sso_exempt` user, with `WARNING` audit logs on enable, use, and disable.
- **OIDC Back-Channel Logout**: `POST /auth_entra/backchannel_logout` validates Entra logout tokens and rotates the user's session nonce to invalidate all active Odoo sessions across workers.

## Microsoft Entra ID App Registration

1. In Microsoft Entra admin center -> **App registrations** -> **New registration**:
   - **Supported account types**: Accounts in this organizational directory only (Single tenant).
   - **Redirect URI** (Web): `https://<your-domain>/auth_entra/callback`
2. Under **Authentication**:
   - Enable **ID tokens** is not required for Authorization Code flow (leave implicit grant unchecked).
   - Optional **Logout URL** (Back-Channel): `https://<your-domain>/auth_entra/backchannel_logout`
3. Under **Certificates & secrets**: create a client secret and store it in your secrets manager (never in Odoo's database).
4. Under **API permissions**: `openid`, `profile`, `email` (Microsoft Graph delegated).
5. Under **Enterprise applications** -> **Properties**: set **Assignment required? = Yes** if you want to restrict sign-in to assigned Entra users/groups.

## Configuration

Environment variables take precedence over `ir.config_parameter`. The client secret is read from `ERPFORGE_ENTRA_CLIENT_SECRET` first and, if that is unset or blank, from the `erpforge_entra_sso.client_secret` system parameter (for hosts without custom environment variables, such as Odoo.sh). Prefer the environment variable on self-hosted servers and ErpForge. Odoo database backups include `ir.config_parameter`, so rotate the Entra secret on staging copies and after neutralization.

| Environment Variable | `ir.config_parameter` Fallback | Required | Description |
|---|---|---|---|
| `ERPFORGE_ENTRA_TENANT_ID` | `erpforge_entra_sso.tenant_id` | Yes | Microsoft Entra Tenant ID (GUID) |
| `ERPFORGE_ENTRA_CLIENT_ID` | `erpforge_entra_sso.client_id` | Yes | Entra Application (client) ID (GUID) |
| `ERPFORGE_ENTRA_CLIENT_SECRET` | `erpforge_entra_sso.client_secret` | Yes | Entra client secret (environment variable preferred; system parameter fallback for Odoo.sh) |
| `ERPFORGE_ENTRA_PROMPT` | `erpforge_entra_sso.prompt` | No | Microsoft prompt. Default `select_account` always shows the account picker. Set `login`, `consent`, or `none` (omit prompt). |
| `ERPFORGE_ENTRA_SSO_ONLY` | `erpforge_entra_sso.sso_only` | No (`false`) | Set `true` to disable local password login, signup, and reset |
| `ERPFORGE_ENTRA_BASE_URL` | `web.base.url` | No | Public HTTPS base URL (e.g. `https://erp.example.com`) |
| `ERPFORGE_ENTRA_BREAK_GLASS_DISABLE` | *(none)* | No (`false`) | Set `true` to hard-disable break-glass even if DB flag is set |

## Strict SSO-only mode

Set the system parameter \`erpforge_entra_sso.sso_only_strict\` to \`true\` together with SSO-only mode. It is off by default to preserve existing installations.

In strict mode, \`/web/login\` shows the branded sign-in page with only the **Employee Sign In** button. All POST requests to \`/web/login\`, \`/web/session/authenticate\`, and passkey logins are refused, regardless of the password allowlist or the web break-glass flag. Microsoft sign-in is unchanged. Non-interactive API access (\`/xmlrpc\`, \`/jsonrpc\`, \`/json/2\`) works with a valid API key belonging to the active internal user; passwords are refused.

To recover access, use the server shell to set \`erpforge_entra_sso.sso_only_strict\` and \`erpforge_entra_sso.sso_only\` to \`false\`.

Alternatives: `scripts/break_glass.py enable` turns strict mode off and enables break-glass login for the administrator. An archived administrator must also be reactivated from the server. `scripts/break_glass.py status` shows the stored strict flag and whether strict mode is effective. `enable` also records whether strict mode was on. `disable` turns break-glass off and restores strict mode if it was on before `enable`. If that earlier state was not recorded, `disable` leaves strict mode off and prints a warning in its status output. Running enable again while break-glass is already on changes nothing and keeps the originally recorded state. If strict mode was switched on manually during the break-glass session, disable leaves strict mode on and says so.

The environment variable `ERPFORGE_ENTRA_SSO_ONLY=false` overrides the database setting and turns SSO-only off, which also turns strict mode off, because strict mode requires SSO-only. Conversely, if `ERPFORGE_ENTRA_SSO_ONLY=true`, changing only the database parameter `erpforge_entra_sso.sso_only` does not disable SSO-only.

## Installation in ErpForge

1. Copy or sync `addons/erpforge_entra_sso` into the host's extra-addons directory (default `/opt/erpforge/addons/erpforge_entra_sso`, mounted at `/mnt/extra-addons`).
2. Set the `ERPFORGE_ENTRA_*` environment variables on the `erp` container (from AWS Secrets Manager or `.env`).
3. Install the module:

```bash
docker compose -f /opt/erpforge/docker-compose.aws.yml exec -T erp \
  odoo -c /etc/erp/odoo.conf -d erp -i erpforge_entra_sso --stop-after-init
docker compose -f /opt/erpforge/docker-compose.aws.yml restart erp
```

## Break-Glass Admin Recovery (CLI / AWS SSM)

Break-glass is disabled by default (`erpforge_entra_sso.break_glass_enabled = false`).
If Microsoft Entra ID is unreachable or misconfigured, an operator with SSM/shell access can temporarily enable local password login for `admin` (`uid=2`):

```bash
# Enable break-glass (emits WARNING audit log)
docker compose -f /opt/erpforge/docker-compose.aws.yml exec -T erp \
  python3 /mnt/extra-addons/erpforge_entra_sso/scripts/break_glass.py enable \
  --db erp --reason "Entra ID recovery"

# Check status
docker compose -f /opt/erpforge/docker-compose.aws.yml exec -T erp \
  python3 /mnt/extra-addons/erpforge_entra_sso/scripts/break_glass.py status --db erp

# Disable immediately after recovery
docker compose -f /opt/erpforge/docker-compose.aws.yml exec -T erp \
  python3 /mnt/extra-addons/erpforge_entra_sso/scripts/break_glass.py disable --db erp
```

## Running Unit Tests

```bash
pytest addons/erpforge_entra_sso/tests
ruff check addons/erpforge_entra_sso
```


## Branded sign-in page

While SSO-only is on (and break-glass is not showing the local form), `/web/login` shows a branded page. The default wording is fixed in the module:

- "Welcome to {display name}", unless an administrator sets the optional Welcome headline
- One **Employee Sign In** button, which starts the Microsoft sign-in
- "Not an employee? Visit the {display name} website", hidden when no homepage is available
- A footer: "This is an internal system for {display name} employees, hosted and managed by Optivantage Solutions", linking to https://www.optivantagesolutions.com

Failed Microsoft sign-ins show a friendly error page with the same branding and footer. The reason is logged on the server and no error codes are shown.

Administrators set the branding in **Settings**, in the **Sign-in Page** section, for the current company:

| Field | Fallback when empty |
|---|---|
| Display name | Company name |
| Welcome headline (optional) | Welcome to {display name} |
| Logo | Company logo, then a neutral placeholder |
| Short description | Hidden |
| Homepage URL | Company website; the website line is hidden if both are empty |
| Support contact | Optivantage Solutions support contact |
| Brand color (optional hex) | Default dark color; unreadable colors also fall back |

The Welcome headline is plain text, up to 120 characters. It changes only the heading and the browser title of the sign-in page; the footer, links and error page still use the display name.

Branding and the branded Home use the main company's display name, falling back to the company name. Set these options while the main company is selected; changes apply after the user reloads the web client. Deploying this release requires upgrading the module (`-u erpforge_entra_sso`). The upgrade removes the welcome banner, its setting and its cached assets from 20.0.1.6.0; there is no banner after sign-in.

The branded home is a separate page that internal users see after signing in. It shows the company logo, name and brand color, and a grid of the apps each user can open. The **Home** entry in the app menu returns to it on desktop and phone. Installing or upgrading the module sets it as the home action only for internal users whose home action is empty, and for the default user template when that template exists. New internal users also receive it. It replaces only the home action that the earlier `optivantage_home` module assigned automatically (`optivantage_home.action_home`); any other home action is kept. While the branded home is enabled, opening the earlier home page, including through its back button or a bookmark, opens the branded home instead. The administrator setting **Use branded home**, on the main company, is on by default. Turning it off restores the earlier home action when that module is installed, or clears the home action otherwise, and leaves users' own choices unchanged.

The branded Home greets the signed-in user with "Welcome, {first name}" and shows a small footer, "Hosted and managed by Optivantage Solutions", linking to https://optivantagesolutions.com. Administrators can change the greeting, description, hosting provider, hosting link and footer text in Settings. Inside an app, the top-left desktop button returns to the branded Home; on Home it opens the app menu. Phones keep their app menu, which includes Home. The first installation or upgrade while `optivantage_home` is installed copies any customized text from that module, so uninstalling the earlier module afterwards keeps these features. When the earlier module is uninstalled, any users still assigned to its home action are moved to the branded Home.

The module saves the earlier Home action's identifier, path, external id and client tag in the system parameter `erpforge_entra_sso.legacy_home_mapping`. Old links therefore keep redirecting after `optivantage_home` is uninstalled, unless another action now uses that identifier. Run `scripts/check_home_before_uninstall.py` to verify a database before uninstalling the earlier module.

The legal company name is not changed. Set the display name to the friendly public name.
