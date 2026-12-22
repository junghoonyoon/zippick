"""Public, scoped inputs for statutory reconstruction gap review."""
import csv
from functools import lru_cache
import json
from pathlib import Path
import re

from redevelopment_planning import official_url
from renewal_regulatory_assessment import fresh, number, stamp
from renewal_zoning_policy import NATIONAL_RANGES

PATH = Path(__file__).resolve().parents[1] / "data/reconstruction_gap_evidence.json"
ZONING_PATH = PATH.with_name("reconstruction_gap_zoning.json")
CATALOGUE_PATH = PATH.with_name("korea_housing_complex_basic_20250918.csv")
CATALOGUE_SOURCE = "https://www.data.go.kr/data/15106861/fileData.do"
ARCHIVE_SOURCE = "https://www.hub.go.kr/portal/opn/lps/idx-lgcpt-pvsn-srvc-list.do?opnLgcptTaskSeCd=03"
SHARED_INPUTS_PATH = PATH.with_name("reconstruction_shared_site_sources.json")


@lru_cache(maxsize=2)
def zoning_records(revision):
    if revision:
        try:
            data = json.loads(ZONING_PATH.read_text())
            if data.get("version") == 1:
                return data.get("records", {})
        except (OSError, TypeError, ValueError):
            pass
    return {}


@lru_cache(maxsize=2)
def _read(revision):
    if revision:
        try:
            data = json.loads(PATH.read_text())
            if data.get("version") == 1:
                return data
        except (OSError, TypeError, ValueError):
            pass
    return {}


def reference_only_review(entity):
    """Keep audited display-only ratios out of preliminary ratings after a zoning refresh."""
    from redevelopment_planning import identity

    review = _read(stamp(PATH)).get("referenceOnlyReview") or {}
    site = (review.get("sites") or {}).get(str(entity.get("apartmentId") or ""))
    return bool(site and identity(entity) == site)


def audited_target_range(entity, day):
    if not reference_only_review(entity):
        return None
    from redevelopment_planning import date

    review = _read(stamp(PATH))["referenceOnlyReview"]
    as_of = date(review.get("asOf"))
    bounds = (review.get("targetRanges") or {}).get(str(entity.get("apartmentId") or ""), ())
    if not as_of or as_of > day or len(bounds) != 2:
        return None
    low, high = map(number, bounds)
    if not low or not high or not low < high <= 1800:
        return None
    return low, high, as_of


@lru_cache(maxsize=2)
def _shared_inputs(source_revision):
    if not source_revision:
        return {}
    try:
        data = json.loads(SHARED_INPUTS_PATH.read_text())
        if data.get("version") == 1:
            return data
    except (OSError, TypeError, ValueError):
        pass
    return {}


def archive_confirms_single_parcel(pnu, register_id, land, day):
    """Use an exact official October recap when the live row omits attached lots."""
    source = _shared_inputs(stamp(SHARED_INPUTS_PATH))
    proof = (source.get("singleParcelRecaps") or {}).get(pnu) or {}
    return (fresh(source.get("archiveAsOf"), day)
            and bool(re.fullmatch(r"[a-f0-9]{64}", (source.get("archiveSha256") or {}).get("recap") or ""))
            and bool(register_id) and proof.get("registerId") == str(register_id)
            and number(land) and proof.get("landAreaSqm") == land and proof.get("attachedParcelCount") == 0)


