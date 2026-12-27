#!/usr/bin/env python3
"""시·군·구별 대장아파트 순위를 계산한다.

실거래와 단지 마스터만 사용하며, 단지명 자체를 대장으로 지정하지 않는다.
지하철 거리는 카카오 Local API로 미리 수집한 직선거리 캐시를 사용한다. 아직
수집되지 않은 거리와 브랜드처럼 원천에 없는 값은 ``None``으로 유지한다.
"""
import argparse
import calendar
import datetime
import hashlib
import json
import math
import os
import re
import statistics
import threading
from pathlib import Path

import apartment_identity
import config
import kakao_station_distances
import molit_transactions
import real_estate_search
import shared_data


SETTINGS_PATH = config.ROOT / "data" / "apartment_leader_settings.json"
CACHE_DIR = config.CACHE_DIR / "apartment_leaders"
IDENTITY_SCHEMA_VERSION = "canonical-apartment-identity-v5"
AREA_BUCKETS = {
    "lt39": {"label": "39㎡ 미만", "low": None, "high": 39},
    "39-49": {"label": "39~49㎡", "low": 39, "high": 50},
    "50-69": {"label": "50~69㎡", "low": 50, "high": 70},
    "70-89": {"label": "70~89㎡", "low": 70, "high": 90},
    "90plus": {"label": "90㎡ 이상", "low": 90, "high": None},
}
CATEGORY_FIELDS = {
    "overall": "overallScore",
    "price": "priceScore",
    "leadership": "leadershipScore",
    "residence": "residenceScore",
    "new_build": "newBuildScore",
    "value": "valueScore",
}
CATEGORY_LABELS = {
    "overall": "종합",
    "price": "대장",
    "leadership": "상승률 좋은순",
    "residence": "실거주",
    "new_build": "신축",
    "value": "가성비",
}
MAX_REASON_COUNT = 4
DEFAULT_LIMIT = 5
MAX_RESULT_LIMIT = 50
DEFAULT_CATEGORY = "price"
NATIONAL_AREA_BUCKET = "70-89"
NATIONAL_AREA_TARGET = 84.0
# 대장 탭은 대표 면적의 실제 거래만 사용한다. 다른 면적을 비례 환산하지
# 않아 59㎡·77㎡·104㎡ 가격이 84㎡ 대장 순위에 섞이지 않는다.
LEADER_AREA_PROFILES = {
    "50-69": {
        "target": 59.0,
        "min": 59.0,
        "max": 60.0,
        "label": "최근 6개월 전용 59㎡ 실거래 중위가",
        "rangeLabel": "전용 59.00㎡ 이상 60.00㎡ 미만",
    },
    "70-89": {
        "target": 84.0,
        "min": 84.0,
        "max": 85.0,
        "label": "최근 6개월 전용 84㎡ 실거래 중위가",
        "rangeLabel": "전용 84.00㎡ 이상 85.00㎡ 미만",
    },
}
LEADER_AREA_MIN = LEADER_AREA_PROFILES[NATIONAL_AREA_BUCKET]["min"]
LEADER_AREA_MAX = LEADER_AREA_PROFILES[NATIONAL_AREA_BUCKET]["max"]
LEADER_AREA_MIN_DEALS = 2
LEADER_PRICE_AREA_EXPONENT = None
LEADER_PRICE_LOOKBACK_MONTHS = 6
LEADER_PRICE_FALLBACK_MONTHS = 12
NATIONAL_AREA_LABEL = LEADER_AREA_PROFILES[NATIONAL_AREA_BUCKET]["label"]
RANKABLE_PRESALE_STATUSES = frozenset(molit_transactions.PRESALE_STATUSES)
RANKABLE_STATUSES = RANKABLE_PRESALE_STATUSES | {"", "사용승인", "준공"}


def _load_settings():
    return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))


SETTINGS = _load_settings()
CALCULATION_VERSION = SETTINGS["calculationVersion"]
DEFAULT_AREA_BUCKET = SETTINGS["defaultAreaBucket"]


def area_bucket(exclusive_area):
    """전용면적을 문서의 다섯 구간 중 하나로 분류한다."""
    try:
        value = float(exclusive_area)
    except (TypeError, ValueError):
        return None
    if value < 39:
        return "lt39"
    if value < 50:
        return "39-49"
    if value < 70:
        return "50-69"
    if value < 90:
        return "70-89"
    return "90plus"


def percentile_ranks(values):
    """동점은 평균 순위를 쓰는 0~100 백분위 순위를 반환한다."""
    available = sorted(float(value) for value in values if value is not None)
    if not available:
        return [None for _value in values]
    if len(available) == 1:
        return [100.0 if value is not None else None for value in values]
    positions = {}
    index = 0
    while index < len(available):
        end = index + 1
        while end < len(available) and available[end] == available[index]:
            end += 1
        positions[available[index]] = ((index + end - 1) / 2) / (len(available) - 1) * 100
        index = end
    return [
        round(positions[float(value)], 1) if value is not None else None
        for value in values
    ]


