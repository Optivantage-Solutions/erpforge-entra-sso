# SPDX-License-Identifier: Apache-2.0
"""Pass the branded home setting to the signed-in web client."""

from odoo import models
from odoo.http import request

from .branded_home import legacy_home_redirects, save_legacy_home


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def session_info(self):
        info = super().session_info()
        if request and request.session.uid and self.env.user._is_internal():
            # Remove the unused marker left by versions that showed a welcome strip.
            if "erpforge_home_welcome_login" in request.session:
                request.session.pop("erpforge_home_welcome_login", None)
            company = self.env.ref("base.main_company", raise_if_not_found=False)
            if not company:
                company = self.env["res.company"].sudo().search([], order="id", limit=1)
            action = self.env.ref(
                "erpforge_entra_sso.action_branded_home", raise_if_not_found=False
            )
            if company and action and company.sudo().entra_branded_home:
                branded_home = {"action_id": action.id, "path": action.sudo().path or ""}
                legacy = legacy_home_redirects(self.env)
                if legacy:
                    branded_home.update(legacy)
                info["erpforge_branded_home"] = branded_home
            else:
                save_legacy_home(self.env)
        return info
