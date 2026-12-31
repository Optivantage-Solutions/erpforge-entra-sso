# SPDX-License-Identifier: Apache-2.0
"""Tests for strict SSO-only mode, including the HTTP and credential entry points."""

from __future__ import annotations

import ast
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ADDON_ROOT = Path(__file__).resolve().parents[1]
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from lib.config import (
    SSO_ONLY_PARAM,
    SSO_ONLY_STRICT_PARAM,
    load_entra_config,
    strict_credential_allowed,
)
from lib.log_safety import safe_login_type


def _config(**overrides):
    params = {
        "erpforge_entra_sso.tenant_id": "47fb6f00-ca1d-4b66-a6b2-176cd333bed2",
        SSO_ONLY_PARAM: "true",
        SSO_ONLY_STRICT_PARAM: "true",
    }
    params.update(overrides)
    return load_entra_config(
        env={}, get_param=lambda key, default="": params.get(key, default)
    )


def test_strict_option_is_opt_in_and_requires_sso_only():
    assert _config().strict_sso
    assert not _config(**{SSO_ONLY_STRICT_PARAM: "false"}).strict_sso
    assert not _config(**{SSO_ONLY_PARAM: "false"}).strict_sso


@pytest.mark.parametrize(
    "credential_type,interactive,key_uid,active,share,expected",
    [
        ("password", True, None, True, False, False),
        ("password", True, 6, True, False, False),
        ("password", False, None, True, False, False),
        ("password", False, 5, True, False, False),
        ("password", False, 6, False, False, False),
        ("password", False, 6, True, True, False),
        ("webauthn", True, None, True, False, False),
        ("webauthn", False, 6, True, False, False),
        ("password", False, 6, True, False, True),
    ],
)
def test_strict_credentials(
    credential_type, interactive, key_uid, active, share, expected
):
    assert (
        strict_credential_allowed(
            credential_type=credential_type,
            interactive=interactive,
            api_key_uid=key_uid,
            user_uid=6,
            user_active=active,
            user_share=share,
        )
        is expected
    )


class AccessDenied(Exception):
    pass


def _method(relative, class_name, method_name, namespace):
    """Load one runtime method without installing the Odoo server in CI."""
    tree = ast.parse((ADDON_ROOT / relative).read_text())
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name
    )
    fn = next(
        n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method_name
    )
    fn.decorator_list = []
    fn.returns = None
    for arg in fn.args.args + fn.args.kwonlyargs:
        arg.annotation = None
    parent = ast.ClassDef(
        name="Parent",
        bases=[],
        keywords=[],
        body=[
            ast.parse(
                f"def {method_name}(self, *args, **kwargs):\n    return 'parent-called'"
            ).body[0]
        ],
        decorator_list=[],
    )
    child = ast.ClassDef(
        name="Child",
        bases=[ast.Name(id="Parent", ctx=ast.Load())],
        keywords=[],
        body=[fn],
        decorator_list=[],
    )
    module = ast.fix_missing_locations(
        ast.Module(body=[parent, child], type_ignores=[])
    )
    exec(compile(module, str(ADDON_ROOT / relative), "exec"), namespace)  # noqa: S102
    return namespace["Child"]()


def _http_request(method="POST", login="optivantage-assistant"):
    return SimpleNamespace(
        httprequest=SimpleNamespace(
            method=method, environ={"REMOTE_ADDR": "127.0.0.1"}, url_root="https://erp.example.com/"
        ),
        params={"login": login, "service": "1"},
        env=None,
    )


@pytest.mark.parametrize(
    "login", ["admin", "optivantage-assistant", "employee@example.com"]
)
def test_strict_refuses_every_login_post(login):
    config = _config(**{"erpforge_entra_sso.break_glass_enabled": "true"})
    request = _http_request(login=login)
    users = SimpleNamespace(
        _entra_get_config=lambda **kw: config,
        _entra_password_totp_allowlist=lambda: frozenset({"optivantage-assistant"}),
    )
    users.sudo = lambda: users

    class Env:
        def __getitem__(self, key):
            return users

    request.env = Env()
    controller = _method(
        "controllers/main.py",
        "EntraSSOHome",
        "web_login",
        {
            "request": request,
            "ensure_db": lambda: None,
            "login_in_allowlist": lambda value, allow: value in allow,
            "_logger": logging.getLogger(__name__),
            "safe_login_type": safe_login_type,
            "_login_error_redirect": lambda code: ("redirect", code),
        },
    )
    assert controller.web_login() == ("redirect", "password_disabled")


class _Cursor:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.mark.parametrize(
    "strict,expected", [(True, "denied"), (False, "parent-called")]
)
def test_session_authenticate(strict, expected):
    config = _config(**{SSO_ONLY_STRICT_PARAM: "true" if strict else "false"})
    env = {"res.users": SimpleNamespace(_entra_get_config=lambda: config)}
    fake_odoo = SimpleNamespace(
        modules=SimpleNamespace(
            registry=SimpleNamespace(
                Registry=lambda db: SimpleNamespace(cursor=_Cursor)
            )
        ),
        api=SimpleNamespace(Environment=lambda *args: env),
    )
    controller = _method(
        "controllers/main.py",
        "EntraSSOSession",
        "authenticate",
        {
            "request": _http_request(),
            "odoo": fake_odoo,
            "db_filter": lambda dbs: dbs,
            "SUPERUSER_ID": 1,
            "AccessDenied": AccessDenied,
            "_": lambda text: text,
            "_logger": logging.getLogger(__name__),
            "safe_login_type": safe_login_type,
        },
    )
    if expected == "denied":
        with pytest.raises(AccessDenied):
            controller.authenticate("example_db", "optivantage-assistant", "secret")
    else:
        assert (
            controller.authenticate("example_db", "admin", "secret") == "parent-called"
        )