def mixed_density_archive(entity, pnu, day):
    from redevelopment_planning import identity

    source = _shared_inputs(stamp(SHARED_INPUTS_PATH))
    stamp_at = source.get("archiveAsOf")
    row = (source.get("mixedDensityArchive") or {}).get(str(entity.get("apartmentId"))) or {}
    if (not pnu or pnu != row.get("pnu") or row.get("identity") != identity(entity)
            or not fresh(stamp_at, day) or not row.get("registerId")
            or not re.fullmatch(r"[a-f0-9]{64}", (source.get("archiveSha256") or {}).get("recap") or "")
            or row.get("basis") not in ("archive_register_value", "archive_register_area", "archive_and_cadastre_scenario")
            or row.get("households") != entity.get("households") or not number(value := row.get("currentFar"))
            or not 20 <= value <= 1800):
        return None
    calculated = row.get("basis") == "archive_and_cadastre_scenario"
    sources = [{"url": ARCHIVE_SOURCE, "label": f"{stamp_at[:7]} 건축HUB 총괄표제부"}]
    if calculated:
        from urllib.parse import urlencode

        query = urlencode({"chk": 0, "isNoScr": "script", "mode": "search", "pnu": pnu, "selGbn": "umd"})
        sources.append({"url": f"https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?{query}", "label": "토지이음 대지면적"})
    return {"low": value, "high": value, "value": value, "quality": "estimated" if calculated else "reference",
            "label": "대장 면적으로 추정한 현재 용적률" if calculated else "건축HUB 공개본의 현재 용적률",
            "note": "대장의 용적률 산정 연면적을 토지이음의 대지면적으로 나눴어요." if calculated
                    else "같은 지번의 건축HUB 월별 공개본에서 확인했어요.",
            "sources": sources}


def scoped_register_far(profile, day):
    """Derive FAR from the two recorded areas of an already matched register."""
    land = number(profile.get("landAreaSqm"))
    floor = number(profile.get("floorAreaForRatioSqm"))
    if (land and floor and profile.get("scope") == "whole_registered_site"
            and profile.get("status") in ("ready", "partial")
            and not profile.get("householdScopeDiffers") and not profile.get("floorAreaRatio")
            and not any(issue.get("field") == "floorAreaRatio" for issue in profile.get("fieldIssues", []))
            and official_url(profile.get("sourceUrl")) and fresh(profile.get("fetchedAt"), day)
            and 0 < floor * 100 / land <= 1800):
        return {"value": round(floor * 100 / land, 2), "landAreaSqm": land,
                "floorAreaForRatioSqm": floor, "sourceUrl": profile["sourceUrl"],
                "checkedAt": profile["fetchedAt"][:10]}
    return None


def _crosschecked_reference(entity, pnu, day):
    import apartment_reconstruction as registers
    from building_register_identity import parcel_key, pnu_variants

    site = _read(stamp(PATH)).get("sites", {}).get(str(entity.get("apartmentId")), {})
    identity = site.get("identity", {})
    land = number(site.get("landAreaSqm"))
    if (not land or site.get("pnu") != pnu or not fresh(site.get("checkedAt"), day)
            or not official_url(site.get("sourceUrl"))
            or any(str(entity.get(key) or "") != str(identity.get(key) or "") for key in
                   ("apartmentId", "province", "district", "legalDong", "jibun"))
            or number(entity.get("households")) != site.get("households")):
        return None
    parcel = registers.register_lookup_parcel(entity)
    if not parcel or pnu not in pnu_variants(entity, parcel, day=day):
        return None
    raw = registers.shared_data.cache_path(registers.FACT_FILE)
    titles = registers.shared_data.cache_path("building_register_crosschecks.json")
    try:
        recap = registers._read(str(raw), stamp(raw))["records"].get(parcel_key(parcel), {})
        title = registers._read(str(titles), stamp(titles))["records"].get(str(entity["apartmentId"]), {})
    except (OSError, KeyError, TypeError, ValueError):
        return None
    snapshots = [value.get("snapshot") or {} for value in (recap, title)]
    for value, snapshot in zip((recap, title), snapshots):
        if (value.get("status") != "ok" or value.get("lastError") or snapshot.get("parcel") != parcel
                or not official_url(snapshot.get("sourceUrl")) or not fresh(snapshot.get("fetchedAt"), day)
                or len(snapshot.get("records") or []) != snapshot.get("totalCount")):
            return None
    aggregate, title_rows = (snapshot["records"] for snapshot in snapshots)
    if (snapshots[0].get("recordType") != "recap" or len(aggregate) != 1
            or snapshots[1].get("recordType") not in ("title", None)):
        return None
    record = aggregate[0]
    residential = [row for row in title_rows if re.fullmatch(r"[0-9]+동", str(row.get("dongNm") or ""))
                   and "공동주택" in str(row.get("mainPurpsCdNm") or "")]
    floor = registers.number(record.get("vlRatEstmTotArea"))
    if (not floor or str(record.get("bylotCnt")) != "0" or floor * 100 / land > 1800
            or len(residential) != site.get("residentialBuildingCount")
            or sum(registers.number(row.get("hhldCnt")) or 0 for row in residential) != site.get("households")):
        return None
    return {"currentFar": round(floor * 100 / land, 2), "landAreaSqm": land,
            "floorAreaForRatioSqm": floor, "registerHouseholds": registers.number(record.get("hhldCnt")),
            "residentialHouseholds": site["households"],
            "method": "공식 대지면적과 총괄표제부의 용적률 산정용 연면적으로 계산했어요. 총괄표제부와 주거동의 세대수가 달라 두 면적이 같은 범위인지는 검토가 필요해요.",
            "sources": [{"url": site["sourceUrl"], "label": site["sourceLabel"], "checkedAt": site["checkedAt"]},
                        {"url": snapshots[0]["sourceUrl"], "label": "건축HUB 총괄표제부·동별 표제부",
                         "checkedAt": snapshots[0]["fetchedAt"][:10]}]}


