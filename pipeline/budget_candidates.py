"""Budget-based apartment candidate filtering for the real estate MVP."""
import copy
import csv
import datetime
import difflib
import os
import re
import threading
import weakref
from collections import OrderedDict
from contextlib import nullcontext

import config
import apartment_identity
import apartment_reconstruction
import building_register_identity
import education_environment
import kakao_station_distances
import location_scores
import market_indicators
import molit_transactions
import momentum_signals
import naver_complex
import verdicts
import policy_evaluator
import price_valuation
import price_comparison_cache
import real_estate_search
import region_adjacency
import report_price_comparison
import shared_data
import supply_forecast
import future_transformation
import planned_rail
import typesafe_jev

PRICE_BANDS_CSV = config.ROOT / "data" / "apartment_price_bands.csv"
MOLIT_PRICE_BANDS_CSV = config.ROOT / "data" / "seoul_small_apartment_price_bands.csv"
PRICE_BAND_CSV_PATHS = [PRICE_BANDS_CSV, MOLIT_PRICE_BANDS_CSV]
VERIFIED_PRICE_SOURCES = {"molit", "molit_csv", "molit_reference"}
MIN_PURCHASE_POWER_RATIO = 0.98
MAX_PURCHASE_POWER_RATIO = 1.03
# 앱의 후보 한 페이지 크기(CANDIDATE_PAGE_SIZE)와 같다.
FIRST_LOOK_FUTURE_ROW_LIMIT = 10
# v11: 최근 거래를 제외한 매수 판단 밴드 가격대가 모든 후보 응답에 포함된다.
# v12: 주간 가격지수 보정에 쓰는 거래 목록(valuationTrades)이 후보 응답에 포함된다.
CANDIDATE_RESULT_SCHEMA_VERSION = 21
_ENTITY_LOOKUP = None
_ENTITY_LOOKUP_MASTER = None
_PARCEL_LOOKUP = None
GENERIC_APARTMENT_NAMES = {
    "현대", "삼성", "한신", "우성", "대우", "대림", "동아", "한양", "극동",
    "한마을", "주공", "신동아", "두산", "벽산", "쌍용", "롯데",
}
RENTAL_APARTMENT_MARKERS = (
    "임대", "lh", "엘에이치", "행복주택", "국민임대", "영구임대", "공공임대",
    "민간임대", "공공지원", "매입임대", "전세임대", "장기전세", "엔에이치에프",
)

SEOUL_DISTRICTS = {
    "강남구", "강동구", "강북구", "강서구", "관악구", "광진구", "구로구", "금천구",
    "노원구", "도봉구", "동대문구", "동작구", "마포구", "서대문구", "서초구", "성동구",
    "성북구", "송파구", "양천구", "영등포구", "용산구", "은평구", "종로구", "중구", "중랑구",
}
GYEONGGI_REGIONS = {
    "가평군", "고양덕양구", "고양일산동구", "고양일산서구", "고양시", "과천시", "광명시", "광주시",
    "구리시", "군포시", "김포시", "남양주시", "동두천시", "부천소사구", "부천오정구", "부천원미구",
    "부천시", "성남분당구", "성남수정구", "성남중원구", "성남시", "수원권선구", "수원영통구",
    "수원장안구", "수원팔달구", "수원시", "시흥시", "안산단원구", "안산상록구", "안산시",
    "안성시", "안양동안구", "안양만안구", "안양시", "양주시", "양평군", "여주시", "연천군",
    "오산시", "용인기흥구", "용인수지구", "용인처인구", "용인시", "의왕시", "의정부시",
    "이천시", "파주시", "평택시", "포천시", "하남시", "화성시",
}
GYEONGGI_REGION_KEYS = {real_estate_search.compact(item) for item in GYEONGGI_REGIONS}
# 인천은 광역시라 자치구가 시 바로 아래 붙는다. 그런데 `중구`가 서울과 겹쳐서
# 맨 이름만으로는 어느 중구인지 알 수 없다. 그래서 경기도의 `성남분당구`처럼
# 시 이름을 앞에 붙인 형태를 표준으로 쓴다. 겹치지 않는 `연수구`, `부평구`
# 같은 이름은 접두사 없이도 아래 일반 경로에서 매칭된다.
INCHEON_DISTRICTS = {
    "강화군", "계양구", "남동구", "동구", "미추홀구",
    "부평구", "서구", "연수구", "옹진군", "중구",
}
INCHEON_REGIONS = {f"인천{district}" for district in INCHEON_DISTRICTS}
INCHEON_REGION_KEYS = {real_estate_search.compact(item) for item in INCHEON_REGIONS}
INCHEON_BROAD_KEYS = {
    real_estate_search.compact(item) for item in ("인천", "인천시", "인천광역시")
}
# 서울과 인천에 같은 이름의 자치구가 있다(중구). 맨 이름으로 요청하면 기존처럼
# 서울로 읽고, 인천 쪽을 원하면 `인천중구`라고 써야 한다. 이렇게 하지 않으면
# 서울 중구를 검토하던 사람의 후보 목록에 인천 단지가 섞여 들어간다.
AMBIGUOUS_DISTRICT_KEYS = {
    real_estate_search.compact(item)
    for item in (SEOUL_DISTRICTS & INCHEON_DISTRICTS)
}
BROAD_REGION_KEYS = {
    real_estate_search.compact(item)
    for item in ("서울", "서울시", "서울특별시", "경기", "경기도", "인천", "인천시", "인천광역시")
}


def _name_variants(key):
    """행정구역 이름과 접미사(시·구·군)를 뗀 형태를 함께 돌려준다."""
    variants = {key}
    if key.endswith(("시", "구", "군")) and len(key) > 2:
        variants.add(key[:-1])
    return variants


# 실재하는 시·군·구 이름 목록. 서로 다른 지역이 부분 문자열로 겹칠 때
# 오탐을 걸러내는 기준으로 쓴다.
KNOWN_REGION_STEMS = {
    variant
    for item in (SEOUL_DISTRICTS | GYEONGGI_REGIONS | INCHEON_REGIONS | INCHEON_DISTRICTS)
    for variant in _name_variants(real_estate_search.compact(item))
}


def _has_verified_price(row):
    return (
        row.get("priceSource") in VERIFIED_PRICE_SOURCES
        and row.get("priceIdentityVerified") is True
    )

PURPOSE_LABELS = {
    "live": "실거주",
    "move": "갈아타기",
    "invest": "투자 검토",
}

PRIORITY_LABELS = {
    "transport": "교통·접근성",
    "school": "학군",
    "newer": "신축·브랜드",
    "price_buffer": "예산 여유",
    "undervalued": "예산 여유",
}

PRICE_STRATEGY_LABELS = {
    "balanced": "예산 균형",
    "buffer": "예산 여유",
    "stretch": "상한 활용",
}

MOVE_TIMING_LABELS = {
    "within_1y": "1년 안",
    "within_3y": "3년 안",
    "flexible": "시기 미정",
}

# 지도 경로 API가 없는 첫 MVP에서 사용하는 권역 단위의 1차 적합도다.
# 실제 이동시간처럼 보이지 않도록 결과에도 '권역 기준'과 재확인 문구를 함께 노출한다.
COMMUTE_AFFINITY = [
    {
        "aliases": ("강남", "강남역", "역삼", "선릉", "삼성", "판교"),
        "regions": {
            "강남구": 12, "성남분당구": 11, "성남수정구": 8, "송파구": 8,
            "강동구": 6, "서초구": 9, "화성시": 4,
        },
    },
    {
        "aliases": ("광화문", "종로", "서울역", "시청", "을지로"),
        "regions": {
            "종로구": 12, "마포구": 9, "성동구": 8, "용산구": 10,
            "양천구": 5, "동대문구": 7,
        },
    },
    {
        "aliases": ("여의도", "마포", "공덕"),
        "regions": {
            "마포구": 12, "영등포구": 12, "용산구": 8, "양천구": 8,
            "종로구": 7, "광명시": 7,
        },
    },
    {
        "aliases": ("잠실", "송파"),
        "regions": {
            "송파구": 12, "강동구": 10, "성남수정구": 8, "성남분당구": 7,
            "광진구": 7, "화성시": 4,
        },
    },
]


def _float_value(value):
    try:
        return float(str(value or "").replace(",", "").strip())
    except ValueError:
        return 0.0


def _candidate_purchase_cap_price(row):
    """Use the reported deal first. Estimates are only a fallback without a deal."""
    latest = _float_value(row.get("latestDealPriceEok")) or _float_value(row.get("lastObservedDealPriceEok"))
    if latest > 0:
        return latest
    recent3_price = (
        _float_value(row.get("recent3AdjustedAveragePriceEok"))
        or _float_value(row.get("recent3AveragePriceEok"))
    )
    prices = [
        recent3_price,
        _float_value(row.get("estimatedMidPriceEok")),
        _float_value(row.get("currentEstimateMidPriceEok")),
        _float_value(row.get("midPriceEok")),
        _float_value(row.get("averagePriceEok")),
    ]
    actionable_prices = [price for price in prices if price > 0]
    if not actionable_prices:
        fallback = (
            _float_value(row.get("maxPriceEok"))
            or _float_value(row.get("minPriceEok"))
        )
        if fallback > 0:
            actionable_prices.append(fallback)
    return max(actionable_prices, default=0.0)


def _candidate_over_purchase_cap(row, budget_eok):
    cap_price = _candidate_purchase_cap_price(row)
    return bool(
        cap_price
        and _fit_status(cap_price, budget_eok)[0] == "제외"
    )


def _candidate_display_price(row):
    for key in (
        "latestDealPriceEok", "lastObservedDealPriceEok", "estimatedMidPriceEok",
        "midPriceEok", "maxPriceEok", "minPriceEok",
    ):
        price = _float_value(row.get(key))
        if price > 0:
            return price
    return 0.0


def _price_in_purchase_range(price, budget_eok):
    return (
        budget_eok > 0
        and budget_eok * MIN_PURCHASE_POWER_RATIO - 1e-9 <= price
        <= budget_eok * MAX_PURCHASE_POWER_RATIO + 1e-9
    )


def _budget_eok(value):
    text = str(value or "").strip().lower()
    if not text:
        return 0.0
    number_match = re.search(r"[0-9]+(?:\.[0-9]+)?", text.replace(",", ""))
    if not number_match:
        return 0.0
    number = float(number_match.group(0))
    if "억" in text:
        return number
    if "만" in text:
        return number / 10000
    if number >= 10000:
        return number / 10000
    return number


def _price_text(value):
    if not value:
        return "-"
    if value == int(value):
        return f"{int(value)}억"
    return f"{value:.1f}억"


def _deal_price_text(value):
    amount_manwon = int(round(_float_value(value) * 10000))
    if amount_manwon <= 0:
        return "-"
    eok, remainder = divmod(amount_manwon, 10000)
    if eok and remainder:
        return f"{eok}억 {remainder:,}만원"
    if eok:
        return f"{eok}억"
    return f"{remainder:,}만원"


def _deal_date_is_recent(value, months=config.MOLIT_TRANSACTION_LOOKBACK_MONTHS):
    """Whether a transaction date belongs to the current comparison window.

    A price range from an old source file must not quietly become a "current"
    estimate just because it has a minimum and maximum price.
    """
    try:
        deal_date = datetime.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return False
    today = datetime.date.today()
    cutoff_year = today.year
    cutoff_month = today.month - int(months or 0)
    while cutoff_month <= 0:
        cutoff_year -= 1
        cutoff_month += 12
    return deal_date >= datetime.date(cutoff_year, cutoff_month, 1)


def _deal_age_days(value):
    try:
        deal_date = datetime.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None
    return max(0, (datetime.date.today() - deal_date).days)


def _apply_recent_trade_estimate(row):
    """Expose a conservative current-price range from recent same-complex deals.

    This deliberately does not use asking prices. The range is available only
    when at least two same-area market transactions were observed in the recent
    window, so sparse or old trade data remains reference data rather than an
    apparently precise current price.
    """
    count = _int_value(row.get("transactionCount"))
    latest_date = row.get("latestDealDate")
    low = _float_value(row.get("currentEstimateMinPriceEok"))
    middle = _float_value(row.get("currentEstimateMidPriceEok"))
    high = _float_value(row.get("currentEstimateMaxPriceEok"))
    uses_aggregate_band = False
    if not (low and middle and high) and row.get("priceSource") == "molit_csv":
        raw_low = _float_value(row.get("minPriceEok"))
        raw_middle = _float_value(row.get("midPriceEok"))
        raw_high = _float_value(row.get("maxPriceEok"))
        if raw_low and raw_middle and raw_high:
            # The imported MOLIT CSV stores the 10th/50th/90th percentiles.
            # Interpolate toward the median to approximate the central 50%
            # instead of relabelling the factual outer band as an estimate.
            low = raw_low + (raw_middle - raw_low) * 0.375
            middle = raw_middle
            high = raw_middle + (raw_high - raw_middle) * 0.375
            uses_aggregate_band = True
    if count < 2 or not latest_date or not _deal_date_is_recent(latest_date) or not low or not middle or not high:
        row.pop("estimatedMinPriceEok", None)
        row.pop("estimatedMidPriceEok", None)
        row.pop("estimatedMaxPriceEok", None)
        row.pop("estimatedPriceConfidence", None)
        row.pop("estimatedPriceAgeDays", None)
        row.pop("estimatedPriceMethod", None)
        row.pop("estimatedPriceTrimmedCount", None)
        row.pop("estimatedPriceUsesAggregateBand", None)
        return row
    age_days = _deal_age_days(latest_date)
    if uses_aggregate_band:
        confidence = "보통" if count >= 5 and age_days is not None and age_days <= 90 else "낮음"
    else:
        confidence = "높음" if count >= 5 and age_days is not None and age_days <= 30 else "보통" if count >= 3 and age_days is not None and age_days <= 90 else "낮음"
    row.update({
        "estimatedMinPriceEok": round(min(low, high), 2),
        "estimatedMidPriceEok": round(middle, 2),
        "estimatedMaxPriceEok": round(max(low, high), 2),
        "estimatedPriceConfidence": confidence,
        "estimatedPriceAgeDays": age_days,
        "estimatedPriceMethod": (
            "최근 실거래 10~90백분위에서 중간 50% 구간 근사"
            if uses_aggregate_band
            else row.get("currentEstimateMethod") or "최근 거래일수록 크게 반영한 가중 시세"
        ),
        "estimatedPriceTrimmedCount": _int_value(row.get("currentEstimateTrimmedCount")),
        "estimatedPriceUsesAggregateBand": uses_aggregate_band,
    })
    return row


def _price_band_text(row):
    min_price = _float_value(row.get("minPriceEok"))
    max_price = _float_value(row.get("maxPriceEok"))
    if not min_price and not max_price:
        return "가격 확인 필요"
    if abs(max_price - min_price) < 0.01:
        return _deal_price_text(min_price)
    return f"{_price_text(min_price)}~{_price_text(max_price)}"


def _int_value(value):
    try:
        return int(float(str(value or "").replace(",", "").strip()))
    except ValueError:
        return 0


def _area_range(area_label):
    values = [float(value) for value in re.findall(r"[0-9]+(?:\.[0-9]+)?", str(area_label or ""))]
    if not values:
        return (0.0, 0.0)
    return (min(values), max(values))


def _display_area_label(area_label):
    low, high = _area_range(area_label)
    if not low:
        return str(area_label or "").strip()
    # 84.97㎡를 85.0㎡로 올려 표시하면 선택한 84㎡ 평형과 달라 보인다.
    value = f"{low:.2f}".rstrip("0").rstrip(".")
    return f"전용 {value}㎡"


def _display_region(row, entity=None):
    entity = entity or {}
    address = str(entity.get("address") or row.get("address") or "").strip()
    if address:
        return address
    region = str(row.get("region") or entity.get("district") or entity.get("city") or "").strip()
    legal_dong = str(row.get("legalDong") or entity.get("legalDong") or "").strip()
    if region and legal_dong and real_estate_search.compact(legal_dong) not in real_estate_search.compact(region):
        return f"{region} {legal_dong}"
    return region or legal_dong


def _map_address(row, entity=None):
    """Return the most precise public address available for map geocoding."""
    entity = entity or {}
    address = str(entity.get("address") or row.get("address") or "").strip()
    if address:
        return address
    parts = []
    for value in (
        entity.get("province"),
        entity.get("city"),
        entity.get("district") or row.get("region"),
        row.get("legalDong") or entity.get("legalDong"),
        row.get("jibun") or _entity_jibun(entity),
    ):
        text = str(value or "").strip()
        if text and real_estate_search.compact(text) not in {
            real_estate_search.compact(part) for part in parts
        }:
            parts.append(text)
    return " ".join(parts)


def _apartment_name_base(name):
    return re.sub(r"(?:아파트|apt)$", "", real_estate_search.compact(name), flags=re.IGNORECASE)


def _is_generic_apartment_name(name):
    base = _apartment_name_base(name)
    return bool(base) and base in GENERIC_APARTMENT_NAMES


def _is_rental_apartment(row, entity=None):
    """Exclude rental/LH complexes from purchase-candidate discovery.

    The source master keeps tenure hints in either the official complex name or
    one of its aliases (for example, ``단지명(임대)``).  LH is intentionally
    included as a requested conservative rule because its complexes are often
    rental-only and do not have a normal sale transaction market.
    """
    entity = entity or {}
    values = [
        row.get("name", ""), row.get("sourceNote", ""), row.get("priceSource", ""),
        entity.get("name", ""), entity.get("category", ""), *(entity.get("aliases") or []),
    ]
    text = real_estate_search.compact(" ".join(str(value or "") for value in values))
    return any(marker in text for marker in RENTAL_APARTMENT_MARKERS)


def _entity_jibun(entity):
    return apartment_identity.entity_parcel(entity)


