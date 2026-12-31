# SPDX-License-Identifier: Apache-2.0
"""Tests for the standard branded home and its default assignment."""

from __future__ import annotations

import ast
import copy
import html
import importlib
import json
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


class Action:
    def __init__(self, id=False, name="", tag=""):
        self.id = id
        self.name = name
        self.tag = tag
        self._name = "ir.actions.client"

    def __bool__(self):
        return bool(self.id)

    def sudo(self):
        return self


EMPTY = Action()


class Records:
    def __init__(self):
        self.items = []
        self.env = None

    def bind(self, env, items=None):
        result = type(self)()
        result.env = env
        result.items = list(self.items if items is None else items)
        return result

    def __iter__(self):
        return iter(self.items)

    def __bool__(self):
        return bool(self.items)

    def sudo(self):
        return self

    def with_context(self, **kwargs):
        return self

    def filtered(self, predicate):
        return self.bind(self.env, [item for item in self if predicate(item)])


class User:
    def __init__(self, env, id, action=EMPTY, internal=True):
        self.env = env
        self.id = id
        self.action_id = action
        self.internal = internal
        self.name = "Example Person"

    def _is_internal(self):
        return self.internal

    def has_group(self, group):
        return group == "base.group_system" and self.env.admin


class BaseUsers(Records):
    def search(self, domain):
        def value(user, field):
            current = getattr(user, field)
            return current.id if isinstance(current, Action) else current

        def evaluate(user, iterator):
            term = next(iterator)
            if term == "|":
                left = evaluate(user, iterator)
                right = evaluate(user, iterator)
                return left or right
            field, operator, expected = term
            assert operator == "="
            return value(user, field) == expected

        return self.bind(self.env, [u for u in self.items if evaluate(u, iter(domain))])

    def create(self, vals_list):
        created = []
        for vals in vals_list:
            env = self.env
            user = User(
                env,
                max(u.id for u in env.users) + 1,
                env.actions[vals["action_id"]] if vals.get("action_id") else EMPTY,
                vals.get("internal", True),
            )
            env.users.append(user)
            created.append(user)
        return self.bind(self.env, created)

    def write(self, vals):
        for user in self:
            if "action_id" in vals:
                user.action_id = self.env.actions.get(vals["action_id"], EMPTY)
            if "group_ids" in vals:
                user.internal = vals["group_ids"]
        return True


class BaseCompany(Records):
    def write(self, vals):
        for company in self:
            for key, value in vals.items():
                setattr(company, key, value)
        return True


class Company:
    id = 1
    name = "Example Legal Name"
    entra_login_display_name = "Example Company"
    entra_login_brand_color = "#1E3A8A"

    entra_home_greeting = ""
    entra_home_subtitle = ""
    entra_home_hosting_provider = ""
    entra_home_hosting_url = ""
    entra_home_hosting_text = ""

    def __init__(self):
        self.entra_branded_home = True

    def sudo(self):
        return self

    def __getitem__(self, key):
        return getattr(self, key)

    def write(self, vals):
        for key, value in vals.items():
            setattr(self, key, value)


class ConfigParams:
    def __init__(self):
        self.values = {}

    def sudo(self):
        return self

    def get_str(self, key, default=""):
        return self.values.get(key, default)

    def set_str(self, key, value):
        self.values[key] = value