def verified_parcel_geometry(entity, model, day):
    """Use covered official polygons for the exact parcel when the text record is missing."""
    from apartment_reconstruction import register_lookup_parcel
    from parcel_zone_boundary import compare, CADASTRE_SOURCE, ZONING_SOURCE

    regulatory = (model.get("aiReview") or {}).get("regulatoryComparison") or {}
    if (regulatory.get("sourceState") or (regulatory.get("parcel") or {}).get("zones")
            or any(str(model.get("identity", {}).get(key) or "") != str(entity.get(key) or "") for key in
                   ("apartmentId", "province", "district", "legalDong", "jibun"))):
        return None
    parcel = register_lookup_parcel(entity)
    if not parcel:
        return None
    pnu = "".join(parcel[key] for key in ("sigunguCd", "bjdongCd")) + str(int(parcel["platGbCd"]) + 1) + parcel["bun"] + parcel["ji"]
    match = compare(pnu, [], day)
    areas = match.get("zoneAreasSqm", {})
    if (not areas or any(zone not in NATIONAL_RANGES for zone in areas)
            or not match.get("parcelAreaSqm") or sum(areas.values()) < match["parcelAreaSqm"] * 0.999):
        return None
    return {"zones": list(areas), "zoning": ", ".join(areas), "pnu": pnu,
            "scope": "representative_parcel", "sourceUrl": ZONING_SOURCE,
            "asOf": match["zoningAsOf"], "cadastreSourceUrl": CADASTRE_SOURCE,
            "cadastreAsOf": match["cadastreAsOf"], "basis": "official_parcel_geometry"}


