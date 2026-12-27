"""Compare verified current rules; do not invent permits, design or profit.

`preferredMethod` is a narrowly scoped investigation order. It is never an
approval probability, a structural conclusion, or a return-on-investment grade.
"""
import datetime as dt
from functools import lru_cache
from heapq import nsmallest
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median, quantiles
from urllib.parse import urlsplit, parse_qs

import catalogue_approvals
import remodeling_age
import parcel_zone_boundary
import renewal_ratio_supplement
import remodeling_assessment
import seoul_reconstruction_far
import renewal_zoning_policy

VERSION = "renewal-regulatory-v1"
DATA_PATH = Path(__file__).resolve().parents[1] / "data/renewal_applicable_criteria.json"
NOTICES_PATH = DATA_PATH.with_name("renewal_site_notices.json")
MIXED_ZONE_NOTICES_PATH = DATA_PATH.with_name("renewal_mixed_zone_notices.json")
PEERS_PATH = DATA_PATH.with_name("renewal_density_peers.json")
REMODELING_EVIDENCE_PATH = DATA_PATH.with_name("remodeling_site_evidence.json.gz")
VERTICAL_EXTENSION_RULE_URL = "https://www.law.go.kr/LSW/lsSideInfoP.do?docCls=jo&joBrNo=00&joNo=0013&lsiSeq=289499&urlMode=lsScJoRltInfoR"
REMODELING_FLOOR_SOURCES = {
    "https://www.data.go.kr/data/15106866/fileData.do": "한국부동산원 주거동 자료",
    "https://www.data.go.kr/data/15134735/openapi.do": "건축물대장 주거동 자료",
    "https://www.hub.go.kr/portal/opn/lps/idx-lgcpt-pvsn-srvc-list.do": "건축물대장 주거동 자료",
}
PARCEL_ZONING_PATH = DATA_PATH.with_name("representative_parcel_zoning.json.gz")
REGISTER_PARCEL_LINKS_PATH = DATA_PATH.with_name("renewal_verified_register_parcels.json")
RECONSTRUCTION_ZONE_LIMITS = {"제2종일반주거지역": 250, "제3종일반주거지역": 300}
COMMERCIAL_ZONES = {"중심상업지역", "일반상업지역", "근린상업지역", "유통상업지역"}
REGISTER_ARCHIVE_URL = "https://www.hub.go.kr/portal/opn/lps/idx-lgcpt-pvsn-srvc-list.do"
GENERAL_RESIDENTIAL_ZONES = frozenset(
    ("제1종일반주거지역", "제2종일반주거지역", "제3종일반주거지역")
)
PEER_MINIMUM = 12
PEER_YEAR_WINDOW = 5
RECONSTRUCTION_MIN_HEADROOM = 25
IDENTITY_KEYS = ("apartmentId", "province", "district", "legalDong", "jibun")
BAD = {"stale", "connection_error", "identity_unverified", "invalid_source", "access_denied", "license_unverified", "loading"}
RESOLVED = {"verified_title", "confirmed_registered_ratio", "verified_site_parcels"}
HOUSING = "https://www.law.go.kr/LSW/lsInfoP.do?ancYnChk=0&chrClsCd=010202&efYd=20260908&lsiSeq=289171&urlMode=lsInfoP"
SOURCES = [
    {"label": "주택법 제2조·제68조", "url": HOUSING},
    {"label": "도시정비법 시행령 제2조", "url": "https://law.go.kr/lsInfoP.do?ancYnChk=0&lsId=009521"},
    {"label": "국토계획법 시행령 제71조·별표4", "url": "https://law.go.kr/expcInfoP.do?expcSeq=341381"},
    {"label": "건축법 적용 완화", "url": "https://www.law.go.kr/법령/건축법/제5조"},
]
LIMITATION = "땅과 건물로 본 1차 평가예요. 실제 허용 면적은 단지별 계획과 설계에 따라 달라져요. 수익률과 분담금은 계산하지 않아요."
STATION_ACTIVATION_URL = "https://news.seoul.go.kr/citybuild/archives/521155"
STATION_LONGLEASE_URL = "https://news.seoul.go.kr/citybuild/archives/1673"
SEOUL_RENEWAL_URL = "https://news.seoul.go.kr/citybuild/archives/525547"
RECONSTRUCTION_RELIEF_URL = "https://www.law.go.kr/lsLinkCommonInfo.do?lsJoLnkSeq=1032029015"
ZONING_LIMIT_URL = "https://www.law.go.kr/lsLinkCommonInfo.do?chrClsCd=010202&lsJoLnkSeq=1033870573"
EXCLUSIVE_RESIDENTIAL_USE_URL = "https://www.law.go.kr/flDownload.do?bylClsCd=110201&flSeq=153497689&gubun="


def number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0 else None


def fresh(value, day, days=180):
    try:
        return 0 <= (day - dt.date.fromisoformat(str(value or "")[:10])).days <= days
    except ValueError:
        return False


def stamp(path):
    try:
        s = path.stat()
        return s.st_mtime_ns, s.st_size
    except OSError:
        return None


def revision():
    from reconstruction_gap_evidence import ZONING_PATH

    return (VERSION, stamp(Path(__file__)), stamp(DATA_PATH), stamp(ZONING_PATH), stamp(NOTICES_PATH), stamp(MIXED_ZONE_NOTICES_PATH), stamp(PEERS_PATH), stamp(PARCEL_ZONING_PATH), stamp(REGISTER_PARCEL_LINKS_PATH), stamp(REMODELING_EVIDENCE_PATH),
            catalogue_approvals.revision(), renewal_ratio_supplement.revision(), seoul_reconstruction_far.revision(), parcel_zone_boundary.revision())


@lru_cache(maxsize=3)
def _read(path, token):
    if token is None:
        return {}
    value = json.loads(Path(path).read_text())
    if value.get("version") != "renewal-applicable-criteria-v1":
        return {}
    return value


def dataset():
    try:
        return _read(str(DATA_PATH), stamp(DATA_PATH))
    except (OSError, ValueError, TypeError):
        return {}


def _same(identity, entity):
    return bool(entity.get("apartmentId")) and all(str(identity.get(k) or "") == str(entity.get(k) or "") for k in IDENTITY_KEYS)


def _source(url):
    p = urlsplit(str(url or ""))
    return p.scheme == "https" and ((p.hostname or "").endswith(".go.kr") or p.hostname in {"nowon.kr", "www.nowon.kr"})


@lru_cache(maxsize=2)
def _site_notices(token):
    if token is None:
        return {}
    try:
        return json.loads(NOTICES_PATH.read_text())["records"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}


@lru_cache(maxsize=2)
def _mixed_zone_notices(token):
    if token is None:
        return {}
    try:
        return json.loads(MIXED_ZONE_NOTICES_PATH.read_text())
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=2)
def _parcel_zoning(path, token):
    if token is None:
        return {}
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            rows = {}
            for identity, pnu, names, url, date, *metadata in json.load(stream):
                key = renewal_ratio_supplement.identity_key(identity)
                if key:
                    reviewed = metadata[0] if metadata and isinstance(metadata[0], dict) else {}
                    rows[key] = (pnu, names, url, date, reviewed) if key not in rows else None
            return rows
    except (OSError, ValueError, TypeError, KeyError):
        return {}


@lru_cache(maxsize=2)
def _register_parcel_links(token):
    if token is None:
        return {}
    try:
        data = json.loads(REGISTER_PARCEL_LINKS_PATH.read_text())
        if (data.get("version") == "renewal-verified-register-parcels-v1"
                and data.get("archiveSource") == "https://www.hub.go.kr/portal/opn/lps/idx-lgcpt-pvsn-srvc-list.do"
                and re.fullmatch(r"[0-9a-f]{64}", data.get("archiveSha256") or "")):
            return {tuple(row["identityKey"]): row for row in data["links"]}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def _verified_land_use_page(ref, pnu, day):
    url = urlsplit(ref.get("sourceUrl") or "")
    return (re.fullmatch(r"\d{19}", pnu) and int(pnu[11:15]) and ref.get("pnu") == pnu
            and fresh(ref.get("checkedAt"), day) and ref.get("license") == "공공누리 출처표시"
            and url.scheme == "https" and url.hostname in ("www.eum.go.kr", "eum.go.kr")
            and url.path == "/web/ar/lu/luLandDet.jsp" and parse_qs(url.query).get("pnu") == [pnu])


def _registered_site_zoning(record, representative, attached, day):
    """Keep the representative result unless the entire registered site agrees."""
    from apartment_reconstruction import number as register_number

    count = str(record.get("bylotCnt", ""))
    if not count.isdecimal() or int(count) != len(attached):
        return False
    refs = [representative, *attached]
    pnus = [ref.get("pnu", "") for ref in refs]
    if (len(set(pnus)) != len(pnus)
            or not all(_verified_land_use_page(ref, pnu, day) for ref, pnu in zip(refs, pnus))):
        return False
    zones, proposed = renewal_zoning_policy.zone_parts(representative.get("zoneNames"))
    if proposed or len(zones) != 1 or any(
            renewal_zoning_policy.zone_parts(ref.get("zoneNames")) != (zones, proposed) for ref in attached):
        return False
    areas = [number(ref.get("parcelAreaSqm")) for ref in refs]
    land = register_number(record.get("platArea"))
    return bool(land and all(areas) and math.isclose(sum(areas), land, rel_tol=0.001))


def _register_parcel_link(entity, day):
    from apartment_reconstruction import number as register_number

    key = renewal_ratio_supplement.identity_key(entity)
    link = _register_parcel_links(stamp(REGISTER_PARCEL_LINKS_PATH)).get(key, {})
    record, ref = link.get("register") or {}, link.get("reference") or {}
    if (not link.get("identityKey") or not record.get("mgmBldrgstPk")
            or str(entity.get("name") or "") != link.get("name")
            or (entity.get("households") or 0) != (link.get("households") or 0)
            or not fresh(link.get("archiveAcquiredAt"), day)):
        return {}
    pnu = "".join((record.get("sigunguCd", ""), record.get("bjdongCd", ""),
                   {"0": "1", "1": "2"}.get(record.get("platGbCd"), ""),
                   record.get("bun", ""), record.get("ji", "")))
    if not _verified_land_use_page(ref, pnu, day):
        return {}
    result = {**ref, "kind": "verified_register_parcel_link",
              "zoneName": ", ".join(ref.get("zoneNames") or []),
              "districtPlanName": ", ".join(ref.get("districtPlans") or []),
              "registerSourceUrl": REGISTER_ARCHIVE_URL}
    attached = link.get("attachedParcels") or []
    if _registered_site_zoning(record, ref, attached, day):
        result["wholeRegisteredSite"] = True
        result["parcelSourceUrls"] = [ref["sourceUrl"], *(row["sourceUrl"] for row in attached)]
        far, land, floor_area = (register_number(record.get(field)) for field in ("vlRat", "platArea", "vlRatEstmTotArea"))
        households = number(entity.get("households"))
        approval = catalogue_approvals.lookup(entity) if not households else None
        same_buildings = (register_number(record.get("hhldCnt")) == households if households
                          else bool(approval and approval["approvedAt"].replace("-", "") == record.get("useAprDay")))
        if (far and 10 <= far <= 1800 and land and floor_area and record.get("mainPurpsCdNm") == "공동주택"
                and same_buildings and math.isclose(far, 100 * floor_area / land, abs_tol=0.02)):
            result["registeredFarReference"] = {
                "value": far, "asOf": link["archiveAcquiredAt"][:10], "sourceUrl": REGISTER_ARCHIVE_URL,
            }
    return result


def _parcel_snapshot(entity, expected, day):
    """An exact catalogue address can identify a parcel even before a unit ID is assigned."""
    from apartment_identity import entity_parcel

    if entity.get("aggregate") or entity.get("sectionIdentity"):
        return {}
    key = renewal_ratio_supplement.identity_key(entity)
    record = _parcel_zoning(str(PARCEL_ZONING_PATH), stamp(PARCEL_ZONING_PATH)).get(key)
    if not record:
        return {}
    pnu, names, url, checked, reviewed = record
    lot = re.fullmatch(r"(산?)(\d{1,4})(?:-(\d{1,4}))?", entity_parcel(entity))
    source = urlsplit(url or "")
    if (not lot or not re.fullmatch(r"\d{19}", str(pnu or ""))
            or pnu[10:] != (("2" if lot[1] else "1") + lot[2].zfill(4) + (lot[3] or "0").zfill(4))
            or source.scheme != "https" or source.hostname not in ("eum.go.kr", "www.eum.go.kr")
            or source.path != "/web/ar/lu/luLandDet.jsp" or parse_qs(source.query).get("pnu") != [pnu]
            or not fresh(checked, day)):
        return {}
    scoped = reviewed.get("reviewedRepresentative") is True
    if key[0] == "address" and not scoped:
        return {}
    if (expected and pnu not in expected) or (not expected and not scoped):
        return {}
    return {"kind": "reviewed_representative_parcel" if scoped else "representative_parcel_snapshot",
            "pnu": pnu, "zoneNames": names, "zoneName": ", ".join(names), "sourceUrl": url,
            "checkedAt": checked, "address": reviewed.get("address"), "parcelAreaSqm": reviewed.get("parcelAreaSqm"),
            "districtPlans": reviewed.get("districtPlans"), "noticeUrl": reviewed.get("noticeUrl")}


def _reference(entity, model, data, day):
    import apartment_reconstruction
    import building_register_identity

    expected = building_register_identity.pnu_variants(entity, apartment_reconstruction.parcel(entity), day=day)
    registered = _register_parcel_link(entity, day)
    if registered:
        return registered
    snapshot = _parcel_snapshot(entity, expected, day)
    if not expected:
        return snapshot

    def with_reviewed_scope(ref):
        if (snapshot.get("kind") == "reviewed_representative_parcel"
                and snapshot["pnu"] == ref.get("pnu")):
            return {**ref, "kind": snapshot["kind"], "noticeUrl": snapshot.get("noticeUrl")}
        return ref

    def verified(ref):
        return (ref.get("pnu") in expected and fresh(ref.get("checkedAt"), day)
                and _source(ref.get("sourceUrl"))
                and parse_qs(urlsplit(ref["sourceUrl"]).query).get("pnu") == [ref["pnu"]])

    research = data.get("parcelResearch", {}).get(str(entity.get("apartmentId")), {})
    found = research.get("reference") or {}
    if (_same(research.get("identity") or {}, entity) and found.get("status") == "verified"
            and verified(found)):
        return with_reviewed_scope({**found, "zoneName": ", ".join(found.get("zoneNames") or []),
                                    "districtPlanName": ", ".join(found.get("districtPlans") or [])})

    ref = model.get("planningReference") or {}
    if (model.get("planningReferenceStatus") != "stale" and model.get("planningSourceStatus") not in BAD
            and verified(ref)):
        return with_reviewed_scope(ref)

    from reconstruction_gap_evidence import ZONING_PATH, zoning_records
    reviewed = zoning_records(stamp(ZONING_PATH)).get(str(entity.get("apartmentId")), {})
    ref = reviewed.get("reference") or {}
    if _same(reviewed.get("identity") or {}, entity) and verified(ref):
        return with_reviewed_scope(ref)

    return snapshot