def _candidate_display_name(row, entity=None):
    entity = entity or {}
    if entity.get("displayName"):
        return entity["displayName"]
    row_name = str(row.get("name") or "").strip()
    entity_name = str(entity.get("name") or "").strip()
    display_name = row_name
    if entity_name and (
        _is_generic_apartment_name(row_name)
        or len(real_estate_search.compact(entity_name)) > len(real_estate_search.compact(row_name))
    ):
        display_name = entity_name
    if _is_generic_apartment_name(display_name):
        if not display_name.endswith("아파트"):
            display_name = f"{display_name}아파트"
        legal_dong = str(row.get("legalDong") or entity.get("legalDong") or "").strip()
        if legal_dong and real_estate_search.compact(legal_dong) not in real_estate_search.compact(display_name):
            display_name = f"{legal_dong} {display_name}"
    return display_name or row_name


def _candidate_identity_key(row):
    """Return a stable complex identity for result-list de-duplication.

    Public transaction feeds may use a complex's official name or one of its
    aliases. Both resolve to the same master entity, so de-duplicate them by
    the entity key rather than by the raw feed name. For rows that cannot be
    resolved safely, use the physical address and finally the old name/region
    fallback so unrelated complexes are never silently merged.
    """
    entity = _find_entity(
        row.get("name", ""),
        row.get("region", ""),
        row.get("legalDong", ""),
        row.get("jibun", ""),
    )
    entity_key = str((entity or {}).get("dedupeKey") or "").strip()
    if entity_key:
        return ("entity", entity_key, _entity_jibun(entity),
                tuple(str(entity.get(field) or "") for field in apartment_identity.ID_FIELDS))

    address_key = (
        real_estate_search.compact(row.get("region") or ""),
        real_estate_search.compact(row.get("legalDong") or ""),
        apartment_identity.entity_parcel(row),
        tuple(str(row.get(field) or "") for field in apartment_identity.ID_FIELDS),
    )
    if any(address_key[1:3]) or any(address_key[3]):
        return ("address", *address_key)
    return (
        "name",
        real_estate_search.compact(row.get("name", "")),
        real_estate_search.compact(row.get("region", "")),
    )


def _candidate_identity_fields(row, entity=None):
    """Carry the master complex identity into every candidate surface.

    Candidate cards can open the report before the standalone report API is
    fetched.  Keep aliases and physical identity on that fast path too, so a
    short transaction-feed name such as ``남성`` can still be matched to the
    official ``문래동남성아파트`` redevelopment zone without guessing from
    the name alone.
    """
    entity = entity or {}
    aliases = []
    seen = set()
    for value in (entity.get("name"), row.get("name"), *(entity.get("aliases") or [])):
        value = str(value or "").strip()
        key = real_estate_search.compact(value)
        if value and key and key not in seen:
            seen.add(key)
            aliases.append(value)
    return {
        **({"latitude": entity['sectionIdentity']['latitude'],
            "longitude": entity['sectionIdentity']['longitude']} if entity.get('sectionIdentity') else {}),
        **({"naverScope": entity['sectionIdentity'].get('naverScope', ''),
            "naverMappingNote": entity['sectionIdentity'].get('naverMappingNote', '')}
           if entity.get('sectionIdentity') else {}),
        "apartmentId": str(entity.get("apartmentId") or "").strip(),
        "kaptCode": str(entity.get("kaptCode") or "").strip(),
        "complexNo": str(entity.get("complexNo") or "").strip(),
        "province": str(entity.get("province") or "").strip(),
        "city": str(entity.get("city") or "").strip(),
        "district": str(entity.get("district") or "").strip(),
        "address": str(entity.get("address") or row.get("address") or "").strip(),
        "aliases": aliases,
        **({"naverMappingNote": entity["naverMappingNote"]} if entity.get("naverMappingNote") else {}),
    }


def _dedupe_candidate_rows(rows):
    """Keep the highest-ranked row for each actual apartment complex."""
    unique_rows = []
    seen_keys = set()
    for row in rows:
        identity_key = _candidate_identity_key(row)
        if identity_key in seen_keys:
            continue
        seen_keys.add(identity_key)
        unique_rows.append(row)
    return unique_rows


def _building_profile(entity):
    approved_at = str((entity or {}).get("approvedAt") or "")
    match = re.match(r"(\d{4})", approved_at)
    if not match:
        return {"approvedAt": approved_at, "buildYear": 0, "buildingAge": 0}
    build_year = int(match.group(1))
    return {
        "approvedAt": approved_at,
        "buildYear": build_year,
        "buildingAge": max(0, datetime.date.today().year - build_year),
    }


def _naver_property_link(row, entity):
    entity = entity or {}
    name = str(row.get("name") or "").strip()
    # 네이버부동산 검색은 내부 행정구역 문자열을 길게 붙이면 오히려 검색되지 않는다.
    # 고유한 단지명은 그대로 보내고, 짧고 흔한 이름에만 법정동을 붙인다.
    search_name = re.sub(r"\s*\((?:고층|중층|저층)\)\s*$", "", name).strip()
    search_name = re.sub(r"(?:상가동|유치원동).*$", "", search_name).strip()
    search_name = re.sub(r'''[\s"'“”‘’]+$''', "", search_name).strip()
    # 공공데이터 별칭은 네이버의 등록 단지명과 다를 수 있다. 주소로 단지가
    # 식별된 경우에는 마스터의 대표 단지명을 우선 사용한다.
    canonical_name = str(entity.get("name") or "").strip()
    if canonical_name and real_estate_search.compact(canonical_name) != real_estate_search.compact(search_name):
        search_name = canonical_name
    # 공공 데이터는 번호형 단지의 끝말인 '단지'를 생략하는 경우가 많지만,
    # 네이버부동산 검색은 공식 단지명에 가까운 표기를 요구한다.
    if re.search(r"\d+$", search_name) and not search_name.endswith("단지"):
        search_name = f"{search_name}단지"
    name_key = real_estate_search.compact(search_name)
    generic_key = re.sub(r"(?:아파트|apt)$", "", name_key, flags=re.IGNORECASE)
    needs_location = len(generic_key) <= 4 or generic_key in GENERIC_APARTMENT_NAMES
    location = str(entity.get("legalDong") or "").strip()
    if not location:
        location = str(row.get("region") or entity.get("district") or "").strip()
        location = re.sub(r"^(성남|수원|용인|고양|안양|안산|부천)(?=.+구$)", "", location)
    query = f"{location} {search_name}".strip() if needs_location and location else search_name
    query = query or name
    legal_dong = str(entity.get("legalDong") or row.get("legalDong") or "").strip()
    jibun = _entity_jibun(entity) or str(row.get("jibun") or "").strip()
    if entity.get("displayName"):
        link = {"name": entity["name"], "region": entity["district"], "legalDong": legal_dong,
                "jibun": jibun, "apartmentId": entity["apartmentId"], "displayName": entity["displayName"],
                "displayNameSource": "catalogue"}
        naver_complex.attach_static_links([link])
        return {key: value for key, value in link.items() if key.startswith("naver")}
    resolved = naver_complex.resolve_static(
        name,
        legal_dong=legal_dong,
        jibun=jibun,
        alternate_names=(
            search_name,
            str(entity.get("name") or "").strip(),
            *(entity.get("aliases") or []),
        ),
        region=entity.get('district') or row.get('region') or '',
    )
    if resolved:
        complex_name = str(resolved.get("complexName") or "").strip()
        return {
            "naverComplexNo": resolved["complexNo"],
            "naverComplexName": complex_name,
            "naverPropertyQuery": query,
            "naverPropertyUrl": naver_complex.complex_url(resolved["complexNo"]),
            "naverLinkKind": "complex",
        }
    return {
        "naverPropertyQuery": query,
        "naverPropertyUrl": naver_complex.search_url(query),
    }


def _region_terms(region):
    return [term.strip() for term in re.split(r"[,/\n]+", str(region or "")) if term.strip()]


def _multi_values(value):
    return [term.strip() for term in re.split(r"[,/\n]+", str(value or "")) if term.strip()]


def _multi_label(value, labels, fallback):
    names = [labels.get(term, term) for term in _multi_values(value)]
    return " · ".join(names) if names else fallback


_PRICE_BANDS_CACHE = None
_PRICE_BANDS_CACHE_REVISION = None
_PRICE_BANDS_LOCK = threading.Lock()


