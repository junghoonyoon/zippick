"""MOLIT apartment transaction price lookup."""
import bisect
import functools
import datetime
import hashlib
import json
import math
import re
import statistics
import subprocess
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import requests

import config
import shared_data
import process_runtime
import persistent_json_store
import transaction_history
import apartment_identity
import apartment_sections
import apartment_search_names
import apartment_transaction_addresses
import leader_trade_links
import real_estate_search

APARTMENT_ENDPOINT = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"
RENT_ENDPOINT = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"
PRESALE_ENDPOINT = "https://apis.data.go.kr/1613000/RTMSDataSvcSilvTrade/getRTMSDataSvcSilvTrade"
TRANSACTION_KIND_APARTMENT = "apartment"
TRANSACTION_KIND_RENT = "rent"
TRANSACTION_KIND_PRESALE = "presale"
PRESALE_STATUSES = {"분양권", "입주권", "입주예정"}
TRANSACTION_CACHE_DIR = shared_data.cache_path("molit_transactions")
PRICE_BAND_CACHE_DIR = config.CACHE_DIR / "molit_price_bands"
BUNDLED_JEONSE_SNAPSHOT_PATH = config.ROOT / "data" / "jeonse_rent_snapshots.json"
MONTH_CACHE_TTL_SECONDS = 60 * 60 * 12
SETTLED_MONTH_CACHE_TTL_SECONDS = config.MOLIT_SETTLED_MONTH_CACHE_TTL_SECONDS
SETTLED_MONTH_RECENT_WINDOW_MONTHS = config.MOLIT_MONTH_CACHE_RECENT_WINDOW_MONTHS
PRICE_BAND_CACHE_TTL_SECONDS = 60 * 60 * 12
PRICE_BAND_EMPTY_CACHE_TTL_SECONDS = 30
PRICE_BAND_CACHE_SCHEMA_VERSION = 24
RECENT_LOOKBACK_MONTHS = config.MOLIT_TRANSACTION_LOOKBACK_MONTHS
# 화성시는 2026-02-01 일반구 신설로 기존 41590에서 네 코드로 분리됐다.
# 2025년 단지 마스터와 최근 12개월 거래를 함께 쓰므로 신·구 코드를 모두 읽는다.
# 인천은 2026-07-01 행정구역 개편으로 중구·동구·서구가 제물포구·영종구·서해구·검단구로
# 바뀌었다. 국토부 API는 과거 거래까지 새 코드로 옮겨서 옛 코드로는 한 건도 오지 않는다.
LAWD_CODE_SUCCESSORS = {
    "41590": ("41591", "41593", "41595", "41597"),
    "28110": ("28125", "28155"),  # 중구 → 제물포구(내륙), 영종구(영종도)
    "28140": ("28125",),  # 동구 → 제물포구
    "28260": ("28275", "28290"),  # 서구 → 서해구(청라·가정·석남), 검단구(당하·원당·마전)
}
_CIRCUIT_STATE = {
    TRANSACTION_KIND_APARTMENT: {"disabledUntil": 0, "lastError": ""},
    TRANSACTION_KIND_RENT: {"disabledUntil": 0, "lastError": ""},
    TRANSACTION_KIND_PRESALE: {"disabledUntil": 0, "lastError": ""},
}
_PRICE_BAND_CACHE_LOCK = threading.Lock()
_PRICE_BAND_SOURCE_SIGNATURE = None
_PRICE_BAND_MEMORY_CACHE = OrderedDict()
_PRICE_BAND_MEMORY_CACHE_MAX = 2000
_MONTH_MEMORY_CACHE = OrderedDict()
_MONTH_MEMORY_CACHE_MAX = 2048
_MONTH_ADDRESS_INDEX = OrderedDict()
_MONTH_NAME_INDEX = OrderedDict()
_MONTH_MEMORY_CACHE_LOCK = threading.Lock()


def _lru_store(cache, key, value, max_size):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > max_size:
        cache.popitem(last=False)
# 여러 검색이 같은 지역·월을 동시에 요구해도 외부 API 호출은 한 번만
# 실행한다. 고정된 스트라이프 잠금을 사용해 키별 잠금 사전이 무한히
# 커지는 것을 피하면서 서로 다른 지역·월은 계속 병렬 처리한다.
_MONTH_FETCH_LOCKS = tuple(threading.Lock() for _ in range(64))
_SOURCE_INDEX = None
_SOURCE_INDEX_SIGNATURE = None
_SOURCE_INDEX_LOCK = threading.Lock()
_PRESALE_ENTITY_INDEX = None
_PRESALE_ENTITY_INDEX_SIGNATURE = None
_BUNDLED_JEONSE_SNAPSHOT = None
_BUNDLED_JEONSE_INDEX = None


def _service_key(transaction_kind=TRANSACTION_KIND_APARTMENT):
    configured_key = (
        config.MOLIT_PRESALE_TRADE_API_KEY
        if transaction_kind == TRANSACTION_KIND_PRESALE
        else config.MOLIT_APARTMENT_RENT_API_KEY
        if transaction_kind == TRANSACTION_KIND_RENT
        else config.MOLIT_APARTMENT_TRADE_API_KEY
    )
    key = (configured_key or "").strip()
    return urllib.parse.unquote(key) if "%" in key else key


def configured(transaction_kind=TRANSACTION_KIND_APARTMENT):
    """인증키가 설정됐는지 반환한다.

    enabled()는 일시적인 회로 차단 상태까지 반영하므로, 디스크 캐시만으로도
    가능한 시그널 계산 여부를 판단할 때는 configured()를 사용해야 한다.
    """
    return shared_data.read_only() or bool(_service_key(transaction_kind))


def enabled(transaction_kind=TRANSACTION_KIND_APARTMENT):
    if not configured(transaction_kind):
        return False
    state = _circuit_state(transaction_kind)
    if time.time() < state["disabledUntil"]:
        return False
    # 대기 시간이 끝나면 회로와 경고를 함께 닫는다. 다음 조회는 새 요청 또는
    # 저장 데이터로 정상 진행되며, 과거 경고가 결과 캐시를 계속 막지 않는다.
    if state["disabledUntil"]:
        _mark_success(transaction_kind)
    return True


def _circuit_state(transaction_kind):
    return _CIRCUIT_STATE.setdefault(
        transaction_kind,
        {"disabledUntil": 0, "lastError": ""},
    )


def last_error(transaction_kind=TRANSACTION_KIND_APARTMENT):
    return _circuit_state(transaction_kind)["lastError"]


def _disable_temporarily(
    message,
    seconds=60 * 10,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
):
    state = _circuit_state(transaction_kind)
    state["disabledUntil"] = time.time() + seconds
    state["lastError"] = message


def _mark_success(transaction_kind=TRANSACTION_KIND_APARTMENT):
    state = _circuit_state(transaction_kind)
    state["disabledUntil"] = 0
    state["lastError"] = ""


def compact(text):
    return real_estate_search.compact(text)


def _clean_money(value):
    text = str(value or "").replace(",", "").strip()
    try:
        return int(text)
    except ValueError:
        return 0


def _float_value(value):
    try:
        return float(str(value or "").replace(",", "").strip())
    except ValueError:
        return 0.0


@functools.lru_cache(maxsize=64)
def _deal_months_for_day(months, today_iso):
    year, month = int(today_iso[:4]), int(today_iso[5:7])
    values = []
    for _ in range(months):
        values.append(f"{year}{month:02d}")
        month -= 1
        if month == 0:
            year -= 1
            month = 12
    return values


def _deal_months(months=RECENT_LOOKBACK_MONTHS):
    # 내부 루프에서 수십만 번 불리므로 날짜별로 결과를 재사용한다.
    return list(_deal_months_for_day(months, datetime.date.today().isoformat()))


def _cache_path(lawd_cd, deal_ymd, transaction_kind=TRANSACTION_KIND_APARTMENT):
    prefix = (
        "presale_"
        if transaction_kind == TRANSACTION_KIND_PRESALE
        else "rent_"
        if transaction_kind == TRANSACTION_KIND_RENT
        else ""
    )
    return TRANSACTION_CACHE_DIR / f"{prefix}{lawd_cd}_{deal_ymd}.json"


def _month_cache_ttl(deal_ymd):
    """최근 월은 짧은 TTL, 신고 기한이 지난 과거 월은 긴 TTL을 쓴다.

    실거래 신고는 계약 후 30일 이내라 과거 월 데이터는 사실상 확정된다.
    해제(취소) 신고 반영을 위해 확정 월도 긴 주기로는 다시 받는다.
    매일 전체 월을 다시 받던 API 호출 폭주를 막는 것이 목적이다.
    """
    if str(deal_ymd) in _deal_months(SETTLED_MONTH_RECENT_WINDOW_MONTHS):
        return MONTH_CACHE_TTL_SECONDS
    return SETTLED_MONTH_CACHE_TTL_SECONDS


def _read_cached_month(
    lawd_cd,
    deal_ymd,
    allow_stale=False,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
):
    path = _cache_path(lawd_cd, deal_ymd, transaction_kind)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return None
    if str(payload.get("lawdCd") or "") != str(lawd_cd) or str(payload.get("dealYmd") or "") != str(deal_ymd):
        return None
    if payload.get("transactionKind", transaction_kind) != transaction_kind:
        return None
    try:
        fetched_at = float(payload.get("fetchedAt") or 0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fetched_at) or not 0 < fetched_at < time.time() + 86400:
        return None
    items = payload["items"]
    if any(not isinstance(item, dict) for item in items):
        return None
    # 구 캐시는 첫 1,000건만 저장됐을 수 있어 완결 표식이 없으면 다시 받는다.
    if len(items) >= 1000 and payload.get("complete") is not True:
        return None
    if not allow_stale and time.time() - fetched_at > _month_cache_ttl(deal_ymd):
        return None
    return items


def _write_cached_month(
    lawd_cd,
    deal_ymd,
    items,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
):
    shared_data.require_writer()
    path = _cache_path(lawd_cd, deal_ymd, transaction_kind)
    with persistent_json_store.exclusive_file_lock(path):
        _publish_month_locked(lawd_cd, deal_ymd, items, transaction_kind)


def _publish_month_locked(lawd_cd, deal_ymd, items, transaction_kind):
    """Archive first, then publish only the verified response under fetch_month's lock."""
    shared_data.require_writer()
    path = _cache_path(lawd_cd, deal_ymd, transaction_kind)
    fetched_at = time.time()
    stamp = {}
    if transaction_kind in (TRANSACTION_KIND_APARTMENT, TRANSACTION_KIND_PRESALE):
        stamp["itemsSince"] = transaction_history.preserve(path, items) or fetched_at
    persistent_json_store.write_json_atomically(path, {
        "fetchedAt": fetched_at,
        **stamp,
        "lawdCd": lawd_cd,
        "dealYmd": deal_ymd,
        "transactionKind": transaction_kind,
        "complete": True,
        "items": items,
    }, indent=None)
    # Every producer, including scheduled refreshes, advances the common version.
    shared_data.bump_data_revision()


def _month_memory_key(transaction_kind, lawd_cd, deal_ymd):
    # One new month must not evict every other district's already parsed data.
    # Atomic replacement changes the file identity; replica snapshots hard-link
    # unchanged files and therefore can safely keep their parsed contents.
    path = _cache_path(lawd_cd, deal_ymd, transaction_kind)
    try:
        info = path.stat()
        signature = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
    except OSError:
        signature = None
    return (transaction_kind, str(lawd_cd), str(deal_ymd), str(TRANSACTION_CACHE_DIR), signature)


def _read_cached_month_memory(
    lawd_cd,
    deal_ymd,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
):
    """Read a fresh month cache and reuse it across cache-only lookups."""
    memory_key = _month_memory_key(transaction_kind, lawd_cd, deal_ymd)
    with _MONTH_MEMORY_CACHE_LOCK:
        memory_cached = _MONTH_MEMORY_CACHE.get(memory_key)
        if memory_cached and time.time() - memory_cached[0] <= _month_cache_ttl(deal_ymd):
            return memory_cached[1]
    cached = _read_cached_month(
        lawd_cd,
        deal_ymd,
        allow_stale=shared_data.read_only(),
        transaction_kind=transaction_kind,
    )
    if cached is not None:
        with _MONTH_MEMORY_CACHE_LOCK:
            _lru_store(_MONTH_MEMORY_CACHE, memory_key, (time.time(), cached), _MONTH_MEMORY_CACHE_MAX)
    return cached


def _entity_cache_identity(entity):
    entity = entity or {}
    return {
        **{field: str(entity.get(field) or "").strip() for field in apartment_identity.ID_FIELDS},
        "name": str(entity.get("name") or "").strip(),
        "province": str(entity.get("province") or "").strip(),
        "district": str(entity.get("district") or entity.get("city") or "").strip(),
        "legalDong": str(entity.get("legalDong") or "").strip(),
        "jibun": str(entity.get("jibun") or "").strip(),
        "lawdCd": str(entity.get("lawdCd") or "").strip(),
    } if entity else None


_SALE_INDEX_LOCK = threading.Lock()
_SALE_INDEX = None


def _sale_leads(months):
    for path in TRANSACTION_CACHE_DIR.glob("[0-9][0-9][0-9][0-9][0-9]_*.json"):
        lawd_cd, deal_ymd = path.stem.split("_", 1)
        if deal_ymd not in months:
            continue
        for item in _read_cached_month_memory(lawd_cd, deal_ymd) or ():
            price = _float_value(item.get("dealAmountEok"))
            if price > 0 and _is_market_transaction(item):
                yield price, lawd_cd, item


def sale_price_index():
    """Index verified leads only. Latest deal selection still uses the full parcel history."""
    global _SALE_INDEX
    months = tuple(_deal_months())
    key = (TRANSACTION_CACHE_DIR, shared_data.market_revision(), months)
    with _SALE_INDEX_LOCK:
        if _SALE_INDEX and _SALE_INDEX[0] == key and time.monotonic() < _SALE_INDEX[1]:
            return _SALE_INDEX[2:]
        entries = list(_sale_leads(set(months)))
        # Keep traversal order for deduplication of multiple deals in the same area.
        ordered = sorted(range(len(entries)), key=lambda i: entries[i][0])
        prices = [entries[i][0] for i in ordered]
        if shared_data.market_revision() == key[1]:
            _SALE_INDEX = (key, time.monotonic() + 600, entries, ordered, prices)
        return entries, ordered, prices


