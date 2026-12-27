"""세대수·연식이 비슷한 단지와 비교해 이 단지 시세가 싼지, 적정한지, 비싼지 판단한다.

동네·연식·브랜드 차이로 원래 비싼 단지와 단순 가격을 견주면 판단이 틀어진다.
그래서 해마다 비교 단지보다 얼마나 싸거나 비쌌는지 구하고, 지금 차이를 그 평소 값과 비교한다.
비교 단지는 가까운 곳부터 찾고, 부족하면 같은 구로, 그래도 부족하면 조건을 넓힌다.
넓혀서 얻은 결과는 정확도가 낮으므로 '자료 적음'으로 표시한다.
"""

import collections
import threading
from contextvars import ContextVar
import datetime
import statistics

import molit_transactions
import real_estate_search
import kakao_station_distances


WINDOW_MONTHS = 6
# '지금'은 최근 6개월, '평소'는 지난 연도별 가격 차이의 중간값이다.
HISTORY_YEARS = 4
LOOKBACK_MONTHS = 60
# 거래가 뜸하면 과거 비교 기간을 넓히고, 최근 6개월 표본 수는 따로 전달한다.
CURRENT_MONTHS = (6, 12, 24)
MIN_WIDER_WINDOW_TRADES = 3
MIN_WINDOW_TRADES = 2
LOW_DATA_TRADES = 5
MIN_USUAL_YEARS = 2
MIN_PEERS = 2
MAX_PEERS = 4
SHIFT_THRESHOLD_PP = 3.0
# 평소 차이를 모를 때의 단순 가격 비교 기준. 동네 차이가 섞여 있어 더 넓게 본다.
SIMPLE_THRESHOLD_PCT = 5.0
MAX_DISTANCE_METERS = 1000
AREA_ADJUST_RATIO = 0.10
MIN_PEER_HOUSEHOLDS = 100
# 위에서부터 차례로 찾고, 비교 단지 2곳을 채우면 멈춘다.
PEER_TIERS = (
    {"key": "nearby", "householdGap": 0.5, "yearGap": 10},
    {"key": "district", "householdGap": 0.5, "yearGap": 10},
    {"key": "district_wide", "householdFloor": 0.3, "yearGap": 15},
    {"key": "district_any"},
)


def _peer_entity(peer):
    """Resolve the exact peer rather than an approximate same-name search hit."""
    for key in ("apartmentId", "kaptCode", "complexNo"):
        value = str(peer.get(key) or "").strip()
        if value:
            for entity in real_estate_search.APARTMENT_MASTER:
                if str(entity.get(key) or "").strip() == value:
                    return entity
            return None
    name = real_estate_search.compact(peer.get("name"))
    region = real_estate_search.compact(peer.get("region"))
    dong = real_estate_search.compact(peer.get("legalDong"))
    jibun = str(peer.get("jibun") or "").strip()
    for entity in real_estate_search.APARTMENT_MASTER:
        if (
            real_estate_search.compact(entity.get("name")) == name
            and real_estate_search.compact(entity.get("district")) == region
            and real_estate_search.compact(entity.get("legalDong")) == dong
            and str(entity.get("jibun") or "").strip() == jibun
        ):
            return entity
    return None


def _physical_key(entity):
    district = real_estate_search.compact(entity.get("district") or entity.get("region"))
    dong = real_estate_search.compact(entity.get("legalDong"))
    jibun = str(entity.get("jibun") or "").strip()
    return (district, dong, jibun or real_estate_search.compact(entity.get("name")))


def alternative_facts(peers):
    """Attach verified master facts to budget alternatives without changing identity."""
    result = []
    for peer in peers or []:
        item = dict(peer)
        entity = _peer_entity(peer)
        if entity:
            year = _approved_year(entity)
            if year:
                item["buildingAge"] = max(0, datetime.date.today().year - year)
            if entity.get("households"):
                item["households"] = entity["households"]
        result.append(item)
    return result


