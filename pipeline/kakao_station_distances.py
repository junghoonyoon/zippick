#!/usr/bin/env python3
"""카카오 Local API로 아파트별 가장 가까운 지하철역 거리를 수집한다."""
import argparse
import datetime
import hashlib
import json
import math
import os
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import requests

import apartment_identity
import config
import shared_data
import molit_transactions
import persistent_json_store
import real_estate_search


API_BASE_URL = "https://dapi.kakao.com/v2/local"
CACHE_PATH = shared_data.cache_path("apartment_station_distances.json")
CACHE_VERSION = 1
SOURCE_NAME = "kakao-local-v2"
TERMINAL_STATUSES = {"ok", "no_address", "address_not_found", "station_not_found"}
_CACHE_LOCK = threading.RLock()
_CACHE_DATA = None
_CACHE_LOADED_PATH = None
_CACHE_LOADED_REVISION = None
_CACHE_PENDING_UPDATES = {
    "records": {},
    "geocodes": {},
    "stationQueries": {},
}
_ACTIVE_BATCHES = 0
_STATION_QUERY_LOCK = threading.RLock()
_GEOCODE_LOCKS = tuple(threading.RLock() for _ in range(64))
_API_REQUEST_CONTEXT = threading.local()
SHARED_STATION_RADIUS_METERS = 500
STATION_TILE_DEGREES = 0.005
STATION_CERTAINTY_MARGIN_METERS = 25


class KakaoLocalError(RuntimeError):
    """카카오 Local API 설정 또는 호출 오류."""


class KakaoAuthenticationError(KakaoLocalError):
    """카카오 REST API 키 또는 Local API 권한 오류."""


class KakaoQuotaError(KakaoLocalError):
    """카카오 Local API 호출 한도 오류."""


class KakaoNetworkError(KakaoLocalError):
    """카카오 Local API 네트워크 또는 서버 일시 오류."""


def run_counted_api_call(callback, *args, counter, counter_lock):
    """Run a worker callback and count only Kakao requests it makes."""
    _API_REQUEST_CONTEXT.count = 0
    try:
        return callback(*args)
    finally:
        count = _API_REQUEST_CONTEXT.count
        with counter_lock:
            counter[0] += count
        del _API_REQUEST_CONTEXT.count


def configured():
    return not shared_data.read_only() and bool(str(config.KAKAO_REST_API_KEY or "").strip())


def entity_id(entity):
    material = "|".join(str(entity.get(key) or "").strip() for key in (
        "apartmentId", "kaptCode", "complexNo", "province", "district",
        "legalDong", "jibun", "name",
    ))
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]


def _legacy_entity_id(entity):
    material = entity.get("dedupeKey") or "|".join(
        str(entity.get(key) or "")
        for key in ("province", "district", "legalDong", "name")
    )
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]


def entity_address(entity):
    address = " ".join(str(entity.get("address") or "").split())
    province = str(entity.get("province") or "").strip()
    district = str(entity.get("district") or "").strip()
    legal_dong = str(entity.get("legalDong") or "").strip()
    jibun = str(entity.get("jibun") or "").strip()
    if jibun and legal_dong and jibun.startswith(legal_dong):
        legal_dong = ""
    parcel_address = " ".join(part for part in (province, district, legal_dong, jibun) if part)
    if not address:
        return parcel_address
    if not _address_parts(address)[0]:
        address = " ".join(part for part in (province, district, address) if part)
    if not _address_parts(address)[3] and _address_parts(parcel_address)[3]:
        return parcel_address
    return address


def _empty_cache():
    return {
        "version": CACHE_VERSION,
        "source": SOURCE_NAME,
        "updatedAt": None,
        "records": {},
        "geocodes": {},
        "stationQueries": {},
    }


def reset_memory_cache():
    global _CACHE_DATA, _CACHE_LOADED_PATH, _CACHE_LOADED_REVISION
    with _CACHE_LOCK:
        _CACHE_DATA = None
        _CACHE_LOADED_PATH = None
        _CACHE_LOADED_REVISION = None
        for updates in _CACHE_PENDING_UPDATES.values():
            updates.clear()


def _file_revision():
    try:
        stat = CACHE_PATH.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _normalize_cache(payload):
    if not isinstance(payload, dict) or payload.get("version") != CACHE_VERSION:
        payload = _empty_cache()
    if not isinstance(payload.get("records"), dict):
        payload["records"] = {}
    for key in ("geocodes", "stationQueries"):
        if not isinstance(payload.get(key), dict):
            payload[key] = {}
    return payload