def planning_zoning_evidence(entity, model, day):
    """Expose the same verified current parcel source to the optional planning view."""
    from redevelopment_planning import current_zoning

    comparison = (model.get("aiReview") or {}).get("regulatoryComparison") or {}
    parcel = comparison.get("parcel") or {}
    if comparison.get("sourceState") or not parcel.get("zones"):
        return None
    model_identity = model.get("identity") or {}
    if _same(model_identity, entity):
        reference = _reference(entity, model, dataset(), day)
    else:
        # Supply catalogues keep their original address and may not have a complex ID.
        subject = comparison.get("catalogueSubject") or {}
        key = renewal_ratio_supplement.identity_key(entity)
        if (not key or key[0] != "address" or model.get("apartmentId") or entity.get("aggregate")
                or entity.get("sectionIdentity") or model.get("status") != "identity_unverified"
                or renewal_ratio_supplement.identity_key(subject) != key
                or any(str(model_identity.get(k) or "") != str(entity.get(k) or "") for k in IDENTITY_KEYS)):
            return None
        reference = _reference(entity, {}, {}, day)
    if not reference or reference.get("pnu") != parcel.get("pnu"):
        return None
    registered_link = reference.get("kind") == "verified_register_parcel_link"
    reviewed_parcel = reference.get("kind") == "reviewed_representative_parcel"
    if (registered_link or reviewed_parcel) and renewal_zoning_policy.zone_parts(reference.get("zoneNames"))[0] != parcel["zones"]:
        return None
    current = current_zoning({**reference, "zones": parcel["zones"]},
                             whole_site=parcel.get("wholeSiteZoningVerified") is True
                             or reference.get("wholeRegisteredSite") is True)
    if current and registered_link:
        current.update(pnu=reference["pnu"], basis=reference["kind"],
                       registeredAddress=reference.get("address"))
        if reference.get("wholeRegisteredSite"):
            current["parcelSourceUrls"] = reference["parcelSourceUrls"]
            if far := reference.get("registeredFarReference"):
                current["registeredFarReference"] = far
    if current and reviewed_parcel:
        current["pnu"] = reference["pnu"]
        if current["scope"] == "representative_parcel":
            current["basis"] = reference["kind"]
        if _source(reference.get("noticeUrl")):
            current["confirmationUrl"] = reference["noticeUrl"]
    return current


def _whole_site(entity, profile, reference, data, day):
    """Require a complete registered parcel proof, not a similar land area."""
    proof = data.get("siteProofs", {}).get(str(entity.get("apartmentId")), {})
    if not (_same(proof.get("identity") or {}, entity) and fresh(proof.get("checkedAt"), day)
            and profile.get("scope") == "whole_registered_site" and profile.get("status") in ("ready", "partial")
            and str(proof.get("registerId")) == str(profile.get("registerId"))
            and proof.get("basis") == "one_registered_parcel_zero_attached_exact_area"
            and number(profile.get("landAreaSqm")) and profile["landAreaSqm"] == proof.get("landAreaSqm")
            and profile["landAreaSqm"] == reference.get("parcelAreaSqm")
            and proof.get("pnu") == reference.get("pnu") and proof.get("attachedParcelCount") == 0
            and profile.get("fetchedAt") == proof.get("registerFetchedAt")
            and reference.get("checkedAt") == proof.get("parcelCheckedAt")
            and list(reference.get("zoneNames") or []) == list(proof.get("zoneNames") or [])
            and _source(proof.get("registerSourceUrl")) and _source(proof.get("parcelSourceUrl"))):
        return False
    return True


def _verified_single_parcel(entity, profile, reference, day):
    """Bind the latest full recap and its single registered parcel to the site."""
    if (profile.get("scope") != "whole_registered_site" or not number(profile.get("landAreaSqm"))
            or not fresh(profile.get("fetchedAt"), day) or not profile.get("registerId")):
        return False

    from apartment_reconstruction import FACT_FILE, _read, _stamp, register_entry, number as register_number, shared_data
    path = shared_data.cache_path(FACT_FILE)
    try:
        entry = register_entry(entity, _read(str(path), _stamp(path))["records"], day=day) or {}
    except (OSError, ValueError, KeyError, TypeError):
        return False
    snapshot = entry.get("snapshot") or {}
    records = snapshot.get("records") or []
    if (entry.get("status") != "ok" or entry.get("lastError") or snapshot.get("recordType") != "recap"
            or snapshot.get("fetchedAt") != profile.get("fetchedAt")
            or not _source(snapshot.get("sourceUrl")) or len(records) != snapshot.get("totalCount")):
        return False
    matches = [record for record in records
               if str(record.get("mgmBldrgstPk") or "") == str(profile["registerId"])]
    if len(matches) != 1:
        return False
    record = matches[0]
    pnu = "".join((str(record.get("sigunguCd") or ""), str(record.get("bjdongCd") or ""),
                   {"0": "1", "1": "2"}.get(str(record.get("platGbCd")), ""),
                   str(record.get("bun") or ""), str(record.get("ji") or "")))
    if (not re.fullmatch(r"[0-9]{19}", pnu) or pnu != reference.get("pnu")
            or register_number(record.get("platArea")) != profile["landAreaSqm"]
            or number(reference.get("parcelAreaSqm")) != profile["landAreaSqm"]):
        return False
    attached_count = record.get("bylotCnt")
    if attached_count not in (None, ""):
        return str(attached_count) in ("0", "0.0")
    from reconstruction_gap_evidence import archive_confirms_single_parcel

    return archive_confirms_single_parcel(pnu, profile["registerId"], profile["landAreaSqm"], day)


def _ordinary(entity, reference, names, data, day):
    key = entity.get("province", "")
    if key == "경기도":
        key += "|" + str(entity.get("city") or "")
    rule = data.get("municipalities", {}).get(key, {})
    if not (rule.get("status") == "verified" and fresh(rule.get("checkedAt"), day)
            and str(rule.get("effectiveAt") or "9999") <= day.isoformat() and _source(rule.get("documentUrl"))):
        return [], None
    rows = []
    for zone in names:
        entry = rule.get("zones", {}).get(zone, {})
        rows.append({"zoneName": zone, "generalFar": number(entry.get("floorAreaRatio")),
                     "apartmentFar": number(entry.get("apartmentFloorAreaRatio")),
                     "apartmentFarClause": entry.get("apartmentFarClause"),
                     "useQualification": entry.get("useQualification"),
                     "coverage": number(entry.get("buildingCoverageRatio")),
                     "farClause": entry.get("floorAreaRatioClause"), "farText": entry.get("floorAreaRatioText"),
                     "coverageClause": entry.get("buildingCoverageRatioClause"), "coverageText": entry.get("buildingCoverageRatioText"),
                     "reconstructionFarReference": entry.get("reconstructionFloorAreaRatio"),
                     "reconstructionRequirements": entry.get("reconstructionRequirements") or [],
                     "scope": "zone_general_reference", "approvedCapacity": False,
                     "sourceUrl": rule["documentUrl"], "checkedAt": rule["checkedAt"]})
    return rows, rule


def _facts(model):
    profile = model.get("profile") or {}
    if model.get("status") in BAD or profile.get("scope") != "whole_registered_site" or profile.get("status") not in ("ready", "partial"):
        return {}, []
    excluded = [x for x in profile.get("fieldIssues", []) if x.get("resolution") not in RESOLVED]
    invalid = {x.get("field") for x in excluded}
    fields = ("floorAreaRatio", "buildingCoverageRatio", "landAreaSqm", "households", "mainBuildingCount", "residentialBuildingCount", "minFloors", "maxFloors")
    observed = {k: number(profile.get(k)) for k in fields if k not in invalid}
    if observed.get("buildingCoverageRatio", 0) and observed["buildingCoverageRatio"] > 100:
        observed.pop("buildingCoverageRatio")
    area_conflict = any(issue.get("code") == "area_ratio_mismatch" for issue in excluded)
    crosscheck = profile.get("crosscheck") or {}
    if ((profile.get("areaIntegrity") or {}).get("status") == "unresolved"
            or (area_conflict and "landAreaSqm" not in crosscheck.get("verifiedFields", []))):
        observed.pop("landAreaSqm", None)
    far, coverage = observed.get("floorAreaRatio"), observed.get("buildingCoverageRatio")
    floors = observed.get("maxFloors") if profile.get("floorScope") == "all_residential_buildings" else None
    # Allow a floor for measurement differences. Reject obviously incompatible
    # inputs before either the physical screening or ordinary-cap comparison.
    if far and (far > 10000 or floors and coverage and far > coverage * (floors + 1)):
        observed.pop("floorAreaRatio")
        excluded.append({"field": "floorAreaRatio"})
    return observed, excluded


# Positive votes describe favorable physical conditions, not profit.
DENSITY_INDICATORS = (
    ("floorAreaRatio", "용적률", 55),
    ("buildingCoverageRatio", "건폐율", 25),
)
SUPPORTING_SITE_INDICATORS = (
    ("landPerHome", "세대당 대지면적", "㎡", 31, 53, 15, True),
    ("maxFloors", "주거동 최고 층수", "층", 15, 25, 5, False),
)


def peer_region(entity):
    province = entity.get("province") or ""
    area = (entity.get("city") or entity.get("district")) if province == "경기도" else entity.get("district")
    return province, area or ""


def approval_year(entity, profile):
    for value in (entity.get("approvedAt"), profile.get("approvedAt")):
        year = str(value or "")[:4]
        if year.isdecimal() and len(year) == 4 and 1900 <= int(year) <= 2100:
            return int(year)
    return None


@lru_cache(maxsize=2)
def _read_peers(path, token):
    if token is None:
        return {}
    try:
        snapshot = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return snapshot if snapshot.get("version") == "renewal-density-peers-v1" else {}


def density_peer_comparison(entity, profile):
    snapshot = _read_peers(str(PEERS_PATH), stamp(PEERS_PATH))
    province, area = peer_region(entity)
    year = approval_year(entity, profile)
    households = number(entity.get("households"))
    identity = str(entity.get("apartmentId") or "")
    if not all((identity, province, year, households, snapshot)):
        return {}
    year_min, year_max = year - PEER_YEAR_WINDOW, year + PEER_YEAR_WINDOW
    size_min, size_max = math.ceil(households * .5), math.floor(households * 1.5)
    regional_rows = snapshot["provinces"].get(province, [])
    matching = [
        (area_name, far, coverage)
        for apt_id, area_name, built, size, far, coverage in regional_rows
        if apt_id != identity and year_min <= built <= year_max and size_min <= size <= size_max
    ]
    nearby = [row for row in matching if area and row[0] == area]
    peers, region = (nearby, f"{province} {area}") if len(nearby) >= PEER_MINIMUM else (matching, province)
    action = "곳과 비교했어요." if len(peers) >= PEER_MINIMUM else "곳을 찾았어요."
    summary = f"{region}에서 {year_min}~{year_max}년 준공, {size_min:,}~{size_max:,}세대인 단지 {len(peers):,}{action}"
    if region == province and area:
        summary = f"{area}에 비교할 단지가 {len(nearby):,}곳이라 {province} 전체로 넓혔어요. " + summary
    thresholds = {}
    if len(peers) >= PEER_MINIMUM:
        for index, (key, _, _) in enumerate(DENSITY_INDICATORS, start=1):
            lower, _, upper = quantiles([row[index] for row in peers], method="inclusive")
            thresholds[key] = (round(lower, 2), round(upper, 2))
    elif regional_rows:
        # Broaden only the footprint comparison. For the oldest cohorts, keep
        # the reference in the same metro area and disclose the wider dates.
        reference_sets = [(regional_rows, window, area, province)
                          for window in (PEER_YEAR_WINDOW, PEER_YEAR_WINDOW * 2, PEER_YEAR_WINDOW * 3)]
        capital_provinces = ("서울특별시", "경기도", "인천광역시")
        if province in capital_provinces:
            capital_rows = [row for name in capital_provinces for row in snapshot["provinces"].get(name, [])]
            reference_sets.extend((capital_rows, window, "", "수도권")
                                  for window in (PEER_YEAR_WINDOW * 3, PEER_YEAR_WINDOW * 4))
        for reference_rows, window, district, reference_region in reference_sets:
            sample = [(area_name, coverage) for apt_id, area_name, built, _, _, coverage in reference_rows
                      if apt_id != identity and abs(built - year) <= window]
            nearby_coverage = [coverage for area_name, coverage in sample if district and area_name == district]
            if len(nearby_coverage) >= PEER_MINIMUM:
                coverage_rows, coverage_region = nearby_coverage, f"{reference_region} {district}"
            else:
                coverage_rows, coverage_region = [coverage for _, coverage in sample], reference_region
            if len(coverage_rows) < PEER_MINIMUM:
                continue
            lower, _, upper = quantiles(coverage_rows, method="inclusive")
            thresholds["buildingCoverageRatio"] = (round(lower, 2), round(upper, 2))
            coverage_count = len(coverage_rows)
            summary = (f"연식과 세대수가 비슷한 단지가 {len(peers):,}곳이라 건폐율 비교 범위를 넓혔어요. "
                       f"{coverage_region}에서 {year - window}~{year + window}년 준공한 단지 "
                       f"{coverage_count:,}곳의 건축물대장 건폐율을 비교했어요. 세대수 범위는 적용하지 않았어요. "
                       "건폐율이 낮은 쪽 25%와 높은 쪽 25%를 기준으로 나눴어요.")
            return {"count": coverage_count, "region": coverage_region, "asOf": snapshot["asOf"],
                    "summary": summary, "thresholds": thresholds, "coverageFallback": True}
    return {"count": len(peers), "region": region, "asOf": snapshot["asOf"],
            "summary": summary, "thresholds": thresholds}


@lru_cache(maxsize=1)
def _peer_identities():
    from real_estate_search import APARTMENT_MASTER

    return {str(row["apartmentId"]): row for row in APARTMENT_MASTER
            if row.get("apartmentId") and row.get("name") and not row.get("aggregate")}


