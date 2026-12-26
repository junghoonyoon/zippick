"""Reconstruction screening for catalogued apartments without a verified comparison basis."""
import math
from urllib.parse import parse_qs, urlsplit

from redevelopment_planning import date, identity, official_url
from renewal_regulatory_assessment import fresh, number, reconstruction_headroom, reconstruction_headroom_stars, reconstruction_headroom_vote
from renewal_zoning_policy import NATIONAL_RANGES, NATIONAL_SOURCE


def _bounds(value):
    return value if number(value) and value <= 1800 else None


def _display_reference(fact, model, assessment, entity, day):
    """Use a separately labelled scenario. Never promote a display value to an official fact."""
    from private_ratio_reference import provider, corroborated, reference

    e = fact.get("displayEvidence") or {}
    scope = e.get("scope")
    plan = (model.get("redevelopmentPlanning") or {}).get("planning") or {}
    reason = assessment.get("reasonCode")
    url = e.get("sourceUrl")
    label = e.get("sourceLabel")
    private = bool(label and label == provider(url) and e.get("kind") == "reference")
    zoning = assessment.get("zoningSource") or {}
    parcel_refresh_failed = model.get("planningReferenceStatus") == "stale"
    # A stored ratio can be compared after a parcel refresh fails if zoning was
    # independently resolved from a still-valid official source.
    independent_zoning = private and official_url(zoning.get("sourceUrl")) and fresh(zoning.get("asOf"), day)
    if (fact.get("status") != "unconfirmed" or e.get("kind") not in ("estimated", "reference")
            or e.get("affectsScore") is not False or not fresh(e.get("asOf"), day)
            or (model.get("status") not in ("ready", "partial", "no_records", "reference_partial", "identity_unverified")
                and not (private and model.get("status") in ("basis_missing", "not_collected")))
            or (parcel_refresh_failed and not independent_zoning)
            or not all(identity(entity).values()) or not entity.get("name")
            or reason not in ("verified_current_far_missing", "building_source_unavailable",
                              "mixed_site_building_scope", "mixed_current_far_unverified", "mixed_zone_limits_separate")
            or plan and (plan.get("dataStatus") != "ready" or plan.get("status") == "conflict" or plan.get("conflicts"))
            or (fact.get("reason") in ("register_conflict", "official_sources_disagree")
                and not (corroborated(e, entity) and e == reference(entity, model, day, "far", fact)))
            or scope not in (None, "registered_site", "registered_building", "permit")
            or scope == "registered_building" and not e.get("registerId")
            or assessment.get("sharedSite") or not assessment.get("zones")):
        return None
    value = _bounds(e.get("value"))
    if not label or not (private or official_url(url)) or not value or value < 10:
        return None
    if "landAreaSqm" in e or "numeratorAreaSqm" in e:
        land, area = number(e.get("landAreaSqm")), number(e.get("numeratorAreaSqm"))
        if not land or not area or not math.isclose(value, 100 * area / land, abs_tol=.01):
            return None
    kind = "추정" if e["kind"] == "estimated" else "참고"
    return {"low": value, "high": value, "value": value, "quality": e["kind"], "displayOnly": True,
            "label": "현재 용적률 " + kind + "값", "note": e.get("scopeNote"),
            "sources": [{"url": url, "label": label}]}


def _parcel_average(assessment, scenario, areas, limits):
    # This is a capacity scenario for the measured parcel, never a legal site determination.
    area = number(scenario.get("parcelAreaSqm"))
    recorded = number((assessment.get("zoningSource") or {}).get("parcelAreaSqm"))
    if (assessment.get("scope") != "representative_parcel" or scenario.get("proposed")
            or assessment.get("reasonCode") != "mixed_site_building_scope"
            or scenario.get("boundaryStatus") != "matched_mixed" or not area
            or areas.keys() != limits.keys() or len(areas) < 2
            or not all(number(size) and zone in NATIONAL_RANGES and NATIONAL_RANGES[zone][1] == limits[zone]
                       for zone, size in areas.items())
            or not math.isclose(sum(areas.values()), area, rel_tol=.001)
            or recorded and not math.isclose(recorded, area, rel_tol=.01)):
        return None
    avg = round(sum(size * limits[z] for z, size in areas.items()) / sum(areas.values()), 2)
    return {"low": avg, "high": avg, "basis": "parcel_area_weighted", "label": "대표 필지 면적 가중 참고치",
            "zoneAreasSqm": areas, "zoneLimits": limits,
            "note": "대표 필지에서 " + ", ".join(f"{z} {size:,.2f}㎡ × {limits[z]:g}%" for z, size in areas.items())
            + "를 합산한 뒤 면적 합계로 나눴어요. 단지 전체의 허용 용적률은 따로 확인해야 해요."}