def _apply_pending_updates(payload):
    for bucket in ("records", "geocodes"):
        payload[bucket].update(_CACHE_PENDING_UPDATES[bucket])
    for key, queries in _CACHE_PENDING_UPDATES["stationQueries"].items():
        payload["stationQueries"].setdefault(key, []).extend(queries)
    return payload


def _load_cache():
    global _CACHE_DATA, _CACHE_LOADED_PATH, _CACHE_LOADED_REVISION
    path_key = os.fspath(CACHE_PATH)
    with _CACHE_LOCK:
        revision = _file_revision()
        if (
            _CACHE_DATA is not None
            and _CACHE_LOADED_PATH == path_key
            and _CACHE_LOADED_REVISION == revision
        ):
            return _CACHE_DATA
        payload = _normalize_cache(persistent_json_store.read_json_object(CACHE_PATH))
        _apply_pending_updates(payload)
        _CACHE_DATA = payload
        _CACHE_LOADED_PATH = path_key
        _CACHE_LOADED_REVISION = revision
        return _CACHE_DATA


def _save_cache():
    shared_data.require_writer()
    global _CACHE_DATA, _CACHE_LOADED_PATH, _CACHE_LOADED_REVISION
    with _CACHE_LOCK:
        has_pending = any(_CACHE_PENDING_UPDATES[bucket] for bucket in _CACHE_PENDING_UPDATES)
        if not has_pending and CACHE_PATH.exists():
            _CACHE_LOADED_REVISION = _file_revision()
            return
        with persistent_json_store.exclusive_file_lock(CACHE_PATH):
            payload = _normalize_cache(persistent_json_store.read_json_object(CACHE_PATH))
            _apply_pending_updates(payload)
            payload["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            persistent_json_store.write_json_atomically(CACHE_PATH, payload, indent=None)
            for updates in _CACHE_PENDING_UPDATES.values():
                updates.clear()
            _CACHE_DATA = payload
            _CACHE_LOADED_PATH = os.fspath(CACHE_PATH)
        _CACHE_LOADED_REVISION = _file_revision()


def _save_if_not_batching():
    with _CACHE_LOCK:
        if _ACTIVE_BATCHES == 0:
            _save_cache()


def _queue_cache_update(bucket, key, value, *, append=False):
    with _CACHE_LOCK:
        payload = _load_cache()
        if append:
            payload[bucket].setdefault(key, []).append(value)
            _CACHE_PENDING_UPDATES[bucket].setdefault(key, []).append(value)
        else:
            payload[bucket][key] = value
            _CACHE_PENDING_UPDATES[bucket][key] = value


def _merge_records(records):
    shared_data.require_writer()
    if not records:
        return
    with _CACHE_LOCK:
        updates = {
            str(key): value
            for key, value in records.items()
            if isinstance(value, dict)
        }
        _load_cache()["records"].update(updates)
        _CACHE_PENDING_UPDATES["records"].update(updates)
        _save_cache()


def _coordinate_key(address):
    return hashlib.sha1(address.encode("utf-8")).hexdigest()[:20]


def _valid_coordinates(latitude, longitude):
    try:
        latitude, longitude = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(latitude) and math.isfinite(longitude)
            and 33 <= latitude <= 39 and 124 <= longitude <= 132):
        return None
    return latitude, longitude


_PROVINCE_NAMES = {
    alias: short
    for short, full in (
        ("서울", "서울특별시"), ("부산", "부산광역시"), ("대구", "대구광역시"),
        ("인천", "인천광역시"), ("광주", "광주광역시"), ("대전", "대전광역시"),
        ("울산", "울산광역시"), ("세종", "세종특별자치시"), ("경기", "경기도"),
        ("강원", "강원특별자치도"), ("충북", "충청북도"), ("충남", "충청남도"),
        ("전북", "전북특별자치도"), ("전남", "전라남도"), ("경북", "경상북도"),
        ("경남", "경상남도"), ("제주", "제주특별자치도"),
    )
    for alias in (short, full, short + "시", short + "도")
}
_PROVINCE_NAMES["전라북도"] = "전북"
_DISTRICT_CITY_PREFIX = re.compile(r"^(수원|성남|안양|안산|고양|용인|부천|화성|청주|전주|천안|포항|창원)(?=.{1,4}구$)")


