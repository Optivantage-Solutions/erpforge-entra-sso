# SPDX-License-Identifier: Apache-2.0
"""Tests for the optional branded sign-in headline."""

from __future__ import annotations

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
import lib.config


@pytest.fixture
def model(monkeypatch):
    class ValidationError(Exception):
        pass

    def field(string=None, **kwargs):
        return types.SimpleNamespace(string=string, **kwargs)

    def decorator(*args, **kwargs):
        return lambda fn: fn

    odoo = types.ModuleType("odoo")
    odoo._ = lambda text: text
    odoo.api = types.SimpleNamespace(constrains=decorator)
    odoo.fields = types.SimpleNamespace(Boolean=field, Char=field, Image=field, Text=field)
    odoo.models = types.SimpleNamespace(Model=object, TransientModel=object)
    exceptions = types.ModuleType("odoo.exceptions")
    exceptions.ValidationError = ValidationError

    package = types.ModuleType("_headline_test_addon")
    package.__path__ = [str(ADDON_ROOT)]
    models = types.ModuleType("_headline_test_addon.models")
    models.__path__ = [str(ADDON_ROOT / "models")]
    package_lib = types.ModuleType("_headline_test_addon.lib")
    package_lib.__path__ = [str(ADDON_ROOT / "lib")]
    for name, module in {
        "odoo": odoo,
        "odoo.exceptions": exceptions,
        "_headline_test_addon": package,
        "_headline_test_addon.models": models,
        "_headline_test_addon.lib": package_lib,
        "_headline_test_addon.lib.branding": lib.branding,
        "_headline_test_addon.lib.config": lib.config,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "_headline_test_addon.models.res_company", raising=False)
    loaded = importlib.import_module("_headline_test_addon.models.res_company")
    yield loaded
    sys.modules.pop("_headline_test_addon.models.res_company", None)


class AccessDenied(Exception):
    pass


def company(model, admin=False, headline=False):
    class Company(model.ResCompany):
        id = 1
        name = "Example Legal Name"
        website = "https://example.com"
        uses_default_logo = True
        entra_login_logo = False

        def __init__(self):
            self.values = {
                "entra_login_display_name": "Example Company",
                "entra_login_welcome_headline": headline,
                "entra_login_description": False,
                "entra_login_homepage_url": False,
                "entra_login_support_contact": False,
                "entra_login_brand_color": False,
            }

        def ensure_one(self):
            return None

        def sudo(self):
            return self

        def __getattribute__(self, name):
            if name.startswith("entra_login_"):
                values = object.__getattribute__(self, "__dict__").get("values", {})
                if name in values:
                    return values[name]
            return object.__getattribute__(self, name)

        def __iter__(self):
            yield self


        def read(self, name):
            field = getattr(type(self), name)
            if getattr(field, "groups", None) == "base.group_system" and not admin:
                raise AccessDenied
            return self.values[name]

        def write(self, name, value):
            field = getattr(type(self), name)
            if getattr(field, "groups", None) == "base.group_system" and not admin:
                raise AccessDenied
            self.values[name] = value

    return Company()


@pytest.mark.parametrize("headline", [False, None, "", "   "])
def test_empty_headline_uses_default(model, headline):
    branding = company(model, headline=headline)._entra_login_branding()
    assert branding["welcome"] == "Welcome to Example Company"


def test_set_headline_changes_only_the_heading(model):
    branding = company(model, headline="  Welcome to your Example workspace  ")._entra_login_branding()
    assert branding["welcome"] == "Welcome to your Example workspace"
    assert branding["display_name"] == "Example Company"
    assert branding["logo_alt"] == "Example Company logo"


@pytest.mark.parametrize("operation", ["read", "write"])
def test_non_admin_cannot_access_headline(model, operation):
    name = "entra_login_welcome_headline"
    user = company(model)
    with pytest.raises(AccessDenied):
        if operation == "read":
            user.read(name)
        else:
            user.write(name, "Changed")

    admin = company(model, admin=True)
    if operation == "read":
        assert admin.read(name) is False
    else:
        admin.write(name, "Welcome aboard")
        assert admin._entra_login_branding()["welcome"] == "Welcome aboard"

    assert model.ResConfigSettings.entra_login_welcome_headline.groups == "base.group_system"
    root = ET.parse(ADDON_ROOT / "views" / "res_config_settings_views.xml").getroot()
    setting = next(n for n in root.iter("setting") if n.get("id") == name)
    assert setting.get("string") == "Welcome headline"
    assert setting.get("groups") == "base.group_system"


def test_headline_is_plain_text_and_limited(model):
    definition = model.ResCompany.entra_login_welcome_headline
    assert definition.size == 120

    value = "<b>Welcome</b> & hello"
    record = company(model, headline=value)
    branding = record._entra_login_branding()
    assert branding["welcome"] == value
    assert type(branding["welcome"]) is str

    root = ET.parse(ADDON_ROOT / "views" / "branded_login_templates.xml").getroot()
    outputs = [
        node
        for node in root.iter()
        if "branding['welcome']" in " ".join(node.attrib.values())
    ]
    assert len(outputs) == 2  # page title and heading
    for node in outputs:
        assert node.get("t-out") == "branding['welcome']"

    company(model, headline="x" * 120)._check_entra_login_welcome_headline()
    for bad in ("x" * 121, "Hello\nthere"):
        with pytest.raises(model.ValidationError):
            company(model, headline=bad)._check_entra_login_welcome_headline()
