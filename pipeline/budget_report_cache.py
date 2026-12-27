"""Bounded precomputation of public apartment/area facts, never financing or user scores."""
import datetime
import json
import logging
import threading
import time
from collections import Counter, OrderedDict
from contextlib import contextmanager
from itertools import zip_longest

import apartment_identity
import apartment_reconstruction
import budget_candidates
import future_transformation
import molit_transactions
import price_data_collection
import shared_data

LOG = logging.getLogger(__name__)
LIMIT = 256
_LOCK = threading.Lock()
_REPORTS = OrderedDict()
_HINTS = OrderedDict()
_STATE = {"ready": 0, "warming": False}
_BUSY_UNTIL = 0.
_ACTIVE_SEARCHES = 0
_RECENT = OrderedDict()


def prefer_interactive(seconds=4):
    """Yield background work to an active page request."""
    global _BUSY_UNTIL
    with _LOCK:
        _BUSY_UNTIL = max(_BUSY_UNTIL, time.monotonic() + seconds)


@contextmanager
def interactive_search():
    """Keep warming paused throughout a search, including long scoring steps."""
    global _ACTIVE_SEARCHES
    with _LOCK:
        _ACTIVE_SEARCHES += 1
    try:
        yield
    finally:
        with _LOCK:
            _ACTIVE_SEARCHES -= 1


def _wait_for_idle():
    while _ACTIVE_SEARCHES or _BUSY_UNTIL > time.monotonic():
        time.sleep(.4)


def _trade_key(row):
    return tuple(str(row.get(field) or "") for field in (
        "apartmentId", "legalDong", "jibun", "latestDealDate", "latestDealExclusiveArea", "latestDealPriceEok"))


def remember_building(report, source, model):
    key = _trade_key(report)
    if not all(key) or not report.get("priceIdentityVerified") or not report.get("reconstructionConditions"):
        return
    facts = {k: report.get(k) for k in ("reconstructionConditions", "futureTransformation", "plannedRail", "lifestyleChange")}
    if (facts["futureTransformation"] or {}).get("status") == "error":
        return
    with _LOCK:
        _RECENT[key] = time.monotonic(), source, model, facts
        _RECENT.move_to_end(key)
        while len(_RECENT) > 64:
            _RECENT.popitem(last=False)


def recent_building(row):
    with _LOCK:
        entry = _RECENT.get(_trade_key(row))
    if entry and time.monotonic() - entry[0] < 30 and entry[1] == shared_data.data_revision() and entry[2] == apartment_reconstruction.revision():
        return entry[3]
    return None

_FIELDS = ("name", "region", "apartmentId", "kaptCode", "complexNo", "legalDong", "jibun",
           "households", "latestDealPriceEok", "areaLabel")


def key_for(row):
    area = (row.get("tradeAreaScope") or {}).get("label") or row.get("areaLabel")
    return tuple(str(row.get(k) or "") for k in _FIELDS[:-3]) + (
        int(row.get("households") or 0), float(row.get("latestDealPriceEok") or 0), str(area or ""))


def remember(rows):
    with _LOCK:
        for row in rows:
            key = key_for(row)
            if key[2] and key[-1] and key[-2] > 0:
                _HINTS[key] = None
                _HINTS.move_to_end(key)
        while len(_HINTS) > LIMIT:
            _HINTS.popitem(last=False)


def revision():
    return (datetime.date.today(), shared_data.market_revision(), future_transformation.data_revision(),
            molit_transactions.catalogue_revision())


def state():
    stats = budget_candidates.comparison_stats()
    with _LOCK:
        return {**_STATE, "total": len(_HINTS), **stats}


