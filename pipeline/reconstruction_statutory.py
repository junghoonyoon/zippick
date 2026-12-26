"""Compare confirmed project terms, a district planning assumption, or ordinary zoning.

A basic-plan density is a scenario, never an approved entitlement.
"""
import datetime as dt
import math

import special_renewal_scenario

VERSION = "statutory-reconstruction-v12"
REVIEWED_AT = dt.date(2026, 11, 25)
SOURCE = {"label": "국토계획법 시행령 제85조",
          "url": "https://law.go.kr/lsLinkCommonInfo.do?lspttninfSeq=135430"}
MIXED_THRESHOLD_SQM = 330
MIXED_SOURCES = [
    {"label": "국토계획법 제84조", "url": "https://www.law.go.kr/lsLinkCommonInfo.do?chrClsCd=010202&lsJoLnkSeq=1032698563"},
    {"label": "국토계획법 시행령 제94조", "url": "https://www.law.go.kr/lsLinkCommonInfo.do?lspttninfSeq=140355"},
]
PLAN_LABELS = {"approved": "정비계획 확정 용적률", "conditionalMax": "조건부 최대 용적률", "upper": "상한 용적률"}
CONDITIONS = ("현행 용도지역의 법령상 최대치까지 짓는다고 가정한 참고 평가예요. "
              "실제 허용 규모는 조례·정비계획·높이 제한과 심의에 따라 달라져요. "
              "공공주택·공공기여와 공사비를 빼기 전이며, 일반분양 물량이나 수익률을 뜻하지 않아요.")


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _assessment_copy(stars, current, target, label="법령상 최대 용적률"):
    direction = "favorable" if stars >= 4 else "limited" if stars == 3 else "unfavorable"
    verdict = {"favorable": "좋아요", "limited": "보통이에요", "unfavorable": "안 좋아요"}[direction]
    gap = round(target - current, 2)
    headline = f"재건축 사업성은 {verdict}."
    if gap == 0:
        reason = f"현재 용적률과 {label}이 모두 {target:g}%예요."
    else:
        relation = "높아요" if gap > 0 else "낮아요"
        reason = f"{label} {target:g}%는 현재 용적률 {current:g}%보다 {abs(gap):g}%p {relation}."
    return direction, headline, reason


def _weighted_residential_limit(areas):
    from renewal_zoning_policy import NATIONAL_RANGES

    if (len(areas) < 2 or min(areas.values()) > MIXED_THRESHOLD_SQM
            or not all(zone.endswith("주거지역") and zone in NATIONAL_RANGES for zone in areas)):
        return None
    return round(sum(size * NATIONAL_RANGES[zone][1] for zone, size in areas.items()) / sum(areas.values()), 2)


def _verified_current_far(model, regulatory, day):
    from reconstruction_gap_evidence import scoped_register_far
    from redevelopment_planning import official_url
    from renewal_regulatory_assessment import fresh

    fact = model.get('currentFloorAreaRatio')
    if fact is not None and (fact['status'] != 'confirmed' or fact['scope'] != 'whole_registered_site'):
        return None
    profile = model.get("profile") or {}
    if (regulatory.get("sourceState") or profile.get("scope") != "whole_registered_site"
            or profile.get("status") not in ("ready", "partial")
            or (profile.get("householdScopeDiffers")
                and (profile.get("floorAreaScopeReview") or {}).get("status") != "confirmed")
            or not official_url(profile.get("sourceUrl")) or not fresh(profile.get("fetchedAt"), day)):
        return None
    if positive(far := profile.get("floorAreaRatio")) and not any(
            item.get("field") == "floorAreaRatio" for item in profile.get("fieldIssues", [])):
        return {"value": far, "sourceUrl": profile["sourceUrl"], "sourceLabel": "단지 전체 건축물대장"}
    return scoped_register_far(profile, day)


def _applicable_official_plan(model, entity):
    from redevelopment_planning import official_url

    data = model.get("redevelopmentPlanning") or {}
    plan = data.get("planning") or {}
    if (data.get("complexId") != str(entity.get("apartmentId") or "") or plan.get("dataStatus") != "ready"
            or plan.get("status") == "conflict" or plan.get("conflicts")):
        return None
    selected = plan.get("farAssessment") or {}
    basis = selected.get("basis")
    evidence = (plan.get("farEvidence") or {}).get(basis, {})
    sources = [source for source in evidence.get("sources", [])
               if source.get("verified") is True and official_url(source.get("url"))]
    if (basis not in PLAN_LABELS or not sources or not positive(selected.get("targetFar"))
            or selected.get("scope") not in ("project_only", "whole_site", "representative_parcel")):
        return None
    return {**selected, "sources": sources}


