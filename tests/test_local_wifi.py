import io
import ipaddress
from types import SimpleNamespace
from unittest.mock import Mock

import search_server


def test_wifi_requires_local_opt_in(tmp_path, monkeypatch):
    monkeypatch.setattr(search_server, "ROOT", tmp_path)
    monkeypatch.setattr(search_server, "HOST", "127.0.0.1")
    monkeypatch.setattr(search_server, "PORT", 8766)
    monkeypatch.setattr(search_server.shared_data, "read_only", lambda: True)
    monkeypatch.delenv("ZIPPICK_PUBLIC_DEPLOYMENT", raising=False)
    listener = Mock()
    monkeypatch.setattr(search_server, "WifiSearchServer", listener)
    config = tmp_path / ".env.wifi"
    assert search_server.local_wifi_server() is None
    for address in ("0.0.0.0/0", "192.168.1.2/8", "invalid"):
        config.write_text(address)
        assert search_server.local_wifi_server() is None
    config.write_text("192.168.1.2/24\n")
    monkeypatch.setenv("ZIPPICK_PUBLIC_DEPLOYMENT", "1")
    assert search_server.local_wifi_server() is None
    listener.assert_not_called()
    monkeypatch.delenv("ZIPPICK_PUBLIC_DEPLOYMENT")
    assert search_server.local_wifi_server() is listener.return_value
    listener.assert_called_once_with(ipaddress.IPv4Interface("192.168.1.2/24"), 8766)
    listener.side_effect = OSError("Wi-Fi disconnected")
    assert search_server.local_wifi_server() is None


def test_wifi_only_accepts_same_subnet():
    server = search_server.WifiSearchServer.__new__(search_server.WifiSearchServer)
    server.network = ipaddress.IPv4Network("192.168.1.0/24")
    assert server.verify_request(None, ("192.168.1.45", 54321))
    assert not server.verify_request(None, ("192.168.2.45", 54321))


def test_wifi_checks_host_and_blocks_admin_before_dispatch():
    for path, host, allowed in (
        ("/", "192.168.1.2:8766", True),
        ("/api/budget-candidates", "192.168.1.2:8766", True),
        ("/", "example.org:8766", False),
        ("/api/admin/apartment-leaders/recalculate", "192.168.1.2:8766", False),
        ("http://192.168.1.2:8766/api/admin/test", "192.168.1.2:8766", False),
    ):
        handler = search_server.WifiHandler.__new__(search_server.WifiHandler)
        handler.server = SimpleNamespace(server_address=("192.168.1.2", 8766))
        handler.raw_requestline = f"GET {path} HTTP/1.1\r\n".encode()
        handler.rfile = io.BytesIO(f"Host: {host}\r\nX-Forwarded-For: 127.0.0.1\r\n\r\n".encode())
        handler.send_error = Mock()
        assert handler.parse_request() is allowed
        if allowed:
            assert "X-Forwarded-For" not in handler.headers
        else:
            handler.send_error.assert_called_once_with(403)
