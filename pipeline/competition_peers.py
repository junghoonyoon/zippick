"""Read-only selected-area activity from the same MOLIT records as search."""
from collections import defaultdict
import datetime
import functools
import hashlib
import heapq
import json
import logging
import math
import statistics
import threading

import apartment_identity
import config
import kakao_station_distances
import molit_transactions as molit
import persistent_json_store
import real_estate_search
import regional_price_index
import shared_data

_locks = defaultdict(threading.Lock)


def _build(province, periods):
    station = kakao_station_distances.cached_station_lookup()
    districts = defaultdict(list)
    for entity in real_estate_search.APARTMENT_MASTER:
        if (entity.get("province") == province and entity.get("apartmentId")
                and entity.get("households") and entity.get("approvedAt")
                and not entity.get("aggregate") and entity.get("status") not in ("분양권", "입주예정")):
            districts[entity["district"]].append(entity)
    pool = []
    for district, entities in districts.items():
        cache = {}
        for entity in entities:
            approved = entity["approvedAt"]
            if not station(entity) or approved[:7].replace("-", "") > periods[0]:
                continue
            name = apartment_identity.lookup_name(entity) or entity["name"]
            trades = molit.transactions_for_apartment_cached(
                name, district, lookback_months=36, entity=entity, monthly_cache=cache)
            if not trades:
                continue
            sources = molit.source_rows_for_entity(entity, district)
            codes = {c for src in sources for c in molit.related_lawd_codes(molit._row_lawd_cd(src))}
            if not codes or any(cache.get((molit.TRANSACTION_KIND_APARTMENT, c, ym, False)) is None
                                for c in codes for ym in periods):
                continue
            for opt in molit.area_options_from_transactions(trades):
                area = opt["value"]
                scope = molit.area_scope(area)
                selected = [t for t in trades if scope["minSqm"] <= t["exclusiveArea"] <= scope["maxSqm"]]
                last = max(selected, key=lambda t: t["dealDate"])
                if last["dealDate"] < approved or last.get("transactionKind") == molit.TRANSACTION_KIND_PRESALE:
                    continue
                months = {t["dealDate"][:7].replace("-", "") for t in selected}
                pool.append((entity["apartmentId"], int(entity["households"]), float(area),
                             len(months.intersection(periods))))
    return pool


def _scale(size):
    return math.log(min(2000, max(20, size)))


@functools.lru_cache(maxsize=6)
def _index(province, revision, periods):
    token = hashlib.sha256(repr(("station", province, revision, periods, molit.catalogue_revision())).encode()).hexdigest()
    path = config.CACHE_DIR / ("competition-peers-v5-" + province + ".json")
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    if stored.get("version") == token:
        pool = stored["rows"]
    else:
        pool = _build(province, periods)
        if shared_data.market_revision() != revision:
            raise RuntimeError("거래 원본 변경 중")
        if revision and pool:
            persistent_json_store.write_json_atomically(path, {"version": token, "rows": pool}, indent=None)
    return [(key, _scale(size), math.log(area), n) for key, size, area, n in pool]


def warm():
    for province in ("서울특별시", "경기도", "인천광역시"):
        try:
            index(province)
        except Exception:
            logging.exception("비교 단지 거래 자료 준비 실패 %s", province)


def index(province):
    periods = tuple(reversed(molit._deal_months(25)[1:]))
    revision = shared_data.market_revision()
    with _locks[province]:
        return _index(province, revision, periods)


def peers(pool, key, size, area):
    h, a = _scale(size), math.log(area)
    candidates = heapq.nsmallest(400, (
        (abs(x-h) + 3*abs(y-a), i, other, count) for i, (other, x, y, count) in enumerate(pool)
        if other != key))
    samples = {}
    for _, i, other, count in candidates:
        _, x, y, _ = pool[i]
        if abs(x-h) <= math.log(2)+1e-9 and abs(y-a) <= math.log(1.25)+1e-9:
            samples.setdefault(other, count)
            if len(samples) == 100:
                break
    return len(samples), statistics.median(samples.values()) if len(samples) >= 20 else None


def weak_months(entity, periods):
    region = f"{entity['province']} {entity['district']}"
    series = regional_price_index.series_for_region(region) or {}
    monthly = {day[:7].replace("-", ""): value for day, value in sorted(series.get("points", []))}
    window = list(reversed(molit._deal_months(28)[1:]))
    if periods != window[3:] or not all(monthly.get(k) for k in window):
        return None
    return sorted(range(24), key=lambda i: monthly[periods[i]] / monthly[window[i]])[:6]
