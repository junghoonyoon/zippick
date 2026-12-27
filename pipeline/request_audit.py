"""Safe request audit labels and rate limits for unmatched public requests."""
import collections
import datetime
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from urllib.parse import urlparse

import requests


LOG = logging.getLogger(__name__)
EMAIL_GATEWAY = "http://169.254.169.254/gateway/email/send"
UNKNOWN_WINDOW = 10
UNKNOWN_LIMIT = 30
BLOCK_SECONDS = 60
MAX_SOURCES = 5000
ALERT_COOLDOWN = 900

# Only fixed labels can reach the log. Report and apartment IDs are discarded.
ROUTES = frozenset("""
/api/admin/apartment-leaders/recalculate
/api/admin/apartment-station-distances/refresh
/api/analytics-config
/api/apartment-affordability
/api/apartment-areas
/api/apartment-catalysts
/api/apartment-last-deal
/api/apartment-leader-context
/api/apartment-leader-regions
/api/apartment-leaders
/api/apartment-location-score
/api/apartment-price-source
/api/apartment-reconstruction
/api/apartment-report
/api/apartment-station-route
/api/apartment-suggest
/api/asking-price-financing
/api/budget-candidates
/api/budget-candidates/optional-progress
/api/budget-candidates/progress
/api/budget-version
/api/chips
/api/listing-review
/api/map-config
/api/map-geocode
/api/market-flow
/api/paid-access/status
/api/purchase-power
/api/purchase-power-config
/api/redevelopment-zones
/api/region-apartments
/api/report-map-image
/api/reports
/api/rone-estimate
/api/search
/api/search/progress
/api/search/start
/api/status
/api/suggest
""".split())
REPORT_ROUTE = re.compile(r"/api/reports/[a-f0-9-]{16,64}(/share)?")
APARTMENT_ROUTE = re.compile(r"/api/apartments/[^/]+/(future-transformation|living-area-map|leader-score)")
ALERT_TYPES = {
    "unknown_requests": "집픽에 등록되지 않은 주소로 요청이 짧은 시간에 몰렸습니다.",
    "source_blocked": "등록되지 않은 주소를 반복 요청한 출처를 60초 동안 제한했습니다.",
    "admin_denied": "집픽 관리자 인증 실패가 짧은 시간에 반복됐습니다.",
    "delivery_test": "집픽 운영 서버가 보낸 보안 알림 연결 확인 메일입니다.",
}


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def route_label(target):
    try:
        path = urlparse(target or "").path
    except ValueError:
        return "unmatched"
    if path in ROUTES:
        return path
    if path in ("/", "/real-estate-search.html"):
        return "home"
    if path.startswith("/assets/"):
        return "assets"
    if match := REPORT_ROUTE.fullmatch(path):
        return "report-share" if match.group(1) else "saved-report"
    if match := APARTMENT_ROUTE.fullmatch(path):
        return f"apartment-{match.group(1)}"
    return "unmatched"


def request_source(peer, headers, trusted_proxy):
    if trusted_proxy:
        # exe.dev appends the client address it observed at the end.
        forwarded = headers.get_all("X-Forwarded-For", []) if headers is not None else []
        peer = forwarded[-1].rsplit(",", 1)[-1].strip() if forwarded else ""
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return None
    return str(getattr(addr, "ipv4_mapped", None) or addr)


def _recent(events, now, window):
    while events and events[0] <= now - window:
        events.popleft()


def send_alert_email(kind, count):
    recipient = os.environ.get("ZIPPICK_SECURITY_ALERT_EMAIL", "").strip()
    if not recipient:
        return "disabled"
    body = f"{ALERT_TYPES[kind]}\n\n한국 시간: {_now().astimezone(datetime.timezone(datetime.timedelta(hours=9))):%Y-%m-%d %H:%M:%S}"
    if count:
        body += f"\n발생 건수: {count}"
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.post(
                EMAIL_GATEWAY,
                json={"to": recipient, "subject": "[집픽] 운영 보안 알림", "body": body},
                timeout=(3, 5), allow_redirects=False, stream=True,
            ) as response:
                return "sent" if 200 <= response.status_code < 300 else f"http_{response.status_code}"
    except requests.RequestException:
        return "connection_failed"