def cached_sales_in_price_range(min_price_eok, max_price_eok):
    entries, ordered, prices = sale_price_index()
    start = bisect.bisect_left(prices, min_price_eok)
    end = bisect.bisect_right(prices, max_price_eok)
    for i in sorted(ordered[start:end]):
        yield entries[i][1], entries[i][2]


def catalogue_revision():
    """Both pricing and ranking caches depend on the reviewed source links."""
    global _PRICE_BAND_SOURCE_SIGNATURE
    if _PRICE_BAND_SOURCE_SIGNATURE is None:
        digests = []
        for path in (
            *real_estate_search.APARTMENT_CSV_PATHS,
            leader_trade_links.REGISTER, leader_trade_links.PROJECTS,
            leader_trade_links.DATA / "living_area_apartment_points.json",
            apartment_sections.PATH, apartment_transaction_addresses.PATH,
        ):
            try:
                digests.append(hashlib.sha256(path.read_bytes()).hexdigest())
            except OSError:
                digests.append("")
        _PRICE_BAND_SOURCE_SIGNATURE = hashlib.sha256(
            "|".join(digests).encode("utf-8"),
        ).hexdigest()
    return _PRICE_BAND_SOURCE_SIGNATURE


def _price_band_cache_key(name, region, area_label, lookback_months, entity=None):
    material = {
        "schema": PRICE_BAND_CACHE_SCHEMA_VERSION,
        "date": datetime.date.today().isoformat(),
        "name": str(name or "").strip(),
        "region": str(region or "").strip(),
        "areaLabel": str(area_label or "").strip(),
        # 같은 구에 같은 단지명이 여러 개 있어도 가격 캐시를 공유하지 않는다.
        # 법정동·지번이 다른 거래가 과거 캐시를 통해 다시 섞이는 것도 막는다.
        "entity": _entity_cache_identity(entity),
        "lookbackMonths": int(lookback_months or RECENT_LOOKBACK_MONTHS),
        "transactionKinds": _transaction_kinds_for_apartment(name, region, entity),
        "sharedDataRevision": shared_data.market_revision(),
        "dealMonths": _deal_months(int(lookback_months or RECENT_LOOKBACK_MONTHS)),
        # 릴리스마다 바뀌는 mtime 대신 원본 단지 데이터 내용으로만 무효화한다.
        "sourceRevision": catalogue_revision(),
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _price_band_cache_path(cache_key):
    return PRICE_BAND_CACHE_DIR / f"{cache_key}.json"


def _read_cached_price_band(cache_key):
    path = _price_band_cache_path(cache_key)
    memory_key = (str(PRICE_BAND_CACHE_DIR), cache_key)
    memory_cached = _PRICE_BAND_MEMORY_CACHE.get(memory_key)
    if memory_cached:
        fetched_at, band = memory_cached
        ttl = PRICE_BAND_CACHE_TTL_SECONDS if band else PRICE_BAND_EMPTY_CACHE_TTL_SECONDS
        if time.time() - fetched_at <= ttl:
            return True, band
        _PRICE_BAND_MEMORY_CACHE.pop(memory_key, None)
    if not path.exists():
        return False, None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, None
    fetched_at = float(cached.get("fetchedAt") or 0)
    band = cached.get("band")
    ttl = PRICE_BAND_CACHE_TTL_SECONDS if band else PRICE_BAND_EMPTY_CACHE_TTL_SECONDS
    if time.time() - fetched_at > ttl:
        try:
            path.unlink()
        except OSError:
            pass
        return False, None
    band = cached.get("band")
    _lru_store(_PRICE_BAND_MEMORY_CACHE, memory_key, (fetched_at, band), _PRICE_BAND_MEMORY_CACHE_MAX)
    return True, band


def _write_cached_price_band(cache_key, band):
    # A provider outage is not proof that the apartment has no transactions.
    if band is None and last_error():
        return
    PRICE_BAND_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _price_band_cache_path(cache_key)
    fetched_at = time.time()
    tmp = path.with_suffix(f".{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps({
        "fetchedAt": fetched_at,
        "band": band,
    }, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    _lru_store(_PRICE_BAND_MEMORY_CACHE, (str(PRICE_BAND_CACHE_DIR), cache_key), (fetched_at, band), _PRICE_BAND_MEMORY_CACHE_MAX)


def _xml_text(item, names):
    for name in names:
        child = item.find(name)
        if child is not None and child.text is not None:
            return child.text.strip()
    return ""


class OfficialTransactionError(RuntimeError):
    def __init__(self, code):
        raw = str(code or "invalid_response")
        self.code = raw if re.fullmatch(r"[A-Za-z0-9_]{1,20}", raw) else "invalid_response"
        super().__init__(f"공식 실거래 응답 오류 ({self.code})")


def _parse_items(xml_text, transaction_kind=TRANSACTION_KIND_APARTMENT):
    root = ET.fromstring(xml_text)
    header = root.find(".//header")
    result_code = _xml_text(header if header is not None else root, ["resultCode"])
    gateway_code = root.findtext(".//returnReasonCode")
    result_code = str(gateway_code or result_code or "").strip()
    if result_code not in {"00", "000"}:
        raise OfficialTransactionError(result_code)
    rows = []
    for item in root.findall(".//item"):
        if transaction_kind == TRANSACTION_KIND_RENT:
            deposit_manwon = _clean_money(_xml_text(item, ["보증금액", "deposit"]))
            monthly_manwon = _clean_money(_xml_text(item, ["월세금액", "monthlyRent"]))
            if deposit_manwon <= 0:
                continue
            year = _xml_text(item, ["년", "dealYear"])
            month = _xml_text(item, ["월", "dealMonth"])
            day = _xml_text(item, ["일", "dealDay"])
            deal_date = ""
            if year and month and day:
                deal_date = f"{year}-{int(month):02d}-{int(day):02d}"
            rows.append({
                "apartment": _xml_text(item, ["아파트", "aptNm"]),
                "buildingDong": _xml_text(item, ["아파트동", "aptDong"]),
                "legalDong": _xml_text(item, ["법정동", "umdNm"]),
                "jibun": _xml_text(item, ["지번", "jibun"]),
                "exclusiveArea": _float_value(_xml_text(item, ["전용면적", "excluUseAr"])),
                "floor": _xml_text(item, ["층", "floor"]),
                "dealDate": deal_date,
                "depositManwon": deposit_manwon,
                "depositEok": round(deposit_manwon / 10000, 4),
                "monthlyRentManwon": monthly_manwon,
                "rentType": "전세" if monthly_manwon == 0 else "월세",
                "contractType": _xml_text(item, ["계약구분", "contractType"]),
                "contractTerm": _xml_text(item, ["계약기간", "contractTerm"]),
                "renewalRightUsed": _xml_text(item, ["갱신요구권사용", "useRRRight"]),
                "previousDepositManwon": _clean_money(_xml_text(item, ["종전계약보증금", "preDeposit"])),
                "previousMonthlyRentManwon": _clean_money(_xml_text(item, ["종전계약월세", "preMonthlyRent"])),
                "transactionKind": transaction_kind,
            })
            continue
        amount_manwon = _clean_money(_xml_text(item, ["거래금액", "dealAmount"]))
        if amount_manwon <= 0:
            continue
        year = _xml_text(item, ["년", "dealYear"])
        month = _xml_text(item, ["월", "dealMonth"])
        day = _xml_text(item, ["일", "dealDay"])
        deal_date = ""
        if year and month and day:
            deal_date = f"{year}-{int(month):02d}-{int(day):02d}"
        rows.append({
            "apartment": _xml_text(item, ["아파트", "aptNm"]),
            "buildingDong": _xml_text(item, ["아파트동", "aptDong"]),
            "legalDong": _xml_text(item, ["법정동", "umdNm"]),
            "jibun": _xml_text(item, ["지번", "jibun"]),
            "exclusiveArea": _float_value(_xml_text(item, ["전용면적", "excluUseAr"])),
            "floor": _xml_text(item, ["층", "floor"]),
            "dealDate": deal_date,
            "dealAmountManwon": amount_manwon,
            "dealAmountEok": round(amount_manwon / 10000, 4),
            "dealType": _xml_text(item, ["거래유형", "dealingGbn"]),
            "estateAgentRegion": _xml_text(item, ["중개사소재지", "estateAgentSggNm"]),
            "cancellationDate": _xml_text(item, ["해제사유발생일", "cdealDay"]),
            "cancellationType": _xml_text(item, ["해제여부", "cdealType"]),
            "transactionKind": transaction_kind,
        })
    return rows


def _parse_total_count(xml_text):
    root = ET.fromstring(xml_text)
    node = root.find(".//totalCount")
    try:
        count = int(str(node.text or "").strip()) if node is not None else -1
        if count < 0:
            raise ValueError("missing total count")
        return count
    except (TypeError, ValueError):
        raise OfficialTransactionError("invalid_total") from None


def fetch_month(
    lawd_cd,
    deal_ymd,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
):
    # A valid cached month needs no interprocess write lock. The slower path
    # still checks again under the lock before contacting the official API.
    cached = _read_cached_month_memory(lawd_cd, deal_ymd, transaction_kind=transaction_kind)
    if cached is not None:
        return cached
    memory_key = (transaction_kind, str(lawd_cd), str(deal_ymd))
    lock = _MONTH_FETCH_LOCKS[hash(memory_key) % len(_MONTH_FETCH_LOCKS)]
    with lock:
        if shared_data.read_only():
            return _fetch_month_singleflight(lawd_cd, deal_ymd, transaction_kind=transaction_kind)
        path = _cache_path(lawd_cd, deal_ymd, transaction_kind)
        with persistent_json_store.exclusive_file_lock(path):
            return _fetch_month_singleflight(lawd_cd, deal_ymd, transaction_kind=transaction_kind)


def _official_api_xml(endpoint, params, timeout):
    """Read one official API page without weakening TLS verification.

    Some desktop Python builds cannot validate the public certificate chain
    used by data.go.kr even though the operating system can.  Keep requests as
    the usual client, then use the system curl client only for that certificate
    store mismatch.  Curl is invoked without ``--insecure`` and receives the
    service key only as an in-memory process argument; it is never logged.
    """
    try:
        response = requests.get(endpoint, params=params, timeout=timeout)
        response.raise_for_status()
        return response.text
    except requests.exceptions.SSLError as ssl_error:
        query = urllib.parse.urlencode(params)
        url = f"{endpoint}?{query}"
        try:
            completed = process_runtime.run(
                [
                    "curl", "--fail", "--silent", "--show-error",
                    "--proto", "=https", "--max-time", str(max(1, int(math.ceil(timeout)))),
                    url,
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(2, int(math.ceil(timeout)) + 2),
            )
        except (OSError, subprocess.SubprocessError) as curl_error:
            raise ssl_error from curl_error
        return completed.stdout.decode("utf-8")


def _download_month(lawd_cd, deal_ymd, transaction_kind):
    """Only return a complete official response. No local or stale fallback."""
    endpoint = (
        PRESALE_ENDPOINT
        if transaction_kind == TRANSACTION_KIND_PRESALE
        else RENT_ENDPOINT
        if transaction_kind == TRANSACTION_KIND_RENT
        else APARTMENT_ENDPOINT
    )
    request_params = {
        "serviceKey": _service_key(transaction_kind),
        "LAWD_CD": lawd_cd,
        "DEAL_YMD": deal_ymd,
        "numOfRows": 1000,
        "pageNo": 1,
    }
    response_text = _official_api_xml(
        endpoint,
        request_params,
        config.MOLIT_TRANSACTION_TIMEOUT_SECONDS,
    )
    items = _parse_items(response_text, transaction_kind)
    total_count = _parse_total_count(response_text)
    received_count = len(ET.fromstring(response_text).findall(".//item"))
    page_count = max(1, math.ceil(total_count / request_params["numOfRows"]))
    for page_number in range(2, page_count + 1):
        page_response_text = _official_api_xml(
            endpoint,
            {**request_params, "pageNo": page_number},
            config.MOLIT_TRANSACTION_TIMEOUT_SECONDS,
        )
        items.extend(_parse_items(page_response_text, transaction_kind))
        if _parse_total_count(page_response_text) != total_count:
            raise OfficialTransactionError("changing_total")
        received_count += len(ET.fromstring(page_response_text).findall(".//item"))
    if received_count != total_count:
        raise OfficialTransactionError("incomplete_pages")
    if transaction_kind != TRANSACTION_KIND_RENT and (len(items) != total_count or any(
            not transaction_history.valid_sale(item, transaction_kind, str(deal_ymd))
            for item in items)):
        raise OfficialTransactionError("invalid_records")
    return items


def verify_sale_month(filename):
    """Recheck an existing primary sale file once, without trusting a cached result."""
    shared_data.require_writer()
    match = transaction_history.MONTH.fullmatch(filename)
    if not match:
        raise ValueError("invalid sale filename")
    prefix, code, month = match.groups()
    kind = TRANSACTION_KIND_PRESALE if prefix else TRANSACTION_KIND_APARTMENT
    path = _cache_path(code, month, kind)
    if not enabled(kind):
        raise OfficialTransactionError("unavailable")
    with persistent_json_store.exclusive_file_lock(path):
        current = json.loads(path.read_bytes())
        transaction_history.validate(filename, current)
        rows = _download_month(code, month, kind)
        # Don't invalidate live rankings or modify dates for unchanged months.
        if current["items"] != rows:
            _publish_month_locked(code, month, rows, kind)
            return True
        return False


def _fetch_month_singleflight(
    lawd_cd,
    deal_ymd,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
):
    if shared_data.read_only():
        cached = _read_cached_month_memory(lawd_cd, deal_ymd, transaction_kind=transaction_kind)
        if cached is not None:
            return cached
        raise shared_data.SharedDataError("공용 원본에 해당 지역·월의 실거래가 아직 없어요. 로컬에서 따로 수집하지 않아요.")
    memory_key = _month_memory_key(transaction_kind, lawd_cd, deal_ymd)
    with _MONTH_MEMORY_CACHE_LOCK:
        memory_cached = _MONTH_MEMORY_CACHE.get(memory_key)
        if memory_cached and time.time() - memory_cached[0] <= _month_cache_ttl(deal_ymd):
            return memory_cached[1]
    cached = _read_cached_month(
        lawd_cd,
        deal_ymd,
        transaction_kind=transaction_kind,
    )
    if cached is not None:
        with _MONTH_MEMORY_CACHE_LOCK:
            _lru_store(_MONTH_MEMORY_CACHE, memory_key, (time.time(), cached), _MONTH_MEMORY_CACHE_MAX)
        return cached
    # 국토부 API의 순간 지연 때문에 이미 확보한 실거래 데이터까지 버리지 않는다.
    # 새 요청이 실패하거나 회로가 잠시 열린 경우에만 이 만료 캐시를 사용한다.
    stale_cached = _read_cached_month(
        lawd_cd,
        deal_ymd,
        allow_stale=True,
        transaction_kind=transaction_kind,
    )
    if not enabled(transaction_kind):
        if stale_cached is not None:
            return stale_cached
        raise RuntimeError(
            last_error(transaction_kind)
            or "공공데이터키가 설정되어 있지 않아요."
        )
    try:
        items = _download_month(lawd_cd, deal_ymd, transaction_kind)
    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", None)
        if status in {401, 403, 429}:
            _disable_temporarily(
                "국토부 실거래가 API 권한이 없거나 인증키가 승인되지 않았어요.",
                transaction_kind=transaction_kind,
            )
        if stale_cached is not None:
            return stale_cached
        raise
    except requests.RequestException:
        # 긴 전역 차단은 정상 단지의 시그널까지 누락시킨다. 짧은 회로 차단으로
        # 동시 요청 폭주만 막고, 그동안에는 위의 만료 캐시를 계속 사용한다.
        _disable_temporarily(
            "국토부 실거래가 API 응답이 지연되어 저장된 데이터로 계산합니다.",
            seconds=15,
            transaction_kind=transaction_kind,
        )
        if stale_cached is not None:
            return stale_cached
        raise
    except (ET.ParseError, RuntimeError, ValueError):
        _disable_temporarily(
            "국토부 실거래가 응답을 해석하지 못해 저장된 데이터로 계산합니다.",
            seconds=15,
            transaction_kind=transaction_kind,
        )
        if stale_cached is not None:
            return stale_cached
        raise
    _publish_month_locked(
        lawd_cd,
        deal_ymd,
        items,
        transaction_kind=transaction_kind,
    )
    _mark_success(transaction_kind)
    with _MONTH_MEMORY_CACHE_LOCK:
        _lru_store(_MONTH_MEMORY_CACHE, _month_memory_key(transaction_kind, lawd_cd, deal_ymd), (time.time(), items), _MONTH_MEMORY_CACHE_MAX)
    return items


def prefetch_months(
    pairs,
    max_workers=None,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
    progress_callback=None,
):
    """(lawd_cd, deal_ymd) 쌍을 병렬로 받아 월별 캐시를 미리 채운다.

    이미 캐시된 쌍은 fetch_month가 즉시 반환하므로 중복 제출 비용이 거의 없다.
    실패한 쌍은 조용히 건너뛰고, 이후 개별 조회 경로가 기존 방식대로 처리한다.
    """
    pending = []
    seen = set()
    now = time.time()
    with _MONTH_MEMORY_CACHE_LOCK:
        for lawd_cd, deal_ymd in pairs:
            key = (str(lawd_cd), str(deal_ymd))
            if not key[0] or not key[1] or key in seen:
                continue
            seen.add(key)
            # 이미 메모리에 신선한 월 데이터가 있으면 스레드 풀을 거치지 않는다.
            # 반복 검색에서 풀 생성·종료 비용이 계산 시간의 큰 몸을 차지했다.
            memory_cached = _MONTH_MEMORY_CACHE.get(_month_memory_key(transaction_kind, key[0], key[1]))
            if memory_cached and now - memory_cached[0] <= _month_cache_ttl(key[1]):
                continue
            pending.append(key)
    if not pending or not enabled(transaction_kind):
        return 0
    workers = max(1, min(max_workers or config.MOLIT_PREFETCH_MAX_WORKERS, len(pending)))
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(fetch_month, lawd_cd, deal_ymd, transaction_kind)
            for lawd_cd, deal_ymd in pending
        ]
        for index, future in enumerate(futures, start=1):
            try:
                future.result()
                done += 1
            except Exception:
                pass
            if progress_callback:
                try:
                    progress_callback(index, len(pending))
                except Exception:
                    pass
    return done


def _items_for_source_row(lawd_cd, deal_ymd, items, row, dong_only=False):
    """Narrow a district-month payload by parcel before matching names.

    dong_only=True면 지번 좁히기를 건너뛴다. 'N단지' 조회처럼 마스터 지번
    표기가 틀려도 이름의 단지 번호로 정확히 귀속할 수 있는 경우에 쓴다.
    """
    transaction_kind = (
        str(items[0].get("transactionKind") or TRANSACTION_KIND_APARTMENT)
        if items
        else TRANSACTION_KIND_APARTMENT
    )
    memory_key = (transaction_kind, str(lawd_cd), str(deal_ymd))
    with _MONTH_MEMORY_CACHE_LOCK:
        cached_index = _MONTH_ADDRESS_INDEX.get(memory_key)
        if cached_index is None or cached_index[0] is not items:
            address_index = {}
            for item in items:
                key = (_legal_dong_leaf(item.get("legalDong")), apartment_identity.parcel_key(item.get("jibun")))
                address_index.setdefault(key, []).append(item)
            _lru_store(_MONTH_ADDRESS_INDEX, memory_key, (items, address_index), _MONTH_MEMORY_CACHE_MAX)
        else:
            _MONTH_ADDRESS_INDEX.move_to_end(memory_key)
            address_index = cached_index[1]
    dong = _legal_dong_leaf(_source_legal_dong(row))
    jibun = apartment_identity.parcel_key(_source_jibun(row))
    if dong and jibun and not dong_only:
        return address_index.get((dong, jibun), [])
    if dong:
        return [item for (item_dong, _), values in address_index.items() if item_dong == dong for item in values]
    return items


def _relocated_candidates(lawd_cd, deal_ymd, items, row, name):
    """옮겨진 구 코드의 거래 중 이름이 정확히 같거나 법정동·지번이 같은 거래를 모은다.

    이름은 후보 탐색용이다. 연결은 검증된 행정구역·지번 변경이나 같은 주소에 한정한다.
    """
    by_name = _items_for_exact_names(lawd_cd, deal_ymd, items, [name, *_row_name_values(row)])
    by_address = _items_for_source_row(lawd_cd, deal_ymd, items, row) if _source_jibun(row) else []
    seen = set()
    return [item for item in [*by_name, *by_address] if not (id(item) in seen or seen.add(id(item)))]


def _items_for_exact_names(lawd_cd, deal_ymd, items, names):
    transaction_kind = (
        str(items[0].get("transactionKind") or TRANSACTION_KIND_APARTMENT)
        if items
        else TRANSACTION_KIND_APARTMENT
    )
    memory_key = (transaction_kind, str(lawd_cd), str(deal_ymd))
    with _MONTH_MEMORY_CACHE_LOCK:
        cached_index = _MONTH_NAME_INDEX.get(memory_key)
        if cached_index is None or cached_index[0] is not items:
            name_index = {}
            for item in items:
                name_index.setdefault(compact(item.get("apartment")), []).append(item)
            _lru_store(_MONTH_NAME_INDEX, memory_key, (items, name_index), _MONTH_MEMORY_CACHE_MAX)
        else:
            _MONTH_NAME_INDEX.move_to_end(memory_key)
            name_index = cached_index[1]
    keys = {compact(value) for value in names if compact(value)}
    return [
        item
        for key in keys
        for item in name_index.get(key, [])
    ]


def _row_lawd_cd(row):
    parcel_id = str(row.get("필지고유번호") or "").strip()
    if len(parcel_id) >= 5 and parcel_id[:5].isdigit():
        return parcel_id[:5]
    for column in ("법정동코드", "lawdCd"):
        value = re.sub(r"\D", "", str(row.get(column) or ""))
        if len(value) >= 5:
            return value[:5]
    return ""


def related_lawd_codes(lawd_cd):
    code = str(lawd_cd or "").strip()[:5]
    if not code:
        return ()
    return (code, *LAWD_CODE_SUCCESSORS.get(code, ()))


def _source_legal_dong(row):
    legal_dong = str(row.get("법정동") or "").strip()
    if legal_dong:
        return legal_dong
    administrative_dong = str(row.get("읍면동") or "").strip()
    jibun = str(row.get("지번") or "").strip()
    if administrative_dong.endswith(("읍", "면")) and jibun:
        legal_ri = jibun.split()[0]
        if legal_ri.endswith("리"):
            return legal_ri
    return administrative_dong


def _source_jibun(row):
    jibun = str(row.get("지번") or "").strip()
    legal_dong = _source_legal_dong(row)
    if legal_dong and jibun.startswith(f"{legal_dong} "):
        return jibun[len(legal_dong):].strip()
    return jibun


def _legal_dong_leaf(value):
    parts = str(value or "").strip().split()
    return compact(parts[-1]) if parts else ""


def _row_region_values(row):
    return [
        row.get("시도", ""),
        row.get("자치구", ""),
        row.get("시군구", ""),
        row.get("일반구", ""),
        row.get("읍면동", ""),
        row.get("법정동", ""),
        row.get("주소", ""),
    ]


def _row_name_values(row):
    return [
        row.get("대표단지명", ""),
        row.get("단지명_공시가격", ""),
        row.get("단지명_건축물대장", ""),
        row.get("단지명_도로명주소", ""),
        *row.get("parcelAliases", ()),
    ]


def _matches_region(row, region):
    if not region:
        return True
    region_key = compact(region)
    return any(
        value_key and (region_key in value_key or value_key in region_key)
        for value_key in (compact(value) for value in _row_region_values(row))
    )


def _matches_name(row, name):
    name_key = compact(name)
    if not name_key:
        return False
    for value in _row_name_values(row):
        value_key = compact(value)
        if value_key and (name_key == value_key or name_key in value_key or value_key in name_key):
            return True
    return False


def _entity_region_matches(entity, region):
    if not region:
        return True
    region_key = compact(region)
    values = [
        entity.get("province", ""),
        entity.get("city", ""),
        entity.get("district", ""),
        entity.get("legalDong", ""),
        entity.get("category", ""),
        entity.get("address", ""),
    ]
    return any(
        value_key and (region_key in value_key or value_key in region_key)
        for value_key in (compact(value) for value in values)
    )


def _entity_alias_values(entity):
    return [entity.get("name", ""), *entity.get("searchNames", []), *(entity.get("aliases") or [])]


def _matching_master_entities(name, region):
    name_key = compact(name)
    if not name_key:
        return []
    matches = []
    for entity in real_estate_search.APARTMENT_MASTER:
        if not _entity_region_matches(entity, region):
            continue
        alias_keys = {compact(value) for value in _entity_alias_values(entity) if compact(value)}
        if name_key in alias_keys:
            matches.append(entity)
    return matches


def _presale_entity_index():
    global _PRESALE_ENTITY_INDEX, _PRESALE_ENTITY_INDEX_SIGNATURE
    master = real_estate_search.APARTMENT_MASTER
    signature = (id(master), len(master))
    if _PRESALE_ENTITY_INDEX is not None and _PRESALE_ENTITY_INDEX_SIGNATURE == signature:
        return _PRESALE_ENTITY_INDEX
    index = {}
    for entity in master:
        if str(entity.get("status") or "").strip() not in PRESALE_STATUSES:
            continue
        for value in _entity_alias_values(entity):
            key = compact(value)
            if key:
                index.setdefault(key, []).append(entity)
    _PRESALE_ENTITY_INDEX = index
    _PRESALE_ENTITY_INDEX_SIGNATURE = signature
    return index


def transaction_kind_for_apartment(name, region=""):
    """Select the official transaction feed for a known complex.

    Pre-construction complexes must use the presale/occupancy-right feed.
    Unknown or completed complexes keep the standard apartment trade feed.
    """
    entities = _presale_entity_index().get(compact(name), [])
    return (
        TRANSACTION_KIND_PRESALE
        if any(_entity_region_matches(entity, region) for entity in entities)
        else TRANSACTION_KIND_APARTMENT
    )


def transaction_scope_for_entity(entity):
    """Return a reviewed shared-trade scope only for one of its member sections."""
    entity = entity or {}
    scope = entity.get("transactionScope")
    if not isinstance(scope, dict):
        scope = (entity.get("sectionIdentity") or {}).get("transactionScope")
    # Price payloads expose only the scope label and source. Candidate signal
    # loaders must recover the reviewed feed rules rather than treating that
    # public summary as the complete configuration and dropping presale trades.
    scope = apartment_sections.transaction_scope(entity) or scope
    if not isinstance(scope, dict):
        return None
    apartment_id = str(entity.get("apartmentId") or "").strip()
    members = {str(value or "").strip() for value in scope.get("memberApartmentIds") or []}
    if not apartment_id or apartment_id not in members:
        return None
    if not str(scope.get("sourceName") or "").strip():
        return None
    if apartment_identity.entity_parcel(entity) != apartment_identity.parcel_key(scope.get("jibun")):
        return None
    if _legal_dong_leaf(entity.get("legalDong")) != _legal_dong_leaf(scope.get("legalDong")):
        return None
    return scope


def _transaction_scope_for_row(row):
    scope = row.get("transactionScope")
    return scope if isinstance(scope, dict) else None


def _scope_allows_unnumbered_transaction(row):
    scope = _transaction_scope_for_row(row)
    return bool(scope and scope.get("allowUnnumberedTransactions"))


def is_shared_trade(scope, item):
    return bool(
        scope and scope.get("allowUnnumberedTransactions")
        and not str(item.get("buildingDong") or "").strip()
        and _exact_trade_name(item.get("apartment")) == _exact_trade_name(scope["sourceName"])
        and _legal_dong_leaf(item.get("legalDong")) == _legal_dong_leaf(scope["legalDong"])
        and apartment_identity.parcel_key(item.get("jibun")) == apartment_identity.parcel_key(scope["jibun"])
    )


def _transaction_kinds_for_apartment(name, region="", entity=None):
    """Use both verified official feeds only where a reviewed scope requests it."""
    scope = transaction_scope_for_entity(entity)
    if scope:
        valid = {
            TRANSACTION_KIND_APARTMENT,
            TRANSACTION_KIND_PRESALE,
        }
        kinds = [str(value or "").strip() for value in scope.get("transactionKinds") or []]
        kinds = [kind for kind in kinds if kind in valid]
        if kinds:
            return tuple(dict.fromkeys(kinds))
    # Do not let another complex with the same name choose this site's feed.
    if entity and "status" in entity:
        status = str(entity.get("status") or "").strip()
        return (TRANSACTION_KIND_PRESALE if status in PRESALE_STATUSES else TRANSACTION_KIND_APARTMENT,)
    return (transaction_kind_for_apartment(name, region),)


def _public_transaction_scope(scope):
    if not scope:
        return None
    return {
        "id": scope.get("id", ""),
        "label": scope.get("label", "통합 거래"),
        "sourceName": scope.get("sourceName", ""),
        "sourceNote": scope.get("sourceNote", ""),
    }


def _with_transaction_scope(band, entity):
    if not band:
        return band
    scope = transaction_scope_for_entity(entity)
    count = band.get("sharedTransactionCount", 0)
    if not scope or not count:
        return band
    public_scope = _public_transaction_scope(scope)
    if count < band["transactionCount"]:
        public_scope["label"] = f'{public_scope["label"]} {count}건 포함'
    source_note = str(band.get("sourceNote") or "")
    return {
        **band,
        "transactionScope": public_scope,
        "sourceNote": " · ".join(
            value for value in (source_note, public_scope["label"]) if value
        ),
    }


def _row_matches_entity(row, entity):
    source_id = str(row.get("단지고유번호") or "").strip()
    entity_id = str(entity.get("apartmentId") or "").strip()
    if source_id and entity_id and source_id != entity_id:
        return False
    dong_key = _legal_dong_leaf(entity.get("legalDong"))
    row_dong = _legal_dong_leaf(_source_legal_dong(row))
    entity_jibun = apartment_identity.entity_parcel(entity)
    row_jibun = apartment_identity.parcel_key(_source_jibun(row))
    if dong_key and row_dong != dong_key:
        return False
    lawd_cd = str(entity.get("lawdCd") or "").strip()[:5]
    if lawd_cd and _row_lawd_cd(row) != lawd_cd:
        return False
    if entity_jibun and row_jibun != entity_jibun:
        if not entity_id or source_id != entity_id:
            return False
        return any(
            apartment_identity.parcel_key(_source_jibun(alias)) == entity_jibun
            for alias in apartment_transaction_addresses.expand_source_rows([row])
            if alias.get("transactionAddressCorrection")
        )
    return True


def _dedupe_rows(rows):
    deduped = []
    seen = set()
    for row in rows:
        key = (
            _row_lawd_cd(row),
            compact(_source_legal_dong(row)),
            apartment_identity.parcel_key(_source_jibun(row)),
            compact(row.get("대표단지명")),
            str(row.get("단지고유번호") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def _index_shared_parcels(rows):
    """A common name on one lot cannot assign a trade to multiple registers."""
    parcels = {}
    families = {}
    for row in rows:
        code = row.get("단지고유번호")
        lot = apartment_identity.parcel_key(_source_jibun(row))
        dong = _legal_dong_leaf(_source_legal_dong(row))
        if not code or not lot or not dong or row.get("transactionBuildingNumbers"):
            continue
        entity = real_estate_search.CATALOGUE_BY_ID.get(code)
        if entity and _row_matches_entity(row, entity):
            # Add only evidence tied to this exact registry row, never a
            # location-prefixed search alias or a live NAVER suggestion.
            official = str(row.get("단지명_공시가격") or "")
            short = re.sub(r"마을\d+\(", "마을(", official)
            short = re.sub(r"(마을\([가-힣]+)\d+\)$", r"\1)", short)
            extra = [short] if short != official else []
            if entity.get("saleName"):
                extra.append(entity["saleName"])
            # The apartment register adds a tenure and building count to
            # some numbered sites. The sale feed uses the residential name.
            market = re.sub(r"(\d+단지)일반분양\(\d+개동\)$", r"\1아파트", official)
            if market != official:
                extra.append(market)
            if entity.get("displayName"):
                families.setdefault((_row_lawd_cd(row), dong, compact(entity["name"])), []).append(row)
            if entity.get("displayName") and not apartment_identity.phase_conflicts(official, entity["displayName"]):
                label = entity["displayName"]
                extra.append(label)
                if re.search(r"\d+단지$", label):
                    extra.append(re.sub(r"(\d+)단지$", r"아파트(\1단지)", label))
            if "이편한세상" in official:
                extra.append(official.replace("이편한세상", "e편한세상"))
            group = apartment_search_names.BUILDINGS.get(code)
            # 대흥동 806 has a separate rental register. The building titles
            # show 150 homes in 103동 and 900 in the ten other 1xx buildings.
            if dong == "대흥동" and lot == "806":
                if code == "11440120401223" and entity["households"] == 900:
                    row["parcelBuildings"] = tuple(str(n) for n in range(101, 112) if n != 103)
                if code == "11440120402973" and entity["households"] == 150:
                    row["parcelBuildings"] = ("103",)
            if group and group[:2] == (lot, entity["households"]):
                row["parcelBuildings"] = tuple(str(n) for n in group[3])
                if group[4]:
                    row["parcelSaleRange"] = compact(group[4])
                    extra.append(group[4])
            if extra:
                row["parcelAliases"] = extra
        parcels.setdefault((_row_lawd_cd(row), dong, lot), {})[code] = row
    for siblings in families.values():
        if len(siblings) < 2:
            continue
        # Even a parcel match cannot override a different sibling's exact
        # registered name (e.g. 목련우성 vs 목련우성5).
        official_names = {compact(r.get("단지명_공시가격") or "") for r in siblings} - {""}
        for row in siblings:
            own = compact(row.get("단지명_공시가격") or "")
            row["otherSaleNames"] = tuple(sorted(official_names - {own}))
    for group in parcels.values():
        if len(group) < 2:
            continue
        names = {code: (compact(row.get("단지명_공시가격") or ""),
                        tuple(compact(n) for n in [*_row_name_values(row), *(row.get("거래명") or "").split("|")] if n))
                 for code, row in group.items()}
        for row in group.values():
            row["parcelSaleNames"] = names


# Reviewed register-level evidence for missing buildingDong in MOLIT sales.
# This is NOT an area tolerance: decimals distinguish separate registers.
# No building number is imputed. Never apply to rents, presales or later periods.
# 화정동 953: all 16 REB buildings have known trades. 701–708 use 85.00,
# 711–718 use 84.95. 대흥동 806: 103동 is a distinct rental-only register.
# 공덕동 479: 2단지 has 144 rental homes and 22 sale homes (59.92).
# https://aptsonpoom.com/danji/A10024626
# The same physical 84.94 area also exists in rental stock, so these checks
# require a sale and the reviewed date range, never just the area or address.
_REVIEWED_SALE_AREAS = {
    "41281100007810": ("화정동", "953", "별빛마을7단지", (85.0,)),
    "41281100007813": ("화정동", "953", "별빛마을7단지", (84.95,)),
    "11440120401223": ("대흥동", "806", "마포그랑자이", (59.98, 84.98, 84.99, 96.97)),
    "11440120412603": ("공덕동", "479", "공덕SK리더스뷰", (84.94, 97.7, 115.61)),
}


def _reviewed_unnumbered_sale(row, item):
    rule = _REVIEWED_SALE_AREAS.get(row.get("단지고유번호"))
    if not rule or item.get("transactionKind") != "apartment" or not item.get("dealAmountManwon"):
        return False
    dong, lot, name, areas = rule
    return (item.get("legalDong") == dong and item.get("jibun") == lot
            and item.get("apartment") == name and item.get("exclusiveArea") in areas
            and "2025-01-01" <= str(item.get("dealDate")) <= "2026-12-18"
            and item.get("dealType") == "중개거래")


def _parcel_sale_matches(row, sale, item):
    if sale in row.get("otherSaleNames", ()):
        return False
    names = row.get("parcelSaleNames")
    if not names:
        return True
    if row.get("parcelBuildings"):
        building = str(item.get("buildingDong") or "").strip().removesuffix("동")
        if building and building not in row["parcelBuildings"]:
            return False
        if row.get("parcelSaleRange"):
            return sale == row["parcelSaleRange"]
        return bool(building) or _reviewed_unnumbered_sale(row, item)
    # Prefer the unique public-price name, then another exact source name.
    # A partial match is usable only if it identifies a single register.
    matches = [code for code, (official, _) in names.items() if official == sale]
    if not matches:
        matches = [code for code, (_, values) in names.items() if sale in values]
    if not matches:
        matches = [code for code, (_, values) in names.items()
                   if any(value and (value in sale or sale in value) for value in values)]
    return matches == [row.get("단지고유번호")]


def _source_row_index():
    global _SOURCE_INDEX, _SOURCE_INDEX_SIGNATURE
    signature = tuple(str(path) for path in real_estate_search.APARTMENT_CSV_PATHS)
    if _SOURCE_INDEX is not None and _SOURCE_INDEX_SIGNATURE == signature:
        return _SOURCE_INDEX
    with _SOURCE_INDEX_LOCK:
        if _SOURCE_INDEX is not None and _SOURCE_INDEX_SIGNATURE == signature:
            return _SOURCE_INDEX
        all_rows = []
        exact = {}
        seen = set()
        for row in real_estate_search.apartment_source_rows():
            if row.get("단지종류명") and row.get("단지종류명") != "아파트":
                continue
            lawd_cd = _row_lawd_cd(row)
            if not lawd_cd:
                continue
            entity = real_estate_search.CATALOGUE_BY_ID.get(row.get("단지고유번호"))
            correction = (entity or {}).get("identityCorrection") or {}
            if (correction and correction.get("previousJibun") == row.get("지번")
                    and entity["legalDong"] == _source_legal_dong(row)
                    and entity["lawdCd"] == lawd_cd
                    and entity["publicPriceName"] == row.get("단지명_공시가격")
                    and len(apartment_transaction_addresses.expand_source_rows([row])) == 1):
                # An 읍/면 register can store the 리 inside its old lot string.
                # Keep that legal village when replacing it with a numeric lot.
                row = {**row, "법정동": entity["legalDong"], "지번": entity["jibun"], "주소": entity["address"],
                       "필지고유번호": apartment_sections.parcel_id(entity["cortarNo"], entity["jibun"])}
            key = (
                lawd_cd,
                compact(_source_legal_dong(row)),
                apartment_identity.parcel_key(_source_jibun(row)),
                compact(row.get("대표단지명")),
                str(row.get("단지고유번호") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            all_rows.append(row)
            for value in [*_row_name_values(row), *(row.get("거래명") or "").split("|")]:
                value_key = compact(value)
                if value_key:
                    exact.setdefault(value_key, []).append(row)
        # CSV 스냅샷에 없는 신축 단지: 수동 마스터에 필지 정보(lawdCd·법정동·지번)가
        # 있으면 합성 소스 행을 만들어 실거래를 정확히 연결한다. 필지 정보가 없으면
        # 퍼지 매칭이 다른 지역 유사 이름 거래를 물어오므로 등록하지 않는다.
        for entity in real_estate_search.MANUAL_APARTMENT_MASTER:
            lawd_cd = str(entity.get("lawdCd") or "").strip()
            dong = str(entity.get("legalDong") or "").strip()
            jibun = str(entity.get("jibun") or "").strip()
            if not (lawd_cd and dong and jibun):
                continue
            aliases = [str(alias or "").strip() for alias in (entity.get("aliases") or []) if str(alias or "").strip()]
            row = {
                "대표단지명": entity.get("name", ""),
                "단지명_공시가격": aliases[0] if aliases else "",
                "단지명_건축물대장": aliases[1] if len(aliases) > 1 else "",
                "단지명_도로명주소": aliases[2] if len(aliases) > 2 else "",
                "시도": entity.get("province", ""),
                "시군구": entity.get("district", ""),
                "읍면동": dong,
                "법정동": dong,
                "지번": jibun,
                "필지고유번호": f"{lawd_cd}{'0' * 14}",
            }
            key = (lawd_cd, compact(dong), apartment_identity.parcel_key(jibun), compact(row["대표단지명"]))
            if key in seen:
                continue
            seen.add(key)
            all_rows.append(row)
            for value in [entity.get("name", ""), *aliases]:
                value_key = compact(value)
                if value_key:
                    exact.setdefault(value_key, []).append(row)
        _index_shared_parcels(all_rows)
        _SOURCE_INDEX = (all_rows, exact)
        _SOURCE_INDEX_SIGNATURE = signature
        return _SOURCE_INDEX


def source_rows(name, region=""):
    all_rows, exact_index = _source_row_index()
    entities = _matching_master_entities(name, region)
    unique_entities = {}
    for entity in entities:
        identity = (
            compact(entity.get("province")),
            compact(entity.get("district") or entity.get("city")),
            _legal_dong_leaf(entity.get("legalDong")),
            apartment_identity.entity_parcel(entity),
            str(entity.get("apartmentId") or ""),
        )
        unique_entities.setdefault(identity, entity)
    entities = list(unique_entities.values())
    # 단지명이 같은 마스터가 둘 이상이면 이름·구만으로는 어느 단지인지
    # 확정할 수 없다. 잘못된 거래를 보여주기보다 호출자가 법정동·지번을
    # 넘기도록 빈 결과로 닫는다.
    if len(entities) > 1:
        return []
    if len(entities) == 1:
        return source_rows_for_entity(entities[0], region)
    search_names = [name]
    search_keys = []
    seen_keys = set()
    for value in search_names:
        value_key = compact(value)
        if value_key and value_key not in seen_keys:
            seen_keys.add(value_key)
            search_keys.append(value_key)
    exact_rows = [
        row
        for key in search_keys
        for row in exact_index.get(key, [])
        if _matches_region(row, region)
    ]
    if exact_rows:
        exact_rows = _dedupe_rows(exact_rows)
        identities = {
            (_row_lawd_cd(row), _legal_dong_leaf(_source_legal_dong(row)), apartment_identity.parcel_key(_source_jibun(row)))
            for row in exact_rows
        }
        return exact_rows if len(identities) == 1 else []
    rows = []
    # Fuzzy fallback for names that have no exact public-data alias. The
    # indexed exact path above handles normal complexes without reopening and
    # rescanning every CSV for every candidate.
    for row in all_rows:
        if (
            any(_matches_name(row, value) for value in search_names)
            and _matches_region(row, region)
        ):
            rows.append(row)
    # A generic substring such as "동아" can occur in several unrelated
    # complexes in the same district. When the requested complex has an exact
    # public-data alias, do not mix those fuzzy matches into its transactions.
    rows = _dedupe_rows(rows)
    identities = {
        (_row_lawd_cd(row), _legal_dong_leaf(_source_legal_dong(row)), apartment_identity.parcel_key(_source_jibun(row)))
        for row in rows
    }
    return rows if len(identities) == 1 else []


_FALLBACK_INDEX = None
_FALLBACK_INDEX_LOCK = threading.Lock()


def _source_identity_rows(rows, uid):
    """Keep unidentified rows and exact IDs in source order, including aliases."""
    global _FALLBACK_INDEX
    if not uid:
        return rows
    with _FALLBACK_INDEX_LOCK:
        if _FALLBACK_INDEX is None or _FALLBACK_INDEX[0] is not rows:
            positions = {}
            for i, row in enumerate(rows):
                positions.setdefault(str(row.get("단지고유번호") or "").strip(), []).append(i)
            _FALLBACK_INDEX = rows, positions
        positions = _FALLBACK_INDEX[1]
    return (rows[i] for i in sorted([*positions.get(uid, ()), *positions.get("", ())]))


def source_rows_for_entity(entity, region=""):
    """Resolve public source rows for a known master entity without rescanning masters."""
    entity = entity or {}
    name = str(entity.get("name") or "").strip()
    region = region or entity.get("district") or entity.get("city") or ""
    uid = str(entity.get("apartmentId") or "")
    if uid.startswith("zippick:presale:"):
        official = real_estate_search.CATALOGUE_BY_ID.get(uid)
        if not official or not official.get("presaleName"):
            return []
        row = real_estate_search.presale_catalogue.source_row(official)
        return [row] if _matches_region(row, region) and _row_matches_entity(row, entity) else []
    all_rows, exact_index = _source_row_index()
    search_names = [name, *_entity_alias_values(entity)]
    search_keys = []
    seen_keys = set()
    for value in search_names:
        value_key = compact(value)
        if value_key and value_key not in seen_keys:
            seen_keys.add(value_key)
            search_keys.append(value_key)
    exact_rows = [
        row
        for key in search_keys
        for row in exact_index.get(key, [])
        if _matches_region(row, region) and _row_matches_entity(row, entity)
    ]
    if exact_rows:
        return apartment_transaction_addresses.expand_source_rows(_dedupe_rows(exact_rows))
    rows = [
        row for row in _source_identity_rows(all_rows, uid.strip())
        if _row_matches_entity(row, entity) and _matches_region(row, region)
        and any(_matches_name(row, value) for value in search_names)
    ]
    return apartment_transaction_addresses.expand_source_rows(_dedupe_rows(rows))


def _minimum_area_transactions(transactions, min_area):
    minimum = float(min_area or 0)
    eligible = [
        item for item in transactions
        if float(item.get("exclusiveArea") or 0) >= max(0, minimum - 0.05)
    ]
    if not eligible:
        return []
    area_type = lambda item: max(int(minimum), int(float(item.get("exclusiveArea") or 0)))
    smallest_type = min(area_type(item) for item in eligible)
    matches = [
        item for item in eligible
        if area_type(item) == smallest_type
    ]
    matches.sort(key=lambda row: row.get("dealDate", ""), reverse=True)
    return matches


def _area_target(area_label):
    text = str(area_label or "")
    values = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", text)]
    if values:
        low = min(values)
        high = max(values)
        # Minimum-area results use the integer part of the actual exclusive
        # area as their display label.  A displayed 84㎡ can therefore refer
        # to 84.89㎡ (and 59㎡ to 59.98㎡), so keep a full 1㎡ rounding margin
        # when the detailed transactions are matched again for trend scores.
        return (max(0, low - 1.0), high + 1.0)
    if "84" in text:
        return (75, 95)
    if "59" in text:
        return (50, 70)
    if "49" in text:
        return (40, 58)
    return None


def _matches_area(item, area_label):
    scope = area_scope(area_label)
    if not scope:
        return True
    area = float(item.get("exclusiveArea") or 0)
    return (scope["minSqm"] <= area
            and (area <= scope["maxSqm"] if scope["upperInclusive"] else area < scope["maxSqm"]))


def area_scope(area_label):
    """Expose the exact server-side area filter to report consumers."""
    target = _area_target(area_label)
    if not target:
        return None
    interval = re.search(r"(\d+(?:\.\d+)?)\s*[~〜–-]\s*(\d+(?:\.\d+)?)", str(area_label))
    if interval:
        low, high = map(float, interval.groups())
        if high > low:
            whole = low.is_integer() and high.is_integer()
            return {"version": "exclusive-area-v1", "label": str(area_label),
                    "minSqm": low, "maxSqm": high + 1 if whole else high, "upperInclusive": not whole}
    return {"version": "exclusive-area-v1", "label": str(area_label),
            "minSqm": target[0], "maxSqm": target[1], "upperInclusive": True}


def _is_market_transaction(item):
    """Exclude direct and cancelled deals from market-price calculations."""
    return (not transaction_history.cancelled(item)
            and compact(item.get("dealType")) != compact("직거래"))


def _transaction_recency_weight(item):
    """Give recent contracts more influence without pretending to know asking prices."""
    try:
        deal_date = datetime.date.fromisoformat(str(item.get("dealDate") or "")[:10])
    except ValueError:
        return 0.4
    age_days = max(0, (datetime.date.today() - deal_date).days)
    if age_days <= 30:
        return 1.0
    if age_days <= 90:
        return 0.7
    return 0.4


def _weighted_price_quantile(rows, quantile):
    ordered = sorted(rows, key=lambda row: float(row.get("dealAmountEok") or 0))
    total_weight = sum(_transaction_recency_weight(row) for row in ordered)
    if not ordered or total_weight <= 0:
        return 0.0
    target = total_weight * max(0, min(1, float(quantile)))
    cumulative = 0.0
    for row in ordered:
        cumulative += _transaction_recency_weight(row)
        if cumulative >= target:
            return float(row.get("dealAmountEok") or 0)
    return float(ordered[-1].get("dealAmountEok") or 0)


def _current_price_estimate(transactions):
    """Estimate today's likely transaction band from detailed recent contracts.

    The outer 10% of prices are removed when the sample is large enough, then
    the latest contracts receive more weight. The weighted 25th/50th/75th
    percentiles form the estimate, keeping it distinct from the raw min/max
    range shown as factual recent trades.
    """
    priced = [row for row in transactions if float(row.get("dealAmountEok") or 0) > 0]
    if len(priced) < 3:
        return None
    ordered = sorted(priced, key=lambda row: float(row.get("dealAmountEok") or 0))
    trimmed_count = 0
    if len(ordered) >= 10:
        trim_each_side = max(1, int(len(ordered) * 0.1))
        ordered = ordered[trim_each_side:-trim_each_side]
        trimmed_count = trim_each_side * 2
    low = _weighted_price_quantile(ordered, 0.25)
    middle = _weighted_price_quantile(ordered, 0.5)
    high = _weighted_price_quantile(ordered, 0.75)
    if not low or not middle or not high:
        return None
    return {
        "minPriceEok": round(min(low, high), 2),
        "midPriceEok": round(middle, 2),
        "maxPriceEok": round(max(low, high), 2),
        "sampleCount": len(priced),
        "trimmedCount": trimmed_count,
        "method": "최근 거래 가중 중앙값 · 가중 25~75백분위",
    }


VALUATION_TRADE_LIMIT = 200


def _valuation_trades(transactions):
    """적정 범위 계산에 쓴 거래의 계약일·가격·층을 남긴다.

    지역 가격지수로 거래마다 오늘 기준에 맞출 때 쓴다. 거래가 너무 많으면
    일부만 넘겨 다른 결과를 만들지 않도록 아예 비워 둔다.
    """
    trades = [
        [str(row.get("dealDate") or "")[:10], round(float(row.get("dealAmountEok") or 0), 4), str(row.get("floor") or "")]
        for row in transactions
        if float(row.get("dealAmountEok") or 0) > 0
    ]
    return trades if len(trades) <= VALUATION_TRADE_LIMIT else []


def _shift_month(period, offset):
    value = str(period or "")
    if not re.fullmatch(r"\d{6}", value):
        return ""
    year = int(value[:4])
    month = int(value[4:]) - 1 + int(offset)
    year += month // 12
    month %= 12
    return f"{year}{month + 1:02d}"


def _exclude_price_outliers(prices):
    """Remove isolated prices without erasing a genuinely wide market range."""
    values = [_float_value(value) for value in prices if _float_value(value) > 0]
    if len(values) < 3:
        return values, 0
    middle = statistics.median(values)
    deviations = [abs(value - middle) for value in values]
    median_deviation = statistics.median(deviations)
    tolerance = max(middle * 0.2, median_deviation * 3)
    typical = [value for value in values if abs(value - middle) <= tolerance]
    if len(typical) < 2:
        return values, 0
    return typical, len(values) - len(typical)


def _previous_trade_comparison(transactions):
    """Choose a useful previous trade without hiding the raw prior deal.

    ``previousDeal*`` remains the literal immediately preceding transaction.
    When that deal is one of the isolated prices already excluded from the
    recent-three-month average, ``comparisonDeal*`` points to the nearest
    preceding non-outlier.  This keeps the factual ledger intact while
    preventing a single exceptional family/condition trade from masquerading
    as market-wide price momentum.
    """
    trades = [
        row for row in transactions
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("dealDate") or ""))
        and _float_value(row.get("dealAmountEok")) > 0
    ]
    if len(trades) < 2:
        return {
            "comparisonDealPriceEok": 0,
            "comparisonDealDate": "",
            "comparisonDealSkippedOutlierCount": 0,
        }
    immediate = trades[1]
    result = {
        "comparisonDealPriceEok": round(
            _float_value(immediate.get("dealAmountEok")), 2,
        ),
        "comparisonDealDate": immediate.get("dealDate", ""),
        "comparisonDealSkippedOutlierCount": 0,
    }
    if len(trades) < 3:
        return result

    latest_period = str(trades[0].get("dealDate") or "")[:7].replace("-", "")
    recent_periods = {
        _shift_month(latest_period, offset)
        for offset in (-2, -1, 0)
    }
    recent_trades = [
        row for row in trades
        if str(row.get("dealDate") or "")[:7].replace("-", "") in recent_periods
    ]
    typical_prices, excluded_count = _exclude_price_outliers(
        [row.get("dealAmountEok") for row in recent_trades]
    )
    if excluded_count <= 0:
        return result
    typical_keys = {round(_float_value(value), 8) for value in typical_prices}
    latest_key = round(_float_value(recent_trades[0].get("dealAmountEok")), 8)
    # If the latest trade itself is exceptional, keep the literal comparison;
    # silently replacing its baseline would imply false confidence.
    if latest_key not in typical_keys:
        return result
    for index, row in enumerate(recent_trades[1:], start=1):
        price = _float_value(row.get("dealAmountEok"))
        if round(price, 8) not in typical_keys:
            continue
        skipped = index - 1
        if skipped <= 0:
            return result
        return {
            "comparisonDealPriceEok": round(price, 2),
            "comparisonDealDate": row.get("dealDate", ""),
            "comparisonDealSkippedOutlierCount": skipped,
        }
    return result


def _quarter_trade_stats(transactions):
    trades = [
        row for row in transactions
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("dealDate") or ""))
        and _float_value(row.get("dealAmountEok")) > 0
    ]
    if not trades:
        return {
            "statsThrough": "",
            "recent3AveragePriceEok": 0,
            "recent3TradeCount": 0,
            "recent3AdjustedAveragePriceEok": 0,
            "recent3AdjustedTradeCount": 0,
            "recent3ExcludedTradeCount": 0,
            "previous3AveragePriceEok": 0,
            "previous3TradeCount": 0,
        }
    stats_through = max(str(row["dealDate"]) for row in trades)
    end_period = stats_through[:7].replace("-", "")
    recent_periods = {_shift_month(end_period, offset) for offset in (-2, -1, 0)}
    previous_periods = {_shift_month(end_period, offset) for offset in (-5, -4, -3)}

    def prices_for(periods):
        return [
            _float_value(row.get("dealAmountEok"))
            for row in trades
            if str(row.get("dealDate") or "")[:7].replace("-", "") in periods
        ]

    recent_prices = prices_for(recent_periods)
    previous_prices = prices_for(previous_periods)
    adjusted_recent_prices, excluded_recent_count = _exclude_price_outliers(recent_prices)
    return {
        "statsThrough": stats_through,
        "recent3AveragePriceEok": round(statistics.mean(recent_prices), 2) if recent_prices else 0,
        "recent3TradeCount": len(recent_prices),
        "recent3AdjustedAveragePriceEok": (
            round(statistics.mean(adjusted_recent_prices), 2)
            if adjusted_recent_prices
            else 0
        ),
        "recent3AdjustedTradeCount": len(adjusted_recent_prices),
        "recent3ExcludedTradeCount": excluded_recent_count,
        "previous3AveragePriceEok": round(statistics.mean(previous_prices), 2) if previous_prices else 0,
        "previous3TradeCount": len(previous_prices),
    }


def quarter_trade_stats(transactions):
    """Return the shared recent/previous three-month trade summary."""
    return _quarter_trade_stats(transactions)


def _half_year_trade_stats(transactions):
    """최근 거래월 기준 최근 6개월과 직전 6개월의 평균·표본 수."""
    trades = [
        row for row in transactions
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("dealDate") or ""))
        and _float_value(row.get("dealAmountEok")) > 0
    ]
    if not trades:
        return {
            "recent6AveragePriceEok": 0,
            "recent6TradeCount": 0,
            "previous6AveragePriceEok": 0,
            "previous6TradeCount": 0,
        }
    end_period = max(str(row["dealDate"]) for row in trades)[:7].replace("-", "")
    recent_periods = {_shift_month(end_period, offset) for offset in range(-5, 1)}
    previous_periods = {_shift_month(end_period, offset) for offset in range(-11, -5)}

    def prices_for(periods):
        return [
            _float_value(row.get("dealAmountEok"))
            for row in trades
            if str(row.get("dealDate") or "")[:7].replace("-", "") in periods
        ]

    recent_prices = prices_for(recent_periods)
    previous_prices = prices_for(previous_periods)
    return {
        "recent6AveragePriceEok": round(statistics.mean(recent_prices), 2) if recent_prices else 0,
        "recent6TradeCount": len(recent_prices),
        "previous6AveragePriceEok": round(statistics.mean(previous_prices), 2) if previous_prices else 0,
        "previous6TradeCount": len(previous_prices),
    }