def _official_plan(selected, current, current_far):
    from redevelopment_planning import official_url

    if not isinstance(selected.get("stars"), int) or not 1 <= selected["stars"] <= 5:
        return None
    if selected.get("scope") == "project_only":
        basis = selected["basis"]
        baseline = selected.get("currentFarSource") or {}
        if not (basis == "approved" and official_url(baseline.get("sourceUrl")) and positive(baseline.get("currentFar"))
                and baseline["currentFar"] == selected.get("currentFar")):
            return None
        return selected
    if (not current_far or not math.isclose(current_far["value"], selected.get("currentFar") or 0, abs_tol=0.01)
            or (selected.get("scope") != "whole_site"
                and not (selected.get("scope") == "representative_parcel" and (current or {}).get("scope") == "whole_site"))):
        return None
    return {**selected, "currentFarSource": current_far}


def _with_official_assessment(result, official):
    from renewal_regulatory_assessment import reconstruction_headroom, reconstruction_headroom_stars
    growth = reconstruction_headroom(official["currentFar"], official["targetFar"])
    stars = reconstruction_headroom_stars(growth)
    official = {**official, "stars": stars, "growthPercent": growth,
                "scoreReason": f"현재 면적 대비 연면적 증가율은 {growth:.1f}%로, 재건축 별점은 {stars}점이에요."}
    label = "사업시행 인가 용적률" if official["scope"] == "project_only" else PLAN_LABELS[official["basis"]]
    direction, headline, reason = _assessment_copy(official["stars"], official["currentFar"],
                                                   official["targetFar"], label)
    return {**result, **official, "status": "ready", "legalMaximum": False, "approvedCapacity": official["basis"] == "approved",
            "sourceUrl": official["sources"][0]["url"], "sourceLabel": official["sources"][0].get("noticeNumber") or label,
            "direction": direction, "headline": headline, "reason": reason, "affectsOverallScore": False}


def _mixed_site_assessment(result, model, entity, current, regulatory, zones, proposed, day):
    from reconstruction_gap_evidence import reference_scenario
    from renewal_regulatory_assessment import site_assessment

    scenario = reference_scenario(entity, current, regulatory, zones, proposed, day) or {}
    if scenario:
        result["referenceScenario"] = scenario
    result["mixedZoning"] = True
    current_source = _verified_current_far(model, regulatory, day)
    if current_source:
        result.update(currentFar=current_source["value"], currentFarSource=current_source)
    far = result.get("currentFar")
    profile = model.get("profile") or {}
    land = profile.get("landAreaSqm")
    geometry_area = scenario.get("parcelAreaSqm")
    areas = scenario.get("zoneAreasSqm") or {}
    if areas:
        total = sum(areas.values())
        dominant = max(areas, key=areas.get)
        percentages = {zone: round(100 * area / total, 2) for zone, area in areas.items()}
        scenario["zoneSharesPercent"] = percentages
        result.update(dominantZone=dominant, dominantZoneSharePercent=percentages[dominant])

    if proposed:
        code, reason = "mixed_zone_change_pending", "현재 용도지역과 변경 예정 구역을 구분해야 비교 기준을 정할 수 있어요."
    elif scenario.get("boundaryStatus") != "matched_mixed":
        code, reason = "mixed_boundary_unverified", "용도지역은 둘 이상이에요. 지적도에서 각 구역이 차지하는 면적을 확인해야 해요."
    elif positive(land) and positive(geometry_area) and not math.isclose(land, geometry_area, rel_tol=0.01):
        code = "mixed_geometry_area_conflict"
        reason = (f"지적도 면적 {geometry_area:,.2f}".rstrip("0").rstrip(".")
                  + f"㎡와 건축물대장 대지면적 {land:,.2f}".rstrip("0").rstrip(".")
                  + "㎡가 달라 전체 대지에 적용할 용적률을 확인해야 해요.")
    elif current.get("scope") != "whole_site" or not positive(land) or not positive(geometry_area):
        code, reason = "mixed_site_building_scope", "대표 필지의 용도지역별 면적은 확인했어요. 대표 필지와 단지 전체 대지가 같은 범위인지 확인해야 해요."
    elif not math.isclose(sum(areas.values()), geometry_area, rel_tol=0.001):
        code, reason = "mixed_boundary_coverage_gap", "용도지역별 면적 합계와 지적도 면적이 달라 대지 전체의 경계를 확인해야 해요."
    elif (target := _weighted_residential_limit(areas)) is None:
        code, reason = "mixed_zone_limits_separate", "용도지역마다 적용 기준이 달라 구역별 건축 규모를 따로 확인해야 해요."
    elif far is None:
        code, reason = "mixed_current_far_unverified", "대지 기준 용적률은 계산했어요. 건축물대장에서 현재 용적률을 확인해야 별점을 매길 수 있어요."
        result.update(targetFar=target, areaWeighted=True, scope="whole_site")
        scenario["sources"] = [*(scenario.get("sources") or []), *MIXED_SOURCES]
    else:
        scenario["scope"] = "whole_site"
        scenario["sources"] = [*(scenario.get("sources") or []), *MIXED_SOURCES]
        site = site_assessment({"floorAreaRatio": far}, {}, {}, {"ordinaryFar": target, "scoreBasis": result["basis"]},
                               False, comparison={}, require_cap=True)
        direction, headline, reason = _assessment_copy(site["stars"], far, target, "면적 가중 법령상 최대 용적률")
        return {**result, "status": "ready", "scope": "whole_site", "areaWeighted": True, "targetFar": target,
                "differencePp": round(target - far, 2), "growthPercent": round((target - far) / far * 100, 2),
                "stars": site["stars"], "direction": direction, "headline": headline, "reason": reason,
                "scoreReason": site["scoreReason"], "siteAssessment": {**site, "title": headline,
                                                                         "headline": headline + " " + reason}}
    if far is not None:
        reason = f"현재 용적률은 {far:g}%예요. {reason}"
    return {**result, "needsReview": True, "reasonCode": code, "reason": reason,
            "headline": "재건축 사업성은 검토가 필요해요."}


