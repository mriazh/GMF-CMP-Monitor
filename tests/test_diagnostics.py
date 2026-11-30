"""Tests for failure screenshot capture and safe structured diagnostics."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import pytest

from diagnostics import capture_failure_diagnostics, sanitize_url


class ShotPage:
    """Playwright-like page that records screenshot calls."""

    def __init__(self, url: str, screenshot_error: Exception | None = None) -> None:
        self.url = url
        self.screenshot_error = screenshot_error
        self.screenshot_calls: list[tuple[str, dict[str, object]]] = []

    def screenshot(self, path: str, **kwargs: object) -> bytes:
        self.screenshot_calls.append((path, kwargs))
        if self.screenshot_error is not None:
            raise self.screenshot_error
        Path(path).write_bytes(b"fake-png")
        return b"fake-png"


class NoShotPage:
    """Page double without screenshot support."""

    url = "https://ep.iotcc.telkomsel.com/cas/login?ticket=ST-1"


class RaisingUrlPage:
    """Page double whose url property raises."""

    @property
    def url(self) -> str:
        raise RuntimeError("page closed")

    def screenshot(self, path: str, **kwargs: object) -> bytes:
        Path(path).write_bytes(b"fake-png")
        return b"fake-png"


def test_sanitize_url_strips_query_and_fragment() -> None:
    assert (
        sanitize_url("https://ep.iotcc.telkomsel.com/cas/login?ticket=ST-1#frag")
        == "https://ep.iotcc.telkomsel.com/cas/login"
    )
    assert sanitize_url("https://host/path") == "https://host/path"
    assert sanitize_url("") == ""


def test_capture_writes_timestamped_screenshot(tmp_path: Path) -> None:
    page = ShotPage("https://ep.iotcc.telkomsel.com/cas/login?ticket=ST-secret")
    log_dir = tmp_path / "logs"

    path = capture_failure_diagnostics(
        "AUTH_NAV_FAILED", "navigating", RuntimeError("boom"), page, log_dir
    )

    assert path is not None
    assert path.parent == log_dir
    assert path.name.startswith("err_AUTH_NAV_FAILED_")
    assert path.suffix == ".png"
    datetime.strptime(path.stem.rsplit("_", 2)[-2] + "_" + path.stem.rsplit("_", 1)[-1], "%Y%m%d_%H%M%S")
    assert path.read_bytes() == b"fake-png"
    assert page.screenshot_calls[0][1]["full_page"] is True


def test_capture_logs_structured_safe_fields(tmp_path: Path, caplog) -> None:
    page = ShotPage("https://ep.iotcc.telkomsel.com/cas/login?ticket=ST-secret#f")
    caplog.set_level(logging.INFO)

    path = capture_failure_diagnostics(
        "AUTH_LOGIN_FAILED",
        "submitting initial credentials form",
        TimeoutError("submit timed out"),
        page,
        tmp_path,
        extra={"submit_disabled": True, "submit_visible": False},
    )

    record = next(r for r in caplog.records if "error_code" in r.getMessage())
    message = record.getMessage()
    assert "error_code=AUTH_LOGIN_FAILED" in message
    assert "stage=submitting initial credentials form" in message
    assert "exception_type=TimeoutError" in message
    assert "url=https://ep.iotcc.telkomsel.com/cas/login" in message
    assert f"screenshot_path={path}" in message
    assert "submit_disabled=True" in message
    assert "submit_visible=False" in message
    assert "ST-secret" not in message
    assert "?" not in message


def test_capture_never_logs_secret_values(tmp_path: Path, caplog) -> None:
    page = ShotPage("https://ep.iotcc.telkomsel.com/cas/login")
    caplog.set_level(logging.INFO)

    capture_failure_diagnostics(
        "AUTH_OTP_FAILED",
        "submitting OTP form",
        RuntimeError("password=hunter2 otp=123456 token=ST-9"),
        page,
        tmp_path,
        extra={"password": "hunter2", "otp": "123456", "username": "user", "value": "x"},
    )

    text = "\n".join(record.getMessage() for record in caplog.records)
    for secret in ("hunter2", "123456", "ST-9", "user"):
        assert secret not in text
    assert "password" not in text
    assert "otp" not in text


def test_capture_without_screenshot_support(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.INFO)

    path = capture_failure_diagnostics(
        "AUTH_FAILED", "stage", RuntimeError("boom"), NoShotPage(), tmp_path
    )

    assert path is None
    assert "screenshot_path=None" in caplog.text
    assert list(tmp_path.iterdir()) == []


def test_capture_survives_screenshot_failure(tmp_path: Path, caplog) -> None:
    page = ShotPage("https://ep.iotcc.telkomsel.com/", screenshot_error=RuntimeError("closed"))
    caplog.set_level(logging.INFO)

    path = capture_failure_diagnostics("AUTH_FAILED", "stage", RuntimeError("boom"), page, tmp_path)

    assert path is None
    assert "screenshot_path=None" in caplog.text
    assert "screenshot_error=RuntimeError" in caplog.text


def test_capture_survives_url_failure(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.INFO)

    path = capture_failure_diagnostics(
        "AUTH_FAILED", "stage", RuntimeError("boom"), RaisingUrlPage(), tmp_path
    )

    assert path is not None
    assert "url=" in caplog.text



def test_capture_defaults_log_dir_to_cwd_logs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    page = ShotPage("https://ep.iotcc.telkomsel.com/")

    path = capture_failure_diagnostics("AUTH_FAILED", "stage", RuntimeError("boom"), page)

    assert path is not None
    assert path.parent == Path("logs")
    assert path.exists()


def test_capture_uses_extra_safe_fields_only(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.INFO)

    capture_failure_diagnostics(
        "AUTH_FAILED",
        "stage",
        RuntimeError("boom"),
        None,
        tmp_path,
        extra={"submit_state": "disabled", "note": "safe"},
    )

    assert "submit_state=disabled" in caplog.text
    assert "note=safe" in caplog.text


def test_capture_exception_message_is_not_logged(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.INFO)

    capture_failure_diagnostics(
        "AUTH_FAILED", "stage", RuntimeError("secret-in-message"), None, tmp_path
    )

    assert "secret-in-message" not in caplog.text
    assert "exception_type=RuntimeError" in caplog.text


@pytest.mark.parametrize(
    "code",
    ["AUTH_NAV_FAILED", "auth-nav-failed", "AUTH NAV", "../etc", ""],
)
def test_capture_sanitizes_error_code_for_filename(code: str, tmp_path: Path) -> None:
    page = ShotPage("https://ep.iotcc.telkomsel.com/")

    path = capture_failure_diagnostics(code, "stage", RuntimeError("boom"), page, tmp_path)

    assert path is not None
    assert path.parent == tmp_path
    stem_code = path.stem[len("err_"):].rsplit("_", 2)[0]
    assert stem_code and "/" not in stem_code and " " not in stem_code