_UNIT_NUMBER_RE = re.compile(r"(\d+)\s*단지")


def _unit_number(value):
    match = _UNIT_NUMBER_RE.search(str(value or ""))
    if not match:
        return ""
    return match.group(1).lstrip("0") or match.group(1)


def _exact_trade_name(value):
    return "".join(apartment_identity.text(value).split()).casefold()


def _matches_transaction(row, item, name, allow_relocated=False, transaction_lawd_cd=""):
    item_name = compact(item.get("apartment"))
    if not item_name or not _parcel_sale_matches(row, item_name, item):
        return False
    correction = row.get("transactionAddressCorrection") or {}
    if correction.get("transactionKind") and item.get("transactionKind") != correction["transactionKind"]:
        return False
    if (correction.get("transactionName")
            and _exact_trade_name(item.get("apartment")) != _exact_trade_name(correction["transactionName"])):
        return False
    row_dong = _legal_dong_leaf(_source_legal_dong(row))
    item_dong = _legal_dong_leaf(item.get("legalDong"))
    # Villages with the same name may belong to different towns.
    source_parts = _source_legal_dong(row).split()
    item_parts = str(item.get("legalDong") or "").split()
    if (len(source_parts) >= 2 and len(item_parts) >= 2
            and source_parts[-2].endswith(("읍", "면")) and item_parts[-2].endswith(("읍", "면"))
            and source_parts[-2] != item_parts[-2]):
        return False
    row_jibun = apartment_identity.parcel_key(_source_jibun(row))
    item_jibun = apartment_identity.parcel_key(item.get("jibun"))
    same_address = bool(row_dong and row_jibun and row_dong == item_dong and row_jibun == item_jibun)
    # A reviewed sale alias can resolve a numbering conflict only at this exact
    # address. Never use normalized substring matching to grant this exception.
    verified_name = bool(
        row.get("거래명") and same_address and not row.get("transactionBuildingNumbers")
        and item.get("transactionKind") in (TRANSACTION_KIND_APARTMENT, TRANSACTION_KIND_PRESALE)
        and _exact_trade_name(item.get("apartment")) in {
            _exact_trade_name(value) for value in row["거래명"].split("|") if value.strip()
        }
    )
    if verified_name:
        return True
    if row.get("addressOnlySale") or str(row.get("단지고유번호") or "").startswith(("zippick:molit:", "zippick:presale:")):
        return False
    if row_jibun.endswith("가-"):
        # Temporary lots recur across unrelated projects and phases.
        if row.get("거래명") or not same_address or not any(
            _exact_trade_name(value) == _exact_trade_name(item.get("apartment"))
            for value in _row_name_values(row) if value
        ):
            return False
    entity = real_estate_search.CATALOGUE_BY_ID.get(row.get("단지고유번호"))
    if entity and entity.get("displayName"):
        if apartment_identity.phase_conflicts(entity["displayName"], item.get("apartment")):
            return False
        if name == entity["name"]:
            name = apartment_identity.lookup_name(entity)
    scope = _transaction_scope_for_row(row)
    names = [
        name,
        *_row_name_values(row),
        *([scope.get("sourceName")] if scope and scope.get("sourceName") else []),
    ]
    exact_name_match = any(compact(value) == item_name for value in names)
    name_match = any(compact(value) and (compact(value) == item_name or compact(value) in item_name or item_name in compact(value)) for value in names)
    if not name_match:
        return False
    # A project name containing a shorter building name is not proof of a
    # sale at that site. Without a lot require the exact name and legal dong.
    if not row_jibun and row.get("상태") in PRESALE_STATUSES:
        if not row_dong or row_dong != item_dong or not exact_name_match:
            return False
    if apartment_identity.phase_conflicts(name, item.get('apartment')):
        return False
    # A shared parcel alone cannot attribute an unnumbered trade to a section.
    # The sole exception is an explicit reviewed scope whose public source
    # declares that its unnumbered records cover the listed sections together.
    buildings = row.get('transactionBuildingNumbers') or []
    if buildings:
        building = re.sub(r'[^0-9]', '', str(item.get('buildingDong') or ''))
        if building and building not in buildings:
            return False
        if (
            not building
            and not _unit_number(item.get('apartment'))
            and not is_shared_trade(scope, item)
        ):
            return False
    if allow_relocated and not same_address:
        return exact_name_match and apartment_transaction_addresses.renamed_dong_matches(
            row, transaction_lawd_cd, item_dong, item_jibun,
        )
    if row_dong and item_dong != row_dong:
        return False
    # Unit numbers can reject a different complex, never override a parcel mismatch.
    query_unit = _unit_number(name)
    item_unit = _unit_number(item.get("apartment"))
    if query_unit and item_unit and query_unit != item_unit:
        return False
    if row_jibun and row_jibun != item_jibun:
        return False
    return True