def _shared_assessment(result, shared, zones, proposed, day):
    from parcel_zone_boundary import compare, CADASTRE_SOURCE, ZONING_SOURCE
    from renewal_regulatory_assessment import site_assessment
    from renewal_zoning_policy import NATIONAL_RANGES

    site_label = f'{shared["name"]} 공동 대지' if shared["name"] else "공동 대지"
    result.update(sharedSite=shared, scope="shared_registered_site")
    far = shared["currentFar"]
    target = None
    weighted = False
    if far:
        result.update(currentFar=far, currentFarSource={
            "sourceUrl": shared["sourceUrl"], "sourceLabel": "공동 대지 건축물대장",
        })
    if not shared["singleParcel"]:
        parcels = shared["verifiedParcels"]
        count = shared["parcelCount"]
        if count <= 1 or len(parcels) != count:
            reason = (f"대표·부속 필지 {count}곳 중 {len(parcels)}곳의 용도지역과 면적을 확인했어요."
                      if count > 1 else "건축물대장의 부속 필지 목록을 확인해야 최대 용적률을 계산할 수 있어요.")
        elif not shared["landAreaSqm"] or not math.isclose(
                sum(parcel["area"] for parcel in parcels), shared["landAreaSqm"], rel_tol=0.01):
            reason = "대표·부속 필지 면적의 합계와 건축물대장 대지면적이 달라 허용 범위를 확인해야 해요."
        else:
            areas = {}
            for parcel in parcels:
                zone = parcel["zone"]
                areas[zone] = areas.get(zone, 0) + parcel["area"]
            zones = list(areas)
            result.update(zones=zones, zoning=", ".join(zones))
            result["referenceScenario"] = {"scope": "shared_registered_site", "zoneAreasSqm": areas,
                "zoneLimits": {zone: NATIONAL_RANGES[zone][1] for zone in zones},
                "sources": [*shared["sources"], {"url": shared["parcelSourceUrl"], "label": "건축HUB 부속 지번"},
                    *({"url": parcel["sourceUrl"], "label": f'토지이음 {parcel["pnu"]}'} for parcel in parcels)],
                "landAreaSqm": shared["landAreaSqm"], "floorAreaForRatioSqm": shared["floorAreaForRatioSqm"],
                "affectsOverallScore": False}
            if len(zones) == 1:
                target = NATIONAL_RANGES[zones[0]][1]
                reason = "현재 용적률을 계산할 건축물대장 자료가 필요해요."
            else:
                reason = "전체 필지는 확인했어요. 용도지역별로 허용 기준이 달라 구역별 건축 범위를 확인해야 해요."
    else:
        geometry = compare(shared["pnu"], zones, day)
        areas = geometry.get("zoneAreasSqm") or {}
        area = geometry.get("parcelAreaSqm")
        text_lot = shared["verifiedParcels"][0] if shared["verifiedParcels"] else None
        if (not proposed and geometry.get("status") == "boundary_missing" and text_lot
                and (not zones or zones == [text_lot["zone"]])
                and shared["landAreaSqm"] and math.isclose(shared["landAreaSqm"], text_lot["area"], rel_tol=0.01)):
            zone = text_lot["zone"]
            zones = [zone]
            target = NATIONAL_RANGES[zone][1]
            result.update(zones=zones, zoning=zone, referenceScenario={
                "scope": "shared_registered_site", "zoneAreasSqm": {zone: text_lot["area"]},
                "zoneLimits": {zone: target}, "landAreaSqm": shared["landAreaSqm"],
                "floorAreaForRatioSqm": shared["floorAreaForRatioSqm"], "affectsOverallScore": False,
                "sources": [*shared["sources"], {"url": text_lot["sourceUrl"], "label": "토지이음 필지별 토지이용계획"}],
            })
            reason = "현재 용적률을 계산할 건축물대장 자료가 필요해요."
        elif not zones or proposed:
            reason = "공동 대지에 적용되는 현행 용도지역을 확인해야 최대 용적률을 계산할 수 있어요."
        elif geometry.get("status") not in ("matched_single", "matched_mixed"):
            reason = "공동 대지의 지적도와 용도지역 경계가 일치하는지 확인해야 해요."
        elif not area or not math.isclose(sum(areas.values()), area, rel_tol=0.001):
            reason = "용도지역 경계로 계산한 면적이 대지 전체를 충분히 덮는지 확인해야 해요."
        elif shared["landAreaSqm"] and not math.isclose(shared["landAreaSqm"], area, rel_tol=0.01):
            reason = "건축물대장과 지적도의 대지면적이 달라 같은 범위인지 확인해야 해요."
        else:
            footprint = shared.get("buildingFootprintSqm")
            if not shared.get("buildingCoverage") and not shared["landAreaSqm"] and positive(footprint):
                coverage = 100 * footprint / area
                if 0 < coverage <= 100:
                    shared["buildingCoverage"] = round(coverage, 2)
                    shared["coverageEvidence"] = {
                        "value": shared["buildingCoverage"], "estimated": False,
                        "method": "공동 건축물대장 건축면적 ÷ 연속지적도 대지면적",
                        "sourceUrls": [shared["sourceUrl"], CADASTRE_SOURCE],
                    }
            if not far and not shared["landAreaSqm"] and shared["floorAreaForRatioSqm"]:
                candidate = 100 * shared["floorAreaForRatioSqm"] / area
                if positive(candidate) and candidate <= 1800:
                    far = round(candidate, 2)
                    result.update(currentFar=far, currentFarSource={
                        "sourceUrl": shared["sourceUrl"],
                        "sourceLabel": "건축물대장 연면적·연속지적도 대지면적으로 계산",
                    })
            result["referenceScenario"] = {"scope": "shared_registered_site",
                "zoneAreasSqm": areas, "zoneLimits": {zone: NATIONAL_RANGES[zone][1] for zone in zones},
                "sources": [*shared["sources"], {"url": CADASTRE_SOURCE, "label": "국토교통부 연속지적도"},
                    {"url": ZONING_SOURCE, "label": "토지이음 용도지역 도형"}],
                "landAreaSqm": shared["landAreaSqm"] or area,
                "floorAreaForRatioSqm": shared["floorAreaForRatioSqm"],
                "affectsOverallScore": False}
            if len(areas) == 1:
                target = NATIONAL_RANGES[zones[0]][1]
            elif (weighted_target := _weighted_residential_limit(areas)) is not None:
                target = weighted_target
                weighted = True
                result["referenceScenario"]["sources"] += MIXED_SOURCES
            reason = ("용도지역마다 적용 기준이 달라 구역별 설계와 허용 범위를 먼저 확인해야 해요."
                      if target is None else "현재 용적률을 계산할 건축물대장 자료가 필요해요.")
    area_evidence = result.get("referenceScenario") or {}
    if len(zones) > 1 or len(area_evidence.get("zoneAreasSqm") or {}) > 1:
        result["mixedZoning"] = True
    if target is not None:
        result.update(targetFar=target, areaWeighted=weighted)
    if far is None or target is None:
        if far is None:
            from reconstruction_gap_evidence import reviewed_shared_far

            if far_reference := reviewed_shared_far(shared, day):
                shared["farReference"] = far_reference
            headline = f"{site_label}의 현재 용적률을 확인해야 해요."
        elif len((result.get("referenceScenario") or {}).get("zoneAreasSqm", {})) > 1:
            headline = f"{site_label}에 서로 다른 용도지역이 적용돼요."
        else:
            headline = f"{site_label}의 최대 용적률을 확인해야 해요."
        return {**result, "needsReview": True, "reasonCode": "shared_site_review", "reason": reason,
                "headline": headline}
    gap = round(target - far, 2)
    growth = round(100 * (target - far) / far, 2)
    site = site_assessment({"floorAreaRatio": far}, {}, {},
                           {"ordinaryFar": target, "scoreBasis": result["basis"]},
                           False, comparison={}, require_cap=True)
    stars = site["stars"]
    direction, headline, reason = _assessment_copy(stars, far, target)
    if not any(zone in ("제2종일반주거지역", "제3종일반주거지역", "준주거지역") for zone in zones):
        result["useRestriction"] = "공동주택 허용 용도와 지역 조례를 확인해야 해요."
    return {**result, "status": "ready", "stars": stars, "direction": direction, "reason": reason,
            "headline": headline, "differencePp": gap, "growthPercent": growth,
            "scoreReason": site["scoreReason"],
            "siteAssessment": {**site, "title": headline, "headline": headline + " " + reason}}