def reference_scenario(entity, current, regulatory, zones, proposed, day):
    """Return labeled reference evidence without a score or an approved FAR."""
    limits = {zone: NATIONAL_RANGES[zone][1] for zone in zones if zone in NATIONAL_RANGES}
    if not limits:
        return None
    evidence = (regulatory.get("ratioEvidence") or {}).get("floorAreaRatio", {})
    pnu = current.get("pnu") or (regulatory.get("parcel") or {}).get("pnu")
    scenario = _crosschecked_reference(entity, pnu, day)
    if not scenario and evidence.get("estimated") and number(evidence.get("value")) and fresh(evidence.get("checkedAt"), day):
        scenario = {"currentFar": evidence["value"],
                    "method": evidence.get("method") or "수집 자료를 바탕으로 추정한 현재 용적률이에요.",
                    "sources": [{"url": url, "label": "현재 용적률 참고 출처", "checkedAt": evidence["checkedAt"][:10]}
                                for url in evidence.get("sourceUrls", []) if official_url(url)]}
    if not scenario and len(limits) == 1 and not proposed:
        return None
    result = {**(scenario or {}), "zoneLimits": limits, "proposed": proposed,
              "scope": current.get("scope"), "pnu": pnu, "affectsOverallScore": False}
    if len(limits) > 1 and not proposed:
        from parcel_zone_boundary import compare, CADASTRE_SOURCE, ZONING_SOURCE

        boundary = compare(pnu, zones, day)
        result["boundaryStatus"] = boundary["status"]
        if boundary["status"] == "matched_mixed":
            result["zoneAreasSqm"] = boundary["zoneAreasSqm"]
            result["parcelAreaSqm"] = boundary["parcelAreaSqm"]
            result["sources"] = [*(result.get("sources") or []),
                {"url": ZONING_SOURCE, "label": "토지이음 용도지역 도형", "checkedAt": boundary["zoningAsOf"]},
                {"url": CADASTRE_SOURCE, "label": "국토교통부 연속지적도", "checkedAt": boundary["cadastreAsOf"]}]
    if scenario and len(limits) == 1 and not proposed:
        result["targetFar"] = next(iter(limits.values()))
        result["differencePp"] = round(result["targetFar"] - result["currentFar"], 2)
    return result


def _register_name(value):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", str(value or "")).removesuffix("아파트")


@lru_cache(maxsize=1)
def _catalogue_indexes(source_revision):
    """Index named groups and record the evidence needed for unnamed registers."""
    named, by_parcel = {}, {}
    if not source_revision:
        return named, by_parcel
    with CATALOGUE_PATH.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            name = _register_name(row["단지명_건축물대장"])
            pnu, apt_id = row["필지고유번호"], row["단지고유번호"]
            households, buildings = row["세대수"] or "", row["동수"] or ""
            if row["단지종류"] != "1" or len(pnu) != 19 or not apt_id or not households.isdecimal():
                continue
            by_parcel.setdefault(pnu, {}).setdefault(apt_id, set()).add(
                (name, int(households), int(buildings) if buildings.isdecimal() else 0))
            if name:
                named.setdefault((pnu, name), {}).setdefault(apt_id, set()).add(int(households))
    return ({key: members for key, members in named.items() if len(members) > 1},
            {key: members for key, members in by_parcel.items() if len(members) > 1})


def shared_scope_review(entity, snapshot, day):
    """Explain why same-lot totals cannot be assigned to an individual complex."""
    from apartment_reconstruction import parcel_pnu
    pnu = parcel_pnu(entity)
    if not pnu or not fresh(snapshot.get('fetchedAt'), day):
        return None
    members = _catalogue_indexes(stamp(CATALOGUE_PATH))[1].get(pnu, {})
    if str(entity.get('apartmentId')) not in members or any(len(v) != 1 for v in members.values()):
        return None
    rows = [r for r in snapshot['records'] if str(r.get('regstrKindCd')) == '1'
            and '공동주택' in str(r.get('mainPurpsCdNm')) and r.get('mgmBldrgstPk')
            and all(str(r.get(k, '')).zfill(len(v)) == v for k, v in snapshot['parcel'].items())]
    if len(rows) != 1:
        return None
    row = rows[0]
    if not str(row.get('hhldCnt')).isdigit() or not int(row['hhldCnt']):
        return None
    total = sum(next(iter(v))[1] for v in members.values())
    if not total:
        return None
    return dict(memberCount=len(members), catalogueHomes=total, registeredHomes=int(row['hhldCnt']),
                status='scope_unverified' if total == int(row['hhldCnt']) else 'household_mismatch',
                affectsScore=False)


def _shared_catalogue(source_revision):
    return _catalogue_indexes(source_revision)[0]


