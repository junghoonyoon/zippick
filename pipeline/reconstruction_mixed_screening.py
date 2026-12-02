"""Reconstruction screening for catalogued apartments without a verified comparison basis."""
import math

from redevelopment_planning import date, identity, official_url
from renewal_regulatory_assessment import fresh, number, reconstruction_headroom, reconstruction_headroom_stars, reconstruction_headroom_vote
from renewal_zoning_policy import NATIONAL_RANGES, NATIONAL_SOURCE


def _bounds(value):
    return value if number(value) and value <= 1800 else None


def _current(model, assessment, entity, day):
    if value := _bounds(assessment.get("currentFar")):
        source = assessment.get("currentFarSource") or {}
        url = source.get("sourceUrl")
        return {"low": value, "high": value, "value": value, "label": "현재 용적률", "quality": "confirmed",
                "sources": [{"url": url, "label": source.get("sourceLabel") or "건축물대장"}] if official_url(url) else []}
    if not entity.get("apartmentId"):
        return None
    profile = model.get("profile") or {}
    from reconstruction_gap_evidence import mixed_density_archive
    from reconstruction_statutory import _verified_current_far

    regulatory = (model.get("aiReview") or {}).get("regulatoryComparison") or {}
    if (official := _verified_current_far(model, regulatory, day)) and (value := _bounds(official.get("value"))):
        return {"low": value, "high": value, "value": value, "label": "현재 용적률", "quality": "confirmed",
                "sources": [{"url": official["sourceUrl"], "label": official.get("sourceLabel") or "건축물대장"}]}

    scenario = assessment.get("referenceScenario") or {}
    pnu = scenario.get("pnu") or (assessment.get("sharedSite") or {}).get("pnu")
    if prior := mixed_density_archive(entity, pnu, day):
        return prior
    far = _bounds(profile.get("floorAreaRatio"))
    url = profile.get("sourceUrl")
    if (far and profile.get("scope") == "whole_registered_site" and official_url(url)
            and profile.get("status") in ("ready", "partial") and fresh(profile.get("fetchedAt"), day)
            and not any(item.get("field") == "floorAreaRatio" for item in profile.get("fieldIssues", []))):
        return {"low": far, "high": far, "value": far, "label": "건축물대장에 적힌 용적률", "quality": "reference",
                "sources": [{"url": url, "label": "건축물대장"}],
                "note": "건축물대장의 수치예요. 비교하는 대지 범위와 일치하는지 확인이 필요해요."}
    from renewal_ratio_supplement import for_entity

    ratio = for_entity(entity).get("floorAreaRatio") or {}
    value = _bounds(ratio.get("value"))
    if not value or not fresh(ratio.get("checkedAt"), day):
        return None
    span = ratio.get("indicativeRange") or []
    low, high = span if len(span) == 2 and all(_bounds(x) for x in span) and span[0] <= value <= span[1] else (value, value)
    links = [{"url": url, "label": "용적률 참고 자료"} for url in ratio.get("sourceUrls", []) if official_url(url)]
    return {"low": low, "high": high, "value": value,
            "label": "추정한 현재 용적률" if ratio["estimated"] else "수집 자료의 현재 용적률",
            "quality": "estimated" if ratio["estimated"] else "reference", "sources": links,
            "note": ratio.get("method") or "별도로 수집한 참고 자료를 썼어요."}


def _same_registered_parcel_without_plan_overlap(model, assessment, land):
    zoning = assessment.get("zoningSource") or {}
    scenario = assessment.get("referenceScenario") or {}
    plan = (model.get("redevelopmentPlanning") or {}).get("planning") or {}
    areas = scenario.get("zoneAreasSqm") or {}
    mapped_land = number(scenario.get("parcelAreaSqm"))
    return (
        zoning.get("scope") == "whole_site"
        and number(land) and land == zoning.get("parcelAreaSqm")
        and not zoning.get("districtPlanName")
        and mapped_land and all(number(area) for area in areas.values())
        and math.isclose(sum(areas.values()), mapped_land, rel_tol=0.001)
        and plan.get("dataStatus") == "ready" and plan.get("status") == "current_only"
        and plan.get("spatialReviewReason") == "whole_site_or_applicable_plan_unverified"
        and plan.get("matchedAreas") == [] and not plan.get("synthetic") and not plan.get("conflicts")
    )