def _matching_transactions(rows, name, area_label, lookback_months, monthly):
    matches = []
    seen = set()
    months = _deal_months(lookback_months)
    for row in apartment_transaction_addresses.trade_rows(rows):
        # Repeated trades at one parcel usually have identical identity fields.
        # Reviewed building/area exceptions also depend on the trade itself.
        identities = {}
        by_trade = bool(row.get("parcelBuildings") or row.get("transactionBuildingNumbers"))
        source_lawd_cd = _row_lawd_cd(row)
        for lawd_cd in related_lawd_codes(source_lawd_cd):
            for deal_ymd in months:
                items = monthly.get((lawd_cd, deal_ymd))
                if not items:
                    continue
                relocated = lawd_cd != source_lawd_cd
                candidates = (
                    _relocated_candidates(lawd_cd, deal_ymd, items, row, name)
                    if relocated
                    # Numbered complexes still require the same parcel in
                    # _matches_transaction. Relocations use the other branch.
                    else _items_for_source_row(lawd_cd, deal_ymd, items, row)
                )
                for item in candidates:
                    if not _is_market_transaction(item):
                        continue
                    if not _matches_area(item, area_label):
                        continue
                    identity = (lawd_cd, item.get("transactionKind"), item.get("apartment"),
                                item.get("legalDong"), item.get("jibun"), item.get("buildingDong"))
                    if by_trade or identity not in identities:
                        identities[identity] = _matches_transaction(
                            row, item, name, allow_relocated=relocated, transaction_lawd_cd=lawd_cd,
                        )
                    if not identities[identity]:
                        continue
                    key = (
                        item.get("apartment"),
                        item.get("dealDate"),
                        item.get("dealAmountManwon") or item.get("depositManwon"),
                        item.get("exclusiveArea"),
                        item.get("floor"),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    correction = row.get("transactionAddressCorrection")
                    if is_shared_trade(_transaction_scope_for_row(row), item):
                        item = {**item, "transactionScope": _public_transaction_scope(row["transactionScope"])}
                    if correction:
                        item = {**item, "transactionAddressCorrection": correction}
                    matches.append(item)
    matches.sort(key=lambda row: row.get("dealDate", ""), reverse=True)
    return matches


def _dedupe_transactions(transactions):
    deduped = []
    seen = set()
    for item in transactions:
        key = (
            item.get("apartment"),
            item.get("dealDate"),
            item.get("dealAmountManwon") or item.get("depositManwon"),
            item.get("exclusiveArea"),
            item.get("floor"),
            item.get("transactionKind"),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    deduped.sort(key=lambda row: row.get("dealDate", ""), reverse=True)
    return deduped


def transactions_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
    *,
    monthly_cache=None,
):
    rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
    if not rows:
        return []
    cache_options = {"monthly_cache": monthly_cache} if monthly_cache is not None else {}
    transaction_kinds = _transaction_kinds_for_apartment(name, region, entity)
    if len(transaction_kinds) > 1:
        return _dedupe_transactions([
            transaction
            for transaction_kind in transaction_kinds
            for transaction in _transactions_for_apartment_kind(
                rows, name, area_label, lookback_months, transaction_kind, **cache_options,
            )
        ])
    transaction_kind = transaction_kinds[0]
    transactions = _transactions_for_apartment_kind(
        rows,
        name,
        area_label,
        lookback_months,
        transaction_kind,
        **cache_options,
    )
    if transaction_kind == TRANSACTION_KIND_PRESALE:
        completed_transactions = _transactions_for_apartment_kind(
            rows,
            name,
            area_label,
            lookback_months,
            TRANSACTION_KIND_APARTMENT,
            **cache_options,
        )
        if _latest_trade_date(completed_transactions) > _latest_trade_date(transactions):
            return completed_transactions
    return transactions


def _transactions_for_apartment_kind(
    rows,
    name,
    area_label,
    lookback_months,
    transaction_kind,
    *,
    monthly_cache=None,
):
    lawd_cds = sorted({
        code
        for row in rows
        for code in related_lawd_codes(_row_lawd_cd(row))
    })
    month_values = _deal_months(lookback_months)
    # A leader calculation compares hundreds of complexes in the same
    # district against one set of monthly source files.
    source_months = monthly_cache if monthly_cache is not None else {}
    monthly = {}
    missing = []
    for lawd_cd in lawd_cds:
        for deal_ymd in month_values:
            key = (transaction_kind, lawd_cd, deal_ymd)
            if key in source_months:
                monthly[(lawd_cd, deal_ymd)] = source_months[key]
            else:
                missing.append((lawd_cd, deal_ymd))
    prefetch_months(missing, transaction_kind=transaction_kind)
    for lawd_cd, deal_ymd in missing:
        try:
            items = (
                fetch_month(lawd_cd, deal_ymd, transaction_kind=transaction_kind)
                if transaction_kind == TRANSACTION_KIND_PRESALE
                else fetch_month(lawd_cd, deal_ymd)
            )
        except Exception:
            continue
        monthly[(lawd_cd, deal_ymd)] = items
        source_months[(transaction_kind, lawd_cd, deal_ymd)] = items
    return _matching_transactions(rows, name, area_label, lookback_months, monthly)


def _latest_trade_date(transactions):
    return max(
        (
            str(row.get("dealDate") or "")
            for row in transactions
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("dealDate") or ""))
        ),
        default="",
    )


