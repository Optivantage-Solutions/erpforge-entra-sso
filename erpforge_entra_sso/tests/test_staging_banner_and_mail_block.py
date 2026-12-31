# SPDX-License-Identifier: Apache-2.0
"""Unit tests for config-driven environment/staging ribbon and outgoing mail block."""

from __future__ import annotations

import sys
from pathlib import Path
from xml.etree import ElementTree as ET

_ADDON_DIR = Path(__file__).resolve().parents[1]
if str(_ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(_ADDON_DIR))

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

REPO_ROOT = Path(__file__).resolve().parents[1]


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


def test_environment_banner_xml_is_valid():
    xml_path = REPO_ROOT / "views" / "environment_banner.xml"
    tree = ET.parse(xml_path)
    root = tree.getroot()
    assert root.tag == "odoo"
    text = xml_path.read_text(encoding="utf-8")
    assert "erpforge-environment-ribbon" in text
    assert "noindex, nofollow, noarchive" in text
