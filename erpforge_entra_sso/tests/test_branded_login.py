# SPDX-License-Identifier: Apache-2.0
"""Tests for the branded sign-in page templates, fallbacks and failure handling."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ADDON_ROOT = Path(__file__).resolve().parents[1]
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from lib.branding import (
    DEFAULT_BRAND_COLOR,
    DEFAULT_SUPPORT_CONTACT,
    button_colors,
    classify_callback_error,
    classify_match_error,
    contrast_ratio,
    normalize_hex_color,
    resolve_branding,
    safe_homepage_url,
)

TEMPLATES = ADDON_ROOT / "views" / "branded_login_templates.xml"


def _text(path=TEMPLATES):
    return path.read_text(encoding="utf-8")


# --- fallbacks -------------------------------------------------------------


def test_display_name_falls_back_to_company_name():
    values = resolve_branding(display_name="", company_name="Example Legal Name")
    assert values["display_name"] == "Example Legal Name"
    assert values["welcome"] == "Welcome to Example Legal Name"


def test_display_name_field_wins_over_company_name():
    values = resolve_branding(display_name="Example Company", company_name="Example Legal Name")
    assert values["display_name"] == "Example Company"
    assert values["welcome"] == "Welcome to Example Company"


def test_display_name_neutral_when_everything_empty():
    assert resolve_branding()["welcome"] == "Welcome to your workspace"


def test_logo_falls_back_to_company_logo_in_model():
    src = (ADDON_ROOT / "models" / "res_company.py").read_text(encoding="utf-8")
    assert "if not data and not company.uses_default_logo:" in src
    assert "data = company.logo" in src
    assert (ADDON_ROOT / "static" / "src" / "img" / "placeholder-logo.svg").is_file()


def test_homepage_falls_back_to_company_website():
    values = resolve_branding(homepage_url="", company_website="www.example.com")
    assert values["homepage"] == "https://www.example.com"


def test_homepage_field_wins_over_company_website():
    values = resolve_branding(
        homepage_url="https://home.example.com/", company_website="https://other.example.com"
    )
    assert values["homepage"] == "https://home.example.com/"


def test_homepage_hidden_when_both_empty_or_unsafe():
    assert resolve_branding()["homepage"] == ""
    assert resolve_branding(homepage_url="javascript:alert(1)")["homepage"] == ""
    assert safe_homepage_url("data:text/html,x") == ""


def test_support_contact_falls_back_to_default():
    assert resolve_branding()["support_contact"] == DEFAULT_SUPPORT_CONTACT
    assert resolve_branding(support_contact="help desk, extension 12")["support_contact"] == (
        "help desk, extension 12"
    )


def test_description_empty_is_blank():
    assert resolve_branding(description="  ")["description"] == ""


# --- colors ----------------------------------------------------------------


def test_brand_color_validation():
    assert normalize_hex_color("#ABC") == "#aabbcc"
    assert normalize_hex_color("1F3A5F") == "#1f3a5f"
    assert normalize_hex_color("red") == ""
    assert normalize_hex_color("#12345") == ""
    assert normalize_hex_color("#112233; background:url(x)") == ""


def test_brand_color_contrast_fallback():
    dark = button_colors("#1f3a5f")
    assert dark["background"] == "#1f3a5f" and dark["text"] == "#ffffff"
    light = button_colors("#ffe680")
    assert light["text"] == "#111111"
    mid = button_colors("#787878")
    assert mid["background"] == DEFAULT_BRAND_COLOR
    assert button_colors("")["background"] == DEFAULT_BRAND_COLOR
    for color in ("#1f3a5f", "#ffe680", "#787878", "", "bogus"):
        chosen = button_colors(color)
        assert contrast_ratio(chosen["background"], chosen["text"]) >= 4.5


# --- templates -------------------------------------------------------------


def test_templates_use_fixed_wording_and_display_name():
    xml = _text()
    assert "Employee Sign In" in xml
    assert "branding['welcome']" in xml
    assert "Not an employee? Visit" in xml
    assert "This is an internal system for" in xml
    assert "hosted and managed by" in xml
    assert 'href="https://www.optivantagesolutions.com"' in xml
    assert "We couldn't sign you in." in xml
    assert "please contact" in xml
    assert "Microsoft" not in xml
    assert "branding['homepage']" in xml and xml.count("t-if=") >= 2
    assert "branding['description']" in xml


def test_templates_have_no_password_passkey_reset_or_signup():
    root = ET.fromstring(_text())
    assert not list(root.iter("input"))
    assert not list(root.iter("form"))
    xml = _text().lower()
    for forbidden in ("password", "passkey", "reset_password", "signup", "webauthn"):
        assert forbidden not in xml


def test_templates_are_accessible_and_self_contained():
    xml = _text()
    assert "t-att-alt=" in xml and "branding['logo_alt']" in xml
    assert 'name="viewport"' in xml
    css = (ADDON_ROOT / "static" / "src" / "css" / "branded_login.css").read_text()
    assert ":focus-visible" in css
    assert "@media (max-width: 480px)" in css
    assert "http://" not in css and "https://" not in css
    assert "fonts.googleapis" not in xml


def test_settings_are_admin_only_and_have_no_text_override():
    xml = _text(ADDON_ROOT / "views" / "res_config_settings_views.xml")
    assert 'groups="base.group_system"' in xml
    model = (ADDON_ROOT / "models" / "res_company.py").read_text(encoding="utf-8")
    for field in (
        "entra_login_display_name",
        "entra_login_logo",
        "entra_login_description",
        "entra_login_homepage_url",
        "entra_login_support_contact",
        "entra_login_brand_color",
    ):
        assert field in model
    assert model.count('groups="base.group_system"') == 6
    assert "entra_login_welcome" not in model


def test_repo_uses_neutral_example_data():
    for path in list((ADDON_ROOT / "tests").glob("*.py")) + list(
        (ADDON_ROOT / "views").glob("*.xml")
    ):
        text = path.read_text(encoding="utf-8").lower()
        for client in ("icon" + " plumbing", "icon" + " knobs", "thr" + "ive"):
            assert client not in text, f"{client} in {path.name}"


# --- failures --------------------------------------------------------------


def test_failure_classification():
    assert classify_callback_error("access_denied", "AADSTS50105: not assigned") == "not_assigned"
    assert classify_callback_error("access_denied", "user cancelled") == "cancelled"
    assert classify_callback_error("server_error", "") == "generic"
    assert classify_match_error("user_not_found") == "no_match"
    assert classify_match_error("user_inactive") == "no_match"
    assert classify_match_error("token_expired") == "generic"


def test_callback_renders_error_page_for_failures_when_branded():
    src = (ADDON_ROOT / "controllers" / "main.py").read_text(encoding="utf-8")
    assert "classify_callback_error(error, error_description)" in src
    assert 'classify_match_error(exc.code), f"user match' in src
    assert src.count("_signin_error_page(") >= 8
    error_template = _text()
    assert "AADSTS" not in error_template


def test_strict_password_refusal_still_redirects():
    src = (ADDON_ROOT / "controllers" / "main.py").read_text(encoding="utf-8")
    assert 'return _login_error_redirect("password_disabled")' in src
    assert 'request.params.get("entra_error") != "password_disabled"' in src


# --- break-glass restore ---------------------------------------------------


def test_break_glass_disable_restores_prior_strict_state():
    src = (ADDON_ROOT / "models" / "res_users.py").read_text(encoding="utf-8")
    assert "STRICT_BEFORE_BREAK_GLASS_PARAM" in src
    assert '"Strict mode restored."' in src


@pytest.mark.parametrize(
    "name,article",
    [
        ("Alpha Company", "an"),
        ("Example Company", "an"),
        ("Iris Company", "an"),
        ("Omega Company", "an"),
        ("Union Example", "an"),
        ("example company", "an"),
        ("Bravo Company", "a"),
        ("North Company", "a"),
    ],
)
def test_article_before_display_name(name, article):
    assert resolve_branding(display_name=name)["article"] == article
    assert resolve_branding(company_name=name)["article"] == article


def test_templates_use_dynamic_article_before_display_name():
    import re

    found = 0
    for path in (ADDON_ROOT / "views").glob("*.xml"):
        root = ET.parse(path).getroot()
        for node in root.iter("t"):
            if node.get("t-out") not in ("branding['display_name']", "branding['welcome']"):
                continue
            # Find the text immediately before this display name.
            for parent in root.iter():
                children = list(parent)
                if node in children:
                    index = children.index(node)
                    if index == 0:
                        before = parent.text or ""
                        previous = None
                    else:
                        previous = children[index - 1]
                        before = previous.tail or ""
                    assert not re.search(r"\b(?:a|an)\s*$", before, re.IGNORECASE), path.name
                    if previous is not None and previous.get("t-out") == "branding['article']":
                        found += 1
    assert found == 1
    errors = ET.parse(TEMPLATES).getroot().find("template[@id='branded_signin_error']")
    assert errors is not None
    rendered = {}
    for name in ("Example Company", "North Company"):
        values = resolve_branding(display_name=name)
        tree = ET.parse(TEMPLATES).getroot()
        for node in tree.iter("t"):
            if node.get("t-out") == "branding['article']":
                node.text = values["article"]
            elif node.get("t-out") == "branding['display_name']":
                node.text = values["display_name"]
        error = tree.find("template[@id='branded_signin_error']")
        rendered[name] = " ".join("".join(error.itertext()).split())
    assert "If you're an Example Company employee" in rendered["Example Company"]
    assert "If you're a North Company employee" in rendered["North Company"]