def transactions_for_apartment_cached(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
    allow_stale=False,
    *,
    monthly_cache=None,
):
    """Match the official feeds without issuing any new public API requests."""
    rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
    if not rows:
        return []
    month_values = _deal_months(lookback_months)
    lawd_cds = sorted({code for row in rows for code in related_lawd_codes(_row_lawd_cd(row))})

    source_months = monthly_cache if monthly_cache is not None else {}

    def load_kind(transaction_kind):
        monthly = {}
        for lawd_cd in lawd_cds:
            for deal_ymd in month_values:
                key = (transaction_kind, lawd_cd, deal_ymd, allow_stale)
                if key not in source_months:
                    items = _read_cached_month_memory(lawd_cd, deal_ymd, transaction_kind=transaction_kind)
                    if items is None and allow_stale:
                        items = _read_cached_month(lawd_cd, deal_ymd, allow_stale=True,
                                                   transaction_kind=transaction_kind)
                    source_months[key] = items
                items = source_months[key]
                if items is not None:
                    monthly[(lawd_cd, deal_ymd)] = items
        return _matching_transactions(rows, name, area_label, lookback_months, monthly)

    kinds = _transaction_kinds_for_apartment(name, region, entity)
    if len(kinds) > 1:
        return _dedupe_transactions([transaction for kind in kinds for transaction in load_kind(kind)])
    transactions = load_kind(kinds[0])
    if kinds[0] == TRANSACTION_KIND_PRESALE:
        completed = load_kind(TRANSACTION_KIND_APARTMENT)
        if _latest_trade_date(completed) > _latest_trade_date(transactions):
            return completed
    return transactions