SPECIAL = "special_renewal_standard"
SPECIAL_LABEL = "특별정비 기준 용적률"


def evaluate(model, entity, *, day=None):
    day = day or dt.date.today()
    return _evaluate(model, entity, day, special_renewal_scenario.for_apartment(entity, model, day))


def _evaluate(model, entity, day, special):
    from renewal_regulatory_assessment import planning_zoning_evidence
    from renewal_zoning_policy import NATIONAL_RANGES, zone_parts
    from reconstruction_gap_evidence import reference_scenario, scoped_register_far, shared_register_site, verified_parcel_geometry

    regulatory = (model.get("aiReview") or {}).get("regulatoryComparison") or {}
    result = {"version": VERSION, "status": "insufficient", "basis": "national_residential_maximum",
              "legalMaximum": True, "stars": None, "approvedCapacity": False,
              "affectsOverallScore": False, "financialStatus": "not_assessed",
              "checkedAt": REVIEWED_AT.isoformat(), "sourceUrl": SOURCE["url"],
              "sourceLabel": SOURCE["label"], "conditions": CONDITIONS}

    def missing(code, reason):
        headlines = {
            "aggregate_identity": "재건축 건축 여건은 개별 단지로 확인할 수 있어요.",
            "partial_district": "구역 경계가 대표 필지 일부에만 겹쳐 단지 별점을 매기기 어려워요.",
            "statute_review_expired": "최신 법령 기준을 다시 확인해야 해요.",
            "verified_zoning_missing": "이 단지에 적용되는 용도지역을 확인해야 해요.",
            "representative_zoning_only": "대표 지번의 용도지역을 확인했어요.",
            "building_source_unavailable": "단지와 건축물대장의 범위를 맞춰야 해요.",
            "verified_current_far_missing": "단지 전체의 현재 용적률을 확인해야 해요.",
            "current_far_scope_differs": "현재 용적률이 어느 건물까지 포함하는지 확인해야 해요.",
            "register_title_area_disagrees": "대장마다 용적률 산정 면적이 달라요.",
        }
        return {**result, "needsReview": True, "reasonCode": code, "reason": reason,
                "headline": headlines[code]}

    if entity.get("aggregate") or entity.get("sectionIdentity"):
        return missing("aggregate_identity", "개별 단지의 주소와 건축 자료가 필요해요.")
    if not 0 <= (day - REVIEWED_AT).days <= 180:
        return missing("statute_review_expired", "최신 법령 기준을 다시 확인해야 해요.")
    if model.get("status") == "loading" or regulatory.get("sourceState") == "loading":
        return {**result, "status": "loading", "reasonCode": "source_loading",
                "headline": "법령 기준으로 비교할 단지 자료를 불러오고 있어요",
                "reason": model.get("reason") or "운영 공용 원본의 건축·용도지역 자료를 확인하고 있어요."}
    current = planning_zoning_evidence(entity, model, day) or verified_parcel_geometry(entity, model, day)
    zoning = current or {}
    zones, proposed = zone_parts(zoning.get("zones") or zoning.get("zoning"))
    result.update(zones=zones, zoning=zoning.get("zoning"), scope=zoning.get("scope"),
                  zoningSource=current)
    pnu = zoning.get("pnu") or (regulatory.get("parcel") or {}).get("pnu")
    if not pnu:
        from apartment_reconstruction import register_lookup_parcel
        from building_register_identity import pnu_variants

        parcel = register_lookup_parcel(entity)
        candidates = pnu_variants(entity, parcel, day=day) if parcel else []
        pnu = candidates[0] if candidates else None
    if (plan := _applicable_official_plan(model, entity)) and (official := _official_plan(
            plan, current, _verified_current_far(model, regulatory, day))):
        if official["basis"] != "upper" or not current or len(zones) != 1 or proposed:
            if current and (len(zones) != 1 or proposed):
                result["mixedZoning"] = True
            return _with_official_assessment(result, official)
    if special:
        from redevelopment_planning import identity, official_url
        fact = model.get("currentFloorAreaRatio") or {}
        target = special["facts"]["standardFar"]
        source = special["sourceUrl"]
        if special.get("inventoryPage") and special.get("ordinanceUrl"):
            source += "#page=" + str(special["inventoryPage"])
        plan_type = "공람안" if special.get("draft") else "기본계획"
        note = (f"{special['districtLabel']}의 {plan_type} 기준을 이 단지에 가정했어요. "
                "실제 용적률은 사업별 계획과 설계에 따라 달라져요.")
        result.update(basis=SPECIAL, legalMaximum=False, targetFar=target, scope="basic_plan_district",
                      sourceUrl=source,
                      sourceLabel=special["sourceLabel"], planDate=special["baseDate"],
                      conditions=note, comparisonNote=note, zoneNumber=special["zoneNumber"])
        if special.get("districtOnly"):
            return missing("partial_district", "구역 전체의 예시만 계산했어요. 단지 전체에 적용될지는 확인되지 않았어요.")
        if (regulatory.get("sourceState") or model.get("status") in
                ("stale", "connection_error", "invalid_source", "identity_unverified", "access_denied")):
            return missing("building_source_unavailable", "단지의 최신 건축 자료를 확인하지 못했어요.")
        if (identity(model.get("identity") or {}) != identity(entity) or fact.get("status") != "confirmed"
                or fact.get("scope") != "whole_registered_site" or not positive(fact.get("value"))
                or not official_url(fact.get("sourceUrl")) or (fact.get("asOf") or "") > day.isoformat()):
            return missing("verified_current_far_missing", "단지 전체의 현재 용적률이 확인되면 특별정비 기준과 비교해요.")
        result["currentFarSource"] = fact
        return _rate_site(result, regulatory, model.get("profile") or {}, entity, fact["value"], SPECIAL_LABEL)
    shared = shared_register_site(entity, model, pnu, day)
    # A newly fetched whole-site recap may cover multiple catalogue entries.
    # Keep it at that shared scope only when the same register and totals agree.
    profile = model.get("profile") or {}
    fact = model.get("currentFloorAreaRatio") or {}
    verified_group = (shared and profile.get("householdScopeDiffers")
                      and shared["memberCount"] > 1 and profile.get("registerId")
                      and shared.get("registerId") == profile["registerId"]
                      and profile.get("households") == shared["registeredHouseholds"] == shared["households"]
                      and shared.get("currentFar") and shared["currentFar"] == profile.get("floorAreaRatio")
                      and (not fact.get("value") or (fact.get("scope") == "shared_registered_site"
                           and fact["value"] == shared["currentFar"]))
                      and fact.get("reason") != "official_sources_disagree")
    if shared and (profile.get("scope") != "whole_registered_site" or verified_group):
        return _shared_assessment(result, shared, zones, proposed, day)
    if not current:
        return missing("verified_zoning_missing", "단지 주소와 연결되는 최신 용도지역 자료가 필요해요.")
    if len(zones) != 1 or proposed:
        return _mixed_site_assessment(result, model, entity, current, regulatory, zones, proposed, day)
    target = NATIONAL_RANGES[zones[0]][1]
    result.update(zone=zones[0], targetFar=target)
    if current.get("basis") == "reviewed_representative_parcel":
        return missing("representative_zoning_only", "단지 전체의 대지 범위를 확인하면 재건축 여력을 비교할 수 있어요.")
    if fact.get("reason") == "register_title_area_disagrees":
        return missing("register_title_area_disagrees", "총괄대장과 동별 대장의 면적을 각각 적용해 비교했어요.")
    observed = regulatory.get("observed") or {}
    evidence = regulatory.get("ratioEvidence") or {}
    profile = model.get("profile") or {}
    far = observed.get("floorAreaRatio")
    if (regulatory.get("sourceState") or model.get("status") in
            ("loading", "stale", "connection_error", "invalid_source", "identity_unverified", "access_denied")):
        if model.get("status") == "identity_unverified":
            scenario = reference_scenario(entity, current, regulatory, zones, proposed, day)
            if scenario:
                result["referenceScenario"] = scenario
        return missing("building_source_unavailable", profile.get("reason") or "현재 건축 자료의 연결 상태를 확인해야 해요.")
    if not positive(far) or evidence.get("floorAreaRatio", {}).get("estimated"):
        derived = None if model.get('currentFloorAreaRatio') is not None else scoped_register_far(profile, day)
        if derived:
            far = derived["value"]
            result["currentFarSource"] = derived
        else:
            scenario = reference_scenario(entity, current, regulatory, zones, proposed, day)
            if scenario:
                result["referenceScenario"] = scenario
            return missing("verified_current_far_missing", "건축물대장에서 확인한 현재 용적률이 필요해요.")
    if profile.get("floorAreaScopeReview") and current.get("scope") == "representative_parcel":
        return missing("representative_zoning_only", "대표 필지의 상한을 적용한 참고 비교예요. 단지 전체의 상한은 확인이 필요해요.")
    if profile.get("householdScopeDiffers") and not (
            profile.get("scope") == "whole_registered_site"
            and positive(profile.get("landAreaSqm")) and positive(profile.get("floorAreaForRatioSqm"))
            and math.isclose(far, 100 * profile["floorAreaForRatioSqm"] / profile["landAreaSqm"], abs_tol=0.1)):
        return missing("current_far_scope_differs", "현재 용적률의 건물 범위를 단지 전체와 맞춰야 해요.")
    result = _rate_site(result, regulatory, profile, entity, far, "법령상 최대 용적률")
    if zones[0] in ("제1종전용주거지역", "제1종일반주거지역"):
        result["useRestriction"] = "이 용도지역은 일반 규정상 아파트 신축이 제한돼 별도 요건을 확인해야 해요."
    elif not zones[0].endswith("주거지역"):
        result["useRestriction"] = "이 최대치는 건물 전체의 기준이에요. 공동주택 허용 용도와 주거 비율은 별도로 확인해야 해요."
    return result


