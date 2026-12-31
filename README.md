# ErpForge Entra ID SSO-Only Login (`erpforge_entra_sso`)

Free, open-source (**Apache-2.0**) **Microsoft Entra ID OpenID Connect (OIDC) SSO-only login** addon for **Odoo 20.0** (Community and Enterprise), for self-hosted servers and Odoo.sh.

Users sign in with their Microsoft 365 / Entra ID account. In SSO-only mode there are no local Odoo passwords, so access follows Microsoft 365: disable a user in Entra ID and they can no longer sign in to Odoo. A command-line break-glass path lets an administrator recover access if Entra ID is unavailable.

## Features

- **Authorization Code Flow + PKCE (`S256`)** with one-time `state` and `nonce` stored server-side in the Odoo session.
- **Zero extra pip dependencies**: verifies RS256 ID tokens and logout tokens directly against the Entra JWKS using `cryptography` and `requests`, both already shipped with Odoo 20. Nothing to add to `requirements.txt`, which suits Odoo.sh.
- **Strict claim validation**: validates `iss`, `tid`, `aud`, `exp`, `nbf`, `iat`, `nonce`, and `oid`, and rejects tokens that are not `RS256` (including `alg: none`).
- **Zero auto-signup**: matches pre-provisioned active internal Odoo users by `entra_oid` (or case-insensitive `login`/`email` on first sign-in, pinning `entra_oid` immediately). Unknown or inactive users are rejected and logged.
- **SSO-only mode**: blocks local password authentication in `res.users._check_credentials`, hides the local login form and saved-user switcher on `/web/login`, and disables `/web/reset_password` and `/web/signup`.
- **CLI break-glass recovery**: disabled by default. An operator with shell access to the server or container can temporarily re-enable local password login for `admin` (`uid=2`) or a user marked `entra_sso_exempt`. Enabling, using, and disabling it writes `WARNING` audit log entries.
- **OIDC Back-Channel Logout**: `POST /auth_entra/backchannel_logout` validates Entra logout tokens and invalidates the user's active Odoo sessions.

## Requirements

- Odoo 20.0 (Community or Enterprise).
- The Python packages `requests` and `cryptography`, which are part of the standard Odoo 20 runtime. No other packages.
- A Microsoft Entra ID tenant where you can register an application.

## 1. Register the app in Microsoft Entra ID

1. In the Microsoft Entra admin center, open **App registrations** and choose **New registration**:
   - **Supported account types**: Accounts in this organizational directory only (single tenant).
   - **Redirect URI** (platform **Web**): `https://<your-odoo-domain>/auth_entra/callback`
2. Under **Authentication**:
   - Leave the implicit grant options (access tokens and ID tokens) unchecked. This addon uses the authorization code flow.
   - Optional **Front-channel logout URL** is not used. For back-channel logout, set the logout URL to `https://<your-odoo-domain>/auth_entra/backchannel_logout`.
   - Optional post-logout redirect: `https://<your-odoo-domain>/web/login`.
3. Under **Certificates & secrets**, create a client secret. Store it somewhere safe; you will give it to Odoo as an environment variable or, where custom environment variables are not available (such as Odoo.sh), as a system parameter (never commit it to git).
4. Under **API permissions**, keep the Microsoft Graph delegated permissions `openid`, `profile`, and `email`.
5. Optional but recommended: under **Enterprise applications**, open the app, go to **Properties**, and set **Assignment required?** to **Yes**. Then assign only the users or groups who should be able to sign in to Odoo.

Note the **Directory (tenant) ID** and **Application (client) ID**.

## 2. Configure Odoo

Environment variables take precedence over `ir.config_parameter` (Settings > Technical > System Parameters). The client secret is read from `ERPFORGE_ENTRA_CLIENT_SECRET` first; if that is unset or blank, it is read from the `erpforge_entra_sso.client_secret` system parameter. On self-hosted servers and ErpForge, prefer the environment variable so the secret stays out of the database.

