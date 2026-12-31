# SPDX-License-Identifier: Apache-2.0
"""Standard branded home screen for internal users."""

import json
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request

from ..lib.branding import (
    DEFAULT_BRAND_COLOR,
    _clean,
    normalize_hex_color,
    safe_homepage_url,
)

HOME_ACTION = "erpforge_entra_sso.action_branded_home"
LEGACY_HOME_ACTION = "optivantage_home.action_home"
LEGACY_HOME_TAG = "optivantage_home.home"
DEFAULT_HOME_TITLE = "Welcome, {first_name}"
DEFAULT_HOME_SUBTITLE = "Your {name} workspace is ready. Choose an app to get started."
DEFAULT_HOSTING_PROVIDER = "Optivantage Solutions"
DEFAULT_HOSTING_URL = "https://optivantagesolutions.com"
HOSTING_FOOTER = "Hosted and managed by {provider}"
LEGACY_SETTINGS_MIGRATED = "erpforge_entra_sso.legacy_home_text_migrated"
LEGACY_HOME_MAPPING = "erpforge_entra_sso.legacy_home_mapping"
LEGACY_TEXT = {
    "welcome_title": ("entra_home_greeting", DEFAULT_HOME_TITLE),
    "welcome_subtitle": (
        "entra_home_subtitle",
        "Your {company} workspace is ready. Pick an app below to get started.",
    ),
    "managed_by_text": (
        "entra_home_hosting_text",
        HOSTING_FOOTER.replace("{provider}", DEFAULT_HOSTING_PROVIDER),
    ),
}


def fill_home_text(template, values):
    """Replace known placeholders once, keeping all other text literal."""
    return re.sub(
        r"\{(first_name|name|company)\}",
        lambda match: values.get(match.group(1), match.group(0)),
        template,
    )


def legacy_home_action(env):
    """Return only the default home automatically assigned by the earlier home module."""
    action = env.ref(LEGACY_HOME_ACTION, raise_if_not_found=False)
    if action:
        action = action.sudo()
        if action._name == "ir.actions.client" and action.tag == LEGACY_HOME_TAG:
            return action
    return None


def saved_legacy_home(env):
    raw = env["ir.config_parameter"].sudo().get_str(LEGACY_HOME_MAPPING)
    if not raw:
        return None
    try:
        mapping = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if (
        isinstance(mapping, dict)
        and isinstance(mapping.get("action_id"), int)
        and not isinstance(mapping.get("action_id"), bool)
        and mapping["action_id"] > 0
        and all(isinstance(mapping.get(key), str) for key in ("path", "xml_id", "tag"))
    ):
        return mapping
    return None


def save_legacy_home(env, refresh=False):
    """Remember the earlier home action so its links survive uninstalling it."""
    legacy = legacy_home_action(env)
    saved = saved_legacy_home(env)
    if not legacy:
        return saved
    mapping = {
        "action_id": legacy.id,
        "path": legacy.path or "",
        "xml_id": LEGACY_HOME_ACTION,
        "tag": legacy.tag,
    }
    if not saved or (refresh and saved != mapping):
        env["ir.config_parameter"].sudo().set_str(
            LEGACY_HOME_MAPPING, json.dumps(mapping, sort_keys=True)
        )
        return mapping
    return saved


def legacy_home_redirects(env):
    """Return redirect values, excluding identifiers now used by other actions."""
    mapping = save_legacy_home(env, refresh=True)
    if not mapping:
        return None
    env = env(su=True)
    legacy = legacy_home_action(env)
    current_id = legacy.id if legacy else False
    actions = env["ir.actions.actions"]
    action_id = mapping["action_id"]
    existing = actions.browse(action_id).exists()
    id_available = not existing or action_id == current_id

    path = mapping["path"]
    if path:
        owners = actions.search([("path", "=", path)])
        if any(owner.id != current_id for owner in owners):
            path = ""

    aliases = []
    for alias in dict.fromkeys([mapping["xml_id"], mapping["tag"]]):
        if not alias:
            continue
        owner = env.ref(alias, raise_if_not_found=False) if "." in alias else False
        if owner and owner.id != current_id:
            continue
        if owner and owner._name != "ir.actions.client":
            continue
        path_owners = actions.search([("path", "=", alias)])
        if any(other.id != current_id for other in path_owners):
            continue
        aliases.append(alias)

    return {
        "legacy_action_id": action_id if id_available else False,
        "legacy_path": path,
        "legacy_aliases": aliases,
        "legacy_tag": mapping["tag"],
        "legacy_installed": bool(current_id),
        "legacy_saved": True,
    }


