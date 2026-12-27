"""Estimate how much of construction spending general home sales could cover."""

import datetime as dt
import json
import re
from calendar import monthrange
from functools import cache, lru_cache
from pathlib import Path
from statistics import median, quantiles
import time

from apartment_reconstruction import number
import apartment_development
import renewal_regulatory_assessment as regulatory_assessment

MEMBER_AREA_GROWTH = 0.05
PUBLIC_SHARE_OF_EXTRA_AREA = 0.30
SEOUL_RELIEF_PUBLIC_SHARE = 0.50
GROSS_BUILDING_AREA_FACTOR = 1.35
UNIT_COST_WON = (7_850_000, 10_800_000)  # Per 3.3 m², including underground area.
MINIMUM_COST_CASES = 5
COST_COMPARABLES_PATH = Path(__file__).resolve().parents[1] / "data" / "reconstruction_cost_comparables.json"
VERY_LOW_COVERAGE = 10
FAIR_COVERAGE = 15
GOOD_COVERAGE = 30
HIGH_COVERAGE = 50

COST_SOURCES = (
    {"label": "새절2역세권 공람안", "url": "https://urban.seoul.go.kr/UpisArchive/DATA/PM/wrtanc/11380PPL202611060005/BOOK/새절2역세권재공람공고문(안)_261027.pdf"},
    {"label": "한강맨션 정비계획 변경안", "url": "https://urban.seoul.go.kr/UpisArchive/DATA/PM/wrtanc/11170PPL202609290027/BOOK/한강맨션_정비계획변경도서1식.pdf"},
)
SEOUL_RELIEF_SOURCES = (
    {"label": "도시정비법 제54조", "url": "https://www.law.go.kr/lsLinkCommonInfo.do?chrClsCd=010202&lsJoLnkSeq=1032613791"},
    {"label": "서울시 도시정비 조례 제30조", "url": "https://www.law.go.kr/ordinInfoP.do?chrClsCd=010202&gubun=KLAW&ordinId=2001619"},
    {"label": "올림픽훼밀리타운 공공임대 배정 사례", "url": "https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=645184"},
)

SEODAEMUN_PRICE = {
    "won": 1_100_000_000,
    "label": "2024년 서대문 센트럴 아이파크 전용 84㎡ 일반형 분양가 참고",
    "url": "https://cdn.i-park.com/ipark/seodaemun_grand/file/입주자모집공고.pdf",
}


def local_price(entity):
    if (entity.get("province"), entity.get("district")) == ("서울특별시", "서대문구"):
        return SEODAEMUN_PRICE


def trade_price(trade, *, day):
    """Use a recent 84 m² resale as a price scenario when a sale case is absent."""
    trade = trade or {}
    area = number(trade.get("latestDealExclusiveArea"))
    price = number(trade.get("latestDealPriceEok"))
    try:
        date = dt.date.fromisoformat(str(trade.get("latestDealDate")))
    except ValueError:
        return None
    if price and area and 84 <= area < 85 and 0 <= (day - date).days <= 365:
        return {
            "won": round(price * 100_000_000),
            "label": f"이 단지 전용 84㎡ 실거래가로 가정 ({date.isoformat()})",
            "url": "https://rt.molit.go.kr/",
        }


@lru_cache(maxsize=512)
def _recent_district_trades(codes, month_keys, cache_period):
    import molit_transactions as molit

    distinct = {}
    for code in codes:
        for month in month_keys:
            for trade in molit._read_cached_month_memory(code, month) or []:
                if trade.get("cancellationDate") or trade.get("cancellationType"):
                    continue
                area = number(trade.get("exclusiveArea"))
                amount = number(trade.get("dealAmountEok"))
                if not area or not 75.6 <= area <= 92.4 or not amount:
                    continue
                key = tuple(trade.get(field) for field in ("legalDong", "jibun", "apartment", "dealDate", "floor")) + (area, amount)
                distinct[key] = (str(trade.get("legalDong") or "").strip(), area, amount)
    return tuple(distinct.values())