def _address_parts(value):
    text = apartment_identity.text(value)
    text = re.sub(r"[‐‑‒–—−]", "-", text)
    pieces = text.split()
    province = _PROVINCE_NAMES[pieces.pop(0)] if pieces and pieces[0] in _PROVINCE_NAMES else ""
    districts = []
    while pieces and pieces[0].endswith(("시", "군", "구")):
        district = pieces.pop(0)
        city = _DISTRICT_CITY_PREFIX.match(district)
        if city:
            districts.extend((city[1] + "시", district[len(city[1]):]))
        else:
            districts.append(district)
    detail = "".join(pieces)
    detail = re.sub(r"(?:번지)?(?:일원|일대)$", "", detail)
    match = re.fullmatch(r"(.+?(?:로|길|동|가|리|읍|면))((?:산)?\d+(?:-\d+)?)(?:번지)?", detail)
    return province, tuple(districts), match[1] if match else "", apartment_identity.parcel_key(match[2]) if match else ""


def _same_address_area(expected, returned):
    return bool(expected[0] and expected[0] == returned[0]
                and (expected[1] or expected[0] == "세종")
                and returned[1][:len(expected[1])] == expected[1])


def _exact_address_match(expected, returned):
    return bool(expected[3] and expected[2:] == returned[2:] and _same_address_area(expected, returned))


def _same_legal_dong(address, legal_dong):
    dong = apartment_identity.text(legal_dong).replace(" ", "")
    return bool(dong and (address[2] == dong or (dong.endswith("리") and address[2].endswith(dong))))


def _cached_point_matches_address(record, address, entity):
    expected = _address_parts(address)
    matched = _address_parts(record.get("matchedAddress"))
    parcel = _address_parts(record.get("matchedParcelAddress"))
    if _exact_address_match(expected, parcel) or _exact_address_match(expected, matched):
        return True
    if record.get("coordinateMatchType") == "apartment_keyword":
        return bool(not expected[3] and parcel[3] and _same_address_area(expected, parcel)
                    and _same_legal_dong(parcel, entity.get("legalDong")))
    # Older Kakao rows kept only a road-address alias for the requested parcel.
    return bool(not record.get("matchedParcelAddress") and expected[3] and matched[3]
                and _same_address_area(expected, matched)
                and not expected[2].endswith(("로", "길")) and matched[2].endswith(("로", "길")))


def _read_geocode_cache(entity, address):
    cached = _load_cache()["geocodes"].get(_coordinate_key(address))
    if not isinstance(cached, dict) or cached.get("address") != address:
        return None
    if (cached.get("coordinateMatchType") == "apartment_keyword"
            and cached.get("entityKey") != entity_id(entity)):
        return None
    return cached if _cached_point_matches_address(cached, address, entity) else None


def _coordinates_for_entity(entity, address):
    direct = _valid_coordinates(entity.get("latitude"), entity.get("longitude"))
    if direct:
        return {"latitude": direct[0], "longitude": direct[1], "matchedAddress": address,
                "coordinateMatchType": "entity"}
    key = _coordinate_key(address)
    with _GEOCODE_LOCKS[int(key[:4], 16) % len(_GEOCODE_LOCKS)]:
        cached = _read_geocode_cache(entity, address)
        if cached:
            coordinates = _valid_coordinates(cached.get("latitude"), cached.get("longitude"))
            if coordinates:
                return {"latitude": coordinates[0], "longitude": coordinates[1],
                        "matchedAddress": cached["matchedAddress"],
                        **({"matchedParcelAddress": cached["matchedParcelAddress"]} if cached.get("matchedParcelAddress") else {}),
                        "coordinateMatchType": cached.get("coordinateMatchType") or "address_cache"}
        coordinates = geocode_address(address) or geocode_apartment_keyword(entity)
        if coordinates:
            scoped = {"entityKey": entity_id(entity)} if coordinates.get("coordinateMatchType") == "apartment_keyword" else {}
            _queue_cache_update("geocodes", key, {"address": address, **scoped, **coordinates})
            _save_if_not_batching()
        return coordinates


def cache_revision():
    revision = _file_revision()
    if revision is None:
        return "none"
    modified_ns, size = revision
    return f"{modified_ns:x}-{size:x}"


def cached_record(entity):
    return _record_for_entity(entity, _load_cache().get("records", {}))


