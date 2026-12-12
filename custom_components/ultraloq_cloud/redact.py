"""Redact PINs, key cards, passwords, and tokens before they leave the process."""

from __future__ import annotations

import logging
import re
from typing import Any

_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+")
_QUOTED_SECRET = re.compile(
    r"(?i)([\"'](?:password|pin|token|cardid|card_id|lock_password|"
    r"captcha_token|x-token|x_token)[\"']\s*:\s*[\"'])(.*?)([\"'])"
)
_SECRET_KEY = re.compile(
    r"(password|token|pin|cardid|card_id|lock_password|captcha_token)",
    re.IGNORECASE,
)

_INSTALLED = False


def is_secret_key(key: str) -> bool:
    """Return True when a mapping key holds a credential or PIN."""
    lowered = key.lower().replace("-", "_")
    if lowered in {
        "password",
        "pin",
        "token",
        "cardid",
        "card_id",
        "lock_password",
        "captcha_token",
        "x_token",
    }:
        return True
    return bool(_SECRET_KEY.search(lowered)) and "fingerprint" not in lowered


def redact_text(text: str) -> str:
    """Remove secret-shaped values from a log line."""

    def _keep(match: re.Match[str]) -> str:
        return f"{match.group(1)}<redacted>{match.group(3)}"

    scrubbed = _QUOTED_SECRET.sub(_keep, text)
    return _JWT.sub("<redacted>", scrubbed)


def redact(value: Any) -> Any:
    """Return a copy of ``value`` with secret fields and JWTs removed."""
    if isinstance(value, dict):
        scrubbed: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and is_secret_key(key):
                scrubbed[key] = "<redacted>"
            else:
                scrubbed[key] = redact(item)
        return scrubbed
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, str):
        return _JWT.sub("<redacted>", value)
    return value


class SecretLogFilter(logging.Filter):
    """Drop PIN, password, and token values from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        lowered = message.lower()
        if not any(
            hint in lowered
            for hint in ("pin", "password", "token", "cardid", "card_id", "eyj")
        ):
            return True
        scrubbed = redact_text(message)
        if scrubbed != message:
            record.msg = scrubbed
            record.args = ()
        return True


def install_secret_log_filter() -> None:
    """Install the redaction filter once on the root logger."""
    global _INSTALLED
    if _INSTALLED:
        return
    logging.getLogger().addFilter(SecretLogFilter())
    _INSTALLED = True