def _approved_year(entity):
    try:
        return int(str(entity.get("approvedAt") or "")[:4])
    except ValueError:
        return None


def _entity_coordinates(entity, snapshot=None):
    direct = kakao_station_distances._valid_coordinates(entity.get("latitude"), entity.get("longitude"))
    if direct:
        return direct
    if snapshot is None:
        cached = kakao_station_distances.cached_station(entity) or {}
    else:
        record = kakao_station_distances._record_for_entity(entity, snapshot.get("records", {}))
        cached = kakao_station_distances._station_from_record(record) or {}
    coordinates = kakao_station_distances._valid_coordinates(cached.get("latitude"), cached.get("longitude"))
    if coordinates:
        return coordinates
    address = kakao_station_distances.entity_address(entity)
    cache = snapshot if snapshot is not None else kakao_station_distances._load_cache()
    geocode = cache.get("geocodes", {}).get(
        kakao_station_distances._coordinate_key(address), {})
    if address and geocode.get("address") == address:
        return kakao_station_distances._valid_coordinates(geocode.get("latitude"), geocode.get("longitude"))
    return None


def _peer_distance_meters(target, peer):
    own_coordinates, peer_coordinates = _entity_coordinates(target), _entity_coordinates(peer)
    return kakao_station_distances._distance_meters(*own_coordinates, *peer_coordinates) \
        if own_coordinates and peer_coordinates else None


def _resolve_report_coordinates(entity):
    """Resolve missing coordinates only for complexes selected for the report."""
    coordinates = _entity_coordinates(entity)
    if coordinates:
        return coordinates
    address = kakao_station_distances.entity_address(entity)
    try:
        # A neighborhood-only address resolves to its center, not the complex.
        if entity.get("jibun") or entity.get("address"):
            found = kakao_station_distances._coordinates_for_entity(entity, address) or {}
        else:
            found = kakao_station_distances.geocode_apartment_keyword(entity) or {}
        return kakao_station_distances._valid_coordinates(found.get("latitude"), found.get("longitude"))
    except Exception:
        return None


_COMPARISON_MONTHS = ContextVar("comparison_months", default=None)


def _transactions(entity, area_label):
    return molit_transactions.transactions_for_apartment_cached(
        entity.get("name") or "",
        region=entity.get("district") or "",
        area_label=area_label,
        lookback_months=LOOKBACK_MONTHS,
        entity=entity,
        allow_stale=True,
        monthly_cache=_COMPARISON_MONTHS.get(),
    )


def _months_back(date, today):
    return (today.year - date.year) * 12 + today.month - date.month