def _target(model, assessment):
    if official := assessment.get("officialReference"):
        basis = official["basis"]
        label = {
            "approved": "사업시행 인가 용적률",
            "conditionalMax": "조건부 최대 용적률",
            "upper": "공식 상한 용적률",
        }[basis]
        if official["scope"] == "representative_parcel":
            label = "대표 필지의 " + label
        value = official["targetFar"]
        return {"low": value, "high": value, "basis": "verified_plan_reference", "label": label,
                "note": assessment["reason"]}
    scenario = assessment.get("referenceScenario") or {}
    limits = scenario.get("zoneLimits") or {zone: NATIONAL_RANGES[zone][1]
             for zone in assessment.get("zones", []) if zone in NATIONAL_RANGES}
    limits = {zone: limit for zone, limit in limits.items() if number(limit)}
    if not limits:
        if assessment.get("reasonCode") == "verified_zoning_missing":
            residential = [NATIONAL_RANGES[f"제{level}종일반주거지역"][1] for level in (1, 2, 3)]
            return {"low": min(residential), "high": max(residential),
                    "label": "1~3종 일반주거지역 가정", "basis": "hypothetical_residential_zones",
                    "note": "이 단지의 용도지역 확인 전, 1~3종 일반주거지역의 법령상 상한을 각각 가정해 비교했어요."}
        return None
    if len(limits) == 1:
        value = next(iter(limits.values()))
        whole = assessment.get("scope") in ("whole_site", "shared_registered_site")
        return {"low": value, "high": value, "basis": "designated_zone_reference",
                "label": "법령상 최대 용적률" if whole else "대표 필지 용도지역의 법령상 최대",
                "note": "확인한 용도지역의 법령상 상한이에요. 정비계획이나 조례로 정해지는 실제 규모는 별도로 확인해요."}
    if (assessment.get("areaWeighted") and number(value := assessment.get("targetFar"))):
        return {"low": value, "high": value, "label": "단지 전체의 법령상 최대 용적률",
                "basis": "verified_weighted_limit",
                "note": "단지 전체에서 확인한 용도지역별 면적 비율로 계산했어요."}
    low, high = min(limits.values()), max(limits.values())
    areas = scenario.get("zoneAreasSqm") or {}
    land = (assessment.get("sharedSite") or {}).get("landAreaSqm") or (model.get("profile") or {}).get("landAreaSqm")
    if (not scenario.get("proposed") and number(land) and areas.keys() == limits.keys()
            and all(number(area) for area in areas.values())
            and assessment.get("scope") in ("whole_site", "shared_registered_site")):
        surveyed = sum(areas.values())
        accumulated = sum(areas[zone] * limits[zone] for zone in areas)
        if math.isclose(surveyed, land, rel_tol=0.01):
            value = round(accumulated / surveyed, 2)
            return {"low": value, "high": value, "label": "용도지역별 상한 합산 참고치",
                    "basis": "site_zone_areas",
                    "note": "각 용도지역의 면적에 일반 상한을 곱해 합산했어요. 구역별 실제 건축 조건은 별도로 적용돼요."}
        if (assessment.get("scope") == "whole_site" and scenario.get("boundaryStatus") == "matched_mixed"
                and 0 < (remaining := land - surveyed) <= land * 0.1):
            return {"low": round((accumulated + remaining * low) / land, 2),
                    "high": round((accumulated + remaining * high) / land, 2),
                    "label": "용도지역별 상한 합산 참고 범위", "basis": "unmatched_area_scenario",
                    "note": f"면적 차이 {remaining:,.2f}㎡에 가장 낮은 기준과 가장 높은 기준을 각각 적용해 봤어요."}
    zone = assessment.get("dominantZone")
    share = assessment.get("dominantZoneSharePercent")
    if (scenario.get("boundaryStatus") == "matched_mixed" and not scenario.get("proposed")
            and number(share) and 50 < share <= 100 and zone in limits):
        measured_majority = assessment.get("scope") == "representative_parcel"
        area_difference_reference = (
            assessment.get("reasonCode") == "mixed_geometry_area_conflict"
            and number(assessment.get("currentFar"))
            and zone.endswith("주거지역")
            and _same_registered_parcel_without_plan_overlap(model, assessment, land)
        )
        if measured_majority or area_difference_reference:
            limit = limits[zone]
            note = f"대표 필지의 {share:g}%를 차지하는 {zone}의 상한 {limit:g}%로 비교했어요."
            if area_difference_reference:
                note += " 지도와 대장의 면적 차이가 있어 단지 전체에 적용할 용적률은 확인이 필요해요."
            return {"low": limit, "high": limit, "basis": "majority_parcel_zone_reference",
                    "zone": zone, "sharePercent": share, "label": f"{zone} 상한 · 참고", "note": note}
    return {"low": low, "high": high, "label": "용도지역별 일반 상한의 범위", "basis": "zone_limits_scenario",
            "note": "확인한 용도지역의 가장 낮은 상한과 가장 높은 상한으로 경우를 나눠 봤어요. 단지 전체에 적용되는 수치는 확인이 필요해요."}


