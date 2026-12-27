#!/usr/bin/env python3
"""집픽 화면과 로컬 API를 제공한다."""
import copy
import datetime
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import mimetypes
import os
import re
import threading
import time
import uuid
import zlib
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import config
import request_audit
import shared_data
import price_data_collection
import apartment_development
import apartment_reconstruction
import redevelopment_planning
import reconstruction_funding
import apartment_identity
import reconstruction_refresh
import reconstruction_screening_jev
import apartment_leaders
import collect_reconstruction_ordinance
import collect_reconstruction_planning
import collect_seoul_reconstruction_plans
import collect_renewal_notices
import collect_resident_proposals
import resident_proposals
import renewal_notices
import collect_building_register
import redevelopment_occupancy
import budget_candidates
import budget_report_cache
import education_environment
import location_scores
import competition_peers
import kakao_station_distances
import listing_review
import market_indicators
import market_flow
import molit_transactions
import momentum_signals
import report_price_comparison
import naver_complex
import news_catalysts
import paid_access
import policy_evaluator
import purchase_capacity
import price_valuation
import liquidity_history
import real_estate_search
import relative_area_prices
import report_store
import rone_estimates
import supply_forecast
import future_transformation
import planned_rail
import living_area_map
import report_map_images

ROOT = config.ROOT
APP_HTML = ROOT / "앱화면" / "real-estate-search.html"
ASSETS_DIR = ROOT / "앱화면" / "assets"
HOST = os.environ.get("REAL_ESTATE_HOST", "127.0.0.1")
PORT = int(os.environ.get("REAL_ESTATE_PORT", "8766"))
JOBS = {}
JOBS_LOCK = threading.Lock()
MAX_JOBS = 20
BUDGET_CACHE_DIR = config.CACHE_DIR / "budget_candidates"
BUDGET_CACHE_LOCK = threading.Lock()
_BUDGET_KEY_LOCKS = tuple(threading.Lock() for _ in range(64))
BUDGET_CACHE_SCHEMA_VERSION = 33
BUDGET_SOURCE_REVISIONS = None
BUDGET_KEY_SOURCE_REVISIONS = {}
BUDGET_KEY_SOURCE_REVISIONS_LOCK = threading.Lock()
_SOURCE_REVISION_LOCK = threading.RLock()
_LAST_SOURCE_REVISION = None
BUDGET_JOBS = {}
BUDGET_JOBS_LOCK = threading.Lock()
BUDGET_JOBS_CHANGED = threading.Condition(BUDGET_JOBS_LOCK)
BUDGET_MAX_JOBS = 20
BUDGET_OPTIONAL_LINK_KEYS = set()
BUDGET_OPTIONAL_LINK_KEYS_LOCK = threading.Lock()
BUDGET_JOB_TIMEOUT_SECONDS = float(os.environ.get("BUDGET_JOB_TIMEOUT_SECONDS", "150"))
BUDGET_JOB_HARD_TIMEOUT_SECONDS = float(os.environ.get("BUDGET_JOB_HARD_TIMEOUT_SECONDS", "600"))
BUDGET_PREWARM_STATE = {"running": False, "done": False, "pairCount": 0, "finishedAt": None}
REDEVELOPMENT_ZONES_PATH = ROOT / "data" / "redevelopment_zones.geojson"
REDEVELOPMENT_ZONES_CACHE = {"mtime": None, "zones": []}
REDEVELOPMENT_ZONES_LOCK = threading.Lock()
RATE_LIMIT_LOCK = threading.Lock()
RATE_LIMIT_BUCKETS = OrderedDict()
RATE_LIMIT_MAX_CLIENTS = 5000
PUBLIC_REQUEST_AUDIT = os.environ.get("ZIPPICK_PUBLIC_DEPLOYMENT") == "1"
REQUEST_AUDIT = request_audit.RequestAudit()
RATE_LIMIT_HEAVY_PATHS = {
    "/api/budget-candidates",
    "/api/market-flow",
    "/api/apartment-areas",
    "/api/apartment-report",
    "/api/apartment-location-score",
    "/api/apartment-reconstruction",
}
# 한 후보 카드가 본 단지·동 대장·구 대장 실거래를 함께 부르므로
# 정상 사용만으로도 호출이 많다. 서버 쪽 6시간 캐시로 가벼워 넓은 한도를 쓴다.
RATE_LIMIT_ESTIMATE_PATHS = {
    "/api/rone-estimate",
}
RATE_LIMIT_MEDIUM_PATHS = {
    "/api/apartment-price-source",
    "/api/apartment-station-route",
    "/api/search",
    "/api/search/start",
    "/api/apartment-catalysts",
    "/api/apartment-affordability",
    "/api/asking-price-financing",
    "/api/listing-review",
}


def _geometry_bbox(geometry):
    points = []

    def collect(value):
        if not isinstance(value, list):
            return
        if len(value) >= 2 and all(isinstance(item, (int, float)) for item in value[:2]):
            points.append((float(value[0]), float(value[1])))
            return
        for child in value:
            collect(child)

    collect((geometry or {}).get("coordinates"))
    if not points:
        return None
    lngs = [point[0] for point in points]
    lats = [point[1] for point in points]
    return (min(lngs), min(lats), max(lngs), max(lats))


def _bbox_intersects(left, right):
    if not left or not right:
        return True
    west, south, east, north = left
    other_west, other_south, other_east, other_north = right
    return not (
        east < other_west
        or other_east < west
        or north < other_south
        or other_north < south
    )


def _request_bbox(params):
    raw = (params.get("bbox", [""])[0] or "").strip()
    if raw:
        parts = [part.strip() for part in raw.split(",")]
        if len(parts) == 4:
            try:
                west, south, east, north = [float(part) for part in parts]
                return (west, south, east, north)
            except ValueError:
                return None
    keys = ("west", "south", "east", "north")
    if all(params.get(key, [""])[0] for key in keys):
        try:
            return tuple(float(params[key][0]) for key in keys)
        except ValueError:
            return None
    return None


def _request_limit(params, default, maximum):
    try:
        raw = int((params.get("limit", [""])[0] or default))
    except (TypeError, ValueError):
        raw = default
    return max(1, min(maximum, raw))


def _redevelopment_zones():
    try:
        mtime = REDEVELOPMENT_ZONES_PATH.stat().st_mtime
    except OSError:
        return []
    with REDEVELOPMENT_ZONES_LOCK:
        if REDEVELOPMENT_ZONES_CACHE["mtime"] == mtime:
            return REDEVELOPMENT_ZONES_CACHE["zones"]
        zones = []
        try:
            with REDEVELOPMENT_ZONES_PATH.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (json.JSONDecodeError, OSError):
            REDEVELOPMENT_ZONES_CACHE.update({"mtime": mtime, "zones": []})
            return []
        features = payload.get("features") if isinstance(payload, dict) else []
        for feature in features or []:
            if not isinstance(feature, dict):
                continue
            geometry = feature.get("geometry") or {}
            properties = feature.get("properties") or {}
            # User-confirmed noncommercial mode: original reference geometry is
            # available on both the main map and report, with attribution retained.
            if geometry.get("type") not in {"Polygon", "MultiPolygon"}:
                continue
            zones.append({
                "id": str(feature.get("id") or properties.get("id") or properties.get("zoneId") or properties.get("구역ID") or ""),
                "name": str(properties.get("name") or properties.get("구역명") or properties.get("zoneName") or "정비구역"),
                "districtCode": str(properties.get("districtCode") or ""),
                "projectType": str(properties.get("projectType") or properties.get("사업종류") or properties.get("type") or "정비사업"),
                "stage": str(properties.get("stage") or properties.get("진행단계") or properties.get("status") or "단계 확인 필요"),
                "areaSqm": properties.get("areaSqm") or properties.get("면적") or properties.get("area"),
                "source": str(properties.get("source") or properties.get("출처") or "서울시 공간정보"),
                "sourceNote": str(properties.get("sourceNote") or properties.get("비고") or ""),
                "sourceDataset": properties.get("sourceDataset"),
                "useContext": "noncommercial",
                "commercialAllowed": False if properties.get("sourceDataset") == "OA-22712" else None,
                "geometry": geometry,
                "_bbox": _geometry_bbox(geometry),
            })
        REDEVELOPMENT_ZONES_CACHE.update({"mtime": mtime, "zones": zones})
    return zones


def _redevelopment_zone_completed(stage):
    return redevelopment_occupancy.completed_stage(stage)


def _redevelopment_zone_public_rental_like(zone):
    text = " ".join(str(zone.get(key) or "") for key in ("name", "projectType", "stage", "sourceNote"))
    return bool(re.search(
        r"청년안심|역세권청년|장기전세|행복주택|희망하우징|공공임대|국민임대|영구임대|임대주택|미리내집",
        text,
    ))


def _redevelopment_zone_active(zone):
    text = " ".join(str(zone.get(key) or "") for key in ("name", "projectType", "stage", "sourceNote"))
    if redevelopment_occupancy.occupancy_evidence(zone):
        return False
    if _redevelopment_zone_completed(zone.get("stage")):
        return False
    if _redevelopment_zone_public_rental_like(zone):
        return False
    if re.search(r"존치관리|재정비촉진지구|지구단위계획|기타", text):
        return False
    if re.search(r"단계 확인 필요", str(zone.get("stage") or "")):
        return False
    return True


def _redevelopment_zone_sort_key(zone):
    text = " ".join(str(zone.get(key) or "") for key in ("name", "projectType", "stage"))
    if re.search(r"재개발|재건축|주택정비형", text):
        type_rank = 0
    elif re.search(r"재정비촉진구역|신속통합기획|모아타운|가로주택|소규모", text):
        type_rank = 1
    else:
        type_rank = 2
    stage = str(zone.get("stage") or "")
    if re.search(r"착공|이주|철거|관리처분", stage):
        stage_rank = 0
    elif re.search(r"사업시행|건축심의", stage):
        stage_rank = 1
    elif re.search(r"조합설립|위원회|추진위", stage):
        stage_rank = 2
    elif re.search(r"구역지정|촉진계획|지구계획", stage):
        stage_rank = 3
    else:
        stage_rank = 4
    return (type_rank, stage_rank, float(zone.get("areaSqm") or 0))


def _redevelopment_zones_payload(params=None):
    bbox = _request_bbox(params or {})
    limit = _request_limit(params or {}, 3000 if bbox else 400, 3000)
    # The report and viewport map use the same validated geometry and project joins.
    import datetime as dt
    import living_area_metro as metro
    bounds = bbox or (124, 33, 132, 39)
    center = {"longitude": (bounds[0] + bounds[2]) / 2,
              "latitude": (bounds[1] + bounds[3]) / 2}
    shared = metro.spatial(center, metro.catalog().get("projects", []), dt.date.today(),
                           bbox=bounds, include_routes=False)["zones"]
    zones = [{**zone, "projectTypeCode": zone.get("projectType"),
              "projectType": zone.get("projectTypeLabel") or zone.get("projectType") or "정비사업",
              "stageCode": zone.get("stage"), "stage": zone.get("stageLabel"),
              "areaSqm": zone.get("siteAreaM2"), "source": zone.get("sourceUrl")}
             for zone in shared]
    zones.sort(key=_redevelopment_zone_sort_key)
    total_count = len(zones)
    limited = len(zones) > limit
    zones = zones[:limit]
    return {
        "zones": zones,
        "zoneCoverage": metro.map_zone_policy.coverage(),
        "totalCount": total_count,
        "source": "living_area_metro" if zones else "none",
        "mapStatus": "available" if zones else "no_matching_boundaries",
        "useContext": "noncommercial",
        "count": len(zones),
        "limited": limited,
    }

OPERATIONS_LOCK = threading.Lock()
OPERATIONS = {
    "rateLimited": 0,
    "budgetCandidateRequests": 0,
    "budgetCandidateErrors": 0,
    "budgetCandidateTimeouts": 0,
    "externalDataFallbacks": 0,
}
MAP_GEOCODE_CACHE = OrderedDict()
MAP_GEOCODE_CACHE_MAX = 2000
MAP_GEOCODE_LOCK = threading.Lock()
MARKET_SNAPSHOT_LOCK = threading.Lock()
MARKET_SIGNAL_SNAPSHOTS = {}
MARKET_SIGNAL_SNAPSHOT_KEYS = {}
MARKET_ROW_SNAPSHOTS = {}
MARKET_ROW_SNAPSHOT_KEYS = {}
MARKET_SNAPSHOT_SOURCE_DIR = None
MARKET_SNAPSHOTS_LOADED = False
REGIONAL_INDEX_CACHE = {}
REGIONAL_INDEX_CACHE_LOCK = threading.Lock()
APARTMENT_LEADER_CONTEXT_CACHE = OrderedDict()
APARTMENT_LEADER_CONTEXT_CACHE_MAX = 512
APARTMENT_LEADER_CONTEXT_CACHE_LOCK = threading.Lock()
APARTMENT_LEADER_CONTEXT_LOCKS = tuple(threading.Lock() for _ in range(32))
_STATIC_FILE_CACHE = OrderedDict()
_STATIC_FILE_CACHE_MAX = 64
_STATIC_FILE_CACHE_LOCK = threading.Lock()
MARKET_SNAPSHOT_MAX_AGE_SECONDS = int(os.environ.get(
    "MARKET_SNAPSHOT_MAX_AGE_SECONDS",
    # 검색 즉시 표시용 스냅샷은 최대 48시간까지 먼저 보여주고, 같은 요청에서
    # 백그라운드 최신화를 시작한다. 실거래 신고 단위보다 짧은 범위다.
    str(60 * 60 * 48),
))
MARKET_SNAPSHOT_FIELDS = (
    "areaLabel",
    "recentMinPriceEok",
    "recentMedianPriceEok",
    "recentAveragePriceEok",
    "recentMaxPriceEok",
    "currentEstimateMinPriceEok",
    "currentEstimateMidPriceEok",
    "currentEstimateMaxPriceEok",
    "currentEstimateSampleCount",
    "currentEstimateTrimmedCount",
    "currentEstimateMethod",
    "valuationEstimateMinPriceEok",
    "valuationEstimateMidPriceEok",
    "valuationEstimateMaxPriceEok",
    "valuationEstimateSampleCount",
    "valuationEstimateMethod",
    "valuationTrades",
    "latestDealPriceEok",
    "latestDealExclusiveArea",
    "latestDealFloor",
    "latestDealDate",
    "latestJeonseDepositEok",
    "latestJeonseDate",
    "latestJeonseExclusiveArea",
    "latestJeonseFloor",
    "medianJeonseDepositEok",
    "minJeonseDepositEok",
    "maxJeonseDepositEok",
    "jeonseTransactionCount",
    "jeonseRatioPct",
    "jeonseSalePriceBasisEok",
    "jeonseDataStatus",
    "jeonseSourceNote",
    "lastObservedDealPriceEok",
    "lastObservedDealExclusiveArea",
    "lastObservedDealFloor",
    "lastObservedDealDate",
    "lastObservedDealNote",
    "previousDealPriceEok",
    "previousDealDate",
    "comparisonDealPriceEok",
    "comparisonDealDate",
    "comparisonDealSkippedOutlierCount",
    "transactionCount",
    "tradeLookbackMonths",
    "statsThrough",
    "recent3AveragePriceEok",
    "recent3TradeCount",
    "recent3AdjustedAveragePriceEok",
    "recent3AdjustedTradeCount",
    "recent3ExcludedTradeCount",
    "previous3AveragePriceEok",
    "previous3TradeCount",
    "recent6AveragePriceEok",
    "recent6TradeCount",
    "previous6AveragePriceEok",
    "previous6TradeCount",
    "sourceNote",
    "priceSource",
    "priceIdentityVerified",
    "valuation",
    "marketIndicators",
)


def _record_operation(name, amount=1):
    with OPERATIONS_LOCK:
        OPERATIONS[name] = int(OPERATIONS.get(name) or 0) + amount


def _operation_snapshot():
    with OPERATIONS_LOCK:
        return dict(OPERATIONS)


def _valid_ip(raw):
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


_TRUSTED_PROXY_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_trusted_proxy_ip(raw):
    try:
        addr = ipaddress.ip_address(str(raw or "").strip())
    except ValueError:
        return False
    return any(addr in network for network in _TRUSTED_PROXY_NETWORKS)


def _client_ip(handler):
    peer = str(handler.client_address[0] if handler.client_address else "unknown").strip()
    if _is_trusted_proxy_ip(peer):
        forwarded_parts = [part.strip() for part in handler.headers.get("X-Forwarded-For", "").split(",") if part.strip()]
        for part in reversed(forwarded_parts):
            parsed = _valid_ip(part)
            if parsed and not _is_trusted_proxy_ip(parsed):
                return parsed[:80]
        for part in forwarded_parts:
            parsed = _valid_ip(part)
            if parsed:
                return parsed[:80]
    return (_valid_ip(peer) or peer or "unknown")[:80]


def _rate_limit_kind(path):
    if path in RATE_LIMIT_HEAVY_PATHS:
        return "heavy", config.PUBLIC_HEAVY_RATE_LIMIT
    if path in RATE_LIMIT_ESTIMATE_PATHS:
        return "estimate", config.PUBLIC_ESTIMATE_RATE_LIMIT
    if path in RATE_LIMIT_MEDIUM_PATHS:
        return "medium", config.PUBLIC_MEDIUM_RATE_LIMIT
    return None, None


def _rate_limit_check(client_ip, path, now=None):
    kind, limit = _rate_limit_kind(path)
    if not kind:
        return True, None
    now = time.time() if now is None else float(now)
    window = config.PUBLIC_RATE_LIMIT_WINDOW_SECONDS
    bucket_key = (client_ip, kind, path)
    with RATE_LIMIT_LOCK:
        if len(RATE_LIMIT_BUCKETS) >= RATE_LIMIT_MAX_CLIENTS:
            cutoff = now - window
            for key, values in list(RATE_LIMIT_BUCKETS.items()):
                if not values or values[-1] < cutoff:
                    RATE_LIMIT_BUCKETS.pop(key, None)
        while bucket_key not in RATE_LIMIT_BUCKETS and len(RATE_LIMIT_BUCKETS) >= RATE_LIMIT_MAX_CLIENTS:
            RATE_LIMIT_BUCKETS.popitem(last=False)
        values = [
            timestamp
            for timestamp in RATE_LIMIT_BUCKETS.get(bucket_key, [])
            if now - timestamp < window
        ]
        if len(values) >= limit:
            retry_after = max(1, int(window - (now - values[0])))
            RATE_LIMIT_BUCKETS[bucket_key] = values
            RATE_LIMIT_BUCKETS.move_to_end(bucket_key)
            _record_operation("rateLimited")
            return False, retry_after
        values.append(now)
        RATE_LIMIT_BUCKETS[bucket_key] = values
        RATE_LIMIT_BUCKETS.move_to_end(bucket_key)
        return True, None


def _public_error(message="결과를 불러오지 못했어요. 잠시 후 다시 시도해 주세요."):
    return {"error": message}


def _admin_token_configured():
    return bool(config.ADMIN_API_TOKEN)


def _admin_token_authorized(supplied_token):
    token = config.ADMIN_API_TOKEN
    return bool(token and hmac.compare_digest(token, str(supplied_token or "").strip()))


