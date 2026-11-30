"""Failure-diagnostics contract for cmp_auth stages (offline, fakes only)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from cmp_auth import AuthenticationError, authenticate_cmp
from config import SecretValue, Settings
from tests.test_cmp_auth import FakeClock, FakeOtpProvider, FakePage


def make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "cas_url": "https://ep.iotcc.telkomsel.com/cas/login?ticket=ST-secret",
        "cmp_products_url": "https://ep.iotcc.telkomsel.com/#!products",
        "cmp_dashboard_url": "https://ep.iotcc.telkomsel.com/#!dashboard",
        "cmp_username": SecretValue("test_user"),
        "cmp_password": SecretValue("test_pass"),
        "imap_host": "mail.company.local",
        "imap_port": 993,
        "imap_username": SecretValue("imap_user"),
        "imap_password": SecretValue("imap_pass"),
        "imap_tls_mode": "imaps",
        "imap_verify_tls": True,
        "imap_mailbox": "INBOX",
        "otp_subject": "CMP - YOUR TOKEN",
        "otp_poll_interval_seconds": 2,
        "otp_timeout_seconds": 120,
        "run_start_timezone": "Asia/Jakarta",
        "browser_timeout_ms": 30000,
        "navigation_timeout_ms": 100,
        "otp_form_timeout_ms": 100,
        "otp_clock_skew_tolerance_seconds": 120,
        "refresh_interval_seconds": 60,
        "recovery_retry_limit": 3,
        "recovery_backoff_seconds": 5,
        "headless": False,
        "firefox_executable_path": None,
        "runtime_artifact_dir": None,
        "browser_storage_state_path": None,
        "log_level": "INFO",
        "low_memory_mode": True,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def diagnostic_lines(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if "error_code=" in record.getMessage()]


def assert_no_secrets(text: str) -> None:
    for secret in ("test_user", "test_pass", "123456", "ST-secret"):
        assert secret not in text


class TestAuthFailureDiagnostics:
    def test_navigation_failure_emits_safe_diagnostics(self, tmp_path: Path, caplog, monkeypatch):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        page = FakePage()
        page.goto = lambda url, timeout=None, wait_until=None: (_ for _ in ()).throw(
            RuntimeError("nav blew up")
        )

        with pytest.raises(AuthenticationError):
            authenticate_cmp(
                settings=make_settings(), otp_provider=FakeOtpProvider(), page=page, clock=FakeClock()
            )

        lines = diagnostic_lines(caplog)
        assert any("error_code=AUTH_NAV_FAILED" in line for line in lines)
        joined = "\n".join(lines)
        assert "stage=navigating to CAS login page" in joined
        assert "exception_type=RuntimeError" in joined
        assert "screenshot_path=" in joined
        assert_no_secrets(joined)

    def test_initial_submit_failure_emits_safe_diagnostics(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        page = FakePage()
        page.set_submit_enabled(False)
        page.set_blur_enables_submit(False)

        def failing_press(selector, key):
            raise RuntimeError("Enter failed")

        page.press = failing_press

        with pytest.raises(AuthenticationError, match="Could not submit initial login form"):
            authenticate_cmp(
                settings=make_settings(), otp_provider=FakeOtpProvider(), page=page, clock=FakeClock()
            )

        lines = diagnostic_lines(caplog)
        assert any("error_code=AUTH_SUBMIT_FAILED" in line for line in lines)
        joined = "\n".join(lines)
        assert "submit_enabled=" in joined
        assert "submit_visible=" in joined
        assert_no_secrets(joined)

    def test_otp_wait_failure_emits_safe_diagnostics(self, tmp_path: Path, caplog, monkeypatch):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        page = FakePage()
        page.set_submit_enabled(False)
        page.set_blur_enables_submit(False)
        page.wait_for_selector = lambda selector, timeout=None, state=None: (_ for _ in ()).throw(
            RuntimeError("no otp form")
        )
        page.press = lambda selector, key: None
        page.click = lambda selector, timeout=None, **kwargs: None

        with pytest.raises(AuthenticationError):
            authenticate_cmp(
                settings=make_settings(), otp_provider=FakeOtpProvider(), page=page, clock=FakeClock()
            )

        lines = diagnostic_lines(caplog)
        assert any(
            "error_code=AUTH_OTP_WAIT_FAILED" in line
            or "error_code=AUTH_PRODUCTS_WAIT_FAILED" in line
            for line in lines
        )
        assert_no_secrets("\n".join(lines))

    def test_otp_submit_failure_emits_safe_diagnostics(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        page = FakePage()
        original_click = page.click

        def click_failing_otp(selector, timeout=None, **kwargs):
            if "_eventId_submit" in selector or selector in ("input[type='submit']", "button[type='submit']"):
                raise RuntimeError("otp click failed")
            original_click(selector, timeout=timeout, **kwargs)

        page.click = click_failing_otp
        page.press = lambda selector, key: (_ for _ in ()).throw(RuntimeError("no enter"))

        with pytest.raises(AuthenticationError, match="Could not submit OTP form"):
            authenticate_cmp(
                settings=make_settings(), otp_provider=FakeOtpProvider(), page=page, clock=FakeClock()
            )

        lines = diagnostic_lines(caplog)
        assert any("error_code=AUTH_OTP_SUBMIT_FAILED" in line for line in lines)
        assert_no_secrets("\n".join(lines))

    def test_products_wait_failure_emits_safe_diagnostics(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        settings = make_settings()
        page = FakePage()
        clock = FakeClock(start_time=1000.0)
        original_click = page.click

        def persistent_rejection_click(selector, timeout=None, **kwargs):
            original_click(selector, timeout=timeout)
            if selector == "#login input[name='_eventId_submit'][type='submit']":
                page._state = "otp_form"
                page.current_url = settings.cas_url
                page._otp_form_visible = True

        page.click = persistent_rejection_click

        with pytest.raises(AuthenticationError, match="OTP rejected"):
            authenticate_cmp(
                settings=settings, otp_provider=FakeOtpProvider(), page=page, clock=clock
            )

        lines = diagnostic_lines(caplog)
        assert any("error_code=AUTH_PRODUCTS_WAIT_FAILED" in line for line in lines)
        assert_no_secrets("\n".join(lines))

    def test_successful_login_emits_no_failure_diagnostics(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)

        result = authenticate_cmp(
            settings=make_settings(),
            otp_provider=FakeOtpProvider(),
            page=FakePage(),
            clock=FakeClock(),
        )

        assert result is True
        assert diagnostic_lines(caplog) == []
        assert list(tmp_path.iterdir()) == []


class TestSafeControlStateLogging:
    def test_disabled_submit_logs_control_state_without_values(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        page = FakePage()
        page.set_submit_enabled(False)
        page.set_blur_enables_submit(False)

        result = authenticate_cmp(
            settings=make_settings(), otp_provider=FakeOtpProvider(), page=page, clock=FakeClock()
        )

        assert result is True
        text = caplog.text
        assert "disabled=disabled" in text
        assert "enabled=" in text
        assert "ready=" in text
        assert "username_len=" in text
        assert "password_len=" in text
        assert "test_pass" not in text
        assert "test_user" not in text

    def test_failure_diagnostics_save_screenshot_when_page_supports_it(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)

        class ShotPage(FakePage):
            def __init__(self) -> None:
                super().__init__()
                self.shots: list[str] = []

            def screenshot(self, path: str, **kwargs: Any) -> bytes:
                self.shots.append(path)
                Path(path).write_bytes(b"png")
                return b"png"

        page = ShotPage()
        page.goto = lambda url, timeout=None, wait_until=None: (_ for _ in ()).throw(
            RuntimeError("boom")
        )

        with pytest.raises(AuthenticationError):
            authenticate_cmp(
                settings=make_settings(), otp_provider=FakeOtpProvider(), page=page, clock=FakeClock()
            )

        assert page.shots
        shot = Path(page.shots[0])
        assert shot.parent == tmp_path
        assert shot.name.startswith("err_AUTH_NAV_FAILED_")
        assert shot.suffix == ".png"
        assert shot.exists()

    def test_no_screenshot_artifacts_for_test_double_page(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr("cmp_auth._diagnostics_log_dir", lambda: tmp_path)
        page = FakePage()
        page.goto = lambda url, timeout=None, wait_until=None: (_ for _ in ()).throw(
            RuntimeError("boom")
        )

        with pytest.raises(AuthenticationError):
            authenticate_cmp(
                settings=make_settings(), otp_provider=FakeOtpProvider(), page=page, clock=FakeClock()
            )

        assert list(tmp_path.iterdir()) == []