# SPDX-License-Identifier: Apache-2.0
try:
    import odoo as _odoo  # noqa: F401
except ImportError:
    __all__: list[str] = []
else:
    from . import test_odoo_staging_banner_and_mail_block

    __all__ = ["test_odoo_staging_banner_and_mail_block"]
