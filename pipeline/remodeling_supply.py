"""Published project counts for the same physical complex and project scope."""

from functools import lru_cache
import json
from pathlib import Path
import re
from statistics import median
from urllib.parse import unquote, urlsplit

import apartment_identity

DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "remodeling_supply.json"
MINIMUM_PEERS = 3
SIZE_MARGIN = 0.30
SIMILAR_RATE_PP = 0.5
SALE_PUBLISHERS = {
    "www.poscoenc.com",
    "m.hec.co.kr",
    "xn--ok1btg31l29f3zeimw42h.kr",  # 분당센트로 입주자모집공고
    "xn--ok1btg31o2se37ef3iiybo89b.kr",  # 분당티에르원 입주자모집공고
}
PUBLIC_PLAN_DOCUMENTS = {
    ("www.poscoenc.com", "/ko/newsroom/times.aspx", "s=70"),  # 한솔마을 6단지
    ("www.ssyenc.com", "/upload/brochure/48b9b6084bb64e30b21ed7a6fafa87db.pdf", ""),  # 철산한신
    ("files-scs.pstatic.net", "/2024/09/11/bgMt0iEw0U/산본신도시 정비기본계획 요약보고서.pdf", ""),
}


def revision():
    try:
        metadata = DATA_PATH.stat()
        return metadata.st_mtime_ns, metadata.st_size
    except FileNotFoundError:
        return None


def name_key(value):
    name = re.sub(r"[^\w]", "", apartment_identity.text(value)).casefold()
    return re.sub(r"(아파트|공동주택)$", "", name)


def _official(url, *, sale=False):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = parsed.hostname or ""
    if host.endswith(".go.kr"):
        return True
    if sale:
        return host in SALE_PUBLISHERS
    return (host, unquote(parsed.path), parsed.query) in PUBLIC_PLAN_DOCUMENTS


def _parcel(row):
    return (row.get("province"), row.get("district"), row.get("legalDong"), apartment_identity.entity_parcel(row))


@lru_cache(maxsize=2)
def _load(token):
    if token is None:
        return (), {}
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    if data.get("version") != "remodeling-supply-v1":
        return (), {}
    rows, index = [], {}
    for row in data["projects"]:
        parcel = _parcel(row)
        before, after = row["existingHouseholds"], row["plannedHouseholds"]
        if not all(parcel) or type(before) is not int or type(after) is not int or not 0 < before <= after:
            continue
        if not _official(row["sourceUrl"]):
            continue
        rows.append(row)
        index.setdefault(parcel, []).append(row)
    return tuple(rows), index


def _rate(row):
    return 100 * (row["plannedHouseholds"] - row["existingHouseholds"]) / row["existingHouseholds"]


def _comparison(row, rows):
    def same_size(peer):
        return abs(peer["existingHouseholds"] / row["existingHouseholds"] - 1) <= SIZE_MARGIN

    peers = [peer for peer in rows if peer is not row and peer["province"] == row["province"]
             and bool(peer.get("historical")) == bool(row.get("historical")) and same_size(peer)]
    local = [peer for peer in peers if peer["district"] == row["district"]]
    if len(local) >= MINIMUM_PEERS:
        peers, region = local, row["district"].split()[-1]
    elif len(peers) >= MINIMUM_PEERS:
        region = row["province"]
    else:
        return None
    midpoint = median(map(_rate, peers))
    difference = _rate(row) - midpoint
    return {
        "region": region,
        "count": len(peers),
        "sizeMarginPercent": round(100 * SIZE_MARGIN),
        "medianGrowthPercent": round(midpoint, 1),
        "direction": "similar" if abs(difference) < SIMILAR_RATE_PP else "higher" if difference > 0 else "lower",
        "peers": [
            {"name": peer["name"], "existingHouseholds": peer["existingHouseholds"],
             "growthPercent": round(_rate(peer), 1), "sourceUrl": peer["sourceUrl"]}
            for peer in sorted(peers, key=lambda peer: (abs(peer["existingHouseholds"] - row["existingHouseholds"]), peer["name"]))
        ],
    }


@lru_cache(maxsize=2)
def _reported_plans(token):
    if not token:
        return ()
    return json.loads(DATA_PATH.read_text(encoding="utf-8")).get("reportedPlans", ())