def reference_density_peers(entity, profile):
    """Find display examples independently of the sample used for scoring."""
    snapshot = _read_peers(str(PEERS_PATH), stamp(PEERS_PATH))
    identity = str(entity.get("apartmentId") or "")
    province, area = peer_region(entity)
    if not province or not entity.get("name") or entity.get("aggregate"):
        return None
    year = approval_year(entity, profile)
    households = number(entity.get("households")) or number(profile.get("households"))
    identities = _peer_identities()

    def candidates():
        for region, rows in snapshot.get("provinces", {}).items():
            for apt_id, district, built, size, far, coverage in rows:
                peer = identities.get(apt_id)
                if apt_id == identity or not peer or peer_region(peer) != (region, district):
                    continue
                if peer.get("name") == entity["name"] and peer.get("legalDong") == entity.get("legalDong") and (
                    peer.get("jibun") and peer["jibun"] == entity.get("jibun")
                    or peer.get("address") and peer["address"] == entity.get("address")
                ):
                    continue
                if not (number(far) and number(coverage)):
                    continue
                same_area = region == province and bool(area) and district == area
                same_dong = same_area and entity.get("legalDong") and peer.get("legalDong") == entity["legalDong"]
                location_rank = 0 if same_dong else 1 if same_area else 2 if region == province else 3
                year_gap = abs(built - year) if year else 0
                size_gap = abs(size - households) / households if households else 0
                similar = year_gap <= PEER_YEAR_WINDOW and size_gap <= .5
                # Prefer similar local sites, then loosen age and size before leaving the province.
                rank = (region != province, not similar, location_rank, year_gap, size_gap, apt_id)
                yield rank, peer, built, size, far, coverage

    selected = nsmallest(3, candidates(), key=lambda row: row[0])
    if not selected:
        return None
    location_rank = max(rank[2] for rank, *_ in selected)
    scope = ("같은 동", "같은 시·구", "같은 시·도", "다른 시·도까지")[location_rank]
    summary = f"{scope}에서 용적률과 건폐율이 확인된 단지를 골랐어요." if location_rank < 3 else (
        "다른 시·도까지 넓혀 용적률과 건폐율이 확인된 단지를 골랐어요.")
    if any(rank[1] for rank, *_ in selected):
        summary += " 준공연도나 세대수 차이가 큰 단지도 포함했어요."
    return {"asOf": snapshot["asOf"], "summary": summary,
            "sourceUrl": "https://www.hub.go.kr/portal/opn/tyb/idx-bdrg-totldr.do", "peers": [
        {**{key: peer.get(key) for key in ("apartmentId", "name", "province", "district", "legalDong", "jibun")},
         "builtYear": built, "households": size, "floorAreaRatio": far, "buildingCoverageRatio": coverage}
        for _, peer, built, size, far, coverage in selected
    ]}


def recover_missing_ratios(entity, model, reference, day):
    """Reconstruct absent ratios from an exact recap and evidenced land area.

    Conflicting ratios stay excluded. Cadastral land yields an explicitly
    estimated current-density ratio, never an approved building-site area.
    """
    import apartment_reconstruction as registers

    profile = model.get("profile") or {}
    if (model.get("status") not in ("ready", "partial")
            or profile.get("scope") != "whole_registered_site"
            or not _same(model.get("identity") or {}, entity)
            or str(model.get("apartmentId")) != str(entity.get("apartmentId"))
            or not fresh(profile.get("fetchedAt"), day)):
        return {}
    path = registers.shared_data.cache_path(registers.FACT_FILE)
    try:
        entry = registers.register_entry(entity, registers._read(str(path), registers._stamp(path))["records"], day=day)
    except (OSError, ValueError, TypeError):
        return {}
    if not entry or entry.get("lastError") or entry.get("status") != "ok":
        return {}
    snapshot = entry.get("snapshot") or {}
    checked = registers.profile(entity, entry)
    rows = snapshot.get("records") or []
    if (checked.get("registerId") != profile.get("registerId")
            or checked.get("scope") != "whole_registered_site"
            or snapshot.get("recordType") != "recap"
            or not fresh(snapshot.get("fetchedAt"), day)
            or len(rows) != snapshot.get("totalCount") or not _source(snapshot.get("sourceUrl"))):
        return {}
    matches = [r for r in rows if str(r.get("mgmBldrgstPk")) == str(profile.get("registerId"))]
    if len(matches) != 1:
        return {}
    row = matches[0]
    issues = {r.get("field") for r in profile.get("fieldIssues") or []}
    if (profile.get("areaIntegrity") or {}).get("status") == "unresolved":
        return {}
    land = number(profile.get("landAreaSqm")) or registers.number(row.get("platArea"))
    basis = "registered_site_area"
    sources = [snapshot["sourceUrl"]]
    if land is None:
        far = number(profile.get("floorAreaRatio"))
        footprint_ratio = number(profile.get("buildingCoverageRatio"))
        floor_area = registers.number(row.get("vlRatEstmTotArea"))
        footprint = registers.number(row.get("archArea"))
        if far and far == registers.number(row.get("vlRat")) and "floorAreaRatio" not in issues and floor_area:
            land = floor_area * 100 / far
            basis = "registered_ratio_area_estimate"
        elif footprint_ratio and footprint_ratio == registers.number(row.get("bcRat")) and "buildingCoverageRatio" not in issues and footprint:
            land = footprint * 100 / footprint_ratio
            basis = "registered_ratio_area_estimate"
    if land is None:
        # Missing is distinct from an inconsistent area. Attached parcels and
        # household-scope mismatches prevent using one cadastral parcel.
        if (row.get("bylotCnt") not in (0, "0") or profile.get("householdScopeDiffers")
                or registers.number(row.get("hhldCnt")) != number(entity.get("households"))
                or registers.number(row.get("vlRat")) or registers.number(row.get("bcRat"))
                or not reference or reference.get("pnu") not in registers.building_register_identity.pnu_variants(
                    entity, registers.parcel(entity), day=day)):
            return {}
        land = number(reference.get("parcelAreaSqm"))
        basis = "current_cadastral_area_estimate"
        sources.append(reference["sourceUrl"])
    if not land:
        return {}
    result = {}
    for field, raw, numerator in (("floorAreaRatio", "vlRat", "vlRatEstmTotArea"),
                                   ("buildingCoverageRatio", "bcRat", "archArea")):
        area = registers.number(row.get(numerator))
        if (number(profile.get(field)) or field in issues or registers.number(row.get(raw)) or not area
                or area <= 0 or field == "buildingCoverageRatio" and area > land):
            continue
        value = area / land * 100
        if field == "floorAreaRatio" and value > 10000:
            continue
        result[field] = {"value": round(value, 2), "numeratorAreaSqm": area,
                         "landAreaSqm": land, "basis": basis, "sourceUrls": sources,
                         "registerId": profile["registerId"], "checkedAt": day.isoformat()}
    return result


def _mixed_zone_plan_review(notice, target, representative_pnu, day):
    proof = notice.get("siteProof") or {}
    parcels = proof.get("parcels") or []
    pnus = {p.get("pnu") for p in parcels}
    area = number(notice.get("buildingSiteAreaSqm"))
    label = notice.get("ratioLabel")
    if (not area or not 0 < target <= 1500 or not proof.get("registerId")
            or not proof.get("scopeEvidence") or not notice.get("conditions")
            or label not in ("건축계획", "법적 상한", "정비계획 상한")
            or representative_pnu not in pnus
            or len(pnus) != len(parcels) or len(parcels) != proof.get("registeredParcelCount")):
        return None
    for parcel in parcels:
        url = urlsplit(parcel.get("sourceUrl") or "")
        pnu = parcel.get("pnu") or ""
        if (not re.fullmatch(r"[0-9]{19}", pnu) or url.scheme != "https"
                or url.hostname not in ("www.eum.go.kr", "eum.go.kr")
                or url.path != "/web/ar/lu/luLandDet.jsp"
                or parse_qs(url.query).get("pnu") != [pnu]
                or not fresh(parcel.get("checkedAt"), day) or not number(parcel.get("parcelAreaSqm"))):
            return None
    rows = [{"label": "고시 적용 범위", "text": f"고시의 건축 대지 {area:,.2f}㎡에 적용돼요. {notice['conditions']}"},
            {"label": "단지 필지 확인", "text": f"기존 단지의 대장에 등재된 {len(parcels)}필지를 토지이음과 대조했어요."}]
    sources = [{"label": notice["noticeNumber"], "url": notice["sourceUrl"]},
               {"label": "건축물대장", "url": "https://www.hub.go.kr/portal/opn/lps/idx-lgcpt-pvsn-srvc-list.do"}]
    for index, parcel in enumerate(parcels, 1):
        sources.append({"label": f"토지이용계획 {index}", "url": parcel["sourceUrl"]})
    suffix = "예요." if label == "건축계획" else " 이하예요."
    return {"summary": f"고시에 나온 {label} 용적률은 {target:g}%{suffix}",
            "rows": rows, "sources": sources, "targetFar": target,
            "basisKind": "verified_mixed_zone_plan"}


JAMSIL_EXISTING_DENSITY = {
    "1171010100100190000": ("11710120107304", "19", "A2", 275.99),
    "1171010100100220000": ("11710120099495", "22", "B1", 275.25),
    "1171010100100350000": ("11710120071753", "35", "C1", 274.75),
    "1171010100100440000": ("11710120064707", "44", "D1", 273.27),
}
JAMSIL_PLAN_NOTICE = "https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=614376"


def _parcel_zoning_review(entity, reference, zones, proposed, boundary):
    existing = JAMSIL_EXISTING_DENSITY.get(reference.get("pnu"))
    if existing and (str(entity.get("apartmentId")), str(entity.get("jibun"))) != existing[:2]:
        existing = None
    if not (len(zones) > 1 or proposed or boundary["status"] == "source_difference" or existing):
        return None
    reason = f"토지이음에서 확인한 대표 필지 용도지역은 {'·'.join(zones)}이에요. " if zones else ""
    if boundary["status"] == "source_difference":
        reason += "토지이음에서 조회한 용도지역과 경계 지도에 차이가 있어요. "
    if proposed:
        reason += "변경 예정 표기가 있어 확정 범위를 확인해야 해요. "
    rows = []
    sources = []
    if reference.get("sourceUrl"):
        sources.append({"label": "대표 필지 토지이용계획", "url": reference["sourceUrl"]})
    if boundary.get("zoneAreasSqm"):
        for zone, area in sorted(boundary["zoneAreasSqm"].items(), key=lambda item: -item[1]):
            share = area / boundary["parcelAreaSqm"] * 100
            rows.append({"label": zone, "text": f"대표 필지 지도 면적 약 {area:,.0f}㎡ ({share:.2f}%)"})
        sources.extend([{"label": "토지이음 용도지역 공간자료", "url": parcel_zone_boundary.ZONING_SOURCE},
                        {"label": "국토교통부 연속지적도", "url": parcel_zone_boundary.CADASTRE_SOURCE}])
    if existing:
        _, _, plot, far = existing
        reason += f"현행 지구단위계획의 기존 단지 용적률은 {far:g}%예요. "
        rows.append({"label": "현행 지구단위계획", "text": f"서울시 고시 제2025-277호의 {plot} 획지에 기존 용적률 {far:g}%가 명시돼 있어요."})
        sources.append({"label": "잠실아파트지구 지구단위계획 고시", "url": JAMSIL_PLAN_NOTICE})
    reason += "새 재건축에 적용할 용적률은 단지별 정비계획에서 확인해야 해요."
    return {"summary": reason, "rows": rows, "sources": sources, "basisKind": "parcel_zoning_review"}


def _compare_mixed_plan_area(review, notice, model, day, far, estimated_far):
    """Compare FAR-counted areas using each project's own land area."""
    profile = model.get("profile") or {}
    proof = notice["siteProof"]
    same_register = (str(profile.get("registerId") or "") == str(proof["registerId"])
                     and profile.get("scope") == "whole_registered_site"
                     and fresh(profile.get("fetchedAt"), day)
                     and not any(row.get("field") == "floorAreaRatio" for row in profile.get("fieldIssues") or [])
                     and (profile.get("areaIntegrity") or {}).get("status") != "unresolved")
    existing = number(profile.get("floorAreaForRatioSqm")) if same_register else None
    estimated = False
    source = profile.get("sourceUrl") if existing else None
    if not existing:
        # The dated official register archive may have the same recap even
        # where the live API cannot bind it or leaves the ratio itself blank.
        record = notice.get("existingRegisterArea") or {}
        if (str(record.get("registerId") or "") == str(proof["registerId"])
                and record.get("sourceUrl") == REGISTER_ARCHIVE_URL
                and fresh(record.get("checkedAt"), day)):
            existing = number(record.get("floorAreaForRatioSqm"))
            source = record["sourceUrl"] if existing else None
    if not existing and same_register and far and not estimated_far:
        # A published current ratio and the complete cadastral parcel area
        # can give a reference area when the recap omits the numerator.
        existing = far * sum(parcel["parcelAreaSqm"] for parcel in proof["parcels"]) / 100
        estimated = True
    if not existing:
        return
    planned = review["targetFar"] * notice["buildingSiteAreaSqm"] / 100
    change = (planned / existing - 1) * 100
    review["areaComparison"] = {"currentSqm": round(existing, 2), "plannedSqm": round(planned, 2),
                                "changePercent": round(change, 2), "planLabel": notice["ratioLabel"],
                                "currentEstimated": estimated}
    estimate_note = " 기존 면적은 공개 용적률에 대장에 오른 모든 필지의 토지 면적을 곱한 추정값이에요." if estimated else ""
    review["rows"].append({"label": "용적률에 들어가는 건물 면적",
        "text": f"기존 {existing:,.0f}㎡{'(추정)' if estimated else ''} → 고시 {notice['ratioLabel']} 기준 약 {planned:,.0f}㎡ ({change:+.1f}%). "
                "고시의 용적률에 고시 대지면적을 곱했어요. 상가·임대 등 고시에 포함된 용도도 들어가요." + estimate_note})
    if _source(source):
        review["sources"].append({"label": "기존 용적률 산정 면적", "url": source})


