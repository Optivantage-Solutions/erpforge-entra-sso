# SPDX-License-Identifier: Apache-2.0
"""Odoo 20 TransactionCase tests for staging banner and IrMailServer._connect__ block."""

from __future__ import annotations

import os
from unittest.mock import patch

try:
    from odoo.exceptions import UserError
    from odoo.tests import TransactionCase, tagged
except ImportError:  # pragma: no cover - standalone pytest without Odoo runtime
    import pytest

    pytest.skip("Requires Odoo 20 runtime", allow_module_level=True)


@tagged("post_install", "-at_install")
class TestOdooStagingBannerAndMailBlock(TransactionCase):
    def setUp(self):
        super().setUp()
        self.icp = self.env["ir.config_parameter"].sudo()
        self.company = self.env.company.sudo()

    def test_banner_reads_db_config_parameters_without_env(self):
        with patch.dict(os.environ, {}, clear=False):
            for key in (
                "ERPFORGE_ENVIRONMENT_LABEL",
                "ERPFORGE_ENVIRONMENT_BANNER",
                "ERPFORGE_BLOCK_OUTGOING_MAIL",
            ):
                os.environ.pop(key, None)
            self.icp.set_str("database.is_neutralized", "True")
            self.icp.set_str("erpforge_entra_sso.environment_label", "Staging")
            banner = self.company._entra_environment_banner()
            self.assertTrue(banner["active"])
            self.assertEqual(banner["label"], "Staging")
            self.assertIn("OUTGOING MAIL BLOCKED", banner["banner_text"])

    def test_ir_mail_server_blocks_connect_send_and_test_when_neutralized(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ERPFORGE_BLOCK_OUTGOING_MAIL", None)
            self.icp.set_str("database.is_neutralized", "True")
            mail_server = self.env["ir.mail_server"].sudo()
            self.assertTrue(mail_server._erpforge_outgoing_mail_blocked())
            with self.assertRaises(UserError):
                mail_server._connect__(host="smtp.example.com", port=587)
            self.assertFalse(mail_server.send_email("dummy"))
            with self.assertRaises(UserError):
                mail_server.test_smtp_connection()

    def test_ir_mail_server_not_blocked_on_live_db(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ERPFORGE_BLOCK_OUTGOING_MAIL", None)
            self.icp.set_str("database.is_neutralized", "False")
            self.icp.set_str("erpforge_entra_sso.block_outgoing_mail", "")
            mail_server = self.env["ir.mail_server"].sudo()
            self.assertFalse(mail_server._erpforge_outgoing_mail_blocked())