def _rate_site(result, regulatory, profile, entity, far, label):
    from renewal_regulatory_assessment import density_peer_comparison, site_assessment
    observed = regulatory.get("observed") or {}
    evidence = regulatory.get("ratioEvidence") or {}
    target = result["targetFar"]
    measured = {"floorAreaRatio": far}
    coverage = observed.get("buildingCoverageRatio")
    if (positive(coverage) and coverage <= 100 and not evidence.get("buildingCoverageRatio", {}).get("estimated")
            and not (profile.get("floorAreaScopeReview") and profile.get("householdScopeDiffers"))):
        measured["buildingCoverageRatio"] = coverage
    peers = density_peer_comparison(entity, profile) if "buildingCoverageRatio" in measured else {}
    site = site_assessment(measured, {}, {}, {"ordinaryFar": target, "scoreBasis": result["basis"]},
                           False, comparison=peers, require_cap=True)
    stars = site["stars"]
    direction, headline, reason = _assessment_copy(stars, far, target, label)
    gap = round(target - far, 2)
    growth = round(100 * (target - far) / far, 2)
    result.update(status="ready", currentFar=far, differencePp=gap, growthPercent=growth,
                  stars=stars, direction=direction, headline=headline, reason=reason,
                  scoreReason=site["scoreReason"], coverageImpact=site["coverageImpact"],
                  peerSummary=peers.get("summary") if site["coverageImpact"] else None,
                  siteAssessment={**site, "title": headline, "headline": headline + " " + reason})
    return result


