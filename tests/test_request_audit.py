from datetime import datetime, timezone
from email.message import Message
from io import BytesIO
from unittest.mock import MagicMock, Mock

import request_audit
import search_server


def test_audit_logs_route_without_request_values_or_ip(capsys):
    today = [datetime(2026, 12, 27, tzinfo=timezone.utc)]
    audit = request_audit.RequestAudit(now=lambda: today[0])
    source = "203.0.113.5"
    audit.record("GET", "/api/reports/12345678-abcd-1234-5678-123456789abc?token=private", 404, source)
    audit.record("GET", "/unexpected/private?budget=19", 404, source)
    audit.record("GET", "/unexpected/private?budget=25", 404, source)
    audit.record("GET", "/unexpected/other", 404, source)
    log = capsys.readouterr().out
    path_ids = [line.split("path_id=")[1] for line in log.splitlines() if "path_id=" in line]
    assert path_ids[0] == path_ids[1] != path_ids[2]
    assert "route=saved-report" in log
    assert "route=unmatched" in log
    assert "private" not in log and "12345678-abcd" not in log and source not in log
    today[0] = today[0].replace(day=28)
    assert audit.source_label(source) not in log


def test_proxy_uses_last_forwarded_address_and_does_not_group_missing_addresses():
    headers = Message()
    headers.add_header("X-Forwarded-For", "198.51.100.2, 203.0.113.5")
    assert request_audit.request_source("127.0.0.1", headers, True) == "203.0.113.5"
    assert request_audit.request_source("192.0.2.123", headers, False) == "192.0.2.123"
    assert request_audit.request_source("127.0.0.1", Message(), True) is None


def test_unmatched_burst_blocks_one_source_and_expires(monkeypatch):
    clock = [10]
    audit = request_audit.RequestAudit(clock=lambda: clock[0])
    alert = Mock()
    monkeypatch.setattr(audit, "_alert", alert)
    for _ in range(30):
        assert audit.unknown_request("203.0.113.5") == 0
    assert audit.unknown_request("203.0.113.5") == 60
    assert audit.unknown_request("203.0.113.6") == 0
    assert audit.unknown_request("203.0.113.5") == 60
    alert.assert_called_once_with("source_blocked", 31)
    clock[0] += 60
    assert audit.unknown_request("203.0.113.5") == 0


def test_distributed_burst_alerts_once_during_cooldown(monkeypatch):
    audit = request_audit.RequestAudit(clock=lambda: 10)
    alert = Mock()
    monkeypatch.setattr(audit, "_alert", alert)
    for _ in range(83):
        assert audit.unknown_request(None) == 0
    alert.assert_called_once_with("unknown_requests", 80)


def test_admin_denials_alert_without_parameters(monkeypatch):
    audit = request_audit.RequestAudit(clock=lambda: 10)
    alert = Mock()
    monkeypatch.setattr(audit, "_alert", alert)
    for _ in range(12):
        audit.record("POST", "/api/admin/apartment-leaders/recalculate", 401, "203.0.113.5")
    alert.assert_called_once_with("admin_denied", 10)


def test_http_dispatch_preserves_known_api_and_other_client(monkeypatch, capsys):
    monkeypatch.setattr(search_server, "PUBLIC_REQUEST_AUDIT", True)
    monkeypatch.setattr(search_server, "REQUEST_AUDIT", request_audit.RequestAudit(clock=lambda: 10))
    monkeypatch.setattr(search_server, "_observe_source_revision", lambda: None)
    monkeypatch.setattr(search_server.report_store, "get", lambda *_args, **_kwargs: None)

    def call(path, method="GET", source="203.0.113.5"):
        handler = search_server.Handler.__new__(search_server.Handler)
        request = f"{method} {path} HTTP/1.0\r\nX-Forwarded-For: {source}\r\n\r\n"
        handler.rfile = BytesIO(request.encode())
        handler.wfile = BytesIO()
        handler.client_address = ("127.0.0.1", 54321)
        handler.handle_one_request()
        headers = handler.wfile.getvalue().split(b"\r\n\r\n", 1)[0]
        return int(headers.split()[1]), b"Retry-After: 60" in headers

    for i in range(30):
        assert call(f"/unregistered-{i}?token=do-not-log") == (404, False)
    assert call("/unregistered", "POST") == (429, True)
    assert call("/unregistered") == (429, True)
    assert call("/api/map-config")[0] == 200
    assert call("/api/reports/12345678-1234-1234-1234-123456789abc")[0] == 404
    assert call("/unregistered", source="203.0.113.6")[0] == 404
    stdout = capsys.readouterr().out
    assert "do-not-log" not in stdout
    assert "203.0.113.5" not in stdout
    assert "status=429 route=unmatched" in stdout
    assert "status=404 route=saved-report" in stdout


def test_email_contains_only_event_summary(monkeypatch):
    monkeypatch.setenv("ZIPPICK_SECURITY_ALERT_EMAIL", "owner@example.com")
    session_factory = MagicMock()
    post = session_factory.return_value.__enter__.return_value.post
    post.return_value.__enter__.return_value.status_code = 202
    monkeypatch.setattr(request_audit.requests, "Session", session_factory)
    assert request_audit.send_alert_email("source_blocked", 31) == "sent"
    url, = post.call_args.args
    assert url == request_audit.EMAIL_GATEWAY
    options = post.call_args.kwargs
    assert options["json"]["to"] == "owner@example.com"
    assert "31" in options["json"]["body"]
    assert not options["allow_redirects"]
