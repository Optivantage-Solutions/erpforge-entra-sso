#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Read-only check before uninstalling optivantage_home.

Usage:
  ODOO_URL=https://example.com ODOO_DB=database ODOO_API_KEY=... \
    python3 scripts/check_home_before_uninstall.py --expected-home-action 123

The API key must belong to an administrator who can read system parameters.
Exit status is 0 when the checks pass, 1 when a check fails, and 2 on an error.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

HOME_XMLID = ("erpforge_entra_sso", "action_branded_home")
LEGACY_XMLID = ("optivantage_home", "action_home")
MAPPING_KEY = "erpforge_entra_sso.legacy_home_mapping"


def action_id(value):
    if not value:
        return False
    if isinstance(value, (list, tuple)):
        return int(value[0])
    if isinstance(value, str):
        return int(value.rsplit(",", 1)[-1])
    return int(value)


def run(call, expected=None):
    failures = []

    def search(model, domain, fields):
        return call(model, "search_read", {
            "domain": domain,
            "fields": fields,
            "context": {"active_test": False},
        })

    def external_id(xmlid):
        rows = search(
            "ir.model.data",
            [("module", "=", xmlid[0]), ("name", "=", xmlid[1])],
            ["model", "res_id"],
        )
        if len(rows) != 1 or rows[0]["model"] != "ir.actions.client":
            return False
        return rows[0]["res_id"]

    def check(ok, success, failure):
        print(("OK: " + success) if ok else ("FAIL: " + failure))
        if not ok:
            failures.append(failure)

    home_id = external_id(HOME_XMLID)
    legacy_id = external_id(LEGACY_XMLID)
    home = search(
        "ir.actions.client", [("id", "=", home_id)], ["id", "tag"]
    ) if home_id else []
    check(
        bool(home and home[0]["tag"] == "erpforge_entra_sso.branded_home"),
        f"erpforge_entra_sso.action_branded_home is action {home_id}.",
        "erpforge_entra_sso.action_branded_home was not found.",
    )
    if expected is not None:
        check(
            bool(home_id) and home_id == expected,
            f"Expected Home action {expected} has the branded Home external id.",
            f"Expected Home action {expected}, but the branded Home external id is {home_id or 'missing'}.",
        )

    users = search("res.users", [], ["id", "active", "share", "action_id"])
    branded, legacy, custom, missing = [], [], [], []
    for user in users:
        current = action_id(user["action_id"])
        if home_id and current == home_id:
            branded.append(user["id"])
        elif legacy_id and current == legacy_id:
            legacy.append(user["id"])
        elif current:
            custom.append(user["id"])
        elif user["active"] and not user["share"] and user["id"] != 1:
            missing.append(user["id"])

    check(
        bool(branded) and not legacy,
        f"{len(branded)} users use erpforge_entra_sso.action_branded_home; none use the old Home.",
        f"Users using branded Home: {len(branded)}. User ids still using the old Home: {legacy}.",
    )
    print(f"INFO: {len(custom)} users have another Home action, which will be kept.")
    if missing:
        print(f"INFO: Active internal users without a Home action: {missing}.")

    params = search("ir.config_parameter", [("key", "=", MAPPING_KEY)], ["value"])
    try:
        mapping = json.loads(params[0]["value"]) if params else None
    except (TypeError, ValueError):
        mapping = None
    valid = (
        isinstance(mapping, dict)
        and isinstance(mapping.get("action_id"), int)
        and not isinstance(mapping.get("action_id"), bool)
        and mapping["action_id"] > 0
        and all(isinstance(mapping.get(key), str) for key in ("path", "xml_id", "tag"))
        and bool(mapping["xml_id"])
        and bool(mapping["tag"])
    )
    check(valid, "The old Home redirect mapping is saved.", "The old Home redirect mapping is missing or invalid.")
    if valid and legacy_id:
        old = search("ir.actions.client", [("id", "=", legacy_id)], ["id", "path", "tag"])
        current = {
            "action_id": legacy_id,
            "path": (old[0]["path"] or "") if old else "",
            "xml_id": ".".join(LEGACY_XMLID),
            "tag": old[0]["tag"] if old else "",
        }
        check(
            bool(old) and mapping == current,
            "The saved redirect mapping matches the installed old Home action.",
            "The saved redirect mapping does not match the installed old Home action.",
        )

    print("PASS" if not failures else "NOT READY")
    return 1 if failures else 0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--expected-home-action",
        type=int,
        help="Numeric Home action expected on this site. Optional; the external id is always checked.",
    )
    args = parser.parse_args()
    url = os.environ.get("ODOO_URL", "").rstrip("/")
    db = os.environ.get("ODOO_DB", "")
    key = os.environ.get("ODOO_API_KEY", "")
    parsed = urlparse(url)
    if not (url and db and key):
        parser.error("Set ODOO_URL, ODOO_DB and ODOO_API_KEY.")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        parser.error("ODOO_URL must use HTTPS, except for localhost.")

    opener = urllib.request.build_opener(NoRedirect())

    def call(model, method, data):
        if method != "search_read":
            raise ValueError("Only read operations are allowed.")
        request = urllib.request.Request(
            f"{url}/json/2/{model}/{method}",
            data=json.dumps(data).encode(),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "X-Odoo-Database": db,
            },
            method="POST",
        )
        with opener.open(request, timeout=30) as response:
            return json.load(response)

    try:
        return run(call, args.expected_home_action)
    except urllib.error.HTTPError as error:
        print(f"ERROR: Odoo returned HTTP {error.code}.", file=sys.stderr)
        return 2
    except (urllib.error.URLError, ValueError, KeyError, TypeError) as error:
        print(f"ERROR: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