def _current(model, assessment, entity, day):
    scope_review = (model.get("profile") or {}).get("floorAreaScopeReview") or {}
    fact = model.get("currentFloorAreaRatio") or {}
    profile = model.get("profile") or {}
    if (scope_review.get("status") in ("confirmed", "reference")
            and (fact.get("reason") == "register_title_area_disagrees" or fact.get("scope") == "whole_registered_site")
            and assessment.get("scope") in ("representative_parcel", "whole_site", None)
            and not assessment.get("sharedSite")
            and fresh(scope_review.get("asOf"), day) and fresh(profile.get("fetchedAt"), day)
            and official_url(scope_review.get("sourceUrl")) and official_url(profile.get("sourceUrl"))
            and all(_bounds(scope_review.get(key)) for key in ("registerFar", "titleFar"))):
        low, high = sorted([scope_review["registerFar"], scope_review["titleFar"]])
        note = ("총괄대장과 동별 대장의 면적이 달라 두 값으로 범위를 계산했어요."
                if scope_review["status"] == "reference" else "같은 대지에 있는 주거동과 총괄대장을 대조했어요.")
        return {"low": low, "high": high, "value": scope_review["registerFar"],
                "label": "대장 용적률", "quality": "reference", "displayOnly": True,
                "method": "registered_title_comparison", "note": note,
                "sources": [{"url": profile["sourceUrl"], "label": "총괄대장"},
                            {"url": scope_review["sourceUrl"], "label": "동별 건축물대장"}]}
    if value := _bounds(assessment.get("currentFar")):
        source = assessment.get("currentFarSource") or {}
        url = source.get("sourceUrl")
        return {"low": value, "high": value, "value": value, "label": "현재 용적률", "quality": "confirmed",
                "sources": [{"url": url, "label": source.get("sourceLabel") or "건축물대장"}] if official_url(url) else []}
    shared = assessment.get("sharedSite") or {}
    reference = shared.get("farReference") or {}
    if positive_far := _bounds(reference.get("value")):
        if (assessment.get("scope") == "shared_registered_site" and _bounds(assessment.get("targetFar"))
                and reference.get("kind") == "reference" and reference.get("affectsScore") is False):
            return {"low": positive_far, "high": positive_far, "value": positive_far,
                    "label": "공동 대지 용적률 참고값", "quality": "reference", "displayOnly": True,
                    "note": reference.get("scopeNote"), "sources": []}
    fact = model.get('currentFloorAreaRatio')
    zoning = assessment.get("zoningSource") or {}
    if (fact or {}).get("status") != "confirmed" and zoning.get("basis") == "verified_register_parcel_link":
        proof = zoning.get("registeredFarReference") or {}
        if (zoning.get("scope") == "whole_site" and (value := _bounds(proof.get("value")))
                and fresh(proof.get("asOf"), day) and official_url(proof.get("sourceUrl"))):
            return {"low": value, "high": value, "value": value, "quality": "reference", "displayOnly": True,
                    "label": "사용승인 후 건축물대장 용적률",
                    "sources": [{"url": proof["sourceUrl"], "label": "건축물대장 총괄표제부"}]}
    if fact is not None:
        if fact['status'] != 'confirmed' or fact['scope'] != 'whole_registered_site':
            return _display_reference(fact, model, assessment, entity, day)
        value = fact['value']
        return {'low': value, 'high': value, 'value': value, 'quality': 'confirmed',
                'label': '현재 용적률', 'sources': [{'url': fact['sourceUrl'], 'label': fact['sourceLabel']}]}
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


def _no_known_plan_overlap(model, zoning):
    plan = (model.get("redevelopmentPlanning") or {}).get("planning") or {}
    return (plan.get("dataStatus") == "ready" and plan.get("status") == "current_only"
            and not plan.get("synthetic") and not plan.get("matchedAreas") and not plan.get("conflicts")
            and not zoning.get("districtPlanName"))


