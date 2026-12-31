# SPDX-License-Identifier: Apache-2.0
"""Tests for the public logo, OAuth log redaction and break-glass recovery."""

from __future__ import annotations

import ast
import contextlib
import contextvars
import hmac
import importlib.util
import io
import json
import logging
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from urllib.parse import urlencode

import pytest

ADDON_ROOT = Path(__file__).resolve().parents[1]
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from lib import log_safety
from lib.branding import classify_callback_error, classify_match_error
from lib.config import load_entra_config
from lib.oidc import EntraOIDCError, sanitize_redirect_path

SECRETS = {
    "code": "secret-authorization-code-101",
    "access_token": "secret-access-token-202",
    "refresh_token": "secret-refresh-token-303",
    "id_token": "secret-id-token-404",
    "state": "secret-state-value-505",
    "nonce": "secret-nonce-value-606",
    "logout_token": "secret-logout-token-707",
    "code_verifier": "secret-pkce-verifier-808",
}
QUERY = urlencode(SECRETS)
LEAK = QUERY


class AccessDenied(Exception):
    pass


class FakeResponse:
    def __init__(self, body="", status=200, headers=None):
        self.body = body
        self.status_code = status
        self.headers = headers or {}


def extract(relative, *, functions=(), classes=None, keep_wrapper=False):
    classes = classes or {}
    source = ast.parse((ADDON_ROOT / relative).read_text(encoding="utf-8"))
    body = [ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)]
    for node in source.body:
        if isinstance(node, ast.FunctionDef) and node.name in functions:
            body.append(node)
        elif isinstance(node, ast.ClassDef) and node.name in classes:
            selected = []
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name in classes[node.name]:
                    item.decorator_list = [
                        d for d in item.decorator_list
                        if keep_wrapper and isinstance(d, ast.Name)
                        and d.id == "protected_oauth_log_scope"
                    ]
                    selected.append(item)
            node.body = selected or [ast.Pass()]
            node.bases = []
            node.decorator_list = []
            body.append(node)
    return compile(
        ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])),
        relative,
        "exec",
    )


def namespace(request):
    values = {
        name: getattr(log_safety, name)
        for name in (
            "protected_oauth_log_scope",
            "provider_error_log",
            "redact_query_strings",
            "remember_mapping",
            "remember_secrets",
            "safe_error_code",
            "short_hash",
        )
    }
    values.update({
        "request": request,
        "ensure_db": lambda: None,
        "urlencode": urlencode,
        "Response": FakeResponse,
        "_logger": logging.getLogger("test.erpforge_entra_sso"),
        "_SESSION_FLOW_KEY": "entra_oidc_flow",
        "_FLOW_MAX_AGE_SECONDS": 600,
        "_JWKS_CACHE": None,
        "SUPERUSER_ID": 1,
        "hmac": hmac,
        "time": time,
        "EntraOIDCError": EntraOIDCError,
        "AccessDenied": AccessDenied,
        "classify_callback_error": classify_callback_error,
        "classify_match_error": classify_match_error,
        "sanitize_redirect_path": sanitize_redirect_path,
    })
    return values


@pytest.mark.parametrize("main_id", [1, 3])
def test_logo_route_serves_only_the_sign_in_page_company(main_id):
    import re

    read = []
    companies = {}
    for company_id in (1, 2, 3):
        company = SimpleNamespace(id=company_id)

        def logo(company_id=company_id):
            read.append(company_id)
            return f"logo-{company_id}".encode(), "image/png"

        company._entra_login_logo_bytes = logo
        company.sudo = lambda company=company: company
        company.exists = lambda company=company: company
        company._entra_login_branding = lambda company_id=company_id: {
            "company_id": company_id
        }
        companies[company_id] = company

    class Env:
        def ref(self, name, raise_if_not_found=False, main_id=main_id):
            return companies[main_id]

        def __getitem__(self, model):
            return SimpleNamespace(sudo=lambda: SimpleNamespace(
                browse=lambda company_id: companies[company_id]
            ))

    request = SimpleNamespace(env=Env())
    request.render = lambda template, values: FakeResponse(values)
    ns = namespace(request)
    ns["re"] = re
    exec(extract(  # noqa: S102
        "controllers/main.py",
        functions={"_branding_company", "_render_branded"},
        classes={"EntraBrandingAssets": {"brand_logo"}},
    ), ns)
    page = ns["_render_branded"]("erpforge_entra_sso.branded_login")
    assert page.body["branding"]["company_id"] == main_id
    route = ns["EntraBrandingAssets"]()

    response = route.brand_logo(company=str(main_id))
    assert response.status_code == 200
    assert response.body == f"logo-{main_id}".encode()

    for other in ("1", "2", "3", "4", "999", None, "", "abc"):
        if other == str(main_id):
            continue
        response = route.brand_logo(company=other)
        assert response.status_code == 404
    assert read == [main_id]