def capacity_review(entity, model, observed, arithmetic, reference, ordinance, rows, *,
                    one_zone, district_plan, day, estimated_far=False, whole_site=False):
    far = observed.get("floorAreaRatio")
    far_suffix = "로 추정돼요." if estimated_far else "예요."
    land = observed.get("landAreaSqm")
    plan = model.get("basis") or {}
    plan_far = number(plan.get("floorAreaRatio")) if (
        plan.get("kind") == "approved_plan" and plan.get("siteScopeVerified") is True
        and land and number(plan.get("landAreaSqm")) == land and fresh(plan.get("checkedAt"), day)
        and _source(plan.get("sourceUrl"))
    ) else None
    relief = model.get("reliefReview") or {}
    decision = relief.get("selectedDecision") or {}
    approved = number(decision.get("floorAreaRatio"))
    verified_relief = (approved and relief.get("status") == "applied" and land
                       and number(decision.get("landAreaSqm")) == land
                       and fresh(decision.get("checkedAt"), day) and _source(decision.get("sourceUrl")))
    if relief.get("status") == "conflict" or (plan_far and verified_relief and approved != plan_far):
        return {"summary": "공식 적용 기준이 서로 달라 늘릴 면적을 계산하기 어려워요.",
                "rows": [], "sources": []}, None
    project = model.get("projectPlan") or {}
    zones, proposed = renewal_zoning_policy.zone_parts(reference.get("zoneNames") or reference.get("zoneName"))
    boundary = parcel_zone_boundary.compare(reference.get("pnu"), zones, day)
    zoning_review = _parcel_zoning_review(entity, reference, zones, proposed, boundary)
    snapshot = seoul_reconstruction_far.parcel_record(entity)
    snapshot_pnu = snapshot[1]["pnu"] if snapshot else None
    forecast = (seoul_reconstruction_far.for_entity(entity, snapshot) if snapshot_pnu
                and snapshot_pnu == reference.get("pnu") and zones == ["제3종일반주거지역"]
                and not zoning_review else None)
    apartment_id = str(entity.get("apartmentId") or "")

    def checked_notice_far(candidate, *, allow_snapshot=False):
        representative_pnu = reference.get("pnu") or (snapshot_pnu if allow_snapshot else None)
        if (_same(candidate.get("identity") or {}, entity) and candidate.get("pnu")
                and candidate["pnu"] == representative_pnu
                and fresh(candidate.get("checkedAt"), day) and candidate.get("noticeNumber")
                and "0000" < str(candidate.get("publishedAt") or "") <= day.isoformat()
                and _source(candidate.get("sourceUrl"))):
            return number(candidate.get("floorAreaRatio"))
        return None

    notice = _site_notices(stamp(NOTICES_PATH)).get(apartment_id, {})
    notice_far = checked_notice_far(notice, allow_snapshot=True)
    mixed_notice = _mixed_zone_notices(stamp(MIXED_ZONE_NOTICES_PATH)).get(apartment_id, {})
    mixed_far = checked_notice_far(mixed_notice)
    if (mixed_far and not (plan_far or verified_relief)
            and (not notice_far or (notice.get("kind") != "approved_multiple_uses"
                                   and mixed_notice["publishedAt"] >= notice["publishedAt"]))):
        verified_review = _mixed_zone_plan_review(mixed_notice, mixed_far, reference["pnu"], day)
        if verified_review:
            _compare_mixed_plan_area(verified_review, mixed_notice, model, day, far, estimated_far)
            return verified_review, None
    district_notice = notice.get("kind") == "district_plan"
    if notice_far and notice.get("kind") == "approved_multiple_uses":
        return {"summary": f"{notice['noticeNumber']}의 사업시행인가 용적률은 {notice_far:g}%예요.",
                "rows": [{"label": "인가 적용 범위", "text": notice["conditions"]}],
                "sources": [{"label": "사업시행계획인가 정정 고시", "url": notice["sourceUrl"]}],
                "targetFar": notice_far, "basisKind": "approved_multiple_uses"}, None
    project_far = number(project.get("plannedFloorAreaRatio"))
    stage = re.sub(r"\s+", "", str(project.get("stageLabel") or ""))
    approved_stages = {"사업시행인가", "사업시행계획인가", "관리처분인가", "관리처분계획인가", "이주", "철거", "착공"}
    notified_stages = approved_stages | {"구역지정", "정비구역지정", "조합설립인가"}
    matching_project_area = bool(land and number(project.get("projectAreaSqm")) == land)
    official_project = (project.get("status") == "ready" and entity.get("apartmentId")
                        and str(project.get("apartmentId")) == str(entity["apartmentId"])
                        and project.get("identityMatch") == "district_dong_parcel_and_name"
                        and project.get("scope") == "official_project_area"
                        and "재건축" in str(project.get("projectType") or "")
                        and stage in notified_stages and fresh(project.get("checkedAt"), day)
                        and _source(project.get("sourceUrl")) and project_far
                        and (project_far < 500 or stage in approved_stages and matching_project_area))

    seoul = entity.get("province") == "서울특별시"
    review = {"rows": [], "sources": []}
    if forecast:
        review["rows"].extend(forecast["rows"])
        review["sources"].extend(forecast["sources"][:5])
    if notice_far or verified_relief or plan_far or official_project:
        if notice_far and not district_notice:
            target, evidence, basis = notice_far, notice, "site_notice"
            label = f"단지별 고시 {notice['noticeNumber']}"
        elif verified_relief:
            target, evidence, basis = approved, decision, "approved_relief"
            label = "단지별 공식 완화 결정"
        elif plan_far:
            target, evidence, basis = plan_far, plan, "approved_plan"
            label = "단지별 고시 정비계획"
        elif official_project:
            target, evidence, basis = project_far, project, "published_project"
            label = "공식 정비사업 자료"
        else:
            target, evidence, basis = notice_far, notice, "district_plan_reference"
            label = f"지구단위계획 고시 {notice['noticeNumber']}"
        if basis in ("site_notice", "district_plan_reference"):
            review["rows"].insert(0, {"label": "고시일", "text": notice["publishedAt"]})
        if basis == "site_notice" and notice.get("financialEstimate"):
            review["financialEstimate"] = {
                **notice["financialEstimate"],
                "sourceUrl": notice["sourceUrl"],
                "noticeNumber": notice["noticeNumber"],
                "publishedAt": notice["publishedAt"],
            }
        if not far:
            review.update(summary=f"{label}의 계획 용적률은 {target:g}%예요. 현재 용적률 자료가 부족해 별점은 아직 매기기 어려워요.",
                          targetFar=target, basisKind=basis)
            review["sources"].insert(0, {"label": label, "url": evidence["sourceUrl"]})
            return review, None
        delta = round(target - far, 2)
        if basis == "district_plan_reference":
            summary = f"{label}의 용적률 기준으로 {target:g}%를 반영했어요. 현재 용적률은 {far:g}%{far_suffix}"
        else:
            summary = f"{label}의 용적률 {target:g}%를 별점에 반영했어요. 현재 용적률은 {far:g}%{far_suffix}"
        if basis in ("site_notice", "district_plan_reference") and (not land or number(notice.get("buildingSiteAreaSqm")) != land):
            summary += " 고시의 건축 대지와 현재 대지가 같은 범위인지 확인되지 않아 늘어나는 면적은 계산하기 어려워요."
        elif basis == "published_project" and not matching_project_area:
            summary += f" 계획을 확인한 단계는 {project['stageLabel']}예요. 사업구역과 현재 대지의 범위가 같은지 확인되면 면적을 계산할 수 있어요."
        elif delta > 0:
            summary += f" 같은 대지 기준으로 약 {round(land * delta / 100):,}㎡ 더 지을 여지가 있어요."
        else:
            summary += " 이 기준으로 더 지을 여지는 없어요."
        review["summary"] = summary
        review["sources"].insert(0, {"label": label, "url": evidence["sourceUrl"]})
        if basis in ("site_notice", "district_plan_reference") and notice.get("conditions"):
            review["rows"].append({"label": "고시 적용 조건", "text": notice["conditions"]})
        comparison = {"ordinaryFar": target, "scoreBasis": basis}
    elif zoning_review:
        # Even the highest ordinary limit is below the current FAR. This
        # bounds the comparison without treating it as the site's mixed-zone FAR.
        limits = {row["zoneName"]: number(row.get("generalFar")) for row in rows}
        if not (whole_site and not district_plan and not proposed and not estimated_far
                and boundary["status"] == "matched_mixed" and land
                and set(zones) <= GENERAL_RESIDENTIAL_ZONES
                and set(limits) == set(zones) and all(limits.values()) and ordinance
                and _source(ordinance.get("documentUrl")) and far and far >= max(limits.values())):
            return zoning_review, None
        target = max(limits.values())
        delta = round(target - far, 2)
        relation = f"보다 {abs(delta):g}%p 높아요" if delta else "와 같아요"
        basis = "mixed_ordinary_upper_reference"
        zoning_review.update(
            basisKind=basis, currentFar=far, targetFar=target, differencePp=delta,
            summary=(f"현재 용적률은 {far:g}%예요. 단지에 걸친 용도지역의 조례 기준 중 가장 높은 "
                     f"{target:g}%{relation}. "
                     "현행 일반 기준에서는 현재보다 넓게 짓기 어려워요."),
        )
        zoning_review["rows"].extend([
            {"label": "비교에 쓴 조례 기준", "text": " · ".join(f"{zone} {limits[zone]:g}%" for zone in zones)},
            {"label": "단지 전체 땅 확인", "text": f"건축물대장의 단일 필지 {land:,.2f}㎡를 토지이용계획과 대조했어요."},
            {"label": "재건축에 적용할 용적률", "text": "용도지역별 범위와 별도 완화 조건은 단지의 정비계획에서 정해요."},
        ])
        zoning_review["sources"].extend([
            {"label": "해당 지역 도시계획 조례", "url": ordinance["documentUrl"]},
            {"label": "건축물대장 총괄표제부", "url": REGISTER_ARCHIVE_URL},
        ])
        return zoning_review, {"ordinaryFar": target, "scoreBasis": basis}
    elif forecast:
        target = forecast["targetFar"]
        delta = round(target - far, 2) if far else None
        if delta is None:
            summary = "현재 용적률 자료가 부족해 별점은 아직 매기기 어려워요."
        elif delta > 0:
            summary = f"현재 용적률 {far:g}%{far_suffix} 예상값까지 {delta:g}%p 남아요."
        elif delta < 0:
            summary = f"현재 용적률 {far:g}%{far_suffix} 예상값보다 {abs(delta):g}%p 높아요."
        else:
            summary = f"현재 용적률은 예상값과 같은 {far:g}%예요."
        review = {**forecast, "summary": summary}
        comparison = {"ordinaryFar": target, "scoreBasis": forecast["basisKind"]}
    elif one_zone and len(zones) == 1:
        zone = zones[0]
        row = rows[0] if rows else {}
        general = row.get("apartmentFar") or row.get("generalFar")
        apartment_clause = row.get("apartmentFarClause") or row.get("farClause")
        apartment_far = number(row.get("apartmentFar"))
        exclusive_residential = zone == "제2종전용주거지역"
        if exclusive_residential:
            apartment_far = number(row.get("generalFar"))
        elif zone == "준주거지역" and not apartment_far:
            apartment_far = number(general)
        target, reference_source, score_basis = None, None, None
        regional_plan = model.get("regionalPlan") or {}
        planning = model.get("planningReference") or {}
        requirements = []
        if (regional_plan.get("status") == "reference" and _source(regional_plan.get("sourceUrl"))
                and fresh(regional_plan.get("checkedAt"), day) and district_plan
                and regional_plan.get("districtPlanName") == district_plan
                and planning.get("pnu") == reference["pnu"]
                and renewal_zoning_policy.zone_parts(planning.get("zoneNames") or planning.get("zoneName")) == ([zone], False)):
            target, reference_source = number(regional_plan.get("target")), regional_plan["sourceUrl"]
            score_basis = "municipal_plan_reference"
            requirements = regional_plan.get("requirements") or []
        elif ordinance and apartment_clause and number(row.get("reconstructionFarReference")):
            target, reference_source = row["reconstructionFarReference"], ordinance["documentUrl"]
            score_basis = "municipal_reconstruction_reference"
            requirements = row.get("reconstructionRequirements") or []
        elif seoul and ordinance and zone == "준공업지역" and apartment_far == 250:
            target = renewal_zoning_policy.NATIONAL_RANGES[zone][1]
            reference_source = renewal_zoning_policy.SOURCES[1]["url"]
            score_basis = "seoul_semi_industrial_scenario"
        elif seoul and zone in RECONSTRUCTION_ZONE_LIMITS:
            target, reference_source = RECONSTRUCTION_ZONE_LIMITS[zone], ZONING_LIMIT_URL
            score_basis = "reconstruction_reference"
        elif ordinance and apartment_clause and apartment_far and apartment_far < 500:
            target, reference_source = apartment_far, ordinance["documentUrl"]
            score_basis = "apartment_ordinance"
        elif ordinance and zone in COMMERCIAL_ZONES and row.get("generalFar") and row.get("farClause"):
            target, reference_source = row["generalFar"], ordinance["documentUrl"]
            score_basis = "commercial_zoning_reference"
        if (not target and ordinance and zone == "준주거지역" and general == 500
                and not row.get("apartmentFar") and row.get("farClause")
                and re.fullmatch(r"준주거지역\s*:\s*500퍼센트\s*(?:이하)?\s*(?:<개정[^<>]+>)?",
                                 row.get("farText") or "")):
            return {"summary": "준주거지역의 조례 일반 상한은 500%예요. 이 단지의 주택에 적용될 기준은 별도 계획으로 확인해야 해요.",
                    "rows": [], "sources": [
                        {"label": "토지이용계획", "url": reference["sourceUrl"]},
                        {"label": row["farClause"], "url": ordinance["documentUrl"]}],
                    "targetFar": 500, "basisKind": "municipal_general_reference"}, None
        apartment_ordinance = score_basis == "apartment_ordinance"
        commercial_reference = score_basis == "commercial_zoning_reference"
        if not target:
            return None, None
        delta = round(target - far, 2) if far else None
        scope = "단지 전체" if arithmetic else "대표 필지"
        if commercial_reference:
            use = "참고 별점에 썼어요" if far else "조례 참고값으로 표시했어요"
            summary = f"지도에서 {scope}는 {zone}이에요. 이 용도지역의 조례 기본 상한 {target:g}%를 {use}."
        elif apartment_ordinance:
            use = "별점의 비교 기준으로 삼았어요" if far else "조례 참고값으로 표시했어요"
            summary = f"{scope}는 {zone}이에요. 조례에서 공동주택을 지을 때 쓰는 {target:g}%를 {use}."
        elif score_basis == "seoul_semi_industrial_scenario":
            use = "로 비교했어요" if far else "로 표시했어요"
            summary = (f"{scope}는 준공업지역이에요. 공동주택 조례 기본값은 {apartment_far:g}%예요. "
                       f"재건축 정비계획과 심의 조건을 충족해 법적 상한을 적용받는 경우를 {target:g}%{use}.")
            review["conditionalMaximumFar"] = target
        elif score_basis == "municipal_plan_reference":
            summary = f"{regional_plan['name']}의 아파트 기본계획 {target:g}%를 참고했어요. 단지별 승인 용적률은 따로 정해져요."
        elif score_basis == "municipal_reconstruction_reference":
            summary = f"{scope}의 {zone}에서 조례상 정비사업 아파트 조건을 충족할 때의 {target:g}%를 참고했어요."
        else:
            use = "로 비교했어요" if far else "로 표시했어요"
            summary = f"{scope}가 {zone}이라 법적 상한까지 완화되는 경우를 {target:g}%{use}."
        if far:
            summary += f" 현재 용적률은 {far:g}%{far_suffix}"
        if delta is None:
            summary += " 현재 용적률이 확인되면 두 수치의 차이를 비교할 수 있어요."
        elif commercial_reference:
            relation = "낮아요" if delta > 0 else "높아요" if delta < 0 else "같아요"
            difference = f" {abs(delta):g}%p" if delta else ""
            summary += f" 현재 용적률은 조례 기본값보다{difference} {relation}." if delta else " 두 수치가 같아요."
        elif delta > 0:
            summary += f" 이 기준까지 {delta:g}%p 남아요."
            if land and arithmetic:
                summary += f" 같은 대지면적이면 약 {round(land * delta / 100):,}㎡에 해당해요."
        elif delta == 0:
            summary += " 두 수치가 같아 더 지을 여유가 없어요."
        else:
            summary += f" 현재가 기준보다 {abs(delta):g}%p 높아 더 지을 여유가 없어요."
        if commercial_reference and "서울도심" in str(row.get("farText")):
            review["rows"].append({"label": "서울도심 별도 상한", "text": "조례에는 서울도심에 적용하는 별도 상한도 있어요. 이 별점은 지도에 표시된 용도지역의 기본값으로 계산했어요."})
        if district_plan:
            summary += " 지구단위계획에서 이 단지에 정한 용적률은 아직 확인되지 않았어요."
        review.update(summary=summary, sources=[
            {"label": "토지이용계획", "url": reference["sourceUrl"]},
            {"label": f"공동주택 적용 조례 · {apartment_clause}" if apartment_ordinance else "용도지역별 상한 기준",
             "url": reference_source},
            {"label": "도시정비법 제54조", "url": RECONSTRUCTION_RELIEF_URL},
        ])
        if general and general != target and ordinance:
            review["rows"].append({"label": "별도 완화 없이 적용하는 일반 기준",
                                   "text": f"{scope}의 일반 용적률은 {general:g}%예요."})
            review["sources"].append({"label": "도시계획 조례", "url": ordinance["documentUrl"]})
        if score_basis == "seoul_semi_industrial_scenario":
            requirements = ["공동주택 기본 250% · 법적 상한 완화는 최대 400%",
                            "공공시설 제공 또는 국민주택규모 주택 공급 등 적용 경로별 조건과 심의 확인"]
            review["sources"].append({"label": f"공동주택 기본 조례 · {apartment_clause}", "url": ordinance["documentUrl"]})
        if requirements:
            review["rows"].append({"label": "비교 용적률 적용 조건", "text": " · ".join(requirements)})
        if apartment_ordinance and row.get("useQualification"):
            review["rows"].append({"label": "조례 적용 조건", "text": row["useQualification"]})
        if exclusive_residential:
            review["sources"].append({"label": "제2종전용주거지역 공동주택 허용 근거", "url": EXCLUSIVE_RESIDENTIAL_USE_URL})
        comparison = {"ordinaryFar": target, "scoreBasis": score_basis}
    else:
        return None, None
    review.update(targetFar=comparison["ordinaryFar"], basisKind=comparison["scoreBasis"],
                  currentFar=far, differencePp=delta)
    if seoul:
        if land and land > 30000:
            review["rows"].append({"label": "역세권 장기전세 500%",
                "text": f"현재 대장 면적 약 {land:,.0f}㎡를 모두 사업에 넣으면 최대 3만㎡ 요건을 넘어요."})
        if not (comparison and comparison.get("scoreBasis") == "approved_relief"
                and str(decision.get("scheme") or "").startswith("station_")):
            review["rows"].append({"label": "이 단지의 적용 여부",
                "text": "이 단지에서 확인된 역세권 완화 결정이 없어 별점에 가산하지 않았어요."})
        review["sources"] += [{"label": "서울시 정비기본계획", "url": SEOUL_RENEWAL_URL},
                              {"label": "역세권 활성화 운영기준", "url": STATION_ACTIVATION_URL},
                              {"label": "역세권 장기전세 운영기준", "url": STATION_LONGLEASE_URL}]
    return review, (None if review["basisKind"] == seoul_reconstruction_far.BASIS and not far else comparison)