def rent_transactions_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return matching apartment rent contracts from the official MOLIT feed."""
    rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
    if not rows:
        return []
    lawd_cds = sorted({
        code
        for row in rows
        for code in related_lawd_codes(_row_lawd_cd(row))
    })
    month_values = _deal_months(lookback_months)
    prefetch_months(
        ((lawd_cd, deal_ymd) for lawd_cd in lawd_cds for deal_ymd in month_values),
        transaction_kind=TRANSACTION_KIND_RENT,
    )
    monthly = {}
    for lawd_cd in lawd_cds:
        for deal_ymd in month_values:
            try:
                monthly[(lawd_cd, deal_ymd)] = fetch_month(
                    lawd_cd,
                    deal_ymd,
                    transaction_kind=TRANSACTION_KIND_RENT,
                )
            except Exception:
                continue
    return _matching_transactions(rows, name, area_label, lookback_months, monthly)


def rent_transactions_for_apartment_cached(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return matching rent contracts using only local month caches."""
    rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
    if not rows:
        return []
    monthly = {}
    month_values = _deal_months(lookback_months)
    lawd_cds = sorted({
        code
        for row in rows
        for code in related_lawd_codes(_row_lawd_cd(row))
    })
    for lawd_cd in lawd_cds:
        for deal_ymd in month_values:
            items = _read_cached_month_memory(
                lawd_cd,
                deal_ymd,
                transaction_kind=TRANSACTION_KIND_RENT,
            )
            if items is not None:
                monthly[(lawd_cd, deal_ymd)] = items
    return _matching_transactions(rows, name, area_label, lookback_months, monthly)