def main_company(env):
    company = env.ref("base.main_company", raise_if_not_found=False)
    if not company:
        company = env["res.company"].sudo().search([], order="id", limit=1)
    return company.sudo() if company else company


def branded_home_enabled(env):
    company = main_company(env)
    action = env.ref(HOME_ACTION, raise_if_not_found=False)
    return bool(company and action and company.entra_branded_home)


class ResUsers(models.Model):
    _inherit = "res.users"

    def _entra_assign_branded_home(self, users, preserve_ids=()):
        if not branded_home_enabled(self.env):
            return
        action = self.env.ref(HOME_ACTION)
        legacy = legacy_home_action(self.env)
        legacy_id = legacy.id if legacy else False
        template = self.env.ref("base.default_user", raise_if_not_found=False)
        users = users.sudo()
        eligible = users.filtered(
            lambda user: (
                not user.action_id
                or (legacy_id and user.action_id.id == legacy_id and user.id not in preserve_ids)
            )
            and (user._is_internal() or (template and user.id == template.id))
        )
        if eligible:
            eligible.write({"action_id": action.id})

    @api.model
    def _entra_setup_branded_home(self):
        """Replace empty home actions and the earlier module's automatic default only."""
        legacy = legacy_home_action(self.env)
        domain = [("action_id", "=", False)]
        if legacy:
            domain = ["|", ("action_id", "=", False), ("action_id", "=", legacy.id)]
        users = self.sudo().with_context(active_test=False).search(domain)
        self._entra_assign_branded_home(users)

    @api.model
    def _entra_clear_branded_home(self):
        action = self.env.ref(HOME_ACTION, raise_if_not_found=False)
        if action:
            users = self.sudo().with_context(active_test=False).search(
                [("action_id", "=", action.id)]
            )
            if users:
                legacy = legacy_home_action(self.env)
                users.write({"action_id": legacy.id if legacy else False})

    @api.model
    def _entra_save_legacy_home(self):
        save_legacy_home(self.env, refresh=True)

    @api.model
    def entra_get_legacy_home_redirects(self):
        if not self.env.user._is_internal():
            raise AccessError(_("The home screen is only available to internal users."))
        if not branded_home_enabled(self.env):
            return False
        return legacy_home_redirects(self.env) or False

    @api.model
    def _entra_migrate_legacy_home_text(self):
        """Keep customized text from the earlier home module before it is uninstalled."""
        env = self.env(su=True)
        if not legacy_home_action(env):
            return
        company = main_company(env)
        params = env["ir.config_parameter"].sudo()
        if not company or params.get_str(LEGACY_SETTINGS_MIGRATED):
            return
        values = {}
        for key, (field, default) in LEGACY_TEXT.items():
            old = _clean(params.get_str("optivantage_home." + key))
            if old and old != default and not _clean(company[field]):
                values[field] = old
        if values:
            company.write(values)
        params.set_str(LEGACY_SETTINGS_MIGRATED, "1")

    @api.model
    def _entra_remove_obsolete_welcome_banner(self):
        """Remove the settings and cached assets of the former welcome strip."""
        env = self.env(su=True)
        field_records = env["ir.model.fields"].search([
            ("model", "in", ["res.company", "res.config.settings"]),
            ("name", "=", "entra_show_home_welcome"),
        ])
        if field_records:
            env["ir.default"].search([("field_id", "in", field_records.ids)]).unlink()
            field_records.with_context(force_delete=True, _force_unlink=True).unlink()
        env.cr.execute("ALTER TABLE res_company DROP COLUMN IF EXISTS entra_show_home_welcome")
        # Invalidate cached browser bundles even if the same parameter names were reused.
        env["ir.config_parameter"].search([
            ("key", "in", [
                "erpforge_entra_sso.entra_show_home_welcome",
                "erpforge_entra_sso.show_home_welcome",
                "erpforge_entra_sso.home_welcome",
            ]),
        ]).unlink()
        legacy_xmlids = [
            "HomeWelcome", "AppsMenuWelcome", "SidebarWelcome",
        ]
        env["ir.ui.view"].with_context(active_test=False).search([
            ("key", "in", ["erpforge_entra_sso." + name for name in legacy_xmlids]),
        ]).unlink()
        env["ir.asset"].with_context(active_test=False).search([
            "|",
            ("path", "=like", "%erpforge_entra_sso/static/src/%/home_welcome.%"),
            ("target", "=like", "%erpforge_entra_sso/static/src/%/home_welcome.%"),
        ]).unlink()
        env["ir.attachment"].regenerate_assets_bundles()

    @api.model_create_multi
    def create(self, vals_list):
        users = super().create(vals_list)
        preserve = {
            user.id
            for user, vals in zip(users, vals_list, strict=True)
            if vals.get("action_id")
        }
        self._entra_assign_branded_home(users, preserve_ids=preserve)
        return users

    def write(self, vals):
        if "group_ids" not in vals or "action_id" in vals:
            return super().write(vals)
        external = self.sudo().filtered(lambda user: not user._is_internal())
        result = super().write(vals)
        if external:
            self._entra_assign_branded_home(external)
        return result

    @api.model
    def entra_get_branded_home(self):
        """Return branding and the apps visible to the current internal user."""
        if not self.env.user._is_internal():
            raise AccessError(_("The home screen is only available to internal users."))
        if not branded_home_enabled(self.env):
            return {"enabled": False, "apps": []}
        company = main_company(self.env)
        menus = self.env["ir.ui.menu"].load_web_menus(
            request.session.debug if request else False
        )
        apps = []
        legacy = legacy_home_action(self.env)
        home_action = self.env.ref(HOME_ACTION)
        home_ids = {home_action.id}
        if legacy:
            home_ids.add(legacy.id)
        for menu_id in menus["root"]["children"]:
            menu = menus[menu_id]
            if not menu.get("actionID"):
                continue
            if menu.get("actionModel") == "ir.actions.client" and menu["actionID"] in home_ids:
                continue
            icon = menu.get("webIconData") or ""
            icon_class = ""
            icon_style = ""
            if not icon and menu.get("webIcon"):
                parts = menu["webIcon"].split(",")
                icon_class = parts[0]
                if len(parts) == 3:
                    icon_style = f"color: {parts[1]}; background-color: {parts[2]};"
            apps.append(
                {
                    "id": menu["id"],
                    "name": menu["name"],
                    "icon": icon,
                    "icon_class": icon_class,
                    "icon_style": icon_style,
                    "href": "/odoo/" + str(menu.get("actionPath") or f"action-{menu['actionID']}"),
                }
            )
        name = _clean(company.entra_login_display_name) or _clean(company.name)
        first_name = next(iter(_clean(self.env.user.name).split()), "")
        values = {"first_name": first_name, "name": name, "company": name}
        title_template = _clean(company.entra_home_greeting) or DEFAULT_HOME_TITLE
        if first_name or "{first_name}" not in title_template:
            title = " ".join(fill_home_text(title_template, values).split())
        else:
            title = "Welcome"
        subtitle_template = _clean(company.entra_home_subtitle)
        if subtitle_template:
            subtitle = fill_home_text(subtitle_template, values)
        elif name:
            subtitle = fill_home_text(DEFAULT_HOME_SUBTITLE, values)
        else:
            subtitle = "Your workspace is ready. Choose an app to get started."

        provider = _clean(company.entra_home_hosting_provider) or DEFAULT_HOSTING_PROVIDER
        footer_url = (
            safe_homepage_url(company.entra_home_hosting_url) or DEFAULT_HOSTING_URL
        )
        custom_footer = _clean(company.entra_home_hosting_text)
        if custom_footer:
            footer = fill_home_text(custom_footer, values)
            before, link, after = footer.partition(provider)
        else:
            before, after = HOSTING_FOOTER.split("{provider}")
            link = provider
        return {
            "enabled": True,
            "name": name,
            "title": title,
            "footer": {"before": before, "link": link, "after": after, "url": footer_url},
            "subtitle": subtitle,
            "color": normalize_hex_color(company.entra_login_brand_color) or DEFAULT_BRAND_COLOR,
            "logo": "/erpforge_entra_sso/home/logo",
            "apps": apps,
        }