def age_score(completion_date, reference_month):
    """준공연월을 완만한 구간 점수로 변환한다."""
    text = str(completion_date or "").strip()
    if not text:
        return None
    try:
        year = int(text[:4])
        month = int(text[5:7]) if len(text) >= 7 and text[4] in {"-", "."} else 1
        reference = _parse_reference_month(reference_month)
        age = max(0, (reference.year * 12 + reference.month - (year * 12 + month)) // 12)
    except (TypeError, ValueError):
        return None
    if age <= 5:
        return 100.0
    if age <= 10:
        return 85.0
    if age <= 15:
        return 70.0
    if age <= 20:
        return 55.0
    if age <= 25:
        return 40.0
    if age <= 30:
        return 25.0
    return 15.0


def planned_move_in_score(planned_month, reference_month):
    """입주예정월을 신축성 점수로 변환한다."""
    return age_score(planned_month, reference_month)


def _month_label(value):
    text = str(value or "").strip()
    match = re.search(r"(\d{4})\D?(\d{1,2})", text)
    if not match:
        return None
    return f"{int(match.group(1))}년 {int(match.group(2))}월"


def station_score(distance_meters):
    """가장 가까운 역까지의 거리 점수. 거리 미보유 시 None이다."""
    if distance_meters is None or distance_meters == "":
        return None
    try:
        distance = float(distance_meters)
    except (TypeError, ValueError):
        return None
    if distance <= 300:
        return 100.0
    if distance <= 500:
        return 90.0
    if distance <= 700:
        return 75.0
    if distance <= 1000:
        return 55.0
    if distance <= 1500:
        return 30.0
    return 10.0


def confidence_for_count(transaction_count):
    count = max(0, int(transaction_count or 0))
    if count >= 10:
        return 100.0, "HIGH", "높음", 1.0
    if count >= 5:
        return 75.0, "MEDIUM", "보통", 0.8
    if count >= 2:
        return 40.0, "LOW", "낮음", 0.5
    if count == 1:
        return 15.0, "CANDIDATE", "후보", 0.2
    return 0.0, "EXCLUDED", "계산 불가", 0.0


def adjusted_price(complex_median, district_median, transaction_count):
    """거래가 적은 단지 가격을 지역 중앙값 쪽으로 보정한다."""
    if complex_median is None or district_median is None:
        return None
    confidence_weight = confidence_for_count(transaction_count)[3]
    if confidence_weight <= 0:
        return None
    return round(
        float(complex_median) * confidence_weight
        + float(district_median) * (1 - confidence_weight),
        4,
    )


def _parse_reference_month(value=None):
    text = str(value or "").strip()
    if not text:
        today = datetime.date.today()
        year, month = today.year, today.month - 1
        if month == 0:
            year -= 1
            month = 12
        return datetime.date(year, month, 1)
    try:
        year, month = map(int, text[:7].split("-"))
        return datetime.date(year, month, 1)
    except (TypeError, ValueError):
        raise ValueError("기준월은 YYYY-MM 형식이어야 합니다.")


def _month_shift(month_date, offset):
    ordinal = month_date.year * 12 + month_date.month - 1 + offset
    return datetime.date(ordinal // 12, ordinal % 12 + 1, 1)


def _month_key(value):
    return str(value or "")[:7]


def _window_dates(reference_month, months):
    reference = _parse_reference_month(reference_month)
    start = _month_shift(reference, -(months - 1))
    end = datetime.date(
        reference.year,
        reference.month,
        calendar.monthrange(reference.year, reference.month)[1],
    )
    return start, end


def _valid_transaction(row):
    try:
        area = float(row.get("exclusiveArea") or 0)
        price = float(row.get("dealAmountManwon") or 0)
        datetime.date.fromisoformat(str(row.get("dealDate") or "")[:10])
    except (TypeError, ValueError):
        return False
    if area <= 0 or price <= 0:
        return False
    return molit_transactions._is_market_transaction(row)


def _transactions_in_window(transactions, reference_month, months=12, bucket=DEFAULT_AREA_BUCKET):
    start, end = _window_dates(reference_month, months)
    return [
        row for row in transactions
        if _valid_transaction(row)
        and area_bucket(row.get("exclusiveArea")) == bucket
        and start <= datetime.date.fromisoformat(str(row["dealDate"])[:10]) <= end
    ]


def _monthly_medians(transactions, value_getter):
    grouped = {}
    for row in transactions:
        value = value_getter(row)
        if value is not None and value > 0:
            grouped.setdefault(_month_key(row.get("dealDate")), []).append(value)
    return {
        month: statistics.median(values)
        for month, values in grouped.items()
        if values
    }


def _month_value(monthly, target, maximum_gap=3):
    for gap in range(maximum_gap + 1):
        key = _month_shift(target, -gap).strftime("%Y-%m")
        if key in monthly:
            return monthly[key], gap
    return None, None


def _period_return(monthly, reference_month, months):
    reference = _parse_reference_month(reference_month)
    current, current_gap = _month_value(monthly, reference)
    baseline, baseline_gap = _month_value(monthly, _month_shift(reference, -months))
    if current is None or baseline is None or baseline <= 0:
        return None, None
    total_gap = int(current_gap or 0) + int(baseline_gap or 0)
    return round((current / baseline - 1) * 100, 2), total_gap


def _leadership_missing_reason(monthly, reference_month):
    """6개월 상승률을 계산할 수 없는 이유를 설명한다."""
    if not monthly:
        return "최근 거래가 없어 6개월 상승률을 계산하지 못했습니다."
    reference = _parse_reference_month(reference_month)
    current, _current_gap = _month_value(monthly, reference)
    latest_month = max(monthly)
    if current is None:
        year, month = latest_month.split("-", 1)
        return (
            f"마지막 비교 거래가 {int(year)}년 {int(month)}월로, "
            "최근 3개월 내 거래가 없어 6개월 상승률을 계산하지 못했습니다."
        )
    baseline6, _gap6 = _month_value(monthly, _month_shift(reference, -6))
    if baseline6 is None:
        return "6개월 전 비교 거래가 없어 상승률을 계산하지 못했습니다."
    return None


def _price_per_square_meter(row):
    area = float(row.get("exclusiveArea") or 0)
    price = float(row.get("dealAmountManwon") or 0)
    return price / area if area > 0 and price > 0 else None


def _leader_area_profile(bucket=DEFAULT_AREA_BUCKET):
    profile = LEADER_AREA_PROFILES.get(bucket)
    if profile:
        return profile
    bucket_info = AREA_BUCKETS.get(bucket) or AREA_BUCKETS[NATIONAL_AREA_BUCKET]
    low = bucket_info.get("low")
    high = bucket_info.get("high")
    target = (
        NATIONAL_AREA_TARGET
        if low is None or high is None
        else round((float(low) + float(high)) / 2, 1)
    )
    return {
        "target": target,
        "min": low,
        "max": high,
        "label": f"최근 6개월 {bucket_info['label']} 실거래 중위가",
        "rangeLabel": bucket_info["label"],
    }


def _exact_area_trades(
    transactions,
    reference_month,
    months,
    bucket=DEFAULT_AREA_BUCKET,
):
    """지정 기간의 선택 대표면적 실제 거래와 중앙 전용면적을 반환한다."""
    profile = _leader_area_profile(bucket)
    low = profile["min"]
    high = profile["max"]
    start, end = _window_dates(reference_month, months)
    trades = []
    for row in transactions:
        area = float(row.get("exclusiveArea") or 0)
        if (
            not _valid_transaction(row)
            or (low is not None and area < float(low))
            or (high is not None and area >= float(high))
            or not start <= datetime.date.fromisoformat(str(row["dealDate"])[:10]) <= end
        ):
            continue
        trades.append(row)
    if not trades:
        return [], None
    areas = [float(row.get("exclusiveArea") or 0) for row in trades]
    return trades, statistics.median(areas)


def _leader_price_trades(
    transactions,
    reference_month,
    bucket=DEFAULT_AREA_BUCKET,
):
    """최근 6개월 선택 대표면적 실제 거래와 중앙 전용면적을 반환한다."""
    return _exact_area_trades(
        transactions,
        reference_month,
        LEADER_PRICE_LOOKBACK_MONTHS,
        bucket,
    )


def _leader_adjusted_price(row, target_area=NATIONAL_AREA_TARGET, bucket=NATIONAL_AREA_BUCKET):
    """호환용 헬퍼. 대장 가격은 면적 보정 없이 대표면적 실거래가를 그대로 쓴다."""
    del target_area
    profile = _leader_area_profile(bucket)
    area = float(row.get("exclusiveArea") or 0)
    price = float(row.get("dealAmountManwon") or 0)
    if (
        (profile["min"] is not None and area < float(profile["min"]))
        or (profile["max"] is not None and area >= float(profile["max"]))
        or price <= 0
    ):
        return None
    return price


def _format_area(area):
    if area is None:
        return ""
    return f"{float(area):.1f}".rstrip("0").rstrip(".")


def _format_eok(manwon):
    if manwon is None:
        return ""
    value = float(manwon) / 10000
    return f"{value:.2f}".rstrip("0").rstrip(".") + "억원"


def _market_leader_name(name):
    return re.sub(r"\s*\(\d+\s*단지\)\s*$", "", str(name or "")).strip()


def _weighted_score(values, weights):
    pairs = [
        (float(values[key]), float(weight))
        for key, weight in weights.items()
        if values.get(key) is not None and float(weight) > 0
    ]
    if not pairs:
        return None, 0.0
    available_weight = sum(weight for _value, weight in pairs)
    score = sum(value * weight for value, weight in pairs) / available_weight
    return round(score, 1), round(available_weight * 100, 1)


def _entity_id(entity):
    material = entity.get("dedupeKey") or "|".join(str(entity.get(key) or "") for key in (
        "province", "district", "legalDong", "name",
    ))
    material += "|" + "|".join([apartment_identity.entity_parcel(entity), *(
        str(entity.get(key) or "") for key in apartment_identity.ID_FIELDS
    )])
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]


def _region_matches(value, target):
    value_key = real_estate_search.compact(value)
    target_key = real_estate_search.compact(target)
    if not target_key:
        return True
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
    # 사용자가 '분당구'처럼 시 접두사를 뺀 자치구를 입력한 경우만 허용한다.
    # '양주시'를 '남양주시'에 포함시키는 일반 부분 문자열 비교는 하지 않는다.
    return bool(
        target_key.endswith(("구", "군"))
        and len(target_key) >= 3
        and value_key.endswith(target_key)
    )


def matching_entities(sido, sigungu):
    real_estate_search.presale_catalogue.refresh()
    rows = []
    seen = set()
    for entity in real_estate_search.APARTMENT_MASTER:
        status = str(entity.get("status") or "").strip()
        if (
            entity.get("aggregate")
            or status not in RANKABLE_STATUSES
            or not _region_matches(entity.get("province"), sido)
            or not _region_matches(entity.get("district"), sigungu)
        ):
            continue
        key = _entity_id(entity)
        if key in seen:
            continue
        seen.add(key)
        rows.append(entity)
    return rows


def leader_regions():
    grouped = {}
    for entity in real_estate_search.APARTMENT_MASTER:
        status = str(entity.get("status") or "").strip()
        if entity.get("aggregate") or status not in RANKABLE_STATUSES:
            continue
        sido = str(entity.get("province") or "").strip()
        sigungu = str(entity.get("district") or "").strip()
        if sido and sigungu:
            grouped.setdefault(sido, set()).add(sigungu)
    return [
        {"sido": sido, "sigungu": sorted(values)}
        for sido, values in sorted(grouped.items())
    ]


def _lookback_months(reference_month):
    reference = _parse_reference_month(reference_month)
    current = datetime.date.today().replace(day=1)
    difference = (current.year - reference.year) * 12 + current.month - reference.month
    return max(24, min(60, difference + 14))


def _prefetch_region_months(entities, lookback_months, cache_only):
    if cache_only:
        return
    months = molit_transactions._deal_months(lookback_months)
    entities_by_kind = {}
    for entity in entities:
        for transaction_kind in molit_transactions._transaction_kinds_for_apartment(
            apartment_identity.lookup_name(entity), entity.get("district", ""), entity,
        ):
            entities_by_kind.setdefault(transaction_kind, []).append(entity)
    for transaction_kind, kind_entities in entities_by_kind.items():
        if not molit_transactions.enabled(transaction_kind):
            continue
        lawd_codes = {
            code
            for entity in kind_entities
            for code in molit_transactions.related_lawd_codes(entity.get("lawdCd"))
            if code.isdigit()
        }
        molit_transactions.prefetch_months(
            ((lawd_code, month) for lawd_code in lawd_codes for month in months),
            transaction_kind=transaction_kind,
        )


def _load_transactions(entities, reference_month, cache_only):
    lookback_months = _lookback_months(reference_month)
    loader = molit_transactions.transactions_for_apartment_cached
    rows = []
    for entity in entities:
        # An exception must reach the API's error path. Caching a partial
        # ranking would make a failed lookup look like a zero-trade complex.
        transactions = loader(
            apartment_identity.lookup_name(entity),
            region=entity.get("district", ""),
            area_label="",
            lookback_months=lookback_months,
            entity=entity,
        )
        rows.append((entity, transactions))
    return rows


def _base_metrics(
    entity,
    transactions,
    reference_month,
    bucket,
    *,
    station_lookup=None,
):
    # 대장 페이지의 가격·상승률·거래량·신뢰도를 모두 선택 대표면적의
    # 실제 거래로 계산한다. 면적 환산은 하지 않는다.
    area_profile = _leader_area_profile(bucket)
    trades12, representative_area12 = _exact_area_trades(
        transactions,
        reference_month,
        LEADER_PRICE_FALLBACK_MONTHS,
        bucket,
    )
    trades6, representative_area6 = _leader_price_trades(
        transactions,
        reference_month,
        bucket,
    )
    start24, end24 = _window_dates(reference_month, 24)
    trades24 = [
        row for row in transactions
        if _valid_transaction(row)
        and (
            area_profile["min"] is None
            or float(row.get("exclusiveArea") or 0) >= float(area_profile["min"])
        )
        and (
            area_profile["max"] is None
            or float(row.get("exclusiveArea") or 0) < float(area_profile["max"])
        )
        and start24 <= datetime.date.fromisoformat(str(row["dealDate"])[:10]) <= end24
    ]
    prices = [float(row["dealAmountManwon"]) for row in trades12]
    recent = sorted(trades12, key=lambda trade: trade["dealDate"], reverse=True)[:2]
    latest = recent[0] if recent else {}
    # Expand only this complex and area. Keep the two observed periods
    # separate so a yearly median can never be reported as a six-month one.
    fallback = len(trades6) < LEADER_AREA_MIN_DEALS <= len(trades12)
    price_months = LEADER_PRICE_FALLBACK_MONTHS if fallback else LEADER_PRICE_LOOKBACK_MONTHS
    leader_representative_area = representative_area12 if fallback else representative_area6
    prices6 = [float(row["dealAmountManwon"]) for row in trades6]
    median6 = round(statistics.median(prices6), 1) if prices6 else None
    median12 = round(statistics.median(prices), 1) if prices else None
    ppsm = [_price_per_square_meter(row) for row in trades12]
    ppsm = [value for value in ppsm if value is not None]
    months = {_month_key(row.get("dealDate")) for row in trades12}
    households = int(entity.get("households") or 0)
    count = len(trades12)
    leader_price_count = count if fallback else len(trades6)
    confidence_score, confidence_level, confidence_label, _weight = confidence_for_count(count)
    (
        leader_price_confidence_score,
        leader_price_confidence_level,
        leader_price_confidence_label,
        _leader_price_weight,
    ) = confidence_for_count(leader_price_count)
    monthly_prices = _monthly_medians(
        trades24,
        lambda row: float(row.get("dealAmountManwon") or 0),
    )
    return6m, gap6m = _period_return(monthly_prices, reference_month, 6)
    return12m, gap12m = _period_return(monthly_prices, reference_month, 12)
    approved_at = entity.get("approvedAt")
    planned_move_in_month = entity.get("plannedMoveInMonth")
    status = str(entity.get("status") or "").strip()
    is_presale = status in RANKABLE_PRESALE_STATUSES
    age = (
        planned_move_in_score(planned_move_in_month, reference_month)
        if is_presale and planned_move_in_month
        else age_score(approved_at, reference_month)
    )
    completion_year = int(str(approved_at)[:4]) if str(approved_at)[:4].isdigit() else None
    planned_move_in_label = _month_label(planned_move_in_month)
    age_basis_label = "입주예정월" if is_presale and planned_move_in_month else "준공연월"
    age_display_label = (
        f"입주예정 {planned_move_in_label}"
        if planned_move_in_label
        else (f"{completion_year}년 준공" if completion_year else None)
    )
    shared_scope = entity.get("rankingScope")
    cached_station = {} if shared_scope else (station_lookup or kakao_station_distances.cached_station)(entity) or {}
    station_distance = (
        entity.get("nearestStationDistance")
        if entity.get("nearestStationDistance") is not None
        else cached_station.get("nearestStationDistance")
    )
    station_name = (
        entity.get("nearestStationName")
        or cached_station.get("nearestStationName")
    )
    station_distance_type = (
        entity.get("stationDistanceType")
        or cached_station.get("stationDistanceType")
    )
    station_distance_lower_bound = cached_station.get("stationDistanceLowerBound")
    station_score_distance = (
        station_distance
        if station_distance is not None
        else station_distance_lower_bound
    )
    return {
        # Ranking keys are not registry ids. Detail, map and transaction APIs
        # must receive the same physical identity as direct apartment search.
        "leaderId": _entity_id(entity),
        **({"transactionScope": shared_scope} if shared_scope else {}),
        "apartmentId": str(entity.get("apartmentId") or ""),
        "kaptCode": str(entity.get("kaptCode") or ""),
        "complexNo": str(entity.get("complexNo") or ""),
        "legalDong": entity.get("legalDong", ""),
        "jibun": apartment_identity.entity_parcel(entity),
        "lawdCd": entity.get("lawdCd", ""),
        "apartmentName": apartment_identity.lookup_name(entity),
        "marketLeaderName": entity.get("displayName") or _market_leader_name(entity.get("name", "")),
        "sido": entity.get("province", ""),
        "sigungu": entity.get("district", ""),
        "dong": entity.get("legalDong", ""),
        "address": entity.get("address", ""),
        "status": status or None,
        "householdCount": households or None,
        "completionYear": completion_year,
        "plannedMoveInMonth": planned_move_in_month or None,
        "ageBasisLabel": age_basis_label if age is not None else None,
        "ageDisplayLabel": age_display_label,
        "brand": entity.get("brand") or None,
        "latitude": entity.get("latitude") or cached_station.get("latitude"),
        "longitude": entity.get("longitude") or cached_station.get("longitude"),
        "nearestStationName": station_name or None,
        "nearestStationDistance": station_distance,
        "nearestStationLatitude": cached_station.get("nearestStationLatitude"),
        "nearestStationLongitude": cached_station.get("nearestStationLongitude"),
        "stationDistanceLowerBound": station_distance_lower_bound,
        "stationDistanceType": station_distance_type or None,
        "stationDistanceSource": (
            entity.get("stationDistanceSource")
            or cached_station.get("stationDistanceSource")
        ),
        "stationDistanceUpdatedAt": cached_station.get("stationDistanceUpdatedAt"),
        "medianPrice12m": median12,
        "leaderPrice": median12 if fallback else median6,
        "leaderPrice6m": median6,
        "leaderPrice12m": median12,
        "leaderPriceFallback": fallback,
        "priceLookbackMonths": price_months,
        "leaderRepresentativeArea": (
            round(float(leader_representative_area), 2)
            if leader_representative_area is not None else None
        ),
        "leaderRepresentativeMedianPrice6m": median6,
        "leaderRepresentativeMedianPrice12m": median12,
        "leaderPriceAdjustmentTargetArea": area_profile["target"],
        "leaderPriceAdjustmentExponent": LEADER_PRICE_AREA_EXPONENT,
        "leaderPriceBasisLabel": area_profile["label"].replace("최근 6개월", f"최근 {price_months}개월"),
        "leaderPriceTransactionCount": leader_price_count,
        "leaderPriceTransactionCount6m": len(trades6),
        "leaderPriceTransactionCount12m": count,
        "leaderPriceConfidenceScore": leader_price_confidence_score,
        "leaderPriceConfidenceLevel": leader_price_confidence_level,
        "leaderPriceConfidenceLabel": leader_price_confidence_label,
        "medianPricePerSquareMeter12m": round(statistics.median(ppsm), 1) if ppsm else None,
        "transactionCount12m": count,
        "averagePrice12m": statistics.fmean(prices) if prices else None,
        "latestDealPriceEok": float(latest["dealAmountManwon"]) / 10000 if latest else None,
        "latestDealDate": latest.get("dealDate"),
        "latestDealArea": latest.get("exclusiveArea"),
        "latestDealFloor": latest.get("floor"),
        "previousDealPriceEok": float(recent[1]["dealAmountManwon"]) / 10000 if len(recent) > 1 else None,
        "transactionTurnover12m": round(count / households * 100, 3) if households else None,
        "activeTransactionMonths12m": len(months),
        "activeTransactionMonthRatio12m": round(len(months) / 12 * 100, 1),
        "return6m": return6m,
        "return12m": return12m,
        "returnGapMonths6m": gap6m,
        "returnGapMonths12m": gap12m,
        "latestTransactionMonth": max(months) if months else None,
        "leadershipMissingReason": _leadership_missing_reason(
            monthly_prices,
            reference_month,
        ),
        "dataConfidenceScore": confidence_score,
        "confidenceLevel": confidence_level,
        "confidenceLabel": confidence_label,
        "ageScore": age,
        "stationScore": station_score(station_score_distance),
        "brandScore": SETTINGS.get("brandScores", {}).get(str(entity.get("brand") or "")) or None,
        "_trades12": trades12,
        "_trades24": trades24,
        "_leaderPriceTrades6": trades6,
        "_leaderPriceTrades12": trades12,
    }


def _apply_percentile(metrics, source_field, target_field):
    ranks = percentile_ranks([row.get(source_field) for row in metrics])
    for row, rank in zip(metrics, ranks):
        row[target_field] = rank


def _district_price_medians(metrics):
    prices = [
        float(trade["dealAmountManwon"])
        for row in metrics for trade in row["_trades12"]
    ]
    ppsm = [
        _price_per_square_meter(trade)
        for row in metrics for trade in row["_trades12"]
    ]
    ppsm = [value for value in ppsm if value is not None]
    return (
        statistics.median(prices) if prices else None,
        statistics.median(ppsm) if ppsm else None,
    )


def _district_leader_price_median(metrics):
    prices = [
        float(row["leaderPrice6m"])
        for row in metrics
        if row.get("leaderPrice6m") is not None
    ]
    return statistics.median(prices) if prices else None


def _district_returns(metrics, reference_month):
    trades = [trade for row in metrics for trade in row["_trades24"]]
    monthly = _monthly_medians(
        trades,
        lambda row: float(row.get("dealAmountManwon") or 0),
    )
    return (
        _period_return(monthly, reference_month, 6)[0],
        _period_return(monthly, reference_month, 12)[0],
    )


def _score_metrics(metrics, reference_month):
    weights = SETTINGS["weights"]
    district_price, district_ppsm = _district_price_medians(metrics)
    district_leader_price = _district_leader_price_median(metrics)
    district_return6m, district_return12m = _district_returns(metrics, reference_month)
    for row in metrics:
        row["adjustedMedianPrice12m"] = adjusted_price(
            row["medianPrice12m"], district_price, row["transactionCount12m"],
        )
        row["adjustedMedianPricePerSquareMeter12m"] = adjusted_price(
            row["medianPricePerSquareMeter12m"], district_ppsm, row["transactionCount12m"],
        )
        row["adjustedLeaderPrice6m"] = adjusted_price(
            row["leaderPrice6m"],
            district_leader_price,
            row["leaderPriceTransactionCount6m"],
        )
        row["adjustedLeaderPrice12m"] = row["adjustedMedianPrice12m"]
        row["districtReturn6m"] = district_return6m
        row["districtReturn12m"] = district_return12m
        row["relativeReturn6m"] = (
            round(row["return6m"] - district_return6m, 2)
            if row["return6m"] is not None and district_return6m is not None
            else None
        )
        row["relativeReturn12m"] = (
            round(row["return12m"] - district_return12m, 2)
            if row["return12m"] is not None and district_return12m is not None
            else None
        )

    _apply_percentile(metrics, "adjustedMedianPrice12m", "medianPricePercentile")
    _apply_percentile(
        metrics,
        "adjustedMedianPricePerSquareMeter12m",
        "medianPricePerSquareMeterPercentile",
    )
    _apply_percentile(metrics, "leaderPrice", "leaderPricePercentile")
    _apply_percentile(metrics, "return6m", "return6mPercentile")
    _apply_percentile(metrics, "return12m", "return12mPercentile")
    _apply_percentile(metrics, "transactionTurnover12m", "transactionTurnoverPercentile")
    _apply_percentile(metrics, "activeTransactionMonthRatio12m", "activeTransactionMonthsPercentile")
    _apply_percentile(metrics, "householdCount", "householdScore")

    for row in metrics:
        row["priceScore"] = row["leaderPricePercentile"]
        row["priceScoreCoverage"] = 100.0 if row["priceScore"] is not None else 0.0
        row["leadershipScore"], row["leadershipScoreCoverage"] = _weighted_score({
            "return6m": row["return6mPercentile"],
        }, weights["leadership"])
        row["liquidityScore"], row["liquidityScoreCoverage"] = _weighted_score({
            "transactionTurnover": row["transactionTurnoverPercentile"],
            "activeTransactionMonths": row["activeTransactionMonthsPercentile"],
        }, weights["liquidity"])
        row["overallScore"], row["overallScoreCoverage"] = _weighted_score({
            "price": row["priceScore"],
            "leadership": row["leadershipScore"],
            "liquidity": row["liquidityScore"],
            "age": row["ageScore"],
            "station": row["stationScore"],
        }, weights["overall"])
        row["residenceScore"], row["residenceScoreCoverage"] = _weighted_score({
            "station": row["stationScore"],
            "age": row["ageScore"],
            "price": row["priceScore"],
            "liquidity": row["liquidityScore"],
            "household": row["householdScore"],
        }, weights["residence"])
        is_new_build = (
            row.get("status") in RANKABLE_PRESALE_STATUSES
            or (
                row["completionYear"] is not None
                and _parse_reference_month(reference_month).year - row["completionYear"] <= 3
            )
        )
        row["isNewBuild"] = is_new_build
        if is_new_build:
            row["newBuildScore"], row["newBuildScoreCoverage"] = _weighted_score({
                "price": row["priceScore"],
                "liquidity": row["liquidityScore"],
                "station": row["stationScore"],
                "household": row["householdScore"],
                "brand": row["brandScore"],
            }, weights["newBuild"])
        else:
            row["newBuildScore"], row["newBuildScoreCoverage"] = None, 0.0
        row["_expectedValueRaw"], row["valueExpectationCoverage"] = _weighted_score({
            "station": row["stationScore"],
            "age": row["ageScore"],
            "household": row["householdScore"],
            "liquidity": row["liquidityScore"],
        }, weights["valueExpectation"])

    _apply_percentile(metrics, "_expectedValueRaw", "expectedValuePercentile")
    for row in metrics:
        if row["expectedValuePercentile"] is None or row["priceScore"] is None:
            row["valueGap"] = None
            row["valueScore"] = None
        else:
            row["valueGap"] = round(row["expectedValuePercentile"] - row["priceScore"], 1)
            row["valueScore"] = round(max(0, min(100, 50 + row["valueGap"] / 2)), 1)
        row["calculationVersion"] = CALCULATION_VERSION


def _top_percent(percentile):
    if percentile is None:
        return None
    return max(1, min(100, int(math.ceil(100 - float(percentile)))))


def _reason_candidates(row, category):
    reasons = []
    price_top = _top_percent(row.get("priceScore"))
    if price_top is not None:
        leader_price = _format_eok(row.get("leaderPrice"))
        basis = row.get("leaderPriceBasisLabel") or AREA_BUCKETS[row["areaBucket"]]["label"]
        reasons.append((
            "price",
            row.get("priceScore") or 0,
            f"{basis} {leader_price} · {row.get('rankingRegionLabel') or row['sigungu']} 상위 {price_top}%",
        ))
    if category == "leadership" and row.get("return6m") is not None:
        reasons.append((
            "growth",
            200,
            f"최근 6개월 상승률 {float(row['return6m']):.1f}%",
        ))
    else:
        growth_top = _top_percent(row.get("leadershipScore"))
        if growth_top is not None:
            reasons.append((
                "leadership",
                row.get("leadershipScore") or 0,
                f"6개월 상승률 순위 상위 {growth_top}%",
            ))
    turnover_top = _top_percent(row.get("transactionTurnoverPercentile"))
    if turnover_top is not None:
        reasons.append(("liquidity", row.get("liquidityScore") or 0, f"세대수 대비 거래 회전율 상위 {turnover_top}%"))
    active_months = int(row.get("activeTransactionMonths12m") or 0)
    if active_months:
        reasons.append(("active", row.get("activeTransactionMonthsPercentile") or 0, f"최근 12개월 중 {active_months}개월에서 거래 발생"))
    if row.get("ageScore") == 100:
        reasons.append(("age", 100, row.get("ageDisplayLabel") or "준공 5년 이하 신축 단지"))
    if row.get("nearestStationDistance") is not None:
        distance_type = "도보거리" if row.get("stationDistanceType") == "walking" else "직선거리"
        reasons.append(("station", row.get("stationScore") or 0, f"가장 가까운 지하철역까지 {distance_type} {float(row['nearestStationDistance']):,.0f}m"))
    elif row.get("stationDistanceLowerBound") is not None:
        reasons.append((
            "station",
            row.get("stationScore") or 0,
            f"반경 {float(row['stationDistanceLowerBound']) / 1000:g}km 안에 지하철역 없음",
        ))
    if category == "value" and row.get("valueGap") is not None:
        reasons.append(("value", 120, f"입지·상품성 기대 순위가 가격 순위보다 {row['valueGap']:.1f}점 높음"))
    priorities = {
        "overall": ["price", "leadership", "liquidity", "age", "station", "active"],
        "price": ["price", "liquidity", "active", "age", "station", "leadership"],
        "leadership": ["growth", "active", "liquidity", "price", "age", "station"],
        "residence": ["station", "age", "price", "liquidity", "active", "leadership"],
        "new_build": ["age", "price", "liquidity", "station", "active", "leadership"],
        "value": ["value", "station", "age", "liquidity", "active", "price"],
    }
    order = {key: index for index, key in enumerate(priorities[category])}
    reasons.sort(key=lambda item: (order.get(item[0], 99), -item[1]))
    return [text for _kind, _impact, text in reasons[:MAX_REASON_COUNT]]


def _warnings(row, category=None):
    warnings = []
    if row.get("status") in RANKABLE_PRESALE_STATUSES:
        warnings.append(
            f"{row['status']} 단지로 국토교통부 분양권·입주권 실거래를 기준으로 계산했습니다."
        )
    count = int(
        (
            row.get("leaderPriceTransactionCount")
            if category == "price"
            else row.get("transactionCount12m")
        )
        or 0
    )
    if count <= 1:
        period = row["priceLookbackMonths"] if category == "price" else 12
        warnings.append(f"최근 {period}개월 기준 거래가 1건 이하라 해당 순위에서 제외됩니다.")
    elif count < 5:
        period = row["priceLookbackMonths"] if category == "price" else 12
        warnings.append(f"최근 {period}개월 기준 거래가 {count}건으로 가격 신뢰도가 낮습니다.")
    if row.get("stationScore") is None:
        warnings.append("지하철 거리 데이터가 없어 역 접근성은 점수에서 제외했습니다.")
    if row.get("leadershipScore") is None:
        warnings.append(
            row.get("leadershipMissingReason")
            or "6개월 가격 비교 데이터가 부족해 상승률을 계산하지 못했습니다."
        )
    if row.get("ageScore") is None:
        missing_age_label = "입주예정월" if row.get("status") in RANKABLE_PRESALE_STATUSES else "준공연도"
        warnings.append(f"{missing_age_label} 데이터가 없어 연식은 점수에서 제외했습니다.")
    if row.get("householdCount") is None:
        warnings.append("세대수 데이터가 없어 거래 회전율과 규모 점수 일부를 계산하지 못했습니다.")
    if int(row.get("returnGapMonths6m") or 0) >= 3:
        warnings.append("월별 거래 간격이 길어 상승률의 신뢰도가 낮습니다.")
    if row.get("isNewBuild") and count < 5:
        warnings.append("입주 초기 단지로 장기 가격 흐름 데이터가 부족합니다.")
    return warnings


def _eligible(row, category):
    count = int(row.get("transactionCount12m") or 0)
    if row.get(CATEGORY_FIELDS[category]) is None:
        return False
    if category == "price":
        return int(row.get("leaderPriceTransactionCount") or 0) >= LEADER_AREA_MIN_DEALS
    if category == "new_build":
        return bool(row.get("isNewBuild") and count >= 1)
    if count < 2:
        return False
    if category == "leadership":
        return count >= 5 and row.get("return6m") is not None
    if category == "value":
        return (
            count >= 5
            and row.get("expectedValuePercentile") is not None
            and row.get("expectedValuePercentile") >= 50
        )
    return True


def _public_item(row, category, rank):
    score_field = CATEGORY_FIELDS[category]
    item = {
        key: value for key, value in row.items()
        if not key.startswith("_") and key not in {"areaBucket"}
    }
    item.update({
        "rank": rank,
        "score": (
            row.get("return6m")
            if category == "leadership"
            else row.get(score_field)
        ),
        "rankingTransactionCount": (
            row.get("leaderPriceTransactionCount")
            if category == "price"
            else row.get("transactionCount12m")
        ),
        "rankingTransactionCount12m": (
            row.get("leaderPriceTransactionCount")
            if category == "price"
            else row.get("transactionCount12m")
        ),
        "rankingConfidenceLevel": (
            row.get("leaderPriceConfidenceLevel")
            if category == "price"
            else row.get("confidenceLevel")
        ),
        "rankingConfidenceLabel": (
            row.get("leaderPriceConfidenceLabel")
            if category == "price"
            else row.get("confidenceLabel")
        ),
        "category": category,
        "categoryLabel": CATEGORY_LABELS[category],
        "reasons": _reason_candidates(row, category),
        "warnings": _warnings(row, category),
        "scores": {
            "price": row.get("priceScore"),
            "leadership": row.get("leadershipScore"),
            "liquidity": row.get("liquidityScore"),
            "age": row.get("ageScore"),
            "station": row.get("stationScore"),
            "household": row.get("householdScore"),
        },
    })
    return item


def _rank_category(metrics, category, limit):
    score_field = CATEGORY_FIELDS[category]
    rows = [row for row in metrics if _eligible(row, category)]
    if category == "price":
        rows.sort(key=lambda row: (
            -float(row.get("leaderPrice") or 0),
            -float(row.get("leaderPriceConfidenceScore") or 0),
            -int(row.get("leaderPriceTransactionCount") or 0),
            str(row.get("apartmentName") or ""),
        ))
    elif category == "leadership":
        rows.sort(key=lambda row: (
            -float(row.get("return6m") or 0),
            -float(row.get("dataConfidenceScore") or 0),
            -int(row.get("transactionCount12m") or 0),
            -float(row.get("priceScore") or 0),
            str(row.get("apartmentName") or ""),
        ))
    else:
        rows.sort(key=lambda row: (
            -float(row.get(score_field) or 0),
            -float(row.get("dataConfidenceScore") or 0),
            -int(row.get("transactionCount12m") or 0),
            -float(row.get("priceScore") or 0),
            str(row.get("apartmentName") or ""),
        ))
    return [
        _public_item(row, category, index)
        for index, row in enumerate(rows[:limit], 1)
    ]


def _ranking_pairs(entity_transactions):
    """Rank a reviewed joint filing once, separately from numbered sales."""
    groups = {}
    for entity, transactions in entity_transactions:
        scope = molit_transactions.transaction_scope_for_entity(entity)
        if not scope:
            yield entity, transactions
            continue
        individual = []
        for trade in transactions:
            if not molit_transactions.is_shared_trade(scope, trade):
                individual.append(trade)
                continue
            # A shared filing has no individual id, building, station or map pin.
            key = scope["id"]
            if key not in groups:
                groups[key] = ({
                    "name": scope["label"], "dedupeKey": key,
                    "province": entity.get("province"), "district": entity.get("district"),
                    "lawdCd": entity.get("lawdCd"), "legalDong": scope["legalDong"],
                    "jibun": scope["jibun"],
                    "rankingScope": molit_transactions._public_transaction_scope(scope),
                }, [])
            groups[key][1].append(trade)
        yield entity, individual
    for group, trades in groups.values():
        yield group, molit_transactions._dedupe_transactions(trades)


def calculate_rankings_from_pairs(
    sido,
    sigungu,
    entity_transactions,
    area_bucket_value=DEFAULT_AREA_BUCKET,
    reference_month=None,
    limit=DEFAULT_LIMIT,
    *,
    station_lookup=None,
):
    if area_bucket_value not in AREA_BUCKETS:
        raise ValueError("지원하지 않는 면적 구간입니다.")
    reference = _parse_reference_month(reference_month).strftime("%Y-%m")
    entity_transactions = list(entity_transactions)
    entities = [entity for entity, _transactions in entity_transactions]
    metrics = [
        _base_metrics(
            entity,
            transactions,
            reference,
            area_bucket_value,
            station_lookup=station_lookup,
        )
        for entity, transactions in _ranking_pairs(entity_transactions)
    ]
    for row in metrics:
        row["areaBucket"] = area_bucket_value
        row["rankingRegionLabel"] = sigungu or f"{sido} 전체"
    _score_metrics(metrics, reference)
    rankings = {
        category: _rank_category(
            metrics,
            category,
            max(1, min(int(limit or DEFAULT_LIMIT), MAX_RESULT_LIMIT)),
        )
        for category in CATEGORY_FIELDS
    }
    trade_complex_count = sum(1 for row in metrics if row["transactionCount12m"] > 0)
    eligible_complex_count = sum(1 for row in metrics if row["transactionCount12m"] >= 2)
    leader_price_trade_complex_count = sum(
        1 for row in metrics
        if row["leaderPriceTransactionCount12m"] > 0
    )
    leader_price_eligible_complex_count = sum(
        1 for row in metrics
        if row["leaderPriceTransactionCount"] >= LEADER_AREA_MIN_DEALS
    )
    leadership_eligible_complex_count = sum(
        1 for row in metrics
        if _eligible(row, "leadership")
    )
    warnings = []
    if not entities:
        warnings.append("해당 지역에 등록된 아파트 단지가 없습니다.")
    elif not trade_complex_count:
        warnings.append("해당 면적 구간의 최근 거래가 없습니다.")
    elif not eligible_complex_count:
        warnings.append("최근 거래가 부족해 신뢰도 높은 대장 단지를 선정하기 어렵습니다.")
    return {
        "region": {"sido": sido, "sigungu": sigungu},
        "referenceMonth": reference,
        "areaBucket": area_bucket_value,
        "areaBucketLabel": AREA_BUCKETS[area_bucket_value]["label"],
        "areaTarget": _leader_area_profile(area_bucket_value)["target"],
        "leaderPriceBasisLabel": _leader_area_profile(area_bucket_value)["label"],
        "calculationVersion": CALCULATION_VERSION,
        "lookbackMonths": 12,
        "priceLookbackMonths": LEADER_PRICE_LOOKBACK_MONTHS,
        "priceFallbackLookbackMonths": LEADER_PRICE_FALLBACK_MONTHS,
        "leaderPriceFallbackComplexCount": sum(row["leaderPriceFallback"] for row in metrics),
        "stationDistanceBasis": (
            "카카오 Local API 좌표 기준 직선거리"
            f"(반경 {config.KAKAO_STATION_RADIUS_METERS / 1000:g}km 미탐지 시 거리 하한 반영)"
            if any(row.get("stationDistanceLowerBound") is not None for row in metrics)
            else (
                "카카오 Local API 좌표 기준 직선거리"
                if any(row.get("stationScore") is not None for row in metrics)
                else None
            )
        ),
        "complexCount": len(entities),
        "tradeComplexCount": trade_complex_count,
        "eligibleComplexCount": eligible_complex_count,
        "leaderPriceTradeComplexCount": leader_price_trade_complex_count,
        "leaderPriceEligibleComplexCount": leader_price_eligible_complex_count,
        "leadershipEligibleComplexCount": leadership_eligible_complex_count,
        "rankings": rankings,
        "warnings": warnings,
        "dataAvailability": {
            "transactions": bool(trade_complex_count),
            "completionYear": any(row.get("completionYear") is not None for row in metrics),
            "plannedMoveInMonth": any(row.get("plannedMoveInMonth") for row in metrics),
            "households": any(row.get("householdCount") is not None for row in metrics),
            "stationDistance": any(row.get("stationScore") is not None for row in metrics),
            "brand": any(row.get("brandScore") is not None for row in metrics),
        },
    }


def calculate_rankings(
    sido,
    sigungu,
    area_bucket_value=DEFAULT_AREA_BUCKET,
    reference_month=None,
    limit=DEFAULT_LIMIT,
    cache_only=False,
):
    reference = _parse_reference_month(reference_month).strftime("%Y-%m")
    master = real_estate_search.APARTMENT_MASTER
    entities = matching_entities(sido, sigungu)
    _prefetch_region_months(entities, _lookback_months(reference), cache_only)
    if not cache_only:
        real_estate_search.presale_catalogue.refresh()
        if master is not real_estate_search.APARTMENT_MASTER:
            entities = matching_entities(sido, sigungu)
    return calculate_rankings_from_pairs(
        sido,
        sigungu,
        _load_transactions(entities, reference, cache_only),
        area_bucket_value=area_bucket_value,
        reference_month=reference,
        limit=limit,
    )


def _cache_path(
    sido,
    sigungu,
    area_bucket_value,
    reference_month,
):
    material = "|".join((
        CALCULATION_VERSION,
        IDENTITY_SCHEMA_VERSION,
        "price-display-v2",
        sido,
        sigungu,
        area_bucket_value,
        reference_month,
        kakao_station_distances.cache_revision(),
        shared_data.data_revision(),
        molit_transactions.catalogue_revision(),
    ))
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{digest}.json"


def get_leaders(
    sido,
    sigungu,
    area_bucket_value=DEFAULT_AREA_BUCKET,
    reference_month=None,
    category=DEFAULT_CATEGORY,
    limit=DEFAULT_LIMIT,
    force=False,
    cache_only=False,
):
    if category not in CATEGORY_FIELDS:
        raise ValueError("지원하지 않는 대장 카테고리입니다.")
    reference = _parse_reference_month(reference_month).strftime("%Y-%m")
    real_estate_search.presale_catalogue.refresh()
    path = _cache_path(
        sido,
        sigungu,
        area_bucket_value,
        reference,
    )
    payload = None
    if path.exists() and not force:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
    if payload is None:
        payload = calculate_rankings(
            sido,
            sigungu,
            area_bucket_value=area_bucket_value,
            reference_month=reference,
            # 같은 계산을 재사용해도 먼저 조회한 개수가 다음 응답을 자르지 않게 한다.
            limit=MAX_RESULT_LIMIT,
            cache_only=cache_only,
        )
        if not cache_only and real_estate_search.presale_catalogue.ready():
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
    response = {key: value for key, value in payload.items() if key != "rankings"}
    response["category"] = category
    response["categoryLabel"] = CATEGORY_LABELS[category]
    category_items = payload.get("rankings", {}).get(category) or []
    response["items"] = category_items[
        :max(1, min(int(limit or DEFAULT_LIMIT), MAX_RESULT_LIMIT))
    ]
    response["warnings"] = list(payload.get("warnings") or [])
    if category == "price":
        if not int(payload.get("leaderPriceTradeComplexCount") or 0):
            response["warnings"].insert(
                0,
                "수집된 자료에서 최근 12개월 동안 선택한 면적의 정상 거래를 찾지 못했어요.",
            )
        elif not int(payload.get("leaderPriceEligibleComplexCount") or 0):
            response["warnings"].insert(
                0,
                "선택한 면적은 최근 12개월 동안 정상 거래가 2건 이상인 단지가 없습니다.",
            )
    elif category == "leadership" and not int(payload.get("leadershipEligibleComplexCount") or 0):
        response["warnings"].insert(
            0,
            "최근 12개월 거래가 5건 이상이고 6개월 상승률을 계산할 수 있는 단지가 없습니다.",
        )
    return response


def apartment_detail(
    apartment_id,
    sido,
    sigungu,
    area_bucket_value,
    reference_month=None,
):
    payload = calculate_rankings(
        sido,
        sigungu,
        area_bucket_value=area_bucket_value,
        reference_month=reference_month,
        limit=20,
        cache_only=True,
    )
    found = {}
    for category, items in payload["rankings"].items():
        for item in items:
            if apartment_id and apartment_id in (item.get("apartmentId"), item.get("leaderId")):
                found.setdefault("apartment", item)
                found.setdefault("categoryRanks", {})[category] = item["rank"]
    if not found:
        return None
    return {
        **found,
        "region": payload["region"],
        "referenceMonth": payload["referenceMonth"],
        "areaBucket": payload["areaBucket"],
        "calculationVersion": CALCULATION_VERSION,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="지역별 대장아파트 순위를 계산합니다.")
    parser.add_argument("--sido", default="")
    parser.add_argument("--sigungu", default="")
    parser.add_argument("--reference-month", default="")
    parser.add_argument("--area-bucket", default=DEFAULT_AREA_BUCKET, choices=AREA_BUCKETS)
    parser.add_argument("--category", default=DEFAULT_CATEGORY, choices=CATEGORY_FIELDS)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--cache-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.sido:
        parser.error("--sido를 입력해 주세요.")
    payload = get_leaders(
        args.sido,
        args.sigungu,
        area_bucket_value=args.area_bucket,
        reference_month=args.reference_month,
        category=args.category,
        limit=args.limit,
        force=True,
        cache_only=args.cache_only or args.dry_run,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
