#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""CLI/SSM break-glass recovery helper for ErpForge Entra ID SSO.

enable records whether strict mode was on, then turns off erpforge_entra_sso.sso_only_strict.
disable turns off break-glass and restores strict mode if it was on before enable.
Running enable again while break-glass is on changes nothing. If strict mode was
switched on manually during break-glass, disable leaves it on.

Run inside the Odoo container via AWS SSM / docker exec:
  docker compose exec -T erp python3 \
    /mnt/extra-addons/erpforge_entra_sso/scripts/break_glass.py enable --db erp --reason IdP
  docker compose exec -T erp python3 \
    /mnt/extra-addons/erpforge_entra_sso/scripts/break_glass.py status --db erp
  docker compose exec -T erp python3 \
    /mnt/extra-addons/erpforge_entra_sso/scripts/break_glass.py disable --db erp
"""

from __future__ import annotations

import argparse
import json
import os
import sys


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Manage ErpForge Entra ID SSO break-glass admin recovery.",
    )
    parser.add_argument("action", choices=("enable", "disable", "status"))
    parser.add_argument("--db", required=True, help="Odoo database name (e.g. erp).")
    parser.add_argument(
        "--config",
        default=os.environ.get("ODOO_RC", "/etc/erp/odoo.conf"),
        help="Path to odoo.conf (defaults to $ODOO_RC or /etc/erp/odoo.conf).",
    )
    parser.add_argument(
        "--reason",
        default="Operator break-glass recovery",
        help="Audit reason logged when enabling break-glass.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    # The ErpForge image keeps Odoo sources outside site-packages.
    for candidate in (os.environ.get("ODOO_SRC_DIR", ""), "/opt/erp/src/odoo"):
        if not candidate or candidate in sys.path:
            continue
        if os.path.isdir(os.path.join(candidate, "odoo")):
            sys.path.insert(0, candidate)

    import odoo
    from odoo import SUPERUSER_ID, api
    from odoo.modules.registry import Registry

    odoo.tools.config.parse_config(["-c", args.config, "-d", args.db])
    registry = Registry(args.db)
    with registry.cursor() as cr:
        env = api.Environment(cr, SUPERUSER_ID, {})
        users = env["res.users"]
        if args.action == "enable":
            result = users._entra_enable_break_glass(reason=args.reason)
            if not result.get("no_change"):
                cr.commit()
        elif args.action == "disable":
            result = users._entra_disable_break_glass()
            cr.commit()
        else:
            result = users._entra_break_glass_status()

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