class FakeEnv(dict):
    pass


@pytest.mark.parametrize(
    "uid,cred,env_info,expected",
    [
        (
            2,
            {"type": "password", "password": "admin-password"},
            {"interactive": True},
            "denied",
        ),
        (
            6,
            {"type": "password", "password": "password"},
            {"interactive": True},
            "denied",
        ),
        (
            6,
            {"type": "password", "password": "api-key"},
            {"interactive": True},
            "denied",
        ),
        (
            6,
            {"type": "password", "password": "password"},
            {"interactive": False},
            "denied",
        ),
        (
            5,
            {"type": "password", "password": "api-key"},
            {"interactive": False},
            "denied",
        ),
        (6, {"type": "webauthn"}, {"interactive": True}, "denied"),
        (
            6,
            {"type": "password", "password": "api-key"},
            {"interactive": False},
            "parent-called",
        ),
    ],
)
def test_model_strict_authentication(uid, cred, env_info, expected):
    config = _config(**{"erpforge_entra_sso.break_glass_enabled": "true"})

    class User(SimpleNamespace):
        def sudo(self):
            return self

    env = FakeEnv()
    env["res.users.apikeys"] = SimpleNamespace(
        sudo=lambda: SimpleNamespace(
            _check_credentials=lambda scope, key: 6 if key == "api-key" else None
        )
    )
    env.uid = uid
    env.user = User(active=True, share=False)
    model = _method(
        "models/res_users.py",
        "ResUsers",
        "_check_credentials",
        {
            "strict_credential_allowed": strict_credential_allowed,
            "AccessDenied": AccessDenied,
            "_": lambda text: text,
            "_logger": logging.getLogger(__name__),
            "safe_login_type": safe_login_type,
            "Any": object,
        },
    )
    model.env = env
    model._entra_get_config = lambda: config
    if expected == "denied":
        with pytest.raises(AccessDenied):
            model._check_credentials(cred, env_info)
    else:
        assert model._check_credentials(cred, env_info) == "parent-called"


def test_passkey_login_entry_is_blocked():
    model = _method(
        "models/res_users.py",
        "ResUsers",
        "_login",
        {
            "AccessDenied": AccessDenied,
            "_": lambda text: text,
            "_logger": logging.getLogger(__name__),
            "safe_login_type": safe_login_type,
        },
    )
    model.sudo = lambda: model
    model._entra_get_config = lambda: _config()
    with pytest.raises(AccessDenied):
        model._login({"type": "webauthn"}, {})
    assert model._login({"type": "entra_oidc"}, {}) == "parent-called"


def test_environment_false_disables_sso_only_and_strict():
    params = {SSO_ONLY_PARAM: "true", SSO_ONLY_STRICT_PARAM: "true"}
    config = load_entra_config(
        env={"ERPFORGE_ENTRA_SSO_ONLY": "false"},
        get_param=lambda key, default="": params.get(key, default),
    )
    assert not config.sso_only
    assert config.strict
    assert not config.strict_sso


def test_break_glass_enable_disables_strict_and_status_reports_it():
    params = {
        SSO_ONLY_PARAM: "true",
        SSO_ONLY_STRICT_PARAM: "true",
        "erpforge_entra_sso.break_glass_enabled": "false",
    }

    class Params:
        def sudo(self):
            return self

        def set_str(self, key, value):
            params[key] = value

        def get_str(self, key, default=""):
            return params.get(key, default)

    class Users:
        def __init__(self):
            self.env = {"ir.config_parameter": Params()}

        def _entra_get_config(self):
            return load_entra_config(
                env={}, get_param=lambda key, default="": params.get(key, default)
            )

    tree = ast.parse((ADDON_ROOT / "models/res_users.py").read_text())
    cls = next(
        n.name
        for n in tree.body
        if isinstance(n, ast.ClassDef)
        and any(
            isinstance(m, ast.FunctionDef) and m.name == "_entra_enable_break_glass"
            for m in n.body
        )
    )
    namespace = {
        "_logger": logging.getLogger(__name__),
        "BREAK_GLASS_PARAM": "erpforge_entra_sso.break_glass_enabled",
        "SSO_ONLY_STRICT_PARAM": SSO_ONLY_STRICT_PARAM,
        "STRICT_BEFORE_BREAK_GLASS_PARAM": "erpforge_entra_sso.strict_before_break_glass",
        "api": SimpleNamespace(model=lambda fn: fn),
        "Any": object,
    }
    for name in (
        "_entra_enable_break_glass",
        "_entra_disable_break_glass",
        "_entra_break_glass_status",
    ):
        loaded = _method("models/res_users.py", cls, name, namespace)
        setattr(Users, name, getattr(type(loaded), name))

    users = Users()
    assert users._entra_break_glass_status()["sso_only_strict"] is True
    status = users._entra_enable_break_glass(reason="test")
    assert status["break_glass_enabled"] is True
    assert status["sso_only_strict"] is False
    assert status["strict_sso_effective"] is False
    status = users._entra_disable_break_glass()
    assert status["break_glass_enabled"] is False
    assert status["sso_only_strict"] is True
    assert status["strict_restore"] == "Strict mode restored."
