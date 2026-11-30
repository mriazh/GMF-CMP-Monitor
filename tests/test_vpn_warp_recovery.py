"""Bounded WARP recovery contract: service restart, mode-aware validation."""

from __future__ import annotations

import logging
import sys
from types import SimpleNamespace

import pytest

from config import load_settings
from vpn import WarpClient, WarpError

BASE_ENV = {
    "CMP_CAS_URL": "https://ep.iotcc.telkomsel.com/cas/login",
    "CMP_PRODUCTS_URL": "https://ep.iotcc.telkomsel.com/#!products",
    "CMP_DASHBOARD_URL": "https://ep.iotcc.telkomsel.com/#!dashboard",
    "CMP_USERNAME": "cmp-user",
    "CMP_PASSWORD": "cmp-pass",
    "IMAP_USERNAME": "imap-user",
    "IMAP_PASSWORD": "imap-pass",
    "WARP_MODE": "warp",
    "WARP_CLI_PATH": "warp-cli",
    "CHECKPOINT_TRAC_PATH": "trac",
}


def settings(**overrides):
    values = {**BASE_ENV, "HEADLESS": "false", **overrides}
    return load_settings(env=values)


class Recorder:
    """Runner double recording every command and returning scripted results."""

    def __init__(self, results):
        self.calls: list[list[str]] = []
        self.results = list(results)

    def __call__(self, command, **kwargs):
        self.calls.append(list(command))
        if self.results:
            outcome = self.results.pop(0)
        else:
            outcome = SimpleNamespace(returncode=0, stdout="", stderr="")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def connect_failure():
    return SimpleNamespace(returncode=1, stdout="", stderr="connect failed")


def status_disconnected():
    return SimpleNamespace(returncode=0, stdout="Status update: Disconnected\n", stderr="")


def status_connected(mode: str = "Warp"):
    return SimpleNamespace(returncode=0, stdout=f"Status update: Connected\nMode: {mode}\n", stderr="")


def service_commands(calls: list[list[str]]) -> list[list[str]]:
    return [call for call in calls if call[1:2] == ["service"] or "sc.exe" in call[0] or "Restart-Service" in " ".join(call)]