def _record_for_entity(entity, records):
    record = records.get(entity_id(entity))
    if not isinstance(record, dict):
        legacy = records.get(_legacy_entity_id(entity))
        if (isinstance(legacy, dict)
                and legacy.get("apartmentName") == str(entity.get("name") or "")
                and legacy.get("address") == entity_address(entity)
                and legacy.get("address")):
            record = legacy
    if not isinstance(record, dict):
        return None
    if (_valid_coordinates(record.get("latitude"), record.get("longitude"))
            and record.get("coordinateMatchType") != "entity"
            and not _cached_point_matches_address(record, entity_address(entity), entity)):
        return None
    return dict(record)


def cached_station(entity):
    return _station_from_record(cached_record(entity))


def cached_station_lookup():
    """Reuse one station-cache snapshot throughout a ranking calculation."""
    records = _load_cache().get("records", {}).copy()
    return lambda entity: _station_from_record(_record_for_entity(entity, records))


def _station_from_record(record):
    if not record or record.get("status") not in {"ok", "station_not_found"}:
        return None
    lower_bound = record.get("stationDistanceLowerBound")
    if record.get("status") == "station_not_found" and lower_bound is None:
        lower_bound = config.KAKAO_STATION_RADIUS_METERS
    return {
        "latitude": record.get("latitude"),
        "longitude": record.get("longitude"),
        "nearestStationName": record.get("nearestStationName"),
        "nearestStationDistance": record.get("nearestStationDistance"),
        "nearestStationLatitude": record.get("nearestStationLatitude"),
        "nearestStationLongitude": record.get("nearestStationLongitude"),
        "stationDistanceLowerBound": lower_bound,
        "stationDistanceType": (
            record.get("stationDistanceType")
            or ("straight_line" if record.get("status") == "ok" else "straight_line_lower_bound")
        ),
        "stationDistanceSource": SOURCE_NAME,
        "stationDistanceUpdatedAt": record.get("fetchedAt"),
    }


def cached_coordinates(entity):
    """Read verified apartment coordinates even if no station was collected yet."""
    direct = _valid_coordinates(entity.get("latitude"), entity.get("longitude"))
    if direct:
        return {"latitude": direct[0], "longitude": direct[1]}
    record = cached_record(entity) or {}
    coordinates = _valid_coordinates(record.get("latitude"), record.get("longitude"))
    if coordinates:
        return {"latitude": coordinates[0], "longitude": coordinates[1]}
    address = entity_address(entity)
    cached = _read_geocode_cache(entity, address)
    if cached:
        coordinates = _valid_coordinates(cached.get("latitude"), cached.get("longitude"))
        if coordinates:
            return {"latitude": coordinates[0], "longitude": coordinates[1]}
    return None


def cache_stats(entities=None):
    payload = _load_cache()
    records = payload.get("records", {})
    if entities is not None:
        records = {
            entity_id(entity): record
            for entity in entities
            if (record := cached_record(entity)) is not None
        }
    ready = sum(1 for value in records.values() if value.get("status") == "ok")
    unavailable = sum(
        1 for value in records.values()
        if value.get("status") in TERMINAL_STATUSES and value.get("status") != "ok"
    )
    return {
        "configured": configured(),
        "recordCount": len(records),
        "readyCount": ready,
        "unavailableCount": unavailable,
        "geocodeCount": len(payload["geocodes"]),
        "stationQueryCount": sum(len(items) for items in payload["stationQueries"].values()),
        "updatedAt": payload.get("updatedAt"),
        "source": SOURCE_NAME,
        "distanceType": "straight_line",
    }