def _unnamed_members(by_parcel, variants, row):
    """Require both independent totals when the official register has no name."""
    from apartment_reconstruction import number as register_number

    registered = register_number(row.get("hhldCnt"))
    building_count = register_number(row.get("mainBldCnt"))
    if not registered or not building_count:
        return {}
    for pnu in variants:
        members = by_parcel.get(pnu, {})
        if not members or any(len(details) != 1 for details in members.values()):
            continue
        details = {key: next(iter(values)) for key, values in members.items()}
        if (all(not name and households > 0 and buildings > 0 for name, households, buildings in details.values())
                and sum(value[1] for value in details.values()) == registered
                and sum(value[2] for value in details.values()) == building_count):
            return {key: {value[1]} for key, value in details.items()}
    return {}


def _verified_zoning_record(records, pnu, day):
    from urllib.parse import parse_qs, urlsplit
    from renewal_zoning_policy import zone_parts

    ref = records.get(pnu) or {}
    labels = ref.get("zoneNames") or []
    names, proposed = zone_parts(labels)
    url = str(ref.get("sourceUrl") or "")
    if (ref.get("pnu") == pnu and number(ref.get("parcelAreaSqm"))
            and len(names) == 1 and not proposed
            and all(re.sub(r"\s+", "", label).split("(", 1)[0] == names[0] for label in labels)
            and fresh(ref.get("checkedAt"), day)
            and official_url(url) and parse_qs(urlsplit(url).query).get("pnu") == [pnu]):
        return {"pnu": pnu, "zone": names[0], "area": ref["parcelAreaSqm"], "sourceUrl": url}
    return None


def _reviewed_shared_row(shared, day):
    row = _read(stamp(PATH)).get("sharedCoverage", {}).get(shared["pnu"]) or {}
    if (fresh(row.get("checkedAt"), day)
            and row.get("registerName") == _register_name(shared.get("name"))
            and row.get("households") == shared["households"]
            and shared.get("memberCount", 0) > 1):
        return row
    return {}


def reviewed_shared_far(shared, day):
    from private_ratio_reference import provider

    row = _reviewed_shared_row(shared, day)
    value = number(row.get("currentFar"))
    urls = row.get("sourceUrls") or []
    if value and 10 <= value <= 1800 and urls and provider(urls[0]) == "호갱노노":
        return {"value": value, "kind": "reference", "scope": "shared_land", "affectsScore": False,
                "asOf": row["checkedAt"], "sourceLabel": "호갱노노", "sourceUrl": urls[0],
                "sourceUrls": urls, "scopeNote": "공동 대지 전체의 기존 용적률 참고값이에요."}
    return None


def reviewed_shared_coverage(shared, day):
    from private_ratio_reference import provider

    row = _reviewed_shared_row(shared, day)
    if not row:
        return None
    urls = row.get("sourceUrls") or []
    value = number(row.get("value"))
    method = "공동 대지 전체 건폐율 참고값"
    if value is None:
        # The reviewed parcel list includes every attached lot, including lots without homes.
        land = number(row.get("landAreaSqm"))
        footprint = number(shared.get("buildingFootprintSqm"))
        if (not land or not footprint or row.get("buildingFootprintSqm") != footprint
                or shared.get("parcelCount") != row.get("parcelCount")
                or len(urls) != row["parcelCount"]
                or not all(re.fullmatch(r"https://heyzip[.]kr/building/[0-9]{19}", url) for url in urls)
                or f'https://heyzip.kr/building/{shared["pnu"]}' not in urls):
            return None
        value = round(100 * footprint / land, 2)
        method = "공동 건축면적 ÷ 대표·부속 토지 면적 합계"
        urls = [shared["sourceUrl"], *urls]
    elif not any(provider(url) for url in urls):
        return None
    if 0 < value <= 100:
        return {"value": value, "kind": "reference", "estimated": False,
                "method": method, "sourceUrls": urls}
    return None


