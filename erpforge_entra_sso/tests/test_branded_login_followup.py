# SPDX-License-Identifier: Apache-2.0
"""Regression tests for branded sign-in fallbacks and the public logo route."""

from __future__ import annotations

import ast
import logging
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

ADDON_ROOT = Path(__file__).resolve().parents[1]
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from lib.branding import resolve_branding, safe_homepage_url
from lib.config import load_entra_config, login_in_allowlist
from lib.log_safety import redact_query_strings
from lib.oidc import sanitize_redirect_path


class FakeResponse:
    def __init__(self, body="", status=200, headers=None):
        self.body = body
        self.status_code = status
        self.headers = headers or {}


def controller(request):
    source = ast.parse((ADDON_ROOT / "controllers" / "main.py").read_text())
    body = [
        ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    ]
    for node in source.body:
        if isinstance(node, ast.FunctionDef) and node.name in {
            "_login_error_redirect",
            "_branding_company",
            "_branded_page_active",
            "_render_branded",
            "_signin_error_page",
        }:
            body.append(node)
        elif isinstance(node, ast.ClassDef) and node.name in {
            "EntraSSOHome",
            "EntraBrandingAssets",
        }:
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    item.decorator_list = []
            body.append(node)
    module = ast.fix_missing_locations(ast.Module(body=body, type_ignores=[]))

    def render(template, values):
        return FakeResponse({"template": template, **values})

    namespace = {
        "Home": object,
        "Controller": object,
        "request": request,
        "ensure_db": lambda: None,
        "re": re,
        "urlencode": urlencode,
        "Response": FakeResponse,
        "login_in_allowlist": login_in_allowlist,
        "sanitize_redirect_path": sanitize_redirect_path,
        "_logger": logging.getLogger(__name__),
        "redact_query_strings": redact_query_strings,
        "_": lambda text: text,
        "_ERROR_MESSAGES": {},
    }
    request.render = render
    exec(compile(module, "controllers/main.py", "exec"), namespace)  # noqa: S102
    return namespace


def make_request(*, method="GET", params=None, strict=True, sso=True, break_glass=False,
                 homepage="", website="https://example.com"):
    config = load_entra_config(
        env={},
        get_param=lambda key, default="": {
            "erpforge_entra_sso.sso_only": str(sso).lower(),
            "erpforge_entra_sso.sso_only_strict": str(strict).lower(),
            "erpforge_entra_sso.break_glass_enabled": str(break_glass).lower(),
        }.get(key, default),
    )
    users = SimpleNamespace(
        _entra_get_config=lambda **kw: config,
        _entra_password_totp_allowlist=lambda: frozenset({"service-account"}),
    )
    users.sudo = lambda: users

    company = SimpleNamespace(id=1)
    company._entra_login_branding = lambda: {
        **resolve_branding(
            display_name="Example Company",
            homepage_url=homepage,
            company_website=website,
        ),
        "company_id": 1,
    }
    company._entra_login_logo_bytes = lambda: (b"image", "image/png")
    company.exists = lambda: company

    empty = SimpleNamespace(exists=lambda: False)
    browsed = []

    def browse(company_id):
        browsed.append(company_id)
        return company if company_id == 1 else empty

    companies = SimpleNamespace(browse=browse)
    companies.sudo = lambda: companies

    class Env(dict):
        def ref(self, name, raise_if_not_found=False):
            company.sudo = lambda: company
            return company

    def redirect(url, code):
        response = FakeResponse(status=code, headers={"Location": url})
        return response

    request = SimpleNamespace(
        httprequest=SimpleNamespace(
            method=method,
            environ={"REMOTE_ADDR": "127.0.0.1"},
            url_root="https://erp.example.com/",
        ),
        params=params or {},
        session=SimpleNamespace(uid=None),
        env=Env({"res.users": users, "res.company": companies}),
        redirect=redirect,
        browsed=browsed,
    )
    return request


@pytest.mark.parametrize(
    "bad",
    [
        "https://[abc",
        "https://example.com:bad",
        "https://example.com:99999",
        "https://example.com\\@other.example",
        "https://example.com/\x00",
        "https://example.com/\x7f",
        "\thttps://example.com",
    ],
)
def test_malformed_homepage_falls_back_to_no_link(bad):
    assert safe_homepage_url(bad) == ""
    for fields in ({"homepage": bad, "website": ""}, {"website": bad},
                   {"homepage": bad, "website": bad}):
        namespace = controller(make_request(**fields))
        login = namespace["EntraSSOHome"]().web_login()
        error = namespace["_signin_error_page"]("generic", "test")
        assert login.status_code == 200
        assert error.status_code == 200
        assert login.body["branding"]["homepage"] == ""
        assert error.body["branding"]["homepage"] == ""


def test_malformed_custom_homepage_uses_valid_company_website():
    assert resolve_branding(
        homepage_url="https://[abc", company_website="https://example.com"
    )["homepage"] == "https://example.com"


@pytest.mark.parametrize(
    "company",
    [None, "", "abc", "-1", "-999", "0", "999", "²", "١", "1.0", "01",
     "2147483648", "99999999999999999999"],
)
def test_logo_route_returns_404_for_invalid_or_missing_company(company):
    request = make_request()
    response = controller(request)["EntraBrandingAssets"]().brand_logo(company=company)
    assert response.status_code == 404
    if company != "999":
        assert request.browsed == []


def test_logo_route_returns_logo_for_existing_company():
    response = controller(make_request())["EntraBrandingAssets"]().brand_logo(company="1")
    assert response.status_code == 200
    assert response.body == b"image"


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("method,name", [
    ("web_auth_signup", "/web/signup"),
    ("web_auth_reset_password", "/web/reset_password"),
])
def test_blocked_signup_and_reset_redirect_to_branded_page(strict, method, name):
    request = make_request(strict=strict)
    blocked = getattr(controller(request)["EntraSSOHome"](), method)()
    assert blocked.status_code == 303, name
    assert blocked.headers["Location"] == "/web/login?entra_error=password_disabled"
    request.params = {"entra_error": "password_disabled"}
    page = controller(request)["EntraSSOHome"]().web_login()
    assert page.body["template"] == "erpforge_entra_sso.branded_login"


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("params", [
    {},
    {"service": "1"},
    {"entra_error": "password_disabled"},
    {"service": "1", "entra_error": "password_disabled"},
])
def test_branded_page_for_service_and_error_parameters(strict, params):
    page = controller(make_request(strict=strict, params=params))["EntraSSOHome"]().web_login()
    assert page.body["template"] == "erpforge_entra_sso.branded_login"


def test_break_glass_recovery_still_uses_original_login_page():
    request = make_request(strict=False, break_glass=True, params={"service": "1"})
    namespace = controller(request)
    assert namespace["_branded_page_active"](
        request.env["res.users"]._entra_get_config()
    ) is False


def test_strict_post_with_service_parameter_is_still_refused():
    request = make_request(method="POST", params={"service": "1", "login": "service-account"})
    response = controller(request)["EntraSSOHome"]().web_login()
    assert response.status_code == 303
    assert response.headers["Location"] == "/web/login?entra_error=password_disabled"