def _request_json(path, params):
    shared_data.require_writer()
    key = str(config.KAKAO_REST_API_KEY or "").strip()
    if not key:
        raise KakaoLocalError("카카오 REST API 키가 설정되어 있지 않습니다.")
    url = f"{API_BASE_URL}/{path.lstrip('/')}"
    last_error = None
    for attempt in range(3):
        try:
            if hasattr(_API_REQUEST_CONTEXT, "count"):
                _API_REQUEST_CONTEXT.count += 1
            response = requests.get(
                url,
                params=params,
                headers={"Authorization": f"KakaoAK {key}"},
                timeout=config.KAKAO_LOCAL_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.4 * (2 ** attempt))
                continue
            raise KakaoNetworkError("카카오 Local API에 연결하지 못했습니다.") from exc
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError as exc:
                raise KakaoLocalError("카카오 Local API 응답 형식을 확인하지 못했습니다.") from exc
            if not isinstance(payload, dict):
                raise KakaoLocalError("카카오 Local API 응답 형식이 올바르지 않습니다.")
            return payload
        if response.status_code in {401, 403}:
            raise KakaoAuthenticationError("카카오 REST API 키 또는 카카오맵 사용 설정을 확인해 주세요.")
        if response.status_code == 429:
            raise KakaoQuotaError("카카오 Local API 요청 한도에 도달했습니다(429).")
        if response.status_code == 400:
            try:
                error_payload = response.json()
            except ValueError:
                error_payload = {}
            try:
                error_code = int(error_payload.get("code")) if isinstance(error_payload, dict) else None
            except (TypeError, ValueError):
                error_code = None
            if error_code == -10:
                raise KakaoQuotaError("카카오 Local API 요청 한도에 도달했습니다(HTTP 400, code -10).")
        if response.status_code >= 500:
            last_error = KakaoNetworkError(f"카카오 Local API 일시 오류({response.status_code})")
            if attempt < 2:
                time.sleep(0.4 * (2 ** attempt))
                continue
            raise last_error
        raise KakaoLocalError(f"카카오 Local API 요청이 실패했습니다({response.status_code}).")
    raise KakaoLocalError("카카오 Local API 요청이 실패했습니다.") from last_error


def geocode_address(address):
    expected = _address_parts(address)
    if not expected[0] or not expected[3]:
        return None
    if shared_data.read_only():
        cached = _read_geocode_cache({}, address) or {}
        point = _valid_coordinates(cached.get("latitude"), cached.get("longitude"))
        if not point:
            raise shared_data.SharedDataError("운영 원본에 확인된 주소 좌표가 없어요.")
        return {
            "latitude": point[0], "longitude": point[1],
            "matchedAddress": cached["matchedAddress"],
            "matchedParcelAddress": cached.get("matchedParcelAddress") or "",
        }
    payload = _request_json("search/address.json", {"query": address, "size": 10})
    if (payload.get("meta") or {}).get("is_end") is False:
        return None
    points = {}
    for document in payload.get("documents") or []:
        if document.get("address_type") in ("REGION", "ROAD"):
            continue
        parcel = (document.get("address") or {}).get("address_name") or ""
        road = (document.get("road_address") or {}).get("address_name") or ""
        matched = document.get("address_name") or ""
        if not any(_exact_address_match(expected, _address_parts(value)) for value in (matched, parcel, road)):
            continue
        point = _valid_coordinates(document.get("y"), document.get("x"))
        if point:
            points[point] = {
                "latitude": point[0], "longitude": point[1],
                "matchedAddress": road or matched or parcel,
                "matchedParcelAddress": parcel,
            }
    return next(iter(points.values())) if len(points) == 1 else None


def _apartment_place_name(value):
    return real_estate_search.compact(value).removesuffix("아파트")


def geocode_apartment_keyword(entity):
    """Resolve a block-lot using a unique exact complex name in the same legal-dong."""
    apartment_name = str(entity.get("name") or "").strip()
    legal_dong = str(entity.get("legalDong") or "").strip()
    if not apartment_name or not legal_dong:
        return None
    expected = _address_parts(entity_address(entity))
    if not expected[0] or (not expected[3] and not re.search(r"(?:BL|블록)", entity_address(entity), re.I)):
        return None
    names = {_apartment_place_name(name) for name in
             (apartment_name, entity.get("displayName"), *(entity.get("aliases") or ()))
             if name and not apartment_identity.phase_conflicts(apartment_name, name)}
    block_name = re.sub(r"\bA?(\d+)BL\b", r"\1단지", apartment_name, flags=re.IGNORECASE)
    names.add(_apartment_place_name(block_name))
    query_prefix = " ".join(dict.fromkeys(
        str(part).strip() for part in (entity.get("province"), entity.get("district"), legal_dong) if part
    ))
    points = {}
    for name in dict.fromkeys((apartment_name, block_name)):
        payload = _request_json("search/keyword.json", {"query": f"{query_prefix} {name}", "size": 15})
        if (payload.get("meta") or {}).get("is_end") is False:
            return None
        for document in payload.get("documents") or []:
            place = document.get("place_name")
            if _apartment_place_name(place) not in names or apartment_identity.phase_conflicts(block_name, place):
                continue
            category = document.get("category_name") or ""
            if not any(label in category for label in ("아파트", "도시형생활주택", "빌라,주택")):
                continue
            parcel = document.get("address_name") or ""
            matched = _address_parts(parcel)
            if not (matched[3] and _same_address_area(expected, matched)):
                continue
            if expected[3]:
                if not _exact_address_match(expected, matched):
                    continue
            elif not _same_legal_dong(matched, legal_dong):
                continue
            point = _valid_coordinates(document.get("y"), document.get("x"))
            if point:
                points[point] = {
                    "latitude": point[0], "longitude": point[1],
                    "matchedAddress": document.get("road_address_name") or parcel,
                    "matchedParcelAddress": parcel, "coordinateMatchType": "apartment_keyword",
                }
    return next(iter(points.values())) if len(points) == 1 else None