def _budget_cache_key(arguments):
    global BUDGET_SOURCE_REVISIONS
    tracked_files = [
        budget_candidates.__file__,
        budget_report_cache.__file__,
        __file__,
        education_environment.__file__,
        education_environment.DATA_PATH,
        education_environment.OVERLAY_PATH,
        config.ROOT / "pipeline" / "apartment_identity.py",
        config.ROOT / "pipeline" / "real_estate_search.py",
        config.ROOT / "pipeline" / "kakao_station_distances.py",
        config.ROOT / "pipeline" / "leader_trade_links.py",
        config.ROOT / "pipeline" / "supply_forecast.py",
        location_scores.__file__,
        competition_peers.__file__,
        config.ROOT / "pipeline" / "complex_competitiveness.py",
        report_price_comparison.__file__,
        config.ROOT / "pipeline" / "region_adjacency.py",
        config.ROOT / "pipeline" / "molit_transactions.py",
        config.ROOT / "pipeline" / "momentum_signals.py",
        config.ROOT / "pipeline" / "price_valuation.py",
        config.ROOT / "pipeline" / "market_indicators.py",
        config.ROOT / "pipeline" / "regional_price_index.py",
        future_transformation.__file__,
        config.ROOT / "pipeline" / "living_area.py",
        config.ROOT / "pipeline" / "living_area_scoring_policy.py",
        config.ROOT / "pipeline" / "living_area_sources.py",
        config.ROOT / "pipeline" / "living_area_context.py",
        config.ROOT / "pipeline" / "capital_transport.py",
        config.ROOT / "data" / "capital_transport_plan_inventory.json",
        config.ROOT / "data" / "capital_transport_transfer_2026.json",
        config.ROOT / "data" / "capital_transport_brt_2026.json",
        config.ROOT / "data" / "capital_transport_road_projects.json",
        config.ROOT / "pipeline" / "living_area_plan_rating.py",
        config.ROOT / "pipeline" / "living_area_rail_policy.py",
        config.ROOT / "data" / "rail_impact_policy.json",
        config.ROOT / "pipeline" / "living_area_map.py",
        config.ROOT / "pipeline" / "living_area_reference_points.py",
        config.ROOT / "data" / "living_area_reference_points.json",
        config.ROOT / "data" / "living_area_map_references.json",
        config.ROOT / "data" / "living_area_apartment_points.json",
        config.ROOT / "data" / "living_area_official_context.json",
        config.ROOT / "data" / "living_area_sources.json",
        config.ROOT / "data" / "redevelopment_project_scales.json",
        config.ROOT / "data" / "future_transformation_scoring.json",
        planned_rail.__file__,
        planned_rail.DATA_PATH,
        config.ROOT / "pipeline" / "naver_complex.py",
        config.ROOT / "pipeline" / "apartment_search_names.py",
        config.ROOT / "data" / "apartment_management_names_202610.csv",
        config.ROOT / "pipeline" / "verdicts.py",
        policy_evaluator.__file__,
        policy_evaluator.POLICY_SNAPSHOT_PATH,
        config.ROOT / "data" / "naver_complex_overrides.json",
        config.ROOT / "data" / "apartment_price_bands.csv",
        config.ROOT / "data" / "apartment_transaction_addresses.json",
        config.ROOT / "data" / "apartment_sections.json",
        config.ROOT / "data" / "naver_complex_reviews.json",
        config.ROOT / "pipeline" / "apartment_sections.py",
        config.ROOT / "pipeline" / "apartment_transaction_addresses.py",
        config.ROOT / "data" / "seoul_small_apartment_price_bands.csv",
    ]
    if BUDGET_SOURCE_REVISIONS is None:
        revisions = []
        for path_value in tracked_files:
            path = os.fspath(path_value)
            try:
                revisions.append(hashlib.sha256(Path(path).read_bytes()).hexdigest())
            except OSError:
                revisions.append("")
        BUDGET_SOURCE_REVISIONS = revisions
    source_revision = shared_data.data_revision()
    # The version endpoint uses {} for the staged list. Deferred reports are
    # fetched independently and carry their own reconstruction/living-area versions.
    list_only = not arguments or arguments.get("defer_report_data")
    material = {
        "schema": BUDGET_CACHE_SCHEMA_VERSION,
        "date": datetime.date.today().isoformat(),
        "arguments": arguments,
        # 파일 수정시간은 새 릴리스마다 달라져 내용이 같은 캐시까지 매번
        # 무효화한다. 내용 해시는 실제 로직·데이터가 바뀔 때만 키를 바꾼다.
        "revisions": BUDGET_SOURCE_REVISIONS,
        "stationRevision": kakao_station_distances.cache_revision(),
        "catalogueRevision": molit_transactions.catalogue_revision(),
        # Bundled school files are already content-hashed above. Only the
        # separate live records should depend on the current file timestamp.
        "educationRevision": education_environment._path_revision(education_environment.RECORDS_PATH),
        "sharedDataRevision": source_revision,
        "futureRevision": None if list_only else future_transformation.data_revision(),
        "reconstructionRevision": None if list_only else apartment_reconstruction.revision(),
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    key = hashlib.sha256(encoded).hexdigest()
    with BUDGET_KEY_SOURCE_REVISIONS_LOCK:
        if len(BUDGET_KEY_SOURCE_REVISIONS) > 5000:
            BUDGET_KEY_SOURCE_REVISIONS.clear()
        BUDGET_KEY_SOURCE_REVISIONS[key] = source_revision
    return key


def _read_budget_cache(cache_key):
    path = BUDGET_CACHE_DIR / f"{cache_key}.json"
    if not path.exists():
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if cached.get("sharedDataRevision", "initial") != shared_data.data_revision():
        return None
    saved_at = float(cached.get("savedAt") or 0)
    if shared_data.read_only() and cached.get("sharedDataRevision") != shared_data.revision():
        return None
    if time.time() - saved_at > config.BUDGET_RESULT_CACHE_TTL_SECONDS:
        try:
            path.unlink()
        except OSError:
            pass
        return None
    payload = cached.get("payload")
    if not isinstance(payload, dict):
        return None
    return payload, saved_at


def _write_budget_cache(cache_key, payload):
    with BUDGET_KEY_SOURCE_REVISIONS_LOCK:
        source_revision = BUDGET_KEY_SOURCE_REVISIONS.get(cache_key)
    # A discarded or pre-refresh key must never be labelled with a new version.
    if source_revision is None or source_revision != shared_data.data_revision():
        return 0
    if payload.get("error") or int(payload.get("status") or 200) >= 400:
        return 0
    display_rows = _budget_payload_rows(payload)
    if payload.get("livePriceError") and not display_rows:
        return 0
    saved_at = time.time()
    BUDGET_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = BUDGET_CACHE_DIR / f"{cache_key}.json"
    tmp = path.with_suffix(f".{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps({
        "savedAt": saved_at,
        "sharedDataRevision": source_revision,
        "payload": payload,
    }, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    _index_market_snapshot_payload(payload, saved_at)
    return saved_at


def _budget_payload_rows(payload):
    rows = []
    seen = set()
    for key in ("allCandidates", "policyDefaultCandidates", "candidates", "policyExcludedCandidates"):
        for row in payload.get(key) or []:
            marker = id(row)
            if marker in seen:
                continue
            seen.add(marker)
            rows.append(row)
    return rows


def _market_snapshot_key(row):
    return (
        real_estate_search.compact(row.get("name", "")),
        real_estate_search.compact(row.get("region", "")),
        real_estate_search.compact(row.get("legalDong", "")),
        apartment_identity.entity_parcel(row),
        tuple(str(row.get(field) or "") for field in apartment_identity.ID_FIELDS),
    )


def _market_snapshot_area_key(row):
    value = str(row.get("areaLabel") or row.get("displayAreaLabel") or "")
    numbers = re.findall(r"\d+(?:\.\d+)?", value)
    return "|".join(numbers) if numbers else real_estate_search.compact(value)


def _market_snapshot_area_range(area_key):
    values = [
        float(value)
        for value in str(area_key or "").split("|")
        if value
    ]
    if not values:
        return None
    return min(values), max(values)


def _market_snapshot_area_compatible(left_key, right_key):
    left = _market_snapshot_area_range(left_key)
    right = _market_snapshot_area_range(right_key)
    if not left or not right:
        return left_key == right_key
    # A selected range and a single size may overlap without sharing the same trades.
    return left == right


def _compatible_snapshot(snapshot_index, snapshot_keys, key, area_key):
    exact = snapshot_index.get((*key, area_key))
    if exact:
        return exact
    compatible = [
        snapshot_index[row_key]
        for row_key in snapshot_keys.get(key, ())
        if _market_snapshot_area_compatible(area_key, row_key[-1])
    ]
    return max(compatible, key=lambda item: item[0]) if compatible else None


def _index_market_snapshot_payload_locked(payload, saved_at):
    for row in _budget_payload_rows(payload):
        key = _market_snapshot_key(row)
        if not all(key):
            continue
        signals = row.get("signals")
        if (
            isinstance(signals, dict)
            and signals.get("scoreFormulaVersion") == momentum_signals.SCORE_FORMULA_VERSION
        ):
            signal_key = (*key, _market_snapshot_area_key(row))
            MARKET_SIGNAL_SNAPSHOT_KEYS.setdefault(key, set()).add(signal_key)
            previous = MARKET_SIGNAL_SNAPSHOTS.get(signal_key)
            if not previous or saved_at >= previous[0]:
                MARKET_SIGNAL_SNAPSHOTS[signal_key] = (
                    saved_at,
                    copy.deepcopy(signals),
                )
        if (
            int(row.get("resultSchemaVersion") or 0)
            < budget_candidates.CANDIDATE_RESULT_SCHEMA_VERSION
            or row.get("priceIdentityVerified") is not True
        ):
            continue
        area_key = _market_snapshot_area_key(row)
        market = {
            field: row.get(field)
            for field in MARKET_SNAPSHOT_FIELDS
            if row.get(field) is not None
        }
        market_status = str(row.get("marketDataStatus") or "")
        if market_status in {"ready", "no_recent_trade", "no_selected_area_trade"}:
            market["marketDataStatus"] = market_status
        has_price = any(
            _positive_number(row.get(field))
            for field in (
                "latestDealPriceEok",
                "lastObservedDealPriceEok",
                "recentMedianPriceEok",
                "midPriceEok",
            )
        )
        # areaLabel만 있는 미완성 행은 완성 스냅샷으로 저장하지 않는다.
        # 그렇지 않으면 조건 변경 검색에서 빈 가격을 "ready"로 오인한다.
        if not has_price and market_status not in {
            "no_recent_trade",
            "no_selected_area_trade",
        }:
            continue
        row_key = (*key, area_key)
        MARKET_ROW_SNAPSHOT_KEYS.setdefault(key, set()).add(row_key)
        previous = MARKET_ROW_SNAPSHOTS.get(row_key)
        if not previous or saved_at >= previous[0]:
            MARKET_ROW_SNAPSHOTS[row_key] = (
                saved_at,
                copy.deepcopy(market),
            )


def _index_market_snapshot_payload(payload, saved_at):
    with MARKET_SNAPSHOT_LOCK:
        _index_market_snapshot_payload_locked(payload, saved_at)


def _load_market_snapshots():
    """완료 검색 캐시를 단지별 인메모리 스냅샷으로 합친다."""
    global MARKET_SNAPSHOT_SOURCE_DIR, MARKET_SNAPSHOTS_LOADED
    try:
        source_dir = str(BUDGET_CACHE_DIR.resolve()) + ':' + shared_data.data_revision()
    except OSError:
        source_dir = os.fspath(BUDGET_CACHE_DIR)
    with MARKET_SNAPSHOT_LOCK:
        if MARKET_SNAPSHOTS_LOADED and MARKET_SNAPSHOT_SOURCE_DIR == source_dir:
            return
        MARKET_SIGNAL_SNAPSHOTS.clear()
        MARKET_SIGNAL_SNAPSHOT_KEYS.clear()
        MARKET_ROW_SNAPSHOTS.clear()
        MARKET_ROW_SNAPSHOT_KEYS.clear()
        MARKET_SNAPSHOT_SOURCE_DIR = source_dir
        MARKET_SNAPSHOTS_LOADED = True
        now = time.time()
        for path in BUDGET_CACHE_DIR.glob("*.json"):
            try:
                # Do not decode gigabytes of expired results at server startup.
                if now - path.stat().st_mtime > MARKET_SNAPSHOT_MAX_AGE_SECONDS:
                    continue
                cached = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if cached.get('sharedDataRevision', 'initial') != shared_data.data_revision():
                continue
            saved_at = float(cached.get("savedAt") or 0)
            if shared_data.read_only() and cached.get("sharedDataRevision") != shared_data.revision():
                continue
            if not saved_at or now - saved_at > MARKET_SNAPSHOT_MAX_AGE_SECONDS:
                continue
            payload = cached.get("payload")
            if not isinstance(payload, dict):
                continue
            _index_market_snapshot_payload_locked(payload, saved_at)


def _positive_number(value):
    try:
        return float(value or 0) > 0
    except (TypeError, ValueError):
        return False


def _market_price_ready(row):
    return row.get("priceIdentityVerified") is True and any(
        _positive_number(row.get(field))
        for field in (
            "latestDealPriceEok",
            "lastObservedDealPriceEok",
            "recentMedianPriceEok",
            "midPriceEok",
        )
    )


def _cached_market_band(row):
    if _market_price_ready(row):
        return row, None, None, None, None, None
    try:
        entity = budget_candidates._price_lookup_entity(row)
    except Exception:
        entity = None
    if entity is None:
        return row, None, None, None, None, None
    area_range = _market_snapshot_area_range(_market_snapshot_area_key(row))
    minimum = float(row.get("areaMin") or (area_range or (0, 0))[0] or 0)
    try:
        bundle = molit_transactions.cached_market_bundle_for_apartment(
            row.get("name", ""),
            region=row.get("region", ""),
            area_label=row.get("areaLabel") or row.get("displayAreaLabel") or "",
            min_area=minimum,
            lookback_months=config.MOLIT_STALE_TRANSACTION_LOOKBACK_MONTHS,
            entity=entity,
        )
    except Exception:
        bundle = {}
    return (
        row,
        bundle.get("band"),
        bundle.get("comparison"),
        bundle.get("coverage"),
        bundle.get("transactions"),
        bundle.get("lastObserved"),
    )


def _attach_cached_market_bands(rows):
    """Fill selected-area prices from local month caches without live requests."""
    missing = [row for row in rows if not _market_price_ready(row)]
    if not missing:
        return
    workers = min(24, len(missing))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        resolved = list(pool.map(_cached_market_band, missing))
    for row, live, comparison, coverage, transactions, last_observed in resolved:
        row["_cachedMarketTransactions"] = transactions
        if live:
            budget_candidates._apply_live_band(row, live, comparison)
            row["marketDataStatus"] = "ready"
            row["marketLocalCacheHit"] = True
        elif (coverage or {}).get("complete"):
            budget_candidates._invalidate_unverified_price(row)
            if last_observed:
                row.update(last_observed)
                row["priceSource"] = "molit_reference"
            row["marketDataStatus"] = (
                "no_recent_trade"
                if last_observed
                else "no_selected_area_trade"
            )
            row["marketCacheCoverage"] = coverage
            row["priceIdentityVerified"] = True
        else:
            budget_candidates._invalidate_unverified_price(row)
            row["marketDataStatus"] = "pending"
            if coverage:
                row["marketCacheCoverage"] = coverage


def _attach_market_snapshots(payload):
    """1차 조건 검색에 저장된 실거래·점수를 외부 조회 없이 부착한다."""
    _load_market_snapshots()
    rows = _budget_payload_rows(payload)
    hit_count = 0
    newest_saved_at = 0
    with MARKET_SNAPSHOT_LOCK:
        for row in rows:
            key = _market_snapshot_key(row)
            if not all(key):
                continue
            area_key = _market_snapshot_area_key(row)
            signal_snapshot = _compatible_snapshot(
                MARKET_SIGNAL_SNAPSHOTS,
                MARKET_SIGNAL_SNAPSHOT_KEYS,
                key,
                area_key,
            )
            market_snapshot = _compatible_snapshot(
                MARKET_ROW_SNAPSHOTS,
                MARKET_ROW_SNAPSHOT_KEYS,
                key,
                area_key,
            )
            hit = False
            if signal_snapshot:
                saved_at, signals = signal_snapshot
                row["signals"] = copy.deepcopy(signals)
                newest_saved_at = max(newest_saved_at, saved_at)
                hit = True
            if market_snapshot:
                saved_at, market = market_snapshot
                row.update(copy.deepcopy(market))
                row["marketDataStatus"] = market.get("marketDataStatus") or "ready"
                newest_saved_at = max(newest_saved_at, saved_at)
                hit = True
            if hit:
                row["marketSnapshotHit"] = True
                hit_count += 1

    # 조건 변경으로 선택 평형이 달라진 후보는 단지명 점수만 재사용하지 않는다.
    # 선택 평형의 월별 로컬 캐시에서 가격을 먼저 조립한 뒤 같은 평형으로
    # 점수를 계산한다. 외부 API는 이 응답 경로에서 호출하지 않는다.
    _attach_cached_market_bands(rows)
    momentum_signals.attach_cached_signals(rows, only_missing=True)
    price_valuation.attach_valuations(rows)
    location_scores.refresh_purchase_scores(rows)
    pending_count = sum(
        1
        for row in rows
        if not _market_price_ready(row)
        and row.get("marketDataStatus") not in {
            "no_recent_trade",
            "no_selected_area_trade",
        }
    )
    payload.update({
        "marketSnapshotReady": True,
        "marketPresentationReady": pending_count == 0,
        "marketSnapshotHitCount": hit_count,
        "marketSnapshotMissCount": max(0, len(rows) - hit_count),
        "marketPendingCount": pending_count,
        "marketReadyCount": max(0, len(rows) - pending_count),
    })
    if newest_saved_at:
        payload["marketSnapshotAsOf"] = datetime.datetime.fromtimestamp(
            newest_saved_at,
            real_estate_search.KST,
        ).isoformat()
    return payload


def _refresh_snapshot_policy_impacts(payload, candidate_arguments):
    """Recalculate financing after cached market prices replace first-stage data.

    The staged search evaluates policy before ``_attach_market_snapshots`` runs.
    When a changed condition reuses market data from the previous search, the
    card prices are refreshed but the earlier policy result can otherwise keep
    an empty ``cashScenarios`` list.
    """
    profile = policy_evaluator.user_profile(
        home_ownership=candidate_arguments.get("home_ownership", "unknown"),
        first_time=candidate_arguments.get("first_time", False),
        cash_eok=candidate_arguments.get("cash_eok", 0),
        annual_income=candidate_arguments.get("annual_income", 0),
        monthly_debt_payment=candidate_arguments.get("monthly_debt_payment", 0),
        co_borrower=candidate_arguments.get("co_borrower", False),
        spouse_annual_income=candidate_arguments.get("spouse_annual_income", 0),
        spouse_monthly_debt_payment=candidate_arguments.get(
            "spouse_monthly_debt_payment",
            0,
        ),
        mortgage_rate=candidate_arguments.get("mortgage_rate", 0),
        loan_term_years=candidate_arguments.get("loan_term_years", 30),
        purchase_cost_rate=candidate_arguments.get("purchase_cost_rate", 0),
        mortgage_rate_type=candidate_arguments.get("mortgage_rate_type", ""),
    )
    impacts = []
    price_fields = (
        "latestDealPriceEok",
        "recent3AdjustedAveragePriceEok",
        "recent3AveragePriceEok",
        "midPriceEok",
        "maxPriceEok",
        "minPriceEok",
    )
    for row in _budget_payload_rows(payload):
        has_price = False
        for field in price_fields:
            try:
                if float(row.get(field) or 0) > 0:
                    has_price = True
                    break
            except (TypeError, ValueError):
                continue
        if not has_price:
            row["policyImpact"] = None
            continue
        try:
            entity = budget_candidates._price_lookup_entity(row)
        except Exception:
            entity = None
        impact = policy_evaluator.evaluate_candidate(
            row,
            entity=entity,
            profile=profile,
        )
        row["policyImpact"] = impact
        impacts.append(impact)

    previous_snapshot = payload.get("policySnapshot") or {}
    policy_snapshot = policy_evaluator.summarize(impacts, profile)
    for field in ("estimatedPurchaseCeilingEok", "budgetSource"):
        if field in previous_snapshot:
            policy_snapshot[field] = previous_snapshot[field]
    payload["policySnapshot"] = policy_snapshot
    return payload


def _signal_unavailable(row):
    signals = row.get("signals")
    if not isinstance(signals, dict):
        return True
    if signals.get("scoreFormulaVersion") != momentum_signals.SCORE_FORMULA_VERSION:
        return True
    status = signals.get("status")
    if status in {"insufficient", "stale"}:
        return False
    if status != "ok" or signals.get("score") is None:
        return True

    # 버전 표기만 최신이고 항목별 점수는 구버전인 불완전 캐시도 거른다.
    # 원시 지표로 현재 산식을 다시 계산해 점수·중립 처리 여부가 모두
    # 일치하는지 확인한다.
    try:
        expected = momentum_signals._score_details(signals)
    except (KeyError, TypeError, ValueError):
        return True
    if signals.get("score") != expected["score"]:
        return True
    actual_breakdown = signals.get("scoreBreakdown")
    if not isinstance(actual_breakdown, dict):
        return True
    for key, expected_component in expected["breakdown"].items():
        actual_component = actual_breakdown.get(key)
        if not isinstance(actual_component, dict):
            return True
        for field in ("points", "maxPoints", "available", "neutral"):
            if actual_component.get(field) != expected_component[field]:
                return True
    return False


def _repair_budget_signals(payload):
    """응답 직전 누락·오류 시그널을 캐시 기반으로 한 번 더 계산한다."""
    rows = _budget_payload_rows(payload)
    if not rows or not molit_transactions.configured():
        return
    if any(_signal_unavailable(row) for row in rows):
        momentum_signals.attach_signals(rows, include_leader_context=False)
    price_valuation.attach_valuations(rows)
    location_scores.refresh_purchase_scores(rows)


def _budget_key_lock(cache_key):
    idx = zlib.crc32(str(cache_key or "").encode("utf-8")) % len(_BUDGET_KEY_LOCKS)
    return _BUDGET_KEY_LOCKS[idx]


def _load_budget_payload(cache_key, candidate_arguments):
    """동일 조건의 동시 요청은 한 번만 계산하고 결과를 공유한다."""
    with _budget_key_lock(cache_key):
        # 잠금을 기다린 요청은 앞선 계산이 저장한 캐시를 다시 확인한다.
        with BUDGET_CACHE_LOCK:
            cached_result = _read_budget_cache(cache_key)
        if cached_result:
            payload, saved_at = cached_result
            payload = copy.deepcopy(payload)
            # API 지연으로 시그널이 비어 있던 결과는 전체 재계산 대신
            # 시그널만 다시 계산한다. 복구되면 캐시도 갱신한다.
            rows = _budget_payload_rows(payload)
            if molit_transactions.configured() and any(_signal_unavailable(row) for row in rows):
                _repair_budget_signals(payload)
                if not any(_signal_unavailable(row) for row in _budget_payload_rows(payload)):
                    payload.pop("livePriceError", None)
                    with BUDGET_CACHE_LOCK:
                        saved_at = _write_budget_cache(cache_key, payload) or saved_at
            payload["cacheHit"] = True
            payload["cacheSavedAt"] = datetime.datetime.fromtimestamp(
                saved_at, real_estate_search.KST,
            ).isoformat()
            return payload

        with budget_report_cache.interactive_search():
            payload = budget_candidates.budget_candidates(**candidate_arguments)
            _repair_budget_signals(payload)
        if config.BUDGET_PREWARM_ENABLED and not payload.get("error"):
            budget_report_cache.remember(row for row in _budget_payload_rows(payload)
                                         if row.get("priceIdentityVerified"))
        with BUDGET_CACHE_LOCK:
            saved_at = _write_budget_cache(cache_key, payload)
        payload["cacheHit"] = False
        if saved_at:
            payload["cacheSavedAt"] = datetime.datetime.fromtimestamp(
                saved_at, real_estate_search.KST,
            ).isoformat()
        return payload


def _cached_budget_payload(cache_key):
    """완성된 결과가 있으면 추가 계산 없이 즉시 반환한다."""
    with BUDGET_CACHE_LOCK:
        cached_result = _read_budget_cache(cache_key)
    if not cached_result:
        return None
    payload, saved_at = cached_result
    payload = copy.deepcopy(payload)
    payload.update({
        "cacheHit": True,
        "cacheSavedAt": datetime.datetime.fromtimestamp(saved_at, real_estate_search.KST).isoformat(),
        "enrichmentPending": False,
        "enrichmentStage": "complete",
    })
    _schedule_budget_optional_links(cache_key, payload)
    return payload


def _apartment_leader_context(name, region, legal_dong="", jibun="", *, identities=None):
    """차트에 필요한 동·구 대장 메타데이터만 지연 계산한다."""
    identities = identities or {}
    identity = (
        str(name or "").strip(),
        str(region or "").strip(),
        str(legal_dong or "").strip(),
        str(jibun or "").strip(),
        tuple(identities.get(field) or "" for field in apartment_identity.ID_FIELDS),
        momentum_signals.LEADER_FORMULA_VERSION,
        shared_data.market_revision(), datetime.date.today(),
    )
    with APARTMENT_LEADER_CONTEXT_CACHE_LOCK:
        cached = APARTMENT_LEADER_CONTEXT_CACHE.get(identity)
        if cached is not None:
            APARTMENT_LEADER_CONTEXT_CACHE.move_to_end(identity)
    if cached:
        return copy.deepcopy(cached), 200

    identity_lock = APARTMENT_LEADER_CONTEXT_LOCKS[
        hash(identity) % len(APARTMENT_LEADER_CONTEXT_LOCKS)
    ]
    with identity_lock:
        with APARTMENT_LEADER_CONTEXT_CACHE_LOCK:
            cached = APARTMENT_LEADER_CONTEXT_CACHE.get(identity)
            if cached is not None:
                APARTMENT_LEADER_CONTEXT_CACHE.move_to_end(identity)
        if cached:
            return copy.deepcopy(cached), 200

        resolution = budget_candidates.resolve_apartment_identity(
            name, region, legal_dong, jibun, identities=identities, allow_semantic=False,
        )
        entity = resolution.get("entity")
        if not entity or entity.get("aggregate"):
            return {"error": "대장 비교에 쓸 단지를 정확히 찾지 못했어요."}, 404
        district = str(entity.get("district") or region or "").strip()
        row = {
            **{field: entity.get(field) or "" for field in apartment_identity.ID_FIELDS},
            "name": str(entity.get("name") or name or "").strip(),
            "region": district,
            "province": entity.get("province") or "",
            "legalDong": str(entity.get("legalDong") or legal_dong or "").strip(),
            "jibun": str(entity.get("jibun") or jibun or "").strip(),
            "households": int(entity.get("households") or 0),
        }
        if not row["name"] or not row["region"]:
            return {"error": "대장단지 비교 대상을 정확히 식별하지 못했어요."}, 422
        try:
            momentum_signals.attach_signals([row], include_leader_context=True)
        except Exception:
            return {"error": "대장단지 선정이 지연되고 있어요. 다시 시도해 주세요."}, 503

        source_signals = row.get("signals") or {}
        signals = {
            key: value
            for key, value in source_signals.items()
            if key.startswith("leader")
            or key.startswith("districtLeader")
            or key in {"isRegionalLeader", "isDistrictLeader"}
        }
        leader_ready = bool(signals.get("leaderName"))
        district_leader_ready = bool(signals.get("districtLeaderName"))
        # 동 단위에 84㎡ 거래 표본이 없어도 구 대장은 선정될 수 있다.
        # 하나의 비교선이라도 사용할 수 있으면 성공으로 응답해 사용 가능한
        # 비교 정보를 프런트에서 버리지 않게 한다.
        if not leader_ready and not district_leader_ready:
            return {"error": "동·구 대장단지를 선정하지 못했어요. 다시 시도해 주세요."}, 503
        payload = {
            **{field: row[field] for field in apartment_identity.ID_FIELDS},
            "name": row["name"],
            "region": row["region"],
            "legalDong": row["legalDong"],
            "jibun": row["jibun"],
            "signals": signals,
            "leaderReady": leader_ready,
            "districtLeaderReady": district_leader_ready,
        }
        with APARTMENT_LEADER_CONTEXT_CACHE_LOCK:
            APARTMENT_LEADER_CONTEXT_CACHE[identity] = payload
            APARTMENT_LEADER_CONTEXT_CACHE.move_to_end(identity)
            while len(APARTMENT_LEADER_CONTEXT_CACHE) > APARTMENT_LEADER_CONTEXT_CACHE_MAX:
                APARTMENT_LEADER_CONTEXT_CACHE.popitem(last=False)
        return copy.deepcopy(payload), 200


def _reconstruction_funding(row, entity, *, lookup_trade=False):
    reconstruction = row["reconstructionConditions"]
    if reconstruction.get("redevelopmentPlanning"):
        return reconstruction_funding.estimate(reconstruction, entity)
    day = datetime.date.today()
    price = reconstruction_funding.local_price(entity) or reconstruction_funding.trade_price(row, day=day)
    result = reconstruction_funding.estimate(reconstruction, entity, price)
    if not result.get("priceRequired"):
        return result
    if lookup_trade and molit_transactions.configured():
        try:
            trade = molit_transactions.latest_transaction_for_apartment(
                row["name"], region=row["region"], area_label="84㎡", lookback_months=12,
                skip_months=0, entity=entity,
            )
            price = reconstruction_funding.trade_price(trade, day=day)
        except Exception:
            _record_operation("externalDataFallbacks")
    price = price or reconstruction_funding.reference_price(entity, day=day)
    return reconstruction_funding.estimate(reconstruction, entity, price) if price else result


def _zone_only_report(entity):
    import special_renewal_scenario
    import station_site_overlap
    day = datetime.date.today()
    model = {'apartmentId': entity['apartmentId'],
             'stationSiteOverlap': station_site_overlap.for_apartment(entity)}
    import living_area
    facts = living_area.analyze(entity, day=day)
    report = {**entity, 'reportScope': 'renewal_only', 'displayRegion': entity['address'],
              'priceDataCollection': {'status': 'unsupported_region'}, 'futureTransformation': facts}
    scenario = special_renewal_scenario.for_apartment(entity, model, day)
    report['reconstructionConditions'] = model
    if scenario:
        scenario = special_renewal_scenario.with_reference_rating(scenario, entity, model, day)
        report['reconstructionConditions']['specialRenewalScenario'] = scenario
    return {'report': report}


def _renewal_only_report(entity, collection=None):
    row = {key: entity.get(key) for key in ("name", "aliases", "province", "district", "legalDong",
           "jibun", "address", "apartmentId", "kaptCode", "complexNo", "households", "status")}
    row.update(region=entity.get("district"), reportScope="renewal_only", priceComparison={"status": "unavailable"},
               **budget_candidates._building_profile(entity))
    if collection is not None:
        row["priceDataCollection"] = collection
    apartment_reconstruction.attach(row, entity)
    day = datetime.date.today()
    if apartment_development.special_zone(entity, day):
        import living_area
        row["futureTransformation"] = living_area.analyze(entity, day=day)
    else:
        row["futureTransformation"] = apartment_development.attach(
            {"apartmentId": row["apartmentId"]}, entity, day)
    reconstruction_screening_jev.review_report(row["reconstructionConditions"])
    row["reconstructionFunding"] = _reconstruction_funding(row, entity)
    return {"report": row}


def _report_price_trend(row, entity):
    """Read the selected unit's chart independently of price-band eligibility."""
    area = (row.get("tradeAreaScope") or {}).get("label")
    if not entity or entity.get("aggregate") or not area:
        return {"status": "unresolved"}
    # The report handler already checks source coverage. Reuse the same matched
    # sales as the card, including the current month and individual deal dates.
    months = {}
    try:
        trades = molit_transactions.transactions_for_apartment_cached(
            row["name"], region=entity.get("district") or row["region"], area_label=area,
            lookback_months=24, entity=entity, monthly_cache=months,
        )
        points = [{"dealDate": trade["dealDate"], "originalPriceEok": trade["dealAmountEok"],
                   "exclusiveArea": trade["exclusiveArea"]}
                  for trade in trades if trade.get("dealDate") and float(trade.get("dealAmountEok") or 0) > 0]
    except Exception:
        logging.exception("Report chart unavailable for %s", row.get("apartmentId"))
        return {"status": "error"}
    if not months:
        return {"status": "unresolved"}
    missing = any(value is None for value in months.values())
    if not points:
        return {"status": "missing" if missing else "empty"}
    return {"status": "partial" if missing else "ready", "adjustedTransactions": points}


def _apartment_report(name, region, target_households=0, target_price_eok=0, area_label="", legal_dong="", jibun="", entity_override=None, *, include_trend=True):
    """예산 흐름 없이 단지 하나의 상승 흐름 리포트를 만든다.

    후보 카드와 같은 데이터 구조(row + signals)를 반환해 프론트의
    바텀싯 리포트 렌더러를 그대로 재사용한다.
    """
    entity = entity_override
    if entity is None:
        try:
            entity = budget_candidates._find_entity(name, region, legal_dong, jibun)
        except Exception:
            entity = None
    entity = entity or {}
    entity_name = str(apartment_identity.lookup_name(entity) or name).strip()
    aliases = []
    for value in (entity_name, name, *(entity.get("aliases") or [])):
        value = str(value or "").strip()
        if value and value not in aliases:
            aliases.append(value)
    region_label = region or (entity or {}).get("district") or ""
    effective_region = entity.get("district") or region_label
    try:
        # 지역 표기(예: '성남분당구')가 실거래 소스 색인과 달라 매칭이 0건이 되면
        # 이름만으로 조회한다. 결과 없음보다 지역 미지정 조회가 낫다.
        source_rows = (
            molit_transactions.source_rows_for_entity(entity, effective_region)
            if entity
            else molit_transactions.source_rows(name, effective_region)
        )
        if effective_region and not source_rows:
            effective_region = ""
    except Exception:
        pass
    building = budget_candidates._building_profile(entity)
    row = {
        "name": entity_name,
        "displayName": entity.get("displayName") or entity_name,
        **({"displayNameSource": "catalogue"} if entity.get("displayName") else {}),
        **({"naverMappingNote": entity["naverMappingNote"]} if entity.get("naverMappingNote") else {}),
        "region": effective_region,
        "regionLabel": region_label,
        "province": str(entity.get("province") or "").strip(),
        "city": str(entity.get("city") or "").strip(),
        "district": str(entity.get("district") or "").strip(),
        "legalDong": str(entity.get("legalDong") or "").strip(),
        "jibun": str(entity.get("jibun") or "").strip(),
        "apartmentId": str(entity.get("apartmentId") or "").strip(),
        "kaptCode": str(entity.get("kaptCode") or "").strip(),
        "complexNo": str(entity.get("complexNo") or "").strip(),
        "address": str(entity.get("address") or "").strip(),
        "aliases": aliases,
        "households": int(entity.get("households") or 0),
        "status": str(entity.get("status") or "").strip(),
        "approvedAt": building.get("approvedAt") or "",
        "buildYear": building.get("buildYear") or 0,
        "buildingAge": building.get("buildingAge") or 0,
        "peers": [],
    }
    # 리포트도 검색·지도 카드와 같은 검수된 네이버 표기를 사용한다. name은
    # 원본 단지명으로 유지하므로 실거래 소스 조회와 단지 고유값은 바뀌지 않는다.
    try:
        naver_complex.attach_static_links([row])
    except Exception:
        pass
    # 1·2단지처럼 공식 거래가 한 이름으로만 신고되는 경우에도, 리포트는
    # 검색 카드와 같은 검토 완료 거래 범위를 써야 한다. 이 값은 이후
    # price_band 응답의 공개 범위 정보로 교체한다.
    reviewed_transaction_scope = molit_transactions.transaction_scope_for_entity(entity)
    if reviewed_transaction_scope:
        row["transactionScope"] = reviewed_transaction_scope
    if area_label:
        row["displayAreaLabel"] = area_label
        row["tradeAreaScope"] = molit_transactions.area_scope(area_label)
    # 교육 접근성은 단지 좌표가 필요하다. 첫 조회에서도 좌표를 먼저 채운다.
    if entity:
        try:
            budget_candidates.ensure_selected_station(entity)
        except Exception:
            _record_operation("externalDataFallbacks")
        cached_location = kakao_station_distances.cached_station(entity) or {}
        row.update(cached_location)
        cached_location = kakao_station_distances.cached_coordinates(entity) or {}
        latitude = budget_candidates._float_value(cached_location.get("latitude"))
        longitude = budget_candidates._float_value(cached_location.get("longitude"))
        if latitude and longitude:
            row["latitude"] = latitude
            row["longitude"] = longitude
    if entity:
        try:
            row["educationEnvironment"] = education_environment.education_environment_for_entity(entity)
        except Exception:
            pass
    try:
        row["lifestyleChange"] = supply_forecast.lifestyle_change(row, entity)
    except Exception:
        row["lifestyleChange"] = {"status": "error"}
    row["plannedRail"] = planned_rail.planned_rail_for_candidate(row)
    row["futureTransformation"] = future_transformation.public_facts(future_transformation.analyze(row, entity))
    apartment_reconstruction.attach(row, entity)
    reconstruction_screening_jev.review_report(row["reconstructionConditions"])
    latest_lookup_status = "lookup_unavailable"
    if molit_transactions.configured():
        try:
            months = molit_transactions._deal_months(momentum_signals.LOOKBACK_MONTHS)
            pairs = set()
            source_rows = (
                molit_transactions.source_rows_for_entity(entity, row["region"])
                if entity
                else molit_transactions.source_rows(row["name"], row["region"])
            )
            for source_row in source_rows:
                for lawd_cd in molit_transactions.related_lawd_codes(
                    molit_transactions._row_lawd_cd(source_row)
                ):
                    pairs.update((lawd_cd, deal_ymd) for deal_ymd in months)
            molit_transactions.prefetch_months(pairs)
        except Exception:
            pass
        try:
            momentum_signals.attach_signals([row])
        except Exception:
            pass
        try:
            row["areaLabel"] = area_label
            budget_candidates._apply_live_price(row, entity=entity or row)
        except Exception:
            pass
        try:
            last_deal = molit_transactions.latest_transaction_for_apartment(
                row["name"], region=row["region"], area_label=area_label, skip_months=0, entity=entity or row,
            )
            latest_lookup_status = "available" if last_deal else "no_selected_area_trade" if area_label else "no_trade"
            if last_deal:
                last_date = str(last_deal.get("latestDealDate") or "")
                if last_date > str(row.get("latestDealDate") or "") or not row.get("latestDealPriceEok"):
                    for key in ("latestDealPriceEok", "latestDealDate", "latestDealExclusiveArea", "latestDealFloor"):
                        row[key] = last_deal.get(key)
                    if entity and (entity.get("apartmentId") or (
                        row.get("legalDong") and row.get("jibun") and budget_candidates._price_lookup_entity(row)
                    )):
                        row["priceIdentityVerified"] = True
                        row["priceSource"] = "molit"
                    area = last_deal.get("latestDealExclusiveArea")
                    if area and not area_label:
                        row["displayAreaLabel"] = f"{area}㎡"
        except Exception:
            latest_lookup_status = "lookup_failed"
        try:
            row["peers"] = momentum_signals.district_peer_reports(
                row["name"],
                row.get("region") or row.get("regionLabel") or "",
                target_households=target_households or row.get("households") or 0,
                target_price_eok=target_price_eok or row.get("latestDealPriceEok") or 0,
                area_label=area_label or row.get("displayAreaLabel") or "",
                target_legal_dong=row.get("legalDong") or "",
                province=row.get("province") or "",
            )
        except Exception:
            row["peers"] = []
    row["peers"] = report_price_comparison.alternative_facts(row.get("peers") or [])
    label = area_label or row.get("displayAreaLabel") or ""
    budget_candidates.attach_price_comparison(row, entity, label)
    # Never rank a stripped-down peer against just the other cards on screen.
    # Load its own selected area, sale/rent facts, school, transit and market signal.
    score_rows = [row]
    for peer in row["peers"]:
        other = budget_candidates._price_lookup_entity(peer)
        if not other:
            peer["locationScore"] = {"status": "unidentified", "score": None, "parts": []}
            continue
        area = peer.get("latestDealExclusiveArea")
        peer_label = str(area) if area else label
        if not peer_label:
            continue
        facts = {**budget_candidates._candidate_identity_fields(peer, other),
                 **budget_candidates._building_profile(other),
                 "name": other.get("name") or peer["name"], "region": other.get("district") or peer["region"],
                 "province": other.get("province") or peer.get("province") or "",
                 "households": other.get("households") or peer.get("households"),
                 "areaLabel": peer_label, "displayAreaLabel": budget_candidates._display_area_label(peer_label),
                 "tradeAreaScope": molit_transactions.area_scope(peer_label)}
        try:
            budget_candidates._apply_live_price(facts, entity=other)
            if not facts.get("latestDealPriceEok"):
                peer.update(facts)
                peer["locationScore"] = {"status": "insufficient", "score": None, "parts": []}
                continue
            facts["educationEnvironment"] = education_environment.education_environment_for_entity(other, allow_remote_lookup=False)
            facts["lifestyleChange"] = supply_forecast.lifestyle_change(facts, other)
            budget_candidates.attach_price_comparison(facts, other, peer_label)
            peer.update(facts)
            score_rows.append(peer)
        except Exception:
            peer["locationScore"] = {"status": "error", "score": None, "parts": []}
            _record_operation("externalDataFallbacks")
    if len(score_rows) > 1:
        momentum_signals.attach_signals(score_rows[1:])
        for peer in score_rows[1:]:
            for field in ("score", "momentumPct", "recent3Pct"):
                peer[field] = (peer.get("signals") or {}).get(field)
    try:
        market_indicators.attach([row])
    except Exception:
        pass
    row["tradeAreaScope"] = molit_transactions.area_scope(
        area_label or row.get("displayAreaLabel") or row.get("areaLabel") or ""
    )
    row["latestTrade"] = {"dealAmountEok": row.get("latestDealPriceEok"),
                          "dealDate": row.get("latestDealDate"),
                          "exclusiveArea": row.get("latestDealExclusiveArea"),
                          "floor": row.get("latestDealFloor")}
    row["latestTradeStatus"] = "available" if row.get("latestDealPriceEok") else latest_lookup_status
    if row["latestTradeStatus"] == "no_selected_area_trade" and entity and row["tradeAreaScope"]:
        try:
            options, _ = _molit_area_options_with_fallback(row["name"], row["region"], 24, entity=entity)
            row["reportAreaOptions"] = options
        except Exception:
            pass
    row["reconstructionFunding"] = _reconstruction_funding(row, entity, lookup_trade=True)
    try:
        price_valuation.attach_valuations(score_rows)
    except Exception:
        row["valuation"] = {
            "status": "unavailable",
            "reason": "가격 판단을 계산하지 못했어요.",
            "modelVersion": price_valuation.MODEL_VERSION,
        }
    location_scores.attach_scores(score_rows, budget_candidates._price_lookup_entity)
    try:
        if "liquidityHistory" not in row:
            row["liquidityHistory"] = liquidity_history.for_apartment(row, entity)
    except Exception:
        row["liquidityHistory"] = {"version": liquidity_history.VERSION, "status": "unavailable",
                                   "reason": "과거 실거래 원본을 불러오지 못했어요.", "months": []}
    if include_trend:
        row["reportTrend"] = _report_price_trend(row, entity)
    return {"report": row, "signalNote": momentum_signals.SIGNAL_NOTE}


def _refresh_building_facts(report, entity):
    apartment_reconstruction.attach(report, entity)
    reconstruction_screening_jev.review_report(report["reconstructionConditions"])
    report["reconstructionFunding"] = _reconstruction_funding(report, entity, lookup_trade=True)


def _budget_extras(report):
    lat, lng = report.get("latitude"), report.get("longitude")
    if not lat or not lng:
        return {}
    bbox = ",".join(f"{v:.6f}" for v in (lng-.011, lat-.011, lng+.011, lat+.011))
    payload = _redevelopment_zones_payload({"bbox": [bbox], "limit": ["60"]})
    return {"zoneData": {"bbox": bbox, "zones": payload["zones"]}}


def _stamp_budget_result_version(payload):
    """Version the scored list independently of apartment detail reports."""
    if payload.get("enrichmentPending") or not payload.get("candidateScoreDataReady") or payload.get("error"):
        return
    payload["reportRevision"] = shared_data.data_revision()
    payload["budgetVersion"] = _budget_cache_key({})


def _apartment_location_score(arguments, *, prepared=None):
    name = str(arguments.get("name") or arguments.get("displayName") or "").strip()
    region = str(
        arguments.get("region")
        or arguments.get("displayRegion")
        or arguments.get("regionLabel")
        or ""
    ).strip()
    if len(name) < 2 or len(region) < 2:
        return {"error": "단지명과 지역을 확인해 주세요."}, 400
    try:
        if any(arguments.get(key) for key in (
            "apartmentId", "kaptCode", "complexNo", "legalDong", "jibun",
        )):
            entity = budget_candidates._price_lookup_entity({**arguments, "name": name, "region": region})
        else:
            entity = budget_candidates._find_entity(name, region)
    except Exception:
        entity = None
    if not entity:
        return {"error": "단지 정보를 찾지 못했어요."}, 404

    try:
        budget_candidates.ensure_selected_station(entity)
    except Exception:
        _record_operation("externalDataFallbacks")

    building = budget_candidates._building_profile(entity)
    row = {
        **{
            key: value
            for key, value in arguments.items()
            if isinstance(key, str) and not key.startswith("_")
        },
        "name": entity.get("name") or name,
        "displayName": entity.get("displayName") or arguments.get("displayName") or entity.get("name") or name,
        "address": entity.get("address") or arguments.get("address") or "",
        "region": entity.get("district") or region,
        "province": entity.get("province") or arguments.get("province") or "",
        "city": entity.get("city") or arguments.get("city") or "",
        "district": entity.get("district") or arguments.get("district") or "",
        "legalDong": entity.get("legalDong") or arguments.get("legalDong") or "",
        "jibun": entity.get("jibun") or arguments.get("jibun") or "",
        "apartmentId": entity.get("apartmentId") or "",
        "kaptCode": entity.get("kaptCode") or "",
        "complexNo": entity.get("complexNo") or "",
        "households": int(entity.get("households") or 0),
        **building,
        "status": entity.get("status") or arguments.get("status") or "",
    }
    cached_location = kakao_station_distances.cached_station(entity) or {}
    row.update(cached_location)
    cached_location = kakao_station_distances.cached_coordinates(entity) or {}
    latitude = budget_candidates._float_value(cached_location.get("latitude"))
    longitude = budget_candidates._float_value(cached_location.get("longitude"))
    if latitude and longitude:
        row["latitude"] = latitude
        row["longitude"] = longitude
    if prepared is None and arguments.get("fromBudgetReport") is True:
        prepared = budget_report_cache.recent_building(row)
    if prepared is not None:
        for field in ("lifestyleChange", "plannedRail", "futureTransformation", "reconstructionConditions"):
            row[field] = prepared.get(field)
    else:
        try:
            row["lifestyleChange"] = supply_forecast.lifestyle_change(row, entity)
        except Exception:
            row["lifestyleChange"] = {"status": "error"}
        row["plannedRail"] = planned_rail.planned_rail_for_candidate(row)
        row["futureTransformation"] = future_transformation.public_facts(future_transformation.analyze(row, entity))
        apartment_reconstruction.attach(row, entity)
    label = row.get("areaLabel") or row.get("displayAreaLabel") or ""
    # A name-only legacy request can ask to enrich its supplied sale basis
    # with rent facts. Only replace the whole snapshot for an identified unit.
    identified = (entity.get("apartmentId") or arguments.get("kaptCode")
                  or arguments.get("complexNo") or (arguments.get("legalDong") and
                  (arguments.get("jibun") or entity.get("status") in molit_transactions.PRESALE_STATUSES)))
    rebuild_market = bool(label and identified and molit_transactions.configured())
    if rebuild_market:
        for field in (*MARKET_SNAPSHOT_FIELDS, "minPriceEok", "midPriceEok", "maxPriceEok",
                      "estimatedMidPriceEok", "latestTradeStatus", "latestTrade", "priceComparison", "signals"):
            if field != "areaLabel":
                row.pop(field, None)
        row["areaLabel"] = label
        row["tradeAreaScope"] = molit_transactions.area_scope(label)
        # Rebuild from the selected source, not the partial fields in a saved card.
        budget_candidates._apply_live_price(row, entity=entity)
        if row.get("latestDealPriceEok"):
            row["latestTradeStatus"] = "available"
        else:
            coverage = molit_transactions.cached_month_coverage_for_apartment(
                row["name"], region=row["region"], entity=entity,
                lookback_months=config.MOLIT_STALE_TRANSACTION_LOOKBACK_MONTHS,
            )
            if not coverage.get("complete"):
                return {"error": "선택한 평형의 거래 자료를 불러오지 못했어요."}, 503
            row["latestTradeStatus"] = "no_selected_area_trade"
        budget_candidates.attach_price_comparison(row, entity, label)
        momentum_signals.attach_signals([row])
    _apply_jeonse_snapshot(row, entity)
    try:
        row["educationEnvironment"] = education_environment.education_environment_for_entity(
            entity,
            allow_remote_lookup=True,
        )
    except Exception:
        _record_operation("externalDataFallbacks")
        row["educationEnvironment"] = {"status": "error", "score": None}
    try:
        price_valuation.attach_valuations([row])
        row["locationScore"] = location_scores.score_for_candidate(row, entity)
    except Exception:
        return {"error": "종합 점수를 다시 계산하지 못했어요."}, 502
    return {
        "candidate": {
            "name": row["name"],
            "displayName": row["displayName"],
            "region": row["region"],
            "province": row.get("province") or "",
            "district": row.get("district") or "",
            "address": row.get("address") or "",
            "legalDong": row.get("legalDong") or "",
            "jibun": row.get("jibun") or "",
            "apartmentId": row.get("apartmentId") or "",
            "kaptCode": row.get("kaptCode") or "",
            "complexNo": row.get("complexNo") or "",
            "households": row.get("households") or 0,
            "buildingAge": row.get("buildingAge") or 0,
            "buildYear": row.get("buildYear") or 0,
            "approvedAt": row.get("approvedAt") or "",
            **{key: row[key] for key in ("midPriceEok", "priceComparison", "signals") if key in row},
            **({"tradeAreaScope": row["tradeAreaScope"], "latestTradeStatus": row.get("latestTradeStatus"),
                "latestTrade": {"dealAmountEok": row.get("latestDealPriceEok"), "dealDate": row.get("latestDealDate"),
                                "exclusiveArea": row.get("latestDealExclusiveArea"), "floor": row.get("latestDealFloor")},
                "midPriceEok": row.get("midPriceEok")} if rebuild_market else {}),
            "status": row.get("status") or "",
            "latitude": row.get("latitude"),
            "longitude": row.get("longitude"),
            **{key: value for key, value in row.items() if key.startswith("nearestStation") or key.startswith("stationDistance")},
            **{
                field: row.get(field)
                for field in MARKET_SNAPSHOT_FIELDS
                if row.get(field) not in (None, "") or (
                    rebuild_market and field not in ("valuation", "marketIndicators")
                )
            },
            "educationEnvironment": row.get("educationEnvironment"),
            "lifestyleChange": row.get("lifestyleChange"),
            "futureTransformation": row.get("futureTransformation"),
            "reconstructionConditions": row.get("reconstructionConditions"),
            "locationScore": row.get("locationScore"),
        },
    }, 200


def _apartment_station_route(arguments):
    """Return one exact apartment and its cached nearest subway station.

    This endpoint deliberately returns the two verified points, not a made-up
    pedestrian polyline.  The client uses the points as a map reference and
    hands the actual walking directions to the NAVER Maps app.
    """
    name = str(arguments.get("name") or arguments.get("displayName") or "").strip()
    region = str(
        arguments.get("region")
        or arguments.get("displayRegion")
        or arguments.get("regionLabel")
        or ""
    ).strip()
    legal_dong = str(arguments.get("legal_dong") or arguments.get("legalDong") or "").strip()
    jibun = str(arguments.get("jibun") or "").strip()
    identities = {
        "apartmentId": str(arguments.get("apartment_id") or arguments.get("apartmentId") or "").strip(),
        "kaptCode": str(arguments.get("kapt_code") or arguments.get("kaptCode") or "").strip(),
        "complexNo": str(arguments.get("complex_no") or arguments.get("complexNo") or "").strip(),
    }
    if len(name) < 2 or len(region) < 2:
        return {"error": "단지명과 지역을 확인해 주세요."}, 400

    resolution = budget_candidates.resolve_apartment_identity(
        name,
        region,
        legal_dong,
        jibun,
        identities=identities,
        allow_semantic=False,
    )
    entity = resolution.get("entity")
    if not entity and resolution.get("status") != "ambiguous":
        return {"error": "선택한 단지를 정확히 찾지 못했어요."}, 404
    if not entity:
        return {"error": "같은 이름의 단지가 있어 역 길찾기를 열지 못했어요."}, 409

    try:
        if kakao_station_distances.configured() and not kakao_station_distances.cached_station(entity):
            kakao_station_distances.enrich_entities([entity], retry_unavailable=True, limit=1)
    except Exception:
        _record_operation("externalDataFallbacks")
    location = kakao_station_distances.cached_station(entity) or {}
    apartment_latitude = budget_candidates._float_value(location.get("latitude"))
    apartment_longitude = budget_candidates._float_value(location.get("longitude"))
    station_latitude = budget_candidates._float_value(location.get("nearestStationLatitude"))
    station_longitude = budget_candidates._float_value(location.get("nearestStationLongitude"))
    station_name = str(location.get("nearestStationName") or "").strip()
    station_distance = budget_candidates._float_value(location.get("nearestStationDistance"))
    if not all((apartment_latitude, apartment_longitude, station_latitude, station_longitude, station_name)):
        return {
            "state": "unavailable",
            "error": "가까운 전철역 위치를 아직 확인하지 못했어요.",
        }, 200
    estimated_walking_distance = None
    estimated_walking_minutes = None
    if station_distance > 0:
        # The cache has a verified straight-line distance only.  Add a modest
        # street-layout allowance and use a normal walking pace; both values
        # stay explicitly labelled as estimates in the client.
        estimated_walking_distance = int(round(station_distance * 1.25 / 10.0) * 10)
        estimated_walking_minutes = max(1, math.ceil(estimated_walking_distance / 67.0))
    return {
        "state": "ready",
        "apartment": {
            "name": str(entity.get("name") or name).strip(),
            "address": str(entity.get("address") or "").strip(),
            "apartmentId": str(entity.get("apartmentId") or "").strip(),
            "kaptCode": str(entity.get("kaptCode") or "").strip(),
            "complexNo": str(entity.get("complexNo") or "").strip(),
            "latitude": apartment_latitude,
            "longitude": apartment_longitude,
        },
        "station": {
            "name": station_name,
            "latitude": station_latitude,
            "longitude": station_longitude,
            "straightLineDistanceMeters": station_distance if station_distance > 0 else None,
            "estimatedWalkingDistanceMeters": estimated_walking_distance,
            "estimatedWalkingMinutes": estimated_walking_minutes,
        },
        "reference": {
            "lineType": "straight_line",
            "notice": "도보 거리와 시간은 직선 거리에 길 굽음을 더한 예상값이에요. 실제 도보 길은 네이버 지도에서 확인해 주세요.",
        },
        "identityResolution": {
            "method": resolution.get("method"),
            "confidence": resolution.get("confidence"),
            "selectionProbability": resolution.get("selectionProbability"),
            "candidateCount": resolution.get("candidateCount"),
        },
    }, 200


def _apply_jeonse_snapshot(row, entity):
    """Fill missing jeonse-ratio fields before recalculating the score sheet."""
    if budget_candidates._float_value(row.get("jeonseRatioPct")) > 0:
        return row
    if not molit_transactions.configured(molit_transactions.TRANSACTION_KIND_RENT):
        row["jeonseDataStatus"] = "key_missing"
        row["jeonseSourceNote"] = "전월세 실거래가 API 키가 아직 설정되지 않았어요."
        return row
    sale_price = (
        budget_candidates._float_value(row.get("currentEstimateMidPriceEok"))
        or budget_candidates._float_value(row.get("midPriceEok"))
        or budget_candidates._float_value(row.get("latestDealPriceEok"))
        or budget_candidates._float_value(row.get("recentMedianPriceEok"))
    )
    if sale_price <= 0:
        row["jeonseDataStatus"] = "sale_price_missing"
        row["jeonseSourceNote"] = "전세가율 계산에 쓸 매매 기준가가 아직 없어요."
        return row
    def apply_packaged_snapshot():
        packaged = molit_transactions.bundled_jeonse_ratio_for_apartment(
            row.get("name") or row.get("displayName") or "",
            region=row.get("region") or row.get("displayRegion") or "",
            area_label=row.get("areaLabel") or row.get("displayAreaLabel") or "",
            sale_price_eok=sale_price,
            entity=entity,
        )
        if packaged:
            row.update(packaged)
            row["jeonseDataStatus"] = "bundled"
            row["jeonseSourceNote"] = "저장된 국토부 전세 실거래 기준이에요. 최신 전세 거래는 확인 중이에요."
            return True
        return False
    try:
        jeonse = molit_transactions.jeonse_ratio_for_apartment(
            row.get("name") or row.get("displayName") or "",
            region=row.get("region") or row.get("displayRegion") or "",
            area_label=row.get("areaLabel") or row.get("displayAreaLabel") or "",
            sale_price_eok=sale_price,
            entity=entity,
        )
    except Exception:
        _record_operation("externalDataFallbacks")
        cached = molit_transactions.cached_jeonse_ratio_for_apartment(
            row.get("name") or row.get("displayName") or "",
            region=row.get("region") or row.get("displayRegion") or "",
            area_label=row.get("areaLabel") or row.get("displayAreaLabel") or "",
            sale_price_eok=sale_price,
            entity=entity,
        )
        if cached:
            row.update(cached)
            row["jeonseDataStatus"] = "cached"
            row["jeonseSourceNote"] = "저장된 전세 실거래 기준이에요. 최신 전세 거래는 확인 중이에요."
            return row
        if apply_packaged_snapshot():
            return row
        row["jeonseDataStatus"] = "api_error"
        row["jeonseSourceNote"] = "전세 실거래를 지금 불러오지 못했어요. 잠시 후 다시 확인해 주세요."
        return row
    if jeonse:
        row.update(jeonse)
        row["jeonseDataStatus"] = "ok"
    else:
        last_error = molit_transactions.last_error(molit_transactions.TRANSACTION_KIND_RENT)
        if last_error:
            cached = molit_transactions.cached_jeonse_ratio_for_apartment(
                row.get("name") or row.get("displayName") or "",
                region=row.get("region") or row.get("displayRegion") or "",
                area_label=row.get("areaLabel") or row.get("displayAreaLabel") or "",
                sale_price_eok=sale_price,
                entity=entity,
            )
            if cached:
                row.update(cached)
                row["jeonseDataStatus"] = "cached"
                row["jeonseSourceNote"] = "저장된 전세 실거래 기준이에요. 최신 전세 거래는 확인 중이에요."
                return row
            if apply_packaged_snapshot():
                return row
            row["jeonseDataStatus"] = "api_error"
            row["jeonseSourceNote"] = "전세 실거래를 지금 불러오지 못했어요. 잠시 후 다시 확인해 주세요."
        else:
            if apply_packaged_snapshot():
                return row
            row["jeonseDataStatus"] = "same_area_missing"
            row["jeonseSourceNote"] = "국토부 전월세 실거래가에서 같은 평형 전세 거래를 찾지 못했어요."
    return row


def _regional_index_from_rone_payload(payload, source_apartment="", minimum_points=None):
    if not isinstance(payload, dict):
        return None
    index = payload.get("index")
    if not isinstance(index, dict):
        return None
    def append_history_point(target, period, value):
        period = str(period or "")[:6]
        try:
            value = float(value or 0)
        except (TypeError, ValueError):
            value = 0
        if re.fullmatch(r"\d{6}", period) and value > 0:
            target.append({"period": period, "value": value})

    history = []
    for row in index.get("history") or []:
        if not isinstance(row, dict):
            continue
        append_history_point(history, row.get("period"), row.get("value"))
    has_explicit_history = len(history) >= 2
    if not has_explicit_history and "R-ONE" in str(index.get("source") or ""):
        for row in payload.get("adjustedTransactions") or []:
            if not isinstance(row, dict):
                continue
            append_history_point(history, row.get("basePeriod"), row.get("baseIndex"))
        append_history_point(history, index.get("latestPeriod"), index.get("latestValue"))
    history.sort(key=lambda row: row["period"])
    unique_history = []
    seen_periods = set()
    for row in history:
        if row["period"] in seen_periods:
            continue
        seen_periods.add(row["period"])
        unique_history.append(row)
    # 단독으로 쓸 때는 관측점이 너무 적으면 버리지만, 여러 단지를 합칠 때는
    # 한 점이라도 지역선의 빈 달을 메우므로 호출부가 기준을 낮출 수 있다.
    minimum_history_points = minimum_points if minimum_points else (2 if has_explicit_history else 4)
    if len(unique_history) < minimum_history_points:
        return None
    return {
        "source": index.get("source") or "한국부동산원 R-ONE 월간 아파트 매매가격지수",
        "region": index.get("region") or "",
        "latestPeriod": unique_history[-1]["period"],
        "latestValue": unique_history[-1]["value"],
        "history": unique_history,
        "sourceApartment": source_apartment,
        "method": "official_rone",
    }


def _merge_regional_index_histories(indexes):
    """여러 단지에서 얻은 R-ONE 지수 관측점을 한 시계열로 합친다.

    지수 값은 단지와 무관한 지역 공통값이지만, 관측할 수 있는 달은
    그 단지가 거래된 달로 제한된다. 한 단지만 쓰면 지역선이 뚝뚝 끊겨
    "지역 평균보다 강한가" 판단의 기준월 자체가 사라진다.
    """
    merged = {}
    source = ""
    region = ""
    apartments = []
    for entry in indexes:
        if not isinstance(entry, dict):
            continue
        for row in entry.get("history") or []:
            if not isinstance(row, dict):
                continue
            period = str(row.get("period") or "")
            try:
                value = float(row.get("value") or 0)
            except (TypeError, ValueError):
                continue
            if re.fullmatch(r"\d{6}", period) and value > 0:
                merged.setdefault(period, value)
        source = source or str(entry.get("source") or "")
        region = region or str(entry.get("region") or "")
        if entry.get("sourceApartment"):
            apartments.append(str(entry["sourceApartment"]))
    if len(merged) < 4:
        return None
    history = [{"period": period, "value": merged[period]} for period in sorted(merged)]
    return {
        "source": source or "한국부동산원 R-ONE 월간 아파트 매매가격지수",
        "region": region,
        "latestPeriod": history[-1]["period"],
        "latestValue": history[-1]["value"],
        "history": history,
        "sourceApartment": apartments[0] if apartments else "",
        "sourceApartmentCount": len(apartments),
        "method": "official_rone",
    }


def _apply_regional_index_history(exact_payload, regional_index):
    if not isinstance(exact_payload, dict) or not isinstance(regional_index, dict):
        return exact_payload
    exact_payload["index"] = regional_index
    index_by_period = {
        str(row.get("period") or ""): row.get("value")
        for row in regional_index.get("history") or []
        if isinstance(row, dict)
    }
    for row in exact_payload.get("adjustedTransactions") or []:
        period = str(row.get("basePeriod") or "")
        row["baseIndex"] = index_by_period.get(period)
    return exact_payload


def _regional_transaction_index(region, source_candidates, months):
    """R-ONE 연결 실패 시 지역 대표 단지 실거래로 월별 평균지수를 만든다."""
    monthly_complex_values = {}
    eligible_complex_count = 0
    for candidate in source_candidates:
        try:
            rows = molit_transactions.transactions_for_apartment(
                candidate.get("name", ""),
                region=candidate.get("region") or region,
                lookback_months=months,
            )
        except Exception:
            rows = []
        by_month = {}
        for row in rows:
            period = str(row.get("dealDate") or "")[:7].replace("-", "")
            try:
                price = float(row.get("dealAmountEok") or 0)
                area = float(row.get("exclusiveArea") or 0)
            except (TypeError, ValueError):
                continue
            if not re.fullmatch(r"\d{6}", period) or price <= 0 or area <= 0:
                continue
            by_month.setdefault(period, []).append(price / area)
        monthly_medians = []
        for period, values in sorted(by_month.items()):
            ordered = sorted(values)
            middle = len(ordered) // 2
            median = (
                ordered[middle]
                if len(ordered) % 2
                else (ordered[middle - 1] + ordered[middle]) / 2
            )
            monthly_medians.append((period, median))
        if len(monthly_medians) < 2 or monthly_medians[0][1] <= 0:
            continue
        eligible_complex_count += 1
        anchor = monthly_medians[0][1]
        for period, median in monthly_medians:
            monthly_complex_values.setdefault(period, []).append(median / anchor * 100)
    raw_history = []
    minimum_complex_count = 2 if eligible_complex_count >= 2 else 1
    for period, values in sorted(monthly_complex_values.items()):
        if len(values) < minimum_complex_count:
            continue
        ordered = sorted(values)
        middle = len(ordered) // 2
        median = (
            ordered[middle]
            if len(ordered) % 2
            else (ordered[middle - 1] + ordered[middle]) / 2
        )
        raw_history.append((period, median))
    if len(raw_history) < 2 or raw_history[0][1] <= 0:
        return None
    history = [
        {"period": period, "value": round(value, 6)}
        for period, value in raw_history
    ]
    return {
        "source": "국토부 실거래 기반 지역 대표 단지 변화율",
        "region": region,
        "latestPeriod": history[-1]["period"],
        "latestValue": history[-1]["value"],
        "history": history,
        "method": "district_transaction_median",
        "comparisonComplexCount": eligible_complex_count,
    }


def _regional_index_for_apartment(name, region, months):
    try:
        lookback_months = max(6, min(int(months or 24), 60))
    except (TypeError, ValueError):
        lookback_months = 24
    candidates = momentum_signals.district_index_source_candidates(
        region,
        exclude_name=name,
        limit=8,
    )
    normalized_region = candidates[0].get("region") if candidates else region
    cache_key = (real_estate_search.compact(normalized_region), lookback_months, shared_data.market_revision(), datetime.date.today())
    with REGIONAL_INDEX_CACHE_LOCK:
        cached = REGIONAL_INDEX_CACHE.get(cache_key)
    if cached:
        return cached

    probes = [{"name": name, "region": normalized_region}, *candidates[:6]]
    unique_probes = []
    seen = set()
    for probe in probes:
        key = (
            real_estate_search.compact(probe.get("name")),
            real_estate_search.compact(probe.get("region")),
        )
        if not key[0] or key in seen:
            continue
        seen.add(key)
        unique_probes.append(probe)

    if rone_estimates.temporarily_unavailable():
        unique_probes = [probe for probe in unique_probes if rone_estimates._read_cache(
            rone_estimates._cache_path(probe["name"], probe.get("region") or normalized_region, "", lookback_months, True))]
    executor = ThreadPoolExecutor(max_workers=min(4, len(unique_probes) or 1))
    futures = {
        executor.submit(
            rone_estimates.estimate,
            probe["name"],
            probe.get("region") or normalized_region,
            months=lookback_months,
            include_details=True,
        ): probe
        for probe in unique_probes
    }
    # 한 단지에서 멈추지 않고 여러 단지의 관측점을 모아 지역선을 촘촘하게 만든다.
    # 다만 이미 창 대부분을 덮었으면 남은 응답은 기다리지 않는다.
    officials = []
    covered_periods = set()
    enough_periods = max(4, int(lookback_months * 0.8))
    try:
        for future in as_completed(futures):
            probe = futures[future]
            try:
                payload, status = future.result()
            except Exception:
                continue
            if status != 200:
                continue
            entry = _regional_index_from_rone_payload(
                payload,
                source_apartment=probe["name"],
                minimum_points=1,
            )
            if not entry:
                continue
            officials.append(entry)
            covered_periods.update(
                str(row.get("period") or "")
                for row in entry.get("history") or []
                if isinstance(row, dict)
            )
            if len(covered_periods) >= enough_periods:
                break
    finally:
        for future in futures:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

    regional_index = _merge_regional_index_histories(officials) or _regional_transaction_index(
        normalized_region,
        candidates,
        lookback_months,
    )
    if regional_index:
        with REGIONAL_INDEX_CACHE_LOCK:
            if len(REGIONAL_INDEX_CACHE) >= 512:
                REGIONAL_INDEX_CACHE.pop(next(iter(REGIONAL_INDEX_CACHE)))
            REGIONAL_INDEX_CACHE[cache_key] = regional_index
    return regional_index


def _molit_lookup_windows(months):
    """Return the normal price window and one bounded older-trade fallback."""
    try:
        recent_months = max(1, min(int(months or 24), 60))
    except (TypeError, ValueError):
        recent_months = 24
    try:
        stale_months = max(
            recent_months,
            min(int(config.MOLIT_STALE_TRANSACTION_LOOKBACK_MONTHS or recent_months), 60),
        )
    except (TypeError, ValueError):
        stale_months = recent_months
    return [recent_months] + ([stale_months] if stale_months > recent_months else [])


DEFAULT_AREA_SQM = 84


def _default_area_option(area_options):
    """면적을 고르지 않았을 때 쓸 전용면적: 84㎡ 타입, 없으면 최근 거래가 가장 많은 타입."""
    options = [
        option for option in area_options or []
        if isinstance(option, dict) and policy_evaluator._float(option.get("value")) > 0
    ]
    if not options:
        return ""
    nominal = [
        option for option in options
        if int(policy_evaluator._float(option.get("value"))) == DEFAULT_AREA_SQM
    ]
    best = max(
        nominal or options,
        key=lambda option: (
            int(option.get("transactionCount") or 0),
            str(option.get("latestDealDate") or ""),
        ),
    )
    return f"{policy_evaluator._float(best.get('value')):g}"


def _molit_area_options_with_fallback(name, region, months, entity=None):
    """Find actual unit sizes, extending only when the recent window is empty."""
    transaction_kind = molit_transactions.transaction_kind_for_apartment(name, region)
    regions = [region]
    if region and transaction_kind != molit_transactions.TRANSACTION_KIND_PRESALE:
        regions.append("")
    for lookup_months in _molit_lookup_windows(months):
        for lookup_region in regions:
            options = {"region": lookup_region, "lookback_months": lookup_months}
            if entity is not None:
                options["entity"] = entity
            areas = molit_transactions.area_options_for_apartment(name, **options)
            if areas:
                return areas, lookup_months
    return [], _molit_lookup_windows(months)[0]


def _naver_market_reference_for_entity(entity):
    """Expose a reviewed Naver market-price reference without using it as a trade."""
    scope = molit_transactions.transaction_scope_for_entity(entity)
    reference = (scope or {}).get("naverMarketReference")
    if not isinstance(reference, dict):
        return None
    try:
        minimum = float(reference.get("minPriceEok") or 0)
        middle = float(reference.get("midPriceEok") or 0)
        maximum = float(reference.get("maxPriceEok") or 0)
    except (TypeError, ValueError):
        return None
    if not (minimum > 0 and middle > 0 and maximum > 0):
        return None
    return {
        "provider": str(reference.get("provider") or "네이버 시세"),
        "asOf": str(reference.get("asOf") or ""),
        "areaSqm": reference.get("areaSqm"),
        "minPriceEok": minimum,
        "midPriceEok": middle,
        "maxPriceEok": maximum,
        "sourceUrl": str(reference.get("sourceUrl") or ""),
    }


def _naver_listing_reference_for_entity(entity):
    """Expose a reviewed Naver listing range without presenting it as a trade."""
    entity = entity or {}
    reference = (entity.get("sectionIdentity") or {}).get("naverListingReference")
    if not isinstance(reference, dict):
        return None
    try:
        sale_minimum = float(reference.get("saleMinPriceEok") or 0)
        sale_maximum = float(reference.get("saleMaxPriceEok") or 0)
    except (TypeError, ValueError):
        return None
    if not (sale_minimum > 0 and sale_maximum >= sale_minimum):
        return None
    return {
        "provider": str(reference.get("provider") or "네이버 부동산"),
        "asOf": str(reference.get("asOf") or ""),
        "saleListingCount": int(reference.get("saleListingCount") or 0),
        "saleMinPriceEok": sale_minimum,
        "saleMaxPriceEok": sale_maximum,
        "leaseListingCount": int(reference.get("leaseListingCount") or 0),
        "leaseMinPriceEok": float(reference.get("leaseMinPriceEok") or 0),
        "leaseMaxPriceEok": float(reference.get("leaseMaxPriceEok") or 0),
        "sourceUrl": str(reference.get("sourceUrl") or ""),
    }


def _molit_affordability_estimate(name, region, area, months, entity=None, *, include_chart=True):
    """Build a price estimate from MOLIT trades when R-ONE has no complex match.

    Without an area selection, the estimate intentionally summarizes all unit
    types in the complex. Once the user selects an exclusive area, only that
    matching unit type is used.
    """
    requested_area = str(area or "").strip()
    transaction_kind = molit_transactions.transaction_kind_for_apartment(name, region)
    lookup_regions = [region]
    if region and transaction_kind != molit_transactions.TRANSACTION_KIND_PRESALE:
        lookup_regions.append("")

    selected_band = None
    selected_region = region
    selected_area = requested_area
    selected_lookback_months = _molit_lookup_windows(months)[0]
    for lookup_months in _molit_lookup_windows(months):
        for lookup_region in lookup_regions:
            try:
                options = {
                    "region": lookup_region,
                    "area_label": requested_area,
                    "lookback_months": lookup_months,
                }
                if entity is not None:
                    options["entity"] = entity
                band = molit_transactions.price_band_for_apartment(name, **options)
            except Exception:
                band = None
            if not band:
                continue
            selected_band = band
            selected_region = lookup_region
            selected_lookback_months = lookup_months
            break
        if selected_band:
            break

    if not selected_band:
        return None

    min_price = float(
        selected_band.get("currentEstimateMinPriceEok")
        or selected_band.get("minPriceEok")
        or 0
    )
    mid_price = float(
        selected_band.get("currentEstimateMidPriceEok")
        or selected_band.get("midPriceEok")
        or 0
    )
    max_price = float(
        selected_band.get("currentEstimateMaxPriceEok")
        or selected_band.get("maxPriceEok")
        or 0
    )
    if not (min_price and mid_price and max_price):
        return None

    try:
        options = {
            "region": selected_region,
            "area_label": selected_area,
            "lookback_months": selected_lookback_months,
        }
        if entity is not None:
            options["entity"] = entity
        transactions = molit_transactions.transactions_for_apartment(name, **options)
    except Exception:
        transactions = []
    latest_date = str(selected_band.get("latestDealDate") or "")
    try:
        latest_age_days = max(
            0,
            (datetime.date.today() - datetime.date.fromisoformat(latest_date)).days,
        )
    except ValueError:
        latest_age_days = 0
    sample_count = int(
        selected_band.get("currentEstimateSampleCount")
        or selected_band.get("transactionCount")
        or len(transactions)
        or 0
    )
    confidence = "보통" if sample_count >= 10 else "낮음"
    adjusted_transactions = [
        {
            "dealDate": row.get("dealDate"),
            "originalPriceEok": row.get("dealAmountEok"),
            "adjustedPriceEok": row.get("dealAmountEok"),
            "exclusiveArea": row.get("exclusiveArea"),
            "floor": row.get("floor"),
            "basePeriod": str(row.get("dealDate") or "")[:7].replace("-", ""),
            "baseIndex": None,
            "factor": 1.0,
            "apartment": row.get("apartment"),
            "legalDong": row.get("legalDong"),
            "jibun": row.get("jibun"),
            "adjustment": (
                "국토부 분양권·입주권 실거래 원가격"
                if transaction_kind == molit_transactions.TRANSACTION_KIND_PRESALE
                else "국토부 실거래 원가격"
            ),
        }
        for row in transactions
        if row.get("dealDate") and float(row.get("dealAmountEok") or 0) > 0
    ]
    regional_index = None
    if include_chart:
        try:
            regional_scope = " ".join(filter(None, ((entity or {}).get("province"), (entity or {}).get("district"))))
            regional_index = _regional_index_for_apartment(
                name, regional_scope or selected_region or region, selected_lookback_months,
            )
        except Exception:
            # A comparison-index outage must not discard verified apartment prices.
            regional_index = None
    market = {"adjustedTransactions": adjusted_transactions, "index": {}}
    _apply_regional_index_history(market, regional_index)
    transaction_scope = selected_band.get("transactionScope")
    scope_label = str((transaction_scope or {}).get("label") or "").strip()
    area_basis = (
        f"전용 {selected_area}㎡ 최근 거래 기준"
        if selected_area
        else "단지 전체 평형 거래 기준"
    )
    if scope_label:
        area_basis = f"{scope_label} · {area_basis}"
    return {
        "estimate": {
            "minPriceEok": round(min(min_price, max_price), 2),
            "midPriceEok": round(mid_price, 2),
            "maxPriceEok": round(max(min_price, max_price), 2),
            "confidence": confidence,
            "sampleCount": sample_count,
            "trimmedCount": int(selected_band.get("currentEstimateTrimmedCount") or 0),
            "latestTradeDate": latest_date,
            "latestTradeAgeDays": latest_age_days,
            "method": selected_band.get("currentEstimateMethod")
            or "최근 국토부 실거래 가격대",
            "source": "molit",
            "transactionKind": transaction_kind,
        },
        "latestTrade": {
            "dealDate": latest_date,
            "dealAmountEok": selected_band.get("latestDealPriceEok"),
            "exclusiveArea": selected_band.get("latestDealExclusiveArea"),
            "floor": selected_band.get("latestDealFloor"),
        },
        "previousTrade": (
            {
                "dealDate": transactions[1].get("dealDate"),
                "dealAmountEok": transactions[1].get("dealAmountEok"),
                "exclusiveArea": transactions[1].get("exclusiveArea"),
                "floor": transactions[1].get("floor"),
            }
            if len(transactions) > 1
            else {}
        ),
        "comparisonTrade": ({
            "dealDate": selected_band.get("comparisonDealDate"),
            "dealAmountEok": selected_band.get("comparisonDealPriceEok"),
        } if selected_band.get("comparisonDealPriceEok") else {}),
        "comparisonSkippedOutlierCount": int(
            selected_band.get("comparisonDealSkippedOutlierCount") or 0
        ),
        **market,
        "areaBasis": area_basis,
        "lookbackMonths": selected_lookback_months,
        "transactionKind": transaction_kind,
        "identity": molit_transactions._entity_cache_identity(entity),
        "transactionAddressCorrection": selected_band.get("transactionAddressCorrection"),
        "transactionScope": transaction_scope,
        "naverMarketReference": _naver_market_reference_for_entity(entity),
        "naverListingReference": _naver_listing_reference_for_entity(entity),
    }


def _merge_exact_transactions_with_index(exact_payload, index_payload, name=""):
    """Keep the exact MOLIT trade set and add only the regional R-ONE index."""
    if not isinstance(exact_payload, dict):
        return exact_payload
    regional_index = _regional_index_from_rone_payload(index_payload, name)
    if not regional_index:
        return exact_payload
    return _apply_regional_index_history(exact_payload, regional_index)


def _apartment_affordability(arguments):
    name = str(arguments.get("name") or "").strip()
    region = str(arguments.get("region") or "").strip()
    legal_dong = str(arguments.get("legal_dong") or arguments.get("legalDong") or "").strip()
    jibun = str(arguments.get("jibun") or "").strip()
    area = str(arguments.get("area") or "").strip()
    months = arguments.get("months") or 24
    include_chart = arguments.get("include_chart") is not False
    chart_options = {} if include_chart else {"include_chart": False}
    if len(name) < 2 or len(region) < 2:
        return {"error": "단지명과 지역을 확인해 주세요."}, 400

    raw_profile = arguments.get("profile")
    profile_arguments = raw_profile if isinstance(raw_profile, dict) else {}
    common_candidate_arguments = {
        "name": name,
        "region": region,
        "legal_dong": legal_dong,
        "jibun": jibun,
        "apartment_id": arguments.get("apartment_id") or arguments.get("apartmentId") or "",
        "kapt_code": arguments.get("kapt_code") or arguments.get("kaptCode") or "",
        "complex_no": arguments.get("complex_no") or arguments.get("complexNo") or "",
        "search_region": arguments.get("search_region") or region,
        "area": area,
        "budget": arguments.get("budget") or 0,
        "purpose": arguments.get("purpose") or "",
        "priority": arguments.get("priority") or "",
        "commute": arguments.get("commute") or "",
        "move_timing": arguments.get("move_timing") or "",
        "price_strategy": arguments.get("price_strategy") or "stretch",
        "min_area": arguments.get("min_area") or 0,
        # 이 엔드포인트는 사용자가 이미 고른 정확한 단지를 분석한다.
        # 후보 탐색용 세대수·연식 조건으로 단지를 다시 탈락시키면 canonical
        # candidate와 그 안의 대장 비교 시그널만 비게 된다.
        "min_households": 0,
        "max_building_age": 0,
        "home_ownership": profile_arguments.get("home_ownership") or "unknown",
        "first_time": profile_arguments.get("first_time") or False,
        "cash_eok": profile_arguments.get("cash_eok") or 0,
        "annual_income": profile_arguments.get("annual_income") or 0,
        "monthly_debt_payment": profile_arguments.get("monthly_debt_payment") or 0,
        "co_borrower": profile_arguments.get("co_borrower") or False,
        "spouse_annual_income": profile_arguments.get("spouse_annual_income") or 0,
        "spouse_monthly_debt_payment": profile_arguments.get("spouse_monthly_debt_payment") or 0,
        "mortgage_rate": profile_arguments.get("mortgage_rate") or 0,
        "loan_term_years": profile_arguments.get("loan_term_years") or 30,
        "purchase_cost_rate": profile_arguments.get("purchase_cost_rate") or 0,
        "mortgage_rate_type": profile_arguments.get("mortgage_rate_type") or "",
    }
    try:
        common_candidate = budget_candidates.apartment_candidate_result(
            **common_candidate_arguments
        )
    except Exception:
        common_candidate = None
    requested_ids = {
        "apartmentId": str(arguments.get("apartment_id") or arguments.get("apartmentId") or "").strip(),
        "kaptCode": str(arguments.get("kapt_code") or arguments.get("kaptCode") or "").strip(),
        "complexNo": str(arguments.get("complex_no") or arguments.get("complexNo") or "").strip(),
    }
    market_entity = budget_candidates._price_lookup_entity({
        **(common_candidate or {}),
        "name": name, "region": region,
        "legalDong": legal_dong or (common_candidate or {}).get("legalDong", ""),
        "jibun": jibun or (common_candidate or {}).get("jibun", ""),
        **{key: value for key, value in requested_ids.items() if value},
    })
    strict_identity = bool(legal_dong or jibun or any(requested_ids.values())
                           or len(budget_candidates._find_entities(name, region)) > 1)
    if strict_identity and market_entity is None:
        return {
            "state": "unavailable",
            "priceStatus": "identity_unverified",
            "error": "선택한 단지의 주소를 확인하지 못했어요. 다시 조회해 주세요.",
            "candidate": common_candidate,
            "profileComplete": False,
        }, 200

    effective_area = area
    area_fallback = False
    minimum_area = policy_evaluator._float(arguments.get("min_area")) if not area else 0
    if minimum_area:
        try:
            area_options, _ = _molit_area_options_with_fallback(
                name, region, months, entity=market_entity,
            )
        except Exception:
            area_options = None
        if area_options is None:
            return {
                "state": "unavailable",
                "error": "선택한 전용면적의 실거래를 확인하지 못했어요. 잠시 후 다시 시도해 주세요.",
                "candidate": common_candidate,
                "profileComplete": False,
            }, 200
        available_areas = sorted(
            policy_evaluator._float(option.get("value"))
            for option in area_options
            if isinstance(option, dict)
            and policy_evaluator._float(option.get("value")) > 0
        )
        if not available_areas:
            # A report with verified complex identity can show site information without an area selection.
            renewal_id = requested_ids["apartmentId"]
            if not renewal_id or not market_entity or str(market_entity.get("apartmentId")) != renewal_id:
                renewal_id = None
            elif not (apartment_development.special_zone(market_entity, datetime.date.today()) or {}).get("projectType"):
                import station_site_overlap
                if not station_site_overlap.for_apartment(market_entity).get("exitReference"):
                    renewal_id = None
            return {
                "state": "unavailable", "priceStatus": "no_trade_area",
                "renewalReportId": renewal_id,
                "error": "이 단지에서 자동 선택할 수 있는 전용면적 실거래가 없어요.",
                "candidate": common_candidate,
                "candidateResultSchemaVersion": (
                    (common_candidate or {}).get("resultSchemaVersion")
                    or budget_candidates.CANDIDATE_RESULT_SCHEMA_VERSION
                ),
                "selectedArea": "",
                "profileComplete": False,
            }, 200
        resolved_area = min(
            available_areas,
            key=lambda value: (abs(value - minimum_area), value),
        )
        area_fallback = abs(resolved_area - minimum_area) > 0.01
        effective_area = molit_transactions.area_value(resolved_area)
        try:
            resolved_candidate = budget_candidates.apartment_candidate_result(
                **{
                    **common_candidate_arguments,
                    "area": effective_area,
                    "min_area": 0,
                }
            )
            if resolved_candidate:
                common_candidate = resolved_candidate
        except Exception:
            pass
    elif not area:
        # 면적을 고르지 않으면 59㎡·84㎡처럼 조건이 다른 평형이 한 가격에 섞이므로
        # 기본 면적을 하나 정한다. 면적 목록을 못 얻으면 전체 평형 기준을 유지한다.
        try:
            area_options, _ = _molit_area_options_with_fallback(
                name, region, months, entity=market_entity,
            )
        except Exception:
            area_options = []
        default_area = _default_area_option(area_options)
        if default_area:
            effective_area = default_area
            try:
                resolved_candidate = budget_candidates.apartment_candidate_result(
                    **{
                        **common_candidate_arguments,
                        "area": effective_area,
                        "min_area": 0,
                    }
                )
                if resolved_candidate:
                    common_candidate = resolved_candidate
            except Exception:
                pass

    transaction_kind = molit_transactions.transaction_kind_for_apartment(name, region)
    exact_payload = None
    if not include_chart and market_entity is not None:
        exact_payload = _molit_affordability_estimate(
            name, region, effective_area, months, entity=market_entity, **chart_options,
        )
    if not include_chart and (exact_payload or strict_identity):
        estimate_payload, estimate_status = {}, 404
    elif transaction_kind == molit_transactions.TRANSACTION_KIND_PRESALE:
        estimate_payload, estimate_status = {"error": "분양권·입주권 전용 실거래 조회"}, 404
    else:
        try:
            estimate_payload, estimate_status = rone_estimates.estimate(
                name, region, area=effective_area, months=months, include_details=True,
            )
        except Exception:
            estimate_payload, estimate_status = {"error": "가격 비교 자료를 불러오지 못했어요."}, 503
    # 카드 가격과 차트의 단지선은 반드시 같은 법정동·지번의 국토부
    # 거래 집합을 사용한다. R-ONE 응답에서는 지역 지수만 결합한다.
    if market_entity is not None:
        if include_chart:
            exact_payload = _molit_affordability_estimate(
                name, region, effective_area, months, entity=market_entity,
            )
        if exact_payload:
            if estimate_status == 200 and isinstance(estimate_payload, dict):
                exact_payload = _merge_exact_transactions_with_index(
                    exact_payload, estimate_payload, name,
                )
            if include_chart and not isinstance(exact_payload.get("index"), dict):
                try:
                    regional_scope = " ".join(filter(None, (market_entity.get("province"), market_entity.get("district"))))
                    regional_index = _regional_index_for_apartment(name, regional_scope or region, months)
                except Exception:
                    regional_index = None
                if regional_index:
                    exact_payload = _apply_regional_index_history(
                        exact_payload,
                        regional_index,
                    )
            estimate_payload, estimate_status = exact_payload, 200
        elif strict_identity:
            estimate_payload, estimate_status = {
                "error": "해당 법정동·지번의 동일 면적 실거래를 확인하지 못했어요."
            }, 404
    estimate = estimate_payload.get("estimate") if isinstance(estimate_payload, dict) else None
    if estimate_status != 200 or not isinstance(estimate, dict):
        fallback_payload = exact_payload or _molit_affordability_estimate(
            name, region, effective_area, months, entity=market_entity,
        )
        if fallback_payload:
            estimate_payload = fallback_payload
            estimate = fallback_payload["estimate"]
        elif not strict_identity and common_candidate and (
            common_candidate.get("estimatedMinPriceEok")
            or common_candidate.get("currentEstimateMinPriceEok")
            or common_candidate.get("minPriceEok")
        ):
            estimate_payload = {
                "estimate": {},
                "latestTrade": {},
                "adjustedTransactions": [],
                "index": {},
            }
            estimate = estimate_payload["estimate"]
        else:
            message = (
                estimate_payload.get("error")
                if isinstance(estimate_payload, dict)
                else None
            )
            price_status = "no_verified_trades"
            unavailable_candidate = common_candidate
            if strict_identity and not molit_transactions.last_error(transaction_kind):
                stale_months = _molit_lookup_windows(months)[-1]
                message = (
                    f"최근 {stale_months}개월 동안 이 단지와 일치하는 "
                    "국토부 실거래가 없어요."
                )
                price_status = "no_recent_official_trades"
                if common_candidate:
                    unavailable_candidate = {
                        **common_candidate,
                        "priceIdentityVerified": True,
                        "locationScore": {"status": "insufficient", "score": None,
                                          "scoreFormulaVersion": location_scores.SCORE_FORMULA_VERSION,
                                          "parts": (common_candidate.get("locationScore") or {}).get("parts", [])},
                        "priceSource": "molit_no_recent_trade",
                        "marketDataStatus": "no_recent_trade",
                        "sourceNote": (
                            f"국토부 실거래가 최근 {stale_months}개월 조회 · "
                            "같은 단지 거래 없음"
                        ),
                    }
            return {
                "state": "unavailable",
                "error": message or "현재 가격을 추정할 거래 자료가 부족해요.",
                "candidate": unavailable_candidate,
                # 거래가 없는 신축은 공식 실거래와 네이버 매물 호가를 함께
                # 보내되, 화면에서 서로 다른 값으로 표시한다.
                "naverMarketReference": _naver_market_reference_for_entity(market_entity or {}),
                "naverListingReference": _naver_listing_reference_for_entity(market_entity or {}),
                "selectedArea": effective_area,
                "priceStatus": price_status,
                "profileComplete": False,
            }, 200

    latest_trade = estimate_payload.get("latestTrade")
    if not isinstance(latest_trade, dict):
        latest_trade = {}
    transactions = estimate_payload.get("adjustedTransactions")
    transactions = transactions if isinstance(transactions, list) else []
    market = {
        "adjustedTransactions": transactions,
        "index": estimate_payload.get("index") if isinstance(estimate_payload.get("index"), dict) else {},
    } if include_chart else {
        # The area picker can still fall back to confirmed areas and trade counts.
        "areaTransactions": [
            {"exclusiveArea": row.get("exclusiveArea"), "dealDate": row.get("dealDate")}
            for row in transactions if isinstance(row, dict)
        ],
    }
    response = {
        "state": "ready",
        "priceStatus": "available",
        "transactionAddressCorrection": estimate_payload.get("transactionAddressCorrection"),
        "estimate": {
            "minPriceEok": estimate.get("minPriceEok"),
            "midPriceEok": estimate.get("midPriceEok"),
            "maxPriceEok": estimate.get("maxPriceEok"),
            "confidence": estimate.get("confidence"),
            "sampleCount": estimate.get("sampleCount"),
            "latestTradeDate": estimate.get("latestTradeDate"),
            "latestTradeAgeDays": estimate.get("latestTradeAgeDays"),
            "method": estimate.get("method"),
            "source": estimate.get("source") or "rone",
            "transactionKind": (
                estimate.get("transactionKind")
                or estimate_payload.get("transactionKind")
                or transaction_kind
            ),
        },
        "latestTrade": {
            key: latest_trade.get(key)
            for key in ("dealDate", "dealAmountEok", "exclusiveArea", "floor")
        },
        "market": market,
        "areaBasis": (
            (
                estimate_payload.get("areaBasis")
                or f"전용 {effective_area}㎡ 거래 기준"
            )
            if effective_area
            else "단지 전체 평형 거래 기준"
        ),
        "transactionScope": estimate_payload.get("transactionScope"),
        "naverMarketReference": estimate_payload.get("naverMarketReference"),
        "naverListingReference": estimate_payload.get("naverListingReference"),
        "selectedArea": effective_area,
        "sourceRevision": shared_data.data_revision(),
        "resolvedArea": effective_area,
        "tradeAreaScope": molit_transactions.area_scope(effective_area),
        "areaFallback": area_fallback,
        "requestedMinArea": minimum_area or None,
        "transactionKind": (
            estimate_payload.get("transactionKind")
            or estimate.get("transactionKind")
            or transaction_kind
        ),
        "tradeLookbackMonths": estimate_payload.get("lookbackMonths") or months,
        "profileComplete": False,
    }

    if common_candidate:
        common_candidate["tradeAreaScope"] = response["tradeAreaScope"]
        canonical_min = (
            common_candidate.get("estimatedMinPriceEok")
            or common_candidate.get("currentEstimateMinPriceEok")
            or common_candidate.get("recentMinPriceEok")
            or common_candidate.get("minPriceEok")
        )
        canonical_mid = (
            common_candidate.get("estimatedMidPriceEok")
            or common_candidate.get("currentEstimateMidPriceEok")
            or common_candidate.get("recentMedianPriceEok")
            or common_candidate.get("midPriceEok")
        )
        canonical_max = (
            common_candidate.get("estimatedMaxPriceEok")
            or common_candidate.get("currentEstimateMaxPriceEok")
            or common_candidate.get("recentMaxPriceEok")
            or common_candidate.get("maxPriceEok")
        )
        if canonical_min and canonical_mid and canonical_max:
            response["estimate"].update({
                "minPriceEok": canonical_min,
                "midPriceEok": canonical_mid,
                "maxPriceEok": canonical_max,
                "confidence": (
                    common_candidate.get("estimatedPriceConfidence")
                    or common_candidate.get("dataConfidence")
                    or response["estimate"].get("confidence")
                ),
                "sampleCount": (
                    common_candidate.get("currentEstimateSampleCount")
                    or common_candidate.get("transactionCount")
                    or 0
                ),
                "latestTradeDate": common_candidate.get("latestDealDate") or "",
                "latestTradeAgeDays": budget_candidates._deal_age_days(
                    common_candidate.get("latestDealDate")
                ),
                "method": (
                    common_candidate.get("currentEstimateMethod")
                    or "공통 후보 파이프라인 최근 실거래 가격대"
                ),
                "source": common_candidate.get("priceSource") or "molit",
            })
        if common_candidate.get("latestDealPriceEok"):
            response["latestTrade"] = {
                "dealDate": common_candidate.get("latestDealDate") or "",
                "dealAmountEok": common_candidate.get("latestDealPriceEok"),
                "exclusiveArea": common_candidate.get("latestDealExclusiveArea"),
                "floor": common_candidate.get("latestDealFloor") or "",
            }
        response["candidate"] = common_candidate
        response["candidateResultSchemaVersion"] = (
            common_candidate.get("resultSchemaVersion")
            or budget_candidates.CANDIDATE_RESULT_SCHEMA_VERSION
        )
        response["areaBasis"] = (
            f"{common_candidate.get('displayAreaLabel')} 최근 거래 기준"
            if common_candidate.get("displayAreaLabel")
            else response["areaBasis"]
        )
        response["transactionScope"] = (
            common_candidate.get("transactionScope")
            or response.get("transactionScope")
        )

    scope_label = str((response.get("transactionScope") or {}).get("label") or "").strip()
    if scope_label and scope_label not in response["areaBasis"]:
        response["areaBasis"] = f"{scope_label} · {response['areaBasis']}"

    if not isinstance(raw_profile, dict):
        return response, 200

    home_ownership = str(raw_profile.get("home_ownership") or "").strip()
    first_time = str(raw_profile.get("first_time", "")).strip().lower()
    cash_eok = raw_profile.get("cash_eok")
    annual_income = raw_profile.get("annual_income")
    mortgage_rate = raw_profile.get("mortgage_rate")
    co_borrower = str(raw_profile.get("co_borrower") or "false").strip().lower()
    spouse_income = raw_profile.get("spouse_annual_income")
    profile_complete = (
        home_ownership in policy_evaluator.HOME_OWNERSHIP_LABELS
        and home_ownership != "unknown"
        and first_time in {"true", "false"}
        and policy_evaluator._float(cash_eok) > 0
        and policy_evaluator._float(annual_income) > 0
        and policy_evaluator._float(mortgage_rate) > 0
        and (
            co_borrower not in {"1", "true", "yes", "on"}
            or policy_evaluator._float(spouse_income) > 0
        )
    )
    if not profile_complete:
        return response, 200

    if common_candidate:
        profile = budget_candidates._candidate_policy_context(
            arguments.get("budget") or 0.01,
            arguments.get("search_region") or region,
            home_ownership=home_ownership,
            first_time=first_time,
            cash_eok=cash_eok,
            annual_income=annual_income,
            monthly_debt_payment=raw_profile.get("monthly_debt_payment"),
            co_borrower=co_borrower,
            spouse_annual_income=spouse_income,
            spouse_monthly_debt_payment=raw_profile.get("spouse_monthly_debt_payment"),
            mortgage_rate=mortgage_rate,
            loan_term_years=raw_profile.get("loan_term_years") or 30,
            purchase_cost_rate=raw_profile.get("purchase_cost_rate") or 0,
            mortgage_rate_type=raw_profile.get("mortgage_rate_type") or "",
        )["profile"]
        response["profileComplete"] = True
        response["profile"] = {
            "cashEok": profile["cashEok"],
            "homeOwnershipLabel": profile["homeOwnershipLabel"],
            "combinedIncomeManwon": profile["combinedIncomeManwon"],
        }
        response["policyImpact"] = common_candidate.get("policyImpact")
        return response, 200

    profile = policy_evaluator.user_profile(
        home_ownership=home_ownership,
        first_time=first_time,
        cash_eok=cash_eok,
        annual_income=annual_income,
        monthly_debt_payment=raw_profile.get("monthly_debt_payment"),
        co_borrower=co_borrower,
        spouse_annual_income=spouse_income,
        spouse_monthly_debt_payment=raw_profile.get("spouse_monthly_debt_payment"),
        mortgage_rate=mortgage_rate,
        loan_term_years=raw_profile.get("loan_term_years") or 30,
        purchase_cost_rate=raw_profile.get("purchase_cost_rate") or 0,
        mortgage_rate_type=raw_profile.get("mortgage_rate_type") or "",
    )
    policy_transactions = [
        {
            "dealDate": row.get("dealDate"),
            "dealAmountEok": (
                row.get("originalPriceEok")
                or row.get("dealAmountEok")
                or row.get("priceEok")
            ),
        }
        for row in transactions
        if isinstance(row, dict)
    ]
    recent_trade_stats = molit_transactions.quarter_trade_stats(policy_transactions)
    candidate = {
        "name": name,
        "region": region,
        "minPriceEok": estimate.get("minPriceEok"),
        "midPriceEok": estimate.get("midPriceEok"),
        "maxPriceEok": estimate.get("maxPriceEok"),
        "latestDealPriceEok": latest_trade.get("dealAmountEok"),
        **recent_trade_stats,
    }
    try:
        entity = budget_candidates._find_entity(name, region)
    except Exception:
        entity = None
    response["profileComplete"] = True
    response["profile"] = {
        "cashEok": profile["cashEok"],
        "homeOwnershipLabel": profile["homeOwnershipLabel"],
        "combinedIncomeManwon": profile["combinedIncomeManwon"],
    }
    response["policyImpact"] = policy_evaluator.evaluate_candidate(
        candidate,
        entity=entity,
        profile=profile,
    )
    return response, 200


def _listing_review(arguments):
    """같은 단지 가격 파이프라인으로 특정 매물 검토 리포트를 만든다."""
    affordability, status = _apartment_affordability({
        **arguments,
        "area": arguments.get("area") or "",
        "months": arguments.get("months") or 24,
    })
    if status >= 400:
        return affordability, status
    if affordability.get("state") != "ready":
        return {
            "error": affordability.get("error")
            or "현재 매물가격을 비교할 실거래 자료가 부족해요.",
        }, 422
    try:
        review = listing_review.build_review(arguments, affordability)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    payload = {"review": review}
    owner_token = str(arguments.get("owner_token") or "").strip()
    if owner_token:
        try:
            payload["saved"] = report_store.save(review, owner_token)
        except ValueError as exc:
            return {"error": str(exc)}, 400
    return payload, 200


def _asking_price_financing(arguments):
    """네이버 등에서 확인한 매물가를 현재 구매력 조건으로 다시 계산한다."""
    region = str(arguments.get("region") or "").strip()
    asking_price = policy_evaluator._float(arguments.get("asking_price_eok"))
    raw_profile = arguments.get("profile")
    if len(region) < 2:
        return {"error": "단지 지역을 확인해 주세요."}, 400
    if asking_price <= 0:
        return {"error": "확인한 매물가를 입력해 주세요."}, 400
    if not isinstance(raw_profile, dict):
        return {"error": "먼저 구매력 조건을 입력해 주세요."}, 400

    home_ownership = str(raw_profile.get("home_ownership") or "").strip()
    first_time = str(raw_profile.get("first_time", "")).strip().lower()
    co_borrower = str(raw_profile.get("co_borrower") or "false").strip().lower()
    spouse_income = raw_profile.get("spouse_annual_income")
    profile_complete = (
        home_ownership in policy_evaluator.HOME_OWNERSHIP_LABELS
        and home_ownership != "unknown"
        and first_time in {"true", "false"}
        and policy_evaluator._float(raw_profile.get("cash_eok")) > 0
        and policy_evaluator._float(raw_profile.get("annual_income")) > 0
        and policy_evaluator._float(raw_profile.get("mortgage_rate")) > 0
        and (
            co_borrower not in {"1", "true", "yes", "on"}
            or policy_evaluator._float(spouse_income) > 0
        )
    )
    if not profile_complete:
        return {"error": "먼저 구매력 조건을 완성해 주세요."}, 400

    profile = policy_evaluator.user_profile(
        home_ownership=home_ownership,
        first_time=first_time,
        cash_eok=raw_profile.get("cash_eok"),
        annual_income=raw_profile.get("annual_income"),
        monthly_debt_payment=raw_profile.get("monthly_debt_payment"),
        co_borrower=co_borrower,
        spouse_annual_income=spouse_income,
        spouse_monthly_debt_payment=raw_profile.get("spouse_monthly_debt_payment"),
        mortgage_rate=raw_profile.get("mortgage_rate"),
        loan_term_years=raw_profile.get("loan_term_years") or 30,
        purchase_cost_rate=raw_profile.get("purchase_cost_rate") or 0,
        mortgage_rate_type=raw_profile.get("mortgage_rate_type") or "",
    )
    impact = policy_evaluator.evaluate_candidate(
        {"region": region, "midPriceEok": asking_price},
        profile=profile,
    )
    return {
        "askingPriceEok": round(asking_price, 2),
        "requiredCashEok": impact.get("requiredCashEok"),
        "cashGapEok": impact.get("cashGapEok"),
        "estimatedLoanLimitEok": impact.get("estimatedLoanLimitEok"),
        "purchaseCostEok": impact.get("purchaseCostEok"),
    }, 200


def _trim_budget_jobs_locked():
    if len(BUDGET_JOBS) <= BUDGET_MAX_JOBS:
        return
    ordered = sorted(BUDGET_JOBS.items(), key=lambda item: item[1].get("startedAt", 0))
    for job_id, _job in ordered[:len(BUDGET_JOBS) - BUDGET_MAX_JOBS]:
        BUDGET_JOBS.pop(job_id, None)


def _optional_naver_rows(payload):
    return [
        row
        for row in _budget_payload_rows(payload)
        if row.get("name")
        and row.get("naverPropertyQuery")
        and row.get("naverLinkKind") not in {"complex", "unresolved"}
    ]


def _run_budget_optional_links(cache_key, payload):
    try:
        rows = _optional_naver_rows(payload)
        if rows:
            # 표시명과 순위는 핵심 결과에서 확정한다. 백그라운드 보강은
            # 네이버 단지 번호와 링크만 추가해 이미 본 리스트를 바꾸지 않는다.
            naver_complex.attach_links(rows, update_display_name=False)
        payload.update({
            "optionalEnrichmentPending": False,
            "optionalEnrichmentStage": "complete",
        })
    except Exception:
        # 선택 보강 실패가 핵심 결과의 완료 상태를 되돌리거나 영원히
        # 진행 중으로 보이게 하지 않는다. 다음 검색에서는 다시 시도할 수 있다.
        payload.update({
            "optionalEnrichmentPending": False,
            "optionalEnrichmentStage": "error",
        })
    try:
        with BUDGET_CACHE_LOCK:
            _write_budget_cache(cache_key, payload)
    except Exception:
        pass
    finally:
        with BUDGET_OPTIONAL_LINK_KEYS_LOCK:
            BUDGET_OPTIONAL_LINK_KEYS.discard(cache_key)


def _schedule_budget_optional_links(cache_key, payload):
    rows = _optional_naver_rows(payload)
    if not rows:
        payload.update({
            "optionalEnrichmentPending": False,
            "optionalEnrichmentStage": "complete",
        })
        return False
    with BUDGET_OPTIONAL_LINK_KEYS_LOCK:
        if cache_key in BUDGET_OPTIONAL_LINK_KEYS:
            payload.update({
                "optionalEnrichmentPending": True,
                "optionalEnrichmentStage": "naver_links",
                "optionalEnrichmentId": cache_key,
            })
            return True
        BUDGET_OPTIONAL_LINK_KEYS.add(cache_key)
    payload.update({
        "optionalEnrichmentPending": True,
        "optionalEnrichmentStage": "naver_links",
        "optionalEnrichmentId": cache_key,
    })
    # 핵심 결과 캐시에도 선택 보강 상태를 먼저 기록한다. 링크 작업이
    # 끝나기 전 같은 검색이 들어와도 중복 작업을 만들지 않고, 완료 캐시를
    # 보강 중인 이전 상태로 덮어쓰는 경쟁도 막는다.
    with BUDGET_CACHE_LOCK:
        _write_budget_cache(cache_key, payload)
    optional_payload = copy.deepcopy(payload)
    threading.Thread(
        target=_run_budget_optional_links,
        args=(cache_key, optional_payload),
        daemon=True,
    ).start()
    return True


def _budget_optional_link_snapshot(cache_key):
    if not re.fullmatch(r"[0-9a-f]{64}", str(cache_key or "")):
        return None
    with BUDGET_CACHE_LOCK:
        cached = _read_budget_cache(cache_key)
    if not cached:
        return None
    payload, _saved_at = cached
    links = []
    for row in _budget_payload_rows(payload):
        if row.get("naverLinkKind") != "complex" or not row.get("naverComplexNo"):
            continue
        links.append({
            **{field: row.get(field) or "" for field in (*apartment_identity.ID_FIELDS, "legalDong", "jibun")},
            "name": row.get("name"),
            "region": row.get("region"),
            "areaLabel": row.get("areaLabel"),
            "displayAreaLabel": row.get("displayAreaLabel"),
            "naverComplexNo": row.get("naverComplexNo"),
            "naverComplexName": row.get("naverComplexName"),
            "naverPropertyUrl": row.get("naverPropertyUrl"),
            "naverDirectUrl": row.get("naverDirectUrl"),
            "naverPropertyQuery": row.get("naverPropertyQuery"),
            "naverLinkKind": "complex",
        })
    pending = bool(payload.get("optionalEnrichmentPending"))
    return {
        "done": not pending,
        "optionalEnrichmentPending": pending,
        "optionalEnrichmentStage": payload.get("optionalEnrichmentStage"),
        "links": links,
    }


def _update_budget_job_progress(job_id, stage, *, processed=None, total=None):
    progress = {
        "enrichmentStage": stage,
        "updatedAt": time.time(),
    }
    if processed is not None:
        progress["processedCount"] = max(0, int(processed or 0))
    if total is not None:
        progress["totalCount"] = max(0, int(total or 0))
    with BUDGET_JOBS_LOCK:
        job = BUDGET_JOBS.get(job_id)
        if job is not None and not job.get("done"):
            job["progress"] = progress


def _update_budget_job_verified_result(job_id, payload):
    verified = copy.deepcopy(payload)
    verified.update({
        "enrichmentPending": True,
        "enrichmentStage": "flow_score",
        "verifiedResultReady": True,
        "candidateScoreDataReady": False,
    })
    with BUDGET_JOBS_LOCK:
        job = BUDGET_JOBS.get(job_id)
        if job is None or job.get("done"):
            return
        job["verifiedResult"] = verified
        BUDGET_JOBS_CHANGED.notify_all()
        job["progress"] = {
            "enrichmentStage": "flow_score",
            "processedCount": 0,
            "totalCount": len(_budget_payload_rows(verified)),
            "updatedAt": time.time(),
        }


def _budget_preview_payload(candidate_arguments):
    preview = budget_candidates.budget_candidates(
        **{**candidate_arguments, "fast_mode": True, "defer_report_data": True, "preview_mode": True}
    )
    if preview.get("error"):
        return None
    verified_rows = [
        row for row in preview.get("candidates", [])
        if budget_candidates._has_verified_price(row)
        and budget_candidates._price_in_purchase_range(
            budget_candidates._candidate_display_price(row), preview.get("budgetEok") or 0
        )
    ]
    if not verified_rows:
        return None
    preview["candidates"] = verified_rows
    preview["policyExcludedCandidates"] = [
        row for row in preview.get("policyExcludedCandidates", [])
        if budget_candidates._has_verified_price(row)
        and budget_candidates._price_in_purchase_range(
            budget_candidates._candidate_display_price(row), preview.get("budgetEok") or 0
        )
    ]
    preview.update({
        "initialStage": False,
        "preliminaryResult": True,
        "verifiedResultReady": True,
        "candidateScoreDataReady": False,
        "enrichmentPending": True,
        "enrichmentStage": "transaction_fetch",
        "totalMatchedCount": len(verified_rows),
    })
    return preview


def _run_budget_enrichment(job_id, cache_key, candidate_arguments, preview_enabled=True):
    try:
        # A small locally priced list can be shown while the full calculation runs.
        # Only the completed result is written to the normal result cache.
        try:
            preview = _budget_preview_payload(candidate_arguments) if preview_enabled else None
            if preview:
                with BUDGET_JOBS_LOCK:
                    job = BUDGET_JOBS.get(job_id)
                    if job is not None and not job.get("done"):
                        job["previewResult"] = preview
        except Exception:
            pass
        _update_budget_job_progress(job_id, "candidate_filter")
        progress_arguments = dict(candidate_arguments)
        progress_arguments["progress_callback"] = (
            lambda stage, processed=None, total=None: _update_budget_job_progress(
                job_id,
                stage,
                processed=processed,
                total=total,
            )
        )
        progress_arguments["verified_result_callback"] = (
            lambda payload: _update_budget_job_verified_result(job_id, payload)
        )
        payload = _load_budget_payload(cache_key, progress_arguments)
        failed = bool(payload.get("error")) or int(payload.get("status") or 200) >= 400
        payload.update({
            "enrichmentPending": False,
            "enrichmentStage": "error" if failed else "complete",
            "verifiedResultReady": not failed,
            "candidateScoreDataReady": not failed,
        })
        if not failed:
            _schedule_budget_optional_links(cache_key, payload)
    except Exception as exc:
        with BUDGET_JOBS_LOCK:
            verified = (BUDGET_JOBS.get(job_id) or {}).get("verifiedResult")
        if verified:
            payload = copy.deepcopy(verified)
            payload.update({
                "done": True,
                "enrichmentPending": False,
                "enrichmentStage": "score_error",
                "candidateScoreDataReady": False,
                "error": "후보 가격과 순서는 확인했지만 종합 점수를 끝까지 계산하지 못했어요. 잠시 후 다시 검색해 주세요.",
            })
        else:
            print(f"[부동산 서버] 예산 후보 작업 오류: {type(exc).__name__}")
            payload = {
                "done": True,
                "enrichmentPending": False,
                "enrichmentStage": "error",
                "error": "후보를 계산하지 못했어요. 잠시 후 다시 검색해 주세요.",
            }
    with BUDGET_JOBS_LOCK:
        job = BUDGET_JOBS.get(job_id)
        if not job:
            return
        job["done"] = True
        job["result"] = payload
        job["finishedAt"] = time.time()
        BUDGET_JOBS_CHANGED.notify_all()


def _budget_job_snapshot(job_id, *, include_verified=False, wait=False):
    with BUDGET_JOBS_CHANGED:
        job = BUDGET_JOBS.get(job_id)
        if wait and job:
            # Release the job lock while waiting. Wake the browser as soon as
            # prices or final scores arrive, without repeatedly sending the list.
            BUDGET_JOBS_CHANGED.wait_for(
                lambda: job.get("done") or (include_verified and job.get("verifiedResult")), timeout=.6,
            )
        if not job:
            return None
        if not job.get("done"):
            elapsed = time.time() - float(job.get("startedAt") or 0)
            # 보강 스레드는 계속 돌고 있으므로 소프트 타임아웃에는 작업을
            # 끝내지 않고 '오래 걸리는 중' 신호만 보낸다. 콜드 캐시 지역에서
            # 가격 없는 1차 결과가 최종으로 굳는 문제를 막는다.
            if elapsed >= BUDGET_JOB_HARD_TIMEOUT_SECONDS:
                verified = job.get("verifiedResult")
                payload = copy.deepcopy(verified or job.get("initial") or {})
                payload.update({
                    "done": True,
                    "enrichmentPending": False,
                    "enrichmentStage": "timeout",
                    "candidateScoreDataReady": False,
                    "error": (
                        "후보 가격과 순서는 확인했지만 종합 점수 계산이 오래 걸리고 있어요. 잠시 후 다시 검색해 주세요."
                        if verified
                        else "최신 실거래 확인이 오래 걸리고 있어요. 잠시 후 다시 검색해 주세요."
                    ),
                })
                job["done"] = True
                job["result"] = payload
                job["finishedAt"] = time.time()
                return payload
            progress = dict(job.get("progress") or {})
            if not progress:
                progress = {"enrichmentStage": "transaction_fetch"}
            if elapsed >= BUDGET_JOB_TIMEOUT_SECONDS:
                progress["slow"] = True
            snapshot = {
                "done": False,
                "enrichmentPending": True,
                "enrichmentStage": progress.get("enrichmentStage") or "transaction_fetch",
                "processedCount": progress.get("processedCount"),
                "totalCount": progress.get("totalCount"),
                "slow": bool(progress.get("slow")),
                "elapsedSeconds": int(max(0, elapsed)),
                "verifiedResultReady": bool(job.get("verifiedResult") or job.get("previewResult")),
            }
            if include_verified and (job.get("verifiedResult") or (include_verified != "full" and job.get("previewResult"))):
                snapshot["verifiedResult"] = copy.deepcopy(job.get("verifiedResult") or job["previewResult"])
            return snapshot
        payload = copy.deepcopy(job.get("result") or {})
        payload["done"] = True
        return payload


def _start_staged_budget_payload(cache_key, candidate_arguments, *, preview=True):
    # 목록용 점수와 거래를 먼저 확정한다. 리포트는 단지별 요청에서 읽는다.
    candidate_arguments = {**candidate_arguments, "defer_report_data": True}
    cached = _cached_budget_payload(cache_key)
    if cached:
        return cached

    configured = molit_transactions.configured()
    with BUDGET_JOBS_LOCK:
        for job_id, job in BUDGET_JOBS.items():
            if job.get("cacheKey") != cache_key:
                continue
            if job.get("done") and job.get("result"):
                result = job["result"]
                # 실패한 작업을 재검색에서도 계속 돌려주면 점수를 다시 계산할 수 없다.
                if result.get("error") or result.get("candidateScoreDataReady") is False:
                    continue
                payload = copy.deepcopy(result)
                payload.update({"done": True, "enrichmentPending": False})
                return payload
            available = job.get("verifiedResult") or (job.get("previewResult") if preview else None) or job.get("initial") or {}
            initial = copy.deepcopy(available)
            initial.update({
                "enrichmentJobId": job_id,
                "enrichmentPending": True,
                "enrichmentStage": (
                    "flow_score"
                    if job.get("verifiedResult")
                    else (job.get("progress") or {}).get("enrichmentStage", "candidate_filter")
                ),
            })
            return initial
        if configured:
            if sum(not job["done"] for job in BUDGET_JOBS.values()) >= config.BUDGET_MAX_CONCURRENT_JOBS:
                return {"error": "검색 요청이 많아요. 잠시 후 다시 눌러 주세요.", "status": 429}
            # The browser never displays candidates until price verification finishes.
            # Enqueue the real search once instead of calculating a hidden, duplicate list.
            job_id = uuid.uuid4().hex[:12]
            initial = {
                "candidates": [],
                "initialStage": True,
                "verifiedResultReady": False,
                "candidateScoreDataReady": False,
                "enrichmentPending": True,
                "enrichmentStage": "candidate_filter",
                "enrichmentJobId": job_id,
            }
            BUDGET_JOBS[job_id] = {
                "cacheKey": cache_key,
                "startedAt": time.time(),
                "done": False,
                "initial": initial,
                "verifiedResult": None,
                "result": None,
                "progress": {"enrichmentStage": "candidate_filter"},
            }
            _trim_budget_jobs_locked()

    if not configured:
        initial_arguments = {**candidate_arguments, "fast_mode": True}
        initial = budget_candidates.budget_candidates(**initial_arguments)
        if initial.get("error") or int(initial.get("status") or 200) >= 400:
            initial.update({"enrichmentPending": False, "enrichmentStage": "error"})
            return initial
        _attach_market_snapshots(initial)
        _refresh_snapshot_policy_impacts(initial, candidate_arguments)
        initial = copy.deepcopy(initial)
        momentum_signals.attach_signals(
            _budget_payload_rows(initial),
            include_leader_context=False,
        )
        initial.update({
            "enrichmentPending": False,
            "enrichmentStage": "complete",
        })
        return initial

    thread = threading.Thread(
        target=_run_budget_enrichment,
        args=(job_id, cache_key, candidate_arguments, preview),
        daemon=True,
    )
    thread.start()
    return dict(initial)


def _prewarm_budget_transaction_cache_loop():
    """서버가 켜져 있는 동안 실거래 월 캐시를 주기적으로 데운다.

    최근 월 캐시 TTL(12시간)이 지나면 다음 검색자가 국토부 API 수백 건을
    실시간으로 받느라 1~2분씩 기다려야 했다. TTL보다 짧은 주기로 미리
    갱신해 사용자 검색이 항상 캐시 위에서 돌게 한다. 같은 파일을 덮어쓰므로
    캐시가 늘어나지는 않는다.
    """
    while True:
        _prewarm_budget_transaction_cache()
        time.sleep(max(600.0, config.BUDGET_PREWARM_INTERVAL_SECONDS))


def _prewarm_budget_transaction_cache():
    if not config.BUDGET_PREWARM_ENABLED or not molit_transactions.configured():
        return
    if config.BUDGET_PREWARM_DELAY_SECONDS > 0:
        time.sleep(config.BUDGET_PREWARM_DELAY_SECONDS)
    BUDGET_PREWARM_STATE.update({"running": True, "done": False})
    try:
        source_rows, _exact = molit_transactions._source_row_index()
        region_keys = {
            real_estate_search.compact(value)
            for value in config.BUDGET_PREWARM_REGIONS
            if real_estate_search.compact(value)
        }
        # 색인은 '성남분당구'처럼 구 단위 표기라 '성남시' 같은 시 단위 설정은
        # 접두어('성남')로도 매칭한다.
        prefix_keys = {
            key[:-1]
            for key in region_keys
            if key.endswith("시") and len(key) >= 3
        }

        def _region_matches(value):
            key = real_estate_search.compact(value)
            if not key:
                return False
            if key in region_keys:
                return True
            return any(key.startswith(prefix) for prefix in prefix_keys)

        lawd_codes = {
            code
            for row in source_rows
            for code in molit_transactions.related_lawd_codes(molit_transactions._row_lawd_cd(row))
            if any(
                _region_matches(value)
                for value in (
                    row.get("시도", ""),
                    row.get("자치구", ""),
                    row.get("시군구", ""),
                    row.get("일반구", ""),
                )
            )
        }
        months = molit_transactions._deal_months(max(1, config.BUDGET_PREWARM_MONTHS))
        pairs = {(code, month) for code in lawd_codes if code for month in months}
        BUDGET_PREWARM_STATE["pairCount"] = len(pairs)
        molit_transactions.prefetch_months(
            pairs,
            max_workers=max(1, config.BUDGET_PREWARM_MAX_WORKERS),
        )
    finally:
        BUDGET_PREWARM_STATE.update({
            "running": False,
            "done": True,
            "finishedAt": time.time(),
        })


class SearchServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _index_age_seconds(index):
    updated_at = index.get("updatedAt")
    if not updated_at:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(updated_at)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=real_estate_search.KST)
    return max(0, (datetime.datetime.now(real_estate_search.KST) - parsed).total_seconds())