class Env:
    def __init__(self, module):
        self.home = Action(90, "Home", "erpforge_entra_sso.branded_home")
        self.custom = Action(10, "Contacts")
        self.other_home = Action(11, "Home", "example.custom_home")
        self.legacy = Action(93, "Home", "optivantage_home.home")
        self.actions = {a.id: a for a in (self.home, self.custom, self.other_home, self.legacy)}
        self.company = Company()
        self.admin = True
        self.su = False
        self.users = []
        self.user = User(self, 1)
        self.users.append(self.user)
        self.refs = {
            "base.main_company": self.company,
            module.HOME_ACTION: self.home,
        }
        self.models = {
            "res.users": module.ResUsers().bind(self, self.users),
            "res.company": module.ResCompany().bind(self, [self.company]),
            "ir.ui.menu": self,
        }

    def __getitem__(self, name):
        model = self.models[name]
        if isinstance(model, Records) and name == "res.users":
            return model.bind(self, self.users)
        return model

    def ref(self, name, raise_if_not_found=False):
        return self.refs.get(name)

    def add_user(self, action=EMPTY, internal=True):
        user = User(self, max(u.id for u in self.users) + 1, action, internal)
        self.users.append(user)
        return user

    def load_web_menus(self, debug):
        apps = [(1, "Discuss"), (2, "Contacts")]
        if self.admin:
            apps.append((3, "Settings"))
        for xmlid in ("optivantage_home.action_home", "erpforge_entra_sso.action_branded_home"):
            if xmlid in self.refs and xmlid == "optivantage_home.action_home":
                apps.append((4, "Home"))
        menus = {"root": {"children": [i for i, _ in apps]}}
        for i, name in apps:
            action = self.legacy if i == 4 else Action(100 + i, name)
            menus[i] = {
                "id": i,
                "name": name,
                "actionID": action.id,
                "actionModel": "ir.actions.client" if i == 4 else "ir.actions.act_window",
                "actionPath": False,
                "webIconData": f"/example/icon-{i}.png",
            }
        return menus


def with_companies(env, module):
    class SettingsCompany(module.ResCompany):
        def __getattr__(self, name):
            if name == "entra_branded_home":
                return self.items[0].entra_branded_home
            raise AttributeError(name)

        def flush_recordset(self, fields):
            return None

    return SettingsCompany().bind(env, [env.company])


@pytest.fixture
def home(monkeypatch):
    def field(string=None, **kwargs):
        return types.SimpleNamespace(string=string, **kwargs)

    def passthrough(fn):
        return fn


    class Base(Records):
        pass

    class Meta(type):
        def __new__(meta, name, bases, attrs):
            parent = {"res.users": BaseUsers, "res.company": BaseCompany}.get(attrs.get("_inherit"))
            if parent:
                bases = (parent,)
            return super().__new__(meta, name, bases, attrs)

    model = Meta("Model", (Base,), {})
    odoo = types.ModuleType("odoo")
    odoo._ = lambda text: text
    odoo.api = types.SimpleNamespace(
        model=passthrough, model_create_multi=passthrough, constrains=lambda *args: passthrough
    )
    odoo.fields = types.SimpleNamespace(Boolean=field, Char=field)
    odoo.models = types.SimpleNamespace(Model=model, TransientModel=object)
    exceptions = types.ModuleType("odoo.exceptions")
    exceptions.AccessError = AccessError
    exceptions.ValidationError = type("ValidationError", (Exception,), {})
    http = types.ModuleType("odoo.http")
    http.request = None
    package = types.ModuleType("_branded_home_tests")
    package.__path__ = [str(ADDON_ROOT)]
    models = types.ModuleType("_branded_home_tests.models")
    models.__path__ = [str(ADDON_ROOT / "models")]
    for name, value in {
        "odoo": odoo,
        "odoo.exceptions": exceptions,
        "odoo.http": http,
        "_branded_home_tests": package,
        "_branded_home_tests.models": models,
        "_branded_home_tests.lib": importlib.import_module("lib"),
        "_branded_home_tests.lib.branding": lib.branding,
    }.items():
        monkeypatch.setitem(sys.modules, name, value)
    key = "_branded_home_tests.models.branded_home"
    sys.modules.pop(key, None)
    module = importlib.import_module(key)
    env = Env(module)
    env.models["res.company"] = with_companies(env, module)
    yield types.SimpleNamespace(env=env, module=module, users=lambda: env["res.users"])
    sys.modules.pop(key, None)


def set_enabled(home, enabled):
    home.env["res.company"].write({"entra_branded_home": enabled})


def test_home_action_is_set_for_internal_users_with_empty_action(home):
    env = home.env
    empty = env.add_user()
    portal = env.add_user(internal=False)
    home.users()._entra_setup_branded_home()
    assert empty.action_id is env.home
    assert not portal.action_id


@pytest.mark.parametrize("choice", ["custom", "other_home"])
def test_existing_user_home_action_is_preserved(home, choice):
    env = home.env
    chosen = getattr(env, choice)
    user = env.add_user(chosen)
    home.users()._entra_setup_branded_home()
    set_enabled(home, False)
    assert user.action_id is chosen
    set_enabled(home, True)
    assert user.action_id is chosen