def _same_single_parcel(entity, model, zoning, day):
    from building_register_identity import pnu_variants
    from reconstruction_gap_evidence import CATALOGUE_PATH, _catalogue_indexes
    from renewal_regulatory_assessment import stamp

    profile = model.get("profile") or {}
    fact = model.get("currentFloorAreaRatio") or {}
    land = number(profile.get("landAreaSqm"))
    url = zoning.get("sourceUrl") or ""
    if not official_url(url) or not fresh(zoning.get("asOf"), day):
        return False
    ids = [zoning["pnu"]] if zoning.get("pnu") else parse_qs(urlsplit(url).query).get("pnu", [])
    if not (profile.get("singleRegisteredParcel") is True and profile.get("registeredParcel")
            and profile.get("scope") == "whole_registered_site"
            and fact.get("status") == "confirmed" and fact.get("scope") == "whole_registered_site"
            and official_url(fact.get("sourceUrl")) and fresh(fact.get("asOf"), day)
            and land and land == number(zoning.get("parcelAreaSqm")) and len(ids) == 1):
        return False
    lots = pnu_variants(entity, profile["registeredParcel"], day=day)
    shared_lots = _catalogue_indexes(stamp(CATALOGUE_PATH))[1]
    return ids[0] in lots and not any(pnu in shared_lots for pnu in lots)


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
        stored = model.get("registerParcelEvidence") or {}
        stored_zones = stored.get("zoneNames") or []
        if (len(stored_zones) == 1 and stored_zones[0] in NATIONAL_RANGES and not stored.get("districtPlanName")
                and (model.get("profile") or {}).get("floorAreaScopeReview")):
            value = NATIONAL_RANGES[stored_zones[0]][1]
            return {"low": value, "high": value, "basis": "retained_parcel_reference",
                    "label": "마지막으로 확인한 대표 필지의 상한",
                    "note": "토지 자료 갱신에 실패해 마지막으로 확인한 대표 필지 기준을 참고했어요."}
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
    if weighted := _parcel_average(assessment, scenario, areas, limits):
        return weighted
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
    zoning = assessment.get("zoningSource") or {}
    zoning_basis = zoning.get("basis")
    scoped_zoning = zoning_basis in ("verified_register_parcel_link", "reviewed_representative_parcel")
    if (assessment.get("status") != "insufficient" or not (entity.get("apartmentId") or scoped_zoning)
            or entity.get("aggregate") or identity(model.get("identity") or {}) != identity(entity)):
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
    parcel_comparison = (
        assessment.get("reasonCode") == "representative_zoning_only"
        and target and target["basis"] == "designated_zone_reference"
        and _no_known_plan_overlap(model, zoning) and _same_single_parcel(entity, model, zoning, day)
    )
    use_current = official.get("scope") != "project_only" and (
        zoning_basis != "reviewed_representative_parcel" or parcel_comparison)
    current = _current(model, assessment, entity, day) if use_current else None
    if current and current.get("method") == "registered_title_comparison":
        plan = (model.get("redevelopmentPlanning") or {}).get("planning") or {}
        if (not target or target["basis"] not in ("designated_zone_reference", "retained_parcel_reference")
                or plan.get("status") == "conflict" or plan.get("conflicts")
                or plan.get("matchedAreas") or (assessment.get("zoningSource") or {}).get("districtPlanName")):
            current = None
    if use_current and current is None and target and target["low"] == target["high"]:
        from renewal_title_evidence import lookup
        current = lookup(entity, model, assessment, day)
    from reconstruction_gap_evidence import audited_target_range, reference_only_review

    reviewed = reference_only_review(entity)
    if reviewed and (current or {}).get("displayOnly"):
        current = None
    prior = audited_target_range(entity, day) if reviewed and not official else None
    if target and prior and (target["low"], target["high"]) != prior[:2]:
        low, high, as_of = prior
        latest = f'{target["low"]:g}%' if target["low"] == target["high"] else f'{target["low"]:g}%~{target["high"]:g}%'
        return {
            "kind": "threshold", "outcome": "reference_only", "current": current,
            "target": {"low": low, "high": high, "basis": "audited_reference_range",
                       "label": "검사 당시 비교 범위", "asOf": as_of.isoformat(),
                       "note": f"{as_of.month}월 {as_of.day}일 검사 때 사용한 범위예요. 최근 자료의 참고 기준은 {latest}예요."},
            "headline": "용적률을 참고 범위와 비교했어요.",
            "affectsOverallScore": False, "source": NATIONAL_SOURCE,
        }
    source = next(iter(official.get("sources", [])), None)
    result = {"current": current, "target": target, "affectsOverallScore": False,
              "source": {"url": source["url"], "label": source.get("noticeNumber") or source.get("title") or "공식 고시"}
                        if source else NATIONAL_SOURCE}
    if target is None:
        return {**result, "outcome": "target_missing", "kind": "verified_facts",
                "headline": assessment["headline"], "detail": assessment.get("reason")}
    same_zone_rating = False
    if target["basis"] == "zone_limits_scenario" and target["low"] < target["high"]:
        headline = "용도지역마다 기준이 달라 단지 전체에 적용할 용적률을 확인해야 해요."
        review = {**result, "kind": "zoning_range", "outcome": "zone_limits_separate", "headline": headline}
        if current:
            review["differencePp"] = {"low": round(target["low"] - current["high"], 2),
                                      "high": round(target["high"] - current["low"], 2)}
            review["growthPercent"] = {"low": reconstruction_headroom(current["high"], target["low"]),
                                       "high": reconstruction_headroom(current["low"], target["high"])}
            fact = model.get("currentFloorAreaRatio") or {}
            same_zone_rating = (
                assessment.get("reasonCode") == "mixed_boundary_unverified"
                and not (assessment.get("referenceScenario") or {}).get("proposed")
                and fact.get("status") == "confirmed" and fact.get("scope") == "whole_registered_site"
                and current.get("quality") == "confirmed" and official_url(fact.get("sourceUrl"))
                and fresh(fact.get("asOf"), day) and _no_known_plan_overlap(model, zoning)
                and (zoning.get("scope") == "whole_site" or _same_single_parcel(entity, model, zoning, day))
                and reconstruction_headroom_stars(review["growthPercent"]["low"])
                    == reconstruction_headroom_stars(review["growthPercent"]["high"])
            )
        if not same_zone_rating:
            return review
        note = (f"확인된 상한 {target['low']:g}~{target['high']:g}% 범위에서 별점이 같아요. "
                "그림은 가장 낮은 상한을 적용했어요.")
        target = {**target, "basis": "zone_limits_same_rating", "label": "용도지역 상한 범위의 하단", "note": note}
        result["target"] = target
    if current is None:
        return {**result, "outcome": "current_missing", "kind": "threshold",
                "headline": ("고시에서 용적률 기준을 확인했어요." if official else
                             "대표 지번의 용도지역과 용적률 기준을 확인했어요."
                             if zoning_basis == "reviewed_representative_parcel" else
                             "현재 용적률이 비교 기준보다 낮아야 늘릴 여지가 생겨요."),
                "detail": assessment["reason"] if official or zoning_basis == "reviewed_representative_parcel" else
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
    if current.get("displayOnly") or target["basis"] == "parcel_area_weighted":
        review.update(preliminary=True, financialStatus="not_assessed",
                      headline=f"예비평가에서 연면적 증가 여력은 {wording}.")
        if any(not z.endswith("주거지역") for z in assessment.get("zones", [])):
            review["useRestriction"] = "건물 전체의 상한이에요. 아파트에 허용되는 규모는 조례와 정비계획에 따라 달라져요."
    if current.get("method") == "registered_title_comparison":
        scope_note = "대표 필지의 상한을 적용한 참고 평가예요." if assessment.get("scope") != "whole_site" else target["note"]
        review["detail"] = f"{current['note']} {scope_note}"
        review["headline"] = ("재건축으로 늘릴 수 있는 면적이 적어요." if lower_vote < 0
                              else "재건축으로 늘릴 수 있는 면적이 보통이에요." if lower_vote == 0
                              else "재건축으로 늘릴 수 있는 면적이 큰 편이에요.")
        return review
    if same_zone_rating or parcel_comparison:
        review.update(preliminary=True, financialStatus="not_assessed",
                      detail=target["note"] if same_zone_rating else
                      "대장과 필지의 지번과 면적을 대조했어요. 대표 필지의 일반 상한을 적용한 참고 평가예요.",
                      headline=f"참고 기준에서 연면적 증가 여력은 {wording}.")
    if current.get("registerIds"):
        review["useRestriction"] = (current["note"] + " " + review.get("useRestriction", "")).strip()
    if crosses_grades:
        from reconstruction_screening_jev import apply

        return apply(review, scope=assessment.get("scope"), reason_code=assessment.get("reasonCode"))
    return review