def shared_register_site(entity, model, pnu, day, *, plan_members=None):
    """Connect a whole-site register to catalogue parts without splitting its land."""
    import apartment_reconstruction as registers
    from building_register_identity import parcel_key, pnu_variants

    if not pnu or entity.get("sectionIdentity") or (model.get("aiReview") or {}).get(
            "regulatoryComparison", {}).get("sourceState"):
        return None
    if any(str(model.get("identity", {}).get(key) or "") != str(entity.get(key) or "") for key in
           ("apartmentId", "province", "district", "legalDong", "jibun")):
        return None
    parcel = registers.register_lookup_parcel(entity)
    original = registers.parcel(entity)
    variants = pnu_variants(entity, original, day=day) if original else []
    if not parcel or pnu not in variants:
        return None
    raw = registers.shared_data.cache_path(registers.FACT_FILE)
    try:
        records = registers._read(str(raw), stamp(raw))["records"]
        entry = records.get(parcel_key(parcel), {})
        groups = _shared_catalogue(stamp(CATALOGUE_PATH))
    except (OSError, TypeError, ValueError, KeyError):
        return None
    inputs = _shared_inputs(stamp(SHARED_INPUTS_PATH))
    snapshot = entry.get("snapshot") or {}
    archive = inputs.get("registerArchive", {})
    if not snapshot.get("records") and fresh(inputs.get("archiveAsOf"), day):
        if record := archive.get(pnu):
            snapshot = {"records": [record], "totalCount": 1, "parcel": parcel,
                        "recordType": "recap", "sourceUrl": ARCHIVE_SOURCE, "fetchedAt": inputs["archiveAsOf"]}
            entry = {"status": "ok"}
    rows = snapshot.get("records") or []
    transient = (model.get("registerSourceStatus") == "last_good"
                 and (model.get("profile") or {}).get("registerId") in
                 {str(row.get("mgmBldrgstPk")) for row in rows})
    if (entry.get("status") != "ok" or (entry.get("lastError") and not transient) or snapshot.get("parcel") != parcel
            or snapshot.get("recordType") != "recap" or len(rows) != snapshot.get("totalCount")
            or not official_url(snapshot.get("sourceUrl")) or not fresh(snapshot.get("fetchedAt"), day)):
        return None
    residential = [row for row in rows if str(row.get("regstrKindCd")) == "1"
                   and "공동주택" in str(row.get("mainPurpsCdNm"))
                   and row.get("mgmBldrgstPk")
                   and all(str(row.get(key, "")).zfill(len(value)) == value for key, value in parcel.items())]
    if len(residential) != 1:
        return None
    row = residential[0]
    name = _register_name(row.get("bldNm"))
    members = groups.get((pnu, name), {})
    if not members:
        members = next((groups[(key, name)] for key in variants if (key, name) in groups), {})
    if not name:
        by_parcel = _catalogue_indexes(stamp(CATALOGUE_PATH))[1]
        members = _unnamed_members(by_parcel, [pnu, *variants], row)
        # Only for a parcel-level illustration. A recap can count a management
        # building as well. Do not infer which buildings belong to each complex.
        if (not members and plan_members and len(rows) == 1 and str(row.get("bylotCnt")) == "0"
                and not registers.number(row.get("platArea")) and not registers.number(row.get("vlRat"))
                and registers.number(row.get("hhldCnt")) == sum(plan_members.values())):
            catalogue = by_parcel.get(pnu, {})
            profile = model.get("profile") or {}
            if (len(plan_members) == 1 and not catalogue and profile.get("scope") == "whole_registered_site"
                    and profile.get("registerId") == str(row["mgmBldrgstPk"])
                    and profile.get("households") == registers.number(row.get("hhldCnt"))):
                members = {k: {n} for k, n in plan_members.items()}
            elif catalogue.keys() == plan_members.keys() and all(
                    len(values) == 1 and next(iter(values))[:2] == ("", plan_members[k])
                    for k, values in catalogue.items()):
                members = {k: {n} for k, n in plan_members.items()}
    if (members.get(str(entity.get("apartmentId"))) != {entity.get("households")}
            or any(len(values) != 1 or min(values) <= 0 for values in members.values())):
        return None
    households = sum(next(iter(values)) for values in members.values())
    registered = registers.number(row.get("hhldCnt"))
    management = _read(stamp(PATH)).get("sharedManagement", {}).get(pnu, {})
    verified_management = (
        management.get("registerName") == name and set(management.get("memberIds", [])) == set(members)
        and management.get("catalogueHouseholds", management.get("households")) == households
        and (management.get("households") in (households, registered))
        and official_url(management.get("sourceUrl")) and fresh(management.get("checkedAt"), day)
    )
    if registered != households and not verified_management:
        return None
    land = registers.number(row.get("platArea"))
    floor = registers.number(row.get("vlRatEstmTotArea"))
    footprint = registers.number(row.get("archArea"))
    coverage = registers.number(row.get("bcRat"))
    if footprint and land:
        measured_coverage = 100 * footprint / land
        coverage = (None if abs(coverage - measured_coverage) > 1 else coverage) if coverage else measured_coverage
    coverage = round(coverage, 2) if coverage and coverage <= 100 else None
    far = registers.number(row.get("vlRat"))
    if far and land and floor and abs(far - 100 * floor / land) > 1:
        far = None
        floor = None
    if not far and land and floor:
        far = round(100 * floor / land, 2)
    if far and far > 1800:
        far = None
    attached = (inputs.get("attachedParcels") or {}).get(pnu, {})
    pnus = attached.get("pnus") or []
    count = registers.number(row.get("bylotCnt"))
    parcel_count = int(count) + 1 if count is not None and count == int(count) else None
    single_parcel = str(row.get("bylotCnt", "")).strip() in ("0", "0.0")
    parcel_zoning = inputs.get("parcelZoning") or {}
    zones_by_parcel = []
    if single_parcel:
        if ref := _verified_zoning_record(parcel_zoning, pnu, day):
            zones_by_parcel.append(ref)
    elif (fresh(inputs.get("archiveAsOf"), day) and attached.get("registerId") == str(row["mgmBldrgstPk"])
            and attached.get("count") == count and count is not None
            and len(pnus) == len(set(pnus)) == count + 1 and pnu in pnus):
        for member_pnu in pnus:
            if ref := _verified_zoning_record(parcel_zoning, member_pnu, day):
                zones_by_parcel.append(ref)
    result = {
        "name": management.get("name") if verified_management else str(row.get("bldNm") or "").strip(),
        "pnu": pnu, "memberCount": len(members), "registerId": str(row["mgmBldrgstPk"]),
        "households": management["households"] if verified_management else households,
        "registeredHouseholds": registered, "landAreaSqm": land, "floorAreaForRatioSqm": floor,
        "currentFar": far, "buildingCoverage": coverage,
        "buildingFootprintSqm": footprint if not land and not coverage else None,
        "singleParcel": single_parcel,
        "sourceUrl": snapshot["sourceUrl"], "checkedAt": snapshot["fetchedAt"][:10],
        "parcelCount": 1 if single_parcel else parcel_count or 0, "verifiedParcels": zones_by_parcel, "parcelSourceUrl": ARCHIVE_SOURCE,
        "sources": [{"label": "공동주택 단지 기본정보", "url": CATALOGUE_SOURCE}]
        + ([{"label": "공동주택 관리단지 정보", "url": management["sourceUrl"]}] if verified_management else []),
    }
    # A mis-scaled land field can be recovered only when the official parcel area,
    # register footprint and published register ratio independently reconcile.
    if not coverage and single_parcel and zones_by_parcel and footprint:
        official_area = zones_by_parcel[0]["area"]
        recorded_ratio = registers.number(row.get("bcRat"))
        computed = 100 * footprint / official_area
        if recorded_ratio and 0 < computed <= 100 and abs(recorded_ratio - computed) <= .1:
            result["buildingCoverage"] = round(computed, 2)
            result["coverageEvidence"] = {
                "value": result["buildingCoverage"], "estimated": False,
                "method": "공동 건축물대장 건축면적 ÷ 토지이음 필지면적",
                "sourceUrls": [snapshot["sourceUrl"], zones_by_parcel[0]["sourceUrl"]],
            }
    if not result["buildingCoverage"] and (reference := reviewed_shared_coverage(result, day)):
        result.update(buildingCoverage=reference["value"], coverageEvidence=reference)
    return result