def evaluate(model, assessment, entity, day):
    if (assessment.get("status") != "insufficient" or not entity.get("apartmentId") or entity.get("aggregate")
            or identity(model.get("identity") or {}) != identity(entity)):
        return None
    if entity.get("sectionIdentity"):
        raw_approval = str(entity.get("approvedAt") or "")
        approval = date(raw_approval + "-01" if len(raw_approval) == 7 else raw_approval)
        if approval and 0 <= (day - approval).days < 3 * 365:
            return {"outcome": "recently_completed", "kind": "verified_facts", "affectsOverallScore": False,
                    "headline": "최근 준공한 단지라 재건축을 검토할 단계는 아니에요.",
                    "detail": f"사용승인은 {approval.year}년 {approval.month}월이에요. 기존 정비사업 수치는 사업구역 전체에 해당해요."}
        return {"outcome": "separate_site", "kind": "verified_facts", "affectsOverallScore": False,
                "headline": "이 단지는 건축 여력을 따로 봐야 해요.",
                "detail": "같은 사업의 다른 단지와 대지 범위가 달라요. 이 단지의 건축 대지와 적용 용적률을 대조해야 해요."}
    target = _target(model, assessment)
    official = assessment.get("officialReference") or {}
    current = None if official.get("scope") == "project_only" else _current(model, assessment, entity, day)
    source = next(iter(official.get("sources", [])), None)
    result = {"current": current, "target": target, "affectsOverallScore": False,
              "source": {"url": source["url"], "label": source.get("noticeNumber") or source.get("title") or "공식 고시"}
                        if source else NATIONAL_SOURCE}
    if target is None:
        return {**result, "outcome": "target_missing", "kind": "verified_facts",
                "headline": assessment["headline"], "detail": assessment.get("reason")}
    if target["basis"] == "zone_limits_scenario" and target["low"] < target["high"]:
        headline = "용도지역마다 기준이 달라 단지 전체에 적용할 용적률을 확인해야 해요."
        review = {**result, "kind": "zoning_range", "outcome": "zone_limits_separate", "headline": headline}
        if current:
            review["differencePp"] = {"low": round(target["low"] - current["high"], 2),
                                      "high": round(target["high"] - current["low"], 2)}
            review["growthPercent"] = {"low": reconstruction_headroom(current["high"], target["low"]),
                                       "high": reconstruction_headroom(current["low"], target["high"])}
        return review
    if current is None:
        return {**result, "outcome": "current_missing", "kind": "threshold",
                "headline": "고시에서 용적률 기준을 확인했어요." if official else "현재 용적률이 비교 기준보다 낮아야 늘릴 여지가 생겨요.",
                "detail": assessment["reason"] if official else
                          "현재 용적률은 확인이 필요해요. 표시된 수치와 비교하면 건축 여력을 가늠할 수 있어요."}
    low = round(target["low"] - current["high"], 2)
    high = round(target["high"] - current["low"], 2)
    low_growth = reconstruction_headroom(current["high"], target["low"])
    high_growth = reconstruction_headroom(current["low"], target["high"])
    lower_vote = reconstruction_headroom_vote(low_growth)
    points = reconstruction_headroom_stars(low_growth)
    crosses_grades = points != reconstruction_headroom_stars(high_growth)
    grade, wording = {
        -1: ("unfavorable", "안 좋아요"), 0: ("typical", "보통이에요"), 1: ("favorable", "좋아요"),
    }[lower_vote]
    if crosses_grades:
        outcome = "varies"
        prefix = "보수적으로 보면 "
    else:
        outcome = "no_increase" if high_growth <= 0 else "limited_increase" if lower_vote < 0 else "increase"
        prefix = ""
        if official.get("scope") == "representative_parcel":
            prefix = "대표 필지 기준으로 보면 "
        elif target["basis"] == "hypothetical_residential_zones":
            prefix = "일반주거지역으로 가정하면 "
    review = {**result, "outcome": outcome, "kind": "comparison",
            "headline": f"{prefix}재건축 사업성은 {wording}.",
            "differencePp": {"low": low, "high": high},
            "verdict": {"grade": grade, "referencePoints": points, "method": "lowest_growth" if crosses_grades else "same_grade",
                        "currentFar": current["high"], "targetFar": target["low"],
                        "growthPercent": {"low": low_growth, "high": high_growth}}}
    if crosses_grades:
        from reconstruction_screening_jev import apply

        return apply(review, scope=assessment.get("scope"), reason_code=assessment.get("reasonCode"))
    return review