def apply(model, entity, *, day=None):
    """Keep plan/stage evidence intact and publish the same comparison everywhere."""
    day = day or dt.date.today()
    special = special_renewal_scenario.for_apartment(entity, model, day)
    assessment = _evaluate(model, entity, day, special)
    if model.get('currentFloorAreaRatio') is not None and assessment.get('referenceScenario') and not assessment.get('sharedSite'):
        scenario = assessment['referenceScenario']
        assessment['referenceScenario'] = {key: scenario[key] for key in ('zoneLimits', 'proposed', 'scope', 'pnu',
            'affectsOverallScore', 'boundaryStatus', 'zoneAreasSqm', 'parcelAreaSqm', 'zoneSharesPercent') if key in scenario}
    if (assessment["basis"] not in PLAN_LABELS and assessment["status"] != "loading"
            and (official := _applicable_official_plan(model, entity))):
        scope = official["scope"]
        reason = official.get("comparisonReviewReason") or (
            "확인된 고시는 대표 필지 기준이에요. 단지 전체에 적용되는 범위를 확인해야 별점을 매길 수 있어요."
            if scope == "representative_parcel" else
            "고시와 건축물대장의 대지 범위를 맞춰야 별점을 매길 수 있어요.")
        assessment = {**assessment, "status": "insufficient", "needsReview": True,
                      "reasonCode": "official_plan_comparison_unverified", "reason": reason,
                      "stars": None, "targetFar": None, "headline": "고시에서 용적률 기준을 확인했어요.",
                      "officialReference": {key: official[key] for key in ("basis", "scope", "targetFar", "sources")}}
        for key in ("siteAssessment", "direction", "scoreReason", "growthPercent", "differencePp"):
            assessment.pop(key, None)
    if assessment["status"] == "insufficient" and not special:
        from reconstruction_mixed_screening import evaluate as screening

        if preliminary := screening(model, assessment, entity, day or dt.date.today()):
            assessment["preliminaryReview"] = preliminary
    from reconstruction_advisory import supply
    if growth := supply(model, entity, day or dt.date.today()):
        assessment["supplyScenario"] = growth
    result = {**model, "statutoryAssessment": assessment}
    result.pop("specialRenewalScenario", None)
    if special:
        if (assessment["basis"] == SPECIAL and assessment.get("reasonCode") in
                ("building_source_unavailable", "verified_current_far_missing", "partial_district")
                and model.get("status") in ("identity_unverified", "no_records", "partial", "reference_partial", "ready")
                and not (model.get("aiReview") or {}).get("regulatoryComparison", {}).get("sourceState")
                and not assessment.get("officialReference")):
            special = special_renewal_scenario.with_reference_rating(special, entity, model, day)
        result["specialRenewalScenario"] = special
    if (fact := model.get('currentFloorAreaRatio')) is not None:
        from current_floor_area_ratio import with_scoped_evidence

        result['currentFloorAreaRatio'] = with_scoped_evidence(fact, assessment)
    review = dict(model.get("aiReview") or {})
    regulatory = dict(review.get("regulatoryComparison") or {})
    regulatory["statutoryAssessment"] = assessment
    regulatory.pop("coverageReference", None)
    observed = (regulatory.get("observed") or {}).get("buildingCoverageRatio")
    coverage = (regulatory.get("ratioEvidence") or {}).get("buildingCoverageRatio") or {}
    shared = assessment.get("sharedSite") or {}
    remodel = regulatory.get("remodelingAssessment") or {}
    from private_ratio_reference import reference, corroborated, reviewed_hogang

    extra = reference(entity, model, day or dt.date.today(), "coverage", result.get("currentFloorAreaRatio") or {})
    shared_coverage = shared.get("coverageEvidence")
    if shared and not shared.get("buildingCoverage") and extra and extra.get("scope") == "shared_member":
        if extra.get("sharedPnu") == shared.get("pnu") and reviewed_hogang(extra, entity):
            regulatory["coverageReference"] = extra
            shared_coverage = dict(extra, method="해당 단지 참고값")
    if (shared_coverage and remodel.get("scoreVersion") == "potential-v1"
            and not regulatory.get("sourceState")):
        from remodeling_assessment import potential

        floor = (remodel.get("highestResidentialFloors") or {}).get("value")
        buildings = remodel.get("buildingEvaluations") or []
        regulatory["remodelingAssessment"] = {**remodel,
            **potential(floor, shared_coverage["value"], buildings, legal_current=remodel.get("maxAddedFloors") is not None),
            "buildingCoverage": shared_coverage,
        }
    if (not shared and extra and extra.get("scope") != "shared_member"
            and (not observed or coverage.get("estimated") or corroborated(extra, entity)
                 or reviewed_hogang(extra, entity))):
        regulatory["coverageReference"] = extra
    if assessment["status"] == "ready" and assessment["basis"] in PLAN_LABELS:
        result["heading"] = assessment["headline"]
        regulatory.update(siteAssessment={**assessment, "title": assessment["headline"]}, headline=assessment["headline"])
    elif assessment["status"] == "ready":
        regulatory.update(siteAssessment=assessment["siteAssessment"], headline=assessment["headline"],
                          preferredMethod=None, selectionType="statutory_capacity_reference")
        reference_feasibility = {
            "version": "reconstruction-feasibility-v1", "status": "conditional",
            "basisKind": SPECIAL if assessment["basis"] == SPECIAL else "national_residential_maximum", "direction": assessment["direction"],
            "headline": assessment["headline"], "reason": assessment["reason"],
            "scopeNote": assessment["conditions"] if assessment["basis"] == SPECIAL
                else "공동 대지의 용도지역을 대조했어요." if assessment.get("sharedSite")
                else "대표 지번의 용도지역을 참고했어요." if assessment["scope"] == "representative_parcel"
                else "단지 전체 용도지역을 대조했어요.",
            "comparison": {"currentFloorAreaRatio": assessment["currentFar"],
                           "referenceFloorAreaRatio": assessment["targetFar"],
                           "differencePp": assessment["differencePp"]},
            "financialStatus": "not_assessed", "financialLimitation": assessment["conditions"] if assessment["basis"] == SPECIAL else CONDITIONS,
            "affectsOverallScore": False, "rating": None}
        # Keep a published project in its own scope. The statutory comparison
        # remains available alongside it as the general zoning reference.
        if (model.get("feasibility") or {}).get("basisKind") != "project_plan":
            result.update(heading=assessment["headline"], feasibility=reference_feasibility)
        if review.get("rating"):
            review["rating"] = {**review["rating"], "conclusionTitle": assessment["headline"]}
    elif (model.get("feasibility") or {}).get("basisKind") in ("national_residential_maximum", SPECIAL):
        result["feasibility"] = {"version": "reconstruction-feasibility-v1", "status": "loading" if assessment["status"] == "loading" else "unavailable",
                                 "basisKind": "national_residential_maximum", "rating": None,
                                 "headline": assessment["headline"], "reason": assessment["reason"],
                                 "affectsOverallScore": False, "financialStatus": "not_assessed"}
        if (regulatory.get("siteAssessment") or {}).get("scoreBasis") in ("national_residential_maximum", SPECIAL):
            regulatory["siteAssessment"] = None
    review["regulatoryComparison"] = regulatory
    result["aiReview"] = review
    return result