def _price_bands_file_revision():
    revisions = []
    for path in PRICE_BAND_CSV_PATHS:
        try:
            stat = path.stat()
            revisions.append((os.fspath(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            revisions.append((os.fspath(path), None, None))
    return tuple(revisions)


def _load_price_bands():
    global _PRICE_BANDS_CACHE, _PRICE_BANDS_CACHE_REVISION
    revision = _price_bands_file_revision()
    with _PRICE_BANDS_LOCK:
        if _PRICE_BANDS_CACHE is not None and _PRICE_BANDS_CACHE_REVISION == revision:
            return _PRICE_BANDS_CACHE
        rows = []
        for path in PRICE_BAND_CSV_PATHS:
            if not path.exists():
                continue
            with path.open(encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    name = str(row.get("name") or "").strip()
                    if not name:
                        continue
                    price_source = str(row.get("price_source") or "manual").strip()
                    # 예전 국토부 집계 CSV는 직거래 제외 여부를 확인할 수 없다.
                    # 새 importer가 검증 표식을 기록한 데이터만 가격 계산에 사용한다.
                    if price_source == "molit_csv" and str(row.get("market_transaction_only") or "").strip().lower() not in {"1", "true", "yes"}:
                        continue
                    rows.append({
                        "name": name,
                        "region": str(row.get("region") or "").strip(),
                        "legalDong": str(row.get("legal_dong") or "").strip(),
                        "jibun": str(row.get("jibun") or "").strip(),
                        "minPriceEok": _float_value(row.get("min_price_억")),
                        "midPriceEok": _float_value(row.get("mid_price_억")),
                        # 이전에 만든 CSV에는 평균 컬럼이 없어서, 다음 데이터 갱신 전까지는
                        # 중앙값을 호환값으로 사용한다.
                        "averagePriceEok": _float_value(row.get("average_price_억")) or _float_value(row.get("mid_price_억")),
                        "maxPriceEok": _float_value(row.get("max_price_억")),
                        "areaLabel": str(row.get("area_label") or "").strip(),
                        "updatedAt": str(row.get("updated_at") or "").strip(),
                        "sourceNote": str(row.get("source_note") or "").strip(),
                        "priceSource": price_source,
                        "transactionCount": int(_float_value(row.get("transaction_count"))),
                        "latestDealDate": str(row.get("latest_deal_date") or "").strip(),
                        "latestDealPriceEok": _float_value(row.get("latest_deal_price_억") or row.get("latest_deal_price_eok")),
                        "sourceUrl": str(row.get("source_url") or "").strip(),
                    })
        _PRICE_BANDS_CACHE = rows
        _PRICE_BANDS_CACHE_REVISION = revision
        return rows


def _apply_fit(row, budget_eok):
    _apply_recent_trade_estimate(row)
    estimated_mid = _float_value(row.get("estimatedMidPriceEok"))
    stale_verified_trade = (
        _has_verified_price(row)
        and bool(row.get("latestDealDate"))
        and not _deal_date_is_recent(row.get("latestDealDate"))
    )
    if stale_verified_trade:
        row.setdefault("lastObservedDealDate", row.get("latestDealDate"))
        row.setdefault(
            "lastObservedDealPriceEok",
            _float_value(row.get("latestDealPriceEok")) or _float_value(row.get("midPriceEok")),
        )
    mid_price = 0 if stale_verified_trade else estimated_mid or row.get("midPriceEok") or row.get("maxPriceEok") or row.get("minPriceEok")
    if not mid_price:
        has_last_deal = bool(row.get("lastObservedDealDate"))
        last_price = _float_value(row.get("lastObservedDealPriceEok"))
        budget_gap = round(budget_eok - last_price, 2) if last_price else 0
        budget_over_percent = (
            round(max(0, last_price / budget_eok - 1) * 100, 1)
            if last_price and budget_eok
            else 0
        )
        row.update({
            "midPriceEok": 0,
            "priceRangeText": f"마지막 실거래 {_deal_price_text(last_price)}" if last_price else ("6개월 내 거래 없음" if has_last_deal else "최근 거래 없음"),
            "budgetGapEok": budget_gap,
            "budgetOverPercent": budget_over_percent,
            "fitStatus": "가격 확인 필요",
            "fitClass": "wait",
            "action": "마지막 실거래와 현재 매물가 차이를 확인해 주세요." if has_last_deal else "최근 실거래 또는 현재 매물가를 확인해 주세요.",
            "_fitRank": 4,
        })
        return row
    status, status_class, fit_rank = _fit_status(mid_price, budget_eok)
    latest_price = _float_value(row.get("latestDealPriceEok"))
    estimated_low = _float_value(row.get("estimatedMinPriceEok"))
    estimated_high = _float_value(row.get("estimatedMaxPriceEok"))
    row.update({
        "midPriceEok": mid_price,
        "priceRangeText": (
            f"현재 예상 시세 {_price_text(estimated_low)}~{_price_text(estimated_high)}"
            if estimated_low and estimated_high
            else
            f"최근 실거래 {_deal_price_text(latest_price)}"
            if latest_price
            else f"실거래 가격대 {_price_band_text(row)}"
            if row.get("priceSource") == "molit_csv" and row.get("latestDealDate")
            else "최신 실거래가 확인 필요"
            if row.get("priceSource") == "molit" and row.get("latestDealDate")
            else f"{_price_text(row.get('minPriceEok'))}~{_price_text(row.get('maxPriceEok'))}"
        ),
        "budgetGapEok": round(budget_eok - mid_price, 2),
        "budgetOverPercent": round(max(0, mid_price / budget_eok - 1) * 100, 1) if budget_eok else 0,
        "fitStatus": status,
        "fitClass": status_class,
        "action": _action(status),
        "_fitRank": fit_rank,
    })
    return row


def _preferred_area_label(min_area):
    minimum = _float_value(min_area)
    bands = {
        40: "전용 40~40㎡",
        50: "전용 50~50㎡",
        59: "전용 59~60㎡",
        74: "전용 74~75㎡",
        84: "전용 84~85㎡",
    }
    return bands.get(int(minimum), "") if minimum else ""


def _price_lookup_entity(row):
    """Resolve one physical complex for every price-bearing lookup.

    A district and apartment name are not an identity: names such as ``현대``
    repeat within the same district. Prefer the exact master row, and only use
    a non-master row when it already carries both legal-dong and parcel data.
    """
    row = row or {}
    name = str(row.get("name") or "").strip()
    region = str(row.get("region") or "").strip()
    legal_dong = str(row.get("legalDong") or "").strip()
    jibun = str(row.get("jibun") or "").strip()
    matches = _find_entities(name, region, legal_dong, jibun)
    named_matches = _find_entities(name, region)
    # A verified name and an address for a different known complex are a
    # contradiction, not permission to silently switch to the address result.
    if named_matches:
        matches = [entity for entity in matches if any(
            not apartment_identity.conflicts(named, entity) for named in named_matches
        )]
    identities = {field: row.get(field) for field in apartment_identity.ID_FIELDS if row.get(field)}
    if identities:
        matches = [entity for entity in matches if apartment_identity.satisfies(identities, entity)]
    if len(matches) == 1:
        entity = matches[0]
        if not entity.get("aggregate") and entity.get("legalDong"):
            if _entity_jibun(entity) or identities:
                return entity
            # Pre-occupancy records may lack both parcel and ID. Require an
            # exact, unique name in the supplied district and legal dong.
            if (region and legal_dong and not jibun and not entity.get("apartmentId")
                    and entity.get("status") in molit_transactions.PRESALE_STATUSES
                    and real_estate_search.compact(name) == real_estate_search.compact(entity.get("name"))):
                return entity
    if not identities and not matches and legal_dong and jibun and not named_matches:
        return {
            "name": name,
            "aliases": [],
            "district": region,
            "legalDong": legal_dong,
            "jibun": jibun,
            "lawdCd": str(row.get("lawdCd") or "").strip(),
        }
    return None


def _invalidate_unverified_price(row):
    """Fail closed when a transaction cannot be tied to one parcel."""
    for field in (
        "minPriceEok", "midPriceEok", "averagePriceEok", "maxPriceEok",
        "recentMinPriceEok", "recentMedianPriceEok", "recentAveragePriceEok",
        "recentMaxPriceEok", "currentEstimateMinPriceEok",
        "currentEstimateMidPriceEok", "currentEstimateMaxPriceEok",
        "valuationEstimateMinPriceEok", "valuationEstimateMidPriceEok",
        "valuationEstimateMaxPriceEok",
        "latestDealPriceEok", "latestDealDate", "latestDealExclusiveArea",
        "latestDealFloor", "previousDealPriceEok", "previousDealDate",
        "comparisonDealPriceEok", "comparisonDealDate",
        "recent3AveragePriceEok", "recent3AdjustedAveragePriceEok",
        "previous3AveragePriceEok", "recent6AveragePriceEok",
        "previous6AveragePriceEok", "lastObservedDealPriceEok",
        "lastObservedDealDate", "latestJeonseDepositEok",
        "medianJeonseDepositEok", "minJeonseDepositEok",
        "maxJeonseDepositEok", "jeonseRatioPct",
        "jeonseSalePriceBasisEok",
    ):
        row[field] = 0 if field.endswith("Eok") or field.endswith("Pct") else ""
    row["jeonseDataStatus"] = row.get("jeonseDataStatus", "")
    row["jeonseSourceNote"] = row.get("jeonseSourceNote", "")
    for field in (
        "transactionCount", "recent3TradeCount", "recent3AdjustedTradeCount",
        "recent3ExcludedTradeCount", "previous3TradeCount", "recent6TradeCount",
        "previous6TradeCount", "comparisonDealSkippedOutlierCount",
        "jeonseTransactionCount",
    ):
        row[field] = 0
    row.update({
        "priceSource": "unverified_identity",
        "priceIdentityVerified": False,
        "marketDataStatus": "identity_unverified",
        "sourceNote": "법정동·지번으로 단지를 확정하지 못해 실거래를 표시하지 않습니다.",
    })
    return row


def _apply_live_price(row, preferred_min_area=0, *, entity=None, cached_only=False):
    minimum = _float_value(preferred_min_area)
    entity = entity or _price_lookup_entity(row)
    if not entity:
        return _invalidate_unverified_price(row)

    def price_band(lookback_months=None):
        options = {"region": row.get("region", ""), "entity": entity}
        if lookback_months:
            options["lookback_months"] = lookback_months
        if minimum:
            live_row = molit_transactions.price_band_for_apartment(
                row["name"],
                area_label=_preferred_area_label(minimum),
                **options,
            )
            if live_row:
                return live_row
            return molit_transactions.price_band_for_apartment_min_area(
                row["name"], min_area=minimum, **options
            )
        lookup = (molit_transactions.cached_price_band_for_apartment if cached_only
                  else molit_transactions.price_band_for_apartment)
        return lookup(row["name"], area_label=row.get("areaLabel", ""), **options)

    live, comparison = molit_transactions.selected_price_bands(price_band)
    if not live:
        return row
    return _apply_live_band(row, live, comparison)


def _apply_live_band(row, live, comparison=None, *, include_jeonse=True):
    """Apply an already-fetched or cached MOLIT price-band payload."""
    if not live:
        return row
    comparison = comparison or live
    latest_price = _float_value(live.get("latestDealPriceEok"))
    row.update({
        "areaLabel": live.get("areaLabel") or row.get("areaLabel", ""),
        "transactionAddressCorrection": live.get("transactionAddressCorrection"),
        "recentMinPriceEok": live.get("minPriceEok"),
        "recentMedianPriceEok": live.get("midPriceEok"),
        "recentAveragePriceEok": live.get("averagePriceEok"),
        "recentMaxPriceEok": live.get("maxPriceEok"),
        "currentEstimateMinPriceEok": live.get("currentEstimateMinPriceEok"),
        "currentEstimateMidPriceEok": live.get("currentEstimateMidPriceEok"),
        "currentEstimateMaxPriceEok": live.get("currentEstimateMaxPriceEok"),
        "currentEstimateSampleCount": live.get("currentEstimateSampleCount", 0),
        "currentEstimateTrimmedCount": live.get("currentEstimateTrimmedCount", 0),
        "currentEstimateMethod": live.get("currentEstimateMethod", ""),
        "valuationEstimateMinPriceEok": live.get("valuationEstimateMinPriceEok"),
        "valuationEstimateMidPriceEok": live.get("valuationEstimateMidPriceEok"),
        "valuationEstimateMaxPriceEok": live.get("valuationEstimateMaxPriceEok"),
        "valuationEstimateSampleCount": live.get("valuationEstimateSampleCount", 0),
        "valuationEstimateMethod": live.get("valuationEstimateMethod", ""),
        "valuationTrades": live.get("valuationTrades") or [],
        "minPriceEok": live.get("minPriceEok"),
        "midPriceEok": live.get("midPriceEok"),
        "maxPriceEok": live.get("maxPriceEok"),
        "latestDealPriceEok": latest_price,
        "latestDealExclusiveArea": live.get("latestDealExclusiveArea"),
        "latestDealFloor": live.get("latestDealFloor", ""),
        "previousDealPriceEok": live.get("previousDealPriceEok"),
        "previousDealDate": live.get("previousDealDate", ""),
        "comparisonDealPriceEok": live.get("comparisonDealPriceEok"),
        "comparisonDealDate": live.get("comparisonDealDate", ""),
        "comparisonDealSkippedOutlierCount": live.get(
            "comparisonDealSkippedOutlierCount", 0,
        ),
        "transactionCount": live.get("transactionCount", 0),
        "tradeLookbackMonths": live.get("lookbackMonths", molit_transactions.RECENT_LOOKBACK_MONTHS),
        "latestDealDate": live.get("latestDealDate", ""),
        "statsThrough": live.get("statsThrough", ""),
        "recent3AveragePriceEok": live.get("recent3AveragePriceEok"),
        "recent3TradeCount": live.get("recent3TradeCount", 0),
        "recent3AdjustedAveragePriceEok": live.get("recent3AdjustedAveragePriceEok"),
        "recent3AdjustedTradeCount": live.get("recent3AdjustedTradeCount", 0),
        "recent3ExcludedTradeCount": live.get("recent3ExcludedTradeCount", 0),
        "previous3AveragePriceEok": live.get("previous3AveragePriceEok"),
        "previous3TradeCount": live.get("previous3TradeCount", 0),
        "recent6AveragePriceEok": comparison.get("recent6AveragePriceEok"),
        "recent6TradeCount": comparison.get("recent6TradeCount", 0),
        "previous6AveragePriceEok": comparison.get("previous6AveragePriceEok"),
        "previous6TradeCount": comparison.get("previous6TradeCount", 0),
        "sourceNote": live.get("sourceNote", ""),
        "transactionScope": live.get("transactionScope"),
        "priceSource": "molit",
        "priceIdentityVerified": True,
        "marketDataStatus": "verified",
    })
    if include_jeonse:
        _apply_jeonse_ratio(row)
    _apply_recent_trade_estimate(row)
    if row.get("estimatedMidPriceEok"):
        row["midPriceEok"] = row["estimatedMidPriceEok"]
    return row


def _apply_jeonse_ratio(row):
    if not molit_transactions.configured(molit_transactions.TRANSACTION_KIND_RENT):
        row["jeonseDataStatus"] = "key_missing"
        row["jeonseSourceNote"] = "전월세 실거래가 API 키가 아직 설정되지 않았어요."
        return row
    entity = _price_lookup_entity(row)
    if not entity:
        return row
    sale_price = (
        _float_value(row.get("currentEstimateMidPriceEok"))
        or _float_value(row.get("midPriceEok"))
        or _float_value(row.get("latestDealPriceEok"))
    )
    if sale_price <= 0:
        row["jeonseDataStatus"] = "sale_price_missing"
        row["jeonseSourceNote"] = "전세가율 계산에 쓸 매매 기준가가 아직 없어요."
        return row
    def apply_saved_snapshot():
        saved_sources = (
            (
                molit_transactions.cached_jeonse_ratio_for_apartment(
                    row["name"],
                    region=row.get("region", ""),
                    area_label=row.get("areaLabel", ""),
                    sale_price_eok=sale_price,
                    entity=entity,
                ),
                "cached",
                "저장된 전세 실거래 기준이에요. 최신 전세 거래는 확인 중이에요.",
            ),
            (
                molit_transactions.bundled_jeonse_ratio_for_apartment(
                    row["name"],
                    region=row.get("region", ""),
                    area_label=row.get("areaLabel", ""),
                    sale_price_eok=sale_price,
                    entity=entity,
                ),
                "bundled",
                "저장된 국토부 전세 실거래 기준이에요. 최신 전세 거래는 확인 중이에요.",
            ),
        )
        for snapshot, status, note in saved_sources:
            if snapshot:
                row.update(snapshot)
                row["jeonseDataStatus"] = status
                row["jeonseSourceNote"] = note
                return True
        return False
    try:
        jeonse = molit_transactions.jeonse_ratio_for_apartment(
            row["name"],
            region=row.get("region", ""),
            area_label=row.get("areaLabel", ""),
            sale_price_eok=sale_price,
            entity=entity,
        )
    except Exception:
        if apply_saved_snapshot():
            return row
        row["jeonseDataStatus"] = "api_error"
        row["jeonseSourceNote"] = "전월세 실거래가 API를 다시 확인해야 해요."
        return row
    if not jeonse:
        last_error = molit_transactions.last_error(molit_transactions.TRANSACTION_KIND_RENT)
        if apply_saved_snapshot():
            return row
        if last_error:
            row["jeonseDataStatus"] = "api_error"
            row["jeonseSourceNote"] = last_error
        else:
            row["jeonseDataStatus"] = "same_area_missing"
            row["jeonseSourceNote"] = "국토부 전월세 실거래가에서 같은 평형 전세 거래를 찾지 못했어요."
        return row
    row.update(jeonse)
    row["jeonseDataStatus"] = "ok"
    return row


def _apply_last_observed_deal(row, preferred_min_area=0):
    """Attach the latest matching transaction outside the recent-trade window.

    This remains reference information: it is not treated as today's asking price
    or as a policy-evaluation price. It is, however, sufficient to exclude a
    complex whose most recent known transaction already exceeds the purchase
    ceiling.
    """
    entity = _price_lookup_entity(row)
    if not entity:
        return _invalidate_unverified_price(row)
    area_label = _preferred_area_label(preferred_min_area) if _float_value(preferred_min_area) else row.get("areaLabel", "")
    last_deal = molit_transactions.latest_transaction_for_apartment(
        row["name"],
        region=row.get("region", ""),
        area_label=area_label,
        skip_months=config.MOLIT_TRANSACTION_LOOKBACK_MONTHS,
        entity=entity,
    )
    last_price = _float_value((last_deal or {}).get("latestDealPriceEok"))
    if not last_price:
        return row
    row.update({
        "lastObservedDealPriceEok": last_price,
        "lastObservedDealExclusiveArea": last_deal.get("latestDealExclusiveArea"),
        "lastObservedDealFloor": last_deal.get("latestDealFloor", ""),
        "lastObservedDealDate": last_deal.get("latestDealDate", ""),
        "lastObservedDealNote": last_deal.get("sourceNote", ""),
        "priceSource": "molit_reference",
        "priceIdentityVerified": True,
        "marketDataStatus": "no_recent_trade",
    })
    return row


def _candidate_from_entity(entity, region, min_area, budget_eok, purpose, priority, commute, price_strategy):
    if entity.get("aggregate"):
        return None
    name = str(apartment_identity.lookup_name(entity) or "").strip()
    if not name:
        return None
    area_label = _preferred_area_label(min_area)
    seed_region = entity.get("district") or entity.get("city") or ""
    seed_row = {"name": name, "region": seed_region, "areaLabel": area_label}
    if not _matches_region(seed_row, entity, region):
        return None
    households = real_estate_search._int_value(entity.get("households"))
    building = _building_profile(entity)
    area_min, area_max = _area_range(area_label)
    scope = region or entity.get("district") or entity.get("city") or seed_region
    candidate = {
        **{field: entity.get(field, "") for field in apartment_identity.ID_FIELDS},
        "name": name,
        "region": seed_region,
        "legalDong": entity.get("legalDong", ""),
        "jibun": _entity_jibun(entity),
        "cortarNo": entity.get("cortarNo", ""),
        "status": str(entity.get("status") or "").strip(),
        "areaLabel": area_label,
        "minPriceEok": 0,
        "midPriceEok": 0,
        "maxPriceEok": 0,
        "households": households,
        "searchQuery": real_estate_search._region_apartment_search_query(entity, scope),
        "updatedAt": "",
        "sourceNote": "",
        "priceSource": "molit_lookup",
        "priceIdentityVerified": False,
        "marketDataStatus": "pending",
        "transactionCount": 0,
        "latestDealDate": "",
        "sourceUrl": "",
        "areaMin": area_min,
        "areaMax": area_max,
        **building,
        **_naver_property_link(seed_row, entity),
        "_budgetEok": budget_eok,
        "_liveLookup": True,
    }
    candidate["fitStatus"] = "정보 필요"
    candidate["fitClass"] = "mention"
    candidate["budgetGapEok"] = 0
    candidate["_fitRank"] = 2
    candidate["_score"] = _candidate_score(candidate, entity, purpose, priority, commute, price_strategy)
    return candidate


def _candidate_from_price_row(
    row,
    entity,
    region,
    budget_eok,
    purpose,
    priority,
    commute,
    price_strategy,
):
    """Create the canonical candidate seed used by every search entry point."""
    households = real_estate_search._int_value(entity.get("households")) if entity else 0
    building = _building_profile(entity)
    area_min, area_max = _area_range(row.get("areaLabel"))
    search_query = row["name"]
    if entity:
        scope = region or entity.get("district") or entity.get("city") or row.get("region")
        search_query = real_estate_search._region_apartment_search_query(entity, scope)
    legal_dong = row.get("legalDong") or (entity or {}).get("legalDong", "")
    jibun = row.get("jibun") or _entity_jibun(entity)
    identity_verified = bool(legal_dong and jibun)
    candidate = {
        **{field: (entity or {}).get(field, "") for field in apartment_identity.ID_FIELDS},
        "name": row["name"],
        "region": row.get("region", ""),
        "legalDong": legal_dong,
        "jibun": jibun,
        "cortarNo": (entity or {}).get("cortarNo", ""),
        "status": str((entity or {}).get("status") or row.get("status") or "").strip(),
        "areaLabel": row.get("areaLabel", ""),
        "minPriceEok": row.get("minPriceEok"),
        "midPriceEok": row.get("midPriceEok"),
        "averagePriceEok": row.get("averagePriceEok"),
        "maxPriceEok": row.get("maxPriceEok"),
        "households": households,
        "searchQuery": search_query,
        "updatedAt": row.get("updatedAt", ""),
        "sourceNote": row.get("sourceNote", ""),
        "priceSource": row.get("priceSource") or "manual",
        "priceIdentityVerified": identity_verified,
        "marketDataStatus": "verified" if identity_verified else "pending",
        "transactionCount": row.get("transactionCount") or 0,
        "latestDealPriceEok": _float_value(row.get("latestDealPriceEok")),
        "latestDealDate": row.get("latestDealDate") or "",
        "sourceUrl": row.get("sourceUrl") or "",
        "areaMin": area_min,
        "areaMax": area_max,
        **building,
        **_naver_property_link(row, entity),
        "_budgetEok": budget_eok,
    }
    _apply_fit(candidate, budget_eok)
    candidate["_score"] = _candidate_score(
        candidate,
        entity,
        purpose,
        priority,
        commute,
        price_strategy,
    )
    return candidate


def _cached_live_band_for_seed(row, entity, min_area):
    """Return a locally cached price band without triggering an API request."""
    try:
        live = molit_transactions.cached_price_band_for_apartment(
            row["name"],
            region=row.get("region", ""),
            area_label=row.get("areaLabel", ""),
            entity=entity,
        )
        if not live and min_area:
            live = molit_transactions.cached_price_band_for_apartment_min_area(
                row["name"],
                region=row.get("region", ""),
                min_area=min_area,
                entity=entity,
            )
        return live
    except Exception:
        return None


def _apply_stored_live_price(row, preferred_min_area=0, *, include_jeonse=True):
    """Apply an already-materialized band without API or month-cache scans."""
    minimum = _float_value(preferred_min_area)
    entity = _price_lookup_entity(row)
    if not entity:
        return _invalidate_unverified_price(row)
    live = None
    if minimum:
        live = molit_transactions.stored_price_band_for_apartment_min_area(
            row["name"],
            region=row.get("region", ""),
            min_area=minimum,
            entity=entity,
        )
    if not live:
        live = molit_transactions.stored_price_band_for_apartment(
            row["name"],
            region=row.get("region", ""),
            area_label=row.get("areaLabel", ""),
            entity=entity,
        )
    if not live:
        return row
    comparison = live
    if (
        _int_value(live.get("recent3TradeCount")) < 5
        and _int_value(
            live.get("lookbackMonths") or molit_transactions.RECENT_LOOKBACK_MONTHS
        ) < 12
    ):
        if minimum:
            extended = molit_transactions.stored_price_band_for_apartment_min_area(
                row["name"],
                region=row.get("region", ""),
                min_area=minimum,
                lookback_months=12,
                entity=entity,
            )
        else:
            extended = molit_transactions.stored_price_band_for_apartment(
                row["name"],
                region=row.get("region", ""),
                area_label=row.get("areaLabel", ""),
                lookback_months=12,
                entity=entity,
            )
        if extended:
            comparison = extended
    return _apply_live_band(row, live, comparison, include_jeonse=include_jeonse)


def _cached_budget_range_rows(
    region, min_area, min_households, max_building_age, budget_eok,
    purpose, priority, commute, price_strategy,
):
    """Find known deals in range before the general lookup budget is applied."""
    leads = molit_transactions.cached_sales_in_price_range(
        budget_eok * MIN_PURCHASE_POWER_RATIO - 1e-9,
        budget_eok * MAX_PURCHASE_POWER_RATIO + 1e-9,
    )
    checked = set()
    for lawd_cd, trade in leads:
        area = _float_value(trade.get("exclusiveArea"))
        name, dong, jibun = (trade.get(key) for key in ("apartment", "legalDong", "jibun"))
        if not (name and dong and jibun and area > 0) or area < min_area:
            continue
        entities = [
            entity for entity in _find_entities(name, legal_dong=dong, jibun=jibun)
            if not entity.get("aggregate")
            and _matches_region({}, entity, region)
            and not _is_rental_apartment({"name": name}, entity)
        ]
        matching = [
            entity for entity in entities
            if any(
                lawd_cd in molit_transactions.related_lawd_codes(molit_transactions._row_lawd_cd(source))
                and molit_transactions._matches_transaction(
                    source, trade, entity["name"],
                    allow_relocated=lawd_cd != molit_transactions._row_lawd_cd(source),
                )
                for source in molit_transactions.source_rows_for_entity(entity)
            )
        ]
        if len(matching) != 1:
            continue
        entity = matching[0]
        area_label = molit_transactions.area_value(area)
        key = (id(entity), area_label)
        if key in checked:
            continue
        checked.add(key)
        row = _candidate_from_entity(
            entity, region, min_area, budget_eok, purpose, priority, commute, price_strategy,
        )
        if row["households"] < min_households or (
            max_building_age and not 0 < (row["buildingAge"] or 0) <= max_building_age
        ):
            continue
        row["areaLabel"] = area_label
        row["areaMin"], row["areaMax"] = _area_range(area_label)
        band = _cached_live_band_for_seed(row, entity, 0)
        if not band or _float_value(band.get("latestDealExclusiveArea")) < min_area:
            continue
        if not _price_in_purchase_range(_float_value(band.get("latestDealPriceEok")), budget_eok):
            continue
        _apply_live_band(row, band)
        _apply_fit(row, budget_eok)
        row["_score"] = _candidate_score(row, entity, purpose, priority, commute, price_strategy)
        row.pop("_liveLookup", None)
        yield row


def _seed_region_key(row):
    raw_region = row.get("region", "")
    return region_adjacency.normalize_region(raw_region) or str(raw_region or "").strip()


def _balanced_live_seed_entities(entities, limit):
    """Cheaply shortlist master entities before building full candidate rows."""
    limit = max(1, int(limit or 1))
    buckets = {}
    for entity in entities:
        raw_region = entity.get("district") or entity.get("city") or ""
        region = region_adjacency.normalize_region(raw_region) or str(raw_region or "").strip()
        buckets.setdefault(region, []).append(entity)
    for bucket in buckets.values():
        bucket.sort(key=lambda entity: (
            -real_estate_search._int_value(entity.get("households")),
            _building_profile(entity)["buildingAge"] or 999,
            str(entity.get("name") or ""),
        ))

    ordered_regions = sorted(buckets, key=lambda region: (-len(buckets[region]), region))
    selected = []
    offset = 0
    while len(selected) < limit:
        added = False
        for region in ordered_regions:
            bucket = buckets[region]
            if offset >= len(bucket):
                continue
            selected.append(bucket[offset])
            added = True
            if len(selected) >= limit:
                break
        if not added:
            break
        offset += 1
    return selected


def _balanced_live_seed_rows(entries, limit):
    """Select broad-region lookup seeds without letting one city dominate."""
    limit = max(1, int(limit or 1))
    buckets = {}
    for row, entity in entries:
        buckets.setdefault(_seed_region_key(row), []).append((row, entity))
    for bucket in buckets.values():
        bucket.sort(key=lambda item: (
            -item[0]["_score"],
            -(item[0].get("households") or 0),
            item[0].get("buildingAge") or 999,
            item[0]["name"],
        ))

    ordered_regions = sorted(buckets, key=lambda region: (-len(buckets[region]), region))
    selected = []
    offset = 0
    while len(selected) < limit:
        added = False
        for region in ordered_regions:
            bucket = buckets[region]
            if offset >= len(bucket):
                continue
            selected.append(bucket[offset])
            added = True
            if len(selected) >= limit:
                break
        if not added:
            break
        offset += 1
    return selected


def _fast_cached_seed_rows(entries, min_area, budget_eok, purpose, priority, commute, price_strategy, filtered=None, *, preview_mode=False):
    """1차(빠른) 응답용: 네트워크 없이 로컬 캐시로만 시드 가격을 붙인다.

    가격이 확인된 시드는 즉시 가격 범위를 확인해 범위를 벗어난 단지가
    '확인 중' 상태로 노출되는 것을 막고, 캐시에 없는 시드는 가격 미확인
    상태로 유지해 2차 보강이 채우게 한다.
    """
    rows_out = []
    for row, entity in entries:
        live = _cached_live_band_for_seed(row, entity, min_area)
        row["_storedPriceChecked"] = True
        if live:
            if preview_mode:
                _apply_live_band(row, live, include_jeonse=False)
            else:
                _apply_live_band(row, live)
            _apply_fit(row, budget_eok)
            if _candidate_over_purchase_cap(row, budget_eok) or not _price_in_purchase_range(
                _candidate_display_price(row), budget_eok
            ):
                if filtered is not None:
                    filtered["price"] += 1
                continue
            row["_score"] = _candidate_score(row, entity, purpose, priority, commute, price_strategy)
            row.pop("_liveLookup", None)
        rows_out.append(row)
    return rows_out


def _broad_region_live_seed_rows(
    entries,
    min_area,
    budget_eok,
    purpose,
    priority,
    commute,
    price_strategy,
    fast_mode=False,
    preview_mode=False,
):
    """Use cached prices first, then keep a bounded, region-balanced lookup set."""
    seed_limit = max(1, config.BUDGET_BROAD_REGION_LIVE_SEED_LIMIT)
    if fast_mode:
        return _fast_cached_seed_rows(
            _balanced_live_seed_rows(entries, seed_limit),
            min_area,
            budget_eok,
            purpose,
            priority,
            commute,
            price_strategy,
            preview_mode=preview_mode,
        )

    # 광역 마스터 전체(경기도 약 7천 단지)의 파일 캐시를 모두 열면 1차
    # 응답도 수십 초가 걸린다. 실제 보강 상한만큼 지역별 후보를 선별해
    # 캐시를 확인하고, 미확인 조회 후보는 남은 마스터에서 다시 보충한다.
    cache_scan_limit = seed_limit
    cache_scan_entries = _balanced_live_seed_rows(entries, cache_scan_limit)
    scanned_ids = {id(row) for row, _entity in cache_scan_entries}
    cached_rows = []
    lookup_entries = []
    for row, entity in cache_scan_entries:
        live = _cached_live_band_for_seed(row, entity, min_area)
        if not live:
            lookup_entries.append((row, entity))
            continue
        _apply_live_band(row, live)
        _apply_fit(row, budget_eok)
        if _candidate_over_purchase_cap(row, budget_eok) or not _price_in_purchase_range(
            _candidate_display_price(row), budget_eok
        ):
            continue
        row["_score"] = _candidate_score(row, entity, purpose, priority, commute, price_strategy)
        row.pop("_liveLookup", None)
        cached_rows.append(row)

    if len(lookup_entries) < seed_limit:
        unscanned_entries = [
            (row, entity) for row, entity in entries
            if id(row) not in scanned_ids
        ]
        lookup_entries.extend(_balanced_live_seed_rows(
            unscanned_entries,
            seed_limit - len(lookup_entries),
        ))

    cached_rows.sort(key=lambda row: _candidate_price_distance_key(row, budget_eok))
    balanced_lookup = _balanced_live_seed_rows(lookup_entries, seed_limit)
    # 캐시 후보는 이미 가격 검증이 끝났으므로 결과 상한만큼 유지한다.
    # 미확인 후보만 별도 상한으로 제한해 실제 국토부 조회량을 통제한다.
    cached_limit = max(1, config.BUDGET_ALL_MATCHES_RESULT_LIMIT)
    return [
        *cached_rows[:cached_limit],
        *(row for row, _entity in balanced_lookup),
    ]


def _entity_alias_keys(entity):
    # Numbered complexes are separate legal/market entities. A synthetic parent
    # (for example, "... 그랑메종") must not claim its 1~6 complexes as
    # aliases or their prices and household counts will be mixed together.
    values = [entity.get("name", ""), *entity.get("searchNames", [])]
    entity_has_unit_number = bool(real_estate_search._UNIT_ALIAS_RE.search(str(entity.get("name") or "")))
    if not entity.get("aggregate"):
        for alias in entity.get("aliases") or []:
            if not entity_has_unit_number and real_estate_search._UNIT_ALIAS_RE.search(str(alias or "")):
                continue
            values.append(alias)
    values = [
        variant
        for value in values
        for variant in [value, *real_estate_search.apartment_brand_variants(value)]
    ]
    return {real_estate_search.compact(value) for value in values if real_estate_search.compact(value)}


def _soft_region_key(value):
    return real_estate_search.compact(value).replace("시", "")


def _parcel_matches(dong_key, jibun_key, rebuild=False):
    """Non-aggregate master entities on one legal-dong parcel, in master order."""
    global _PARCEL_LOOKUP
    master = real_estate_search.APARTMENT_MASTER
    if rebuild or _PARCEL_LOOKUP is None or _PARCEL_LOOKUP[0] is not master or _PARCEL_LOOKUP[1] != len(master):
        index = {}
        for entity in master:
            if entity.get("aggregate"):
                continue
            parcel = (real_estate_search.compact(entity.get("legalDong")), _entity_jibun(entity))
            index.setdefault(parcel, []).append(entity)
        _PARCEL_LOOKUP = (master, len(master), index)
    return list(_PARCEL_LOOKUP[2].get((dong_key, jibun_key), ()))


def _find_entities(name, region="", legal_dong="", jibun=""):
    global _ENTITY_LOOKUP, _ENTITY_LOOKUP_MASTER
    key = real_estate_search.compact(name)
    if not key:
        return []
    master = real_estate_search.APARTMENT_MASTER
    rebuild_parcels = _ENTITY_LOOKUP is None or _ENTITY_LOOKUP_MASTER is not master
    if rebuild_parcels:
        lookup = {}
        for entity in master:
            rank = (
                _float_value(entity.get("households")),
                bool(entity.get("district")),
                bool(entity.get("city")),
            )
            for alias_key in _entity_alias_keys(entity):
                lookup.setdefault(alias_key, []).append((rank, entity))
        _ENTITY_LOOKUP = {
            alias_key: [value[1] for value in sorted(values, key=lambda value: value[0], reverse=True)]
            for alias_key, values in lookup.items()
        }
        _ENTITY_LOOKUP_MASTER = master
    matches = _ENTITY_LOOKUP.get(key) or []
    if legal_dong and jibun:
        # 거래 원본의 짧은 이름과 단지 원장의 정식 이름이 달라도, 법정동과
        # 지번이 모두 같으면 같은 물리 단지로 안전하게 식별할 수 있다.
        # 이름부터 거르는 기존 순서는 `현대` ↔ `현대(1,2차)` 같은 경우에
        # 정확한 지번이 있는데도 지도·역 정보를 누락시켰다.
        dong_key = real_estate_search.compact(legal_dong)
        jibun_key = apartment_identity.parcel_key(jibun, legal_dong)
        matches = _parcel_matches(dong_key, jibun_key, rebuild=rebuild_parcels)
    if region:
        region_key = real_estate_search.compact(region)
        regional_matches = []
        for entity in matches:
            city_key = real_estate_search.compact(entity.get("city"))
            district_key = real_estate_search.compact(entity.get("district"))
            dong_key = real_estate_search.compact(entity.get("legalDong"))
            entity_regions = {
                district_key,
                city_key,
                real_estate_search.compact(f"{entity.get('city') or ''} {entity.get('district') or ''}"),
            }
            # 사람들은 '서울 동작구 대방동'처럼 법정동까지 붙여서 검색한다.
            # 자치구까지만 비교하면 이런 검색이 통째로 0건이 된다.
            if dong_key:
                entity_regions.update({
                    dong_key,
                    real_estate_search.compact(
                        f"{entity.get('district') or ''} {entity.get('legalDong') or ''}"
                    ),
                    real_estate_search.compact(
                        f"{entity.get('city') or ''} {entity.get('district') or ''} "
                        f"{entity.get('legalDong') or ''}"
                    ),
                })
            if (
                region_key in entity_regions
                or (city_key and district_key and city_key in region_key and region_key.endswith(district_key))
                or (district_key and _soft_region_key(region_key).endswith(_soft_region_key(district_key)))
                or (
                    dong_key
                    and district_key
                    and district_key in region_key
                    and region_key.endswith(dong_key)
                )
            ):
                regional_matches.append(entity)
        matches = [entity for entity in regional_matches if apartment_identity.region_matches(region, entity)]
    if legal_dong:
        dong_key = real_estate_search.compact(legal_dong)
        matches = [
            entity for entity in matches
            if real_estate_search.compact(entity.get("legalDong")) == dong_key
        ]
    if jibun:
        jibun_key = apartment_identity.parcel_key(jibun, legal_dong)
        matches = [
            entity for entity in matches
            if _entity_jibun(entity) == jibun_key
        ]
    # A known numbered name must also agree when siblings share one parcel.
    matches = [entity for entity in matches
               if not apartment_identity.phase_conflicts(name, entity.get('displayName') or entity.get('name'))]
    exact_named = [entity for entity in matches if key in _entity_alias_keys(entity)]
    if exact_named:
        matches = exact_named
    unique = {}
    for entity in matches:
        physical_key = (
            real_estate_search.compact(entity.get("province")),
            real_estate_search.compact(entity.get("district") or entity.get("city")),
            real_estate_search.compact(entity.get("legalDong")),
            _entity_jibun(entity),
            tuple(str(entity.get(field) or "") for field in apartment_identity.ID_FIELDS),
            real_estate_search.compact(entity.get("name")),
        )
        unique.setdefault(physical_key, entity)
    return list(unique.values())


def _semantic_identity_shortlist(name, region="", legal_dong="", limit=8):
    """Jev가 고를 수 있도록 지역과 이름으로 작은 후보군만 만든다."""
    name_key = real_estate_search.compact(name)
    region_key = real_estate_search.compact(region)
    dong_key = real_estate_search.compact(legal_dong)
    scored = []
    for entity in real_estate_search.APARTMENT_MASTER:
        entity_dong = real_estate_search.compact(entity.get("legalDong"))
        entity_district = real_estate_search.compact(entity.get("district"))
        entity_city = real_estate_search.compact(entity.get("city"))
        if dong_key and entity_dong != dong_key:
            continue
        if region_key and not (
            region_key in {entity_district, entity_city}
            or (entity_district and entity_district in region_key)
            or (entity_city and entity_city in region_key)
        ):
            continue
        alias_keys = _entity_alias_keys(entity)
        similarity = max(
            (
                difflib.SequenceMatcher(None, name_key, alias_key).ratio()
                for alias_key in alias_keys
            ),
            default=0.0,
        )
        if name_key and any(name_key in alias_key or alias_key in name_key for alias_key in alias_keys):
            similarity = max(similarity, 0.72)
        if similarity >= 0.35:
            scored.append((similarity, _float_value(entity.get("households")), entity))
    scored.sort(key=lambda value: (value[0], value[1]), reverse=True)
    return [value[2] for value in scored[:max(1, min(int(limit or 8), 8))]]


def resolve_apartment_identity(
    name,
    region="",
    legal_dong="",
    jibun="",
    identities=None,
    allow_semantic=True,
):
    """단지 식별 결과와 사용한 근거를 구조화해 반환한다.

    고유값과 주소는 결정 규칙으로 처리한다. 이름 표기 차이로 후보가 남는
    경우에만 TypeSafe Jev가 닫힌 후보 목록에서 선택하며, 낮은 신뢰도는
    자동 연결하지 않는다.
    """
    identities = {
        key: str(value or "").strip()
        for key, value in (identities or {}).items()
        if str(value or "").strip()
    }
    query_identity = {"name": name, "region": region, "legalDong": legal_dong, "jibun": jibun, **identities}
    named_matches = _find_entities(name, region)
    if (not identities and not (legal_dong or jibun) and named_matches
            and real_estate_search.compact(name) not in GENERIC_APARTMENT_NAMES
            and not any(apartment_identity.satisfies(query_identity, entity) for entity in named_matches)):
        return {
            "status": "unmatched", "method": "identity_conflict", "entity": None,
            "candidateCount": 0, "confidence": 0.0, "selectionProbability": 0.0,
        }
    id_matches = []
    if identities:
        id_matches = [
            entity for entity in real_estate_search.APARTMENT_MASTER
            if apartment_identity.satisfies(query_identity, entity) and all(
                str(entity.get(field) or "").strip() == value
                for field, value in identities.items()
            )
        ]
        if named_matches and not _is_generic_apartment_name(name):
            id_matches = [entity for entity in id_matches if any(
                not apartment_identity.conflicts(named, entity) for named in named_matches
            )]
        if len(id_matches) == 1:
            return {
                "status": "matched",
                "method": "exact_id",
                "entity": id_matches[0],
                "candidateCount": 1,
                "confidence": 1.0,
                "selectionProbability": 1.0,
            }

    matches = _find_entities(name, region, legal_dong, jibun)
    # A specific known name at another address is an identity conflict.
    # Generic names such as 현대 still need their exact address to resolve.
    if named_matches and not _is_generic_apartment_name(name):
        matches = [entity for entity in matches if any(
            not apartment_identity.conflicts(named, entity) for named in named_matches
        )]
    if identities:
        matches = [
            entity for entity in matches
            if all(
                str(entity.get(field) or "").strip() == value
                for field, value in identities.items()
            )
        ]
    if len(matches) == 1:
        method = (
            "exact_id" if identities
            else "exact_location" if legal_dong and jibun
            else "exact_alias"
        )
        return {
            "status": "matched",
            "method": method,
            "entity": matches[0],
            "candidateCount": 1,
            "confidence": 1.0,
            "selectionProbability": 1.0,
        }

    candidates = matches or id_matches
    if not candidates and allow_semantic:
        candidates = _semantic_identity_shortlist(name, region, legal_dong)
    candidates = [entity for entity in candidates if apartment_identity.satisfies(query_identity, entity)]
    if allow_semantic and candidates:
        judgment = typesafe_jev.choose_apartment_identity(
            {
                "name": name,
                "region": region,
                "legalDong": legal_dong,
                "jibun": jibun,
                **identities,
            },
            candidates,
        )
        selected_index = judgment.get("selectedIndex")
        if (judgment.get("status") == "matched" and type(selected_index) is int
                and 0 <= selected_index < len(candidates)
                and apartment_identity.satisfies(query_identity, candidates[selected_index])):
            return {
                "status": "matched",
                "method": "typesafe_jev",
                "entity": candidates[selected_index],
                "candidateCount": len(candidates),
                "confidence": judgment.get("confidence", 0.0),
                "selectionProbability": judgment.get("selectionProbability", 0.0),
                "probabilities": judgment.get("probabilities", {}),
            }

    return {
        "status": "ambiguous" if len(candidates) > 1 else "unmatched",
        "method": "unresolved",
        "entity": None,
        "candidateCount": len(candidates),
        "confidence": 0.0,
        "selectionProbability": 0.0,
    }


def _find_entity(name, region="", legal_dong="", jibun=""):
    matches = _find_entities(name, region, legal_dong, jibun)
    return matches[0] if len(matches) == 1 else None


def _matches_region(row, entity, region):
    terms = _region_terms(region)
    if not terms:
        return True
    return any(_matches_one_region(row, entity, term) for term in terms)


def _contains_broad_region(region):
    return any(real_estate_search.compact(term) in BROAD_REGION_KEYS for term in _region_terms(region))


def _matches_one_region(row, entity, region):
    region_key = real_estate_search.compact(region)
    district_query = re.fullmatch(r"([가-힣]+)시\s+([가-힣]+구)", region)
    if district_query:
        city, district = district_query.groups()
        exact_keys = {region_key, city + district}
        entity = entity or {}
        district_key = real_estate_search.compact(entity.get("district") or "")
        if district_key in exact_keys:
            return True
        if district_key == district and real_estate_search.compact(entity.get("city") or "") == city + "시":
            return True
        if city == "화성" and (
            district_key == "화성시" or str(entity.get("cortarNo") or "").startswith("41590")
        ):
            changes = building_register_identity.changes(entity)
            return bool(changes and real_estate_search.compact(changes[-1]["toRegion"]) == "경기도" + region_key)
        return not district_key and real_estate_search.compact(row.get("region") or "") in exact_keys
    if region_key in {"서울", "서울시", "서울특별시"}:
        province_key = real_estate_search.compact((entity or {}).get("province") or "")
        city_key = real_estate_search.compact((entity or {}).get("city") or "")
        if province_key:
            return province_key in {"서울", "서울시", "서울특별시"}
        if city_key:
            return city_key in {"서울", "서울시", "서울특별시"}
        return str(row.get("region") or "").strip() in SEOUL_DISTRICTS
    if region_key in {"경기", "경기도"}:
        province_key = real_estate_search.compact((entity or {}).get("province") or "")
        city_key = real_estate_search.compact((entity or {}).get("city") or "")
        district_key = real_estate_search.compact((entity or {}).get("district") or "")
        if province_key:
            return province_key in {"경기", "경기도"}
        if city_key in GYEONGGI_REGION_KEYS:
            return True
        if district_key in GYEONGGI_REGION_KEYS:
            return True
        return str(row.get("region") or "").strip() in GYEONGGI_REGIONS
    if region_key in INCHEON_BROAD_KEYS:
        province_key = real_estate_search.compact((entity or {}).get("province") or "")
        city_key = real_estate_search.compact((entity or {}).get("city") or "")
        if province_key:
            return province_key in INCHEON_BROAD_KEYS
        if city_key:
            return city_key in INCHEON_BROAD_KEYS
        return real_estate_search.compact(row.get("region") or "") in {
            real_estate_search.compact(item) for item in INCHEON_DISTRICTS
        }
    if region_key in INCHEON_REGION_KEYS:
        # `인천중구`처럼 시 이름이 붙은 표기. 서울 중구와 섞이면 안 되므로
        # 인천 소속인지부터 확인하고 자치구를 비교한다.
        province_key = real_estate_search.compact((entity or {}).get("province") or "")
        city_key = real_estate_search.compact((entity or {}).get("city") or "")
        if province_key and province_key not in INCHEON_BROAD_KEYS:
            return False
        if not province_key and city_key and city_key not in INCHEON_BROAD_KEYS:
            return False
        district_key = real_estate_search.compact((entity or {}).get("district") or "")
        target = region_key[len(real_estate_search.compact("인천")):]
        return district_key == target or real_estate_search.compact(
            row.get("region") or ""
        ) == target
    if region_key in AMBIGUOUS_DISTRICT_KEYS:
        province_key = real_estate_search.compact((entity or {}).get("province") or "")
        city_key = real_estate_search.compact((entity or {}).get("city") or "")
        if province_key in INCHEON_BROAD_KEYS or city_key in INCHEON_BROAD_KEYS:
            return False
    region_variants = _name_variants(region_key)
    # 단지명에 들어간 지명(예: 송파구의 '강남팰리스')을 실제 소재지로
    # 오인하지 않도록 지역 필드는 행정구역 정보만 비교한다.
    row_values = [row.get("region", "")]
    entity_values = []
    if entity:
        entity_values = [
            entity.get("province", ""),
            entity.get("city", ""),
            entity.get("district", ""),
            entity.get("legalDong", ""),
            entity.get("category", ""),
        ]
    for value in [*row_values, *entity_values]:
        key = real_estate_search.compact(value)
        if not key:
            continue
        key_variants = _name_variants(key)
        if any(
            _region_keys_overlap(left, right)
            for left in region_variants
            for right in key_variants
        ):
            return True
    return False


def _region_keys_overlap(left, right):
    """서로 다른 행정구역이 부분 문자열로 겹쳐서 생기는 오탐을 막는다.

    `남양주시`를 찾을 때 `양주시` 단지가 걸리면 안 된다. 반대로 `수원`으로
    `수원영통구`를 찾는 상위-하위 관계는 그대로 통과시켜야 한다. 그래서
    짧은 쪽이 그 자체로 실재하는 시·군·구 이름일 때만 접두 일치를 요구한다.
    """
    if left == right:
        return True
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    if len(shorter) < 2 or shorter not in longer:
        return False
    if shorter in KNOWN_REGION_STEMS and not longer.startswith(shorter):
        return False
    return True


def _fit_status(mid_price, budget):
    if not budget:
        return ("정보 필요", "mention", 99)
    ratio = mid_price / budget if mid_price else 999
    if ratio <= 0.8:
        return ("예산 여유", "up", 1)
    if ratio <= 1.0:
        return ("예산 안", "up", 0)
    if ratio <= MAX_PURCHASE_POWER_RATIO + 1e-9:
        return ("상한 근접", "wait", 2)
    return ("제외", "mention", 3)


def _price_score(row, strategy):
    ratio = (row.get("midPriceEok") or 0) / (row.get("_budgetEok") or 1)
    target = {"buffer": 0.82, "stretch": 0.99}.get(strategy, 0.92)
    # 저렴한 단지를 무조건 상위에 두지 않고, 사용자가 고른 예산 사용 방식에 가까운지를 본다.
    return max(0, round(35 - abs(ratio - target) * 110, 1))


def _priority_score(row, entity, priority):
    # 단지명·지역명 키워드를 교통·학군·상품성의 근거로 쓰면 오추천이 된다.
    # 검증 가능한 데이터가 들어오기 전까지는 해당 우선순위에 가점을 주지 않는다.
    priorities = set(_multi_values(priority))
    if priorities.intersection({"price_buffer", "undervalued"}):
        ratio = (row.get("midPriceEok") or 0) / (row.get("_budgetEok") or 1)
        return 8 if ratio <= 0.85 else 4 if ratio <= 0.95 else 0
    return 0


def _single_commute_score(row, entity, commute):
    commute_key = real_estate_search.compact(commute)
    if not commute_key:
        return 0, ""
    region_values = [row.get("region", "")]
    if entity:
        region_values.extend([entity.get("district", ""), entity.get("city", "")])
    region_keys = {real_estate_search.compact(value) for value in region_values if value}
    if any(region_key and (region_key in commute_key or commute_key in region_key) for region_key in region_keys):
        return 12, f"{commute}와 같은 생활권으로 1차 분류"
    for group in COMMUTE_AFFINITY:
        if not any(real_estate_search.compact(alias) in commute_key for alias in group["aliases"]):
            continue
        score = max((group["regions"].get(value, 0) for value in region_keys), default=0)
        if score:
            return score, f"{commute} 접근성을 권역 기준으로 우선 반영"
        return 0, ""
    return 0, ""


def _commute_score(row, entity, commute):
    commutes = _multi_values(commute)
    if not commutes:
        return 0, ""
    scores = []
    matched = []
    for term in commutes:
        score, reason = _single_commute_score(row, entity, term)
        scores.append(score)
        if reason and score:
            matched.append(term)
    score = round(sum(scores) / len(scores), 1)
    if not matched:
        return score, ""
    return score, f"{'·'.join(matched)} 생활권을 권역 기준으로 함께 반영"


def _purpose_score(row, purpose):
    """매수 목적이 요구하는 단지 속성만 본다.

    예산을 얼마나 쓸지는 여기서 판단하지 않는다. 그건 사용자가 고른
    `가격 전략`(buffer/stretch)이 전담하고 `_price_score`가 35점으로 반영한다.

    예전에는 여기서 `실거주면 예산의 90% 이하일 때 +3점`처럼 싼 집에 가점을
    줬는데, 그러면 사용자가 `예산 최대 활용(stretch)`을 골라도 목적 가점이
    이를 되돌려 버린다. 실제로 검토 기준선 6.2억인 사용자에게 5.2억짜리가
    1순위로 올라왔다. README의 `검토 기준선에 가까운 순으로 우선 비교한다`는
    기준과도 어긋난다. 두 축은 독립이어야 한다.
    """
    purposes = _multi_values(purpose)
    if not purposes:
        return 0
    households = row.get("households") or 0
    scores = []
    for item in purposes:
        if item == "live":
            scores.append(4 if households >= 1000 else 1)
        elif item == "move":
            scores.append(4 if households >= 1500 else 1)
        elif item == "invest":
            scores.append(
                4 if _has_verified_price(row) and row.get("transactionCount") else 0
            )
    return round(sum(scores) / len(scores), 1) if scores else 0


def _candidate_score(row, entity, purpose, priority, commute, price_strategy):
    row["_budgetEok"] = row.get("_budgetEok") or 0
    commute_score, _ = _commute_score(row, entity, commute)
    return (
        _price_score(row, price_strategy)
        + _priority_score(row, entity, priority)
        + _purpose_score(row, purpose)
        + min(commute_score, 12)
        + min(row.get("households") or 0, 5000) / 500
        + min((row.get("transactionCount") or 0), 20) / 2
    )


def _budget_near_sort_key(row):
    try:
        raw_gap = float(row.get("budgetGapEok", 999))
    except (TypeError, ValueError):
        raw_gap = 999
    budget_bucket = 0 if raw_gap >= 0 else 1
    gap = raw_gap if raw_gap >= 0 else abs(raw_gap)
    return (
        budget_bucket,
        row.get("_fitRank", 99),
        gap,
        -row.get("_score", 0),
        -row.get("midPriceEok", 0),
        row.get("name", ""),
    )


def _candidate_price_distance_key(row, budget_eok):
    price = _candidate_display_price(row)
    return (
        abs(price - budget_eok) if price else float("inf"),
        price > budget_eok,
        -_float_value(row.get("_score")),
        row.get("name", ""),
    )


def _priority_reason(row, priority):
    ratio = (row.get("midPriceEok") or 0) / (row.get("_budgetEok") or 1)
    if set(_multi_values(priority)).intersection({"price_buffer", "undervalued"}) and ratio <= 0.95:
        return "추정 구매력을 모두 쓰지 않는 가격 구간"
    return ""


def _decision_support(row, entity, purpose, priority, commute, move_timing, price_strategy, region):
    budget = row.get("_budgetEok") or 0
    mid_price = row.get("midPriceEok") or 0
    ratio = mid_price / budget if budget else 999
    reasons = []
    risks = []
    checks = []
    breakdown = []
    purposes = set(_multi_values(purpose))
    priorities = set(_multi_values(priority))
    commutes = _multi_values(commute)

    if mid_price:
        price_score = _price_score(row, price_strategy)
        reasons.append(f"기준 가격 {mid_price:.1f}억 · 검토 기준선 {budget:.1f}억 대비 {round((1 - ratio) * 100)}% 여유")
        breakdown.append({"label": "예산", "score": price_score, "outOf": 35, "detail": f"{PRICE_STRATEGY_LABELS.get(price_strategy, '예산 균형')} 기준", "kind": "fit"})
        if ratio <= 0.75 and price_strategy != "buffer":
            risks.append("예산을 크게 남기는 후보예요. 입지·연식·면적의 교환 조건을 직접 비교해야 해요.")
    else:
        reasons.append("지역·면적·세대수·연식 필수 조건을 통과")
        risks.append("최근 동일 면적대 실거래가 없어 예산과 대출 가능 여부는 판정하지 않았어요.")
        breakdown.append({"label": "예산", "score": 0, "outOf": 35, "detail": "최근 거래 없음", "kind": "confidence"})

    commute_score, commute_reason = _commute_score(row, entity, commute)
    commute_access_score = round(max(0, min(commute_score, 12)) / 12 * 100, 1) if commutes else None
    commute_access_reason = ""
    if commute_reason and commute_score:
        commute_access_reason = commute_reason
        reasons.append(commute_reason)
        breakdown.append({"label": "생활권", "score": commute_score, "outOf": 12, "detail": "권역 기준 1차 일치", "kind": "fit"})
        risks.append(f"{'·'.join(commutes)}까지 실제 출근 시간은 지도 경로로 재확인 필요")
    elif commutes:
        commute_access_reason = f"{'·'.join(commutes)} 실제 경로는 미연결 · 권역 기준으로만 확인"
        risks.append(f"{'·'.join(commutes)}까지 실제 이동시간 데이터는 아직 연결되지 않았어요.")
        # 경로 데이터가 없어 판단하지 못한 것이므로 적합도(fit) 분모에 넣지 않는다.
        # kind="fit"으로 0점을 주면 결측이 곧 감점이 되어 적합도 라벨이 왜곡된다.
        breakdown.append({"label": "생활권", "score": 0, "outOf": 12, "detail": "실제 경로 확인 필요", "kind": "confidence"})
    elif region:
        reasons.append(f"선호 지역({', '.join(_region_terms(region))}) 안에서만 비교")
    priority_reason = _priority_reason(row, priority)
    if priority_reason:
        reasons.append(priority_reason)
    for unverified in ("school", "newer"):
        if unverified in priorities:
            missing_label = PRIORITY_LABELS.get(unverified, unverified)
            risks.append(f"{missing_label}의 검증 데이터가 아직 없어 후보 순위에는 반영하지 않았어요.")

    households = row.get("households") or 0
    if "live" in purposes and households >= 1000:
        reasons.append(f"{households:,}세대 규모로 실거주 비교 후보에 포함")
    if "move" in purposes and households >= 1500:
        reasons.append(f"{households:,}세대 규모로 갈아타기 비교 후보에 포함")
    jeonse_ratio = _float_value(row.get("jeonseRatioPct"))
    if "invest" in purposes:
        if jeonse_ratio:
            reasons.append(
                f"최근 전세 실거래 기준 전세가율 {jeonse_ratio:g}% 확인"
            )
            risks.append("보유세·거래비용은 아직 반영되지 않음")
        else:
            risks.append("전세가율·보유세·거래비용은 아직 반영되지 않음")

    if households:
        breakdown.append({"label": "단지 규모", "score": round(min(households, 5000) / 500, 1), "outOf": 10, "detail": f"{households:,}세대", "kind": "fit"})
    else:
        risks.append("단지 세대수 데이터를 연결하지 못해 규모 비교에는 반영하지 않았어요.")

    building_age = row.get("buildingAge") or 0
    build_year = row.get("buildYear") or 0
    if build_year:
        breakdown.append({"label": "연식", "score": max(1, round(10 - min(building_age, 30) / 3, 1)), "outOf": 10, "detail": f"{build_year}년 사용승인 · {building_age}년차", "kind": "fit"})
    else:
        risks.append("사용승인일 데이터를 연결하지 못해 연식은 직접 확인해야 해요.")

    if _has_verified_price(row):
        count = row.get("transactionCount") or 0
        latest_deal_price = _float_value(row.get("latestDealPriceEok"))
        recent_median_price = _float_value(row.get("recentMedianPriceEok"))
        estimated_low = _float_value(row.get("estimatedMinPriceEok"))
        estimated_high = _float_value(row.get("estimatedMaxPriceEok"))
        if estimated_low and estimated_high:
            reasons.append(f"최근 동일 면적대 실거래 {count}건으로 현재 예상 거래가 {_price_text(estimated_low)}~{_price_text(estimated_high)} 산정")
            age_days = _int_value(row.get("estimatedPriceAgeDays"))
            if age_days > 30:
                age_label = f"약 {max(1, round(age_days / 30))}개월 전" if age_days < 180 else f"{max(1, round(age_days / 30))}개월 전"
                risks.insert(0, f"마지막 실거래가 {age_label}이라 지금 나온 매물가와 차이날 수 있어요.")
        elif latest_deal_price:
            reasons.append(f"가장 최근 동일 면적대 실거래 {_deal_price_text(latest_deal_price)}를 기준 가격으로 사용")
            if count < 3:
                risks.insert(0, f"최근 실거래 표본이 {count}건으로 적어 가격 차이 판단은 보수적으로 해야 해요.")
            elif recent_median_price:
                deal_gap_percent = round(abs(latest_deal_price - recent_median_price) / recent_median_price * 100)
                if deal_gap_percent >= 15:
                    risks.insert(0, f"가장 최근 실거래가 최근 6개월 동일 면적 중앙값과 {deal_gap_percent}% 차이 나요. 특별한 가격 근거가 없다면 신중 검토하세요.")
                elif deal_gap_percent >= 10:
                    risks.insert(0, f"가장 최근 실거래가 최근 6개월 동일 면적 중앙값과 {deal_gap_percent}% 차이 나요. 동·층·향·수리 상태와 현재 호가를 확인하세요.")
        elif count >= 3:
            reasons.append(f"최근 동일 면적대 실거래 {count}건을 가격에 반영")
        else:
            risks.append(f"최근 실거래 표본이 {count}건으로 적음")
        confidence = row.get("estimatedPriceConfidence") or ("높음" if count >= 3 else "보통")
        price_detail = (
            f"최근 6개월 동일 면적 실거래 {count}건으로 추정"
            if estimated_low and estimated_high
            else f"최근 실거래 1건 기준 · 최근 6개월 {count}건 확인"
            if row.get("latestDealPriceEok") else f"최근 동일 면적대 실거래 {count}건 반영"
        )
        breakdown.append({"label": "가격 신뢰도", "score": round(min(count, 20) / 2, 1), "outOf": 10, "detail": price_detail, "kind": "confidence"})
    else:
        if row.get("lastObservedDealDate"):
            last_price = _deal_price_text(row.get("lastObservedDealPriceEok")) if row.get("lastObservedDealPriceEok") else "가격"
            risks.append(f"6개월 내 동일 면적 실거래가 없어 마지막 실거래 {row.get('lastObservedDealDate')} · {last_price}와 현재 호가 차이 확인 필요")
        else:
            risks.append("현재 가격은 보강 가격대이며 최신 호가와 실거래 재확인 필요")
        confidence = "보통"
        breakdown.append({"label": "가격 신뢰도", "score": 0, "outOf": 10, "detail": "실거래 표본 보강 필요", "kind": "confidence"})

    if commutes:
        checks.append(f"평일 출근 시간대 {'·'.join(commutes)}까지 문 앞 이동시간")
    if "school" in priorities:
        checks.append("배정 학교·통학 동선·학원가 접근성")
    if "newer" in priorities:
        checks.append("정확한 준공연도·주차대수·커뮤니티 시설")
    if priorities.intersection({"price_buffer", "undervalued"}):
        checks.append("저가 거래의 층·동·수리 상태 차이")
    if priorities == {"transport"}:
        checks.append("역까지 도보 동선과 혼잡 시간대")
    if "move" in purposes:
        checks.append("기존 주택 매각일과 새집 잔금일 연결 가능성")
    else:
        checks.append("최신 매물 호가와 같은 면적의 최근 실거래")
    if move_timing and move_timing != "flexible":
        checks.append(f"{MOVE_TIMING_LABELS.get(move_timing, move_timing)} 입주 가능한 매물 여부")

    if commute_score >= 8:
        candidate_type = "생활권 우선형"
    elif building_age and building_age <= 10:
        candidate_type = "연식 균형형"
    elif price_strategy == "buffer":
        candidate_type = "예산 여유형"
    else:
        candidate_type = "예산 균형형"

    fit_breakdown = [item for item in breakdown if item.get("kind") == "fit"]
    fit_score = round(
        100 * sum(item["score"] for item in fit_breakdown) / max(1, sum(item["outOf"] for item in fit_breakdown))
    )
    if fit_score >= 80:
        match_label = "매우 잘 맞아요"
    elif fit_score >= 65:
        match_label = "대체로 잘 맞아요"
    elif fit_score >= 50:
        match_label = "보통이에요"
    else:
        match_label = "조건을 더 확인해보세요"

    if ratio <= 0.9:
        summary_start = "예산 범위에 여유가 있어요"
    elif ratio <= 1:
        summary_start = "예산 상한 안에서 검토할 수 있어요"
    else:
        summary_start = "예산 상한을 넘을 수 있어요"
    if building_age >= 15:
        match_summary = f"{summary_start}. 준공 {building_age}년차라 연식은 직접 확인해보세요."
    elif households and households < 500:
        match_summary = f"{summary_start}. {households:,}세대 단지라 관리와 거래 여건을 확인해보세요."
    else:
        match_summary = f"{summary_start}. 단지 규모와 연식도 함께 비교해보세요."

    return {
        "reasons": reasons[:3],
        "risks": risks[:3],
        "nextChecks": checks[:3],
        "dataConfidence": confidence,
        "commuteAccessRequested": bool(commutes),
        "commuteAccessScore": commute_access_score,
        "commuteAccessReason": commute_access_reason,
        "commuteMatched": bool(commute_reason and commute_score),
        "candidateType": candidate_type,
        "matchScore": max(0, min(100, fit_score)),
        "matchLabel": match_label,
        "matchSummary": match_summary,
        "scoreBreakdown": breakdown,
    }


def _action(status):
    return {
        "예산 여유": "남는 예산을 입지·연식·수리비와 함께 비교해볼 만해요.",
        "예산 안": "최근 실거래와 현재 호가를 바로 비교해볼 만해요.",
        "제외": "현재 예산에서는 후순위로 두는 편이 좋아요.",
    }.get(status, "가격 데이터를 더 보강해야 해요.")


NEARBY_REGION_SUGGESTION_LIMIT = 3
NEARBY_REGION_SAMPLE_LIMIT = 3
NEARBY_REGIONS_SCHEMA_VERSION = 3


def _nearby_row_price(row):
    return (
        _float_value(row.get("midPriceEok"))
        or _float_value(row.get("averagePriceEok"))
        or _float_value(row.get("minPriceEok"))
    )


def _collect_nearby_candidate(bucket, nearby_keys, row, entity, min_area, min_households, max_building_age):
    """지역 조건 탈락 행이 인접 지역 소속이면 추천용 버킷에 담는다.

    메인 필터 루프에서 어차피 버려지는 행을 재활용하므로 추가 순회 비용이 없다.
    지역 외 조건(면적·세대수·연식)은 동일하게 적용해 추천 숫자의 신뢰를 지킨다.
    """
    entity = entity or {}
    raw_region = entity.get("district") or row.get("region") or entity.get("city") or ""
    region = region_adjacency.normalize_region(raw_region)
    if not region or real_estate_search.compact(region) not in nearby_keys:
        return
    price = _nearby_row_price(row)
    if not price:
        return
    if min_area:
        _, area_max = _area_range(row.get("areaLabel"))
        if area_max and area_max < min_area:
            return
    if min_households:
        households = real_estate_search._int_value(entity.get("households")) if entity else 0
        if households < min_households:
            return
    if max_building_age:
        building_age = _building_profile(entity)["buildingAge"]
        if not building_age or building_age > max_building_age:
            return
    entity_key = str(entity.get("dedupeKey") or "").strip()
    legal_dong = str(row.get("legalDong") or entity.get("legalDong") or "").strip()
    jibun = str(row.get("jibun") or _entity_jibun(entity) or "").strip()
    if entity_key:
        key = ("entity", entity_key, _entity_jibun(entity), entity.get("apartmentId"))
    elif legal_dong or jibun:
        key = (
            "address",
            real_estate_search.compact(raw_region),
            real_estate_search.compact(legal_dong),
            apartment_identity.parcel_key(jibun, legal_dong),
        )
    else:
        key = ("name", _apartment_name_base(row.get("name", "")), real_estate_search.compact(raw_region))
    entries = bucket.setdefault(region, {})
    # 같은 단지의 여러 면적 밴드 중 가장 낮은 가격을 기준으로 적합 여부를 본다.
    if key not in entries or price < entries[key]["price"]:
        entries[key] = {
            "name": str(row.get("name") or "").strip(),
            "price": price,
            "verifiedPrice": _has_verified_price(row),
        }


def _nearby_region_suggestions(bucket, nearby_scope, policy_profile, can_estimate_budget, fallback_budget_eok):
    """인접 지역별 '예산 안 후보' 수를 계산해 추천 목록으로 정리한다.

    지역별 대출 규제(LTV 등)가 달라 검토 기준선이 지역마다 다르므로,
    프로필 계산이 가능하면 지역별 상한을 다시 계산해 적합 여부를 판정한다.
    """
    suggestions = []
    ceiling_cache = {}
    for order, region in enumerate(nearby_scope):
        entries = bucket.get(region)
        if not entries:
            continue
        if can_estimate_budget:
            if region not in ceiling_cache:
                try:
                    ceiling_cache[region] = policy_evaluator.estimated_purchase_ceiling(
                        policy_profile, [region],
                    )
                except Exception:
                    ceiling_cache[region] = fallback_budget_eok
            region_budget = ceiling_cache[region]
        else:
            region_budget = fallback_budget_eok
        if not region_budget or region_budget <= 0:
            continue
        fits = [
            item for item in entries.values()
            if _fit_status(item["price"], region_budget)[0] != "제외"
        ]
        if not fits:
            continue
        fits.sort(key=lambda item: (item["price"], item["name"]))
        suggestions.append({
            "region": region,
            "hop": 1,
            "count": len(fits),
            "verifiedPriceCount": sum(1 for item in fits if item.get("verifiedPrice")),
            "referencePriceCount": sum(1 for item in fits if not item.get("verifiedPrice")),
            "budgetEok": region_budget,
            "budgetText": _price_text(region_budget),
            "minPriceEok": fits[0]["price"],
            "maxFitPriceEok": fits[-1]["price"],
            "samples": [item["name"] for item in fits[:NEARBY_REGION_SAMPLE_LIMIT]],
            "_order": order,
        })
    suggestions.sort(key=lambda item: (item["hop"], -item["count"], item["_order"]))
    result = suggestions[:NEARBY_REGION_SUGGESTION_LIMIT]
    for item in result:
        item.pop("_order", None)
    return result


def _collect_cached_nearby_candidates(
    bucket,
    nearby_keys,
    min_area,
    min_households,
    max_building_age,
):
    """Enrich nearby buckets from local transaction caches only."""
    preferred_area = _preferred_area_label(min_area)
    for entity in real_estate_search.APARTMENT_MASTER:
        if entity.get("aggregate"):
            continue
        raw_region = entity.get("district") or entity.get("city") or ""
        normalized_region = region_adjacency.normalize_region(raw_region)
        if real_estate_search.compact(normalized_region) not in nearby_keys:
            continue
        seed_row = {
            "name": str(entity.get("name") or "").strip(),
            "region": raw_region,
            "areaLabel": preferred_area,
        }
        if not seed_row["name"] or _is_rental_apartment(seed_row, entity):
            continue
        households = real_estate_search._int_value(entity.get("households"))
        if min_households and households < min_households:
            continue
        if max_building_age:
            building_age = _building_profile(entity)["buildingAge"]
            if not building_age or building_age > max_building_age:
                continue
        try:
            live = molit_transactions.cached_price_band_for_apartment(
                seed_row["name"],
                region=raw_region,
                area_label=preferred_area,
                entity=entity,
            )
            if not live and min_area:
                live = molit_transactions.cached_price_band_for_apartment_min_area(
                    seed_row["name"],
                    region=raw_region,
                    min_area=min_area,
                    entity=entity,
                )
        except Exception:
            continue
        if not live:
            continue
        live_price = (
            _float_value(live.get("currentEstimateMidPriceEok"))
            or _float_value(live.get("midPriceEok"))
            or _float_value(live.get("averagePriceEok"))
            or _float_value(live.get("minPriceEok"))
        )
        if not live_price:
            continue
        _collect_nearby_candidate(
            bucket,
            nearby_keys,
            {
                **seed_row,
                **live,
                "midPriceEok": live_price,
                "priceSource": "molit",
                "priceIdentityVerified": True,
            },
            entity,
            min_area,
            min_households,
            max_building_age,
        )


def _nearby_suggestions_with_cached_fallback(
    bucket,
    nearby_scope,
    nearby_keys,
    policy_profile,
    can_estimate_budget,
    fallback_budget_eok,
    min_area,
    min_households,
    max_building_age,
    use_cached_live,
):
    if use_cached_live and nearby_keys:
        _collect_cached_nearby_candidates(
            bucket,
            nearby_keys,
            min_area,
            min_households,
            max_building_age,
        )
    return _nearby_region_suggestions(
        bucket,
        nearby_scope,
        policy_profile,
        can_estimate_budget,
        fallback_budget_eok,
    )


def _candidate_policy_context(
    budget,
    region,
    home_ownership="unknown",
    first_time=False,
    cash_eok=0,
    annual_income=0,
    monthly_debt_payment=0,
    co_borrower=False,
    spouse_annual_income=0,
    spouse_monthly_debt_payment=0,
    mortgage_rate=0,
    loan_term_years=30,
    purchase_cost_rate=0,
    mortgage_rate_type="",
):
    """Resolve the shared user profile and regional purchase ceiling."""
    policy_profile = policy_evaluator.user_profile(
        home_ownership=home_ownership,
        first_time=first_time,
        cash_eok=cash_eok,
        annual_income=annual_income,
        monthly_debt_payment=monthly_debt_payment,
        co_borrower=co_borrower,
        spouse_annual_income=spouse_annual_income,
        spouse_monthly_debt_payment=spouse_monthly_debt_payment,
        mortgage_rate=mortgage_rate,
        loan_term_years=loan_term_years,
        purchase_cost_rate=purchase_cost_rate,
        mortgage_rate_type=mortgage_rate_type,
    )
    budget_eok = _budget_eok(budget)
    budget_source = "input"
    can_estimate_budget = bool(
        policy_profile["cashEok"]
        and policy_profile["annualIncomeManwon"]
        and policy_profile["mortgageRatePercent"]
    )
    estimate_regions = _region_terms(region) or ["서울시", "경기도"]
    # 화면에 표시한 검토 가능 금액은 후보 검색의 상한과 반드시 같아야 한다.
    # 지역별 대출 규칙으로 여기서 다시 계산하면, 사용자는 6.3억을 보고도
    # 9억대 후보를 받게 된다. 금액을 받지 못한 경우에만 새로 계산한다.
    if budget_eok <= 0:
        if not (
            policy_profile["cashEok"]
            and policy_profile["annualIncomeManwon"]
            and policy_profile["mortgageRatePercent"]
        ):
            return {
                "error": "자기자금, 주 대출 신청자 연소득, 예상 대출금리를 입력해 주세요.",
                "status": 400,
            }
        budget_eok = policy_evaluator.estimated_purchase_ceiling(
            policy_profile,
            estimate_regions,
        )
        budget_source = "calculated"
        if budget_eok <= 0:
            return {
                "error": "입력한 소득·부채·자기자금 기준으로 검토 가능 금액을 계산하지 못했어요.",
                "status": 400,
            }
    return {
        "profile": policy_profile,
        "budgetEok": budget_eok,
        "budgetSource": budget_source,
        "canEstimateBudget": can_estimate_budget,
    }


def _attach_policy_impacts(rows, policy_profile):
    for row in rows:
        entity = _price_lookup_entity(row)
        row["policyImpact"] = (
            policy_evaluator.evaluate_candidate(row, entity=entity, profile=policy_profile)
            if _candidate_display_price(row) > 0
            else None
        )


_COMPARISONS = OrderedDict()
_COMPARISON_LOCK = threading.Lock()
_COMPARISON_FLIGHTS = weakref.WeakValueDictionary()
_COMPARISON_STATS = {"comparisonHits": 0, "comparisonPrewarmed": 0, "comparisonPrewarmHits": 0, "comparisonDiskHits": 0}


def comparison_stats():
    with _COMPARISON_LOCK:
        return dict(_COMPARISON_STATS)


def comparison_revision():
    return (shared_data.market_revision(), datetime.date.today(),
            molit_transactions.catalogue_revision(), kakao_station_distances.cache_revision())


def _comparison_key(entity, area_label):
    scope = molit_transactions.area_scope(area_label)
    if not scope or not entity.get("apartmentId") or shared_data.mode() == "isolated":
        return None
    return (comparison_revision(), entity["apartmentId"], entity.get("district"),
            entity.get("legalDong"), entity.get("jibun"), entity.get("approvedAt"),
            entity.get("households"), entity.get("latitude"), entity.get("longitude"),
            scope["minSqm"], scope["maxSqm"], scope["upperInclusive"])


def attach_price_comparison(row, entity, area_label, *, prewarm=False):
    """Share only public price evidence, even when different budgets overlap."""
    entity = entity or {}
    key = _comparison_key(entity, area_label)
    if key is None and prewarm:
        return
    # One builder per apartment/area/version. Never serialize unrelated comparisons.
    with _COMPARISON_LOCK:
        flight = _COMPARISON_FLIGHTS.setdefault(key, threading.Lock()) if key else nullcontext()
    with flight:
        if key:
            with _COMPARISON_LOCK:
                cached = _COMPARISONS.get(key)
                if cached is not None:
                    _COMPARISONS.move_to_end(key)
                    if not prewarm:
                        _COMPARISON_STATS["comparisonHits"] += 1
                        if cached[1]:
                            _COMPARISON_STATS["comparisonPrewarmHits"] += 1
            if cached is not None:
                if prewarm:
                    return
                row["priceComparison"] = copy.deepcopy(cached[0])
                row["priceComparison"]["areaLabel"] = str(area_label).strip()
                return
        comparison = price_comparison_cache.read(key) if key else None
        restored = comparison is not None
        if restored:
            comparison["areaLabel"] = str(area_label).strip()
            with _COMPARISON_LOCK:
                _COMPARISON_STATS["comparisonDiskHits"] += 1
        else:
            try:
                comparison = report_price_comparison.compare(row, entity, [], area_label, cached_only=prewarm)
            except Exception:
                comparison = {"status": "error", "reason": "비교 단지의 실거래를 확인하지 못했어요."}
        row["priceComparison"] = comparison
        if key and comparison.get("status") == "ready" and key[0] == comparison_revision():
            if not restored:
                price_comparison_cache.write(key, comparison)
            snapshot = copy.deepcopy(comparison)
            with _COMPARISON_LOCK:
                _COMPARISONS[key] = snapshot, prewarm
                if prewarm and not restored:
                    _COMPARISON_STATS["comparisonPrewarmed"] += 1
                while len(_COMPARISONS) > 1024:
                    _COMPARISONS.popitem(last=False)


def ensure_selected_station(entity):
    """Single-complex requests prepare the same evidence before computing scores."""
    if (not shared_data.read_only() and kakao_station_distances.configured()
            and not kakao_station_distances.cached_station(entity)):
        kakao_station_distances.enrich_entities([entity], retry_unavailable=True, limit=1)


def _finalize_candidate_rows(
    rows,
    *,
    budget_eok,
    purpose="",
    priority="",
    commute="",
    move_timing="",
    price_strategy="stretch",
    region="",
    fast_mode=False,
    include_naver_links=True,
    progress_callback=None,
    verified_rows_callback=None,
    first_look_rows=None,
    defer_report_data=False,
    preview_mode=False,
    selected_apartment=False,
):
    """Attach the common display, signal, link and verdict result model."""
    if progress_callback:
        progress_callback("card_prepare", processed=0, total=len(rows))
    # The verified (middle) result only needs living-area reports for the cards
    # on the first screen. No rank, filter or score reads them, so the rest are
    # filled after that result is sent and the final result stays the same.
    first_look_ids = {id(row) for row in first_look_rows} if (
        first_look_rows is not None and verified_rows_callback and not fast_mode
    ) else None
    deferred_future = []
    for row in rows:
        if not _has_verified_price(row):
            _invalidate_unverified_price(row)
        entity = _price_lookup_entity(row)
        map_entity = entity
        row["resultSchemaVersion"] = CANDIDATE_RESULT_SCHEMA_VERSION
        row.update(_candidate_identity_fields(row, entity))
        if not defer_report_data:
            apartment_reconstruction.attach(row, entity)
        row["displayName"] = _candidate_display_name(row, entity)
        if (entity or {}).get("displayName"):
            row["displayNameSource"] = "catalogue"
        # 첫 화면부터 검수된 네이버 단지명·직링크를 쓴다. 이 작업은 로컬
        # 연결표만 읽으므로 외부 조회 실패가 후보 이름이나 시세 표시를 바꾸지
        # 않는다.
        try:
            naver_complex.attach_static_links([row])
        except Exception:
            pass
        if row.get("naverComplexName") and not (entity or {}).get("displayName") and not apartment_identity.phase_numbers(row["displayName"]):
            row["displayName"] = row["naverComplexName"]
            row["displayNameSource"] = "naver_complex"
        row["displayRegion"] = _display_region(row, entity)
        row["mapAddress"] = _map_address(row, map_entity)
        # A first direct search used to score before the report collected
        # station and school data. Bulk discovery must stay cache-only.
        single = selected_apartment and entity and _has_verified_price(row)
        if single and shared_data.mode() == "primary":
            try:
                ensure_selected_station(entity)
            except Exception:
                row["stationLookupStatus"] = "error"
        cached_location = kakao_station_distances.cached_station(entity) if entity else None
        if single:
            row.update({k: v for k, v in (cached_location or {}).items() if k not in ("latitude", "longitude")})
            cached_location = kakao_station_distances.cached_coordinates(entity) or cached_location
        if cached_location and not entity.get('sectionIdentity'):
            latitude = _float_value(cached_location.get("latitude"))
            longitude = _float_value(cached_location.get("longitude"))
            if latitude and longitude:
                row["latitude"] = latitude
                row["longitude"] = longitude
        row["displayAreaLabel"] = _display_area_label(row.get("areaLabel"))
        if entity:
            try:
                row["educationEnvironment"] = education_environment.education_environment_for_entity(
                    entity, allow_remote_lookup=bool(single and shared_data.mode() == "primary"),
                )
            except Exception:
                row["educationEnvironment"] = {"status": "error", "score": None}
        try:
            row["lifestyleChange"] = supply_forecast.lifestyle_change(row, entity)
        except Exception:
            row["lifestyleChange"] = {"status": "error"}
        row["plannedRail"] = planned_rail.planned_rail_for_candidate(row)
        if defer_report_data:
            # 생활권 분석은 목록의 가격·정렬·점수에 쓰이지 않는다.
            # 화면에 보이는 후보의 리포트 요청에서만 준비한다.
            row["futureTransformation"] = {"status": "pending"}
        elif first_look_ids is not None and id(row) not in first_look_ids:
            row["futureTransformation"] = {"status": "pending"}
            deferred_future.append((row, entity))
        else:
            row["futureTransformation"] = future_transformation.public_facts(future_transformation.analyze(row, entity))
        row.update(_decision_support(
            row,
            entity,
            purpose,
            priority,
            commute,
            move_timing,
            price_strategy,
            region,
        ))

    if verified_rows_callback:
        try:
            verified_rows_callback()
        except Exception:
            pass

    for row, entity in deferred_future:
        row["futureTransformation"] = future_transformation.public_facts(future_transformation.analyze(row, entity))

    if not fast_mode and rows:
        if progress_callback:
            progress_callback("flow_score", processed=0, total=len(rows))
        if molit_transactions.configured():
            signal_months = molit_transactions._deal_months(momentum_signals.LOOKBACK_MONTHS)
            signal_pairs = set()
            for row in rows:
                try:
                    entity = _price_lookup_entity(row)
                    if not entity:
                        continue
                    for source_row in molit_transactions.source_rows_for_entity(
                        entity, row.get("region", ""),
                    ):
                        for lawd_cd in molit_transactions.related_lawd_codes(
                            molit_transactions._row_lawd_cd(source_row)
                        ):
                            signal_pairs.update(
                                (lawd_cd, deal_ymd) for deal_ymd in signal_months
                            )
                except Exception:
                    continue
            molit_transactions.prefetch_months(signal_pairs)
        try:
            # 매수 판단 점수표는 대장 가격 차이와 지역·대장 대비 흐름까지
            # 함께 보여준다. 후보 응답 단계에서 대장 컨텍스트를 붙여
            # 점수표의 "데이터 없음" 항목을 줄인다.
            momentum_signals.attach_signals(
                rows,
                include_leader_context=True,
            )
        except Exception:
            pass

    if rows and not preview_mode:
        if progress_callback:
            progress_callback("location_score", processed=0, total=len(rows))
        if not fast_mode:
            for row in rows:
                label = row.get("areaLabel") or row.get("displayAreaLabel") or ""
                if label and row.get("priceIdentityVerified"):
                    row["tradeAreaScope"] = molit_transactions.area_scope(label)
                    attach_price_comparison(row, _price_lookup_entity(row), label)
        if not fast_mode and include_naver_links:
            try:
                naver_complex.attach_links(rows)
            except Exception:
                pass
        if not fast_mode:
            try:
                market_indicators.attach(rows)
            except Exception:
                pass
        try:
            price_valuation.attach_valuations(rows)
        except Exception:
            pass
        location_scores.attach_scores(rows, _price_lookup_entity)
        try:
            if progress_callback:
                progress_callback("final_rank", processed=len(rows), total=len(rows))
            verdicts.attach_verdicts(rows, budget_eok)
        except Exception:
            pass

    for row in rows:
        row.pop("_fitRank", None)
        row.pop("_score", None)
        row.pop("_budgetEok", None)
        row.pop("_storedPriceChecked", None)
    return rows


def _same_apartment_entity(left, right):
    if not left or not right or apartment_identity.conflicts(left, right):
        return False
    left_key = str(left.get("dedupeKey") or "").strip()
    right_key = str(right.get("dedupeKey") or "").strip()
    if left_key and right_key:
        return left_key == right_key
    return left is right or (
        real_estate_search.compact(left.get("name"))
        == real_estate_search.compact(right.get("name"))
        and real_estate_search.compact(left.get("district") or left.get("city"))
        == real_estate_search.compact(right.get("district") or right.get("city"))
    )


def apartment_candidate_result(
    name,
    region="",
    legal_dong="",
    jibun="",
    search_region="",
    area="",
    budget=0,
    purpose="",
    priority="",
    commute="",
    move_timing="",
    price_strategy="stretch",
    min_area=0,
    min_households=0,
    max_building_age=0,
    home_ownership="unknown",
    first_time=False,
    cash_eok=0,
    annual_income=0,
    monthly_debt_payment=0,
    co_borrower=False,
    spouse_annual_income=0,
    spouse_monthly_debt_payment=0,
    mortgage_rate=0,
    loan_term_years=30,
    purchase_cost_rate=0,
    mortgage_rate_type="",
    apartment_id="",
    kapt_code="",
    complex_no="",
):
    """Build one apartment through the exact same candidate result pipeline."""
    name = str(name or "").strip()
    region = str(region or "").strip()
    scope_region = str(search_region or region).strip()
    selected_area = _float_value(area)
    minimum = 0 if selected_area else _float_value(min_area)
    min_households = _int_value(min_households)
    max_building_age = _int_value(max_building_age)
    price_strategy = price_strategy if price_strategy in PRICE_STRATEGY_LABELS else "stretch"

    context = _candidate_policy_context(
        budget,
        scope_region,
        home_ownership=home_ownership,
        first_time=first_time,
        cash_eok=cash_eok,
        annual_income=annual_income,
        monthly_debt_payment=monthly_debt_payment,
        co_borrower=co_borrower,
        spouse_annual_income=spouse_annual_income,
        spouse_monthly_debt_payment=spouse_monthly_debt_payment,
        mortgage_rate=mortgage_rate,
        loan_term_years=loan_term_years,
        purchase_cost_rate=purchase_cost_rate,
        mortgage_rate_type=mortgage_rate_type,
    )
    if context.get("error"):
        # Direct search is still useful without a completed funding profile.
        context = _candidate_policy_context(
            0.01,
            "",
            home_ownership=home_ownership,
            first_time=first_time,
            cash_eok=cash_eok,
            annual_income=annual_income,
            monthly_debt_payment=monthly_debt_payment,
            co_borrower=co_borrower,
            spouse_annual_income=spouse_annual_income,
            spouse_monthly_debt_payment=spouse_monthly_debt_payment,
            mortgage_rate=mortgage_rate,
            loan_term_years=loan_term_years,
            purchase_cost_rate=purchase_cost_rate,
            mortgage_rate_type=mortgage_rate_type,
        )
        context["budgetEok"] = _budget_eok(budget)
        context["budgetSource"] = "unavailable"

    policy_profile = context["profile"]
    budget_eok = context["budgetEok"]
    entity_matches = _find_entities(name, region, legal_dong, jibun)
    requested_ids = {field: value for field, value in (
        ("apartmentId", apartment_id), ("kaptCode", kapt_code), ("complexNo", complex_no),
    ) if value}
    if requested_ids:
        entity_matches = [entity for entity in entity_matches if apartment_identity.satisfies(requested_ids, entity)]
    entity = entity_matches[0] if len(entity_matches) == 1 else None
    if not entity or entity.get("aggregate"):
        return None
    if not _matches_region({"name": name, "region": region}, entity, scope_region):
        return None
    # This path analyzes a selected complex. Tenure filters apply only to
    # discovery, since mixed-tenure sites can have verified private sales.
    households = real_estate_search._int_value(entity.get("households"))
    building = _building_profile(entity)
    if min_households and households < min_households:
        return None
    if max_building_age and (
        not building["buildingAge"] or building["buildingAge"] > max_building_age
    ):
        return None

    candidates = []
    for price_row in _load_price_bands():
        matches = _find_entities(
            price_row["name"],
            price_row.get("region", ""),
            price_row.get("legalDong", ""),
            price_row.get("jibun", ""),
        )
        if len(matches) != 1 or not _same_apartment_entity(matches[0], entity):
            continue
        area_low, area_high = _area_range(price_row.get("areaLabel"))
        if selected_area and not (area_low <= selected_area <= area_high):
            continue
        if minimum and area_high and area_high < minimum:
            continue
        candidates.append(_candidate_from_price_row(
            price_row,
            entity,
            scope_region,
            budget_eok,
            purpose,
            priority,
            commute,
            price_strategy,
        ))

    if not candidates:
        seed = _candidate_from_entity(
            entity,
            scope_region,
            minimum,
            budget_eok,
            purpose,
            priority,
            commute,
            price_strategy,
        )
        if seed:
            candidates.append(seed)

    if not candidates:
        return None
    if selected_area:
        area_label = molit_transactions.area_value(selected_area)
        for row in candidates:
            row["areaLabel"] = area_label
            row["tradeAreaScope"] = molit_transactions.area_scope(area_label)
            row["areaMin"] = selected_area
            row["areaMax"] = selected_area

    for row in candidates:
        try:
            _apply_live_price(row, preferred_min_area=minimum)
            if not _has_verified_price(row) and not row.get("latestDealDate"):
                _apply_last_observed_deal(row, preferred_min_area=minimum)
        except Exception:
            pass
        _apply_fit(row, budget_eok)
        row["_score"] = _candidate_score(
            row,
            entity,
            purpose,
            priority,
            commute,
            price_strategy,
        )

    candidates.sort(key=_budget_near_sort_key)
    candidate = candidates[0]
    _attach_policy_impacts([candidate], policy_profile)
    # The comparison set is independent of the current list and personal budget.
    _finalize_candidate_rows(
        [candidate],
        budget_eok=budget_eok,
        purpose=purpose,
        priority=priority,
        commute=commute,
        move_timing=move_timing,
        price_strategy=price_strategy,
        region=scope_region,
        selected_apartment=True,
    )
    candidate["budgetSource"] = context["budgetSource"]
    candidate["pipelineMinArea"] = minimum
    candidate["selectedArea"] = selected_area or None
    return candidate


def budget_candidates(
    budget,
    region="",
    purpose="",
    priority="",
    commute="",
    move_timing="",
    price_strategy="stretch",
    min_area=0,
    min_households=0,
    max_building_age=0,
    home_ownership="unknown",
    first_time=False,
    cash_eok=0,
    annual_income=0,
    monthly_debt_payment=0,
    co_borrower=False,
    spouse_annual_income=0,
    spouse_monthly_debt_payment=0,
    mortgage_rate=0,
    loan_term_years=30,
    purchase_cost_rate=0,
    mortgage_rate_type="",
    limit=6,
    all_matches=False,
    fast_mode=False,
    progress_callback=None,
    verified_result_callback=None,
    defer_report_data=False,
    preview_mode=False,
):
    def progress(stage, *, processed=None, total=None):
        if not progress_callback:
            return
        try:
            progress_callback(stage, processed=processed, total=total)
        except Exception:
            pass

    progress("candidate_filter")
    context = _candidate_policy_context(
        budget,
        region,
        home_ownership=home_ownership,
        first_time=first_time,
        cash_eok=cash_eok,
        annual_income=annual_income,
        monthly_debt_payment=monthly_debt_payment,
        co_borrower=co_borrower,
        spouse_annual_income=spouse_annual_income,
        spouse_monthly_debt_payment=spouse_monthly_debt_payment,
        mortgage_rate=mortgage_rate,
        loan_term_years=loan_term_years,
        purchase_cost_rate=purchase_cost_rate,
        mortgage_rate_type=mortgage_rate_type,
    )
    if context.get("error"):
        return context
    policy_profile = context["profile"]
    budget_eok = context["budgetEok"]
    budget_source = context["budgetSource"]
    can_estimate_budget = context["canEstimateBudget"]
    price_strategy = price_strategy if price_strategy in PRICE_STRATEGY_LABELS else "stretch"
    min_area = _float_value(min_area)
    min_households = _int_value(min_households)
    max_building_age = _int_value(max_building_age)

    rows = []
    filtered = {
        "region": 0,
        "identity": 0,
        "price": 0,
        "area": 0,
        "households": 0,
        "buildingAge": 0,
        "rental": 0,
        "noLastDeal": 0,
    }
    # 결과 0건일 때 추천할 인접 지역 후보를 메인 루프에서 함께 수집한다.
    nearby_scope = region_adjacency.adjacent_to(_region_terms(region)) if region else []
    nearby_keys = {real_estate_search.compact(item) for item in nearby_scope}
    nearby_bucket = {}
    for row in _load_price_bands():
        entity_matches = _find_entities(
            row["name"],
            row.get("region", ""),
            row.get("legalDong", ""),
            row.get("jibun", ""),
        )
        if len(entity_matches) > 1 and not (row.get("legalDong") and row.get("jibun")):
            filtered["identity"] += 1
            continue
        entity = entity_matches[0] if entity_matches else None
        if entity is None and not (row.get("legalDong") and row.get("jibun")):
            filtered["identity"] += 1
            continue
        if entity and entity.get("aggregate"):
            if (
                nearby_keys
                and not _is_rental_apartment(row, entity)
                and not _matches_region(row, entity, region)
            ):
                # 집계형 마스터 행은 메인 후보에서는 제외하되, 인접 지역에
                # 조건대가 존재한다는 참고 신호로는 재사용한다.
                _collect_nearby_candidate(
                    nearby_bucket, nearby_keys, row, entity,
                    min_area, min_households, max_building_age,
                )
            filtered["identity"] += 1
            continue
        if _is_rental_apartment(row, entity):
            filtered["rental"] += 1
            continue
        if not _matches_region(row, entity, region):
            filtered["region"] += 1
            if nearby_keys:
                _collect_nearby_candidate(
                    nearby_bucket, nearby_keys, row, entity,
                    min_area, min_households, max_building_age,
                )
            continue
        households = real_estate_search._int_value(entity.get("households")) if entity else 0
        building = _building_profile(entity)
        area_min, area_max = _area_range(row.get("areaLabel"))
        if min_area and area_max and area_max < min_area:
            filtered["area"] += 1
            continue
        if min_households and households < min_households:
            filtered["households"] += 1
            continue
        if max_building_age and (not building["buildingAge"] or building["buildingAge"] > max_building_age):
            filtered["buildingAge"] += 1
            continue
        candidate = _candidate_from_price_row(
            row,
            entity,
            region,
            budget_eok,
            purpose,
            priority,
            commute,
            price_strategy,
        )
        if (
            _candidate_over_purchase_cap(candidate, budget_eok)
            and _has_verified_price(candidate)
            and not (molit_transactions.enabled() and min_area)
        ):
            filtered["price"] += 1
            continue
        rows.append(candidate)

    cached_range_rows = []
    if all_matches and not fast_mode and molit_transactions.enabled():
        cached_range_rows = list(_cached_budget_range_rows(
            region, min_area, min_households, max_building_age, budget_eok,
            purpose, priority, commute, price_strategy,
        ))
    rows.extend(cached_range_rows)
    cached_range_ids = {id(row) for row in cached_range_rows}

    live_seed_count = 0
    # fast_mode에서도 시드 후보를 포함한다. 정적 가격대가 없는 지역에서
    # 1차 응답이 0건이 되어 전체 보강을 빈 화면으로 기다리지 않게 한다.
    if region and (molit_transactions.enabled() or all_matches):
        seen_seed_keys = {
            (
                real_estate_search.compact(row.get("name")),
                real_estate_search.compact(row.get("region")),
            )
            for row in rows
        }
        broad_region = _contains_broad_region(region)
        master_entities = real_estate_search.APARTMENT_MASTER
        if broad_region:
            eligible_entities = []
            broad_seed_keys = set(seen_seed_keys)
            for entity in master_entities:
                name_key = real_estate_search.compact(entity.get("name"))
                seed_region = entity.get("district") or entity.get("city") or ""
                seed_key = (name_key, real_estate_search.compact(seed_region))
                if not name_key or seed_key in broad_seed_keys or entity.get("aggregate"):
                    continue
                seed_row = {"name": entity.get("name", ""), "region": seed_region}
                if not _matches_region(seed_row, entity, region):
                    continue
                if _is_rental_apartment(seed_row, entity):
                    filtered["rental"] += 1
                    continue
                households = real_estate_search._int_value(entity.get("households"))
                building = _building_profile(entity)
                if min_households and households < min_households:
                    continue
                if max_building_age and (not building["buildingAge"] or building["buildingAge"] > max_building_age):
                    continue
                broad_seed_keys.add(seed_key)
                eligible_entities.append(entity)
            master_entities = _balanced_live_seed_entities(
                eligible_entities,
                config.BUDGET_BROAD_REGION_LIVE_SEED_LIMIT,
            )

        live_seed_entries = []
        for entity in master_entities:
            name_key = real_estate_search.compact(entity.get("name"))
            seed_region = entity.get("district") or entity.get("city") or ""
            seed_key = (name_key, real_estate_search.compact(seed_region))
            if not name_key or seed_key in seen_seed_keys:
                continue
            if _is_rental_apartment({"name": entity.get("name", "")}, entity):
                filtered["rental"] += 1
                continue
            households = real_estate_search._int_value(entity.get("households"))
            building = _building_profile(entity)
            if min_households and households < min_households:
                continue
            if max_building_age and (not building["buildingAge"] or building["buildingAge"] > max_building_age):
                continue
            candidate = _candidate_from_entity(
                entity,
                region,
                min_area,
                budget_eok,
                purpose,
                priority,
                commute,
                price_strategy,
            )
            if not candidate:
                continue
            seen_seed_keys.add(seed_key)
            live_seed_entries.append((candidate, entity))

        if broad_region:
            live_seed_rows = _broad_region_live_seed_rows(
                live_seed_entries,
                min_area,
                budget_eok,
                purpose,
                priority,
                commute,
                price_strategy,
                fast_mode=fast_mode,
                preview_mode=preview_mode,
            )
        elif fast_mode:
            # 1차 응답에서도 캐시로 가격을 붙여 98~103% 범위 밖 단지를 걸러낸다.
            live_seed_rows = _fast_cached_seed_rows(
                live_seed_entries,
                min_area,
                budget_eok,
                purpose,
                priority,
                commute,
                price_strategy,
                filtered=filtered,
                preview_mode=preview_mode,
            )
        else:
            live_seed_rows = [row for row, _entity in live_seed_entries]
        rows.extend(live_seed_rows)
        live_seed_count = len(live_seed_rows)

    if not rows:
        return {
            "candidateResultSchemaVersion": CANDIDATE_RESULT_SCHEMA_VERSION,
            "budgetEok": budget_eok,
            "budgetText": _price_text(budget_eok),
            "budgetSource": budget_source,
            "region": region,
            "purpose": purpose,
            "priority": priority,
            "priceStrategy": price_strategy,
            "commute": commute,
            "moveTiming": move_timing,
            "purposeLabel": _multi_label(purpose, PURPOSE_LABELS, "매수 검토"),
            "priorityLabel": _multi_label(priority, PRIORITY_LABELS, ""),
            "moveTimingLabel": MOVE_TIMING_LABELS.get(move_timing, ""),
            "candidates": [],
            "excludedCount": filtered["price"],
            "filterSummary": filtered,
            "noLastDealCount": 0,
            "rentalExcludedCount": filtered["rental"],
            "liveSeedCount": live_seed_count,
            "priceBandCount": len(_load_price_bands()),
            "policySnapshot": {
                **policy_evaluator.summarize([], policy_profile),
                "estimatedPurchaseCeilingEok": budget_eok,
                "budgetSource": budget_source,
            },
            "message": "입력한 필수 조건을 모두 통과한 후보를 찾지 못했어요. 면적·세대수·연식 조건을 하나씩 완화해 보세요.",
            "nearbyRegionsVersion": NEARBY_REGIONS_SCHEMA_VERSION,
            "nearbyRegions": _nearby_suggestions_with_cached_fallback(
                nearby_bucket,
                nearby_scope,
                nearby_keys,
                policy_profile,
                can_estimate_budget,
                budget_eok,
                min_area,
                min_households,
                max_building_age,
                use_cached_live=not fast_mode,
            ),
        }

    if not fast_mode and molit_transactions.enabled():
        progress("transaction_fetch", processed=0, total=len(rows))
        enrich_limit = max(1, (
            min(len(rows), config.MOLIT_TRANSACTION_ALL_MATCHES_ENRICH_LIMIT)
            if all_matches
            else max(config.MOLIT_TRANSACTION_ENRICH_LIMIT, max(limit, 1))
        ))
        priced_rows = [
            row for row in rows if not row.get("_liveLookup") and id(row) not in cached_range_ids
        ]
        live_lookup_rows = [row for row in rows if row.get("_liveLookup")]
        ranked_priced = sorted(
            priced_rows,
            key=lambda row: _candidate_price_distance_key(row, budget_eok),
        )
        ranked_live = sorted(
            live_lookup_rows,
            key=lambda row: (-row["_score"], -(row.get("households") or 0), row.get("buildingAge") or 999, row["name"]),
        )
        # 정적 가격 후보와 신규 실거래 조회 후보를 합쳐 전체 보강 한도를 지킨다.
        # 신규 후보에는 최대 1/3을 먼저 배정하고, 남는 자리는 어느 쪽이든 채운다.
        live_target = min(len(ranked_live), max(1, enrich_limit // 3)) if ranked_live else 0
        priced_target = min(len(ranked_priced), enrich_limit - live_target)
        preselected = [*ranked_priced[:priced_target], *ranked_live[:live_target]]
        remaining = enrich_limit - len(preselected)
        if remaining > 0:
            preselected.extend(ranked_priced[priced_target:priced_target + remaining])
            remaining = enrich_limit - len(preselected)
        if remaining > 0:
            preselected.extend(ranked_live[live_target:live_target + remaining])
        # 정적 가격대에는 최근 거래 날짜만 남기도 한다. 이 후보들까지 포함해
        # 첫 개별 조회 전에 최근 월별 자료를 지역 단위로 미리 채운다.
        missing_latest_price = [
            row for row in rows
            if _has_verified_price(row) and row.get("latestDealDate")
            and not _float_value(row.get("latestDealPriceEok"))
        ]
        recent_months = molit_transactions._deal_months()
        districts = set()
        checked = set()
        for row in [*preselected, *missing_latest_price]:
            if id(row) in checked:
                continue
            checked.add(id(row))
            try:
                entity = _price_lookup_entity(row)
                if not entity:
                    _invalidate_unverified_price(row)
                    continue
                for source_row in molit_transactions.source_rows_for_entity(
                    entity, row.get("region", ""),
                ):
                    districts.update(molit_transactions.related_lawd_codes(
                        molit_transactions._row_lawd_cd(source_row)
                    ))
            except Exception:
                continue
        # 실제로 오래 걸리는 건 월별 자료 내려받기다. 진행 숫자를 여기에 연결해
        # '0/261 확인 중'에서 멈춰 보이지 않게 한다.
        molit_transactions.prefetch_months(
            ((district, deal_ymd) for district in districts for deal_ymd in recent_months),
            progress_callback=lambda done, total: progress(
                "transaction_fetch", processed=done, total=total,
            ),
        )
        for row in missing_latest_price:
            if not _has_verified_price(row):
                continue
            try:
                _apply_live_price(row, preferred_min_area=min_area)
                _apply_fit(row, budget_eok)
                row["_score"] = _candidate_score(
                    row, _price_lookup_entity(row), purpose, priority, commute, price_strategy,
                )
            except Exception:
                continue
        for row in preselected:
            try:
                _apply_live_price(row, preferred_min_area=min_area)
                if not _has_verified_price(row) and not row.get("latestDealDate"):
                    _apply_last_observed_deal(row, preferred_min_area=min_area)
                _apply_fit(row, budget_eok)
                row["_score"] = _candidate_score(row, _price_lookup_entity(row), purpose, priority, commute, price_strategy)
            except Exception:
                continue

    if fast_mode:
        # 1차 응답도 저장된 단지별 가격 밴드를 전 후보에 적용한다. 파일 캐시
        # 적중만 허용하므로 외부 API나 월별 거래 스캔으로 응답 시간이 늘지 않는다.
        for row in rows:
            try:
                if not row.get("_storedPriceChecked"):
                    _apply_stored_live_price(row, preferred_min_area=min_area, include_jeonse=not preview_mode)
                _apply_fit(row, budget_eok)
                row["_score"] = _candidate_score(
                    row,
                    _price_lookup_entity(row),
                    purpose,
                    priority,
                    commute,
                    price_strategy,
                )
            except Exception:
                continue

    verified_rows = []
    unverified_price_count = 0
    last_deal_over_budget_count = 0
    no_last_deal_count = 0
    for row in rows:
        # Resolve broad minimum-area seeds to the selected transaction's actual
        # unit type before checking the budget. The detail query uses this label.
        area = _float_value(row.get("latestDealExclusiveArea"))
        if (not fast_mode and row.get("priceIdentityVerified") and area > 0
                and _price_in_purchase_range(_candidate_display_price(row), budget_eok)):
            exact = molit_transactions.area_value(area)
            if row.get("areaLabel") != exact or id(row) in cached_range_ids:
                resolved = {**row, "areaLabel": exact, "areaMin": area, "areaMax": area}
                resolved.pop("priceIdentityVerified", None)
                _apply_live_price(resolved, cached_only=True)
                if resolved.get("priceIdentityVerified"):
                    row.update(resolved)
        _apply_fit(row, budget_eok)
        last_observed_price = _float_value(row.get("lastObservedDealPriceEok"))
        if _candidate_over_purchase_cap(row, budget_eok):
            filtered["price"] += 1
            if last_observed_price and _fit_status(last_observed_price, budget_eok)[0] == "제외":
                last_deal_over_budget_count += 1
            continue
        if not _has_verified_price(row):
            if not _float_value(row.get("lastObservedDealPriceEok")):
                if fast_mode:
                    # 1차 응답에서는 가격 미확인 후보도 '확인 중' 상태로 먼저
                    # 노출한다. 2차(보강) 결과가 실제 실거래로 대체·정리한다.
                    verified_rows.append(row)
                    continue
                filtered["noLastDeal"] += 1
                no_last_deal_count += 1
                continue
            unverified_price_count += 1
            if not all_matches:
                continue
        if not _price_in_purchase_range(_candidate_display_price(row), budget_eok):
            filtered["price"] += 1
            continue
        verified_rows.append(row)
    rows = verified_rows

    picked = sorted(rows, key=lambda row: _candidate_price_distance_key(row, budget_eok))
    unique_rows = _dedupe_candidate_rows(picked)

    total_matched_count = len(unique_rows)

    progress("policy_check", processed=0, total=len(unique_rows))
    _attach_policy_impacts(unique_rows, policy_profile)

    policy_excluded_rows = []
    if all_matches:
        policy_allowed_rows = unique_rows
        policy_excluded_rows = [
            row for row in unique_rows
            if row.get("policyImpact") and row["policyImpact"].get("status") != "possible"
        ]
    elif policy_profile["cashEok"]:
        policy_allowed_rows = [
            row for row in unique_rows
            if not row.get("policyImpact")
            or row["policyImpact"].get("status") == "possible"
        ]
        policy_excluded_rows = [
            row for row in unique_rows
            if row.get("policyImpact")
            and row["policyImpact"].get("status") != "possible"
        ]
        policy_excluded_rows.sort(key=lambda row: (abs(row["policyImpact"].get("cashGapEok") or 999), -row["_score"]))
    else:
        policy_allowed_rows = unique_rows

    candidates = policy_allowed_rows if all_matches else policy_allowed_rows[:limit]
    policy_excluded_candidates = [] if all_matches else policy_excluded_rows[:limit]
    display_rows = [*candidates, *policy_excluded_candidates]
    # 프론트가 실제로 표시하는 후보가 비어 있으면 인접 지역 추천을 계산한다.
    # all_matches 응답은 정책상 needs_input/restricted 후보도 candidates에 담지만,
    # 화면에서는 possible/short 및 가격 확인 후보만 노출한다.
    visible_candidates = candidates
    if all_matches:
        visible_candidates = [
            row for row in candidates
            if not row.get("policyImpact")
            or row["policyImpact"].get("status") in {"possible", "short"}
        ]
    nearby_suggestions = []
    if not visible_candidates:
        nearby_suggestions = _nearby_suggestions_with_cached_fallback(
            nearby_bucket,
            nearby_scope,
            nearby_keys,
            policy_profile,
            can_estimate_budget,
            budget_eok,
            min_area,
            min_households,
            max_building_age,
            use_cached_live=not fast_mode,
        )

    result_message = ""
    if policy_profile["cashEok"] and not candidates and policy_excluded_candidates:
        result_message = "현재 자금과 정책상 대출 기준을 모두 통과한 후보가 없어요. 추가 자금 필요 후보에서 단지별 필요 금액을 확인할 수 있어요."
    elif no_last_deal_count and not candidates:
        result_message = "마지막 국토부 실거래 이력이 확인되지 않은 단지는 결과에서 제외했어요."
    elif unverified_price_count and not candidates:
        result_message = "최신 실거래를 확인하지 못한 수동 가격 후보는 결과에서 제외했어요. 국토부 API 연결을 복구한 뒤 다시 확인해 주세요."

    def result_payload(score_data_ready):
        public_candidates = candidates
        public_excluded = policy_excluded_candidates
        if not score_data_ready:
            public_candidates = [
                {key: value for key, value in row.items() if not key.startswith("_")}
                for row in candidates
            ]
            public_excluded = [
                {key: value for key, value in row.items() if not key.startswith("_")}
                for row in policy_excluded_candidates
            ]
        return {
            "candidateResultSchemaVersion": CANDIDATE_RESULT_SCHEMA_VERSION,
            "budgetEok": budget_eok,
            "budgetText": _price_text(budget_eok),
            "budgetSource": budget_source,
            "region": region,
            "purpose": purpose,
            "priority": priority,
            "priceStrategy": price_strategy,
            "commute": commute,
            "moveTiming": move_timing,
            "purposeLabel": _multi_label(purpose, PURPOSE_LABELS, "매수 검토"),
            "priorityLabel": _multi_label(priority, PRIORITY_LABELS, ""),
            "moveTimingLabel": MOVE_TIMING_LABELS.get(move_timing, ""),
            "candidates": public_candidates,
            "policyExcludedCandidates": public_excluded,
            "policyExcludedCount": 0 if all_matches else len(policy_excluded_rows),
            "policyEligibleCount": len(policy_allowed_rows),
            "allMatches": bool(all_matches),
            "initialStage": bool(fast_mode),
            "verifiedResultReady": not fast_mode,
            "candidateScoreDataReady": bool(score_data_ready),
            "totalMatchedCount": total_matched_count,
            "resultLimited": False,
            "resultLimit": total_matched_count if all_matches else limit,
            "excludedCount": filtered["price"],
            "filterSummary": filtered,
            "eligibleCount": len(rows),
            "priceBandCount": len(rows),
            "unverifiedPriceCount": unverified_price_count,
            "lastDealOverBudgetCount": last_deal_over_budget_count,
            "noLastDealCount": no_last_deal_count,
            "rentalExcludedCount": filtered["rental"],
            "liveSeedCount": live_seed_count,
            "livePriceEnabled": molit_transactions.enabled(),
            "livePriceCount": sum(1 for row in candidates if _has_verified_price(row)),
            "officialPriceBandCount": sum(1 for row in rows if _has_verified_price(row)),
            "livePriceError": molit_transactions.last_error(),
            "policySnapshot": {
                **policy_evaluator.summarize(
                    [row["policyImpact"] for row in unique_rows if row.get("policyImpact")],
                    policy_profile,
                ),
                "estimatedPurchaseCeilingEok": budget_eok,
                "budgetSource": budget_source,
            },
            "rankingNote": (
                "지역·최소면적·세대수·연식 조건을 통과하고, 최근 또는 마지막 국토부 실거래가가 확인된 단지입니다. 마지막 확인 실거래가가 검토 기준선을 넘는 단지와 실거래 이력 미확인 단지는 제외했습니다."
                if all_matches
                else "최신 실거래 근거가 확인된 후보만 표시합니다. 수동 가격과 주차·학군·매물 상태는 후보 판정에 사용하지 않습니다."
            ),
            "signalNote": momentum_signals.SIGNAL_NOTE,
            "message": result_message,
            "nearbyRegionsVersion": NEARBY_REGIONS_SCHEMA_VERSION,
            "nearbyRegions": nearby_suggestions,
        }

    def emit_verified_result():
        if verified_result_callback and not fast_mode:
            verified_result_callback(result_payload(False))

    _finalize_candidate_rows(
        display_rows,
        budget_eok=budget_eok,
        purpose=purpose,
        priority=priority,
        commute=commute,
        move_timing=move_timing,
        price_strategy=price_strategy,
        region=region,
        fast_mode=fast_mode,
        # 전체 후보의 네이버 단지 확인은 순위·가격 신뢰도와 무관한
        # 선택 보강이다. 검색 완료를 막지 않고 서버가 별도로 캐시한다.
        include_naver_links=False,
        progress_callback=progress,
        verified_rows_callback=emit_verified_result,
        defer_report_data=defer_report_data,
        preview_mode=preview_mode,
        # `전체` 목록(서버 순서)과 지금 자금으로 검토 가능한 목록의 첫 페이지.
        first_look_rows=[
            *candidates[:FIRST_LOOK_FUTURE_ROW_LIMIT],
            *visible_candidates[:FIRST_LOOK_FUTURE_ROW_LIMIT],
            *policy_excluded_candidates,
        ] if verified_result_callback else None,
    )
    return result_payload(True)