def _priced(trades, today, target_area=None):
    """거래를 (날짜, 가격)으로 정리한다. target_area가 있으면 그 면적 가격으로 환산한다."""
    priced = []
    for trade in trades or []:
        try:
            date = datetime.date.fromisoformat(str(trade.get("dealDate") or "")[:10])
            price = float(trade.get("dealAmountEok") or 0)
            area = float(trade.get("exclusiveArea") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or not 0 <= _months_back(date, today) < LOOKBACK_MONTHS:
            continue
        if target_area:
            if area <= 0 or abs(area / target_area - 1) > AREA_ADJUST_RATIO:
                continue
            price = price * target_area / area
        priced.append((date, price))
    return priced


def _recent(priced, today, months):
    prices = [price for date, price in priced if _months_back(date, today) < months]
    return (statistics.median(prices), len(prices)) if prices else (None, 0)


def _yearly(priced, today, months):
    """지난 연도별 중간값과 건수. '지금'에 들어간 거래는 빼서 겹치지 않게 한다."""
    first_year = today.year - HISTORY_YEARS
    groups = collections.defaultdict(list)
    for date, price in priced:
        if first_year <= date.year < today.year and _months_back(date, today) >= months:
            groups[date.year].append(price)
    return {year: (statistics.median(prices), len(prices)) for year, prices in groups.items()}


def _peer_gap(own, peer, today, months, *, min_current_own_trades=MIN_WINDOW_TRADES):
    """이 단지 ÷ 비교 단지 가격 비율의 연도별 값과 지금 값. 거래가 부족하면 이유를 돌려준다."""
    peer_now, peer_count = _recent(peer, today, months)
    own_now, own_count = _recent(own, today, months)
    if peer_count < MIN_WINDOW_TRADES or own_count < min_current_own_trades:
        return None, "recent"
    own_years, peer_years = _yearly(own, today, months), _yearly(peer, today, months)
    yearly = {
        year: own_years[year][0] / peer_years[year][0] * 100
        for year in own_years
        if year in peer_years
        and own_years[year][1] >= MIN_WINDOW_TRADES and peer_years[year][1] >= MIN_WINDOW_TRADES
    }
    if len(yearly) < MIN_USUAL_YEARS:
        return None, "history"
    usual_ratio = statistics.median(yearly.values())
    current_ratio = own_now / peer_now * 100
    return {
        "usualRatio": round(usual_ratio, 1),
        "currentRatio": round(current_ratio, 1),
        "shiftPp": round(current_ratio - usual_ratio, 1),
        "yearlyRatios": {str(year): round(ratio, 1) for year, ratio in sorted(yearly.items())},
    }, ""


def _gap_summary(own, peers, today, months):
    own_years = _yearly(own, today, months)
    yearly_gaps = []
    for year in sorted({int(year) for peer in peers for year in peer["yearlyRatios"]}):
        ratios = [peer["yearlyRatios"][str(year)] for peer in peers if str(year) in peer["yearlyRatios"]]
        yearly_gaps.append({
            "year": year,
            "gapPct": round(statistics.mean(ratios) - 100, 1),
            "peerCount": len(ratios),
            "tradeCount": own_years[year][1],
            "lowData": own_years[year][1] < LOW_DATA_TRADES,
        })
    usual_gap = round(statistics.median(entry["gapPct"] for entry in yearly_gaps), 1)
    current_gap = round(statistics.mean(peer["currentRatio"] for peer in peers) - 100, 1)
    return yearly_gaps, usual_gap, current_gap, round(current_gap - usual_gap, 1)


def _matches_tier(target, entity, tier):
    target_households, households = int(target.get("households") or 0), int(entity.get("households") or 0)
    if tier['key'] != 'district_any' and (not target_households or not _approved_year(target) or households < MIN_PEER_HOUSEHOLDS):
        return False
    if "householdGap" in tier and abs(households - target_households) > target_households * tier["householdGap"]:
        return False
    if households < target_households * tier.get("householdFloor", 0):
        return False
    target_year, year = _approved_year(target), _approved_year(entity)
    return "yearGap" not in tier or bool(year and abs(year - target_year) <= tier["yearGap"])


_GEOGRAPHY = None
_GEOGRAPHY_LOCK = threading.Lock()


def _nearby_pool(district, dong, coordinates, nearby):
    """Keep source order, then apply the original exact distance and tier checks."""
    global _GEOGRAPHY
    master = real_estate_search.APARTMENT_MASTER
    if len(master) < 200:
        return master
    revision = kakao_station_distances.cache_revision()
    with _GEOGRAPHY_LOCK:
        if _GEOGRAPHY is None or _GEOGRAPHY[0] is not master or _GEOGRAPHY[1] != revision:
            districts, cells, missing = {}, {}, {}
            snapshot = kakao_station_distances._load_cache()
            for i, entity in enumerate(master):
                if entity.get("aggregate") or entity.get("status"):
                    continue
                d = real_estate_search.compact(entity.get("district"))
                districts.setdefault(d, []).append(i)
                point = _entity_coordinates(entity, snapshot)
                if point:
                    cells.setdefault((int(point[0]*50), int(point[1]*50)), []).append(i)
                else:
                    missing.setdefault((d, real_estate_search.compact(entity.get("legalDong"))), []).append(i)
            _GEOGRAPHY = master, revision, districts, cells, missing
        _, _, districts, cells, missing = _GEOGRAPHY
    if not nearby or not coordinates:
        return (master[i] for i in districts.get(district, ()))
    # In Korea a 0.02 degree cell spans over 1 km on both axes. Include adjacent
    # cells across district borders plus same-dong records without coordinates.
    y, x = (int(value*50) for value in coordinates)
    indices = list(missing.get((district, dong), ()))
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            indices.extend(cells.get((y+dy, x+dx), ()))
    return (master[i] for i in sorted(indices))


def _candidates(target, tier):
    """가격은 보지 않고 위치·규모·연식으로 비교 후보를 고른다."""
    target_households = int(target.get("households") or 0)
    target_year = _approved_year(target)
    district = real_estate_search.compact(target.get("district"))
    dong = real_estate_search.compact(target.get("legalDong"))
    target_located = _entity_coordinates(target)
    own_key = _physical_key(target)
    seen, found = {own_key}, []
    for entity in _nearby_pool(district, dong, target_located, tier["key"] == "nearby"):
        key = _physical_key(entity)
        if key in seen or entity.get("aggregate") or entity.get("status") or not _matches_tier(target, entity, tier):
            continue
        same_district = real_estate_search.compact(entity.get("district")) == district
        same_dong = bool(dong) and same_district and real_estate_search.compact(entity.get("legalDong")) == dong
        if tier["key"] != "nearby" and not same_district:
            continue
        distance = _peer_distance_meters(target, entity) if target_located else None
        if tier["key"] == "nearby":
            # 좌표가 없는 단지가 많아, 거리를 모르면 같은 법정동을 가까운 단지로 본다.
            if not (distance <= MAX_DISTANCE_METERS if distance is not None else same_dong):
                continue
        seen.add(key)
        year = _approved_year(entity)
        fit = (abs(int(entity.get("households") or 0) / target_households - 1) * .6 if target_households else .6) \
              + (abs(year - target_year) / 20 * .4 if year and target_year else .4)
        found.append((0 if same_dong else 1, fit, entity.get("name") or "", entity, distance))
    found.sort(key=lambda entry: entry[:3])
    return [(entity, distance) for _dong, _fit, _name, entity, distance in found]


def _peer_priced(entity, area_label, today, target_area):
    if not target_area:
        return _priced(_transactions(entity, area_label), today)
    range_label = f"{target_area * (1 - AREA_ADJUST_RATIO):.1f}~{target_area * (1 + AREA_ADJUST_RATIO):.1f}"
    return _priced(_transactions(entity, range_label), today, target_area)


def _select_peers(target, own, area_label, months, today, target_area=None, *, candidate_cache=None, priced_cache=None):
    """평소 차이를 계산할 수 있는 단지와 지금 가격만 있는 단지를 나눠 모은다."""
    gap_rows, plain_rows, excluded = [], [], []
    candidate_cache = {} if candidate_cache is None else candidate_cache
    priced_cache = {} if priced_cache is None else priced_cache
    taken = {_physical_key(target)}
    own_price = _recent(own, today, months)[0]
    for tier_index, tier in enumerate(PEER_TIERS):
        if tier_index not in candidate_cache:
            candidate_cache[tier_index] = _candidates(target, tier)
        for entity, distance in candidate_cache[tier_index]:
            key = _physical_key(entity)
            if key in taken or len(gap_rows) >= MAX_PEERS:
                continue
            taken.add(key)
            try:
                cache_key = (key, target_area)
                if cache_key not in priced_cache:
                    priced_cache[cache_key] = _peer_priced(entity, area_label, today, target_area)
                priced = priced_cache[cache_key]
            except Exception:
                continue
            gap, reason = _peer_gap(own, priced, today, months)
            if not gap and reason == "recent" and not _recent(priced, today, months)[1]:
                # 평소 비율은 있는데 최근 거래만 부족한 단지는 뺐다고 알려 준다.
                if priced:
                    excluded.append(entity.get("name") or "")
                continue
            price, count = _recent(priced, today, months)
            row = {
                **(gap or {}),
                "_entity": entity,
                "name": entity.get("name") or "",
                "apartmentId": entity.get("apartmentId") or "",
                "kaptCode": entity.get("kaptCode") or "",
                "complexNo": entity.get("complexNo") or "",
                "region": entity.get("district") or "",
                "jibun": entity.get("jibun") or "",
                "latestDealDate": max(date.isoformat() for date, _price in priced if _months_back(date, today) < months),
                "legalDong": entity.get("legalDong") or "",
                "households": int(entity.get("households") or 0) or None,
                "approvalYear": _approved_year(entity),
                "distanceMeters": round(distance) if distance is not None else None,
                "areaLabel": area_label,
                "averagePriceEok": round(price, 4),
                "transactionCount": count,
                "diffPct": round((price / own_price - 1) * 100, 1),
                "lowData": count < LOW_DATA_TRADES,
                "tier": tier_index,
            }
            (gap_rows if gap else plain_rows).append(row)
        if len(gap_rows) >= MIN_PEERS:
            break
    return gap_rows, plain_rows, excluded


def _select_window(entity, own, own_trades, area_label, months, today, candidate_cache, priced_cache):
    """Reuse official trades across window attempts, keeping exact-area evidence."""
    gap_rows, plain_rows, excluded = _select_peers(
        entity, own, area_label, months, today, candidate_cache=candidate_cache, priced_cache=priced_cache)
    if len(gap_rows) < MIN_PEERS:
        adjusted_gaps, adjusted_plain, more = _select_peers(
            entity, own, area_label, months, today, target_area=_target_area(own_trades, area_label),
            candidate_cache=candidate_cache, priced_cache=priced_cache)
        excluded += more
        # Keep exact-area evidence when available. A converted-area history can
        # replace a simple-only match, but never add the same complex twice.
        gap_keys = {_physical_key(peer['_entity']) for peer in gap_rows}
        for peer in adjusted_gaps:
            key = _physical_key(peer['_entity'])
            if key not in gap_keys:
                peer['_areaAdjusted'] = True
                gap_rows.append(peer)
                gap_keys.add(key)
        plain_rows = [peer for peer in plain_rows if _physical_key(peer['_entity']) not in gap_keys]
        known = gap_keys | {_physical_key(peer['_entity']) for peer in plain_rows}
        for peer in adjusted_plain:
            key = _physical_key(peer['_entity'])
            if key not in known:
                peer['_areaAdjusted'] = True
                plain_rows.append(peer)
                known.add(key)
    return gap_rows, plain_rows, excluded


def _target_area(trades, area_label):
    areas = [float(trade.get("exclusiveArea") or 0) for trade in trades]
    areas = [area for area in areas if area > 0]
    if areas:
        return statistics.median(areas)
    low, high = molit_transactions._area_target(area_label)
    return (low + high) / 2


def _reference_comparison(entity, area_label, today, reason, criteria):
    """Show verified peer trades even when no own-price verdict is possible.

    Different-size references keep their ORIGINAL areas/prices. They never
    enter the surrounding-market average, ratios, stars or total score.
    """
    low, high = molit_transactions._area_target(area_label)
    target_area = (low + high) / 2
    area_reference = reason == "insufficient_peers"
    range_label = f"{target_area * .75:.3f}~{target_area * 1.25:.3f}" if area_reference else area_label
    records, seen = [], {_physical_key(entity)}
    for tier_index, tier in enumerate(PEER_TIERS):
        for peer, distance in _candidates(entity, tier):
            key = _physical_key(peer)
            if key in seen:
                continue
            seen.add(key)
            # Use the same official identity and canceled/direct-deal filters.
            trades = _transactions(peer, range_label)
            groups = collections.defaultdict(list)
            for trade in trades:
                priced = _priced([trade], today)
                area = float(trade.get("exclusiveArea") or 0)
                if not priced or _months_back(priced[0][0], today) >= CURRENT_MONTHS[-1] or area <= 0:
                    continue
                if area_reference and abs(area / target_area - 1) > .25:
                    continue
                groups[round(area, 2)].append(trade)
            if not groups:
                continue
            # Compare one real area type per complex; never blend its sizes.
            chosen_area = min(groups, key=lambda area: abs(area - target_area))
            selected = groups[chosen_area]
            priced = _priced(selected, today)
            records.append({
                "name": peer.get("name") or "",
                "apartmentId": peer.get("apartmentId") or "",
                "kaptCode": peer.get("kaptCode") or "",
                "complexNo": peer.get("complexNo") or "",
                "region": peer.get("district") or "",
                "legalDong": peer.get("legalDong") or "",
                "jibun": peer.get("jibun") or "",
                "households": int(peer.get("households") or 0) or None,
                "approvalYear": _approved_year(peer),
                "distanceMeters": round(distance) if distance is not None else None,
                "exclusiveArea": chosen_area,
                "averagePriceEok": round(statistics.median(price for _date, price in priced), 4),
                "transactionCount": len(priced),
                "latestDealDate": max(date.isoformat() for date, _price in priced),
                "tier": tier_index,
                "lowData": True,
            })
            if len(records) >= MAX_PEERS:
                break
        if len(records) >= MIN_PEERS:
            break
    if not records:
        return None
    return {
        "status": "reference_only", "method": "peer_reference", "referenceOnly": True,
        "referenceReason": "different_area" if area_reference else "missing_target_trades",
        "reasonCode": reason, "region": entity.get("district") or "", "areaLabel": area_label,
        "periodMonths": CURRENT_MONTHS[-1], "source": "국토교통부 실거래가",
        "lowData": True, "peers": records, "selectionCriteria": {
            **criteria, "referenceAreaRatio": .25 if area_reference else None,
            "includedInScore": False, "areaConverted": False,
        },
    }


def compare(row, entity, peers, area_label, today=None, *, cached_only=False):
    """Read each district-month once, scoped to one comparison and its fallback tiers."""
    token = _COMPARISON_MONTHS.set({})
    try:
        return _compare(row, entity, peers, area_label, today, cached_only)
    finally:
        _COMPARISON_MONTHS.reset(token)


def _compare(row, entity, peers, area_label, today=None, cached_only=False):
    """비교 단지와의 가격 차이가 평소보다 벌어졌는지 좁혀졌는지로 판정한다.

    평소 차이를 계산할 단지가 부족하면 지금 가격만 비교하고 method를 simple로 표시한다.
    ``peers``는 예전 호출 형태를 위해 받기만 한다. 비교 단지는 가격과 무관하게 새로 고른다.
    """
    today = today or datetime.date.today()
    entity = entity or {}
    area_label = str(area_label or "").strip()
    year, households = _approved_year(entity), int(entity.get("households") or 0)
    criteria = {
        "region": entity.get("district") or "",
        "maxDistanceMeters": MAX_DISTANCE_METERS,
        "priceIndependent": True,
        "windowMonths": WINDOW_MONTHS,
        "historyYears": HISTORY_YEARS,
        "thresholdPp": SHIFT_THRESHOLD_PP,
    }
    if not molit_transactions._area_target(area_label):
        return {"status": "unavailable", "reasonCode": "missing_area",
                "reason": "전용면적을 확인하지 못했어요.", "selectionCriteria": criteria}
    try:
        own_trades = _transactions(entity, area_label) or []
    except Exception:
        own_trades = []
    own = _priced(own_trades, today)
    recent_price, recent_count = _recent(own, today, WINDOW_MONTHS)
    months = WINDOW_MONTHS if recent_count >= MIN_WINDOW_TRADES else next(
        (value for value in CURRENT_MONTHS[1:] if _recent(own, today, value)[1] >= MIN_WIDER_WINDOW_TRADES),
        CURRENT_MONTHS[-1],
    )
    current_evidence = {"recentTransactionCount": recent_count}
    if _recent(own, today, months)[1] < 1:
        reference = _reference_comparison(entity, area_label, today, "insufficient_recent_trades", criteria)
        if reference:
            return {**reference, **current_evidence}
        return {**current_evidence, "status": "unavailable", "reasonCode": "insufficient_recent_trades",
                "reason": "이 단지의 최근 2년 거래가 적어 다른 단지와 비교하기 어려워요.", "selectionCriteria": criteria}

    candidate_cache, priced_cache = {}, {}
    if recent_count == 1:
        _, plain_recent, _ = _select_peers(entity, own, area_label, WINDOW_MONTHS, today,
                                           candidate_cache=candidate_cache, priced_cache=priced_cache)
        verified = [peer for peer in plain_recent if peer["transactionCount"] >= MIN_WINDOW_TRADES][:MAX_PEERS]
        if verified:
            peer_average = statistics.mean(peer["averagePriceEok"] for peer in verified)
            current_evidence["recentSingleComparison"] = {
                "dealDate": max(date.isoformat() for date, _ in own),
                "priceEok": round(recent_price, 4),
                "differencePct": round((recent_price / peer_average - 1) * 100, 1),
                "peers": [{key: peer[key] for key in ("name", "tier", "transactionCount", "averagePriceEok")}
                          for peer in verified],
            }
    initial_months = months
    gap_rows, plain_rows, excluded = _select_window(
        entity, own, own_trades, area_label, months, today, candidate_cache, priced_cache)
    # The target can trade often while its peers trade rarely. Search a common
    # 12/24-month window for BOTH sides before concluding evidence is missing.
    # Keep a shorter successful comparison; never mix each complex's own window.
    quality = lambda gaps, plain: (min(len(gaps), MIN_PEERS), min(len(gaps) + len(plain), MIN_PEERS))
    for wider_months in CURRENT_MONTHS:
        if len(gap_rows) >= MIN_PEERS:
            break
        if wider_months <= initial_months:
            continue
        wider_gaps, wider_plain, wider_excluded = _select_window(
            entity, own, own_trades, area_label, wider_months, today, candidate_cache, priced_cache)
        if quality(wider_gaps, wider_plain) > quality(gap_rows, plain_rows):
            months, gap_rows, plain_rows, excluded = wider_months, wider_gaps, wider_plain, wider_excluded
    if not gap_rows and not plain_rows:
        reference = _reference_comparison(entity, area_label, today, "insufficient_peers", criteria)
        if reference:
            return {**reference, **current_evidence}
        return {**current_evidence, "status": "unavailable", "reasonCode": "insufficient_peers",
                "reason": "같은 구에 최근 거래가 있는 비교 단지를 찾지 못했어요.", "selectionCriteria": criteria}

    simple = bool(plain_rows) and len(gap_rows) < MIN_PEERS
    peer_rows = (sorted([*gap_rows, *plain_rows], key=lambda peer: peer["tier"]) if simple else gap_rows)[:MAX_PEERS]
    area_adjusted = any(peer.get('_areaAdjusted') for peer in peer_rows)
    own_price, own_count = _recent(own, today, months)
    usual_reference = None
    if simple and own_count == 1:
        # 한 건도 같은 단지들의 이전 가격 차이와 비교할 수 있다. 과거 각 해의
        # 최소 거래 건수와 비교 연도 수는 일반 분석과 같은 기준을 적용한다.
        reference_gaps = []
        exact_area = _target_area(own_trades, area_label) if area_adjusted else None
        for peer in peer_rows:
            cache_area = exact_area if peer.get('_areaAdjusted') else None
            priced = priced_cache.get((_physical_key(peer["_entity"]), cache_area), ())
            gap, _ = _peer_gap(own, priced, today, months, min_current_own_trades=1)
            if gap:
                reference_gaps.append(gap)
        if len(reference_gaps) >= min(MIN_PEERS, len(peer_rows)):
            _, usual, current, delta = _gap_summary(own, reference_gaps, today, months)
            usual_reference = {"usualGapPct": usual, "currentGapPct": current, "shiftPp": delta,
                               "peerCount": len(reference_gaps)}
    # Background work must neither geocode externally nor cache incomplete distances.
    if cached_only and any(peer["distanceMeters"] is None for peer in peer_rows):
        return {"status": "deferred", "reasonCode": "coordinates_required"}
    own_coordinates = None if cached_only else _resolve_report_coordinates(entity)
    for peer in peer_rows:
        peer_entity = peer.pop("_entity")
        peer.pop('_areaAdjusted', None)
        if peer["distanceMeters"] is None and own_coordinates:
            peer_coordinates = _resolve_report_coordinates(peer_entity)
            if peer_coordinates:
                peer["distanceMeters"] = round(kakao_station_distances._distance_meters(
                    *own_coordinates, *peer_coordinates))
    tier = max(peer["tier"] for peer in peer_rows)
    peer_average = statistics.mean(peer["averagePriceEok"] for peer in peer_rows)
    difference = (own_price / peer_average - 1) * 100
    yearly_gaps = []
    if simple:
        shift = usual_gap = current_gap = None
        position = "low" if difference <= -SIMPLE_THRESHOLD_PCT else "high" if difference >= SIMPLE_THRESHOLD_PCT else "similar"
    else:
        # 단지마다 같은 비중으로 평소와 비교 기간의 차이를 구한다.
        yearly_gaps, usual_gap, current_gap, shift = _gap_summary(own, peer_rows, today, months)
        position = "low" if shift < -SHIFT_THRESHOLD_PP else "high" if shift > SHIFT_THRESHOLD_PP else "similar"
    scope = "nearby" if tier == 0 else "district"
    conditions_relaxed = tier >= 2
    latest_month = max(date.isoformat()[:7] for date, _ in own)
    return {
        **current_evidence,
        "status": "ready",
        "method": "simple" if simple else "usual_gap",
        **({"usualGapReference": usual_reference} if usual_reference else {}),
        "region": entity.get("district") or row.get("region") or "",
        "areaLabel": area_label,
        "periodMonths": months,
        "periodWidened": months > WINDOW_MONTHS,
        "periodWidenedReason": "peer_evidence" if months > initial_months else "target_trades" if months > WINDOW_MONTHS else "",
        "source": "국토교통부 실거래가",
        "periodStart": f"{(today.year * 12 + today.month - months) // 12:04d}-{(today.year * 12 + today.month - months) % 12 + 1:02d}-01",
        "periodEnd": today.isoformat(),
        "yearlyGaps": yearly_gaps,
        "throughMonth": latest_month,
        "averagePriceEok": round(own_price, 4),
        "transactionCount": own_count,
        "peerAveragePriceEok": round(peer_average, 4),
        "differencePct": round(difference, 1),
        "usualGapPct": usual_gap,
        "currentGapPct": current_gap,
        "shiftPp": shift,
        "position": position,
        "lowData": (simple or area_adjusted or tier > 0 or len(peer_rows) < MIN_PEERS or months > WINDOW_MONTHS
                    or own_count < LOW_DATA_TRADES or any(peer["lowData"] for peer in peer_rows)),
        "scope": scope,
        "selectionMethod": scope,
        "conditionsRelaxed": conditions_relaxed,
        "areaAdjusted": area_adjusted,
        "peers": peer_rows,
        "excludedPeers": [name for name in dict.fromkeys(excluded) if name][:3],
        "selectionCriteria": criteria,
    }
