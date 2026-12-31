# SPDX-License-Identifier: Apache-2.0
"""Standard branded home screen for internal users."""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError
from odoo.http import request

from ..lib.branding import DEFAULT_BRAND_COLOR, _clean, normalize_hex_color

HOME_ACTION = "erpforge_entra_sso.action_branded_home"
LEGACY_HOME_ACTION = "optivantage_home.action_home"
LEGACY_HOME_TAG = "optivantage_home.home"


def legacy_home_action(env):
    """Return only the default home automatically assigned by the earlier home module."""
    action = env.ref(LEGACY_HOME_ACTION, raise_if_not_found=False)
    if action:
        action = action.sudo()
        if action._name == "ir.actions.client" and action.tag == LEGACY_HOME_TAG:
            return action
    return None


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
        return {
            "enabled": True,
            "name": name,
            "color": normalize_hex_color(company.entra_login_brand_color) or DEFAULT_BRAND_COLOR,
            "logo": "/erpforge_entra_sso/home/logo",
            "apps": apps,
        }


class ResCompany(models.Model):
    _inherit = "res.company"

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


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    entra_branded_home = fields.Boolean(
        string="Use branded home",
        related="company_id.entra_branded_home",
        readonly=False,
        groups="base.group_system",
    )
