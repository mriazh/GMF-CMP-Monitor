"""Failure-diagnostics contract for unrecovered dashboard monitor failures."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from config import SecretValue, Settings
from dashboard_monitor import ContinuousMonitor, RecoveryError, RecoveryExhaustedError
from tests.test_dashboard_monitor import FakeClock, FakeOtpProvider, FakePage


def make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "cas_url": "https://ep.iotcc.telkomsel.com/cas/login",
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
        "recovery_retry_limit": 1,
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


class TestMonitorFailureDiagnostics:
    def test_exhausted_recovery_emits_diagnostics(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("dashboard_monitor._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        page = FakePage("https://unknown.example.com/")
        monitor = ContinuousMonitor(
            settings=make_settings(), page=page, otp_provider=FakeOtpProvider(), clock=FakeClock()
        )

        with pytest.raises(RecoveryExhaustedError):
            monitor.monitor_once()

        lines = diagnostic_lines(caplog)
        assert any("error_code=MONITOR_RECOVERY_EXHAUSTED" in line for line in lines)
        joined = "\n".join(lines)
        assert "stage=recovering to dashboard" in joined
        assert "screenshot_path=" in joined
        for secret in ("test_user", "test_pass", "123456"):
            assert secret not in joined

    def test_unexpected_monitor_error_emits_diagnostics(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("dashboard_monitor._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)

        import dashboard_monitor as dm

        page = FakePage("https://ep.iotcc.telkomsel.com/#!dashboard")
        monitor = ContinuousMonitor(
            settings=make_settings(recovery_retry_limit=3),
            page=page,
            otp_provider=FakeOtpProvider(),
            clock=FakeClock(),
        )

        original_classify = dm.classify_state
        dm.classify_state = lambda _page: (_ for _ in ()).throw(RuntimeError("page exploded"))
        try:
            with pytest.raises(RecoveryError):
                monitor.monitor_once()
        finally:
            dm.classify_state = original_classify

        lines = diagnostic_lines(caplog)
        assert any("error_code=MONITOR_ERROR" in line for line in lines)
        assert "exception_type=" in "\n".join(lines)

    def test_successful_cycle_emits_no_diagnostics(
        self, tmp_path: Path, caplog, monkeypatch
    ):
        monkeypatch.setattr("dashboard_monitor._diagnostics_log_dir", lambda: tmp_path)
        caplog.set_level(logging.INFO)
        page = FakePage("https://unknown.example.com/")
        page.set_menu_visible(True)
        monitor = ContinuousMonitor(
            settings=make_settings(recovery_retry_limit=3, navigation_timeout_ms=30000),
            page=page,
            otp_provider=FakeOtpProvider(),
            clock=FakeClock(),
        )

        assert monitor.monitor_once() is True
        assert diagnostic_lines(caplog) == []
        assert list(tmp_path.iterdir()) == []