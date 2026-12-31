# SPDX-License-Identifier: Apache-2.0
"""Pass the welcome banner to the signed-in web client."""

import secrets

from odoo import models
from odoo.http import request

LOGIN_MARKER = "erpforge_home_welcome_login"


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def session_info(self):
        info = super().session_info()
        user = self.env.user
        if request and request.session.uid and user._is_internal():
            company = self.env.ref("base.main_company", raise_if_not_found=False)
            if not company:
                company = self.env["res.company"].sudo().search([], order="id", limit=1)
            if company:
                welcome = company.sudo()._entra_home_welcome()
                if welcome:
                    # A non-secret marker distinguishes one sign-in from the next.
                    marker = request.session.get(LOGIN_MARKER)
                    if not marker:
                        marker = secrets.token_urlsafe(16)
                        request.session[LOGIN_MARKER] = marker
                    info["erpforge_home_welcome"] = {**welcome, "login_id": marker}
                action = self.env.ref(
                    "erpforge_entra_sso.action_branded_home", raise_if_not_found=False
                )
                if action and company.sudo().entra_branded_home:
                    info["erpforge_branded_home"] = {"action_id": action.id}
        return info