class ResCompany(models.Model):
    _inherit = "res.company"

    entra_home_greeting = fields.Char(
        string="Home welcome",
        translate=True,
        groups="base.group_system",
        help="Leave empty to show 'Welcome, {first_name}'. {first_name} is replaced by the user's first name.",
    )
    entra_home_subtitle = fields.Char(
        string="Home description",
        translate=True,
        groups="base.group_system",
        help="Leave empty to use the standard description. {name} is replaced by the display name.",
    )
    entra_home_hosting_provider = fields.Char(
        string="Hosting provider",
        groups="base.group_system",
        help="Shown on the branded home as 'Hosted and managed by' followed by this name.",
    )
    entra_home_hosting_url = fields.Char(
        string="Hosting provider URL",
        groups="base.group_system",
        help="Website linked from the hosting provider name.",
    )
    entra_home_hosting_text = fields.Char(
        string="Custom home footer",
        translate=True,
        groups="base.group_system",
        help="Optional full footer text. Leave empty to use the standard hosting footer.",
    )

    @api.constrains("entra_home_hosting_url")
    def _check_entra_home_hosting_url(self):
        for company in self:
            value = _clean(company.entra_home_hosting_url)
            if value and not safe_homepage_url(value):
                raise ValidationError(
                    _("Hosting provider URL must be a web address such as https://example.com.")
                )

    entra_branded_home = fields.Boolean(
        string="Use branded home",
        default=True,
        groups="base.group_system",
        help="Show a branded home screen with the apps each internal user can access.",
    )

    def write(self, vals):
        if "entra_branded_home" not in vals:
            return super().write(vals)
        if not self.env.su and not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Only administrators can change the branded home setting."))
        company = main_company(self.env)
        before = bool(company and company.entra_branded_home)
        result = super().write(vals)
        self.flush_recordset(["entra_branded_home"])
        after = bool(company and company.entra_branded_home)
        if before != after and self.env.ref(HOME_ACTION, raise_if_not_found=False):
            if after:
                self.env["res.users"].sudo()._entra_setup_branded_home()
            else:
                self.env["res.users"].sudo()._entra_clear_branded_home()
        return result