def reference_price(entity, *, day):
    import molit_transactions as molit

    code = str(entity.get("lawdCd") or entity.get("cortarNo") or "")[:5]
    if len(code) != 5 or not code.isdigit():
        return None
    month_keys = tuple(molit._deal_months_for_day(12, day.isoformat()))
    codes = molit.related_lawd_codes(code)
    period = int(time.time()) // 900
    trades = _recent_district_trades(codes, month_keys, period)
    dong = str(entity.get("legalDong") or "").strip().split()[-1:]
    parent_codes = tuple(parent for parent, successors in molit.LAWD_CODE_SUCCESSORS.items() if code in successors)
    local_sources = _recent_district_trades((*codes, *parent_codes), month_keys, period) if parent_codes else trades
    local = [row for row in local_sources if dong and row[0] == dong[0]]
    district = entity.get("district") or "같은 시·군·구"
    for use_nearby_area in (False, True):
        for candidates, label in ((local, dong[0] if dong else district), (trades, district)):
            prices = [amount * 84 / area if use_nearby_area else amount for _, area, amount in candidates
                      if use_nearby_area or 84 <= area < 85]
            if len(prices) < 10:
                continue
            area_label = "전용 84㎡ ±10% 실거래를 84㎡로 환산한" if use_nearby_area else "전용 84㎡ 실거래"
            return {"won": round(median(prices) * 100_000_000), "regional": True,
                    "label": f"{label} 최근 12개월 {area_label} {len(prices):,}건의 중간값으로 가정",
                    "url": "https://rt.molit.go.kr/"}


def _peer_scenario(entity, profile):
    assessment = regulatory_assessment
    snapshot = assessment._read_peers(str(assessment.PEERS_PATH), assessment.stamp(assessment.PEERS_PATH))
    province, area = assessment.peer_region(entity)
    year = assessment.approval_year(entity, profile)
    homes = number(entity.get("households"))
    apt_id = str(entity.get("apartmentId") or "")
    rows = [row for row in snapshot.get("provinces", {}).get(province, []) if row[0] != apt_id]
    selected = []
    for same_area, window, size_limit in ((True, 10, True), (False, 10, True),
                                           (True, 15, False), (False, 15, False)):
        if same_area and not area:
            continue
        selected = [row for row in rows if (not same_area or row[1] == area)
                    and (not year or abs(row[2] - year) <= window)
                    and (not size_limit or not homes or homes * .5 <= row[3] <= homes * 1.5)]
        if len(selected) >= 12:
            break
    if len(selected) < 12:
        return {}
    samples = snapshot.get("landPerHousehold", {})
    land_sample = [samples[row[0]] for row in selected if row[0] in samples]
    land_widened = len(land_sample) < 12
    if land_widened:
        land_sample = [samples[row[0]] for row in rows if row[0] in samples and (not year or abs(row[2] - year) <= 20)]
    region = f"{province} {area}" if same_area else province
    filters = [f"준공연도 ±{window}년"] if year else []
    if homes and size_limit:
        filters.append("세대수 차이 50% 이내")
    return {"count": len(selected), "region": region, "filters": filters,
            "currentFar": round(median(row[4] for row in selected), 2),
            "coverage": round(median(row[5] for row in selected), 2),
            "scenarioFar": round(quantiles([row[4] for row in selected], method="inclusive")[2], 2),
            "landPerHome": round(median(land_sample), 2) if len(land_sample) >= 12 else None,
            "landSampleCount": len(land_sample), "landWidened": land_widened, "landRegion": province}


@cache
def _cost_comparables():
    return json.loads(COST_COMPARABLES_PATH.read_text(encoding="utf-8"))


def _comparable_cost_basis(record):
    checked_at = dt.date.fromisoformat(record["checkedAt"])
    start_year = checked_at.year - 2
    oldest = checked_at.replace(year=start_year, day=min(checked_at.day, monthrange(start_year, checked_at.month)[1]))
    index_month = record["indexMonth"]
    indices = record["indexByMonth"]
    base_index = indices[index_month]
    cases = {}
    for case in record["cases"]:
        contract_date = dt.date.fromisoformat(case["date"])
        contract_month = case["date"][:7]
        contract_index = indices.get(contract_month)
        if not oldest <= contract_date <= checked_at or contract_month > index_month or not contract_index:
            continue
        unit_cost = case.get("unitCostWon") or case["contractWon"] / case["grossSqm"] * 3.3
        normalized = unit_cost * base_index / contract_index
        cases[case["name"]] = {**case, "unitCostWon": round(unit_cost),
                               "adjustedUnitCostWon": round(normalized), "contractIndex": contract_index}
    if len(cases) < MINIMUM_COST_CASES:
        return None
    rates = [case["adjustedUnitCostWon"] for case in cases.values()]
    return {"indexMonth": index_month, "indexLabel": record["indexLabel"], "indexValue": base_index,
            "checkedAt": record["checkedAt"], "cases": list(cases.values()),
            "unitCostLowWon": min(rates), "unitCostMedianWon": round(median(rates)),
            "unitCostHighWon": max(rates)}


