"""Derive missing presale sites from validated shared months, never from a name alone."""
from collections import defaultdict
import hashlib
import logging
import datetime
import re
import threading

import apartment_identity as identity
import shared_data

_lock = threading.RLock()
_version = None
_months = {}
_indexes = None
_log = logging.getLogger(__name__)


def site_id(code, dong, lot, name):
    material = "|".join((code, dong, identity.parcel_key(lot), "".join(name.split()).casefold()))
    return f"zippick:presale:{code}:" + hashlib.sha256(material.encode()).hexdigest()[:24]


def _town(value):
    return re.sub(r"제?\d+동$", "동", value)


def _index(base, sales):
    regions = defaultdict(set)
    by_dong = defaultdict(set)
    lots = defaultdict(list)
    names = defaultdict(list)
    wildcard = defaultdict(set)
    for e in base:
        if e.get("aggregate") or not e.get("district") or not e.get("province"):
            continue
        district = e["district"]
        if e["province"] == "인천광역시" and district in ("인천동구", "인천서구", "인천중구"):
            district = district.removeprefix("인천")
        region = (e["province"], district)
        dong = e.get("legalDong") or ""
        for code in sales.related_lawd_codes(e.get("lawdCd")):
            if not identity.entity_parcel(e) and e.get("status") in sales.PRESALE_STATUSES:
                wildcard[code, dong].add(sales.compact(e["name"]))
            regions[code].add(region)
            by_dong[code, dong].add(region)
            lots[code, dong, identity.entity_parcel(e)].append(e)
            for value in (e["name"], *e.get("aliases", ())):
                names[code, sales.compact(value)].append(e)
    for entry in sales.apartment_transaction_addresses.entries():
        if entry.get("transactionKind") == "presale":
            lots[entry["lawdCd"], entry.get("transactionLegalDong") or entry["legalDong"],
                 identity.parcel_key(entry["transactionJibun"])].append(entry)
    return regions, by_dong, lots, names, wildcard


def _claims(rows, ym, sales):
    for row in rows:
        try:
            day = datetime.date.fromisoformat(str(row.get("dealDate")))
        except ValueError:
            continue
        if (row.get("transactionKind") != "presale" or not sales._is_market_transaction(row)
                or day.strftime("%Y%m") != ym
                or sales._float_value(row.get("exclusiveArea")) <= 0
                or sales._float_value(row.get("dealAmountManwon")) <= 0):
            continue
        dong, lot, name = (str(row.get(k) or "").strip() for k in ("legalDong", "jibun", "apartment"))
        if dong and lot and name:
            yield dong, identity.parcel_key(lot), name


def _read(months, codes, sales):
    """Reuse unchanged files across revisions. Never publish an incomplete read."""
    result = {}
    for code in sorted(codes):
        for ym in months:
            path = sales._cache_path(code, ym, "presale")
            try:
                info = path.stat()
            except FileNotFoundError:
                if (code, ym) in _months:
                    raise
                continue
            stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            prev = _months.get((code, ym))
            if prev and prev[0] == stamp:
                result[code, ym] = prev
                continue
            rows = sales._read_cached_month(code, ym, allow_stale=True, transaction_kind="presale")
            if rows is None:
                raise ValueError(f"Invalid presale month {code} {ym}")
            result[code, ym] = stamp, set(_claims(rows, ym, sales))
    return result


def _address_proves(e, dong, lot):
    """Bridge administrative spelling only with matching site evidence."""
    old = e.get("legalDong") or ""
    parcel = identity.entity_parcel(e)
    address = "".join((e.get("address") or "").split())
    written = re.search(re.escape(dong.split()[-1] + lot) + r"(?![0-9-])", address)
    # The application feed sometimes joins the legal dong and lot in the
    # written address but omits both structured fields. Require the exact site.
    if not old and not parcel:
        return bool(dong and written and re.search(r"(?:^|\s)" + re.escape(dong.split()[-1])
                    + r"\s*" + re.escape(lot) + r"(?![0-9-])", e.get("address") or ""))
    if old == dong and (not parcel or lot == "산" + parcel):
        return bool(written)
    if parcel != lot:
        return False
    if old.endswith(("읍", "면")) and dong.startswith(old + " "):
        return bool(written)
    return _town(old) == dong and old != dong and old.endswith("동")