def weighted_site_stars(weight, balance):
    margin = 100 * balance
    if margin >= 80 * weight:
        return 5
    if margin >= 40 * weight:
        return 4
    if margin <= -80 * weight:
        return 1
    if margin <= -40 * weight:
        return 2
    return 3


def reconstruction_headroom(current_far, target_far):
    return round(100 * (target_far - current_far) / current_far, 8)


def reconstruction_headroom_stars(headroom):
    return 1 + sum(headroom >= threshold for threshold in (10, 25, 50, 100))


def reconstruction_headroom_vote(headroom):
    points = reconstruction_headroom_stars(headroom)
    return 1 if points >= 4 else -1 if points <= 2 else 0


def site_assessment(observed, profile, entity, ordinary, restricted, *, comparison, require_cap=False,
                    scoped_plan=False):
    far = observed.get("floorAreaRatio")
    if not far:
        return None
    values = dict(observed)
    if profile.get("floorScope") != "all_residential_buildings":
        values.pop("maxFloors", None)
    area, households = values.get("landAreaSqm"), values.get("households")
    catalogue_count = number(entity.get("households"))
    if area and households and not profile.get("householdScopeDiffers") and catalogue_count in (None, households):
        values["landPerHome"] = area / households

    thresholds = comparison.get("thresholds", {})
    score_basis = (ordinary or {}).get("scoreBasis")
    target_far = ordinary["ordinaryFar"] if score_basis else None
    headroom = reconstruction_headroom(far, ordinary["ordinaryFar"]) if ordinary else None
    indicators = [
        (key, label, "%", *thresholds[key], weight, False)
        for key, label, weight in DENSITY_INDICATORS if key in thresholds
    ] + list(SUPPORTING_SITE_INDICATORS)
    comparable = bool(target_far or not require_cap and thresholds and observed.get("buildingCoverageRatio"))
    votes = []
    for key, label, unit, lower, upper, weight, higher_better in indicators:
        value = values.get(key)
        if value is None:
            continue
        band = -1 if value <= lower and value < upper else 1 if value >= upper and value > lower else 0
        votes.append({"key": key, "label": label, "value": round(value, 2), "unit": unit,
                      "weight": weight, "vote": band if higher_better else -band})
    if target_far:
        votes = [row for row in votes if row["key"] != "floorAreaRatio"]
        votes.insert(0, {"key": "reconstructionHeadroom", "label": "지금보다 늘릴 여유", "unit": "%",
                         "value": round(headroom, 2), "weight": DENSITY_INDICATORS[0][2],
                         "vote": reconstruction_headroom_vote(headroom)})
    weight_sum = sum(row["weight"] for row in votes)
    balance = sum(row["weight"] * row["vote"] for row in votes)
    stars = weighted_site_stars(weight_sum, balance) if comparable and weight_sum else None
    if target_far:
        stars = reconstruction_headroom_stars(headroom)
    coverage = values.get("buildingCoverageRatio")
    override = None
    cap_label = {"reconstruction_reference": "재건축 참고 기준", "approved_relief": "공식 완화 기준",
                 "approved_plan": "고시된 정비계획 기준", "published_project": "공식 정비사업 자료의 기준",
                 "site_notice": "단지별 고시 기준", "apartment_ordinance": "공동주택 조례 참고 기준",
                 "commercial_zoning_reference": "용도지역 조례 참고 기준",
                 "seoul_semi_industrial_scenario": "준공업지역 조건부 완화 기준",
                 "municipal_reconstruction_reference": "지역 정비사업 조례 참고 기준",
                 "municipal_plan_reference": "지역 정비기본계획 참고 기준",
                 "district_plan_reference": "지구단위계획 용적률 기준",
                 "special_renewal_standard": "특별정비 기준 용적률",
                 "national_residential_maximum": "법령상 최대 용적률",
                 "mixed_ordinary_upper_reference": "이 땅에서 가장 높은 조례 일반 기준",
                 seoul_reconstruction_far.BASIS: "예상 용적률"}.get(score_basis, "일반 기준")
    if restricted:
        stars, override = 1, "new_apartment_restricted"
        limit_reason = "현재 이 땅에는 새 아파트를 짓는 데 제한이 있어요."
    elif ordinary and far >= ordinary["ordinaryFar"]:
        stars, override = min(stars, 2) if comparable else None, "ordinary_far_reached"
        limit_reason = (f"현재 용적률 {far:g}%가 예상 용적률 {target_far:g}% 이상이에요. 이 예상값으로는 넓힐 면적이 없어요."
                        if score_basis == seoul_reconstruction_far.BASIS else
                        f"현재 용적률 {far:g}%는 {cap_label} {ordinary['ordinaryFar']:g}% 이상이라 더 넓게 짓기 어려워요.")
    elif ordinary and headroom < RECONSTRUCTION_MIN_HEADROOM:
        stars, override = min(stars, 2) if comparable else None, "small_ordinary_margin"
        limit_reason = f"현재 용적률은 {far:g}%, {cap_label}은 {ordinary['ordinaryFar']:g}%예요. 현재보다 {RECONSTRUCTION_MIN_HEADROOM}% 늘리기 어려워요."

    coverage_impact = ""
    coverage_row = next((row for row in votes if row["key"] == "buildingCoverageRatio"), None)
    if stars is not None and coverage_row and weight_sum > coverage_row["weight"] and not restricted:
        vote = coverage_row["vote"]
        lower, upper = thresholds["buildingCoverageRatio"]
        basis_label = (f"{comparison['region']} {comparison['count']:,}곳과 비교하면"
                       if comparison.get("coverageFallback") else "비슷한 단지와 비교하면")
        if vote == 1:
            band = f"낮은 편이에요. 낮은 기준은 {lower:g}%{' 미만' if lower == upper else ' 이하'}예요."
        elif vote == -1:
            band = f"높은 편이에요. 높은 기준은 {upper:g}%{' 초과' if lower == upper else ' 이상'}이에요."
        else:
            band = (f"보통이에요. 낮은 기준 {lower:g}%와 높은 기준 {upper:g}% 사이예요."
                    if lower != upper else f"보통이에요. 비교 기준값 {lower:g}%와 같아요.")
        coverage_impact = f"{basis_label} 건폐율 {coverage_row['value']:g}%는 {band}"
    indicator_votes = {row["key"]: row["vote"] for row in votes}
    far_vote = indicator_votes.get("floorAreaRatio")
    coverage_vote = indicator_votes.get("buildingCoverageRatio")
    coverage_text = "건폐율 자료는 아직 없어요."
    if coverage is not None:
        coverage_text = f"건폐율은 {coverage:g}%예요."
    if override:
        if restricted:
            limit_reason += f" 현재 용적률은 {far:g}%예요."
        explanation = f"{limit_reason} {coverage_text}"
        if coverage is not None:
            explanation += f" 건물이 전체 땅의 {coverage:g}%를 차지해요."
    elif not comparable:
        missing_cap = require_cap and not ordinary and not scoped_plan
        problem = (
            "기존 건물의 용적률 산정 면적을 확인해야 고시의 건축 면적과 비교할 수 있어요." if scoped_plan
            else "" if missing_cap
            else "건폐율 자료가 없어요." if coverage is None
            else f"비슷한 단지가 {PEER_MINIMUM}곳은 있어야 비교할 수 있어요." if comparison
            else "지역·연식·세대수를 맞춰 비교할 자료가 부족해요."
        )
        title = ("이 단지에 적용할 용적률 기준이 확인되지 않아 재건축 별점을 매기기 어려워요."
                 if missing_cap
                 else "고시 용적률은 확인했어요. 기존 건물 면적을 확인해야 해요." if scoped_plan
                 else "비교할 자료가 부족해 재건축 건축 여력 별점은 매기기 어려워요.")
        facts = f"현재 용적률은 {far:g}%예요."
        if coverage is not None:
            facts += f" {coverage_text}"
        return {"version": "site-density-v2", "stars": None, "grade": None, "override": None,
                "indicators": votes, "title": title,
                "headline": " ".join(filter(None, (title, problem, facts))),
                "peerComparison": comparison}
    elif target_far:
        explanation = f"현재 용적률은 {far:g}%예요. {coverage_text}"
        if coverage_vote is not None:
            level = {1: "낮은 편", 0: "보통", -1: "높은 편"}[coverage_vote]
            explanation += f" 건폐율은 비슷한 단지 사이에서 {level}이에요."
    elif far_vote == coverage_vote == 0:
        explanation = (
            f"용적률 {far:g}%로, 기존 집만큼 다시 지을 때 필요한 전체 면적이 비슷한 단지들 사이에서 보통이에요. "
            f"건폐율 {coverage:g}%도 보통 수준이에요. 건물이 전체 땅의 {coverage:g}%를 차지해요."
        )
    else:
        far_reason = {
            1: "기존 집만큼 다시 지을 때 필요한 전체 면적이 적은 편이에요.",
            0: "기존 집만큼 다시 지을 때 필요한 전체 면적은 비슷한 단지들 사이에서 보통이에요.",
            -1: "기존 집만큼 다시 지을 때 필요한 전체 면적이 큰 편이에요.",
        }[far_vote]
        coverage_reason = {
            1: "건물이 덮은 땅이 적어 새 건물 배치를 짤 때 유리한 조건이에요.",
            0: "건물이 땅을 덮는 비율은 비슷한 단지들 사이에서 보통이에요.",
            -1: "건물이 덮은 땅이 많아 현재 배치에 남는 공간이 적어요.",
            None: "",
        }[coverage_vote]
        explanation = f"용적률은 {far:g}%예요. {far_reason} {coverage_text}"
        if coverage_reason:
            explanation += f" {coverage_reason}"
        if coverage_vote and far_vote == -coverage_vote:
            explanation += " 두 조건 중에서는 다시 지어야 할 전체 면적을 평가에 더 크게 반영했어요."
    if not override and far_vote == coverage_vote == 0:
        supporting_reasons = {
            "landPerHome": {1: "집 한 채당 땅은 넓은 편이에요.", -1: "집 한 채당 땅은 좁은 편이에요."},
            "maxFloors": {1: "가장 높은 동도 비교적 낮아요.", -1: "가장 높은 동은 비교적 높아요."},
        }
        for key, reasons in supporting_reasons.items():
            if indicator_votes.get(key):
                explanation += f" {reasons[indicator_votes[key]]}"
    grade = "limited" if override or stars <= 2 else "favorable" if stars >= 4 else "typical"
    grade_text = {"favorable": "좋은 편이에요", "limited": "불리한 편이에요", "typical": "보통이에요"}[grade]
    basis = "현행 건축 기준으로 보면" if override else "비슷한 단지와 비교하면"
    if score_basis == "reconstruction_reference":
        basis = f"{ordinary['ordinaryFar']:g}%를 참고하면"
    elif score_basis == "mixed_ordinary_upper_reference":
        basis = "현행 일반 기준으로 보면"
    elif score_basis == "apartment_ordinance":
        basis = f"공동주택 조례의 {target_far:g}%를 참고하면"
    elif score_basis == "seoul_semi_industrial_scenario":
        basis = f"용적률 {target_far:g}%까지 완화되는 경우를 가정하면"
    elif score_basis == "municipal_reconstruction_reference":
        basis = f"지역 정비사업 조례의 {target_far:g}%를 참고하면"
    elif score_basis == "special_renewal_standard":
        basis = f"특별정비 기준 용적률 {target_far:g}%를 가정하면"
    elif score_basis == "municipal_plan_reference":
        basis = f"지역 기본계획의 {target_far:g}%를 참고하면"
    elif score_basis == "commercial_zoning_reference":
        basis = f"용도지역 조례의 {target_far:g}%를 참고하면"
    elif score_basis == "district_plan_reference":
        basis = f"지구단위계획의 용적률 기준 {target_far:g}%로 보면"
    elif score_basis == seoul_reconstruction_far.BASIS:
        basis = f"예상 용적률 {target_far:g}%를 기준으로 보면"
    elif target_far:
        basis = f"공식 용적률 {target_far:g}%를 적용하면"
    title = f"재건축 건축 여력은 {basis} {grade_text}."
    density_criteria = [
        {"label": label, "ranges": (
            f"좋음 {lower:g}% 이하 · 보통 {lower:g}% 초과~{upper:g}% 미만 · 불리 {upper:g}% 이상"
            if lower != upper else f"좋음 {lower:g}% 미만 · 보통 {lower:g}% · 불리 {upper:g}% 초과"
        )}
        for key, label, _, lower, upper, _, _ in indicators if key in thresholds
    ]
    score_reason = ""
    if target_far and stars and not restricted:
        score_reason = (f"현재 면적 대비 연면적 증가율은 {headroom:.1f}%로, 재건축 별점은 {stars}점이에요."
                        if headroom >= 0 else f"비교 기준이 현재 용적률보다 낮아 연면적을 더 늘릴 여력이 없어요. 재건축 별점은 {stars}점이에요.")
    elif not override and far_vote == coverage_vote == 0:
        score_reason = "용적률과 건폐율이 둘 다 보통이라 두 항목에서 점수가 오르거나 내리지 않아요."
        score_reason += (
            " 다른 조건까지 반영해도 보통이라 5점 만점에 3점이에요."
            if balance else " 전체 점수도 5점 만점에 3점이에요."
        )
    elif not override and stars == 3:
        score_reason = "좋은 조건은 점수를 올리고 불리한 조건은 내려요. 모두 합친 결과는 보통이라 5점 만점에 3점이에요."
    return {"version": "site-density-v2", "grade": grade, "stars": stars, "override": override,
            "indicators": votes, "title": title, "headline": f"{title} {explanation}",
            "peerComparison": comparison, "densityCriteria": density_criteria, "scoreReason": score_reason,
            "scoreBasis": score_basis, "targetFar": target_far, "coverageImpact": coverage_impact}