def nearest_subway_station(longitude, latitude):
    payload = _request_json(
        "search/category.json",
        {
            "category_group_code": "SW8",
            "x": f"{float(longitude):.12f}",
            "y": f"{float(latitude):.12f}",
            "radius": config.KAKAO_STATION_RADIUS_METERS,
            "sort": "distance",
            "size": 1,
        },
    )
    documents = payload.get("documents") or []
    if not documents:
        return None
    document = documents[0]
    try:
        distance = float(document["distance"])
        station_longitude = float(document["x"])
        station_latitude = float(document["y"])
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "nearestStationName": str(document.get("place_name") or "").strip(),
        "nearestStationDistance": round(distance, 1),
        "nearestStationLatitude": station_latitude,
        "nearestStationLongitude": station_longitude,
        "nearestStationKakaoPlaceId": str(document.get("id") or "").strip() or None,
    }


def _distance_meters(latitude_a, longitude_a, latitude_b, longitude_b):
    latitude_a, longitude_a, latitude_b, longitude_b = map(
        math.radians, (latitude_a, longitude_a, latitude_b, longitude_b)
    )
    return 6371000 * 2 * math.asin(math.sqrt(
        math.sin((latitude_b - latitude_a) / 2) ** 2
        + math.cos(latitude_a) * math.cos(latitude_b)
        * math.sin((longitude_b - longitude_a) / 2) ** 2
    ))


def _station_from_query(query, longitude, latitude):
    center = _valid_coordinates(query.get("latitude"), query.get("longitude"))
    if not center:
        return None
    center_gap = _distance_meters(latitude, longitude, *center)
    if center_gap > SHARED_STATION_RADIUS_METERS:
        return None
    stations = []
    for document in query.get("documents") or []:
        point = _valid_coordinates(document.get("latitude"), document.get("longitude"))
        if point:
            stations.append((_distance_meters(latitude, longitude, *point), document))
    if not stations:
        return None
    distance, nearest = min(stations, key=lambda item: item[0])
    # An omitted station is at least this far from the query center. The
    # triangle inequality proves it cannot be nearer to this apartment.
    boundary = (config.KAKAO_STATION_RADIUS_METERS if query.get("isEnd")
                else query.get("lastCenterDistance"))
    if boundary is None or distance >= float(boundary) - center_gap - STATION_CERTAINTY_MARGIN_METERS:
        return None
    return {
        "nearestStationName": nearest["name"],
        "nearestStationDistance": round(distance, 1),
        "nearestStationLatitude": nearest["latitude"],
        "nearestStationLongitude": nearest["longitude"],
        "nearestStationKakaoPlaceId": nearest.get("id"),
    }


def _station_tile(latitude, longitude):
    return (math.floor(latitude / STATION_TILE_DEGREES),
            math.floor(longitude / STATION_TILE_DEGREES))