@pytest.fixture
def log_capture():
    """Install server log redaction and capture all logs for one test."""
    original_handle = logging.Logger.handle
    original_provider = log_safety._request_provider
    request_var = contextvars.ContextVar("test_request", default=None)
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            formatted = logging.Formatter().format(record)
            records.append(formatted + "\n" + repr(record.__dict__))

    handler = Capture(level=logging.DEBUG)
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    # Start from Python's implementation in case another test installed the hook.
    logging.Logger.handle = getattr(original_handle, "__wrapped__", original_handle)
    log_safety.install_access_log_filters(lambda: request_var.get())
    try:
        yield SimpleNamespace(records=records, request_var=request_var)
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        logging.Logger.handle = original_handle
        log_safety._request_provider = original_provider


def oauth_environment(scenario, branded=True):
    config = SimpleNamespace(
        is_configured=True,
        sso_only=branded,
        tenant_id="tenant",
        client_id="client",
        jwks_uri="https://login.example.com/keys",
        strict_sso=True,
        break_glass_enabled=False,
    )
    tokens = {
        "id_token": SECRETS["id_token"],
        "access_token": SECRETS["access_token"],
        "refresh_token": SECRETS["refresh_token"],
    }
    logger = logging.getLogger("test.erpforge_entra_sso")

    class User:
        id = 7
        login = "employee@example.com"
        entra_oid = False
        entra_sub = False
        entra_session_nonce = False

        def __iter__(self):
            return iter([self])

        def sudo(self):
            return self

        def browse(self, uid):
            return self

        def write(self, values):
            return True

        def _entra_issue_login_token(self):
            return "secret-one-time-login-token-909"

    user = User()

    class Users:
        def sudo(self):
            return self

        def with_user(self, uid):
            return self

        def with_context(self, **kw):
            return self

        def search(self, domain):
            return [user]

        def _entra_get_config(self, **kw):
            return config

        def _entra_match_and_pin_user(self, claims):
            if scenario == "match":
                raise EntraOIDCError(LEAK, code="user_not_found")
            return user

    users = Users()

    # Use the module's actual back-channel invalidation method and its logging.
    model_ns = {
        "_logger": logger,
        "short_hash": log_safety.short_hash,
        "secrets": SimpleNamespace(token_urlsafe=lambda n: "generated-session-nonce"),
        "api": SimpleNamespace(model=lambda fn: fn),
    }
    model_code = extract(
        "models/res_users.py",
        classes={"ResUsers": {"_entra_invalidate_sessions_for_claims"}},
    )
    exec(model_code, model_ns)  # noqa: S102
    users._entra_invalidate_sessions_for_claims = (
        lambda claims: model_ns["ResUsers"]._entra_invalidate_sessions_for_claims(users, claims)
    )

    class Env(dict):
        cr = SimpleNamespace(commit=lambda: None)

        def ref(self, name, raise_if_not_found=False):
            company = SimpleNamespace(_entra_login_branding=dict)
            company.sudo = lambda: company
            return company

    request = SimpleNamespace(
        httprequest=SimpleNamespace(
            path="/auth_entra/callback",
            query_string=QUERY.encode(),
            url_root="https://erp.example.com/",
        ),
        params=dict(SECRETS),
        session={
            "entra_oidc_flow": {
                "state": SECRETS["state"],
                "nonce": SECRETS["nonce"],
                "code_verifier": SECRETS["code_verifier"],
                "created_at": time.time(),
            }
        },
        env=Env({"res.users": users}),
        render=lambda template, values: FakeResponse(values),
        redirect=lambda url, code: FakeResponse(status=code, headers={"Location": url}),
    )
    if scenario == "missing":
        request.session.clear()

    def fail_or(value, when, code):
        def call(*args, **kwargs):
            if scenario == when:
                raise EntraOIDCError(LEAK, code=code)
            return value
        return call

    claims = {
        "oid": "identity-1",
        "sub": "subject-1",
        "nonce": SECRETS["nonce"],
        "preferred_username": "employee@example.com",
    }

    def verify(*args, **kwargs):
        if scenario == "verification":
            raise EntraOIDCError(LEAK, code="invalid_nonce")
        if scenario == "unexpected":
            logging.getLogger("odoo.sql_db").debug("query parameters: %s", LEAK)
            raise RuntimeError(LEAK)
        if scenario == "fallback":
            return {k: v for k, v in claims.items() if k != "oid"}
        return dict(claims)

    def authenticate(*args, **kwargs):
        if scenario == "authenticate":
            raise AccessDenied()
        return {"uid": user.id}

    ns = namespace(request)
    ns.update({
        "exchange_authorization_code": fail_or(tokens, "exchange", "token_exchange_failed"),
        "verify_id_token": verify,
        "supplement_identity_claims": lambda *a, **kw: dict(claims),
        "verify_logout_token": fail_or(
            {
                "oid": "identity-1",
                "sub": "subject-1",
            },
            "logout_rejected",
            "invalid_logout_token",
        ),
        "authenticate": authenticate,
        "_get_login_redirect_url": lambda uid, target: target,
    })
    exec(extract(  # noqa: S102
        "controllers/main.py",
        functions={
            "_login_error_redirect",
            "_branding_company",
            "_branded_page_active",
            "_render_branded",
            "_signin_error_page",
        },
        classes={"EntraSSOController": {"entra_callback", "entra_backchannel_logout"}},
        keep_wrapper=True,
    ), ns)
    return request, ns["EntraSSOController"]()