| Environment variable | `ir.config_parameter` fallback | Required | Description |
|---|---|---|---|
| `ERPFORGE_ENTRA_TENANT_ID` | `erpforge_entra_sso.tenant_id` | Yes | Microsoft Entra tenant ID (GUID) |
| `ERPFORGE_ENTRA_CLIENT_ID` | `erpforge_entra_sso.client_id` | Yes | Entra application (client) ID (GUID) |
| `ERPFORGE_ENTRA_CLIENT_SECRET` | `erpforge_entra_sso.client_secret` | Yes | Entra client secret (environment variable preferred; system parameter fallback for Odoo.sh) |
| `ERPFORGE_ENTRA_PROMPT` | `erpforge_entra_sso.prompt` | No | Microsoft prompt. Default `select_account` always shows the account picker. Set `login`, `consent`, or `none` (omit prompt). |
| `ERPFORGE_ENTRA_SSO_ONLY` | `erpforge_entra_sso.sso_only` | No (`false`) | Set `true` to disable local password login, signup, and password reset |
| `ERPFORGE_ENTRA_BASE_URL` | `web.base.url` | No | Public HTTPS base URL, e.g. `https://erp.example.com` |
| `ERPFORGE_ENTRA_BREAK_GLASS_DISABLE` | *(none)* | No (`false`) | Set `true` to hard-disable break-glass even if the database flag is set |

Make sure `web.base.url` (or `ERPFORGE_ENTRA_BASE_URL`) is the public HTTPS address users open, because the redirect URI sent to Microsoft is `<base url>/auth_entra/callback` and must exactly match the one registered in Entra ID. On a reverse proxy, run Odoo with `proxy_mode = True`.

## 3. Install

### Self-hosted Odoo (including Docker)

1. Clone this repository (branch `20.0`) or download it, and put the `erpforge_entra_sso` folder into a directory on your `addons_path`:

   ```bash
   git clone --branch 20.0 https://github.com/Optivantage-Solutions/erpforge-entra-sso.git
   cp -r erpforge-entra-sso/erpforge_entra_sso /path/to/extra-addons/
   ```

2. Set the `ERPFORGE_ENTRA_*` environment variables for the Odoo process (for Docker, in the service `environment:` or an env file kept outside git).
3. Restart Odoo, update the Apps list, and install **Entra ID SSO-Only Login**. From the command line:

   ```bash
   odoo -c /etc/odoo/odoo.conf -d <database> -i erpforge_entra_sso --stop-after-init
   ```

### ErpForge

1. Copy `erpforge_entra_sso` into the host's extra-addons directory (default `/opt/erpforge/addons/erpforge_entra_sso`, mounted at `/mnt/extra-addons`).
2. Set the `ERPFORGE_ENTRA_*` environment variables on the `erp` container (from your secrets manager or `.env`).
3. Install the module:

   ```bash
   docker compose -f /opt/erpforge/docker-compose.aws.yml exec -T erp \
     odoo -c /etc/erp/odoo.conf -d erp -i erpforge_entra_sso --stop-after-init
   docker compose -f /opt/erpforge/docker-compose.aws.yml restart erp
   ```

### Odoo.sh

1. Add this repository to your Odoo.sh project, either as a Git submodule or by copying the `erpforge_entra_sso` folder into your project repository, on a `20.0` branch. Odoo.sh adds every folder that contains a manifest to the addons path.
2. Install **Entra ID SSO-Only Login** from Apps.
3. Odoo.sh does not offer custom environment variables, so configure SSO with system parameters (Settings > Technical > System Parameters, with developer mode on):
   - `erpforge_entra_sso.tenant_id`: your Entra tenant ID
   - `erpforge_entra_sso.client_id`: your Entra application (client) ID
   - `erpforge_entra_sso.client_secret`: your Entra client secret
   - `erpforge_entra_sso.sso_only`: `true` if you want SSO-only