def estimate(model, entity, price=None):
    result = {"method": "reconstruction-sale-coverage-v1", "status": "unavailable"}
    if (special := model.get("specialRenewalScenario")) and special.get("apartmentId") == str(entity.get("apartmentId")):
        return {**result, "status": "needsReview", "needsReview": True,
                "reasonCode": "verified_project_finances_missing",
                "targetFar": special["facts"]["standardFar"], "plannedHouseholds": None,
                "generalSaleHouseholds": None, "stars": None, "affectsOverallScore": False}
    if data := model.get("redevelopmentPlanning"):
        plan = data["planning"]
        project = plan.get("project") or {}
        return {**result, "status": "needsReview", "needsReview": True,
                "reasonCode": "integrated_project_scope" if project.get("scope") == "integrated"
                              else "verified_project_finances_missing",
                "targetFar": plan["far"]["approved"], "plannedHouseholds": None, "generalSaleHouseholds": None,
                "stars": None, "affectsOverallScore": False}
    if (model.get("statutoryAssessment") or {}).get("sharedSite"):
        return {**result, "status": "needsReview", "needsReview": True,
                "reasonCode": "shared_site_project_finances_missing", "plannedHouseholds": None,
                "generalSaleHouseholds": None, "stars": None, "affectsOverallScore": False}
    regulatory = (model.get("aiReview") or {}).get("regulatoryComparison") or {}
    capacity = regulatory.get("capacityReview") or {}
    observed = regulatory.get("observed") or {}
    supply = model.get("reconstructionSupply") or {}
    if supply.get("stale"):
        supply = {}
    current_far = number(observed.get("floorAreaRatio"))
    target_far = number(supply.get("plannedFloorAreaRatio")) or number(capacity.get("targetFar"))
    result.update(currentFar=current_far, targetFar=target_far,
                  buildingCoverage=number(observed.get("buildingCoverageRatio")),
                  reportedCurrentFar=current_far, reportedTargetFar=target_far)
    official_far = model.get('currentFloorAreaRatio')
    if official_far is not None and (official_far.get('scope') != 'whole_registered_site' or not current_far):
        return {**result, 'reason': '단지 전체의 현재 용적률이 확인되지 않아 면적과 분양 수입을 계산하지 않았어요.'}
    catalogue = regulatory.get("catalogueSubject")
    valid_catalogue = catalogue and all(catalogue.get(key) == str(entity.get(key) or "")
                                        for key in ("name", "province", "district", "legalDong", "jibun"))
    if (entity.get("aggregate") or entity.get("sectionIdentity") or regulatory.get("sourceState") == "loading"
            or not (entity.get("apartmentId") or valid_catalogue)):
        return {**result, "reason": "단지의 공사비와 분양 수입을 추정할 자료가 부족해요."}

    cost_records = _cost_comparables()
    cost_record = cost_records.get(str(entity.get("apartmentId") or ""))
    if cost_record and any(cost_record[key] != entity.get(key) for key in ("province", "district", "legalDong")):
        return {**result, "reason": "공사비 자료와 단지 주소가 일치하는지 확인해야 해요."}
    region_cost_record = cost_record or next(iter(cost_records.values()), None)
    region_cost = region_cost_record and _comparable_cost_basis(region_cost_record)
    direct = next((case for case in (region_cost or {}).get("cases", []) if case.get("subject")
                   and all(str(entity.get(field) or "") == value for field, value in case["subject"].items())), None)
    comparable_cost = region_cost if not direct and (cost_record or regulatory.get("version") == "renewal-regulatory-v1") else None
    if cost_record and not comparable_cost:
        return {**result, "reason": "공사비를 비교하려면 최근 계약 5곳과 계약월 지수가 필요해요."}
    if comparable_cost:
        comparable_cost["subjectContractChecked"] = bool(cost_record)
    sources = list(direct["sources"]) if direct else list(region_cost_record["indexSources"]) if comparable_cost else list(COST_SOURCES)
    if cost_record:
        sources.insert(0, cost_record["contractSource"])
    if supply.get("sourceUrl"):
        sources.append({"label": supply["sourceLabel"], "url": supply["sourceUrl"]})

    land = number(observed.get("landAreaSqm"))
    plan_land = number(supply.get("buildingSiteAreaSqm"))
    gross_area = number(supply.get("grossBuildingAreaSqm"))
    planned = supply.get("plannedHouseholds")
    members = supply.get("memberHouseholds")
    public = supply.get("publicHousingHouseholds")
    general = supply.get("generalSaleHouseholds")
    allocation = "household_scenario" if supply.get("allocationEstimated") else "official_general_sale"
    if general is None and planned is not None and members is not None and public is not None:
        general = planned - members - public
        allocation = "plan_balance"
        if general < 0:
            return {**result, "reason": "계획 세대수와 공급 구성이 맞지 않아 계산하기 어려워요."}

    current_homes = number(entity.get("households")) or number(observed.get("households"))
    scope_differs = ((model.get("profile") or {}).get("householdScopeDiffers")
                     or bool(current_homes and observed.get("households") and current_homes != number(observed["households"])))
    use_catalogue_scope = bool(scope_differs and entity.get("households") and cost_record is None
                               and regulatory.get("version") == "renewal-regulatory-v1")
    if use_catalogue_scope:
        current_far = land = result["buildingCoverage"] = None
    estimates = []
    if cost_record is None and regulatory.get("version") == "renewal-regulatory-v1" and (
            not all((current_far, target_far, result["buildingCoverage"], current_homes)) or not (gross_area or plan_land or land)):
        peers = _peer_scenario(entity, model.get("profile") or {})
        if peers:
            result["peers"] = peers
            if not current_far and official_far is None:
                current_far = peers["currentFar"]
                estimates.append("currentFar")
            if not target_far:
                target_far = peers["scenarioFar"]
                estimates.append("targetFar")
            if not result["buildingCoverage"]:
                result["buildingCoverage"] = peers["coverage"]
                estimates.append("buildingCoverage")
            if not current_homes and land and peers["landPerHome"] and not scope_differs:
                current_homes = max(1, round(land / peers["landPerHome"]))
                estimates.append("currentHouseholds")
            if (not (gross_area or plan_land or land) and current_homes and peers["landPerHome"]
                    and (not scope_differs or use_catalogue_scope)):
                land = current_homes * peers["landPerHome"]
                estimates.append("land")
            if use_catalogue_scope:
                scope_differs = False
                result["registerScopeDiffers"] = True
    result.update(currentFar=current_far, targetFar=target_far, estimatedFields=estimates,
                  comparableCost=comparable_cost, sources=sources, currentHouseholds=round(current_homes) if current_homes else None,
                  plannedHouseholds=planned, memberHouseholds=members, publicHousingHouseholds=public,
                  generalSaleHouseholds=general, allocation=allocation)

    member_area = public_area = sale_area = public_share = None
    uses_seoul_relief = False
    project = model.get("projectPlan") or {}
    project_scope_differs = ((land and plan_land and abs(plan_land - land) > 1)
                             or capacity.get("basisKind") == "published_project"
                             and number(project.get("projectAreaSqm")) != land)
    if general is None:
        plan_existing = number(supply.get("existingHouseholds"))
        project_name = str(project.get("projectName") or "")
        same_named_plan = (project.get("identityMatch") == "district_dong_parcel_and_name" and not scope_differs
                           and not re.search(r"[,·ㆍ/]|통합|\d+개\s*단지", project_name)
                           and apartment_development.name_keys(project_name, entity.get("legalDong") or "")
                           & apartment_development.entity_keys(entity))
        same_plan_homes = (planned is not None and current_homes
                           and (plan_existing == current_homes or not plan_existing and same_named_plan))
        if same_plan_homes and planned >= (members if members is not None else current_homes):
            if not plan_existing:
                estimates.append("planScope")
            if members is None:
                members = round(current_homes)
                estimates.append("memberHouseholds")
            if public is None:
                public = round((planned - members) * PUBLIC_SHARE_OF_EXTRA_AREA)
                estimates.append("publicHousingHouseholds")
            if planned >= members + public:
                general = planned - members - public
                allocation = "published_total_scenario"
        elif planned is None and all((current_far, target_far, current_homes)) and not (scope_differs or project_scope_differs):
            # The lot size cancels out of home counts when both ratios use the same lot.
            current_area = land * current_far / 100 if land else None
            extra_ratio = max(0, target_far - current_far)
            added_home_equivalents = current_homes * extra_ratio / current_far
            if members is None:
                members = round(current_homes)
                estimates.append("memberHouseholds")
            uses_seoul_relief = (entity.get("province") == "서울특별시" and target_far == 300
                                 and capacity.get("basisKind") == "seoul_far_estimate"
                                 and capacity.get("estimateKind") == "standard"
                                 and not supply.get("plannedFloorAreaRatio"))
            public_share = SEOUL_RELIEF_PUBLIC_SHARE if uses_seoul_relief else PUBLIC_SHARE_OF_EXTRA_AREA
            if public is None:
                public = round(added_home_equivalents * public_share)
                public_home_equivalents = added_home_equivalents * public_share
                estimates.append("publicHousingHouseholds")
            else:
                public_home_equivalents = public
            member_home_equivalents = members * (1 + MEMBER_AREA_GROWTH)
            general = round(max(0, current_homes + added_home_equivalents - member_home_equivalents - public_home_equivalents))
            if land:
                area_per_home = current_area / current_homes
                member_area = member_home_equivalents * area_per_home
                public_area = public_home_equivalents * area_per_home
                sale_area = max(0, land * target_far / 100 - member_area - public_area)
            if planned is None:
                planned = members + public + general
                estimates.append("plannedHouseholds")
            allocation = "area_scenario"
            if uses_seoul_relief and extra_ratio:
                result["reliefAllocation"] = {
                    "publicPp": extra_ratio * public_share,
                    "memberExpansionPp": current_far * MEMBER_AREA_GROWTH,
                    "generalSalePp": max(0, extra_ratio * (1 - public_share) - current_far * MEMBER_AREA_GROWTH),
                }
    result.update(plannedHouseholds=planned, memberHouseholds=members, publicHousingHouseholds=public,
                  generalSaleHouseholds=general, allocation=allocation)

    cost_land = plan_land or (land if not project_scope_differs else None)
    build_area = gross_area or (cost_land * target_far / 100 * GROSS_BUILDING_AREA_FACTOR if cost_land and target_far else None)
    rates = (comparable_cost["unitCostLowWon"], comparable_cost["unitCostHighWon"]) if comparable_cost else UNIT_COST_WON
    if direct:
        cost_low = cost_high = direct["contractWon"]
        result.update(costLowWon=cost_low, costHighWon=cost_high, contractDate=direct["date"],
                      grossBuildingAreaSqm=direct.get("grossSqm"), grossAreaIsEstimate=False)
    elif build_area:
        cost_low, cost_high = (build_area / 3.3 * rate for rate in rates)
        result.update(costLowWon=round(cost_low), costHighWon=round(cost_high), grossBuildingAreaSqm=build_area,
                      grossAreaIsEstimate=not gross_area, landAreaSqm=cost_land,
                      costMedianWon=round(build_area / 3.3 * comparable_cost["unitCostMedianWon"]) if comparable_cost else None)
    if general is None:
        return {**result, "reason": "공급 구성이 없어 일반분양 몫을 계산하기 어려워요."}
    if not (direct or build_area):
        return {**result, "reason": "공사할 면적을 추정할 자료가 부족해요."}
    if not price and general:
        return {**result, "priceRequired": True, "reason": "참고할 전용 84㎡ 실거래가가 부족해요."}
    revenue = general * price["won"] if general else 0
    coverage_low = revenue / cost_high * 100
    coverage_high = revenue / cost_low * 100
    if coverage_high < FAIR_COVERAGE:
        stars = 1 if coverage_high < VERY_LOW_COVERAGE else 2
        grade = "불리"
    elif coverage_low >= GOOD_COVERAGE:
        stars = 5 if coverage_low >= HIGH_COVERAGE else 4
        grade = "좋음"
    else:
        stars, grade = 3, "보통"
    if uses_seoul_relief:
        sources.extend(SEOUL_RELIEF_SOURCES)
    if price:
        sources.append({"label": price["label"], "url": price["url"]})
    return {**result, "status": "estimated", "grade": grade, "stars": stars,
            "referenceRating": bool(estimates or (price or {}).get("regional")),
            "generalSaleHouseholds": general, "plannedHouseholds": planned,
            "memberHouseholds": members, "publicHousingHouseholds": public,
            "memberAreaSqm": member_area, "publicAreaSqm": public_area, "generalSaleAreaSqm": sale_area,
            "salePriceWon": price["won"] if price else None, "priceLabel": price["label"] if price else None,
            "revenueWon": revenue, "costLowWon": round(cost_low), "costHighWon": round(cost_high),
            "coverageLow": coverage_low, "coverageHigh": coverage_high,
            "memberGrowthPercent": MEMBER_AREA_GROWTH * 100,
            "publicExtraSharePercent": public_share * 100 if public_share is not None else None,
            "veryLowCoverage": VERY_LOW_COVERAGE, "fairCoverage": FAIR_COVERAGE,
            "goodCoverage": GOOD_COVERAGE, "highCoverage": HIGH_COVERAGE, "sources": sources}