def nearest_subway_station_shared(longitude, latitude):
    # Serialize only station queries, so concurrent apartments in one area
    # reuse the first result instead of sending duplicate Kakao requests.
    with _STATION_QUERY_LOCK:
        queries = _load_cache()["stationQueries"]
        tile_lat, tile_lon = _station_tile(latitude, longitude)
        for lat_index in range(tile_lat - 1, tile_lat + 2):
            for lon_index in range(tile_lon - 1, tile_lon + 2):
                for query in queries.get(f"{lat_index},{lon_index}", []):
                    station = _station_from_query(query, longitude, latitude)
                    if station:
                        return station
        payload = _request_json("search/category.json", {
            "category_group_code": "SW8",
            "x": f"{float(longitude):.12f}",
            "y": f"{float(latitude):.12f}",
            "radius": config.KAKAO_STATION_RADIUS_METERS,
            "sort": "distance",
            "size": 15,
        })
        raw_documents = payload.get("documents") or []
        documents = []
        for document in raw_documents:
            point = _valid_coordinates(document.get("y"), document.get("x"))
            name = str(document.get("place_name") or "").strip()
            if point and name:
                documents.append({
                    "id": str(document.get("id") or "").strip() or None,
                    "name": name,
                    "latitude": point[0], "longitude": point[1],
                })
        if len(documents) != len(raw_documents):
            return nearest_subway_station(longitude, latitude)
        if not documents:
            return None
        last_center_distance = max(
            _distance_meters(latitude, longitude, item["latitude"], item["longitude"])
            for item in documents
        )
        query = {
            "latitude": latitude, "longitude": longitude,
            "documents": documents,
            "isEnd": (payload.get("meta") or {}).get("is_end") is True,
            "lastCenterDistance": last_center_distance,
        }
        station = _station_from_query(query, longitude, latitude)
        if station:
            key = f"{tile_lat},{tile_lon}"
            _queue_cache_update("stationQueries", key, query, append=True)
            _save_if_not_batching()
            return station
        # Malformed or incomplete category response: retain the established
        # single-result lookup rather than guessing which station is nearest.
        return nearest_subway_station(longitude, latitude)


def _base_record(entity, status, address, **extra):
    return {
        "apartmentId": entity_id(entity),
        "apartmentName": str(entity.get("name") or ""),
        "address": address,
        "status": status,
        "source": SOURCE_NAME,
        "fetchedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        **extra,
    }


def enrich_entity(entity):
    address = entity_address(entity)
    if not address and not _valid_coordinates(entity.get("latitude"), entity.get("longitude")):
        return _base_record(entity, "no_address", "")
    coordinates = _coordinates_for_entity(entity, address)
    if not coordinates:
        return _base_record(entity, "address_not_found", address)
    station = nearest_subway_station_shared(
        coordinates["longitude"],
        coordinates["latitude"],
    )
    if not station:
        return _base_record(
            entity,
            "station_not_found",
            address,
            **coordinates,
            stationDistanceLowerBound=config.KAKAO_STATION_RADIUS_METERS,
            stationDistanceType="straight_line_lower_bound",
        )
    return _base_record(
        entity,
        "ok",
        address,
        **coordinates,
        **station,
        stationDistanceType="straight_line",
    )


def _region_matches(value, target):
    value_key = real_estate_search.compact(value)
    target_key = real_estate_search.compact(target)
    aliases = {
        "서울": "서울특별시",
        "서울시": "서울특별시",
        "경기": "경기도",
    }
    target_key = real_estate_search.compact(aliases.get(str(target).strip(), target))
    if not value_key:
        return False
    if value_key == target_key:
        return True
    return bool(
        target_key.endswith(("구", "군"))
        and len(target_key) >= 3
        and value_key.endswith(target_key)
    )


def entities_for_region(sido="", sigungu=""):
    rows = []
    seen = set()
    for entity in real_estate_search.APARTMENT_MASTER:
        status = str(entity.get("status") or "").strip()
        if entity.get("aggregate") or (
            status and status not in molit_transactions.PRESALE_STATUSES and status != "준공"
        ):
            continue
        if sido and not _region_matches(entity.get("province"), sido):
            continue
        if sigungu and not _region_matches(entity.get("district"), sigungu):
            continue
        key = entity_id(entity)
        if key in seen:
            continue
        seen.add(key)
        rows.append(entity)
    return rows