def test_default_template_and_new_users_receive_home(home):
    env = home.env
    template = env.add_user(internal=False)
    env.refs["base.default_user"] = template
    home.users()._entra_setup_branded_home()
    assert template.action_id is env.home

    created = list(
        home.users().create([
            {"name": "New employee"},
            {"name": "Chosen", "action_id": env.custom.id},
            {"name": "Portal", "internal": False},
        ])
    )
    assert [u.action_id.id for u in created] == [env.home.id, env.custom.id, False]
    promoted = created[2]
    home.users().bind(env, [promoted]).write({"group_ids": True})
    assert promoted.action_id is env.home


def test_custom_default_template_is_preserved_and_missing_template_is_supported(home):
    env = home.env
    home.users()._entra_setup_branded_home()  # Odoo 20 no longer creates this template.
    template = env.add_user(env.custom)
    env.refs["base.default_user"] = template
    home.users()._entra_setup_branded_home()
    assert template.action_id is env.custom


def test_only_exact_earlier_default_home_is_replaced(home):
    env = home.env
    env.refs[home.module.LEGACY_HOME_ACTION] = env.legacy
    legacy = env.add_user(env.legacy)
    same_name = env.add_user(env.other_home)
    custom = env.add_user(env.custom)
    portal = env.add_user(env.legacy, internal=False)
    home.users()._entra_setup_branded_home()
    assert legacy.action_id is env.home
    assert same_name.action_id is env.other_home
    assert custom.action_id is env.custom
    assert portal.action_id is env.legacy

    set_enabled(home, False)
    assert legacy.action_id is env.legacy
    assert same_name.action_id is env.other_home
    set_enabled(home, True)
    assert legacy.action_id is env.home


def test_changed_legacy_action_is_not_treated_as_default(home):
    env = home.env
    env.refs[home.module.LEGACY_HOME_ACTION] = env.legacy
    env.legacy.tag = "example.changed"
    user = env.add_user(env.legacy)
    home.users()._entra_setup_branded_home()
    assert user.action_id is env.legacy


def test_home_tiles_respect_access_rights_and_use_company_branding(home):
    env = home.env
    assert [a["name"] for a in home.users().entra_get_branded_home()["apps"]] == [
        "Discuss", "Contacts", "Settings",
    ]
    env.admin = False
    env.refs[home.module.LEGACY_HOME_ACTION] = env.legacy
    data = home.users().entra_get_branded_home()
    assert [a["name"] for a in data["apps"]] == ["Discuss", "Contacts"]
    assert [a["icon"] for a in data["apps"]] == [
        "/example/icon-1.png", "/example/icon-2.png",
    ]
    assert data["name"] == "Example Company"
    assert data["color"] == "#1e3a8a"
    assert data["logo"] == "/erpforge_entra_sso/home/logo"

    env.company.entra_login_display_name = ""
    env.company.entra_login_brand_color = "invalid;position:fixed"
    fallback = home.users().entra_get_branded_home()
    assert fallback["name"] == "Example Legal Name"
    assert fallback["color"] == lib.branding.DEFAULT_BRAND_COLOR

    env.user.internal = False
    with pytest.raises(AccessError):
        home.users().entra_get_branded_home()


def test_admin_setting_turns_branded_home_off_and_on(home):
    env = home.env
    module = home.module
    for model in (module.ResCompany, module.ResConfigSettings):
        assert model.entra_branded_home.groups == "base.group_system"
    assert module.ResCompany.entra_branded_home.default is True
    assert module.ResConfigSettings.entra_branded_home.related == (
        "company_id.entra_branded_home"
    )
    root = ET.parse(ADDON_ROOT / "views/res_config_settings_views.xml").getroot()
    setting = next(n for n in root.iter("setting") if n.get("id") == "entra_branded_home")
    assert setting.get("groups") == "base.group_system"
    assert setting.find("field").get("groups") == "base.group_system"

    user = env.add_user()
    custom = env.add_user(env.custom)
    home.users()._entra_setup_branded_home()
    env.admin = False
    with pytest.raises(AccessError):
        set_enabled(home, False)
    assert env.company.entra_branded_home
    env.admin = True

    set_enabled(home, False)
    assert not user.action_id
    assert custom.action_id is env.custom
    assert home.users().entra_get_branded_home() == {"enabled": False, "apps": []}
    home.users()._entra_setup_branded_home()
    new = next(iter(home.users().create([{"name": "New employee"}])))
    assert not user.action_id and not new.action_id

    set_enabled(home, True)
    assert user.action_id is env.home
    assert new.action_id is env.home
    assert custom.action_id is env.custom