def _jeonse_payload(name, region, area_label, lookback_months, rents, sale_price_eok=0):
    jeonse = [
        row for row in rents
        if _float_value(row.get("depositEok")) > 0
        and _clean_money(row.get("monthlyRentManwon")) == 0
    ]
    if not jeonse:
        return None
    jeonse.sort(key=lambda row: str(row.get("dealDate") or ""), reverse=True)
    deposits = sorted(_float_value(row.get("depositEok")) for row in jeonse)
    latest = jeonse[0]
    median_deposit = round(statistics.median(deposits), 2)
    latest_deposit = round(_float_value(latest.get("depositEok")), 2)
    sale_price = _float_value(sale_price_eok)
    basis_deposit = latest_deposit or median_deposit
    ratio = round(basis_deposit / sale_price * 100, 1) if sale_price > 0 and basis_deposit > 0 else None
    return {
        "name": name,
        "region": region,
        "areaLabel": area_label,
        "lookbackMonths": lookback_months,
        "latestJeonseDepositEok": latest_deposit,
        "latestJeonseDate": latest.get("dealDate", ""),
        "latestJeonseExclusiveArea": latest.get("exclusiveArea"),
        "latestJeonseFloor": latest.get("floor", ""),
        "medianJeonseDepositEok": median_deposit,
        "minJeonseDepositEok": round(min(deposits), 2),
        "maxJeonseDepositEok": round(max(deposits), 2),
        "jeonseTransactionCount": len(jeonse),
        "jeonseRatioPct": ratio,
        "jeonseSalePriceBasisEok": round(sale_price, 2) if sale_price > 0 else 0,
        "jeonseSourceNote": f"국토부 전월세 실거래가 최근 {lookback_months}개월 · 월세 제외",
    }


def _bundled_jeonse_index():
    global _BUNDLED_JEONSE_SNAPSHOT, _BUNDLED_JEONSE_INDEX
    if _BUNDLED_JEONSE_INDEX is not None:
        return _BUNDLED_JEONSE_SNAPSHOT or {}, _BUNDLED_JEONSE_INDEX
    if not BUNDLED_JEONSE_SNAPSHOT_PATH.exists():
        _BUNDLED_JEONSE_SNAPSHOT = {}
        _BUNDLED_JEONSE_INDEX = {}
        return _BUNDLED_JEONSE_SNAPSHOT, _BUNDLED_JEONSE_INDEX
    try:
        payload = json.loads(BUNDLED_JEONSE_SNAPSHOT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    index = {}
    for entry in payload.get("entries") or []:
        lawd_cd = str(entry.get("lawdCd") or "").strip()
        dong_key = str(entry.get("legalDongKey") or compact(entry.get("legalDong"))).strip()
        jibun_key = apartment_identity.parcel_key(entry.get("jibun") or entry.get("jibunKey"))
        if not (lawd_cd and dong_key and jibun_key):
            continue
        index.setdefault((lawd_cd, dong_key, jibun_key), []).append(entry)
    _BUNDLED_JEONSE_SNAPSHOT = payload
    _BUNDLED_JEONSE_INDEX = index
    return payload, index


def bundled_jeonse_ratio_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    sale_price_eok=0,
    entity=None,
):
    """Return packaged real jeonse-trade summary when the live rent API is unavailable."""
    snapshot, index = _bundled_jeonse_index()
    rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
    if not rows:
        return None
    target = _area_target(area_label)
    candidates = []
    seen = set()
    for row in rows:
        identity = (
            _row_lawd_cd(row),
            compact(_source_legal_dong(row)),
            apartment_identity.parcel_key(_source_jibun(row)),
        )
        for entry in index.get(identity, []):
            area = _float_value(entry.get("latestJeonseExclusiveArea")) or _float_value(entry.get("areaBucket"))
            if target and not (target[0] <= area <= target[1]):
                continue
            key = (
                entry.get("lawdCd"),
                entry.get("legalDongKey"),
                entry.get("jibunKey"),
                entry.get("areaBucket"),
                entry.get("latestJeonseDate"),
                entry.get("latestJeonseDepositEok"),
            )
            if key in seen:
                continue
            seen.add(key)
            candidates.append(entry)
    if not candidates:
        return None
    candidates.sort(
        key=lambda entry: (
            str(entry.get("latestJeonseDate") or ""),
            _float_value(entry.get("jeonseTransactionCount")),
        ),
        reverse=True,
    )
    latest = candidates[0]
    deposits = [
        _float_value(entry.get("latestJeonseDepositEok"))
        for entry in candidates
        if _float_value(entry.get("latestJeonseDepositEok")) > 0
    ]
    medians = [
        _float_value(entry.get("medianJeonseDepositEok"))
        for entry in candidates
        if _float_value(entry.get("medianJeonseDepositEok")) > 0
    ]
    min_deposits = [
        _float_value(entry.get("minJeonseDepositEok"))
        for entry in candidates
        if _float_value(entry.get("minJeonseDepositEok")) > 0
    ]
    max_deposits = [
        _float_value(entry.get("maxJeonseDepositEok"))
        for entry in candidates
        if _float_value(entry.get("maxJeonseDepositEok")) > 0
    ]
    if not deposits:
        return None
    sale_price = _float_value(sale_price_eok)
    latest_deposit = round(_float_value(latest.get("latestJeonseDepositEok")), 2)
    ratio = round(latest_deposit / sale_price * 100, 1) if sale_price > 0 and latest_deposit > 0 else None
    months = snapshot.get("lookbackMonths") or lookback_months
    return {
        "name": name,
        "region": region,
        "areaLabel": area_label,
        "lookbackMonths": months,
        "latestJeonseDepositEok": latest_deposit,
        "latestJeonseDate": latest.get("latestJeonseDate", ""),
        "latestJeonseExclusiveArea": latest.get("latestJeonseExclusiveArea"),
        "latestJeonseFloor": latest.get("latestJeonseFloor", ""),
        "medianJeonseDepositEok": round(statistics.median(medians or deposits), 2),
        "minJeonseDepositEok": round(min(min_deposits or deposits), 2),
        "maxJeonseDepositEok": round(max(max_deposits or deposits), 2),
        "jeonseTransactionCount": int(sum(_float_value(entry.get("jeonseTransactionCount")) for entry in candidates)),
        "jeonseRatioPct": ratio,
        "jeonseSalePriceBasisEok": round(sale_price, 2) if sale_price > 0 else 0,
        "jeonseSourceNote": f"국토부 전월세 실거래가 최근 {months}개월 저장 요약 · 월세 제외",
    }


def jeonse_ratio_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    sale_price_eok=0,
    entity=None,
):
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    return _jeonse_payload(
        name,
        region,
        area_label,
        lookback_months,
        rent_transactions_for_apartment(
            name,
            region=region,
            area_label=area_label,
            lookback_months=lookback_months,
            entity=entity,
        ),
        sale_price_eok=sale_price_eok,
    )


def cached_jeonse_ratio_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    sale_price_eok=0,
    entity=None,
):
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    return _jeonse_payload(
        name,
        region,
        area_label,
        lookback_months,
        rent_transactions_for_apartment_cached(
            name,
            region=region,
            area_label=area_label,
            lookback_months=lookback_months,
            entity=entity,
        ),
        sale_price_eok=sale_price_eok,
    )


