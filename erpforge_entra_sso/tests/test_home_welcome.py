# SPDX-License-Identifier: Apache-2.0
"""Tests for the welcome banner shown after sign-in."""

from __future__ import annotations

import ast
import importlib
import sys
import types
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ADDON_ROOT = Path(__file__).resolve().parents[1]
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

import lib.branding


class AccessError(Exception):
    pass


@pytest.fixture
def loaded(monkeypatch):
    def field(string=None, **kwargs):
        return types.SimpleNamespace(string=string, **kwargs)

    def decorator(*args, **kwargs):
        return lambda fn: fn

    class BaseHttp:
        def session_info(self):
            return {"uid": self.env.uid}

    odoo = types.ModuleType("odoo")
    odoo._ = lambda text: text
    odoo.api = types.SimpleNamespace(constrains=decorator)
    odoo.fields = types.SimpleNamespace(
        Boolean=field, Char=field, Image=field, Text=field
    )

    class ModelMeta(type):
        def __new__(meta, name, bases, attrs):
            if attrs.get("_inherit") == "ir.http":
                bases = (BaseHttp,)
            return super().__new__(meta, name, bases, attrs)

    odoo.models = types.SimpleNamespace(
        Model=object,
        TransientModel=object,
        AbstractModel=ModelMeta("AbstractModel", (), {}),
    )
    exceptions = types.ModuleType("odoo.exceptions")
    exceptions.ValidationError = ValueError
    http = types.ModuleType("odoo.http")
    http.request = types.SimpleNamespace(session=types.SimpleNamespace(uid=2))

    package = types.ModuleType("_home_test_addon")
    package.__path__ = [str(ADDON_ROOT)]
    models = types.ModuleType("_home_test_addon.models")
    models.__path__ = [str(ADDON_ROOT / "models")]
    for name, module in {
        "odoo": odoo,
        "odoo.exceptions": exceptions,
        "odoo.http": http,
        "_home_test_addon": package,
        "_home_test_addon.models": models,
        "_home_test_addon.lib": importlib.import_module("lib"),
        "_home_test_addon.lib.branding": lib.branding,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    for name in ("res_company", "ir_http"):
        sys.modules.pop(f"_home_test_addon.models.{name}", None)
    company = importlib.import_module("_home_test_addon.models.res_company")
    ir_http = importlib.import_module("_home_test_addon.models.ir_http")
    yield types.SimpleNamespace(company=company, ir_http=ir_http)
    for name in ("res_company", "ir_http"):
        sys.modules.pop(f"_home_test_addon.models.{name}", None)


def make_company(loaded, **overrides):
    values = {
        "entra_login_display_name": "Example Company",
        "entra_login_brand_color": "#1e3a8a",
        "entra_show_home_welcome": loaded.company.ResCompany.entra_show_home_welcome.default,
    }
    values.update(overrides)

    class Company:
        id = 1
        name = "Example Legal Name"

        def ensure_one(self):
            return None

        def sudo(self):
            return self

        def __getattr__(self, name):
            return values[name]

        def write_as(self, name, value, *, admin):
            definition = getattr(loaded.company.ResCompany, name)
            if getattr(definition, "groups", None) == "base.group_system" and not admin:
                raise AccessError(name)
            values[name] = value

        _entra_home_welcome = loaded.company.ResCompany._entra_home_welcome

    return Company(), values


def session(loaded, company, *, uid=2, internal=True):
    user = types.SimpleNamespace(_is_internal=lambda: internal)

    class Env:
        def __init__(self):
            self.uid = uid
            self.user = user

        def ref(self, name, raise_if_not_found=False):
            assert name == "base.main_company"
            return company

    loaded.ir_http.request.session = types.SimpleNamespace(uid=uid)
    http = loaded.ir_http.IrHttp()
    http.env = Env()
    return http.session_info()


def test_home_welcome_is_on_by_default(loaded):
    definition = loaded.company.ResCompany.entra_show_home_welcome
    assert definition.string == "Show home-page welcome"
    assert definition.default is True
    company, _ = make_company(loaded)
    assert session(loaded, company)["erpforge_home_welcome"] == {
        "company_id": 1,
        "text": "Welcome to your Example Company workspace",
        "color": "#1e3a8a",
    }


def test_admin_can_turn_home_welcome_off(loaded):
    company, _ = make_company(loaded)
    company.write_as("entra_show_home_welcome", False, admin=True)
    assert "erpforge_home_welcome" not in session(loaded, company)
    company.write_as("entra_show_home_welcome", True, admin=True)
    assert "erpforge_home_welcome" in session(loaded, company)


def test_non_admin_cannot_change_home_welcome(loaded):
    company, values = make_company(loaded)
    for model in (loaded.company.ResCompany, loaded.company.ResConfigSettings):
        assert model.entra_show_home_welcome.groups == "base.group_system"
    assert (
        loaded.company.ResConfigSettings.entra_show_home_welcome.related
        == "company_id.entra_show_home_welcome"
    )
    with pytest.raises(AccessError):
        company.write_as("entra_show_home_welcome", False, admin=False)
    assert values["entra_show_home_welcome"] is True

    root = ET.parse(ADDON_ROOT / "views/res_config_settings_views.xml").getroot()
    setting = next(
        node for node in root.iter("setting") if node.get("id") == "entra_show_home_welcome"
    )
    assert setting.get("string") == "Show home-page welcome"
    assert setting.get("groups") == "base.group_system"
    assert setting.find("field").get("groups") == "base.group_system"


@pytest.mark.parametrize("display_name", [False, None, "", "   "])
def test_home_welcome_falls_back_to_company_name(loaded, display_name):
    company, _ = make_company(loaded, entra_login_display_name=display_name)
    assert company._entra_home_welcome()["text"] == (
        "Welcome to your Example Legal Name workspace"
    )
    assert lib.branding.home_welcome("", "") == "Welcome to your your workspace workspace"


def test_home_welcome_is_independent_of_signin_headline():
    branding = lib.branding.resolve_branding(
        display_name="Example Company", welcome_headline="Custom sign-in heading"
    )
    assert branding["welcome"] == "Custom sign-in heading"
    assert lib.branding.resolve_branding(display_name="Example Company")["welcome"] == (
        "Welcome to Example Company"
    )
    assert lib.branding.home_welcome("Example Company") == (
        "Welcome to your Example Company workspace"
    )


@pytest.mark.parametrize("color,expected", [
    (False, ""),
    ("#ABC", "#aabbcc"),
    ("red;position:fixed", ""),
])
def test_home_welcome_uses_only_valid_brand_color(loaded, color, expected):
    company, _ = make_company(loaded, entra_login_brand_color=color)
    assert company._entra_home_welcome()["color"] == expected


def test_home_welcome_only_sent_to_signed_in_internal_users(loaded):
    company, _ = make_company(loaded)
    assert "erpforge_home_welcome" not in session(loaded, company, uid=None)
    assert "erpforge_home_welcome" not in session(loaded, company, internal=False)


def test_home_welcome_assets_are_loaded_in_community_backend():
    manifest = ast.literal_eval((ADDON_ROOT / "__manifest__.py").read_text())
    assert manifest["depends"] == ["base", "web", "auth_signup"]
    assets = manifest["assets"]["web.assets_backend"]
    assert set(assets) == {
        "erpforge_entra_sso/static/src/js/home_welcome.js",
        "erpforge_entra_sso/static/src/xml/home_welcome.xml",
        "erpforge_entra_sso/static/src/css/home_welcome.css",
    }
    for asset in assets:
        assert (ADDON_ROOT.parent / asset).is_file()
    js = (ADDON_ROOT / "static/src/js/home_welcome.js").read_text()
    assert 'from "@web/webclient/webclient"' in js
    assert "web_enterprise" not in js
    assert "innerHTML" not in js


def test_home_welcome_name_is_escaped_and_banner_is_in_page_flow(loaded):
    value = '<img src=x onerror="alert(1)"> & Example'
    company, _ = make_company(loaded, entra_login_display_name=value)
    text = company._entra_home_welcome()["text"]
    assert type(text) is str
    assert text == f"Welcome to your {value} workspace"

    root = ET.parse(ADDON_ROOT / "static/src/xml/home_welcome.xml").getroot()
    template = root.find("t")
    assert template.get("t-inherit") == "web.WebClient"
    assert template.get("t-inherit-mode") == "extension"
    xpath = template.find("xpath")
    assert xpath.get("expr") == "//ActionContainer"
    assert xpath.get("position") == "before"
    outputs = [node for node in root.iter() if "t-out" in node.attrib or "t-raw" in node.attrib]
    assert len(outputs) == 1
    assert outputs[0].get("t-out") == "this.entraHomeWelcome.text"
    assert not any("t-raw" in node.attrib for node in root.iter())
    assert root.find(".//button").get("t-on-click") == "this.dismissEntraHomeWelcome"

    css = (ADDON_ROOT / "static/src/css/home_welcome.css").read_text()
    assert "position: fixed" not in css
    assert "position: absolute" not in css
    assert "flex: 0 0 auto" in css
    assert "@media (max-width: 480px)" in css