def test_branded_home_data_runs_on_install_and_upgrade():
    root = ET.parse(ADDON_ROOT / "views/branded_home.xml").getroot()
    record = root.find("record")
    assert root.get("noupdate") is None
    assert record.get("model") == "ir.actions.client"
    assert record.find("field[@name='tag']").text == "erpforge_entra_sso.branded_home"
    assert root.find("function").attrib == {
        "model": "res.users", "name": "_entra_setup_branded_home",
    }
    manifest = ast.literal_eval((ADDON_ROOT / "__manifest__.py").read_text())
    assert "views/branded_home.xml" in manifest["data"]
    template = ET.parse(ADDON_ROOT / "static/src/xml/branded_home.xml").getroot()
    assert not any("t-raw" in node.attrib for node in template.iter())
    assert len(list(template.iter("t"))) > 0
    links = [
        node for node in template.iter()
        if "o_erpforge_home_link" in (node.get("class") or "")
    ]
    assert len(links) == 2


@pytest.mark.parametrize(
    ("display_name", "company_name", "expected_name", "expected_text"),
    [
        (
            "Example Friendly Name",
            "Example Legal Company LLC",
            "Example Friendly Name",
            "Your Example Friendly Name workspace is ready. Choose an app to get started.",
        ),
        (
            "",
            "Example Legal Company LLC",
            "Example Legal Company LLC",
            "Your Example Legal Company LLC workspace is ready. Choose an app to get started.",
        ),
        (
            "   ",
            "Example Legal Company LLC",
            "Example Legal Company LLC",
            "Your Example Legal Company LLC workspace is ready. Choose an app to get started.",
        ),
        (
            "",
            "",
            "",
            "Your workspace is ready. Choose an app to get started.",
        ),
    ],
)
def test_home_text_uses_display_name_then_company_name(
    home, display_name, company_name, expected_name, expected_text
):
    home.env.company.entra_login_display_name = display_name
    home.env.company.name = company_name
    data = home.users().entra_get_branded_home()
    assert data["name"] == expected_name
    assert data["subtitle"] == expected_text
    if display_name.strip():
        assert company_name not in repr(data)
    template = ET.parse(ADDON_ROOT / "static/src/xml/branded_home.xml").getroot()
    outputs = {node.get("t-out") for node in template.iter() if node.get("t-out")}
    assert "this.state.data.name" in outputs
    assert "this.state.data.subtitle" in outputs


def test_welcome_banner_is_completely_removed():
    manifest = ast.literal_eval((ADDON_ROOT / "__manifest__.py").read_text())
    assert manifest["assets"]["web.assets_backend"] == [
        "erpforge_entra_sso/static/src/js/branded_home.js",
        "erpforge_entra_sso/static/src/xml/branded_home.xml",
        "erpforge_entra_sso/static/src/css/branded_home.css",
    ]
    for asset in manifest["assets"]["web.assets_backend"]:
        assert (ADDON_ROOT.parent / asset).is_file()
    assert not list((ADDON_ROOT / "static").rglob("*home_welcome*"))
    for directory in ("models", "views", "controllers", "lib"):
        for path in (ADDON_ROOT / directory).rglob("*"):
            if path.suffix not in (".py", ".xml"):
                continue
            source = path.read_text()
            if path.name not in ("branded_home.py", "ir_http.py"):
                assert "entra_show_home_welcome" not in source, path
                assert "home_welcome" not in source, path
    data = ET.parse(ADDON_ROOT / "views/branded_home.xml").getroot()
    assert any(
        node.get("name") == "_entra_remove_obsolete_welcome_banner"
        for node in data.iter("function")
    )
    template = ET.parse(ADDON_ROOT / "static/src/xml/branded_home.xml").getroot()
    assert not any(node.get("t-inherit") == "web.WebClient" for node in template.iter())


