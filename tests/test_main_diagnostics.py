"""Fatal-failure diagnostics contract for the main entry point (offline)."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

TEST_ENV = {
    "CMP_CAS_URL": "https://ep.iotcc.telkomsel.com/cas/login?ticket=ST-secret",
    "CMP_PRODUCTS_URL": "https://ep.iotcc.telkomsel.com/#!products",
    "CMP_DASHBOARD_URL": "https://ep.iotcc.telkomsel.com/#!dashboard",
    "CMP_USERNAME": "test_user",
    "CMP_PASSWORD": "test_pass",
    "IMAP_USERNAME": "imap_user",
    "IMAP_PASSWORD": "imap_pass",
    "IMAP_HOST": "mail.company.local",
    "IMAP_PORT": "993",
    "IMAP_TLS_MODE": "imaps",
    "IMAP_VERIFY_TLS": "true",
    "IMAP_MAILBOX": "INBOX",
    "OTP_SUBJECT": "CMP - YOUR TOKEN",
    "RUN_START_TIMEZONE": "Asia/Jakarta",
    "HEADLESS": "false",
    "LOG_LEVEL": "INFO",
    "WARP_MODE": "warp",
}



def diagnostic_lines(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if "error_code=" in record.getMessage()]


def run_main_with_auth_failure(caplog, tmp_path: Path, monkeypatch, exc: Exception):
    import main

    monkeypatch.setattr("main._diagnostics_log_dir", lambda: tmp_path)
    caplog.set_level(logging.INFO)
    mock_page = MagicMock()
    mock_page.url = "https://ep.iotcc.telkomsel.com/cas/login?ticket=ST-secret"

    with patch("main.sync_playwright") as mock_sync:
        mock_playwright = MagicMock()
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_sync.return_value.start.return_value = mock_playwright
        mock_playwright.firefox.launch.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        with patch("main.ImapClient") as mock_imap_class:
            mock_imap_class.return_value = MagicMock()
            with patch("main.authenticate_cmp", side_effect=exc):
                result = main.main(env=TEST_ENV)

    return result


class TestMainFatalDiagnostics:
    def test_auth_failure_emits_diagnostics(self, tmp_path: Path, caplog, monkeypatch):
        from cmp_auth import AuthenticationError

        result = run_main_with_auth_failure(
            caplog, tmp_path, monkeypatch, AuthenticationError("Auth failed")
        )

        assert result == 1
        lines = diagnostic_lines(caplog)
        assert any("error_code=AUTH_FATAL" in line for line in lines)
        joined = "\n".join(lines)
        assert "stage=authentication failed" in joined
        assert "ST-secret" not in joined
        assert "test_pass" not in joined

    def test_unexpected_failure_emits_diagnostics(self, tmp_path: Path, caplog, monkeypatch):
        result = run_main_with_auth_failure(
            caplog, tmp_path, monkeypatch, RuntimeError("unexpected boom")
        )

        assert result == 1
        lines = diagnostic_lines(caplog)
        assert any("error_code=MONITOR_FATAL" in line for line in lines)

    def test_recovery_failure_emits_diagnostics(self, tmp_path: Path, caplog, monkeypatch):
        from dashboard_monitor import RecoveryError

        result = run_main_with_auth_failure(
            caplog, tmp_path, monkeypatch, RecoveryError("dashboard recovery failed")
        )

        assert result == 1
        lines = diagnostic_lines(caplog)
        assert any("error_code=RECOVERY_FATAL" in line for line in lines)

    def test_keyboard_interrupt_emits_no_diagnostics(self, tmp_path: Path, caplog, monkeypatch):
        result = run_main_with_auth_failure(caplog, tmp_path, monkeypatch, KeyboardInterrupt())

        assert result == 0
        assert diagnostic_lines(caplog) == []

    def test_frozen_log_dir_is_beside_executable(self, monkeypatch):
        import main

        monkeypatch.setattr(main.sys, "frozen", True, raising=False)
        monkeypatch.setattr(main.sys, "executable", "/opt/gmf/GMF-CMP-Monitor.exe")

        expected = main.Path(main.sys.executable).resolve().parent / "logs"
        assert main._diagnostics_log_dir() == expected

    def test_dev_log_dir_is_base_dir_logs(self, monkeypatch):
        import main

        monkeypatch.setattr(main.sys, "frozen", False, raising=False)

        assert main._diagnostics_log_dir() == main.BASE_DIR / "logs"