class RequestAudit:
    def __init__(self, clock=time.monotonic, now=_now):
        self.clock = clock
        self.now = now
        self.secret = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.email_lock = threading.Lock()
        self.sources = collections.OrderedDict()
        self.unknown = collections.deque(maxlen=80)
        self.denied = collections.deque(maxlen=10)
        self.last_alert = {}

    def source_label(self, source):
        if not source:
            return "unavailable"
        return self._fingerprint("source", source)

    def _fingerprint(self, kind, value):
        material = f"{self.now().date()} {kind} {value}".encode()
        return hmac.new(self.secret, material, hashlib.sha256).hexdigest()[:24]

    def _target_label(self, route, target):
        if route not in {"unmatched", "assets"}:
            return ""
        try:
            path = urlparse(target or "").path
        except ValueError:
            return ""
        return f" path_id={self._fingerprint('path', path)}"

    def record(self, method, target, status, source):
        method = method if method in {"GET", "POST", "HEAD", "OPTIONS"} else "other"
        route = route_label(target)
        path_id = self._target_label(route, target) if status in (404, 429) else ""
        source_id = self.source_label(source)
        print(f"[부동산 서버] method={method} status={status} route={route} source={source_id}{path_id}")
        if route.startswith("/api/admin/") and status in (401, 403):
            with self.lock:
                now = self.clock()
                _recent(self.denied, now, 60)
                self.denied.append(now)
                alert = len(self.denied) == self.denied.maxlen and self._claim_alert("admin_denied", now)
            if alert:
                self._alert("admin_denied", self.denied.maxlen)

    def unknown_request(self, source):
        """Return the remaining block time, or zero if a 404 may be returned."""
        with self.lock:
            now = self.clock()
            _recent(self.unknown, now, UNKNOWN_WINDOW)
            self.unknown.append(now)
            burst = len(self.unknown) == self.unknown.maxlen and self._claim_alert("unknown_requests", now)
            retry_after = 0
            blocked = False
            if source:
                events, until = self.sources.pop(source, (collections.deque(), 0))
                if now < until:
                    retry_after = max(1, int(until - now + 0.999))
                else:
                    _recent(events, now, UNKNOWN_WINDOW)
                    if len(events) == UNKNOWN_LIMIT:
                        events.clear()
                        until = now + BLOCK_SECONDS
                        retry_after = BLOCK_SECONDS
                        blocked = self._claim_alert("source_blocked", now)
                    else:
                        events.append(now)
                self.sources[source] = (events, until)
                if len(self.sources) > MAX_SOURCES:
                    self.sources.popitem(last=False)
        if blocked:
            self._alert("source_blocked", UNKNOWN_LIMIT + 1)
        if burst:
            self._alert("unknown_requests", self.unknown.maxlen)
        return retry_after

    def _claim_alert(self, kind, now):
        if now - self.last_alert.get(kind, -ALERT_COOLDOWN) < ALERT_COOLDOWN:
            return False
        self.last_alert[kind] = now
        return True

    def _alert(self, kind, count):
        LOG.warning("security_alert=%s count=%d", kind, count)
        if not os.environ.get("ZIPPICK_SECURITY_ALERT_EMAIL", "").strip():
            return
        if self.email_lock.acquire(blocking=False):
            thread = threading.Thread(
                target=self._email, args=(kind, count), name="security-notification", daemon=True
            )
            try:
                thread.start()
            except RuntimeError:
                self.email_lock.release()
                LOG.warning("security_email=thread_unavailable event=%s", kind)

    def _email(self, kind, count):
        try:
            LOG.warning("security_email=%s event=%s", send_alert_email(kind, count), kind)
        finally:
            self.email_lock.release()


def log_release(root):
    commit = root.name
    if re.fullmatch("[0-9a-f]{40}", commit):
        print("security_deploy=" + json.dumps({"event": "service_ready", "commit": commit}))


if __name__ == "__main__" and sys.argv[1:] == ["--test-email"]:
    result = send_alert_email("delivery_test", 0)
    print(f"security_email={result} event=delivery_test")
    sys.exit(result != "sent")