def rendered_template(template_id, name):
    root = ET.parse(ADDON_ROOT / "views/branded_login_templates.xml").getroot()
    template = next(node for node in root.iter("template") if node.get("id") == template_id)

    def render(node):
        parts = [html.escape(node.text or "")]
        expression = node.get("t-out")
        if expression:
            key = expression.split("'")[1]
            values = lib.branding.resolve_branding(display_name=name, homepage_url="https://example.com")
            parts.append(html.escape(str(values[key])))
        for child in node:
            parts.append(render(child))
            parts.append(html.escape(child.tail or ""))
        return "".join(parts)

    return " ".join(html.unescape(render(copy.deepcopy(template))).split())


@pytest.mark.parametrize("name", ["Example Company", "Example Solutions"])
@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("branded_login", "Not an employee? Visit the {name} website"),
        ("branded_signin_error", "you can visit the {name} website."),
    ],
)
def test_website_links_use_wording_without_possessives(template, expected, name):
    text = rendered_template(template, name)
    assert expected.format(name=name) in text
    assert name + "'s" not in text
    assert name + "’s" not in text


def test_no_sign_in_template_appends_a_possessive_to_the_name():
    for path in (ADDON_ROOT / "views").glob("*.xml"):
        root = ET.parse(path).getroot()
        for node in root.iter():
            expression = node.get("t-out") or node.get("t-esc") or ""
            if "branding['display_name']" in expression:
                tail = (node.tail or "").lstrip()
                assert not tail.startswith(("'", "’")), path