def _snapshot(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return None
        payload = copy.deepcopy(job["result"])
    payload["opinions"].sort(key=real_estate_search.opinion_sort_key)
    for opinion in payload["opinions"]:
        opinion.pop("_order", None)
    return payload


def _trim_jobs():
    if len(JOBS) <= MAX_JOBS:
        return
    old_ids = sorted(JOBS, key=lambda key: JOBS[key].get("startedAt", 0))[:len(JOBS) - MAX_JOBS]
    for old_id in old_ids:
        JOBS.pop(old_id, None)


def _run_search_job(job_id, query, videos):
    with JOBS_LOCK:
        result = JOBS[job_id]["result"]
        result["currentStatus"] = "관련 영상을 고르는 중이에요."

    if not videos:
        with JOBS_LOCK:
            result = JOBS[job_id]["result"]
            result["done"] = True
            result["running"] = False
            result["currentStatus"] = "최근 영상에서 관련 언급을 찾지 못했어요."
        return

    for video in videos:
        with JOBS_LOCK:
            result = JOBS[job_id]["result"]
            generate = result["analyzedVideos"] < config.SEARCH_MAX_ANALYZED_VIDEOS
            result["currentChannel"] = video.get("channel", "")
            result["currentStatus"] = (
                f"{video.get('channel', '')} 의견을 분석 중이에요."
                if generate else f"{video.get('channel', '')} 캐시를 확인 중이에요."
            )
        try:
            if generate:
                opinion_result, cached = real_estate_search.analyze_match(video, query)
            else:
                opinion_result, cached = real_estate_search.cached_match(video, query)
                if not cached:
                    with JOBS_LOCK:
                        JOBS[job_id]["result"]["processedVideos"] += 1
                    continue
            opinion = real_estate_search.opinion_from_result(video, opinion_result, cached)
            with JOBS_LOCK:
                result = JOBS[job_id]["result"]
                if generate:
                    result["analyzedVideos"] += 1
                real_estate_search.add_opinion(result, opinion)
                result["processedVideos"] += 1
        except Exception as exc:
            print(f"[부동산 서버] 영상 분석 오류({video.get('channel', '')}): {exc!r}")
            with JOBS_LOCK:
                result = JOBS[job_id]["result"]
                result["errors"].append(f"{video.get('channel', '')}: 분석을 마치지 못했어요.")
                result["processedVideos"] += 1

    with JOBS_LOCK:
        result = JOBS[job_id]["result"]
        result["done"] = True
        result["running"] = False
        result["currentChannel"] = ""
        result["currentStatus"] = "분석이 끝났어요."


def _wait_for_first_update(job_id, timeout_seconds=1.0):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with JOBS_LOCK:
            result = JOBS.get(job_id, {}).get("result")
            if not result:
                return
            if result.get("opinions") or result.get("processedVideos") or result.get("done"):
                return
        time.sleep(0.05)


def _lookback_months(params):
    try:
        months = int(params.get("months", [""])[0])
    except (TypeError, ValueError):
        months = config.SEARCH_LOOKBACK_MONTHS
    return months if months in {3, 6, 12} else config.SEARCH_LOOKBACK_MONTHS


def start_search_job(query, lookback_months=None):
    lookback_months = lookback_months or config.SEARCH_LOOKBACK_MONTHS
    videos, stats = real_estate_search.find_videos_with_stats(query, lookback_months=lookback_months)
    job_id = uuid.uuid4().hex[:12]
    result = real_estate_search.base_search_result(query, videos, stats, lookback_months=lookback_months)
    result.update({
        "jobId": job_id,
        "done": False,
        "running": True,
        "currentChannel": "",
        "currentStatus": "검색을 시작했어요.",
    })
    with JOBS_LOCK:
        JOBS[job_id] = {"startedAt": time.time(), "result": result}
        _trim_jobs()
    thread = threading.Thread(target=_run_search_job, args=(job_id, query, videos), daemon=True)
    thread.start()
    _wait_for_first_update(job_id)
    return _snapshot(job_id)


class Handler(BaseHTTPRequestHandler):
    FINANCE_POST_ROUTES = {
        "/api/purchase-power": "_purchase_power",
        "/api/budget-candidates": "_budget_candidates",
    }

    def _security_source(self):
        peer = self.client_address[0] if self.client_address else ""
        return request_audit.request_source(
            peer, getattr(self, "headers", None), _is_trusted_proxy_ip(peer)
        )

    def log_request(self, code="-", size="-"):
        if PUBLIC_REQUEST_AUDIT:
            REQUEST_AUDIT.record(self.command, getattr(self, "path", ""), code, self._security_source())
        else:
            method = self.command if self.command in {"GET", "POST", "HEAD", "OPTIONS"} else "other"
            print(f"[부동산 서버] method={method} status={code}")

    def _limit_unmatched_requests(self):
        if not PUBLIC_REQUEST_AUDIT:
            return False
        retry_after = REQUEST_AUDIT.unknown_request(self._security_source())
        if not retry_after:
            return False
        self._json(
            {"error": "요청이 잠시 많아요. 잠시 뒤에 다시 시도해 주세요."},
            429,
            {"Retry-After": retry_after},
        )
        return True

    def log_message(self, fmt, *args):
        # The parser can include the raw request line in its error messages.
        pass

    def end_headers(self):
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        super().end_headers()

    def _accepts_gzip(self):
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _json(self, payload, status=200, extra_headers=None):
        if isinstance(payload, dict) and shared_data.read_only():
            payload = {**payload, "sharedData": {**shared_data.status(),
                                                  "dataRevision": shared_data.data_revision()}}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        compressed = False
        if status not in {204, 304} and len(body) >= 1024 and self._accepts_gzip():
            body = gzip.compress(body, compresslevel=5)
            compressed = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(body)

    def _apply_rate_limit(self, parsed):
        allowed, retry_after = _rate_limit_check(_client_ip(self), parsed.path)
        if allowed:
            return True
        self._json(
            {"error": f"요청이 잠시 많아요. 약 {retry_after}초 뒤에 다시 눌러 주세요."},
            429,
            {"Retry-After": retry_after},
        )
        return False

    def _static_payload(self, path, mime):
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        with _STATIC_FILE_CACHE_LOCK:
            cached = _STATIC_FILE_CACHE.get(key)
            if cached is not None:
                _STATIC_FILE_CACHE.move_to_end(key)
                return cached
        raw = path.read_bytes()
        etag = f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        compressible = (
            mime.startswith("text/")
            or mime in {"application/javascript", "text/javascript", "application/json", "image/svg+xml"}
        )
        gz = gzip.compress(raw, compresslevel=5) if compressible and len(raw) >= 512 else None
        entry = (etag, raw, gz)
        with _STATIC_FILE_CACHE_LOCK:
            _STATIC_FILE_CACHE[key] = entry
            _STATIC_FILE_CACHE.move_to_end(key)
            while len(_STATIC_FILE_CACHE) > _STATIC_FILE_CACHE_MAX:
                _STATIC_FILE_CACHE.popitem(last=False)
        return entry

    def _file(self, path, cache_control="no-cache"):
        if not path.exists() or not path.is_file():
            self.send_error(404)
            return
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        etag, raw, gz = self._static_payload(path, mime)
        if_none_match = (self.headers.get("If-None-Match") or "").strip()
        if if_none_match and (
            if_none_match == "*"
            or any(tag.strip().lstrip("W/") == etag.lstrip("W/") for tag in if_none_match.split(","))
        ):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            if gz is not None:
                self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        use_gzip = gz is not None and self._accepts_gzip()
        body = gz if use_gzip else raw
        self.send_response(200)
        self.send_header("Content-Type", f"{mime}; charset=utf-8" if mime.startswith("text/") else mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        if gz is not None:
            self.send_header("Vary", "Accept-Encoding")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            origin_host = (urlparse(origin).hostname or "").lower()
            request_host = (urlparse(f"//{self.headers.get('Host') or ''}").hostname or "").lower()
            if not origin_host or (request_host and origin_host != request_host):
                self._json({"error": "허용되지 않은 요청 출처예요."}, 403)
                return
        _observe_source_revision()
        parsed = urlparse(self.path)
        if not self._apply_rate_limit(parsed):
            return
        report_share_match = re.fullmatch(
            r"/api/reports/([a-f0-9-]{16,64})/share",
            parsed.path,
        )
        if parsed.path not in {
            "/api/apartment-affordability",
            "/api/apartment-catalysts",
            "/api/apartment-location-score",
            "/api/asking-price-financing",
            "/api/listing-review",
            "/api/admin/apartment-leaders/recalculate",
            "/api/admin/apartment-station-distances/refresh",
        } and parsed.path not in self.FINANCE_POST_ROUTES and not report_share_match:
            if not self._limit_unmatched_requests():
                self._json({"error": "지원하지 않는 요청이에요."}, 404)
            return
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
            if content_length > 65536:
                self.close_connection = True
                self._json({"error": "요청 내용이 너무 커요."}, 413)
                return
            if content_length <= 0:
                raise ValueError("missing request body")
            arguments = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (TypeError, ValueError, UnicodeDecodeError):
            self._json({"error": "요청 내용을 확인해 주세요."}, 400)
            return
        if not isinstance(arguments, dict):
            self._json({"error": "요청 내용을 확인해 주세요."}, 400)
            return
        finance_handler = self.FINANCE_POST_ROUTES.get(parsed.path)
        if finance_handler:
            if parsed.query or any(
                not isinstance(value, (str, int, float, bool)) and value is not None
                for value in arguments.values()
            ):
                self._json({"error": "요청 내용을 확인해 주세요."}, 400)
                return
            params = {
                key: ["" if value is None else str(value)]
                for key, value in arguments.items()
            }
            getattr(self, finance_handler)(params)
            return
        if report_share_match:
            try:
                saved = report_store.create_share(
                    report_share_match.group(1),
                    arguments.get("owner_token"),
                )
            except PermissionError as exc:
                self._json({"error": str(exc)}, 403)
                return
            if not saved:
                self._json({"error": "저장된 리포트를 찾지 못했어요."}, 404)
                return
            self._json({"saved": saved})
            return
        if parsed.path in {
            "/api/admin/apartment-leaders/recalculate",
            "/api/admin/apartment-station-distances/refresh",
        }:
            supplied_token = (
                self.headers.get("X-Admin-Token", "").strip()
                or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            )
            local_only = HOST in {"127.0.0.1", "localhost", "::1"}
            if not _admin_token_configured() and (not local_only or os.environ.get("ZIPPICK_PUBLIC_DEPLOYMENT") == "1"):
                self._json({"error": "운영 환경의 재계산 인증 토큰이 설정되지 않았어요."}, 503)
                return
            if _admin_token_configured() and not _admin_token_authorized(supplied_token):
                self._json({"error": "재계산 권한을 확인해 주세요."}, 401)
                return
            if PUBLIC_REQUEST_AUDIT:
                route = request_audit.route_label(self.path)
                source = REQUEST_AUDIT.source_label(self._security_source())
                print(f"security_admin=authorized route={route} source={source}")
            sido = str(arguments.get("sido") or "").strip()
            sigungu = str(arguments.get("sigungu") or "").strip()
            if not sido or not sigungu:
                self._json({"error": "시·도와 시·군·구를 입력해 주세요."}, 400)
                return
            if parsed.path == "/api/admin/apartment-station-distances/refresh":
                try:
                    payload = kakao_station_distances.enrich_entities(
                        kakao_station_distances.entities_for_region(sido, sigungu),
                        force=bool(arguments.get("force")),
                        retry_unavailable=bool(arguments.get("retryUnavailable")),
                        limit=arguments.get("limit"),
                        workers=arguments.get("workers"),
                        dry_run=bool(arguments.get("dryRun")),
                    )
                except kakao_station_distances.KakaoLocalError as exc:
                    self._json(_public_error(str(exc)), 503)
                    return
                except (TypeError, ValueError) as exc:
                    self._json({"error": str(exc)}, 400)
                    return
                except Exception:
                    self._json({"error": "지하철 거리 데이터를 갱신하지 못했어요."}, 502)
                    return
                self._json({
                    **payload,
                    "region": {"sido": sido, "sigungu": sigungu},
                })
                return
            try:
                payload = apartment_leaders.get_leaders(
                    sido,
                    sigungu,
                    area_bucket_value=str(
                        arguments.get("areaBucket")
                        or apartment_leaders.DEFAULT_AREA_BUCKET
                    ),
                    reference_month=str(arguments.get("referenceMonth") or ""),
                    category=str(arguments.get("category") or apartment_leaders.DEFAULT_CATEGORY),
                    limit=arguments.get("limit") or 5,
                    force=True,
                    cache_only=bool(arguments.get("dryRun")),
                )
            except (TypeError, ValueError) as exc:
                self._json({"error": str(exc)}, 400)
                return
            except Exception:
                self._json({"error": "대장 순위를 다시 계산하지 못했어요."}, 502)
                return
            self._json(payload)
            return
        if parsed.path == "/api/apartment-catalysts":
            apartments = arguments.get("apartments")
            if not isinstance(apartments, list):
                self._json({"error": "단지 목록을 확인해 주세요."}, 400)
                return
            try:
                self._json(news_catalysts.catalysts_for_apartments(apartments))
            except Exception:
                _record_operation("externalDataFallbacks")
                self._json({"items": [], "error": "최신 소식 확인이 늦어지고 있어요."}, 200)
            return
        if parsed.path == "/api/apartment-location-score":
            payload, status = _apartment_location_score(arguments)
            self._json(payload, status)
            return
        if parsed.path == "/api/asking-price-financing":
            payload, status = _asking_price_financing(arguments)
            self._json(payload, status)
            return
        if parsed.path == "/api/listing-review":
            allowed, access_payload = paid_access.authorize()
            if not allowed:
                self._json(access_payload, 402)
                return
            payload, status = _listing_review(arguments)
            self._json(payload, status)
            return
        payload, status = _apartment_affordability(arguments)
        self._json(payload, status)

    def _purchase_power(self, params):
        raw = {key: values[0].strip() for key, values in params.items() if values}
        errors, cleaned = purchase_capacity.validate_purchase_inputs(raw)
        if errors:
            self._json({"error": errors[0], "errors": errors}, 400)
            return
        profile = policy_evaluator.user_profile(
            home_ownership=raw.get("home_ownership", "unknown"),
            first_time=raw.get("first_time", ""),
            cash_eok=raw.get("cash_eok", ""),
            annual_income=raw.get("annual_income", ""),
            monthly_debt_payment=raw.get("monthly_debt_payment", ""),
            co_borrower=raw.get("co_borrower", "false"),
            spouse_annual_income=raw.get("spouse_annual_income", ""),
            spouse_monthly_debt_payment=raw.get("spouse_monthly_debt_payment", ""),
            mortgage_rate=cleaned["mortgageRatePercent"] or policy_evaluator.load_policy_snapshot()["mortgageRateDefault"]["value"],
            loan_term_years=cleaned["loanTermYears"] or 30,
            purchase_cost_rate=raw.get("purchase_cost_rate", "") or "0",
            mortgage_rate_type=cleaned["rateType"] or "",
        )
        reviews = [
            policy_evaluator.purchase_power_review(
                profile,
                region_policy=region,
                loan_term_years=cleaned["loanTermYears"],
                reserve_cash_eok=cleaned["reserveCashEok"],
                rate_type=cleaned["rateType"],
            )
            for region in cleaned["regionPolicies"]
        ]
        # 후보 화면의 단일 최대 구매가는 선택 지역 모두에서 적용할 수 있는 금액이다.
        review = min(reviews, key=lambda row: row["budgetEok"] if row["maxPurchase"] else -1)
        review["selectedRegionCodes"] = [region["regionCode"] for region in cleaned["regionPolicies"]]
        review["usesLowestRegionalBudget"] = len({row["budgetEok"] for row in reviews}) > 1
        max_purchase = review["maxPurchase"]
        if not max_purchase:
            self._json({"error": "입력한 조건으로 최대 구매 가능 금액을 계산하지 못했어요."}, 400)
            return
        ceiling = review["budgetEok"]
        snapshot = policy_evaluator.summarize([], profile)
        snapshot["estimatedPurchaseCeilingEok"] = ceiling
        snapshot.update({
            "asOf": review["policyDate"],
            "purchaseRegion": review["region"],
            "dsrLoanLimitEok": review["dsrLoanLimitEok"],
            "loanTermYears": review["loanTermYears"],
            "stressRatePercent": review["stressRatePercent"],
            "mortgageRatePercent": review["mortgageRatePercent"],
            "estimatedLoanLimitEok": max_purchase["loanEok"],
            "appliedLoanEok": max_purchase["loanEok"],
            "purchasePowerConstraint": review["constraint"]["type"],
            "priceCapEok": max_purchase["absoluteLimitEok"],
            "purchaseCostRatePercent": review["purchaseCostRate"] * 100,
            "readyBudgetEok": review["readyBudgetEok"],
            "firstTimeAcquisitionTaxReliefEok": (review["costAdjusted"] or {}).get("firstTimeAcquisitionTaxReliefEok", 0),
        })
        self._json({"budgetEok": ceiling, "snapshot": snapshot, "review": review})
        return

    def _budget_candidates(self, params):
        _record_operation("budgetCandidateRequests")
        budget = params.get("budget", [""])[0].strip()
        region = params.get("region", [""])[0].strip()
        purpose = params.get("purpose", [""])[0].strip()
        priority = params.get("priority", [""])[0].strip()
        commute = params.get("commute", [""])[0].strip()
        move_timing = params.get("move_timing", [""])[0].strip()
        price_strategy = params.get("price_strategy", ["stretch"])[0].strip()
        min_area = params.get("min_area", [""])[0].strip()
        min_households = params.get("min_households", [""])[0].strip()
        max_building_age = params.get("max_building_age", [""])[0].strip()
        home_ownership = params.get("home_ownership", ["unknown"])[0].strip()
        first_time = params.get("first_time", ["false"])[0].strip()
        cash_eok = params.get("cash_eok", [""])[0].strip()
        annual_income = params.get("annual_income", [""])[0].strip()
        monthly_debt_payment = params.get("monthly_debt_payment", [""])[0].strip()
        co_borrower = params.get("co_borrower", ["false"])[0].strip()
        spouse_annual_income = params.get("spouse_annual_income", [""])[0].strip()
        spouse_monthly_debt_payment = params.get("spouse_monthly_debt_payment", [""])[0].strip()
        mortgage_rate = params.get("mortgage_rate", [""])[0].strip()
        loan_term_years = params.get("loan_term_years", ["30"])[0].strip()
        purchase_cost_rate = params.get("purchase_cost_rate", ["0"])[0].strip()
        mortgage_rate_type = params.get("rate_type", [""])[0].strip()
        all_matches = params.get("all_matches", ["false"])[0].strip()
        limit = params.get("limit", ["6"])[0].strip()
        try:
            limit = int(limit)
        except ValueError:
            limit = 3
        candidate_arguments = {
            "budget": budget,
            "region": region,
            "purpose": purpose,
            "priority": priority,
            "commute": commute,
            "move_timing": move_timing,
            "price_strategy": price_strategy,
            "min_area": min_area,
            "min_households": min_households,
            "max_building_age": max_building_age,
            "home_ownership": home_ownership,
            "first_time": first_time,
            "cash_eok": cash_eok,
            "annual_income": annual_income,
            "monthly_debt_payment": monthly_debt_payment,
            "co_borrower": co_borrower,
            "spouse_annual_income": spouse_annual_income,
            "spouse_monthly_debt_payment": spouse_monthly_debt_payment,
            "mortgage_rate": mortgage_rate,
            "loan_term_years": loan_term_years,
            "purchase_cost_rate": purchase_cost_rate,
            "mortgage_rate_type": mortgage_rate_type,
            "limit": max(1, min(limit, 12)),
            "all_matches": all_matches.lower() in {"1", "true", "yes", "on"},
        }
        staged = params.get("staged", ["false"])[0].strip().lower() in {"1", "true", "yes", "on"}
        if staged:
            candidate_arguments["defer_report_data"] = True
            budget_report_cache.prefer_interactive(10)
        # 상세 자료를 생략한 목록 캐시를 일반 전체 응답에 재사용하지 않는다.
        cache_key = _budget_cache_key(candidate_arguments)
        payload = (
            _start_staged_budget_payload(
                cache_key, candidate_arguments, preview=params.get("reports", [""])[0] not in {"full", "on_demand"},
            )
            if staged
            else _load_budget_payload(cache_key, candidate_arguments)
        )
        status = payload.pop("status", 200)
        if status >= 400 or payload.get("error"):
            _record_operation("budgetCandidateErrors")
        if payload.get("enrichmentStage") == "timeout":
            _record_operation("budgetCandidateTimeouts")
        if payload.get("livePriceError") or payload.get("enrichmentStage") in {"live_data_slow", "timeout"}:
            _record_operation("externalDataFallbacks")
        if staged:
            _stamp_budget_result_version(payload)
        self._json(payload, status)
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in self.FINANCE_POST_ROUTES:
            self._json({"error": "검색하려면 페이지를 새로고침해 주세요."}, 405, {"Allow": "POST"})
            return
        if parsed.path != "/api/map-config":
            _observe_source_revision()
        if not self._apply_rate_limit(parsed):
            return
        if parsed.path.startswith("/api/apartment-"):
            real_estate_search.presale_catalogue.refresh()
        if parsed.path == "/api/map-config":
            # Map credentials do not depend on the transaction caches.
            self._json({
                "provider": "kakao",
                "configured": bool(config.KAKAO_MAP_JAVASCRIPT_KEY),
                "appKey": config.KAKAO_MAP_JAVASCRIPT_KEY,
                "fallbackConfigured": kakao_station_distances.configured(),
            })
            return
        params = parse_qs(parsed.query)
        report_match = re.fullmatch(r"/api/reports/([a-f0-9-]{16,64})", parsed.path)
        if report_match:
            try:
                report = report_store.get(
                    report_match.group(1),
                    owner_token=(
                        self.headers.get("X-Report-Owner-Token", "").strip()
                    ),
                    share_token=self.headers.get("X-Report-Share-Token", "").strip(),
                )
            except PermissionError as exc:
                self._json({"error": str(exc)}, 403)
                return
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            if not report:
                self._json({"error": "저장된 리포트를 찾지 못했어요."}, 404)
                return
            self._json({"review": report})
            return
        if parsed.path == "/api/reports":
            owner_token = (
                self.headers.get("X-Report-Owner-Token", "").strip()
            )
            self._json({"reports": report_store.list_owned(owner_token)})
            return
        if parsed.path == "/api/paid-access/status":
            self._json(paid_access.status())
            return
        if parsed.path == "/api/report-map-image":
            try:
                body, mime = report_map_images.fetch_image(params.get("url", [""])[0])
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            except Exception:
                self._json({"error": "지도 이미지를 불러오지 못했어요."}, 502)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/market-flow":
            try:
                payload = market_flow.get_snapshot()
                self._json(payload, 202 if payload.get("pending") else 200)
            except ValueError as exc:
                self._json({"error": str(exc)}, 422)
            except Exception:
                _record_operation("externalDataFallbacks")
                self._json({"error": "실거래 흐름을 불러오지 못했어요. 잠시 후 다시 시도해 주세요."}, 502)
            return
        if parsed.path == "/api/map-geocode":
            address = " ".join((params.get("address", [""])[0] or "").split())[:180]
            if not address:
                self._json({"found": False, "error": "주소가 비어 있어요."}, 400)
                return
            with MAP_GEOCODE_LOCK:
                cached = MAP_GEOCODE_CACHE.get(address)
                if cached is not None:
                    MAP_GEOCODE_CACHE.move_to_end(address)
            if cached is not None:
                self._json({"found": bool(cached), "coordinates": cached})
                return
            try:
                coordinates = kakao_station_distances.geocode_address(address)
            except shared_data.SharedDataError as exc:
                self._json({"found": False, "error": str(exc)}, 503)
                return
            except kakao_station_distances.KakaoLocalError:
                _record_operation("externalDataFallbacks")
                self._json({"found": False, "error": "주소를 지도 좌표로 바꾸지 못했어요."}, 502)
                return
            with MAP_GEOCODE_LOCK:
                MAP_GEOCODE_CACHE[address] = coordinates
                MAP_GEOCODE_CACHE.move_to_end(address)
                while len(MAP_GEOCODE_CACHE) > MAP_GEOCODE_CACHE_MAX:
                    MAP_GEOCODE_CACHE.popitem(last=False)
            self._json({"found": bool(coordinates), "coordinates": coordinates})
            return
        if parsed.path == "/api/apartment-station-route":
            payload, status = _apartment_station_route({
                "name": params.get("name", [""])[0],
                "region": params.get("region", [""])[0],
                "legalDong": params.get("legal_dong", [""])[0],
                "jibun": params.get("jibun", [""])[0],
                "apartmentId": params.get("apartment_id", [""])[0],
                "kaptCode": params.get("kapt_code", [""])[0],
                "complexNo": params.get("complex_no", [""])[0],
            })
            self._json(payload, status)
            return
        if parsed.path == "/api/redevelopment-zones":
            self._json(_redevelopment_zones_payload(params))
            return
        if parsed.path == "/api/analytics-config":
            project_key = str(config.POSTHOG_PROJECT_KEY or "").strip()
            self._json({
                "provider": "posthog",
                "enabled": bool(project_key),
                "projectKey": project_key,
                "apiHost": str(config.POSTHOG_API_HOST or "https://us.i.posthog.com").strip(),
                "personProfiles": str(config.POSTHOG_PERSON_PROFILES or "identified_only").strip(),
            })
            return
        if parsed.path == "/api/budget-version":
            self._json({"version": _budget_cache_key({}), "sharedData": {
                **shared_data.status(), "dataRevision": shared_data.data_revision()}})
            return
        if parsed.path == "/api/status":
            index = real_estate_search.load_index()
            self._json({
                "ready": bool(index.get("videos")),
                "indexVersion": index.get("version"),
                "videoCount": len(index.get("videos", [])),
                "updatedAt": index.get("updatedAt"),
                "ageSeconds": _index_age_seconds(index),
                "lookbackDays": index.get("lookbackDays", config.SEARCH_LOOKBACK_DAYS),
                "readyChannels": len(config.ready_channels()),
                "fallbackEnabled": config.SEARCH_FALLBACK_ENABLED,
                "analysisProvider": config.ANALYSIS_PROVIDER.lower(),
                "molitConfigured": molit_transactions.configured(),
                "molitAvailable": molit_transactions.enabled(),
                "molitLastError": molit_transactions.last_error(),
                "newsCatalystConfigured": news_catalysts.configured(),
                "kakaoLocalConfigured": kakao_station_distances.configured(),
                "stationDistanceCache": kakao_station_distances.cache_stats(),
                "budgetPrewarm": dict(BUDGET_PREWARM_STATE),
                "reportPrewarm": budget_report_cache.state(),
                "sharedData": {**shared_data.status(), "dataRevision": shared_data.data_revision()},
                "residentProposals": resident_proposals.status(),
                "renewalNotices": renewal_notices.status(),
                "operations": _operation_snapshot(),
            })
            return
        if parsed.path == "/api/apartment-leader-regions":
            self._json({
                "regions": apartment_leaders.leader_regions(),
                "areaBuckets": [
                    {"id": key, "label": value["label"]}
                    for key, value in apartment_leaders.AREA_BUCKETS.items()
                ],
                "defaultAreaBucket": apartment_leaders.DEFAULT_AREA_BUCKET,
                "calculationVersion": apartment_leaders.CALCULATION_VERSION,
                "stationDistanceConfigured": kakao_station_distances.configured(),
                "stationDistanceCache": kakao_station_distances.cache_stats(),
            })
            return
        if parsed.path == "/api/apartment-leaders":
            sido = params.get("sido", [""])[0].strip()
            sigungu = params.get("sigungu", [""])[0].strip()
            area_bucket = (
                params.get("areaBucket", params.get("area_bucket", [apartment_leaders.DEFAULT_AREA_BUCKET]))[0].strip()
            )
            reference_month = params.get("referenceMonth", params.get("reference_month", [""]))[0].strip()
            category = params.get("category", [apartment_leaders.DEFAULT_CATEGORY])[0].strip()
            try:
                limit = int(params.get("limit", ["5"])[0])
            except ValueError:
                limit = 5
            if not sido:
                self._json({"error": "시·도를 선택해 주세요."}, 400)
                return
            try:
                payload = apartment_leaders.get_leaders(
                    sido,
                    sigungu,
                    area_bucket_value=area_bucket,
                    reference_month=reference_month,
                    category=category,
                    limit=limit,
                )
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            except Exception:
                self._json({"error": "지역 대장 순위를 불러오지 못했어요."}, 502)
                return
            self._json(payload)
            return
        future_match = re.fullmatch(r"/api/apartments/([^/]+)/(future-transformation|living-area-map)", parsed.path)
        if future_match:
            apartment_id = unquote(future_match.group(1))
            entity = future_transformation.registry_entity(apartment_id)
            if not entity:
                registry_row = apartment_development.zone_only_entities().get(apartment_id)
                if registry_row:
                    import living_area
                    analysis = living_area.analyze(registry_row)
                    self._json(analysis if future_match.group(2) == 'future-transformation'
                               else living_area_map.map_context(registry_row, analysis))
                    return
            if not entity:
                self._json({"error": "선택한 단지를 찾지 못했어요."}, 404)
                return
            location = kakao_station_distances.cached_station(entity) or {}
            analysis = future_transformation.public_facts(future_transformation.analyze({**entity, **{
                key: location[key] for key in ("latitude", "longitude") if key in location
            }}, entity))
            if future_match.group(2) == 'living-area-map':
                self._json(living_area_map.map_context(entity, analysis))
            else:
                self._json(analysis)
            return
        detail_match = re.fullmatch(r"/api/apartments/([^/]+)/leader-score", parsed.path)
        if detail_match:
            sido = params.get("sido", [""])[0].strip()
            sigungu = params.get("sigungu", [""])[0].strip()
            area_bucket = params.get("areaBucket", [apartment_leaders.DEFAULT_AREA_BUCKET])[0].strip()
            reference_month = params.get("referenceMonth", [""])[0].strip()
            if not sido or not sigungu:
                self._json({"error": "시·도와 시·군·구를 선택해 주세요."}, 400)
                return
            try:
                payload = apartment_leaders.apartment_detail(
                    unquote(detail_match.group(1)),
                    sido,
                    sigungu,
                    area_bucket,
                    reference_month=reference_month,
                )
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            except Exception:
                self._json({"error": "단지 대장지수 상세를 불러오지 못했어요."}, 502)
                return
            if not payload:
                self._json({"error": "해당 단지의 대장지수 결과가 없어요."}, 404)
                return
            self._json(payload)
            return
        if parsed.path == "/api/chips":
            all_label = "요즘 많이 언급되는 지역·이슈"
            apartment_label = "지역 안에서 자주 언급된 단지"
            self._json({
                "label": all_label,
                "chips": real_estate_search.popular_chips(),
                "tabs": [
                    {
                        "id": "all",
                        "label": all_label,
                        "caption": f"최근 {config.POPULAR_CHIPS_LOOKBACK_DAYS}일 기준",
                        "chips": real_estate_search.popular_chips(),
                    },
                    {
                        "id": "apartments",
                        "label": apartment_label,
                        "caption": f"최근 {config.POPULAR_CHIPS_LOOKBACK_DAYS}일 기준",
                        "chips": real_estate_search.popular_chips(kind="apartments"),
                    },
                ],
            })
            return
        if parsed.path == "/api/suggest":
            query = params.get("q", [""])[0].strip()
            self._json({"suggestions": real_estate_search.suggest_entities(query)})
            return
        if parsed.path == "/api/region-apartments":
            region = params.get("region", [""])[0].strip()
            if len(region) < 2:
                self._json({"error": "지역을 두 글자 이상 입력해 주세요."}, 400)
                return
            region_scope = real_estate_search.region_query_scope(region)
            self._json({
                "region": region_scope,
                "parentRegion": real_estate_search._region_parent_city(region_scope) or region_scope,
                "label": f"{real_estate_search.region_display_name(region_scope)}에서 먼저 볼 아파트",
                "caption": "세대수 기준으로 후보를 좁혔어요. 아파트를 선택하면 의견과 근거 영상을 확인합니다.",
                "subdistricts": real_estate_search.region_subdistricts(region_scope),
                "apartments": real_estate_search.region_apartments(region),
            })
            return
        if parsed.path == "/api/purchase-power-config":
            policy_snapshot = policy_evaluator.load_policy_snapshot()
            self._json({
                "policyDate": policy_snapshot.get("policyDate") or policy_snapshot["asOf"],
                "mortgageRateDefault": policy_snapshot["mortgageRateDefault"],
                "purchaseCostRate": policy_snapshot["purchaseCostRate"],
                "defaultMortgageRateType": policy_snapshot.get("defaultMortgageRateType", "periodic"),
                "mortgageRateTypes": purchase_capacity.RATE_TYPE_LABELS,
                "creditScoreRateAdjustments": policy_snapshot.get("creditScoreRateAdjustments", []),
                "regions": purchase_capacity.purchase_region_groups(policy_snapshot),
                "districts": purchase_capacity.purchase_region_districts(policy_snapshot),
            })
            return
        if parsed.path == "/api/apartment-suggest":
            query = params.get("q", [""])[0].strip()
            region = params.get("region", [""])[0].strip()
            suggestions = real_estate_search.suggest_apartments(query, region=region)
            # 자동완성도 네이버에서 검수한 단지명과 직접 단지 링크를 즉시
            # 사용한다. 외부 검색을 기다리지 않아 시세 카드 진입이 흔들리지
            # 않는다.
            if suggestions:
                try:
                    naver_complex.attach_static_links(suggestions)
                except Exception:
                    pass
            resolve_naver = params.get("resolve_naver", ["false"])[0].strip().lower()
            if suggestions and resolve_naver in {"1", "true", "yes", "on"}:
                try:
                    naver_complex.attach_links(suggestions)
                except Exception:
                    pass
            suggestions.extend(apartment_development.zone_suggestions(query, region))
            self._json({"suggestions": suggestions})
            return
        if parsed.path == "/api/apartment-areas":
            name = params.get("name", [""])[0].strip()
            region = params.get("region", [""])[0].strip()
            legal_dong = params.get("legal_dong", [""])[0].strip()
            jibun = params.get("jibun", [""])[0].strip()
            months = params.get("months", ["24"])[0].strip()
            if len(name) < 2:
                self._json({"error": "단지명을 확인해 주세요."}, 400)
                return
            try:
                months = max(1, min(int(months), 60))
            except ValueError:
                months = 24
            entity = budget_candidates._price_lookup_entity({
                "name": name,
                "region": region,
                "legalDong": legal_dong,
                "jibun": jibun,
                "apartmentId": params.get("apartment_id", [""])[0].strip(),
                "kaptCode": params.get("kapt_code", [""])[0].strip(),
                "complexNo": params.get("complex_no", [""])[0].strip(),
            })
            if bool(legal_dong or jibun or any(params.get(key, [""])[0] for key in ("apartment_id", "kapt_code", "complex_no")) or len(budget_candidates._find_entities(name, region)) > 1) and entity is None:
                self._json({
                    "error": "법정동·지번으로 단지를 정확히 식별하지 못했습니다."
                }, 409)
                return
            try:
                areas, area_lookback_months = _molit_area_options_with_fallback(
                    name, region, months, entity=entity,
                )
            except Exception:
                # 조회 장애를 정상적인 '거래 없음'으로 응답하면 프런트 캐시에 빈
                # 목록이 남아 재검색해도 복구되지 않는다. 오류 응답으로 재시도를 허용한다.
                self._json({"error": "전용면적을 불러오지 못했어요. 잠시 후 다시 시도해 주세요."}, 502)
                return
            relative_price = None
            area_floors = {
                int(float(area.get("value") or 0))
                for area in areas
                if isinstance(area, dict) and area.get("value")
            }
            if months >= 24 and entity is not None and {59, 84} <= area_floors:
                try:
                    transactions = molit_transactions.transactions_for_apartment(
                        name, region=region, area_label="", lookback_months=24,
                        entity=entity,
                    )
                    relative_price = relative_area_prices.relative_area_price_signal(transactions)
                except Exception:
                    # 상대가격 비교 장애가 평형 선택 자체를 막지는 않는다.
                    pass
            self._json({
                "areas": areas,
                "lookbackMonths": area_lookback_months,
                "source": "국토부 실거래",
                "relativePrice": relative_price,
            })
            return
        if parsed.path == "/api/apartment-leader-context":
            name = params.get("name", [""])[0].strip()
            region = params.get("region", [""])[0].strip()
            legal_dong = params.get("legal_dong", [""])[0].strip()
            jibun = params.get("jibun", [""])[0].strip()
            if len(name) < 2 or len(region) < 2:
                self._json({"error": "단지명과 지역을 확인해 주세요."}, 400)
                return
            payload, status = _apartment_leader_context(
                name,
                region,
                legal_dong=legal_dong,
                jibun=jibun,
                identities={
                    "apartmentId": params.get("apartment_id", [""])[0].strip(),
                    "kaptCode": params.get("kapt_code", [""])[0].strip(),
                    "complexNo": params.get("complex_no", [""])[0].strip(),
                },
            )
            self._json(payload, status)
            return
        if parsed.path == "/api/apartment-reconstruction":
            apartment_id = params.get("apartment_id", [""])[0].strip()
            name = params.get("name", [""])[0].strip()
            region = params.get("region", [""])[0].strip()
            legal_dong = params.get("legal_dong", [""])[0].strip()
            jibun = params.get("jibun", [""])[0].strip()
            if not apartment_id and name and region:
                resolved = budget_candidates.resolve_apartment_identity(
                    name, region, legal_dong, jibun, allow_semantic=False)
                entity = resolved.get("entity")
                if (entity and not entity.get("apartmentId") and not entity.get("aggregate")
                        and entity.get("district") and entity.get("name") == name
                        and apartment_identity.region_matches(region, entity)
                        and (not legal_dong or entity.get("legalDong") == legal_dong)
                        and (not jibun or entity.get("jibun") == jibun)):
                    result = redevelopment_planning.with_planning(apartment_reconstruction.analyze(entity), entity)
                    self._json({"reconstructionConditions": result,
                                "reconstructionFunding": _reconstruction_funding({"reconstructionConditions": result}, entity)})
                    return
            matches = budget_candidates._find_entities(name, region, legal_dong, jibun) if apartment_id else []
            entity = next((e for e in matches if str(e.get("apartmentId")) == apartment_id
                           and not e.get("aggregate")), None)
            if not entity:
                self._json({"error": "단지 고유번호와 주소를 확인하지 못했어요."}, 404)
                return
            prefer_snapshot = params.get("prefer_snapshot", [""])[0] == "1"
            snapshot = reconstruction_refresh.ready_snapshot(entity) if prefer_snapshot else None
            result = redevelopment_planning.with_planning(
                snapshot if snapshot is not None else reconstruction_refresh.refresh(entity), entity)
            reconstruction_screening_jev.review_report(result)
            # The quick preview must use the same dated proof as the full report.
            import reconstruction_ai
            development = reconstruction_ai._development(entity, datetime.date.today())
            self._json({"reconstructionConditions": result, "ownDevelopment": development,
                        "reconstructionFunding": _reconstruction_funding({"reconstructionConditions": result}, entity),
                        "sharedData": reconstruction_refresh.shared_data.status()})
            return
        if parsed.path in ("/api/apartment-report", "/api/apartment-price-source"):
            name = params.get("name", [""])[0].strip()
            region = params.get("region", [""])[0].strip()
            legal_dong = params.get("legal_dong", [""])[0].strip()
            jibun = params.get("jibun", [""])[0].strip()
            identities = {
                "apartmentId": params.get("apartment_id", [""])[0].strip(),
                "kaptCode": params.get("kapt_code", [""])[0].strip(),
                "complexNo": params.get("complex_no", [""])[0].strip(),
            }
            target_households = policy_evaluator._float(params.get("households", ["0"])[0])
            target_price_eok = policy_evaluator._float(params.get("price_eok", ["0"])[0])
            area_label = params.get("area_label", [""])[0].strip()
            if len(name) < 2:
                self._json({"error": "단지명을 확인해 주세요."}, 400)
                return
            zone_only = apartment_development.zone_only_entities().get(identities["apartmentId"])
            if zone_only:
                if (name != zone_only["name"] or (region and region != zone_only["region"])
                        or (legal_dong and legal_dong != zone_only["legalDong"])
                        or (jibun and jibun != zone_only["jibun"])
                        or identities["kaptCode"] or identities["complexNo"]):
                    self._json({"error": "공식 자료의 단지와 주소가 맞지 않아요."}, 404)
                    return
                self._json(_zone_only_report(zone_only) if parsed.path == "/api/apartment-report"
                           else {"priceDataCollection": {"status": "unsupported_region"}})
                return
            matched = None
            if any(identities.values()) or legal_dong or jibun:
                resolution = budget_candidates.resolve_apartment_identity(
                    name,
                    region,
                    legal_dong,
                    jibun,
                    identities=identities,
                    allow_semantic=False,
                )
                matched = resolution.get("entity")
                if not matched:
                    status = 409 if resolution.get("status") == "ambiguous" else 404
                    self._json({"error": "공유한 단지를 정확히 찾지 못했어요."}, status)
                    return
            if not matched:
                matched = budget_candidates._find_entity(name, region, legal_dong, jibun)
            def exact_report_entity():
                return matched and not matched.get("aggregate") and (
                    any(identities.values()) or (legal_dong or jibun or region)
                    and budget_candidates.resolve_apartment_identity(
                        name, region, legal_dong, jibun, identities=identities,
                        allow_semantic=False).get("entity") == matched)

            if parsed.path == "/api/apartment-report" and params.get("renewal_only", [""])[0] == "1":
                if exact_report_entity():
                    self._json(_renewal_only_report(matched))
                else:
                    self._json({"error": "재건축 검토를 표시할 단지를 정확히 찾지 못했어요."}, 404)
                return
            collection = price_data_collection.request(
                matched, retry=params.get("retry", [""])[0] == "1")
            if parsed.path == "/api/apartment-price-source":
                self._json({"priceDataCollection": collection})
                return
            if collection.get("status") == "error" and exact_report_entity():
                self._json(_renewal_only_report(matched, collection))
                return
            if collection.get("status") == "error":
                self._json({"error": collection.get("message") or "실거래 원본을 불러오지 못했어요. 잠시 뒤 다시 불러와 주세요.",
                            "priceDataCollection": collection}, 503)
                return
            if collection.get("status") != "ready":
                self._json({"report": {"priceDataCollection": collection,
                                      "priceComparison": {"status": "loading"}}})
                return
            # Other requests can refresh the shared source during calculation.
            # Do not return a mixture of old and new versions as a finished report.
            budget_report = params.get("budget_report", [""])[0] == "1"
            include_trend = params.get("include_trend", ["1"])[0] != "0"
            if budget_report:
                budget_report_cache.prefer_interactive()
                # Reports prepared while a visitor reads the first page are
                # checked against the exact same source, parcel and area.
                key_row = {**identities, "name":name, "region":region, "legalDong":legal_dong,
                           "jibun":jibun, "areaLabel":area_label, "latestDealPriceEok":target_price_eok,
                           "households":target_households}
                cached = budget_report_cache.lookup(key_row, budget_report_cache.revision(),
                    collection["sourceRevision"], apartment_reconstruction.revision(include_parcels=False), _refresh_building_facts)
                if cached:
                    budget_report_cache.remember_building(cached["report"], collection["sourceRevision"], apartment_reconstruction.revision())
                    report = dict(cached["report"])
                    if not include_trend:
                        report.pop("reportTrend", None)
                    self._json({"report": report})
                    return
            payload = None
            for _attempt in range(2):
                start_revision = shared_data.data_revision()
                if budget_report:
                    building_model = apartment_reconstruction.revision()
                report_options = {} if include_trend else {"include_trend": False}
                payload = _apartment_report(name, region, target_households, target_price_eok, area_label, legal_dong, jibun, matched, **report_options)
                end_revision = shared_data.data_revision()
                if start_revision == end_revision:
                    collection["sourceRevision"] = end_revision
                    break
                _observe_source_revision()
            else:
                self._json({"report": {"priceDataCollection": {
                    "status": "collecting", "message": "새 실거래로 가격을 다시 계산하고 있어요."},
                    "priceComparison": {"status": "loading"}}})
                return
            if isinstance(payload.get("report"), dict):
                payload["report"]["priceDataCollection"] = collection
                if budget_report:
                    budget_report_cache.remember_building(payload["report"], end_revision, building_model)
            self._json(payload)
            return
        if parsed.path == "/api/apartment-last-deal":
            name = params.get("name", [""])[0].strip()
            region = params.get("region", [""])[0].strip()
            area_label = params.get("area_label", [""])[0].strip()
            if len(name) < 2:
                self._json({"error": "단지명을 확인해 주세요."}, 400)
                return
            if not molit_transactions.enabled():
                self._json({"lastDeal": None, "error": molit_transactions.last_error() or "공공데이터키가 설정되어 있지 않아요."})
                return
            try:
                last_deal = molit_transactions.latest_transaction_for_apartment(
                    name,
                    region=region,
                    area_label=area_label,
                    skip_months=config.MOLIT_TRANSACTION_LOOKBACK_MONTHS,
                )
            except Exception:
                _record_operation("externalDataFallbacks")
                last_deal = None
            self._json({"lastDeal": last_deal})
            return
        if parsed.path == "/api/rone-estimate":
            name = params.get("name", [""])[0].strip()
            region = params.get("region", [""])[0].strip()
            legal_dong = params.get("legal_dong", [""])[0].strip()
            jibun = params.get("jibun", [""])[0].strip()
            area = params.get("area", [""])[0].strip()
            months = params.get("months", ["12"])[0].strip()
            include_details = params.get("details", [""])[0].strip().lower() in {"1", "true", "yes"}
            entity = budget_candidates._price_lookup_entity({
                "name": name,
                "region": region,
                "legalDong": legal_dong,
                "jibun": jibun,
                "apartmentId": params.get("apartment_id", [""])[0].strip(),
                "kaptCode": params.get("kapt_code", [""])[0].strip(),
                "complexNo": params.get("complex_no", [""])[0].strip(),
            })
            strict_identity = bool(legal_dong or jibun or any(params.get(key, [""])[0] for key in ("apartment_id", "kapt_code", "complex_no")) or len(budget_candidates._find_entities(name, region)) > 1)
            if strict_identity and entity is None:
                self._json({
                    "error": "법정동·지번으로 단지를 정확히 식별하지 못해 차트를 표시하지 않습니다."
                }, 409)
                return
            if params.get("report_chart", [""])[0] == "1":
                row = {"name": name, "region": region, "apartmentId": (entity or {}).get("apartmentId"),
                       "tradeAreaScope": molit_transactions.area_scope(area)}
                trend = _report_price_trend(row, entity)
                index = {}
                if trend.get("adjustedTransactions"):
                    try:
                        regional_scope = " ".join(filter(None, (entity.get("province"), entity.get("district"))))
                        index = _regional_index_for_apartment(name, regional_scope or region, 24) or {}
                    except Exception:
                        logging.exception("Report regional index unavailable for %s", row["apartmentId"])
                self._json({"reportTrend": trend, "adjustedTransactions": trend.get("adjustedTransactions", []),
                            "index": index, "sourceRevision": shared_data.data_revision()})
                return
            transaction_kind = molit_transactions.transaction_kind_for_apartment(name, region)
            if transaction_kind == molit_transactions.TRANSACTION_KIND_PRESALE:
                payload, status = {"error": "분양권·입주권 전용 실거래 조회"}, 404
            else:
                payload, status = rone_estimates.estimate(
                    name,
                    region,
                    area=area,
                    months=months,
                    include_details=include_details,
                )
            # 차트의 단지 거래선은 카드와 같은 법정동·지번의 국토부 원거래만
            # 쓴다. R-ONE은 지역 흐름 지수로만 결합한다.
            exact_payload = _molit_affordability_estimate(
                name, region, area, months, entity=entity,
            )
            if exact_payload:
                if status == 200 and isinstance(payload, dict):
                    exact_payload = _merge_exact_transactions_with_index(
                        exact_payload, payload, name,
                    )
                payload, status = exact_payload, 200
            elif strict_identity:
                payload, status = {
                    "error": "해당 법정동·지번의 동일 면적 실거래를 확인하지 못했어요."
                }, 404
            elif status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("estimate"), dict):
                fallback_payload = _molit_affordability_estimate(
                    name, region, area, months,
                )
                if fallback_payload:
                    payload, status = fallback_payload, 200
            self._json(payload, status)
            return
        if parsed.path == "/api/budget-candidates/progress":
            job_id = params.get("id", [""])[0].strip()
            budget_report_cache.prefer_interactive()
            requested_verified = params.get("include_verified", ["false"])[0].strip().lower()
            include_verified = "full" if requested_verified == "full" else requested_verified in {"1", "true", "yes", "on"}
            payload = _budget_job_snapshot(
                job_id,
                include_verified=include_verified,
                wait=params.get("wait", [""])[0] == "1",
            )
            if not payload:
                self._json({"error": "후보 보강 작업을 찾지 못했어요."}, 404)
                return
            status = payload.pop("status", 200)
            _stamp_budget_result_version(payload)
            self._json(payload, status)
            return
        if parsed.path == "/api/budget-candidates/optional-progress":
            job_id = params.get("id", [""])[0].strip()
            payload = _budget_optional_link_snapshot(job_id)
            if not payload:
                self._json({"error": "선택 보강 작업을 찾지 못했어요."}, 404)
                return
            self._json(payload)
            return
        if parsed.path == "/api/search":
            query = params.get("q", [""])[0].strip()
            months = _lookback_months(params)
            if len(query) < 2:
                self._json({"error": "지역·단지·정책 키워드를 두 글자 이상 입력해 주세요."}, 400)
                return
            try:
                self._json(real_estate_search.search_real_estate(query, lookback_months=months))
            except Exception:
                self._json(_public_error(), 500)
            return
        if parsed.path == "/api/search/start":
            query = params.get("q", [""])[0].strip()
            months = _lookback_months(params)
            if len(query) < 2:
                self._json({"error": "지역·단지·정책 키워드를 두 글자 이상 입력해 주세요."}, 400)
                return
            try:
                self._json(start_search_job(query, lookback_months=months))
            except Exception:
                self._json(_public_error(), 500)
            return
        if parsed.path == "/api/search/progress":
            job_id = params.get("id", [""])[0].strip()
            payload = _snapshot(job_id)
            if not payload:
                self._json({"error": "검색 작업을 찾지 못했어요."}, 404)
                return
            self._json(payload)
            return
        if parsed.path.startswith("/assets/"):
            asset_name = unquote(parsed.path[len("/assets/"):])
            asset_path = (ASSETS_DIR / asset_name).resolve()
            try:
                asset_path.relative_to(ASSETS_DIR.resolve())
            except ValueError:
                self.send_error(404)
                return
            static_cache = (
                "public, max-age=3600"
                if asset_name.startswith(("vendor/", "fonts/")) or asset_name == "html2pdf.bundle.min.js"
                or asset_path.suffix.lower() in {".svg", ".png", ".woff2", ".woff"}
                else "no-cache"
            )
            self._file(asset_path, cache_control=static_cache)
            return
        if parsed.path in ("/", "/real-estate-search.html"):
            self._file(APP_HTML, cache_control="no-cache")
            return
        if not self._limit_unmatched_requests():
            self.send_error(404)


class WifiHandler(Handler):
    """The optional local Wi-Fi listener takes direct browser requests only."""

    def parse_request(self):
        if not super().parse_request():
            return False
        address, port = self.server.server_address
        if (self.headers.get_all("Host") != [f"{address}:{port}"]
                or not self.path.startswith("/")
                or urlparse(self.path).path.startswith("/api/admin/")):
            self.send_error(403)
            return False
        # A phone is not a trusted reverse proxy.
        del self.headers["X-Forwarded-For"]
        return True


class WifiSearchServer(SearchServer):
    def __init__(self, interface, port):
        self.network = interface.network
        super().__init__((str(interface.ip), port), WifiHandler)

    def verify_request(self, request, client_address):
        return ipaddress.IPv4Address(client_address[0]) in self.network


def local_wifi_server():
    # Opt in on this computer only, with an exact LAN address and subnet.
    if (HOST != "127.0.0.1" or PORT != 8766 or not shared_data.read_only()
            or os.environ.get("ZIPPICK_PUBLIC_DEPLOYMENT") == "1"):
        return None
    try:
        interface = ipaddress.IPv4Interface((ROOT / ".env.wifi").read_text(encoding="utf-8").strip())
        if not any(interface.network.subnet_of(ipaddress.IPv4Network(cidr))
                   for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise ValueError("private Wi-Fi address required")
        return WifiSearchServer(interface, PORT)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        print(f"와이파이 주소를 열 수 없어 이 컴퓨터에서만 실행해요. .env.wifi 주소를 확인해 주세요. ({exc})")
        return None


_LAST_MARKET_REVISION = None


def _transaction_data_changed():
    """Invalidate derived scores; raw month caches are keyed by file identity."""
    global MARKET_SNAPSHOTS_LOADED, _LAST_SOURCE_REVISION, _LAST_MARKET_REVISION
    with _SOURCE_REVISION_LOCK:
        market_revision = shared_data.market_revision()
        if _LAST_MARKET_REVISION != market_revision:
            _LAST_MARKET_REVISION = market_revision
            molit_transactions._PRICE_BAND_MEMORY_CACHE.clear()
            for name in ("_DISTRICT_MOMENTUM_CACHE", "_DISTRICT_ENTITY_SIGNALS_CACHE",
                         "_DISTRICT_PEER_ENTITY_SIGNALS_CACHE", "_LEADER_SCOPE_ENTITY_SIGNALS_CACHE",
                         "_ABSOLUTE_LEADER_CACHE"):
                cache = getattr(momentum_signals, name, None)
                if isinstance(cache, dict):
                    cache.clear()
        with MARKET_SNAPSHOT_LOCK:
            MARKET_SNAPSHOTS_LOADED = False
            MARKET_SIGNAL_SNAPSHOTS.clear()
            MARKET_SIGNAL_SNAPSHOT_KEYS.clear()
            MARKET_ROW_SNAPSHOTS.clear()
            MARKET_ROW_SNAPSHOT_KEYS.clear()
        _LAST_SOURCE_REVISION = shared_data.data_revision()


def _shared_data_changed():
    """A replica snapshot can also change station and school records."""
    with _SOURCE_REVISION_LOCK:
        kakao_station_distances.reset_memory_cache()
        education_environment.reset_memory_cache()
        _transaction_data_changed()


def _observe_source_revision():
    # Other service processes may publish transactions without our callback.
    with _SOURCE_REVISION_LOCK:
        if _LAST_SOURCE_REVISION != shared_data.data_revision():
            if shared_data.read_only():
                _shared_data_changed()
            else:
                _transaction_data_changed()


def configure_local_planning():
    """Apply the same local default for direct Python and desktop launcher starts."""
    if PORT == 8766 and HOST.lower() in {"localhost", "127.0.0.1", "::1"} and shared_data.read_only():
        os.environ.setdefault(redevelopment_planning.FLAG, "1")


def main():
    configure_local_planning()
    shared_data.subscribe(_shared_data_changed)
    price_data_collection.subscribe(_transaction_data_changed)
    shared_data.start()
    threading.Thread(target=competition_peers.warm, daemon=True, name="competition-peers").start()
    naver_complex.verified_search_names()
    collect_renewal_notices.start()
    collect_resident_proposals.start()
    collect_seoul_reconstruction_plans.request()
    collect_reconstruction_ordinance.request()
    import renewal_source_refresh
    renewal_source_refresh.start()
    # 검색 요청이 들어온 뒤 수백 개 결과 캐시를 다시 읽지 않도록 서버가
    # 준비되는 동안 단지별 시장 스냅샷 인덱스와 가격대를 미리 메모리에 올린다.
    _observe_source_revision()
    _load_market_snapshots()
    try:
        budget_candidates._load_price_bands()
    except Exception:
        pass
    print(f"집픽 서버: http://{HOST}:{PORT}")
    if config.BUDGET_PREWARM_ENABLED:
        threading.Thread(target=budget_report_cache.warm_loop,
                         args=(BUDGET_CACHE_DIR, _apartment_report, _apartment_leader_context, _budget_extras),
                         name="budget-report-prewarm", daemon=True).start()
        threading.Thread(target=_prewarm_budget_transaction_cache_loop, daemon=True).start()
    # 10년 실거래 흐름은 계산량이 커서, 첫 화면 요청 전에 백그라운드에서 준비한다.
    threading.Thread(target=market_flow.prewarm_snapshot, daemon=True).start()
    with SearchServer((HOST, PORT), Handler) as server:
        if PUBLIC_REQUEST_AUDIT:
            request_audit.log_release(ROOT)
        wifi = local_wifi_server()
        if wifi is not None:
            print(f"같은 와이파이에서 열기: http://{wifi.server_address[0]}:{PORT}/")
            threading.Thread(target=wifi.serve_forever, name="wifi-preview", daemon=True).start()
        try:
            server.serve_forever()
        finally:
            if wifi is not None:
                wifi.shutdown()
                wifi.server_close()


if __name__ == "__main__":
    main()