def assert_no_secrets(records):
    text = "\n".join(records)
    assert records
    for value in SECRETS.values():
        assert value not in text
    assert QUERY not in text
    assert "secret-one-time-login-token-909" not in text
    return text


@pytest.mark.parametrize("branded", [True, False])
@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "fallback",
        "error",
        "injected_error",
        "missing",
        "state",
        "exchange",
        "verification",
        "match",
        "authenticate",
        "unexpected",
        "logout_rejected",
        "logout_success",
    ],
)
def test_oauth_logs_never_contain_secrets_or_query_strings(log_capture, scenario, branded):
    request, controller = oauth_environment(scenario, branded=branded)
    logout = scenario.startswith("logout")
    if logout:
        request.httprequest.path = "/auth_entra/backchannel_logout"
    token = log_capture.request_var.set(request)
    try:
        if logout:
            controller.entra_backchannel_logout(logout_token=SECRETS["logout_token"])
        else:
            args = {"code": SECRETS["code"], "state": SECRETS["state"]}
            if scenario == "state":
                args["state"] = "different-state"
            elif scenario in {"error", "injected_error"}:
                args.update(
                    error="access_denied" if scenario == "error" else SECRETS["code"],
                    error_description=f"AADSTS50105: {LEAK}",
                )
            try:
                controller.entra_callback(**args, **{
                    k: v for k, v in SECRETS.items() if k not in {"code", "state"}
                })
            except RuntimeError:
                assert scenario == "unexpected"
                logging.getLogger("odoo.http").exception("Exception during request handling.")
    finally:
        log_capture.request_var.reset(token)

    path = request.httprequest.path
    line = f"GET {path}?{QUERY} HTTP/1.1"
    logging.getLogger("odoo.http.server").info(
        '127.0.0.1 [date] "%s" 303',
        line,
        extra={
            "http_request_line": line,
            "colored_message": f"\033[1;32m{line}\033[0m",
            "http_headers": [(b"referer", f"https://erp.example.com{path}?{QUERY}".encode())],
        },
    )

    text = assert_no_secrets(log_capture.records)
    assert f"GET {path} HTTP/1.1" in text
    expected = {
        "success": "login succeeded",
        "fallback": "no oid claim",
        "error": "access_denied",
        "injected_error": "other#",
        "missing": "missing session flow",
        "state": "state or TTL",
        "exchange": "token_exchange_failed",
        "verification": "invalid_nonce",
        "match": "user_not_found",
        "authenticate": "authenticate() denied",
        "unexpected": "Exception during request handling",
        "logout_rejected": "invalid_logout_token",
        "logout_success": "invalidated sessions",
    }[scenario]
    assert expected in text


def test_unrelated_access_logs_remain_unchanged(log_capture):
    logger = logging.getLogger("odoo.http.server")
    logger.info('"GET /odoo/sales?page=2&sort=name HTTP/1.1" 200')
    assert "/odoo/sales?page=2&sort=name" in log_capture.records[-1]
    logger.info('"GET /web/login?redirect=/auth_entra/callback%%3Fcode=x&state=%s HTTP/1.1" 200',
                SECRETS["state"])
    logger.info('"GET /auth_entra/login?redirect=/odoo HTTP/1.1" 302')
    assert SECRETS["state"] not in "\n".join(log_capture.records)