def sale_estimate(added):
    rows, _ = _load(revision())
    shares = []
    for row in rows:
        sale = row.get("generalSale") or {}
        growth = row["plannedHouseholds"] - row["existingHouseholds"]
        if (not row.get("historical") and growth > 0 and _official(sale.get("sourceUrl", ""), sale=True)
                and type(sale.get("households")) is int and 0 <= sale["households"] <= growth):
            shares.append(sale["households"] / growth)
    if len(shares) >= MINIMUM_PEERS:
        return {"households": round(added * median(shares)), "peerCount": len(shares),
                "sharePercent": round(median(shares) * 100, 1)}


def reference_plan(entity):
    """A supply scenario from published projects of similar size."""
    existing = entity.get("households")
    if type(existing) is not int or existing <= 0 or entity.get("aggregate") or entity.get("sectionIdentity"):
        return None
    for row in _reported_plans(revision()):
        if (row["apartmentId"] == entity.get("apartmentId") and _parcel(row) == _parcel(entity)
                and name_key(row["name"]) == name_key(entity.get("name")) and existing == row["existingHouseholds"]):
            return {**row, "reported": True, "addedHouseholds": row["plannedHouseholds"] - existing,
                    "generalSale": {"households": row["generalSaleHouseholds"]}}
    rows, _ = _load(revision())
    peers = [row for row in rows if not row.get("historical") and row["province"] == entity.get("province")
             and abs(row["existingHouseholds"] / existing - 1) <= SIZE_MARGIN]
    region = entity.get("province")
    metro = {"서울특별시", "경기도", "인천광역시"}
    if len(peers) < MINIMUM_PEERS and region in metro:
        region = "수도권"
        peers = [row for row in rows if not row.get("historical") and row["province"] in metro
                 and abs(row["existingHouseholds"] / existing - 1) <= SIZE_MARGIN]
    includes_historical = False
    if len(peers) < MINIMUM_PEERS and region == "수도권":
        peers = [row for row in rows if row["province"] in metro
                 and abs(row["existingHouseholds"] / existing - 1) <= SIZE_MARGIN]
        includes_historical = any(row.get("historical") for row in peers)
    if len(peers) < MINIMUM_PEERS:
        return None
    rate = median(map(_rate, peers))
    added = round(existing * rate / 100)
    return {"existingHouseholds": existing, "plannedHouseholds": existing + added, "addedHouseholds": added,
            "growthPercent": round(rate, 1), "peerCount": len(peers), "peerRegion": region, "includesHistorical": includes_historical,
            "generalSaleEstimate": sale_estimate(added)}


def review(entity):
    if entity.get("sectionIdentity"):
        return None
    rows, index = _load(revision())
    candidates = index.get(_parcel(entity), ())
    aliases = entity.get("aliases")
    names = {name_key(name) for name in [entity.get("name"), *(aliases if isinstance(aliases, list) else [])]}
    names.discard("")
    apartment_id = str(entity.get("apartmentId") or "")
    matches = []
    for row in candidates:
        members = row.get("memberApartmentIds")
        if members:
            if apartment_id in members:
                matches.append(row)
            continue
        if entity.get("aggregate") or apartment_id != row.get("apartmentId"):
            continue
        if names.intersection(name_key(name) for name in [row["name"], *row.get("aliases", [])]):
            matches.append(row)
    if len(matches) != 1:
        return None
    row = matches[0]
    result = {key: row[key] for key in ("existingHouseholds", "plannedHouseholds", "sourceUrl", "sourceLabel")}
    result.update(
        addedHouseholds=row["plannedHouseholds"] - row["existingHouseholds"],
        growthPercent=round(_rate(row), 1),
        comparison=_comparison(row, rows),
    )
    if row.get("referenceFloor"):
        result["referenceFloor"] = row["referenceFloor"]
    if row.get("historical"):
        result["historical"] = True
    if row.get("memberApartmentIds"):
        result["projectScope"] = row["name"]
    public = row.get("generalSale")
    if public and type(public["households"]) is int and 0 <= public["households"] <= row["plannedHouseholds"] and _official(public["sourceUrl"], sale=True):
        result["generalSale"] = public
    else:
        result["generalSaleEstimate"] = sale_estimate(result["addedHouseholds"])
    return result
