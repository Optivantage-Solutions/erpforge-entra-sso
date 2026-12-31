# SPDX-License-Identifier: Apache-2.0
"""Tests for config-driven environment/staging ribbon and outgoing mail block."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

_ADDON_DIR = Path(__file__).resolve().parents[1]
if str(_ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(_ADDON_DIR))

import lib.branding
import lib.config
from lib.branding import resolve_branding
from lib.config import (
    BLOCK_OUTGOING_MAIL_PARAM,
    DATABASE_NEUTRALIZED_PARAM,
    ENV_BLOCK_OUTGOING_MAIL,
    ENV_ENVIRONMENT_BANNER,
    ENV_ENVIRONMENT_LABEL,
    ENVIRONMENT_LABEL_PARAM,
    is_outgoing_mail_blocked,
    resolve_environment_banner,
)


class _Odoo20ConfigParam:
    """Mimics Odoo 20's empty ir.config_parameter recordset: falsy, get_str only."""

    def __init__(self, values: dict[str, str]):
        self._values = dict(values)

    def __bool__(self) -> bool:
        return False

    def sudo(self):
        return self

    def get_str(self, key: str, default: str = "") -> str:
        return self._values.get(key, default)


@pytest.fixture
def odoo20_models(monkeypatch):
    class ValidationError(Exception):
        pass

    class UserError(Exception):
        pass

    def field(string=None, **kwargs):
        return types.SimpleNamespace(string=string, **kwargs)

    def decorator(*args, **kwargs):
        return lambda fn: fn

    def model_decorator(fn):
        return fn

    class _BaseMailServer:
        connect_calls = 0
        send_calls = 0
        test_calls = 0

        def _connect__(self, *args, **kwargs):
            self.connect_calls += 1
            return "smtp-conn"

        def send_email(self, message, *args, **kwargs):
            self.send_calls += 1
            return "msg-id"

        def test_smtp_connection(self, *args, **kwargs):
            self.test_calls += 1
            return True

    odoo = types.ModuleType("odoo")
    odoo._ = lambda text: text
    odoo.api = types.SimpleNamespace(constrains=decorator, model=model_decorator)
    odoo.fields = types.SimpleNamespace(Boolean=field, Char=field, Image=field, Text=field)
    odoo.models = types.SimpleNamespace(Model=object, TransientModel=object)
    exceptions = types.ModuleType("odoo.exceptions")
    exceptions.ValidationError = ValidationError
    exceptions.UserError = UserError

    pkg = types.ModuleType("_erpforge_odoo20_test_addon")
    pkg.__path__ = [str(_ADDON_DIR)]
    models_pkg = types.ModuleType("_erpforge_odoo20_test_addon.models")
    models_pkg.__path__ = [str(_ADDON_DIR / "models")]
    lib_pkg = types.ModuleType("_erpforge_odoo20_test_addon.lib")
    lib_pkg.__path__ = [str(_ADDON_DIR / "lib")]

    for name, module in {
        "odoo": odoo,
        "odoo.exceptions": exceptions,
        "_erpforge_odoo20_test_addon": pkg,
        "_erpforge_odoo20_test_addon.models": models_pkg,
        "_erpforge_odoo20_test_addon.lib": lib_pkg,
        "_erpforge_odoo20_test_addon.lib.branding": lib.branding,
        "_erpforge_odoo20_test_addon.lib.config": lib.config,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    monkeypatch.delitem(sys.modules, "_erpforge_odoo20_test_addon.models.res_company", raising=False)
    monkeypatch.delitem(sys.modules, "_erpforge_odoo20_test_addon.models.ir_mail_server", raising=False)

    res_company_mod = importlib.import_module("_erpforge_odoo20_test_addon.models.res_company")
    odoo.models.Model = _BaseMailServer
    ir_mail_server_mod = importlib.import_module("_erpforge_odoo20_test_addon.models.ir_mail_server")

    return types.SimpleNamespace(
        ResCompany=res_company_mod.ResCompany,
        IrMailServer=ir_mail_server_mod.IrMailServer,
        UserError=UserError,
    )


def test_production_has_no_banner_and_mail_not_blocked():
    banner = resolve_environment_banner(display_name="Acme Care", env={}, get_param=lambda k, d="": d)
    assert banner["active"] is False
    assert banner["label"] == ""
    assert banner["banner_text"] == ""
    assert is_outgoing_mail_blocked(env={}, get_param=lambda k, d="": d) is False


def test_neutralized_database_defaults_to_staging_and_blocks_mail():
    params = {DATABASE_NEUTRALIZED_PARAM: "True"}
    get_param = lambda k, d="": params.get(k, d)
    banner = resolve_environment_banner(display_name="Acme Care", env={}, get_param=get_param)
    assert banner["active"] is True
    assert banner["label"] == "Staging"
    assert "STAGING" in str(banner["banner_text"])
    assert "ACME CARE" in str(banner["banner_text"])
    assert "OUTGOING MAIL BLOCKED" in str(banner["banner_text"])
    assert is_outgoing_mail_blocked(env={}, get_param=get_param) is True


def test_env_overrides_param_for_label_banner_and_mail_block():
    params = {ENVIRONMENT_LABEL_PARAM: "QA", BLOCK_OUTGOING_MAIL_PARAM: "false"}
    get_param = lambda k, d="": params.get(k, d)
    env = {
        ENV_ENVIRONMENT_LABEL: "Staging",
        ENV_ENVIRONMENT_BANNER: "CUSTOM RIBBON TEXT",
        ENV_BLOCK_OUTGOING_MAIL: "true",
    }
    banner = resolve_environment_banner(display_name="Acme", env=env, get_param=get_param)
    assert banner["active"] is True
    assert banner["label"] == "Staging"
    assert banner["banner_text"] == "CUSTOM RIBBON TEXT"
    assert is_outgoing_mail_blocked(env=env, get_param=get_param) is True


def test_branding_appends_staging_label_once():
    b = resolve_branding(
        display_name="Acme Care",
        environment_label="Staging",
        environment_banner="STAGING — NOT LIVE",
    )
    assert b["welcome"] == "Welcome to Acme Care (Staging)"
    assert b["environment_label"] == "Staging"
    assert b["environment_banner"] == "STAGING — NOT LIVE"
    assert b["is_staging"] is True

    b2 = resolve_branding(
        display_name="Acme Care",
        welcome_headline="Acme Staging Portal",
        environment_label="Staging",
    )
    assert b2["welcome"] == "Acme Staging Portal"


def test_res_company_reads_falsy_odoo20_config_parameter_via_get_str(odoo20_models, monkeypatch):
    for var in (ENV_ENVIRONMENT_LABEL, ENV_ENVIRONMENT_BANNER, ENV_BLOCK_OUTGOING_MAIL):
        monkeypatch.delenv(var, raising=False)

    company = odoo20_models.ResCompany()
    company.ensure_one = lambda: None
    company.sudo = lambda: company
    company.entra_login_display_name = "Acme Care"
    company.name = "Acme Care"
    company.env = {
        "ir.config_parameter": _Odoo20ConfigParam(
            {
                DATABASE_NEUTRALIZED_PARAM: "True",
                ENVIRONMENT_LABEL_PARAM: "Staging",
            }
        )
    }

    banner = company._entra_environment_banner()
    assert banner["active"] is True
    assert banner["label"] == "Staging"
    assert "ACME CARE" in banner["banner_text"]
    assert "OUTGOING MAIL BLOCKED" in banner["banner_text"]


def test_ir_mail_server_blocks_connect_send_and_test_when_neutralized(odoo20_models, monkeypatch):
    monkeypatch.delenv(ENV_BLOCK_OUTGOING_MAIL, raising=False)
    server = odoo20_models.IrMailServer()
    server.env = {"ir.config_parameter": _Odoo20ConfigParam({DATABASE_NEUTRALIZED_PARAM: "True"})}

    assert server._erpforge_outgoing_mail_blocked() is True
    with pytest.raises(odoo20_models.UserError):
        server._connect__(host="smtp.example.com", port=587)
    assert server.connect_calls == 0

    assert server.send_email("msg") is False
    assert server.send_calls == 0

    with pytest.raises(odoo20_models.UserError):
        server.test_smtp_connection()
    assert server.test_calls == 0


def test_ir_mail_server_allows_live_smtp_when_not_blocked(odoo20_models, monkeypatch):
    monkeypatch.delenv(ENV_BLOCK_OUTGOING_MAIL, raising=False)
    server = odoo20_models.IrMailServer()
    server.env = {"ir.config_parameter": _Odoo20ConfigParam({})}

    assert server._erpforge_outgoing_mail_blocked() is False
    assert server._connect__(host="smtp.example.com", port=587) == "smtp-conn"
    assert server.connect_calls == 1
    assert server.send_email("msg") == "msg-id"
    assert server.send_calls == 1
    assert server.test_smtp_connection() is True
    assert server.test_calls == 1


def test_environment_banner_xml_is_valid():
    xml_path = _ADDON_DIR / "views" / "environment_banner.xml"
    tree = ET.parse(xml_path)
    root = tree.getroot()
    assert root.tag == "odoo"
    text = xml_path.read_text(encoding="utf-8")
    assert "erpforge-environment-ribbon" in text
    assert "noindex, nofollow, noarchive" in text