def _derive(files, indexes, sales, search):
    regions, by_dong, lots, names, wildcard = indexes
    new, replacements, pending = {}, {}, set()
    claims = sorted({(code, dong, lot, name) for (code, _), (_, rows) in files.items()
                     for dong, lot, name in rows})
    for code, dong, lot, name in claims:
        key = sales.compact(name)
        matches = names.get((code, key), ())
        same_lot = lots.get((code, dong, lot))
        # The existing loader owns known lots, including completed buildings,
        # shared filings, name variants and reviewed historical addresses.
        if same_lot:
            continue
        if not re.fullmatch(r"산?[1-9]\d*(?:-\d+)?|bl-[a-z0-9]+(?:-[a-z0-9]+)*", lot):
            pending.add((code, dong, lot, name))
            continue
        if matches:
            candidates = {id(e): e for e in matches if e.get("status") in sales.PRESALE_STATUSES
                          and not e.get("apartmentId") and _address_proves(e, dong, lot)
                          and not identity.phase_conflicts(e["name"], name)}
            if len(candidates) != 1:
                pending.add((code, dong, lot, name))
                continue
            old = next(iter(candidates.values()))
            replacements.setdefault(id(old), []).append((old, code, dong, lot, name))
            continue
        # An older supplement can lack a lot. Do not publish a second owner
        # for a trade the existing matcher can already reach by that row.
        if any(v and (v in key or key in v) for town in ("", dong, dong.split()[-1])
               for v in wildcard.get((code, town), ())):
            continue
        options = by_dong.get((code, dong)) or regions[code]
        if len(options) != 1 or not search._is_usable_apartment_name(name) or search._is_rental_row({"대표단지명": name}):
            pending.add((code, dong, lot, name))
            continue
        province, district = next(iter(options))
        row = {"시도": province, "시군구": district}
        entity = dict(province=province, district=district, city=search._region_city(row),
                      name=name, category=district+" 아파트", aliases=[], households=0, approvedAt="",
                      plannedMoveInMonth="", status="분양권", address=" ".join((province, district, dong, lot)))
        uid = site_id(code, dong, lot, name)
        new.setdefault(uid, _entity(entity, code, dong, lot, name))
    fixed = {}
    for key, choices in replacements.items():
        if len(choices) == 1:
            fixed[key] = _entity(*choices[0])
        else:
            pending.update(row[1:] for row in choices)
    return list(new.values()), fixed, pending


def _entity(old, code, dong, lot, name):
    return dict(old, lawdCd=code, legalDong=dong, jibun=lot,
                apartmentId=site_id(code, dong, lot, name), presaleName=name)


def source_row(entity):
    """Only a published id can supply a synthetic row. Keep the strict trade name."""
    return {"단지고유번호": entity["apartmentId"], "법정동코드": entity["lawdCd"],
            "시도": entity["province"], "시군구": entity["district"],
            "법정동": entity["legalDong"], "지번": entity["jibun"],
            "대표단지명": entity["name"], "거래명": entity["presaleName"], "상태": entity["status"]}


def refresh():
    import molit_transactions as sales
    import real_estate_search as search
    global _version, _months, _indexes
    # Current month plus the twelve complete months used for default rankings.
    months = sales._deal_months(13)
    with _lock:
        version = shared_data.data_revision(), months[0]
        if version == _version or search.APARTMENT_MASTER is not search._published_master:
            return False
        base = search._registered_master
        if _indexes is None:
            _indexes = _index(base, sales)
        try:
            files = _read(months, _indexes[0], sales)
        except (OSError, ValueError):
            _log.exception("Presale catalogue refresh failed, retaining prior catalogue")
            return False
        if files == _months:
            _version = version
            return False
        extra, fixed, pending = _derive(files, _indexes, sales, search)
        # Keep the revision from before the scan. A concurrent write will
        # trigger another pass before this snapshot can populate any cache.
        master = [fixed.get(id(e), e) for e in base] + extra
        changed = master != search.APARTMENT_MASTER
        if changed:
            search.publish_presales(master)
        _version, _months = version, files
        if pending:
            _log.info("Presale catalogue deferred sites to existing matcher or review: %s", sorted(pending))
        return changed


def ready():
    """A partial or superseded scan must not create a persistent ranking."""
    return _version == (shared_data.data_revision(), datetime.date.today().strftime("%Y%m"))