class IrModuleModule(models.Model):
    _inherit = "ir.module.module"

    def button_uninstall(self):
        result = super().button_uninstall()
        names = set(
            self.sudo()
            .search([("state", "=", "to remove")])
            .mapped("name")
        )
        if "optivantage_home" in names and "erpforge_entra_sso" not in names:
            env = self.env(su=True)
            installed = env["ir.module.module"].search_count([
                ("name", "=", "erpforge_entra_sso"),
                ("state", "in", ("installed", "to upgrade")),
            ])
            legacy = legacy_home_action(env)
            if installed and legacy:
                save_legacy_home(env, refresh=True)
                env["res.users"]._entra_migrate_legacy_home_text()
                if branded_home_enabled(env):
                    users = env["res.users"].with_context(active_test=False).search([
                        ("action_id", "=", legacy.id),
                    ])
                    if users:
                        users.write({"action_id": env.ref(HOME_ACTION).id})
        return result

    def module_uninstall(self):
        names = set(self.sudo().mapped("name"))
        if "optivantage_home" in names and "erpforge_entra_sso" not in names:
            env = self.env(su=True)
            if env["ir.module.module"].search_count([
                ("name", "=", "erpforge_entra_sso"),
                ("state", "in", ("installed", "to upgrade")),
            ]):
                save_legacy_home(env, refresh=True)
        return super().module_uninstall()


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    entra_branded_home = fields.Boolean(
        string="Use branded home",
        related="company_id.entra_branded_home",
        readonly=False,
        groups="base.group_system",
    )

    entra_home_greeting = fields.Char(
        related="company_id.entra_home_greeting", readonly=False, groups="base.group_system"
    )
    entra_home_subtitle = fields.Char(
        related="company_id.entra_home_subtitle", readonly=False, groups="base.group_system"
    )
    entra_home_hosting_provider = fields.Char(
        related="company_id.entra_home_hosting_provider",
        readonly=False,
        groups="base.group_system",
    )
    entra_home_hosting_url = fields.Char(
        related="company_id.entra_home_hosting_url", readonly=False, groups="base.group_system"
    )
    entra_home_hosting_text = fields.Char(
        related="company_id.entra_home_hosting_text", readonly=False, groups="base.group_system"
    )
