# SPDX-License-Identifier: Apache-2.0
"""Pure helpers for the branded sign-in page (no Odoo imports, unit-testable)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

DEFAULT_BRAND_COLOR = "#1f3a5f"
DEFAULT_DISPLAY_NAME = "your workspace"
DEFAULT_SUPPORT_CONTACT = "support@optivantagesolutions.com"
OPTIVANTAGE_URL = "https://www.optivantagesolutions.com"

_HEX_RE = re.compile(r"^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

# Failure kinds shown on the friendly error page. The page text is the same for
# every kind; the kind is only logged server-side.
FAILURE_KINDS = ("no_match", "not_assigned", "cancelled", "generic")

_NO_MATCH_CODES = frozenset(
    {"user_not_found", "user_inactive", "user_not_internal", "ambiguous_user"}
)


def normalize_hex_color(value: str | None) -> str:
    """Return a lowercase `#rrggbb` color, or `""` when the value is not a hex color."""
    if not value:
        return ""
    text = str(value).strip()
    if not _HEX_RE.match(text):
        return ""
    digits = text.lstrip("#").lower()
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    return f"#{digits}"


def _channel(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(color: str) -> float:
    digits = normalize_hex_color(color).lstrip("#") or "000000"
    r, g, b = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(color_a: str, color_b: str) -> float:
    la, lb = relative_luminance(color_a), relative_luminance(color_b)
    lighter, darker = max(la, lb), min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


def button_colors(brand_color: str | None) -> dict[str, str]:
    """Pick the button background, text color and accent.

    Uses the brand color when it gives readable text (white or near-black, at
    least 4.5:1). Otherwise falls back to the default dark color. The accent is
    the brand color when it is visible on white, else the button background.
    """
    brand = normalize_hex_color(brand_color)
    background = brand or DEFAULT_BRAND_COLOR
    white_ratio = contrast_ratio(background, "#ffffff")
    dark_ratio = contrast_ratio(background, "#111111")
    if max(white_ratio, dark_ratio) < 4.5:
        background = DEFAULT_BRAND_COLOR
        white_ratio = contrast_ratio(background, "#ffffff")
        dark_ratio = contrast_ratio(background, "#111111")
    text = "#ffffff" if white_ratio >= dark_ratio else "#111111"
    accent = brand if brand and contrast_ratio(brand, "#ffffff") >= 1.6 else background
    return {"background": background, "text": text, "accent": accent}


def safe_homepage_url(value: str | None) -> str:
    """Return an http(s) URL, adding https:// when the scheme is missing, else `""`."""
    if not value:
        return ""
    raw = str(value)
    if any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in raw):
        return ""
    text = raw.strip()
    if not text or any(ch.isspace() for ch in text):
        return ""
    if "://" not in text:
        if ":" in text.split("/", 1)[0]:
            return ""
        text = "https://" + text
    try:
        parts = urlsplit(text)
        hostname = parts.hostname
        _ = parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc or not hostname:
        return ""
    return text


def indefinite_article(display_name: str) -> str:
    """Return the article used before a display name."""
    first = (display_name or "").strip()[:1].lower()
    return "an" if first and first in "aeiou" else "a"


WELCOME_HEADLINE_MAX_LENGTH = 120


def welcome_text(display_name: str, headline=None) -> str:
    """Use the optional plain-text headline, or 'Welcome to {display name}'."""
    custom = " ".join(str(headline).split()) if headline else ""
    if custom:
        return str(custom[:WELCOME_HEADLINE_MAX_LENGTH])
    return f"Welcome to {display_name}"


def _clean(value) -> str:
    return str(value).strip() if value else ""


def resolve_branding(
    *,
    display_name=None,
    company_name=None,
    description=None,
    homepage_url=None,
    company_website=None,
    support_contact=None,
    welcome_headline=None,
    environment_label=None,
    environment_banner=None,
) -> dict:
    """Apply the fixed fallbacks for the branded sign-in page.

    display name -> company name -> "your workspace"
    homepage -> company website -> hidden
    support contact -> Optivantage Solutions contact
    """
    name = _clean(display_name) or _clean(company_name) or DEFAULT_DISPLAY_NAME
    homepage = safe_homepage_url(homepage_url) or safe_homepage_url(company_website)
    env_label = _clean(environment_label)
    env_banner = _clean(environment_banner)
    welcome = welcome_text(name, welcome_headline)
    if env_label and env_label.casefold() not in welcome.casefold():
        welcome = f"{welcome} ({env_label})"
    return {
        "display_name": name,
        "welcome": welcome,
        "description": _clean(description),
        "homepage": homepage,
        "support_contact": _clean(support_contact) or DEFAULT_SUPPORT_CONTACT,
        "logo_alt": f"{name} logo",
        "article": indefinite_article(name),
        "environment_label": env_label,
        "environment_banner": env_banner,
        "is_staging": bool(env_label),
    }


def classify_callback_error(error: str | None, description: str | None) -> str:
    """Classify an error returned by Microsoft on the callback."""
    text = f"{error or ''} {description or ''}"
    if "AADSTS50105" in text or "AADSTS50020" in text:
        return "not_assigned"
    if (error or "").strip().lower() == "access_denied":
        return "cancelled"
    return "generic"


def classify_match_error(code: str | None) -> str:
    if code in _NO_MATCH_CODES:
        return "no_match"
    return "generic"