@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
@pytest.mark.parametrize("state", ["enabled", "disabled", "no_legacy", "uninstalled", "reused_id"])
def test_earlier_home_actions_redirect_independently_of_module_order(state):
    source = (ADDON_ROOT / "static/src/js/branded_home.js").read_text()
    redirect = source[source.index("// Redirect the earlier home page"):]
    sessions = {
        "enabled": {"action_id": 90, "legacy_action_id": 93, "legacy_path": "home"},
        "disabled": None,
        "no_legacy": {"action_id": 90},
        "uninstalled": {
            "action_id": 90,
            "legacy_action_id": 93,
            "legacy_path": "home",
            "legacy_aliases": ["optivantage_home.action_home", "optivantage_home.home"],
            "legacy_tag": "optivantage_home.home",
            "legacy_installed": False,
            "legacy_saved": True,
        },
        "reused_id": {
            "action_id": 90,
            "legacy_action_id": False,
            "legacy_path": "home",
            "legacy_aliases": ["optivantage_home.action_home", "optivantage_home.home"],
            "legacy_tag": "optivantage_home.home",
            "legacy_installed": False,
            "legacy_saved": True,
        },
    }
    runner = """const assert = require("node:assert/strict");
const vm = require("node:vm");
const data = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
function patch(object, extension) {
  for (const [key, descriptor] of Object.entries(Object.getOwnPropertyDescriptors(extension))) {
    const original = Object.getOwnPropertyDescriptor(object, key);
    const skeleton = Object.create(Object.getPrototypeOf(object));
    if (original) Object.defineProperty(skeleton, key, original);
    Object.setPrototypeOf(extension, skeleton);
    Object.defineProperty(object, key, descriptor);
  }
}
let setups = 0;
class ActionPlugin {
  setup() {
    setups++;
    this.doAction = (action, options) => {
      const result = { action, options };
      calls.push(result);
      return result;
    };
    this.loadState = async (state = router.current) => ({ state });
  }
}
const home = data.home;
const calls = [];
const router = {
  current: { action: "home" },
  stateToUrl(state) { return "/odoo/" + state.action; },
};
const replacements = [];
const browser = {
  history: {
    replaceState(state, title, url) { replacements.push(url); },
  },
};
const rpc = async (url, params) => {
  assert.equal(params.method, "entra_get_legacy_home_redirects");
  return home;
};
vm.runInNewContext(data.source, { home, patch, ActionPlugin, Boolean, router, browser, String, rpc, Promise });
const plugin = new ActionPlugin();
plugin.setup();
assert.equal(setups, 1);
(async () => {
for (const request of [
  93, "optivantage_home.action_home", "optivantage_home.home", "home",
  { type: "ir.actions.client", id: 93 },
]) {
  const options = { clearBreadcrumbs: true, onActionReady() {}, newStack: [] };
  const result = await plugin.doAction(request, options);
  const numeric = request === 93 || (typeof request === "object" && request !== null);
  assert.equal(result.action, data.enabled && !(data.reused && numeric) ? 90 : request);
}
const other = { clearBreadcrumbs: false };
assert.equal(plugin.doAction(10, other).action, 10);
assert.equal(plugin.doAction(10, other).options, other);
const windowAction = { type: "ir.actions.act_window", id: 93 };
assert.equal(plugin.doAction(windowAction).action, windowAction);

  calls.length = 0;
  const legacyRoutes = [
    "home", 93, "93", "optivantage_home.action_home", "optivantage_home.home",
    "action-93", "action-optivantage_home.action_home", "action-optivantage_home.home",
  ];
  for (const action of legacyRoutes) {
    for (const state of [{ action }, { actionStack: [{ action }] }]) {
      const result = await plugin.loadState(state);
      const reused = data.reused && ["93", "action-93"].includes(String(action));
      if (reused) {
        assert.equal(result.state, state);
      } else if (data.enabled) {
        assert.equal(result, true);
        assert.equal(calls.at(-1).action, 90);
        assert.equal(calls.at(-1).options.replace, true);
        assert.equal(calls.at(-1).options.clearBreadcrumbs, true);
      } else {
        assert.equal(result.state, state);
        assert.equal(calls.length, 0);
      }
    }
  }
  const initial = await plugin.loadState();
  if (data.enabled) {
    assert.equal(initial, true);
  } else {
    assert.equal(initial.state, router.current);
  }
  if (data.enabled) {
    assert.ok(replacements.length > 0);
    assert.ok(replacements.every((url) => url === "/odoo/90"));
  } else {
    assert.equal(replacements.length, 0);
  }
  const replacementCount = replacements.length;
  for (const state of [
    { action: "contacts" },
    { action: "action-10" },
    { action: "action-94" },
    { action: 10 },
    { action: "workspace" },
    { model: "res.partner" },
    { action: "contacts", actionStack: [{ action: "home" }, { action: "contacts" }] },
    {},
  ]) {
    const result = await plugin.loadState(state);
    assert.equal(result.state, state);
  }
  assert.equal(replacements.length, replacementCount);

  if (data.enabled && home.legacy_saved) {
    // The server reports that another action took over every old identifier
    // after this page loaded. The open page must respect the current result.
    const original = { ...home };
    Object.assign(home, { legacy_action_id: false, legacy_path: "", legacy_aliases: [] });
    const before = replacements.length;
    for (const action of ["home", 93, "action-93", "optivantage_home.action_home"]) {
      const state = { action };
      assert.equal((await plugin.loadState(state)).state, state);
    }
    assert.equal((await plugin.doAction("home")).action, "home");
    assert.equal(replacements.length, before);
    Object.assign(home, original);
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
"""
    result = subprocess.run(
        ["node", "-e", runner],
        input=json.dumps(
            {
                "source": redirect,
                "home": sessions[state],
                "enabled": state in ("enabled", "uninstalled", "reused_id"),
                "reused": state == "reused_id",
            }
        ),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

@pytest.mark.parametrize(
    ("user_name", "expected"),
    [("Example Person", "Welcome, Example"), ("  Single  ", "Welcome, Single"), ("", "Welcome")],
)
def test_home_welcomes_user_by_first_name(home, user_name, expected):
    home.env.user.name = user_name
    data = home.users().entra_get_branded_home()
    assert data["title"] == expected


def test_home_footer_defaults_and_company_settings(home):
    data = home.users().entra_get_branded_home()
    assert data["footer"] == {
        "before": "Hosted and managed by ",
        "link": "Optivantage Solutions",
        "after": "",
        "url": "https://optivantagesolutions.com",
    }
    company = home.env.company
    company.write(
        {
            "entra_home_greeting": "Hello {first_name}",
            "entra_home_subtitle": "Choose an app in {name}.",
            "entra_home_hosting_provider": "Example Hosting",
            "entra_home_hosting_url": "https://example.com/support",
        }
    )
    data = home.users().entra_get_branded_home()
    assert data["title"] == "Hello Example"
    assert data["subtitle"] == "Choose an app in Example Company."
    assert data["footer"]["link"] == "Example Hosting"
    assert data["footer"]["url"] == "https://example.com/support"
    company.entra_home_hosting_url = "javascript:alert(1)"
    assert (
        home.users().entra_get_branded_home()["footer"]["url"]
        == "https://optivantagesolutions.com"
    )



def test_earlier_home_custom_text_is_copied_once(home):
    env = home.env
    env.models["ir.config_parameter"] = params = ConfigParams()
    params.values = {
        "optivantage_home.welcome_title": "Hi {first_name}",
        "optivantage_home.welcome_subtitle": module_default(home, "welcome_subtitle"),
        "optivantage_home.managed_by_text": "Supported by Example Hosting",
    }
    env.__class__ = type("SudoEnv", (type(env),), {"__call__": lambda self, **kw: self})
    env.refs[home.module.LEGACY_HOME_ACTION] = env.legacy
    env.company.entra_home_greeting = "Existing {first_name}"

    home.users()._entra_migrate_legacy_home_text()
    assert env.company.entra_home_greeting == "Existing {first_name}"
    assert env.company.entra_home_subtitle == ""
    assert env.company.entra_home_hosting_text == "Supported by Example Hosting"

    env.company.entra_home_hosting_text = ""
    home.users()._entra_migrate_legacy_home_text()
    assert env.company.entra_home_hosting_text == ""


def module_default(home, key):
    return home.module.LEGACY_TEXT[key][1]


def test_standard_home_has_back_button_inside_apps():
    root = ET.parse(ADDON_ROOT / "static/src/xml/branded_home.xml").getroot()
    template = next(
        node for node in root.iter("t") if node.get("t-name") == "erpforge_entra_sso.AppsMenuBackHome"
    )
    button = template.find(".//button")
    assert button.get("t-if") == "this.entraShowBackHome"
    assert button.get("aria-label") == "Back to Home"
    assert "entraOpenBrandedHome" in button.get("t-on-click")


def test_saved_legacy_home_redirects_survive_uninstall(home):
    module = home.module
    env = home.env
    env.__class__ = type("SudoEnv", (type(env),), {"__call__": lambda self, **kw: self})
    env.models["ir.config_parameter"] = params = ConfigParams()

    class Actions(list):
        def browse(self, id):
            return Actions(action for action in self if action.id == id)

        def exists(self):
            return self

        def search(self, domain):
            field, operator, value = domain[0]
            assert operator == "="
            return Actions(action for action in self if getattr(action, field, "") == value)

    actions = Actions([env.home, env.custom])
    env.models["ir.actions.actions"] = actions

    # Databases that never installed the earlier module do not get redirects.
    assert module.legacy_home_redirects(env) is None
    assert params.values == {}

    env.legacy.path = "home"
    actions.append(env.legacy)
    env.refs[module.LEGACY_HOME_ACTION] = env.legacy

    # Runtime saves the mapping, and installing or upgrading saves it as well.
    installed = module.legacy_home_redirects(env)
    assert installed["legacy_action_id"] == 93
    assert json.loads(params.values[module.LEGACY_HOME_MAPPING]) == {
        "action_id": 93,
        "path": "home",
        "xml_id": "optivantage_home.action_home",
        "tag": "optivantage_home.home",
    }
    params.values.clear()
    home.users()._entra_save_legacy_home()
    root = ET.parse(ADDON_ROOT / "views/branded_home.xml").getroot()
    assert any(
        node.get("name") == "_entra_save_legacy_home" for node in root.findall("function")
    )

    del env.refs[module.LEGACY_HOME_ACTION]
    actions.remove(env.legacy)
    removed = module.legacy_home_redirects(env)
    assert removed == {
        "legacy_action_id": 93,
        "legacy_path": "home",
        "legacy_aliases": ["optivantage_home.action_home", "optivantage_home.home"],
        "legacy_tag": "optivantage_home.home",
        "legacy_installed": False,
        "legacy_saved": True,
    }

    replacement = Action(93, "Contacts", "example.contacts")
    actions.append(replacement)
    reused = home.users().entra_get_legacy_home_redirects()
    assert reused["legacy_action_id"] is False
    assert reused["legacy_path"] == "home"
    assert reused["legacy_aliases"] == removed["legacy_aliases"]

    replacement.path = "home"
    env.refs[module.LEGACY_HOME_ACTION] = replacement
    env.refs[module.LEGACY_HOME_TAG] = replacement
    reused = module.legacy_home_redirects(env)
    assert reused["legacy_action_id"] is False
    assert reused["legacy_path"] == ""
    assert reused["legacy_aliases"] == []
    assert params.values[module.LEGACY_HOME_MAPPING]
