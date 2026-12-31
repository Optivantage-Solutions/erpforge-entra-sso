# SPDX-License-Identifier: Apache-2.0
"""Tests for the welcome banner shown after sign-in."""

from __future__ import annotations

import ast
import importlib
import json
import os
import shutil
import subprocess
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


class FakeSession(dict):
    def __init__(self, uid=None):
        super().__init__(uid=uid)

    @property
    def uid(self):
        return self.get("uid")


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
    http.request = types.SimpleNamespace(session=FakeSession(uid=2))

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
            if name == "erpforge_entra_sso.action_branded_home":
                return None
            assert name == "base.main_company"
            return company

    loaded.ir_http.request.session = FakeSession(uid=uid)
    http = loaded.ir_http.IrHttp()
    http.env = Env()
    return http.session_info()


def test_home_welcome_is_on_by_default(loaded):
    definition = loaded.company.ResCompany.entra_show_home_welcome
    assert definition.string == "Show home-page welcome"
    assert definition.default is True
    company, _ = make_company(loaded)
    welcome = session(loaded, company)["erpforge_home_welcome"]
    assert welcome.pop("login_id") == loaded.ir_http.request.session[
        loaded.ir_http.LOGIN_MARKER
    ]
    assert welcome == {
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
    assert lib.branding.home_welcome("", "") == "Welcome to your workspace"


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
        "erpforge_entra_sso/static/src/js/branded_home.js",
        "erpforge_entra_sso/static/src/xml/branded_home.xml",
        "erpforge_entra_sso/static/src/css/branded_home.css",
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
    assert len(outputs) == 3
    assert all(node.get("t-out") == "this.entraHomeWelcome.text" for node in outputs)
    assert not any("t-raw" in node.attrib for node in root.iter())
    assert root.find(".//button").get("t-on-click.stop") == "this.dismissEntraHomeWelcome"

    css = (ADDON_ROOT / "static/src/css/home_welcome.css").read_text()
    assert "position: fixed" not in css
    assert "position: absolute" not in css
    assert "flex: 0 0 auto" in css
    assert "@media (max-width: 480px)" in css


def run_browser(steps, **options):
    node = shutil.which("node")
    if not node:
        if os.environ.get("CI"):
            pytest.fail("Node.js is required to execute the web client tests")
        pytest.skip("Node.js is required to execute the web client tests")
    result = subprocess.run(
        [
            node,
            str(ADDON_ROOT / "tests/home_welcome_runner.mjs"),
            str(ADDON_ROOT / "static/src/js/home_welcome.js"),
        ],
        input=json.dumps({"steps": steps, **options}),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


SHOWN = {"page": True, "menu": False}
HIDDEN = {"page": False, "menu": False}
MENU = {"page": False, "menu": True}
START = ["load", "login-1"]


@pytest.mark.parametrize("first", ["list", "form"])
def test_home_welcome_shown_on_first_screen_after_signin(first):
    result = run_browser([START, [first], ["repeat"], ["load", "login-1"], [first]])
    assert result["results"][1:] == [SHOWN, SHOWN, HIDDEN, SHOWN]


def test_home_welcome_shown_on_home_menu():
    result = run_browser([
        START, ["list"], ["form"],
        ["open"], ["close"],
        ["mobile-open"], ["mobile-close"],
        ["home"],
    ])
    assert result["results"][3:] == [MENU, HIDDEN, MENU, HIDDEN, SHOWN]


@pytest.mark.parametrize("later", ["list", "form"])
def test_home_welcome_hidden_on_later_screens(later):
    result = run_browser([
        START, ["list", 1], [later, 3],
        ["load", "login-1"], ["list", 1],
    ])
    assert result["results"][2:] == [HIDDEN, HIDDEN, HIDDEN]


@pytest.mark.parametrize("dismiss", ["dismiss", "dismiss-menu"])
def test_home_welcome_dismissal_remembered_for_session(dismiss):
    steps = [START, ["list"]]
    if dismiss == "dismiss-menu":
        steps.append(["open"])
    steps += [
        [dismiss], ["close"], ["form"], ["open"], ["close"],
        ["load", "login-1"], ["list"], ["open"],
    ]
    result = run_browser(steps)
    assert all(item == HIDDEN for item in result["results"][-6:])
    keys = list(result["storage"])
    assert len(keys) == 1
    assert keys[0].endswith(".example_db.2")
    assert json.loads(result["storage"][keys[0]])["dismissed"] is True

    # Other users and databases have independent session state.
    other_user = run_browser(
        [["load", "login-1", 3], ["list"]], storage=result["storage"]
    )
    other_db = run_browser(
        [["load", "login-1", 2, "other_db"], ["list"]], storage=result["storage"]
    )
    assert other_user["results"][-1] == SHOWN
    assert other_db["results"][-1] == SHOWN

    no_storage = run_browser(
        [START, ["list"], ["dismiss"], ["form"], ["open"]], noStorage=True
    )
    assert no_storage["results"][1:] == [SHOWN, HIDDEN, HIDDEN, HIDDEN]


def test_home_welcome_resets_on_new_signin(loaded):
    result = run_browser([
        START, ["list"], ["dismiss"], ["form"],
        ["load", "login-2"], ["list"],
    ])
    assert result["results"][2] == HIDDEN
    assert result["results"][-1] == SHOWN

    company, _ = make_company(loaded)
    first = session(loaded, company)["erpforge_home_welcome"]["login_id"]
    http = loaded.ir_http.IrHttp()
    http.env = types.SimpleNamespace(
        uid=2,
        user=types.SimpleNamespace(_is_internal=lambda: True),
        ref=lambda name, **kwargs: (
            company if name == "base.main_company" else None
        ),
    )
    assert http.session_info()["erpforge_home_welcome"]["login_id"] == first

    second = session(loaded, company)["erpforge_home_welcome"]["login_id"]
    assert second != first


def test_new_login_hook_replaces_welcome_session_marker(loaded):
    tree = ast.parse((ADDON_ROOT / "models/res_users.py").read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ResUsers")
    method = next(
        n for n in cls.body
        if isinstance(n, ast.FunctionDef) and n.name == "_after_session_login"
    )

    class Parent:
        def _after_session_login(self):
            return None

    namespace = {
        "Parent": Parent,
        "request": loaded.ir_http.request,
        "LOGIN_MARKER": loaded.ir_http.LOGIN_MARKER,
        "secrets": loaded.ir_http.secrets,
    }
    new_class = ast.ClassDef(
        name="Users", bases=[ast.Name(id="Parent", ctx=ast.Load())],
        keywords=[], body=[method], decorator_list=[],
    )
    module = ast.fix_missing_locations(ast.Module(body=[new_class], type_ignores=[]))
    exec(compile(module, "models/res_users.py", "exec"), namespace)  # noqa: S102
    company, _ = make_company(loaded)
    old = session(loaded, company)["erpforge_home_welcome"]["login_id"]
    namespace["Users"]()._after_session_login()
    current = loaded.ir_http.request.session[loaded.ir_http.LOGIN_MARKER]
    assert current and current != old
