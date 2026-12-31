# SPDX-License-Identifier: Apache-2.0
"""Pass the welcome banner to the signed-in web client."""

from odoo import models
from odoo.http import request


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
                    info["erpforge_home_welcome"] = welcome
        return info