class TestWindowsServiceRecovery:
    def test_repeated_windows_connect_failures_restart_explicit_service(
        self, monkeypatch, caplog
    ):
        monkeypatch.setattr(sys, "platform", "win32")
        caplog.set_level(logging.INFO)
        recorder = Recorder(
            [
                status_disconnected(),
                connect_failure(),
                SimpleNamespace(returncode=0, stdout="", stderr=""),  # service restart
                status_connected(),
            ]
        )
        client = WarpClient(
            settings(WARP_RETRY_LIMIT="2", WARP_STATUS_POLL_INTERVAL_SECONDS="0.1"),
            runner=recorder,
            sleeper=lambda _s: None,
        )

        client.connect()

        restarts = service_commands(recorder.calls)
        assert restarts, f"expected a Windows service restart, got {recorder.calls}"
        joined = " ".join(" ".join(call) for call in restarts)
        assert "Cloudflare One Client" in joined or "CloudflareWARP" in joined
        assert client.owned is True
        assert "restarted windows warp service" in caplog.text.lower()

    def test_service_recovery_is_bounded(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        recorder = Recorder([status_disconnected()] + [connect_failure()] * 20)
        client = WarpClient(
            settings(WARP_RETRY_LIMIT="2", WARP_STATUS_POLL_INTERVAL_SECONDS="0.1"),
            runner=recorder,
            sleeper=lambda _s: None,
        )

        with pytest.raises(WarpError):
            client.connect()

        assert len(service_commands(recorder.calls)) <= 2
        assert len([c for c in recorder.calls if c[1:2] == ["connect"]]) <= 4

    def test_non_windows_never_restarts_windows_service(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        recorder = Recorder([status_disconnected()] + [connect_failure()] * 10)
        client = WarpClient(
            settings(WARP_RETRY_LIMIT="2", WARP_STATUS_POLL_INTERVAL_SECONDS="0.1"),
            runner=recorder,
            sleeper=lambda _s: None,
        )

        with pytest.raises(WarpError):
            client.connect()

        assert service_commands(recorder.calls) == []

    def test_service_restart_access_denied_logs_elevation_hint(
        self, monkeypatch, caplog
    ):
        monkeypatch.setattr(sys, "platform", "win32")
        caplog.set_level(logging.INFO)
        denied = SimpleNamespace(
            returncode=1, stdout="", stderr="Access denied. Run as administrator."
        )
        recorder = Recorder(
            [status_disconnected(), connect_failure(), denied, connect_failure(), connect_failure()]
        )
        client = WarpClient(
            settings(WARP_RETRY_LIMIT="2", WARP_STATUS_POLL_INTERVAL_SECONDS="0.1"),
            runner=recorder,
            sleeper=lambda _s: None,
        )

        with pytest.raises(WarpError):
            client.connect()

        assert "administrator" in caplog.text.lower() or "elevat" in caplog.text.lower()
        assert "connect failed" in caplog.text.lower() or "warp connect failed" in caplog.text.lower()

    def test_explicit_service_recovery_hook_used_when_configured(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        events: list[str] = []

        def hook():
            events.append("service-restart")

        recorder = Recorder(
            [status_disconnected(), connect_failure(), status_connected()]
        )
        client = WarpClient(
            settings(WARP_RETRY_LIMIT="2", WARP_STATUS_POLL_INTERVAL_SECONDS="0.1"),
            runner=recorder,
            sleeper=lambda _s: None,
            service_recovery=hook,
        )

        client.connect()

        assert events == ["service-restart"]
        assert client.owned is True

    def test_no_wildcard_process_kill_commands(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        recorder = Recorder([status_disconnected()] + [connect_failure()] * 10)
        client = WarpClient(
            settings(WARP_RETRY_LIMIT="2", WARP_STATUS_POLL_INTERVAL_SECONDS="0.1"),
            runner=recorder,
            sleeper=lambda _s: None,
        )

        with pytest.raises(WarpError):
            client.connect()

        for call in recorder.calls:
            joined = " ".join(call).lower()
            assert "taskkill" not in joined
            assert "/im" not in joined
            assert "stop-process" not in joined


class TestModeAwareValidation:
    def test_warp_mode_does_not_require_socks5(self, monkeypatch):
        def fake_getaddrinfo(*args, **kwargs):
            raise AssertionError("DNS lookup must not run in warp mode")

        monkeypatch.setattr("vpn.socket.getaddrinfo", fake_getaddrinfo)
        recorder = Recorder([status_connected("Warp")])
        client = WarpClient(
            settings(WARP_MODE="warp", WARP_CONNECT_TIMEOUT_SECONDS="1"),
            runner=recorder,
            sleeper=lambda _s: None,
            opener=lambda *a, **k: _TraceResponse("warp=on\nip=203.0.113.9\nloc=ID\n"),
        )
        client.validate()
        assert client.owned is False

    def test_proxy_mode_validates_socks5(self, monkeypatch):
        monkeypatch.setattr("vpn.socket.socket", _make_fake_socket())
        recorder = Recorder([status_connected("Proxy")])
        client = WarpClient(
            settings(WARP_MODE="proxy", WARP_CONNECT_TIMEOUT_SECONDS="1"),
            runner=recorder,
            sleeper=lambda _s: None,
        )

        client.validate()

    def test_proxy_mode_socks5_failure_raises(self, monkeypatch):
        def boom(*args, **kwargs):
            raise OSError("connection refused")

        monkeypatch.setattr("vpn.socket.socket", boom)
        recorder = Recorder([status_connected("Proxy")])
        client = WarpClient(
            settings(WARP_MODE="proxy", WARP_CONNECT_TIMEOUT_SECONDS="1"),
            runner=recorder,
            sleeper=lambda _s: None,
        )

        from vpn import WarpValidationError

        with pytest.raises(WarpValidationError):
            client.validate()


class _TraceResponse:
    def __init__(self, body: str) -> None:
        self._body = body
        self.status = 200

    def read(self) -> bytes:
        return self._body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make_fake_socket():
    class FakeSocket:
        def __init__(self, *args, **kwargs):
            self._responses = [b"\x05\x00", b"\x05\x00\x00\x01", b"warp=on\n"]

        def settimeout(self, _t):
            pass

        def connect(self, _addr):
            pass

        def sendall(self, _data):
            pass

        def recv(self, _n):
            return self._responses.pop(0) if self._responses else b""

        def close(self):
            pass

    return FakeSocket