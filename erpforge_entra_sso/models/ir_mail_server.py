# SPDX-License-Identifier: Apache-2.0
"""Code-level outgoing SMTP mail block for staging and neutralized copies."""

from __future__ import annotations

import logging

from odoo import _, api, models
from odoo.exceptions import UserError

from ..lib.config import is_outgoing_mail_blocked

_logger = logging.getLogger(__name__)


class IrMailServer(models.Model):
    _inherit = "ir.mail_server"

    @api.model
    def _erpforge_outgoing_mail_blocked(self) -> bool:
        icp = self.env["ir.config_parameter"].sudo()
        return is_outgoing_mail_blocked(get_param=icp.get_str)

    def _connect__(self, *args, **kwargs):
        if self._erpforge_outgoing_mail_blocked():
            _logger.warning(
                "Blocked outgoing SMTP _connect__(): outgoing mail is disabled in this environment."
            )
            raise UserError(_("Outgoing mail is blocked in this environment."))
        return super()._connect__(*args, **kwargs)

    @api.model
    def send_email(self, message, *args, **kwargs):
        if self._erpforge_outgoing_mail_blocked():
            _logger.warning(
                "Blocked outgoing SMTP send_email(): outgoing mail is disabled in this environment."
            )
            return False
        return super().send_email(message, *args, **kwargs)

    def test_smtp_connection(self, *args, **kwargs):
        if self._erpforge_outgoing_mail_blocked():
            raise UserError(_("Outgoing mail is blocked in this environment."))
        return super().test_smtp_connection(*args, **kwargs)