@lru_cache(maxsize=2)
def _remodeling_evidence_snapshot(token):
    if token is None:
        return {}
    try:
        with gzip.open(REMODELING_EVIDENCE_PATH, "rt", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return {}
    return data if data.get("version") == "remodeling-site-v1" else {}


def _remodeling_evidence(entity, day):
    if entity.get("aggregate") or entity.get("sectionIdentity"):
        return {}
    key = renewal_ratio_supplement.identity_key(entity)
    if not key and entity.get("apartmentId") and all(entity.get(field) for field in ("province", "district", "legalDong")):
        key = ("id", str(entity["apartmentId"]), *(str(entity.get(field) or "").strip()
               for field in renewal_ratio_supplement.ADDRESS_FIELDS))
    snapshot = _remodeling_evidence_snapshot(stamp(REMODELING_EVIDENCE_PATH))
    if not key or not fresh(snapshot.get("asOf"), day):
        return {}
    return snapshot["records"].get("\x1f".join(key), {})


def remodeling_site_assessment(observed, profile, age_met, legal_current, *, evidence=None, coverage_evidence=None):
    evidence = evidence or {}
    floor = number(observed.get("maxFloors")) if profile.get("floorScope") == "all_residential_buildings" else None
    floor_evidence = evidence.get("floor") or {}
    if floor and floor.is_integer() and floor <= 200:
        floor_evidence = {"value": int(floor), "sourceUrl": profile.get("floorSourceUrl"),
                          "method": "건축물대장 주거동 대조"}
    else:
        floor = number(floor_evidence.get("value"))
        if not floor or not floor.is_integer() or floor > 200 or floor_evidence.get("sourceUrl") not in REMODELING_FLOOR_SOURCES:
            floor, floor_evidence = None, {}
    coverage = number(observed.get("buildingCoverageRatio"))
    collected_coverage = evidence.get("coverage") or {}
    if (not coverage_evidence or coverage_evidence.get("estimated") is True) and collected_coverage:
        collected = number(collected_coverage.get("value"))
        if (collected and collected <= 100 and collected_coverage.get("sourceUrls")
                and (not coverage or coverage_evidence and (not collected_coverage.get("estimated")
                     or not coverage_evidence.get("sourceUrls")))):
            coverage, coverage_evidence = collected, collected_coverage
    coverage_evidence = ({**(coverage_evidence or {}), "value": coverage,
                          "estimated": bool((coverage_evidence or {}).get("estimated"))}
                         if coverage and coverage <= 100 else {})
    coverage = coverage_evidence.get("value")
    buildings = profile.get("residentialBuildingFloors") if profile.get("floorScope") == "all_residential_buildings" else None
    return {**remodeling_assessment.potential(floor, coverage, buildings, legal_current=legal_current),
            "ageStatus": "met" if age_met else "not_yet" if age_met is False else "unknown",
            "highestResidentialFloors": floor_evidence or None, "buildingCoverage": coverage_evidence or None}


def evaluate(entity, model, legacy=None, *, day=None, data=None, global_source_issue=None):
    day = day or dt.date.today()
    data = dataset() if data is None else data
    identity = {k: str(entity.get(k) or "") for k in IDENTITY_KEYS}
    legacy = legacy or {}
    profile = model.get("profile") or {}
    observed, issues = _facts(model)
    subject_fields = ("name", "province", "district", "legalDong", "jibun", "address")
    subject = {k: str(entity.get(k) or "") for k in subject_fields}
    approval = catalogue_approvals.lookup(entity) if not entity.get("apartmentId") else None
    if approval and entity.get("approvedAt") not in (None, "", approval["approvedAt"]):
        approval = None
    remodeling_evidence = _remodeling_evidence(entity, day)
    approved_at = entity.get("approvedAt") or (approval or {}).get("approvedAt") or remodeling_evidence.get("approvedAt")
    age_review = remodeling_age.review({**entity, "approvedAt": approved_at}, day=day)
    age_range = age_review.get("yearsSinceApprovalRange")
    sources = list(SOURCES)
    reasons, missing, criteria = [], [], []
    outcome, preferred = "needs_comparison", None
    headline = "재건축 건축 여력은 아직 판단하기 어려워요. 단지 전체의 용적률을 확인할 자료가 부족해요."
    scope = "current_rules_screening"
    valid_identity = _same(model.get("identity") or {}, entity) and str(model.get("apartmentId")) == identity["apartmentId"]
    # A register can cover several complexes on one lot. Reject that register
    # while keeping facts independently bound to this catalogue entry.
    catalogue_only = (not identity["apartmentId"] and not model.get("apartmentId")
                      and model.get("status") == "identity_unverified" and bool(subject["name"]) and not entity.get("aggregate")
                      and isinstance(model.get("identity"), dict)
                      and all(str(model["identity"].get(k) or "") == identity[k] for k in IDENTITY_KEYS))
    register_issue = model.get("status") == "identity_unverified" and (valid_identity or catalogue_only)
    source_state = global_source_issue
    if not source_state and not (valid_identity or catalogue_only):
        source_state = "identity_unverified"
    if not source_state and model.get("status") in BAD and not register_issue:
        source_state = model["status"]
    source_failed = bool(source_state)
    if source_failed:
        observed = {}
    reference = _reference(entity, model if valid_identity else {}, data, day) if not source_failed else {}
    recovered = recover_missing_ratios(entity, model, reference, day) if not source_failed else {}
    current_far_fact = model.get('currentFloorAreaRatio')
    if current_far_fact is not None:
        recovered.pop('floorAreaRatio', None)
        observed.pop('floorAreaRatio', None)
        if current_far_fact['status'] == 'confirmed' and current_far_fact['scope'] == 'whole_registered_site' and not source_failed:
            observed['floorAreaRatio'] = current_far_fact['value']
            sources.append({'label': current_far_fact['sourceLabel'], 'url': current_far_fact['sourceUrl']})
    for field, proof in recovered.items():
        if not observed.get(field):
            observed[field] = proof["value"]
            for url in proof["sourceUrls"]:
                sources.append({"label": "면적 계산 원본", "url": url})
    names, proposed = renewal_zoning_policy.zone_parts(reference.get("zoneNames") or reference.get("zoneName"))
    mixed = len(names) > 1
    whole = bool(observed and reference and (
        _whole_site(entity, profile, reference, data, day)
        or mixed and _verified_single_parcel(entity, profile, reference, day)))
    ordinance_rows, ordinance = _ordinary(entity, reference, names, data, day)
    if ordinance:
        sources.append({"label": "해당 지역 도시·군계획 조례", "url": ordinance["documentUrl"]})
    if reference:
        sources.append({"label": "이 단지 필지의 토지이용계획", "url": reference["sourceUrl"]})
        if reference.get("registerSourceUrl"):
            sources.append({"label": "대표 필지를 확인한 건축물대장", "url": reference["registerSourceUrl"]})
    if not source_failed:
        confirmed_ratios = [
            label for field, label in (("floorAreaRatio", "용적률"), ("buildingCoverageRatio", "건폐율"))
            if observed.get(field) and (profile.get("fieldSources", {}).get(field) or {}).get("kind")
            == "registered_attribute_confirmation"
        ]
        if confirmed_ratios:
            reasons.append({"label": "공식 대장 대조",
                            "text": f"{'·'.join(confirmed_ratios)}은 두 공식 대장의 기재값이 일치해 표시했어요."})
        if (profile.get("areaIntegrity") or {}).get("status") == "unresolved":
            reasons.append({"label": "면적 확인", "text": "대지·연면적은 계산에서 제외했어요. 대장에 적힌 면적과 비율이 서로 맞지 않아요."})
    if observed and _source(profile.get("sourceUrl")):
        sources.append({"label": "건축물대장", "url": profile["sourceUrl"]})
    age_met = None
    region_age = data.get("remodelingAgeRules", {}).get(entity.get("province"), {})
    if age_range and not source_failed:
        ages = str(age_range[0]) if age_range[0] == age_range[1] else f"{age_range[0]}~{age_range[1]}"
        reasons.append({"label": "연식", "text": f"사용승인일은 {approved_at}이고, 준공 후 {ages}년이 지났어요."})
        if approval:
            sources.append({"label": "공동주택관리정보시스템 사용승인일", "url": approval["sourceUrl"]})
        elif register_issue:
            sources.append({"label": "한국부동산원 단지 목록", "url": "https://www.data.go.kr/data/15106861/fileData.do"})
        if fresh(region_age.get("checkedAt"), day) and region_age.get("thresholdYears") == 15:
            age_met = True if age_range[0] >= 15 else False if age_range[1] < 15 else None
            sources.append({"label": "지역 리모델링 연한 조례", "url": region_age["sourceUrl"]})
        elif age_range[0] >= 20:
            age_met = True
        elif age_range[1] < 15:
            age_met = False
    far = observed.get("floorAreaRatio")
    coverage = observed.get("buildingCoverageRatio")
    density = " · ".join(x for x in (f"용적률 {far:g}%" if far else "용적률 미확인",
                                    f"건폐율 {coverage:g}%" if coverage else "건폐율 미확인"))
    reasons.append({"label": "현재 건물", "text": density + ". 건축물대장에 기록된 현재 비율이에요."})
    if observed.get("households"):
        size = f"대장 {observed['households']:,.0f}세대"
        if observed.get("mainBuildingCount"):
            size += f" · 주건축물 {observed['mainBuildingCount']:g}개"
        if observed.get("residentialBuildingCount"):
            size += f"(주거동 {observed['residentialBuildingCount']:g}개)"
        if observed.get("maxFloors"):
            size += f" · 최고 {observed['maxFloors']:g}층"
        reasons.append({"label": "규모·층수", "text": size + ". 주민 동의 난이도나 공사비로 환산하지 않았어요."})
    if not observed:
        missing.append({"code": "whole_building_record", "text": "같은 단지 전체의 용적률·건폐율과 건물 자료가 필요해요."})
    if not age_range:
        missing.append({"code": "approval_date", "text": "사용승인일을 확인하지 못했어요."})
    if not reference:
        missing.append({"code": "parcel_zoning", "text": "주소가 맞는 필지의 용도지역 자료가 필요해요."})
    elif not whole:
        missing.append({"code": "whole_site_zoning", "text": "대표 필지와 단지 전체 땅의 범위가 같은지는 확인되지 않았어요."})
    if mixed:
        missing.append({"code": "mixed_zone_areas", "text": "대표 필지에서 용도지역이 나뉘어요. 전체 대지의 적용 기준은 단지별 정비계획에서 확인해요."})
    if proposed:
        missing.append({"code": "proposed_zone", "text": "입안·예정 표기가 있어 현재 확정된 용도지역을 따로 확인해야 해요."})
    district_plan = reference.get("districtPlanName") or ", ".join(reference.get("districtPlans") or [])
    if district_plan:
        missing.append({"code": "district_plan_envelope", "text": f"{district_plan}: 이 단지에 정해진 용적률·건폐율·높이를 추가로 확인해야 해요."})
    if names and not ordinance_rows:
        missing.append({"code": "municipal_clause", "text": "이 용도지역에 적용되는 현행 지역 조례 수치를 확인하지 못했어요."})
    for issue in issues:
        field = issue.get("field")
        label = {"floorAreaRatio": "용적률", "buildingCoverageRatio": "건폐율"}.get(field)
        reported, calculated = number(issue.get("reportedValue")), number(issue.get("calculatedValue"))
        if label and reported is not None and calculated is not None:
            text = f"대장에 적힌 {label} {reported:g}%와 면적으로 계산한 {calculated:g}%가 달라 평가에서 제외했어요."
        else:
            text = f"대장 수치가 충돌해 {label or '해당'} 값을 비교에서 제외했어요."
        missing.append({"code": "conflicting_" + str(field), "text": text})
    legal = data.get("nationalRules") or {}
    legal_current = (fresh(legal.get("checkedAt"), day) and legal.get("validFrom", "9999") <= day.isoformat()
                     <= legal.get("validThrough", "0000"))
    known_age = age_range and not source_failed
    ordinary_age = data.get("reconstructionAgeRules", {}).get(entity.get("province"), {})
    reconstruct_age = "unknown"
    if known_age:
        if age_range[0] >= 30:
            reconstruct_age = "age_range_met"
        elif age_range[1] < 20:
            reconstruct_age = "before_ordinary_age_range"
        elif (ordinary_age.get("thresholdYears") == 30 and fresh(ordinary_age.get("checkedAt"), day)
              and age_range[1] < 30):
            reconstruct_age = "before_local_age"
            sources.append({"label": "지역 재건축 노후연한 조례", "url": ordinary_age["sourceUrl"]})
    criterion = lambda key, label, status, text, rule_ids: {"key": key, "label": label, "status": status,
                                                           "text": text, "ruleIds": rule_ids}
    criteria.append(criterion("reconstruction_age", "재건축 일반 연한", reconstruct_age,
        "30년 이상으로 일반 노후연한 범위는 지났어요. 재건축진단·정비계획은 별도예요." if reconstruct_age == "age_range_met" else
        "일반 노후연한 기준 전이에요. 안전상 긴급 정비 등 예외 사유는 따로 봐야 해요." if reconstruct_age in ("before_ordinary_age_range", "before_local_age") else
        "사용승인일과 해당 지역의 노후연한 조례를 더 확인해야 해요.", ["urban_renewal_decree_2"]))
    criteria.append(criterion("remodeling_age", "증축형 리모델링 연한",
        "met" if age_met else "not_yet" if age_met is False else "unknown",
        "연한 조건은 지났어요. 구조 안전과 증축 설계가 확인된 것은 아니에요." if age_met else
        "아직 법정 연한 전이에요. 일반 수선·대수선은 별도예요." if age_met is False else
        "이 지역의 적용 연한 또는 사용승인일을 더 확인해야 해요.", ["housing_2_25"]))
    # 15% is a statutory maximum, not designed capacity or general-sale units.
    hh = observed.get("households")
    if profile.get("householdScopeDiffers") or hh and number(entity.get("households")) and hh != number(entity["households"]):
        hh = None
        missing.append({"code": "household_scope", "text": "목록과 대장의 세대수 범위가 달라 추가 세대수 한도를 계산하지 않았어요."})
    units = {"percentage": 15 if legal_current else None, "existingHouseholds": hh,
             "maximumAdditionalHouseholds": math.floor(hh * 15 / 100) if hh and legal_current else None,
             "kind": "statutory_upper_bound", "designedCapacity": False, "generalSaleUnits": None,
             "sourceUrl": HOUSING, "asOf": day.isoformat()}
    if legal_current:
        text = "세대수 증가형은 기존 세대수의 15% 이내예요. 실제 늘릴 세대수와 일반분양 물량은 아니에요."
        if units["maximumAdditionalHouseholds"] is not None:
            text = f"대장 {hh:,.0f}세대 기준 법상 최대 {units['maximumAdditionalHouseholds']:,}세대 증가 한도예요. 설계로 확보한 물량은 아니에요."
        criteria.append(criterion("remodeling_units", "리모델링 세대수 한도", "statutory_limit", text, ["housing_2_25"]))
        criteria.append(criterion("remodeling_extension", "전용면적 증축", "conditional",
            "세대별 전용면적은 원칙적으로 30%, 85㎡ 미만은 40% 이내예요. 공용면적은 별도이며 용적률에 1.4를 곱하지 않아요.", ["housing_2_25"]))
    else:
        missing.append({"code": "national_rule_review", "text": "법령 검토 유효기간이 지나 증축 한도 수치를 다시 확인해야 해요."})
    criteria.append(criterion("structural_safety", "증축 안전진단", "not_verified",
        "증축형 리모델링은 안전진단과 설계 검토가 필요해요. 현재 층수만으로 올릴 수 있는 층수를 정하지 않았어요.", ["housing_68"]))
    # Current-use restrictions are separate from density. A proposal to rezone
    # can change the answer; it is never treated as an already approved route.
    one_zone = (len(names) == 1 and not proposed
                and parcel_zone_boundary.compare(reference.get("pnu"), names, day)["status"] != "source_difference")
    restricted = one_zone and names[0] == "제1종일반주거지역" and legal_current
    use_text = "현재 1종 일반주거지역의 일반 규정은 아파트 신축을 허용하지 않아요. 새 아파트 재건축은 용도지역·계획 변경이나 별도 특례 검토가 필요해요."
    if restricted:
        criteria.append(criterion("new_apartment_use", "새 아파트 허용 용도", "restricted_current_zone", use_text,
                                   ["planning_decree_annex4"]))
    elif names:
        criteria.append(criterion("new_apartment_use", "새 아파트 허용 용도", "needs_site_review",
            "현재 용도지역에서의 주택 허용 용도와 높이·일조·배치 조건은 단지 계획으로 함께 봐야 해요.", ["planning_decree_71"]))
    for row in ordinance_rows:
        label = "공동주택 일반 용적률" if row.get("apartmentFar") else "용도지역 일반 용적률"
        value = row.get("apartmentFar") or row.get("generalFar")
        bits = [row["zoneName"]]
        if value:
            bits.append(f"{label} {value:g}%")
        if row.get("coverage"):
            bits.append(f"일반 건폐율 {row['coverage']:g}%")
        criteria.append(criterion("municipal_" + row["zoneName"], "지역 조례 기준", "reference",
            " · ".join(bits) + ". 지구단위계획·건물 용도별 예외·정비계획에 따라 달라질 수 있어요.", ["municipal_ordinance"]))
    arithmetic = None
    # An ordinary ceiling arithmetic is displayed only for one complete site,
    # without a district plan. It is still not a structural or financial envelope.
    if (whole and one_zone and not district_plan and far and ordinance_rows
            and ordinance_rows[0].get("apartmentFar") and legal_current):
        cap = ordinance_rows[0]["apartmentFar"]
        arithmetic = {"kind": "same_site_ordinary_rule_reference", "currentFar": far,
                      "ordinaryFar": cap, "differencePp": round(cap - far, 2),
                      "currentCoverage": coverage, "ordinaryCoverage": ordinance_rows[0].get("coverage"),
                      "coverageDifferencePp": round(ordinance_rows[0]["coverage"] - coverage, 2) if coverage and ordinance_rows[0].get("coverage") else None,
                      "siteZoningVerified": True, "approvedCapacity": False,
                      "additionalFloorAreaSqm": None, "sourceUrl": ordinance["documentUrl"]}
        relation = f"{abs(cap-far):g}%p " + ("낮아요" if far < cap else "높아요") if cap != far else "같아요"
        reasons.append({"label": "같은 땅의 일반 기준 비교", "text": f"현재 용적률 {far:g}%, 공동주택 일반 기준 {cap:g}%로 현재가 기준보다 {relation}. 실제 추가 연면적으로 계산하지 않았어요." if cap != far else
                        f"현재 용적률 {far:g}%와 공동주택 일반 기준 {cap:g}%가 같아요. 실제 추가 연면적으로 계산하지 않았어요."})
        if coverage and arithmetic["ordinaryCoverage"]:
            reasons.append({"label": "건물이 차지하는 땅", "text": f"현재 건폐율 {coverage:g}%, 일반 기준 {arithmetic['ordinaryCoverage']:g}%예요. 이 차이만큼 옆으로 넓힐 수 있다는 뜻은 아니에요. 주차장·건물 사이 거리·안전 기준을 설계로 확인해야 해요."})
    own_projects = (legacy.get("comparison") or {}).get("officialProjects") or []
    own_kind = (legacy.get("routeDecision") or {}).get("method")
    official = (legacy.get("rating") or {}).get("status") == "official_project" and bool(own_projects)
    if catalogue_only or source_failed:
        own_projects, official = [], False
    if source_failed:
        outcome = "source_unavailable"
        headline = ("재건축 건축 여력 판단에 필요한 자료를 불러오고 있어요." if source_state == "loading" else
                    "재건축 건축 여력을 판단할 수 없어요. 받은 자료가 이 단지의 것인지 확인되지 않았어요." if source_state == "identity_unverified" else
                    "재건축 건축 여력을 판단할 최신 자료를 불러오지 못했어요.")
    elif official:
        outcome = "official_project"
        word = "리모델링" if own_kind == "remodeling" else "재건축" if own_kind == "reconstruction" else "정비사업"
        headline = f"재건축 건축 여력은 아직 판단하기 어려워요. 공식 자료에서 확인한 현재 사업은 {word}이에요."
        reasons.insert(0, {"label": "현재 공식 사업", "text": " · ".join(str(p.get('label') or '') + ' / ' + str(p.get('stage') or '') for p in own_projects)})
        for project in own_projects:
            if _source(project.get("sourceUrl")):
                sources.append({"label": "현재 공식 사업", "url": project["sourceUrl"]})
    elif known_age and age_range[1] < 15:
        outcome = "maintenance_now"
        elapsed = str(age_range[0]) if age_range[0] == age_range[1] else f"{age_range[0]}~{age_range[1]}"
        headline = "재건축 건축 여력을 따지기엔 일러요. " + ("올해 준공해" if elapsed == "0" else f"준공 후 {elapsed}년으로") + " 지금은 유지·보수가 먼저예요."
    elif register_issue and catalogue_only and not known_age and entity.get("status") in ("입주예정", "분양권"):
        month = str(entity.get("plannedMoveInMonth") or "")
        future = re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month) and month > day.strftime("%Y-%m")
        outcome = "planned_housing" if future else "approval_unconfirmed"
        scope = "housing_supply_record"
        headline = (f"재건축 건축 여력을 따지기엔 일러요. {month[:4]}년 {int(month[5:])}월 입주 예정이에요."
                    if future else "재건축 건축 여력은 아직 판단하기 어려워요. 분양 기록만 있어 재건축·리모델링 연한도 확인되지 않았어요.")
        if not future and re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
            reasons.append({"label": "공급 당시 일정", "text": f"입주 예정은 {month[:4]}년 {int(month[5:])}월이었어요. 실제 사용승인일은 확인되지 않았어요."})
    elif register_issue and catalogue_only and entity.get("renewalSections"):
        members = entity["renewalSections"]
        outcome, scope = "separate_complexes", "catalogue_sections"
        headline = f"재건축 건축 여력은 단지별로 따로 봐야 해요. 이 이름에는 개별 단지 {len(members)}곳이 있어요."
        for member in members:
            lot = " ".join(str(member.get(k) or "") for k in ("district", "legalDong", "jibun"))
            approved = member.get("approvedAt")
            age = remodeling_age.review(member, day=day)
            bounds = age.get("yearsSinceApprovalRange")
            if legal_current and bounds and bounds[0] >= 30 and age.get("ageConditionMet"):
                note = "두 방식 모두 일반 연한 충족"
            elif legal_current and age.get("ageConditionMet"):
                note = "증축형 리모델링 연한 충족"
            elif legal_current and age.get("ageConditionMet") is False and bounds and bounds[1] < 15:
                note = "두 방식 모두 일반 연한 전"
            else:
                note = "적용 연한 미확인"
            detail = lot + (" · 사용승인 " + approved if approved else " · 사용승인일 미확인")
            reasons.append({"label": member["name"], "text": detail + " · " + note})
    elif register_issue and catalogue_only and not known_age:
        outcome, scope = "search_name_only", "catalogue_lookup"
        headline = "재건축 건축 여력을 판단할 단지가 특정되지 않았어요. 같은 이름의 단지를 구분할 주소가 필요해요."
    elif restricted and observed and age_met and whole:
        outcome, preferred = "reuse_under_current_rules", "remodeling"
        headline = "재건축 건축 여력은 아직 판단하기 어려워요. 이 땅은 아파트 신축이 제한돼 리모델링부터 검토할 수 있어요."
        scope = "existing_building_reuse_current_zone"
        reasons.insert(0, {"label": "비교 결론의 이유", "text": use_text + " 기존 건물을 살리는 방안과 구역·용도지역을 바꾸는 재건축안은 다른 조건이에요."})
    elif arithmetic and far >= arithmetic["ordinaryFar"] and age_met and observed:
        outcome, preferred = "reuse_under_current_rules", "remodeling"
        headline = f"재건축 건축 여력은 아직 판단하기 어려워요. 현재 용적률 {far:g}%가 일반 기준 {arithmetic['ordinaryFar']:g}% 이상이라 이 기준으로는 더 넓게 짓기 어려워요."
        scope = "existing_building_reuse_ordinary_unchanged_rules"
        reasons.insert(0, {"label": "비교 결론의 이유", "text": "현행 일반 기준으로 철거 후 새로 지으면 면적 증가를 전제하기 어려워요. 별도 완화·용도지역 변경을 받는 재건축안은 다시 비교해야 해요. 증축형 리모델링 승인 가능성이 확인된 것은 아니에요."})
    elif restricted:
        outcome = "conditional_use_restriction"
        headline = "재건축 건축 여력은 아직 판단하기 어려워요. 대표 필지의 신축 제한이 단지 전체에도 적용되는지 확인되지 않았어요."
    elif district_plan and observed:
        outcome = "needs_site_plan"
        headline = "재건축 건축 여력은 아직 판단하기 어려워요. 이 단지의 건축 계획에서 허용하는 면적과 높이가 확인되지 않았어요."
    elif mixed and observed:
        outcome = "needs_mixed_zone_scope"
        headline = "재건축 건축 여력은 아직 판단하기 어려워요. 건축 기준이 다른 땅이 섞여 있어 새로 지을 면적을 계산할 수 없어요."
    elif arithmetic and far < arithmetic["ordinaryFar"] and known_age and age_range[0] >= 30:
        outcome = "both_methods_need_design"
        headline = f"재건축 건축 여력은 아직 판단하기 어려워요. 현재 용적률 {far:g}%는 일반 기준 {arithmetic['ordinaryFar']:g}%보다 낮지만 실제 분양할 면적은 확인되지 않았어요."
        reasons.insert(0, {"label": "비교할 차이", "text": "재건축은 배치·층수를 새로 정하는 방안, 리모델링은 기존 건물을 살리는 방안이에요. 일반 기준과의 용적률 차이만으로 철거하는 쪽이 더 낫다고 판정하지 않았어요."})
    elif (register_issue or not observed or not reference) and age_met and known_age:
        scope = "approval_age_screening"
        if reconstruct_age in ("before_local_age", "before_ordinary_age_range"):
            outcome, preferred = "remodeling_age_first", "remodeling"
            headline = f"재건축 건축 여력은 단지 전체의 용적률이 확인되지 않아 평가하기 어려워요. 준공 후 {ages}년이라 일반 재건축은 이르고, 증축형 리모델링은 검토할 수 있어요."
        elif reconstruct_age == "age_range_met":
            outcome = "both_age_conditions_met"
            headline = f"재건축 건축 여력은 아직 판단하기 어려워요. 준공 후 {ages}년으로 재건축과 증축형 리모델링 모두 연한은 채웠어요."
        else:
            outcome = "remodeling_age_met"
            headline = f"재건축 건축 여력은 아직 판단하기 어려워요. 준공 후 {ages}년으로 증축형 리모델링 연한은 채웠어요."
    elif not observed or not reference or not known_age:
        outcome = "needs_source_data"
        headline = "재건축 건축 여력은 아직 판단하기 어려워요. 단지 전체에 어떤 건축 기준이 적용되는지 확인할 자료가 부족해요."
    else:
        outcome = "needs_comparative_design"
    scoring_observed = dict(observed)
    ratio_evidence = {
        field: {**row, "estimated": row["basis"] != "registered_site_area", "origin": "register_calculation",
                "method": {
                    "current_cadastral_area_estimate": "대장의 건물 면적을 현재 토지 면적으로 나눠 추정했어요",
                    "registered_ratio_area_estimate": "대장에 있는 다른 비율과 건물 면적으로 추정했어요",
                    "registered_site_area": "대장에 있는 건물 면적과 대지면적으로 계산했어요",
                }[row["basis"]]}
        for field, row in recovered.items()
    }
    if not source_failed:
        for field, evidence in renewal_ratio_supplement.for_entity(entity).items():
            if (field == 'floorAreaRatio' and current_far_fact is not None) or not fresh(evidence.get("checkedAt"), day):
                continue
            previous = ratio_evidence.get(field)
            if not scoring_observed.get(field) or previous and previous["estimated"] and not evidence["estimated"]:
                scoring_observed[field] = evidence["value"]
                ratio_evidence[field] = evidence
    estimate_fields = [field for field, row in ratio_evidence.items() if row["estimated"]]
    displayed_recovered = {field: row for field, row in recovered.items()
                           if ratio_evidence[field]["origin"] == "register_calculation"}
    comparison = density_peer_comparison({**entity, "approvedAt": approved_at}, profile) if scoring_observed.get("floorAreaRatio") else {}
    local_forecast = seoul_reconstruction_far.for_entity(entity) if source_failed else None
    capacity, scoring_cap = (None, None) if source_failed and not local_forecast else capacity_review(
        entity, {} if source_failed else model, scoring_observed, arithmetic,
        _reference(entity, {}, data, day) if local_forecast else reference, ordinance, ordinance_rows,
        one_zone=one_zone, district_plan=district_plan, day=day, whole_site=whole,
        estimated_far="floorAreaRatio" in estimate_fields)
    scoped_plan = (capacity or {}).get("basisKind") == "verified_mixed_zone_plan"
    if scoped_plan:
        missing = [row for row in missing if row["code"] != "district_plan_envelope"]
    if scoring_cap and scoring_cap["scoreBasis"] in ("site_notice", "district_plan_reference"):
        missing = [row for row in missing if row["code"] != "district_plan_envelope"]
    import redevelopment_planning
    physical = None if redevelopment_planning.enabled() else site_assessment(scoring_observed, profile, entity, scoring_cap, restricted and whole,
                               comparison=comparison, require_cap=True,
                               scoped_plan=scoped_plan)
    plan_area = (capacity or {}).get("areaComparison")
    if physical and plan_area and physical["stars"] is None:
        label = plan_area["planLabel"]
        change = plan_area["changePercent"]
        change_text = (f"약 {abs(change):g}% {'늘어요' if change > 0 else '줄어요'}"
                       if change else "같아요")
        estimate_text = "추정으로는 " if plan_area["currentEstimated"] else ""
        physical["title"] = f"고시의 {label}을 적용하면 건물 면적은 {estimate_text}{change_text}."
        physical["headline"] = physical["title"] + " 용적률에 들어가는 면적을 비교했어요."
    reference_peers = None
    if not source_failed and not entity.get("aggregate") and (
            not physical or physical["stars"] is None or physical.get("scoreBasis") == "mixed_ordinary_upper_reference"):
        reference_peers = reference_density_peers({**entity, "approvedAt": approved_at}, profile)
    if reference_peers:
        current_far = scoring_observed.get("floorAreaRatio")
        current_coverage = scoring_observed.get("buildingCoverageRatio")
        for key, current in (("floorAreaRatio", current_far), ("buildingCoverageRatio", current_coverage)):
            values = [peer[key] for peer in reference_peers["peers"]]
            middle = median(values)
            reference_peers[key] = {"median": middle, "differencePp": round(current - middle, 2) if current else None,
                                    "currentEstimated": key in estimate_fields}
        if physical and physical["stars"] is None and not plan_area and current_far:
            delta = reference_peers["floorAreaRatio"]["differencePp"]
            if delta:
                relation = f"{abs(delta):g}%p {'높아요' if delta > 0 else '낮아요'}"
            else:
                relation = "같아요"
            label = "추정한 현재 용적률" if "floorAreaRatio" in estimate_fields else "현재 용적률"
            physical["title"] = f"{label}은 참고 단지 {len(reference_peers['peers'])}곳의 중간값보다 {relation}."
            if not delta:
                physical["title"] = physical["title"].replace("중간값보다", "중간값과")
            physical["headline"] = physical["title"] + " 재건축에 적용할 용적률은 별도 확인이 필요해요."
    if physical:
        fields_used = {row["key"] for row in physical["indicators"]}
        physical["usesEstimatedRatios"] = physical["stars"] is not None and physical["override"] != "new_apartment_restricted" and (
            "floorAreaRatio" in estimate_fields and "reconstructionHeadroom" in fields_used
            or "buildingCoverageRatio" in estimate_fields and "buildingCoverageRatio" in fields_used
        )
        timing = {
            "maintenance_now": "지금은 유지·보수가 먼저예요.",
            "remodeling_age_first": "현재는 증축형 리모델링 연한만 채웠어요.",
            "needs_site_plan": "이 단지의 건축 계획에서 허용하는 면적과 높이는 아직 확인되지 않았어요.",
            "needs_mixed_zone_scope": "건축 기준이 다른 땅이 섞여 있어 실제 허용 면적은 아직 알 수 없어요.",
            "conditional_use_restriction": "대표 필지에는 신축 제한이 있어 단지 전체에 적용되는지 확인이 필요해요.",
        }
        headline = physical["headline"]
        sources.append({"label": "건축법 제55·56조 · 건폐율과 용적률", "url": "https://www.law.go.kr/LSW/lsLinkCommonInfo.do?chrClsCd=010202&lsJoLnkSeq=1028916489"})
        if (outcome in timing and not (scoped_plan and outcome in ("needs_site_plan", "needs_mixed_zone_scope"))
                and not (outcome == "needs_site_plan" and scoring_cap
                         and scoring_cap["scoreBasis"] in ("site_notice", "district_plan_reference"))):
            reasons.insert(0, {"label": "현재 적용 조건", "text": timing[outcome]})
        if outcome == "official_project":
            headline += f" 현재 {word} 사업이 진행 중이에요."
        metrics = physical["indicators"]
        detail = " · ".join(f"{r['label']} {r['value']:,g}{r['unit']}" for r in metrics)
        if observed.get("landAreaSqm"):
            detail += f" (단지 대지 {observed['landAreaSqm']:,.0f}㎡)"
        reasons.insert(0, {"label": "평가에 쓴 수치", "text": detail})
        criteria.append(criterion("site_density", "집픽의 땅·건물 평가 기준", "model",
            "같은 시·구에서 준공연도 차이 5년 이내, 세대수 차이 50% 이내인 단지를 찾아요. "
            "12곳보다 적으면 같은 시·도 전체로 넓혀요. 비교한 단지들의 용적률과 건폐율은 각각 낮은 쪽과 높은 쪽 25%를 경계로 나눠요. "
            "적용할 용적률이 있으면 재건축 별점은 연면적 증가율로 정해요. "
            "10% 미만은 1점, 10% 이상은 2점, 25% 이상은 3점, 50% 이상은 4점, 100% 이상은 5점이에요. "
            "단지별 공식값이 있으면 우선 반영하고, 용도지역 상한만 확인되면 참고 점수를 매겨요.", []))
    missing.extend([
        {"code": "comparative_design", "text": "동일한 목표 면적·세대수로 만든 재건축안과 리모델링안이 필요해요."},
        {"code": "structural_safety", "text": "기존 건물의 구조 안전과 증축 설계 자료가 필요해요."},
    ])
    reconstruct_text = use_text if restricted else (
        f"{district_plan}의 실제 용적률·건폐율·높이 결정값을 우선 적용해야 해요." if district_plan else
        "현재 용도지역의 일반 기준과 정비계획·완화 적용 조건을 나눠 검토해요. 배치·층수·규모를 새로 정하는 방식이에요.")
    remodel_text = "기존 건물을 살리는 방식이에요. 집을 넓히려면 안전진단·설계와 건축 기준 완화 검토가 별도로 필요해요."
    if age_met is False:
        remodel_text = "아직 증축형 리모델링의 연한 전이에요. 수선·설비 교체·대수선은 따로 검토할 수 있어요."
    if register_issue or scope == "approval_age_screening":
        if age_range:
            reconstruct_text = next(c["text"] for c in criteria if c["key"] == "reconstruction_age")
            remodel_text = next(c["text"] for c in criteria if c["key"] == "remodeling_age")
        else:
            reconstruct_text = "사용승인일이 확인되면 이 지역의 재건축 일반 연한과 비교해요."
            remodel_text = "사용승인일이 확인되면 증축형 리모델링 연한을 계산해요."
        if valid_identity and register_issue and not scoring_observed.get("floorAreaRatio"):
            reasons.append({"label": "건물 자료", "text": "이 단지 전체에 해당하는 대장을 특정하지 못해 용적률·건폐율은 평가에서 뺐어요."})
            if names:
                reasons.append({"label": "대표 필지", "text": "이 지번의 용도지역은 " + ", ".join(names) + "이에요. 단지 전체에 적용되는지는 별도 확인이 필요해요."})
        elif scope == "housing_supply_record":
            reasons.append({"label": "분양 자료", "text": "목록에 등록된 상태는 " + str(entity["status"]) + "예요. 입주 예정일과 실제 사용승인일은 다를 수 있어요."})
    # Only the supplemental remodeling scenario may use a matched private ratio.
    remodel_observed = scoring_observed
    remodel_coverage = ratio_evidence.get("buildingCoverageRatio") or {}
    fact = model.get("currentFloorAreaRatio") or {}
    if not source_failed and fact.get("scope") != "shared_registered_site":
        from private_ratio_reference import reference as private_reference, corroborated, reviewed_hogang
        matched = private_reference(entity, model, day, "coverage", fact)
        if (matched and matched["kind"] == "reference" and matched["sourceLabel"] == "호갱노노"
                and matched.get("scope") != "shared_member"
                and (corroborated(matched, entity) or reviewed_hogang(matched, entity) or
                     (fact.get("reason") not in ("register_conflict", "official_sources_disagree")
                      and (not scoring_observed.get("buildingCoverageRatio") or remodel_coverage.get("estimated"))))):
            remodel_observed = dict(scoring_observed, buildingCoverageRatio=matched["value"])
            remodel_coverage = dict(matched, method="단지 참고값")
    remodel_site = None if source_failed else remodeling_site_assessment(
        remodel_observed, profile, age_met, legal_current, evidence=remodeling_evidence,
        coverage_evidence=remodel_coverage)
    if remodel_site:
        floor_proof = remodel_site["highestResidentialFloors"] or {}
        floor_url = floor_proof.get("sourceUrl")
        if _source(floor_url):
            sources.append({"label": REMODELING_FLOOR_SOURCES.get(floor_url, "주거동 최고 층수"), "url": floor_url})
        coverage_proof = remodel_site["buildingCoverage"] or {}
        for url in coverage_proof.get("sourceUrls", []):
            if _source(url):
                sources.append({"label": "리모델링 건폐율 자료", "url": url})
    if remodel_site:
        if legal_current:
            sources.append({"label": "주택법 시행령 제13조 · 수직증축 요건", "url": VERTICAL_EXTENSION_RULE_URL})
        criteria.append(criterion("remodeling_site", "리모델링 잠재력", "model",
            "집픽은 두 점수 중 높은 쪽을 대표 점수로 써요. 수직증축 효율이 5·10·15·20%에 이를 때마다 "
            "1점에서 한 단계씩 올라요. 수평증축은 건폐율 15% 미만이 5점이고 15·20·25·30%에 이를 때마다 "
            "한 단계씩 내려가요. 실제 증축 여부는 동 배치, 구조안전성과 인허가 검토가 필요해요.", []))
    methods = [{"method": "reconstruction", "label": "재건축", "summary": reconstruct_text,
                "ageStatus": reconstruct_age, "permitStatus": "not_verified", "financialStatus": "not_assessed"},
               {"method": "remodeling", "label": "리모델링", "summary": remodel_text,
                "ageStatus": "met" if age_met else "not_yet" if age_met is False else "unknown",
                "unitLimit": units, "permitStatus": "not_verified", "financialStatus": "not_assessed"}]
    result = {"version": VERSION, "identity": identity, "checkedAt": day.isoformat(),
              "status": outcome, "sourceState": source_state, "headline": headline, "preferredMethod": preferred,
              "decisionScope": scope, "selectionType": "current_rules_investigation_order" if preferred else None,
              "recoveredRatios": displayed_recovered, "ratioEvidence": ratio_evidence, "siteAssessment": physical,
              "referenceDensityPeers": reference_peers,
              "remodelingAssessment": remodel_site, "observed": scoring_observed, "methods": methods, "criteria": criteria, "reasons": reasons,
              "missingEvidence": list({r['code']: r for r in missing}.values()),
              "parcel": {"pnu": reference.get("pnu"), "zones": names, "wholeSiteZoningVerified": whole,
                         "districtPlanName": district_plan, "scope": "verified_single_parcel_site" if whole else "representative_parcel"},
              "ordinanceReferences": ordinance_rows, "ordinaryComparison": arithmetic, "capacityReview": capacity,
              "officialProjects": own_projects, "sources": list({s["url"]: s for s in sources if _source(s.get("url"))}.values()),
              "limitation": LIMITATION, "approvalProbability": None, "financialWinner": None,
              "affectsOverallScore": False, "points": None, "ruleVersion": data.get("version")}
    if catalogue_only:
        result["catalogueSubject"] = subject
    if source_failed:
        result.update(reasons=[], criteria=[], methods=[{**m, "summary": "운영 원본을 불러오고 있어요." if source_state == "loading" else "다른 단지 자료는 제외했어요." if source_state == "identity_unverified" else "최신 원본 연결이 필요해요.", "ageStatus": "unknown", "unitLimit": None} for m in methods])
    result["fingerprint"] = hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return result
