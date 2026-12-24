import gzip
import io
import json
from collections import OrderedDict
from unittest import mock

import molit_transactions
import momentum_signals
import search_server


def _fake_handler(method="GET", headers=None, client_ip="127.0.0.1", body=b""):
    handler = search_server.Handler.__new__(search_server.Handler)
    handler.command = method
    handler.request_version = "HTTP/1.1"
    handler.headers = headers or {}
    handler.client_address = (client_ip, 54321)
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler._headers_buffer = []
    sent = {"status": None, "headers": {}}

    def send_response(code, message=None):
        sent["status"] = code

    def send_header(keyword, value):
        sent["headers"][keyword] = value

    def end_headers():
        pass

    handler.send_response = send_response
    handler.send_header = send_header
    handler.end_headers = end_headers
    return handler, sent


def test_client_ip_only_trusts_forwarded_for_from_proxy():
    h1, _ = _fake_handler(headers={"X-Forwarded-For": "203.0.113.9"}, client_ip="127.0.0.1")
    assert search_server._client_ip(h1) == "203.0.113.9"

    h2, _ = _fake_handler(headers={"X-Forwarded-For": "198.51.100.7"}, client_ip="198.51.100.2")
    assert search_server._client_ip(h2) == "198.51.100.2"

    h3, _ = _fake_handler(headers={"X-Forwarded-For": "not-an-ip"}, client_ip="127.0.0.1")
    assert search_server._client_ip(h3) == "127.0.0.1"


def test_rate_limit_evicts_oldest_bucket_instead_of_blocking_new_clients():
    with mock.patch.object(search_server, "RATE_LIMIT_MAX_CLIENTS", 3), \
         mock.patch.object(search_server.config, "PUBLIC_HEAVY_RATE_LIMIT", 5), \
         mock.patch.object(search_server.config, "PUBLIC_RATE_LIMIT_WINDOW_SECONDS", 60):
        search_server.RATE_LIMIT_BUCKETS.clear()
        for idx in range(5):
            allowed, retry = search_server._rate_limit_check(f"203.0.113.{idx}", "/api/budget-candidates", now=1000 + idx)
            assert allowed is True and retry is None
        assert len(search_server.RATE_LIMIT_BUCKETS) <= 3


def test_static_file_supports_gzip_and_etag_304(tmp_path):
    sample = tmp_path / "sample.html"
    sample.write_text("<html><body>" + ("집픽 테스트 " * 200) + "</body></html>", encoding="utf-8")

    handler, sent = _fake_handler(headers={"Accept-Encoding": "gzip, deflate"})
    handler._file(sample, cache_control="no-cache")
    assert sent["status"] == 200
    assert sent["headers"]["Content-Encoding"] == "gzip"
    assert "ETag" in sent["headers"]
    assert gzip.decompress(handler.wfile.getvalue()).decode("utf-8") == sample.read_text(encoding="utf-8")

    etag = sent["headers"]["ETag"]
    handler_304, sent_304 = _fake_handler(headers={"If-None-Match": etag, "Accept-Encoding": "gzip"})
    handler_304._file(sample, cache_control="no-cache")
    assert sent_304["status"] == 304
    assert handler_304.wfile.getvalue() == b""


def test_json_response_compresses_large_payload_when_accepted():
    handler, sent = _fake_handler(headers={"Accept-Encoding": "gzip"})
    payload = {"items": [{"name": "테스트단지", "idx": i} for i in range(60)]}
    handler._json(payload)
    assert sent["status"] == 200
    assert sent["headers"].get("Content-Encoding") == "gzip"
    assert json.loads(gzip.decompress(handler.wfile.getvalue()).decode("utf-8"))["items"][0]["name"] == "테스트단지"


def test_post_rejects_mismatched_origin():
    body = json.dumps({"cash_eok": "5"}).encode("utf-8")
    handler, sent = _fake_handler(
        method="POST",
        headers={"Origin": "https://evil.example", "Host": "maesuhalkkayo.exe.xyz", "Content-Length": str(len(body))},
        body=body,
    )
    handler.path = "/api/purchase-power"
    handler.do_POST()
    assert sent["status"] == 403


def test_lru_caches_stay_bounded():
    cache = OrderedDict()
    for i in range(10):
        molit_transactions._lru_store(cache, i, i, 4)
    assert list(cache.keys()) == [6, 7, 8, 9]

    sig_cache = OrderedDict()
    for i in range(10):
        momentum_signals._signal_cache_set(sig_cache, i, i, max_size=3)
    assert list(sig_cache.keys()) == [7, 8, 9]