BREAK_GLASS = "erpforge_entra_sso.break_glass_enabled"
STRICT = "erpforge_entra_sso.sso_only_strict"
PRIOR = "erpforge_entra_sso.strict_before_break_glass"


def recovery_environment(strict):
    params = {
        "erpforge_entra_sso.sso_only": "true",
        STRICT: "true" if strict else "false",
        BREAK_GLASS: "false",
    }
    writes = []

    class Params:
        def sudo(self):
            return self

        def set_str(self, key, value):
            writes.append((key, value))
            params[key] = value

        def get_str(self, key, default=""):
            return params.get(key, default)

    ns = {
        "_logger": logging.getLogger("test.erpforge_entra_sso"),
        "BREAK_GLASS_PARAM": BREAK_GLASS,
        "SSO_ONLY_STRICT_PARAM": STRICT,
        "STRICT_BEFORE_BREAK_GLASS_PARAM": PRIOR,
    }
    exec(extract(  # noqa: S102
        "models/res_users.py",
        classes={"ResUsers": {
            "_entra_enable_break_glass",
            "_entra_disable_break_glass",
            "_entra_break_glass_status",
        }},
    ), ns)
    users = ns["ResUsers"]()
    users.env = {"ir.config_parameter": Params()}
    users._entra_get_config = lambda: SimpleNamespace(
        **_config_fields(params)
    )
    return users, params, writes


def _config_fields(params):
    config = load_entra_config(env={}, get_param=lambda k, default="": params.get(k, default))
    return {
        "is_configured": config.is_configured,
        "sso_only": config.sso_only,
        "strict": config.strict,
        "strict_sso": config.strict_sso,
        "break_glass_enabled": config.break_glass_enabled,
        "redirect_uri": config.redirect_uri,
    }


def run_cli(monkeypatch, users, action):
    commits = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def commit(self):
            commits.append(True)

    odoo = ModuleType("odoo")
    modules = ModuleType("odoo.modules")
    registry = ModuleType("odoo.modules.registry")
    odoo.SUPERUSER_ID = 1
    odoo.api = SimpleNamespace(Environment=lambda *args: {"res.users": users})
    odoo.tools = SimpleNamespace(config=SimpleNamespace(parse_config=lambda args: None))
    registry.Registry = lambda db: SimpleNamespace(cursor=Cursor)
    for name, module in {
        "odoo": odoo,
        "odoo.modules": modules,
        "odoo.modules.registry": registry,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(
        "test_break_glass_cli", ADDON_ROOT / "scripts" / "break_glass.py"
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        assert cli.main([action, "--db", "example"]) == 0
    return json.loads(output.getvalue()), commits


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("manual_strict", [True, False])
def test_repeated_break_glass_enable_is_a_noop(monkeypatch, caplog, strict, manual_strict):
    users, params, writes = recovery_environment(strict)
    run_cli(monkeypatch, users, "enable")
    if manual_strict:
        params[STRICT] = "true"
    before = dict(params)
    writes.clear()
    caplog.clear()

    result, commits = run_cli(monkeypatch, users, "enable")

    assert params == before
    assert params[PRIOR] == ("true" if strict else "false")
    assert writes == []
    assert commits == []
    assert result["no_change"] is True
    assert "already enabled" in result["message"]
    assert "No changes were made" in result["message"]
    assert not any("BREAK-GLASS ENABLED" in r.getMessage() for r in caplog.records)

    if not manual_strict:
        result, _ = run_cli(monkeypatch, users, "disable")
        assert params[STRICT] == ("true" if strict else "false")


@pytest.mark.parametrize("prior", ["false", "true", None])
def test_disable_preserves_strict_mode_enabled_manually(monkeypatch, prior):
    users, params, writes = recovery_environment(False)
    run_cli(monkeypatch, users, "enable")
    if prior is None:
        params.pop(PRIOR, None)
    else:
        params[PRIOR] = prior
    params[STRICT] = "true"
    writes.clear()

    result, _ = run_cli(monkeypatch, users, "disable")

    assert params[BREAK_GLASS] == "false"
    assert params[STRICT] == "true"
    assert all(not (key == STRICT and value != "true") for key, value in writes)
    assert result["sso_only_strict"] is True
    assert result["strict_sso_effective"] is True
    assert "already on" in result["strict_restore"]
    assert "left on" in result["strict_restore"]


def test_disable_keeps_strict_mode_off_when_it_was_originally_off(monkeypatch):
    users, params, _ = recovery_environment(False)
    run_cli(monkeypatch, users, "enable")
    result, _ = run_cli(monkeypatch, users, "disable")
    assert params[STRICT] == "false"
    assert "stays off" in result["strict_restore"]