4. Make sure `web.base.url` is your public Odoo.sh HTTPS address, and that `https://<that address>/auth_entra/callback` is registered as a redirect URI in Entra ID. Use a separate Entra app registration (or at least a separate secret) for staging.

   **Backups and staging:** Odoo.sh database backups and staging copies include `ir.config_parameter`, so they contain `erpforge_entra_sso.client_secret`. After restoring a production backup to staging, or neutralizing a database, rotate the Entra client secret there (or clear the parameter on staging). Environment variables remain the preferred way to supply the secret on self-hosted servers and ErpForge.

### Before turning on SSO-only

- Create each Odoo user first, with a login equal to their Entra ID email / UPN. The addon never creates users.
- Test a Microsoft sign-in with SSO-only still **off** (the "Sign in with Microsoft" button appears next to the normal form).
- Make sure you know how to run the break-glass command below, then set `ERPFORGE_ENTRA_SSO_ONLY=true`.

## Password + TOTP sign-in for allowlisted service accounts

Some non-human accounts (for example an assistant login) cannot use Microsoft
sign-in. The system parameter `erpforge_entra_sso.password_totp_logins` holds a
comma-separated list of logins (empty by default). While SSO-only is on and
break-glass is off:

- The login page shows a small **Service account sign-in** link when the list is
  not empty. It opens the password form at `/web/login?service=1`. Staff still
  see only the Microsoft button on the normal page.
- A listed login may sign in with its local password only if that user has TOTP
  enabled. Odoo then asks for the normal 6-digit TOTP code.
- A listed login without TOTP is refused, and every login not on the list stays
  blocked exactly as before.
- For `/jsonrpc` and `/xmlrpc`, a listed login may authenticate with an API key
  only. Its password is never accepted over RPC.
- Every allowlisted attempt is written to the server log (`Entra SSO allowlist: ...`).

Break-glass behavior and the admin account are unchanged.

## Break-glass admin recovery (CLI)

Break-glass is disabled by default (`erpforge_entra_sso.break_glass_enabled = false`). If Microsoft Entra ID is unreachable or misconfigured, an operator with shell access can temporarily enable local password login for `admin` (`uid=2`):

```bash
# Enable break-glass (writes a WARNING audit log entry)
python3 <addons-path>/erpforge_entra_sso/scripts/break_glass.py enable \
  --db <database> --config /etc/odoo/odoo.conf --reason "Entra ID recovery"

# Check status
python3 <addons-path>/erpforge_entra_sso/scripts/break_glass.py status \
  --db <database> --config /etc/odoo/odoo.conf

# Disable immediately after recovery
python3 <addons-path>/erpforge_entra_sso/scripts/break_glass.py disable \
  --db <database> --config /etc/odoo/odoo.conf
```

Enable records whether strict mode was on. Running enable again while break-glass is already on changes nothing. Disable restores strict mode if it was on before, and leaves it on if it was switched on manually during the session.

`--config` defaults to `$ODOO_RC`, or `/etc/erp/odoo.conf` if that is unset. If Odoo's Python sources are not on the Python path, set `ODOO_SRC_DIR` to the folder that contains the `odoo` package.

ErpForge example (inside the container, addons at `/mnt/extra-addons`):

```bash
docker compose -f /opt/erpforge/docker-compose.aws.yml exec -T erp \
  python3 /mnt/extra-addons/erpforge_entra_sso/scripts/break_glass.py enable \
  --db erp --reason "Entra ID recovery"
```

## Development and tests

```bash
pip install pytest ruff requests cryptography
pytest erpforge_entra_sso/tests
ruff check .
```

The unit tests cover the pure-Python OIDC core (PKCE, token exchange, RS256/JWKS verification, claim checks, user matching, redirect sanitizing, SSO-only and break-glass rules) and validate the manifest and XML views. They do not need a running Odoo.

## Security

Report security issues privately to [security@optivantagesolutions.com](mailto:security@optivantagesolutions.com). Please do not open a public issue for vulnerabilities.

## License

[Apache-2.0](LICENSE). Copyright 2026 Optivantage Solutions.

Microsoft, Microsoft Entra ID, and Microsoft 365 are trademarks of Microsoft Corporation. This project is not affiliated with or endorsed by Microsoft.