def cached_month_coverage_for_apartment(
    name,
    region="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Report whether every expected local month cache is available."""
    rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
    if not rows:
        return {
            "complete": False,
            "cachedMonthCount": 0,
            "expectedMonthCount": 0,
        }
    transaction_kinds = _transaction_kinds_for_apartment(name, region, entity)
    month_values = _deal_months(int(lookback_months or RECENT_LOOKBACK_MONTHS))
    lawd_cds = sorted({
        code
        for row in rows
        for code in related_lawd_codes(_row_lawd_cd(row))
    })
    expected = len(lawd_cds) * len(month_values) * len(transaction_kinds)
    cached = sum(
        _read_cached_month_memory(
            lawd_cd,
            deal_ymd,
            transaction_kind=transaction_kind,
        ) is not None
        for transaction_kind in transaction_kinds
        for lawd_cd in lawd_cds
        for deal_ymd in month_values
    )
    return {
        "complete": bool(expected and cached == expected),
        "cachedMonthCount": cached,
        "expectedMonthCount": expected,
    }


def _transactions_in_recent_months(transactions, lookback_months):
    allowed = set(_deal_months(int(lookback_months or RECENT_LOOKBACK_MONTHS)))
    return [
        row
        for row in transactions
        if str(row.get("dealDate") or "")[:7].replace("-", "") in allowed
    ]


def area_value(area):
    """Keep all source decimals in requests and keys. Round only display text."""
    return str(float(area)).removesuffix(".0")


def selected_price_bands(price_band):
    """Choose the same primary and comparison windows in cached and live paths."""
    live = price_band()
    if live and int(live.get("transactionCount") or 0) < 3:
        extended = price_band(12)
        if extended and int(extended.get("transactionCount") or 0) >= int(live.get("transactionCount") or 0):
            live = extended
    # 최근 6·12개월에 거래가 없다고 가격 칸을 비우지 않는다. 같은 단지·같은
    # 평형으로 확인되는 공식 거래만, 제한된 과거 범위에서 한 번 더 찾는다.
    if not live:
        live = price_band(config.MOLIT_STALE_TRANSACTION_LOOKBACK_MONTHS)
    if not live:
        return None, None
    comparison = live
    if (
        int(live.get("recent3TradeCount") or 0) < 5
        and int(live.get("lookbackMonths") or RECENT_LOOKBACK_MONTHS) < 12
    ):
        extended = price_band(12)
        if extended:
            comparison = extended
    return live, comparison


def cached_market_bundle_for_apartment(
    name,
    region="",
    area_label="",
    min_area=0,
    lookback_months=None,
    entity=None,
):
    """Build selected-area price bands and signal transactions in one cache scan."""
    lookback_months = int(lookback_months or config.MOLIT_SIGNAL_LOOKBACK_MONTHS)
    selected_area_label = area_label
    selected = transactions_for_apartment_cached(
        name, region=region, area_label=area_label, lookback_months=lookback_months, entity=entity,
    )
    # Only a minimum-area search can choose another unit. A specific selection
    # without a trade must stay empty even when larger apartments were sold.
    if not area_label and float(min_area or 0) > 0:
        selected = _minimum_area_transactions(selected, float(min_area))
        if selected:
            selected_area_label = area_value(selected[0]["exclusiveArea"])

    def price_band(months=RECENT_LOOKBACK_MONTHS):
        window = min(months, lookback_months)
        trades = _transactions_in_recent_months(selected, window)
        return _with_transaction_scope(_price_band_payload(
            name, region, selected_area_label, window, trades,
        ), entity)

    band, comparison_band = selected_price_bands(price_band)
    latest_observed = selected[0] if selected else {}
    return {
        "band": band,
        "comparison": comparison_band or band,
        "transactions": _transactions_in_recent_months(
            selected,
            config.MOLIT_SIGNAL_LOOKBACK_MONTHS,
        ),
        "lastObserved": ({
            "lastObservedDealPriceEok": round(
                float(latest_observed.get("dealAmountEok") or 0),
                2,
            ),
            "lastObservedDealExclusiveArea": latest_observed.get("exclusiveArea"),
            "lastObservedDealFloor": latest_observed.get("floor", ""),
            "lastObservedDealDate": latest_observed.get("dealDate", ""),
            "lastObservedDealNote": (
                f"국토부 실거래가 최근 {lookback_months}개월 확장 조회"
            ),
        } if latest_observed else None),
        "coverage": cached_month_coverage_for_apartment(
            name,
            region=region,
            lookback_months=lookback_months,
            entity=entity,
        ),
    }


def area_options_for_apartment(
    name,
    region="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return recently traded exclusive-area types for a complex.

    Public transaction records often express the same marketed unit type with
    slightly different decimals (for example 59.82㎡ and 59.98㎡). Nearby
    values are grouped so the UI presents useful choices instead of a long list
    of nearly identical buttons.
    """
    transactions = transactions_for_apartment(
        name,
        region=region,
        area_label="",
        lookback_months=lookback_months,
        entity=entity,
    )
    if _transaction_kinds_for_apartment(name, region, entity) == (TRANSACTION_KIND_PRESALE,):
        rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
        if rows:
            transactions = _dedupe_transactions([
                *transactions,
                *_transactions_for_apartment_kind(
                    rows,
                    name,
                    "",
                    lookback_months,
                    TRANSACTION_KIND_PRESALE,
                ),
            ])
    clusters = []
    for transaction in sorted(
        transactions,
        key=lambda item: float(item.get("exclusiveArea") or 0),
    ):
        area = float(transaction.get("exclusiveArea") or 0)
        if area <= 0:
            continue
        cluster = next(
            (
                candidate
                for candidate in clusters
                if abs(area - candidate["representative"]) <= 1.25
            ),
            None,
        )
        if cluster is None:
            cluster = {
                "areas": [],
                "transactions": [],
                "representative": area,
            }
            clusters.append(cluster)
        cluster["areas"].append(area)
        cluster["transactions"].append(transaction)
        ordered_areas = sorted(cluster["areas"])
        cluster["representative"] = ordered_areas[len(ordered_areas) // 2]

    options = []
    for cluster in clusters:
        areas = cluster["areas"]
        representative = float(cluster["representative"])
        low_label = int(min(areas))
        high_label = int(max(areas))
        label = (
            f"전용 {low_label}㎡"
            if low_label == high_label
            else f"전용 {low_label}~{high_label}㎡"
        )
        options.append({
            "value": area_value(representative),
            "label": label,
            "transactionCount": len(cluster["transactions"]),
            "latestDealDate": max(
                str(item.get("dealDate") or "")
                for item in cluster["transactions"]
            ),
        })
    return options


def latest_transaction_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=None,
    skip_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    lookback_months = int(lookback_months or config.MOLIT_STALE_TRANSACTION_LOOKBACK_MONTHS)
    skip_months = max(0, int(skip_months or 0))
    rows = source_rows_for_entity(entity, region) if entity else source_rows(name, region)
    if not rows:
        return None
    transaction_kinds = _transaction_kinds_for_apartment(name, region, entity)
    lawd_cds = sorted({
        code
        for row in rows
        for code in related_lawd_codes(_row_lawd_cd(row))
    })
    month_values = _deal_months(lookback_months)[skip_months:]
    batch_size = max(1, config.MOLIT_STALE_PREFETCH_BATCH_MONTHS)
    for batch_start in range(0, len(month_values), batch_size):
        month_batch = month_values[batch_start:batch_start + batch_size]
        # 최신 월부터 순서대로 훑되, 배치 단위로 병렬 프리페치해서
        # 거래가 뜸한 단지의 한 달씩 순차 조회(최대 수십 회)를 제거한다.
        matches = []
        for transaction_kind in transaction_kinds:
            prefetch_months(
                ((lawd_cd, deal_ymd) for lawd_cd in lawd_cds for deal_ymd in month_batch),
                transaction_kind=transaction_kind,
            )
            candidate = _scan_months_for_latest(
                month_batch, lawd_cds, rows, name, area_label, transaction_kind=transaction_kind,
            )
            if candidate:
                matches.append(candidate)
        matched = max(matches, key=lambda item: item.get("dealDate", ""), default=None)
        if matched:
            return {
                "name": name,
                "region": region,
                "areaLabel": area_label,
                "latestDealPriceEok": round(float(matched.get("dealAmountEok") or 0), 2),
                "latestDealExclusiveArea": matched.get("exclusiveArea"),
                "latestDealFloor": matched.get("floor", ""),
                "latestDealDate": matched.get("dealDate", ""),
                "sourceNote": f"국토부 실거래가 최근 {lookback_months}개월 확장 조회",
            }
    return None


def _scan_months_for_latest(
    month_values,
    lawd_cds,
    rows,
    name,
    area_label,
    transaction_kind=TRANSACTION_KIND_APARTMENT,
):
    for deal_ymd in month_values:
        month_matches = []
        for lawd_cd in lawd_cds:
            try:
                items = (
                    fetch_month(
                        lawd_cd,
                        deal_ymd,
                        transaction_kind=transaction_kind,
                    )
                    if transaction_kind == TRANSACTION_KIND_PRESALE
                    else fetch_month(lawd_cd, deal_ymd)
                )
            except Exception:
                continue
            for source_row in apartment_transaction_addresses.trade_rows(rows):
                source_lawd_cd = _row_lawd_cd(source_row)
                if lawd_cd not in related_lawd_codes(source_lawd_cd):
                    continue
                # 행정구역 개편으로 옮겨진 코드에서는 _matching_transactions와 같이 단지 이름으로 찾는다.
                relocated = lawd_cd != source_lawd_cd
                candidates = (
                    _relocated_candidates(lawd_cd, deal_ymd, items, source_row, name)
                    if relocated
                    else _items_for_source_row(lawd_cd, deal_ymd, items, source_row)
                )
                for item in candidates:
                    if not _is_market_transaction(item):
                        continue
                    if not _matches_area(item, area_label):
                        continue
                    if not _matches_transaction(
                        source_row, item, name, allow_relocated=relocated, transaction_lawd_cd=lawd_cd,
                    ):
                        continue
                    month_matches.append(item)
        if month_matches:
            month_matches.sort(key=lambda row: row.get("dealDate", ""), reverse=True)
            return month_matches[0]
    return None


def _price_band_payload(name, region, area_label, lookback_months, transactions):
    priced_transactions = sorted(
        (row for row in transactions if row.get("dealAmountEok")),
        key=lambda row: str(row.get("dealDate") or ""),
        reverse=True,
    )
    prices = sorted(float(row.get("dealAmountEok") or 0) for row in priced_transactions)
    if not prices:
        return None
    latest = priced_transactions[0]
    previous = priced_transactions[1] if len(priced_transactions) > 1 else {}
    estimate = _current_price_estimate(priced_transactions)
    # 가장 최근 거래의 가격 위치를 평가할 때 자기 가격이 적정 범위를
    # 끌어당기지 않도록 최신 거래를 뺀 별도 범위를 함께 만든다.
    latest_excluded_estimate = _current_price_estimate(priced_transactions[1:])
    return {
        "name": name,
        "region": region,
        "areaLabel": area_label,
        "lookbackMonths": lookback_months,
        "minPriceEok": round(min(prices), 2),
        "midPriceEok": round(statistics.median(prices), 2),
        "averagePriceEok": round(statistics.mean(prices), 2),
        "maxPriceEok": round(max(prices), 2),
        "latestDealPriceEok": round(float(latest.get("dealAmountEok") or 0), 2),
        "latestDealExclusiveArea": latest.get("exclusiveArea"),
        "latestDealFloor": latest.get("floor", ""),
        "previousDealPriceEok": round(float(previous.get("dealAmountEok") or 0), 2),
        "previousDealDate": previous.get("dealDate", ""),
        "transactionCount": len(prices),
        "latestDealDate": latest.get("dealDate", ""),
        "sourceNote": f"국토부 실거래가 최근 {lookback_months}개월",
        "transactionAddressCorrection": latest.get("transactionAddressCorrection"),
        "sharedTransactionCount": sum(bool(t.get("transactionScope")) for t in priced_transactions),
        "currentEstimateMinPriceEok": (estimate or {}).get("minPriceEok"),
        "currentEstimateMidPriceEok": (estimate or {}).get("midPriceEok"),
        "currentEstimateMaxPriceEok": (estimate or {}).get("maxPriceEok"),
        "currentEstimateSampleCount": (estimate or {}).get("sampleCount", 0),
        "currentEstimateTrimmedCount": (estimate or {}).get("trimmedCount", 0),
        "currentEstimateMethod": (estimate or {}).get("method", ""),
        "valuationEstimateMinPriceEok": (latest_excluded_estimate or {}).get("minPriceEok"),
        "valuationEstimateMidPriceEok": (latest_excluded_estimate or {}).get("midPriceEok"),
        "valuationEstimateMaxPriceEok": (latest_excluded_estimate or {}).get("maxPriceEok"),
        "valuationEstimateSampleCount": (latest_excluded_estimate or {}).get("sampleCount", 0),
        "valuationEstimateMethod": (
            "가장 최근 거래를 제외한 " + (latest_excluded_estimate or {}).get("method", "")
            if latest_excluded_estimate else ""
        ),
        "valuationTrades": _valuation_trades(priced_transactions[1:]) if latest_excluded_estimate else [],
        **_previous_trade_comparison(priced_transactions),
        **_quarter_trade_stats(priced_transactions),
        **_half_year_trade_stats(priced_transactions),
    }


def price_band_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    cache_key = _price_band_cache_key(
        name, region, area_label, lookback_months, entity=entity,
    )
    with _PRICE_BAND_CACHE_LOCK:
        cache_hit, cached_band = _read_cached_price_band(cache_key)
    if cache_hit:
        return cached_band

    band = _with_transaction_scope(_price_band_payload(
        name,
        region,
        area_label,
        lookback_months,
        transactions_for_apartment(
            name,
            region=region,
            area_label=area_label,
            lookback_months=lookback_months,
            entity=entity,
        ),
    ), entity)
    with _PRICE_BAND_CACHE_LOCK:
        _write_cached_price_band(cache_key, band)
    return band


def cached_price_band_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return a price band without making any network request."""
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    cache_key = _price_band_cache_key(
        name, region, area_label, lookback_months, entity=entity,
    )
    with _PRICE_BAND_CACHE_LOCK:
        cache_hit, cached_band = _read_cached_price_band(cache_key)
    if cache_hit:
        return cached_band
    return _with_transaction_scope(_price_band_payload(
        name,
        region,
        area_label,
        lookback_months,
        transactions_for_apartment_cached(
            name,
            region=region,
            area_label=area_label,
            lookback_months=lookback_months,
            entity=entity,
        ),
    ), entity)


def stored_price_band_for_apartment(
    name,
    region="",
    area_label="",
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return only an already-materialized price band, without deriving it."""
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    cache_key = _price_band_cache_key(
        name, region, area_label, lookback_months, entity=entity,
    )
    with _PRICE_BAND_CACHE_LOCK:
        cache_hit, cached_band = _read_cached_price_band(cache_key)
    return cached_band if cache_hit else None


def _minimum_area_price_band_payload(name, region, minimum, lookback_months, transactions):
    minimum = float(minimum or 0)
    transactions = _minimum_area_transactions(
        transactions,
        minimum,
    )
    prices = sorted(float(row.get("dealAmountEok") or 0) for row in transactions if row.get("dealAmountEok"))
    if not prices:
        return None
    latest = transactions[0]
    previous = next((row for row in transactions[1:] if row.get("dealAmountEok")), {})
    estimate = _current_price_estimate(transactions)
    # 최소 면적 조건으로 고른 평형도 일반 평형 조회와 같은 기준을 쓴다.
    # 가장 최근 거래를 제외해야 그 거래가 적정 범위를 스스로 끌어당기지 않는다.
    latest_excluded_estimate = _current_price_estimate(transactions[1:])
    display_area = max(int(minimum), int(float(latest.get("exclusiveArea") or 0)))
    return {
        "name": name,
        "region": region,
        "areaLabel": f"전용 {display_area}㎡",
        "lookbackMonths": lookback_months,
        "minPriceEok": round(min(prices), 2),
        "midPriceEok": round(statistics.median(prices), 2),
        "averagePriceEok": round(statistics.mean(prices), 2),
        "maxPriceEok": round(max(prices), 2),
        "latestDealPriceEok": round(float(latest.get("dealAmountEok") or 0), 2),
        "latestDealExclusiveArea": latest.get("exclusiveArea"),
        "latestDealFloor": latest.get("floor", ""),
        "previousDealPriceEok": round(float(previous.get("dealAmountEok") or 0), 2),
        "previousDealDate": previous.get("dealDate", ""),
        "transactionCount": len(prices),
        "latestDealDate": latest.get("dealDate", ""),
        "sourceNote": f"국토부 실거래가 최근 {lookback_months}개월 · 최소 {minimum:g}㎡ 이상 중 확인된 최소 평형",
        "transactionAddressCorrection": latest.get("transactionAddressCorrection"),
        "sharedTransactionCount": sum(bool(t.get("transactionScope")) for t in transactions),
        "currentEstimateMinPriceEok": (estimate or {}).get("minPriceEok"),
        "currentEstimateMidPriceEok": (estimate or {}).get("midPriceEok"),
        "currentEstimateMaxPriceEok": (estimate or {}).get("maxPriceEok"),
        "currentEstimateSampleCount": (estimate or {}).get("sampleCount", 0),
        "currentEstimateTrimmedCount": (estimate or {}).get("trimmedCount", 0),
        "currentEstimateMethod": (estimate or {}).get("method", ""),
        "valuationEstimateMinPriceEok": (latest_excluded_estimate or {}).get("minPriceEok"),
        "valuationEstimateMidPriceEok": (latest_excluded_estimate or {}).get("midPriceEok"),
        "valuationEstimateMaxPriceEok": (latest_excluded_estimate or {}).get("maxPriceEok"),
        "valuationEstimateSampleCount": (latest_excluded_estimate or {}).get("sampleCount", 0),
        "valuationEstimateMethod": (
            "가장 최근 거래를 제외한 " + (latest_excluded_estimate or {}).get("method", "")
            if latest_excluded_estimate else ""
        ),
        "valuationTrades": _valuation_trades(transactions[1:]) if latest_excluded_estimate else [],
        **_previous_trade_comparison(transactions),
        **_quarter_trade_stats(transactions),
        **_half_year_trade_stats(transactions),
    }


def price_band_for_apartment_min_area(
    name,
    region="",
    min_area=0,
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return the smallest actually traded unit type at or above min_area."""
    minimum = float(min_area or 0)
    cache_label = f"최소 전용 {minimum:g}㎡"
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    cache_key = _price_band_cache_key(
        name, region, cache_label, lookback_months, entity=entity,
    )
    with _PRICE_BAND_CACHE_LOCK:
        cache_hit, cached_band = _read_cached_price_band(cache_key)
    if cache_hit:
        return cached_band

    band = _with_transaction_scope(_minimum_area_price_band_payload(
        name,
        region,
        minimum,
        lookback_months,
        transactions_for_apartment(
            name,
            region=region,
            area_label="",
            lookback_months=lookback_months,
            entity=entity,
        ),
    ), entity)
    with _PRICE_BAND_CACHE_LOCK:
        _write_cached_price_band(cache_key, band)
    return band


def cached_price_band_for_apartment_min_area(
    name,
    region="",
    min_area=0,
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return a minimum-area price band using only local caches."""
    minimum = float(min_area or 0)
    cache_label = f"최소 전용 {minimum:g}㎡"
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    cache_key = _price_band_cache_key(
        name, region, cache_label, lookback_months, entity=entity,
    )
    with _PRICE_BAND_CACHE_LOCK:
        cache_hit, cached_band = _read_cached_price_band(cache_key)
    if cache_hit:
        return cached_band
    return _with_transaction_scope(_minimum_area_price_band_payload(
        name,
        region,
        minimum,
        lookback_months,
        transactions_for_apartment_cached(
            name,
            region=region,
            area_label="",
            lookback_months=lookback_months,
            entity=entity,
        ),
    ), entity)


def stored_price_band_for_apartment_min_area(
    name,
    region="",
    min_area=0,
    lookback_months=RECENT_LOOKBACK_MONTHS,
    entity=None,
):
    """Return only a persisted minimum-area price band."""
    minimum = float(min_area or 0)
    cache_label = f"최소 전용 {minimum:g}㎡"
    lookback_months = int(lookback_months or RECENT_LOOKBACK_MONTHS)
    cache_key = _price_band_cache_key(
        name, region, cache_label, lookback_months, entity=entity,
    )
    with _PRICE_BAND_CACHE_LOCK:
        cache_hit, cached_band = _read_cached_price_band(cache_key)
    return cached_band if cache_hit else None
