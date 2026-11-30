"""Failure diagnostics: local screenshots and secret-free structured log lines.

Every monitor/auth failure path calls :func:`capture_failure_diagnostics` so the
text log and a timestamped screenshot land in the same ``logs/`` directory.
Only non-secret facts are ever emitted: stable error code, stage, exception type,
sanitized URL (``scheme://host/path``), optional safe control-state fields, and
the screenshot path. Credentials, OTPs, query strings, fragments and form values
are never logged.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

log = logging.getLogger(__name__)

# Control-state keys are the only ``extra`` fields allowed through: they carry
# booleans/short state labels, never user input or credentials.
_SAFE_EXTRA_KEYS = frozenset(
    {
        "submit_disabled",
        "submit_enabled",
        "submit_visible",
        "username_visible",
        "password_visible",
        "otp_visible",
        "form_visible",
        "ready_state",
        "route",
        "submit_state",
        "note",
        "warp_connected",
    }
)

_CODE_UNSAFE = re.compile(r"[^A-Za-z0-9_]+")


def sanitize_url(url: object) -> str:
    """Return ``scheme://host/path`` for a URL, dropping query and fragment."""
    if not url or not isinstance(url, str):
        return ""
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return ""
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        return ""


def _safe_error_code(code: object) -> str:
    text = str(code or "UNKNOWN").strip()
    cleaned = _CODE_UNSAFE.sub("_", text).strip("_")
    return cleaned or "UNKNOWN"


def _safe_extra(extra: Mapping[str, Any] | None) -> dict[str, Any]:
    if not extra:
        return {}
    safe: dict[str, Any] = {}
    for key, value in extra.items():
        if key not in _SAFE_EXTRA_KEYS or not isinstance(value, (bool, int, float, str)):
            continue
        if isinstance(value, str) and len(value) > 32:
            continue
        safe[key] = value
    return safe


def _page_url(page: object) -> str:
    try:
        return sanitize_url(getattr(page, "url", ""))
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        return ""


def _save_screenshot(
    page: object, log_dir: Path, code: str, timestamp: str
) -> tuple[Path | None, str | None]:
    if page is None or not callable(getattr(page, "screenshot", None)):
        return None, None
    target = log_dir / f"err_{code}_{timestamp}.png"
    try:
        page.screenshot(path=str(target), full_page=True)
    except Exception as exc:  # noqa: BLE001 - best effort only
        return None, type(exc).__name__
    return target, None


def capture_failure_diagnostics(
    code: str,
    stage: str,
    exc: BaseException | None,
    page: object | None = None,
    log_dir: str | Path | None = None,
    extra: Mapping[str, Any] | None = None,
) -> Path | None:
    """Log one safe structured failure line and save a local screenshot.

    Returns the screenshot path, or ``None`` when no screenshot could be saved.
    Never raises: diagnostics run on the failure path.
    """
    error_code = _safe_error_code(code)
    directory = Path(log_dir) if log_dir is not None else Path("logs")
    now = datetime.now()
    timestamp = now.strftime("%Y%m%d_%H%M%S")

    screenshot_path: Path | None = None
    screenshot_error: str | None = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        screenshot_path, screenshot_error = _save_screenshot(
            page, directory, error_code, timestamp
        )
    except Exception as shot_exc:  # noqa: BLE001 - best effort only
        screenshot_error = type(shot_exc).__name__

    url = _page_url(page)
    exception_type = type(exc).__name__ if exc is not None else "None"

    fields = [
        f"error_code={error_code}",
        f"stage={stage}",
        f"exception_type={exception_type}",
        f"url={url}",
    ]
    fields.extend(f"{key}={value}" for key, value in _safe_extra(extra).items())
    fields.append(f"screenshot_path={screenshot_path}")
    if screenshot_error:
        fields.append(f"screenshot_error={screenshot_error}")

    log.error("Failure diagnostics: %s", " | ".join(fields))
    return screenshot_path