def _warm(key, version, build, leader, extras):
    with _LOCK:
        cached = _REPORTS.get(key)
    if cached and cached[0] == version:
        return
    row = dict(zip(_FIELDS, key))
    entity = budget_candidates._price_lookup_entity(row)
    if not entity or str(entity.get("apartmentId")) != key[2]:
        return
    # Do not initiate external collections just because a user searched in the past.
    pairs = price_data_collection.target(entity)
    if not pairs or price_data_collection.coverage(pairs)[1]:
        return
    name, region, _, _, _, dong, jibun, households, price, area = key
    before = shared_data.data_revision()
    model = apartment_reconstruction.revision(include_parcels=False)
    parcel = apartment_reconstruction.parcel_inputs(entity)
    report = build(name, region, households, price, area, dong, jibun, entity)["report"]
    context, status = leader(name, region, dong, jibun, identities=entity)
    if version != revision():
        return False  # Stop this batch if any calculation input changed.
    if (not report.get("tradeAreaScope")
            or (report.get("futureTransformation") or {}).get("status") == "error"
            or (report.get("reportTrend") or {}).get("status") == "error"
            or (report.get("signals") or {}).get("status") == "error"):
        return
    try:
        extra = extras(report)
    except (OSError, ValueError, KeyError, TypeError):
        LOG.warning("Cannot prepare zone data for %s", key[2])
        extra = {}
    with _LOCK:
        _REPORTS[key] = (version, before, model, report, context if status == 200 else None, parcel, pairs, extra)
        _REPORTS.move_to_end(key)
        while len(_REPORTS) > LIMIT:
            _REPORTS.popitem(last=False)


def _recent_areas(directory):
    # Interleave searches, so one large city cannot delay every other district.
    recent = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    groups = []
    for path in recent[:24]:
        try:
            stat = path.stat()
            if time.time() - stat.st_mtime > 86400 * 2:
                break
            if stat.st_size > 16_000_000:
                continue
            payload = json.loads(path.read_text(encoding="utf-8")).get("payload") or {}
            rows = payload.get("allCandidates") or (
                (payload.get("candidates") or []) + (payload.get("policyExcludedCandidates") or [])
            )
            group = [key_for(row) for row in rows[:LIMIT] if row.get("apartmentId")]
            if group and group not in groups:
                groups.append(group)
        except (OSError, ValueError, TypeError):
            LOG.warning("Skipping invalid catalog hints")
    return list(dict.fromkeys(key for batch in zip_longest(*groups) for key in batch if key))[:LIMIT]


def _active_areas(entries, limit):
    """Fill spare slots from current public sales, even on a new installation."""
    if limit <= 0:
        return []
    frequency = Counter()
    for _, code, trade in entries:
        area = int(budget_candidates._float_value(trade.get("exclusiveArea")) or 0)
        if area and trade.get("apartment") and trade.get("legalDong") and trade.get("jibun"):
            frequency[code, trade["apartment"], trade["legalDong"], trade["jibun"], area] += 1
    found = []
    for (code, name, dong, jibun, area), _ in frequency.most_common(limit * 4):
        _wait_for_idle()
        entities = [e for e in budget_candidates._find_entities(name, legal_dong=dong, jibun=jibun)
                    if e.get("apartmentId") and not e.get("aggregate") and
                    code in molit_transactions.related_lawd_codes(molit_transactions._row_lawd_cd(e))]
        if len(entities) != 1:
            continue
        entity = entities[0]
        label = f"전용 {area}㎡"
        official = apartment_identity.lookup_name(entity) or name
        band = molit_transactions.cached_price_band_for_apartment(
            official, region=entity.get("district"), area_label=label, entity=entity)
        if band and band.get("latestDealPriceEok"):
            found.append(key_for({**entity, "name": official, "region": entity.get("district"),
                                  "areaLabel": label, "latestDealPriceEok": band["latestDealPriceEok"]}))
        if len(found) == limit:
            break
    return found


