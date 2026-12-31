# SPDX-License-Identifier: Apache-2.0
"""Per-company branding fields for the sign-in page."""

from __future__ import annotations

import base64

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..lib.branding import (
    DEFAULT_SUPPORT_CONTACT,
    WELCOME_HEADLINE_MAX_LENGTH,
    button_colors,
    normalize_hex_color,
    resolve_branding,
    safe_homepage_url,
)
from ..lib.config import resolve_environment_banner


class ResCompany(models.Model):
    _inherit = "res.company"

    entra_login_display_name = fields.Char(
        string="Sign-in Display Name",
        groups="base.group_system",
        help=(
            "Friendly public name used on the sign-in page, footer, error page and "
            "branded home. Leave empty to use the company name."
        ),
    )
    entra_login_welcome_headline = fields.Char(
        string="Welcome headline",
        size=WELCOME_HEADLINE_MAX_LENGTH,
        groups="base.group_system",
        help=(
            "Optional plain-text headline, up to 120 characters. "
            "Leave empty to show 'Welcome to' followed by the display name."
        ),
    )
    entra_login_logo = fields.Image(
        string="Sign-in Logo",
        groups="base.group_system",
        max_width=1024,
        max_height=1024,
        help="Logo shown on the sign-in page. Leave empty to use the company logo.",
    )
    entra_login_description = fields.Text(
        string="Sign-in Description",
        groups="base.group_system",
        help="One or two short sentences shown under the welcome line.",
    )
    entra_login_homepage_url = fields.Char(
        string="Company Homepage URL",
        groups="base.group_system",
        help=(
            "Public website linked from 'Not an employee?'. Leave empty to use the "
            "company website. If neither is set, the line is hidden."
        ),
    )
    entra_login_support_contact = fields.Char(
        string="Support Contact",
        groups="base.group_system",
        help=(
            "Shown on the sign-in error page. Leave empty to use "
            + DEFAULT_SUPPORT_CONTACT
            + "."
        ),
    )
    entra_login_brand_color = fields.Char(
        string="Brand Color",
        groups="base.group_system",
        help="Optional hex color such as #1f3a5f, used for the sign-in button and accents.",
    )

    @api.constrains("entra_login_welcome_headline")
    def _check_entra_login_welcome_headline(self):
        for company in self:
            value = str(company.entra_login_welcome_headline or "")
            if len(value) > WELCOME_HEADLINE_MAX_LENGTH:
                raise ValidationError(_("Welcome headline must be 120 characters or fewer."))
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
                raise ValidationError(_("Welcome headline must be a single line of plain text."))

    @api.constrains("entra_login_brand_color")
    def _check_entra_login_brand_color(self):
        for company in self:
            value = (company.entra_login_brand_color or "").strip()
            if value and not normalize_hex_color(value):
                raise ValidationError(
                    _("Brand color must be a hex color such as #1f3a5f or #abc.")
                )

    @api.constrains("entra_login_homepage_url")
    def _check_entra_login_homepage_url(self):
        for company in self:
            value = (company.entra_login_homepage_url or "").strip()
            if value and not safe_homepage_url(value):
                raise ValidationError(
                    _("Company homepage must be a web address such as https://example.com.")
                )

    def _entra_environment_banner(self) -> dict:
        """Return config-driven non-production ribbon info for this company."""
        self.ensure_one()
        company = self.sudo()
        env = getattr(self, "env", None)
        icp = env["ir.config_parameter"].sudo() if env is not None else None
        display = (company.entra_login_display_name or company.name or "").strip()
        return resolve_environment_banner(
            display_name=display,
            get_param=(lambda key, default="": icp.get_param(key, default)) if icp else None,
        )

    def _entra_current_environment_banner(self) -> dict:
        """Return the environment banner dict for the active/main company."""
        company = self.env.company
        if not company:
            company = self.env.ref("base.main_company", raise_if_not_found=False)
        if not company:
            company = self.sudo().search([], order="id", limit=1)
        if not company:
            icp = self.env["ir.config_parameter"].sudo()
            return resolve_environment_banner(
                get_param=lambda key, default="": icp.get_param(key, default),
            )
        return company._entra_environment_banner()

    def _entra_login_branding(self) -> dict:
        """Return the public branding values for this company, with fallbacks."""
        self.ensure_one()
        company = self.sudo()
        env_info = company._entra_environment_banner()
        values = resolve_branding(
            display_name=company.entra_login_display_name,
            welcome_headline=company.entra_login_welcome_headline,
            company_name=company.name,
            description=company.entra_login_description,
            homepage_url=company.entra_login_homepage_url,
            company_website=company.website,
            support_contact=company.entra_login_support_contact,
            environment_label=env_info["label"],
            environment_banner=env_info["banner_text"],
        )
        colors = button_colors(company.entra_login_brand_color)
        values.update(
            {
                "company_id": company.id,
                "has_logo": bool(company.entra_login_logo) or not company.uses_default_logo,
                "button_bg": colors["background"],
                "button_fg": colors["text"],
                "accent": colors["accent"],
            }
        )
        return values

    def _entra_login_logo_bytes(self) -> tuple[bytes, str] | None:
        """Return (bytes, mimetype) of the sign-in logo, or None for the placeholder."""
        self.ensure_one()
        company = self.sudo()
        data = company.entra_login_logo
        if not data and not company.uses_default_logo:
            data = company.logo
        if not data:
            return None
        content = getattr(data, "content", None)
        raw = bytes(content) if content is not None else base64.b64decode(data)
        mimetype = "image/png"
        if raw.startswith(b"\xff\xd8"):
            mimetype = "image/jpeg"
        elif raw.startswith(b"GIF8"):
            mimetype = "image/gif"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            mimetype = "image/webp"
        elif b"<svg" in raw[:512]:
            mimetype = "image/svg+xml"
        return raw, mimetype


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    entra_login_display_name = fields.Char(
        related="company_id.entra_login_display_name", readonly=False
    )
    entra_login_welcome_headline = fields.Char(
        related="company_id.entra_login_welcome_headline",
        readonly=False,
        groups="base.group_system",
    )
    entra_login_logo = fields.Image(related="company_id.entra_login_logo", readonly=False)
    entra_login_description = fields.Text(
        related="company_id.entra_login_description", readonly=False
    )
    entra_login_homepage_url = fields.Char(
        related="company_id.entra_login_homepage_url", readonly=False
    )
    entra_login_support_contact = fields.Char(
        related="company_id.entra_login_support_contact", readonly=False
    )
    entra_login_brand_color = fields.Char(
        related="company_id.entra_login_brand_color", readonly=False
    )