def enrich_entities(
    entities,
    *,
    force=False,
    retry_unavailable=False,
    limit=None,
    workers=None,
    dry_run=False,
):
    entities = list(entities)
    if limit is not None:
        entities = entities[:max(0, int(limit))]
    cached = []
    pending = []
    for entity in entities:
        record = cached_record(entity)
        if (
            not force
            and isinstance(record, dict)
            and record.get("status") in TERMINAL_STATUSES
            and not (retry_unavailable and record.get("status") != "ok")
        ):
            cached.append(record)
        else:
            pending.append(entity)
    summary = {
        "configured": configured(),
        "source": SOURCE_NAME,
        "distanceType": "straight_line",
        "requestedCount": len(entities),
        "cachedCount": len(cached),
        "pendingCount": len(pending),
        "processedCount": 0,
        "readyCount": sum(1 for record in cached if record.get("status") == "ok"),
        "unavailableCount": sum(1 for record in cached if record.get("status") != "ok"),
        "failedCount": 0,
        "apiRequestCount": 0,
        "failures": [],
        "dryRun": bool(dry_run),
    }
    if dry_run or not pending:
        return summary
    shared_data.require_writer()
    if not configured():
        raise KakaoLocalError("KAKAO_REST_API_KEY 또는 카카오REST키를 설정해 주세요.")
    global _ACTIVE_BATCHES
    max_workers = max(1, min(int(workers or config.KAKAO_STATION_MAX_WORKERS), 16))
    updates = {}
    api_request_counter = [0]
    api_request_counter_lock = threading.Lock()
    with _CACHE_LOCK:
        _ACTIVE_BATCHES += 1
    try:
        pool = ThreadPoolExecutor(max_workers=max_workers)
        future_entities = {}
        processed_futures = set()
        pending_iter = iter(pending)
        halted_error = None

        def submit_next():
            try:
                entity = next(pending_iter)
            except StopIteration:
                return False
            future_entities[pool.submit(
                run_counted_api_call,
                enrich_entity,
                entity,
                counter=api_request_counter,
                counter_lock=api_request_counter_lock,
            )] = entity
            return True

        def collect(future):
            nonlocal halted_error
            if future.cancelled() or future in processed_futures:
                return
            processed_futures.add(future)
            entity = future_entities[future]
            summary["processedCount"] += 1
            try:
                record = future.result()
            except KakaoLocalError as exc:
                summary["failedCount"] += 1
                if len(summary["failures"]) < 20:
                    summary["failures"].append({
                        "apartmentName": entity.get("name"),
                        "error": str(exc),
                    })
                if isinstance(exc, (KakaoAuthenticationError, KakaoQuotaError, KakaoNetworkError)):
                    halted_error = exc
                return
            updates[entity_id(entity)] = record
            if record.get("status") == "ok":
                summary["readyCount"] += 1
            else:
                summary["unavailableCount"] += 1
            if len(updates) >= 250:
                _merge_records(updates)
                updates.clear()

        try:
            for _ in range(min(max_workers, len(pending))):
                submit_next()
            while future_entities:
                completed, _ = wait(future_entities, return_when=FIRST_COMPLETED)
                for future in completed:
                    collect(future)
                    future_entities.pop(future, None)
                if halted_error:
                    remaining = tuple(future_entities)
                    for future in remaining:
                        future.cancel()
                    pool.shutdown(wait=True, cancel_futures=True)
                    for future in remaining:
                        collect(future)
                    future_entities.clear()
                    summary["haltedReason"] = (
                        "quota" if isinstance(halted_error, KakaoQuotaError)
                        else "authentication" if isinstance(halted_error, KakaoAuthenticationError)
                        else "network"
                    )
                    break
                for _ in range(len(completed)):
                    if not submit_next():
                        break
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        _merge_records(updates)
    finally:
        with _CACHE_LOCK:
            _ACTIVE_BATCHES -= 1
            if _ACTIVE_BATCHES == 0:
                _save_cache()
    summary["apiRequestCount"] = api_request_counter[0]
    summary["cache"] = cache_stats(entities)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="카카오 Local API로 아파트별 가장 가까운 지하철역 거리를 저장합니다.",
    )
    parser.add_argument("--sido", default="")
    parser.add_argument("--sigungu", default="")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--retry-unavailable",
        action="store_true",
        help="주소 또는 역을 찾지 못했던 단지만 다시 확인합니다.",
    )
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if shared_data.read_only() and not args.dry_run:
        parser.error("로컬은 공용 원본을 읽어요. 거리 수집은 운영 서버에서 실행해 주세요.")
    if not args.all and (not args.sido or not args.sigungu):
        parser.error("지역 단위 실행에는 --sido와 --sigungu가 필요합니다. 전체 수집은 --all을 사용하세요.")
    entities = entities_for_region(
        "" if args.all else args.sido,
        "" if args.all else args.sigungu,
    )
    try:
        payload = enrich_entities(
            entities,
            force=args.force,
            retry_unavailable=args.retry_unavailable,
            limit=args.limit,
            workers=args.workers,
            dry_run=args.dry_run,
        )
    except KakaoLocalError as exc:
        parser.error(str(exc))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if payload.get("haltedReason") or payload.get("failedCount"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