def _warm_comparisons(keys):
    """Prepare exact public areas before the much more expensive full reports."""
    version = budget_candidates.comparison_revision()
    for key in keys:
        _wait_for_idle()
        if version != budget_candidates.comparison_revision():
            break
        try:
            row = dict(zip(_FIELDS, key))
            entity = budget_candidates._price_lookup_entity(row)
            if entity and str(entity.get("apartmentId")) == key[2]:
                budget_candidates.attach_price_comparison(row, entity, key[-1], prewarm=True)
        except Exception:
            LOG.exception("Cannot prepare comparison for %s", key[2])


def warm_loop(directory, build, leader, extras):
    # Recover only public catalog lookups. No previous budget response is served.
    try:
        remember(dict(zip(_FIELDS, key)) for key in reversed(_recent_areas(directory)))
    except OSError:
        LOG.warning("Recent catalog entries changed during startup")
    # Recent searches have exact decimal areas. Prioritize them over catalog guesses.
    with _LOCK:
        recent = list(reversed(_HINTS))
    try:
        _warm_comparisons(recent)
    except Exception:
        LOG.exception("Cannot prepare recent comparisons")
    # Build the shared geometry tree even if the first query interrupts prewarming.
    try:
        import living_area_metro
        living_area_metro.spatial_index()
    except Exception:
        LOG.exception("Cannot prepare spatial index")
    indexed = None
    while True:
        try:
            _wait_for_idle()
            version = revision()
            entries, _, _ = molit_transactions.sale_price_index()
            if indexed != version:
                try:
                    active = _active_areas(entries, LIMIT - len(_HINTS))
                except Exception:
                    LOG.exception("Cannot index active areas")
                    active = []
                with _LOCK:
                    for key in active:
                        if len(_HINTS) == LIMIT:
                            break
                        if key not in _HINTS:
                            _HINTS[key] = None
                            _HINTS.move_to_end(key, last=False)
                indexed = version
            with _LOCK:
                keys = list(reversed(_HINTS))
                _STATE.update(warming=True)
            started = time.monotonic()
            _warm_comparisons(keys)
            for key in keys:
                _wait_for_idle()
                if version[:2] != (datetime.date.today(), shared_data.market_revision()):
                    break
                try:
                    if _warm(key, version, build, leader, extras) is False:
                        break
                except Exception:
                    LOG.exception("Cannot prepare apartment %s", key[2])
                with _LOCK:
                    _STATE["ready"] = sum(v[0] == version for v in _REPORTS.values())
                    _STATE["seconds"] = round(time.monotonic() - started, 1)
        except Exception:
            LOG.exception("Cannot warm apartment reports")
        finally:
            with _LOCK:
                _STATE["warming"] = False
        time.sleep(15)


def lookup(row, version, source, model, refresh):
    key = key_for(row)
    with _LOCK:
        cached = _REPORTS.get(key)
    if not cached or cached[0] != version:
        return None
    _, previous, old_model, report, context, parcel, pairs, extra = cached
    entity = budget_candidates._price_lookup_entity(row)
    if not entity or str(entity.get("apartmentId")) != key[2]:
        return None
    collection = price_data_collection.request(entity, verified_pairs=pairs)
    if collection.get("status") != "ready" or collection.get("sourceRevision") != source:
        return None
    if previous != source or old_model != model or report.get("reconstructionConditions", {}).get("sourceVerification"):
        current = apartment_reconstruction.parcel_inputs(entity)
        report = dict(report)
        # Only reuse unchanged parcel facts. Short-lived primary confirmations
        # must be checked again even if the parcel itself did not change.
        if current != parcel or old_model != model or report.get("reconstructionConditions", {}).get("sourceVerification"):
            refresh(report, entity)
        else:
            report["reconstructionConditions"] = {**report["reconstructionConditions"],
                                                   "sourceRevision": apartment_reconstruction.revision()}
        if source != shared_data.data_revision():
            return None
        with _LOCK:
            if _REPORTS.get(key) is cached:
                _REPORTS[key] = (version, source, model, report, context, current, pairs, extra)
    return {"report": {**report, "priceDataCollection": collection}, "leaderContext": context, **extra}
