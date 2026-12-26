import datetime as dt
import json

import apartment_reconstruction
import reconstruction_gap_evidence as evidence
import reconstruction_statutory as statutory
import renewal_regulatory_assessment as regulatory
import shared_data
import parcel_zone_boundary

DAY = dt.date(2026, 11, 30)
ZONE = {"zoning": "제3종일반주거지역", "zones": ["제3종일반주거지역"], "scope": "representative_parcel"}
REGISTER_URL = "https://www.data.go.kr/data/15134735/openapi.do"


def test_ready_reference_uses_two_verified_areas_when_registered_ratio_is_missing(monkeypatch):
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *args: ZONE)
    profile = {"scope": "whole_registered_site", "status": "partial", "sourceUrl": REGISTER_URL,
               "fetchedAt": DAY.isoformat(), "landAreaSqm": 10_000, "floorAreaForRatioSqm": 16_100}
    model = {"status": "partial", "profile": profile, "aiReview": {"regulatoryComparison": {}}}
    result = statutory.evaluate(model, {}, day=DAY)
    assert result["status"] == "ready"
    assert result["currentFar"] == 161
    assert result["currentFarSource"]["sourceUrl"] == REGISTER_URL
    assert result["targetFar"] == 300
    assert result["affectsOverallScore"] is False
    profile["fieldIssues"] = [{"field": "floorAreaRatio", "code": "area_ratio_mismatch"}]
    assert statutory.evaluate(model, {}, day=DAY)["reasonCode"] == "verified_current_far_missing"


def test_mixed_zoning_lists_each_maximum_and_withholds_single_target(monkeypatch):
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *args: {
        **ZONE, "zones": ["제2종일반주거지역", "제3종일반주거지역"]})
    result = statutory.evaluate({}, {}, day=DAY)
    assert result["reasonCode"] == "mixed_boundary_unverified"
    assert result["referenceScenario"]["zoneLimits"] == {"제2종일반주거지역": 250, "제3종일반주거지역": 300}
    assert result["stars"] is None
    assert "targetFar" not in result


def test_parcel_geometry_requires_exact_identity_and_full_coverage(monkeypatch):
    identity = {"apartmentId": "fixture", "province": "서울특별시", "district": "도봉구", "legalDong": "창동", "jibun": "26"}
    parcel = {"sigunguCd": "11320", "bjdongCd": "10700", "platGbCd": "0", "bun": "0026", "ji": "0000"}
    monkeypatch.setattr(apartment_reconstruction, "register_lookup_parcel", lambda *_: parcel)
    geometry = {"parcelAreaSqm": 5000, "zoneAreasSqm": {"제3종일반주거지역": 5000},
                "zoningAsOf": DAY.isoformat(), "cadastreAsOf": DAY.isoformat()}
    monkeypatch.setattr(parcel_zone_boundary, "compare", lambda pnu, *_: geometry if pnu == "1132010700100260000" else {})
    model = {"identity": identity}
    assert evidence.verified_parcel_geometry(identity, model, DAY)["scope"] == "representative_parcel"
    assert evidence.verified_parcel_geometry({**identity, "jibun": "27"}, model, DAY) is None
    geometry["zoneAreasSqm"]["제3종일반주거지역"] = 4990
    assert evidence.verified_parcel_geometry(identity, model, DAY) is None


def test_discrepant_household_scopes_support_reference_only(tmp_path, monkeypatch):
    identity = {"apartmentId": "fixture", "province": "서울특별시", "district": "도봉구", "legalDong": "창동", "jibun": "26"}
    entity = {**identity, "households": 600}
    parcel = {"sigunguCd": "11320", "bjdongCd": "10700", "platGbCd": "0", "bun": "0026", "ji": "0000"}
    pnu = "1132010700100260000"
    monkeypatch.setattr(evidence, "_read", lambda _: {"sites": {"fixture": {
        "identity": identity, "pnu": pnu, "checkedAt": DAY.isoformat(), "sourceUrl": "https://www.dobong.go.kr/test",
        "sourceLabel": "공식 현황", "landAreaSqm": 30722.4, "households": 600, "residentialBuildingCount": 6}}})
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *args: ZONE)
    monkeypatch.setattr(apartment_reconstruction, "register_lookup_parcel", lambda *_: parcel)
    monkeypatch.setattr(shared_data, "cache_path", lambda name: tmp_path / name)
    def put(name, key, record_type, rows):
        data = {"records": {key: {"status": "ok", "snapshot": {"parcel": parcel, "fetchedAt": DAY.isoformat(),
            "sourceUrl": REGISTER_URL, "recordType": record_type, "records": rows, "totalCount": len(rows)}}}}
        (tmp_path / name).write_text(json.dumps(data))
    put(apartment_reconstruction.FACT_FILE, "1132010700000260000", "recap",
        [{"households": 660, "hhldCnt": 660, "bylotCnt": 0, "vlRatEstmTotArea": 65352.79}])
    put("building_register_crosschecks.json", "fixture", "title",
        [{"dongNm": f"{i}동", "mainPurpsCdNm": "공동주택", "hhldCnt": 100} for i in range(1, 7)])
    model = {"status": "identity_unverified", "aiReview": {"regulatoryComparison": {"parcel": {"pnu": pnu}}}}
    result = statutory.evaluate(model, entity, day=DAY)
    assert result["reasonCode"] == "building_source_unavailable"
    assert result["referenceScenario"]["currentFar"] == 212.72
    assert result["referenceScenario"]["affectsOverallScore"] is False
    assert result["stars"] is None
    assert result["referenceScenario"]["registerHouseholds"] == 660
    assert "referenceScenario" not in statutory.evaluate(model, {**entity, "jibun": "27"}, day=DAY)


def test_known_mixed_parcel_areas_explain_the_remaining_building_scope(monkeypatch):
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *args: {
        **ZONE, "zones": ["제1종일반주거지역", "제3종일반주거지역"]})
    monkeypatch.setattr(evidence, "reference_scenario", lambda *args: {
        "boundaryStatus": "matched_mixed",
        "zoneAreasSqm": {"제1종일반주거지역": 137.36, "제3종일반주거지역": 182068.17}})
    result = statutory.evaluate({}, {}, day=DAY)
    assert result["reasonCode"] == "mixed_site_building_scope"
    assert result["dominantZoneSharePercent"] == 99.92
    assert "구역별 면적을 확인해야" not in result["reason"]
    assert result["headline"] == "재건축 사업성은 검토가 필요해요."
    assert "대표 필지와 단지 전체" in result["reason"]
    assert result["stars"] is None


def test_shared_register_requires_exact_catalogue_members_and_keeps_site_totals(tmp_path, monkeypatch):
    identity = {"apartmentId": "subject", "province": "서울특별시", "district": "성북구", "legalDong": "돈암동", "jibun": "609-1"}
    subject = {**identity, "households": 1795}
    pnu = "1129010300106090001"
    parcel = {"sigunguCd": "11290", "bjdongCd": "10300", "platGbCd": "0", "bun": "0609", "ji": "0001"}
    key = "1129010300006090001"
    monkeypatch.setattr(apartment_reconstruction, "register_lookup_parcel", lambda *_: parcel)
    monkeypatch.setattr(apartment_reconstruction, "parcel", lambda *_: parcel)
    monkeypatch.setattr(shared_data, "cache_path", lambda name: tmp_path / name)
    monkeypatch.setattr(evidence, "_shared_catalogue", lambda *_: {(pnu, "가나다"): {"subject": {1795}, "other": {2134}}})
    row = {**parcel, "bldNm": "가나다아파트", "mgmBldrgstPk": "shared",
           "regstrKindCd": "1", "mainPurpsCdNm": "공동주택", "hhldCnt": 4515, "bylotCnt": 0,
           "platArea": 183281, "vlRatEstmTotArea": 506303.17}
    snapshot = {"sourceUrl": REGISTER_URL, "recordType": "recap", "parcel": parcel,
                "fetchedAt": DAY.isoformat(), "records": [row], "totalCount": 1}
    (tmp_path / apartment_reconstruction.FACT_FILE).write_text(json.dumps({
        "records": {key: {"status": "ok", "snapshot": snapshot}}}))
    model = {"identity": identity, "status": "identity_unverified"}
    monkeypatch.setattr(evidence, "_read", lambda *_: {})
    assert evidence.shared_register_site(subject, model, pnu, DAY) is None
    monkeypatch.setattr(evidence, "_read", lambda *_: {"sharedManagement": {pnu: {
        "registerName": "가나다", "name": "가나다아파트", "memberIds": ["subject", "other"],
        "households": 3929, "sourceUrl": "https://openapt.seoul.go.kr/openApt/index.do", "checkedAt": DAY.isoformat(),
    }}})
    shared = evidence.shared_register_site(subject, model, pnu, DAY)
    assert shared["households"] == 3929
    assert shared["registeredHouseholds"] == 4515
    assert shared["currentFar"] == 276.24
    assert evidence.shared_register_site({**subject, "households": 1796}, model, pnu, DAY) is None
    _first, _third = "제1종일반주거지역", "제3종일반주거지역"
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *args: {"pnu": pnu, "zones": [_first, _third]})
    monkeypatch.setattr(parcel_zone_boundary, "compare", lambda *_: {
        "status": "matched_mixed", "parcelAreaSqm": 182211.15,
        "zoningAsOf": DAY.isoformat(), "cadastreAsOf": DAY.isoformat(),
        "zoneAreasSqm": {_first: 137.36, _third: 182068.17},
    })
    result = statutory.evaluate(model, subject, day=DAY)
    assert result["status"] == "ready"
    assert result["scope"] == "shared_registered_site"
    assert result["areaWeighted"] is True
    assert result["targetFar"] == 299.92
    assert result["differencePp"] == 23.68
    assert result["affectsOverallScore"] is False

    # On refresh a recap can become available for all catalogue parts at once.
    # Only the matched group can keep its comparison, never an individual part.
    row["hhldCnt"] = 3929
    (tmp_path / apartment_reconstruction.FACT_FILE).write_text(json.dumps({
        "records": {key: {"status": "ok", "snapshot": snapshot}}}))
    profile = dict(scope="whole_registered_site", householdScopeDiffers=True,
                   registerId="shared", households=3929, floorAreaRatio=276.24)
    model.update(profile=profile, status="reference_partial")
    refreshed = statutory.evaluate(model, subject, day=DAY)
    assert refreshed["scope"] == "shared_registered_site"
    assert refreshed["stars"] == result["stars"]
    assert not refreshed["affectsOverallScore"]
    model["currentFloorAreaRatio"] = dict(status="confirmed", value=276.24, scope="shared_registered_site")
    assert statutory.evaluate(model, subject, day=DAY)["stars"] == result["stars"]
    for conflict in (dict(registerId="other"), dict(households=3930), dict(floorAreaRatio=200)):
        mismatch = statutory.evaluate(dict(model, profile={**profile, **conflict}), subject, day=DAY)
        assert mismatch.get("scope") != "shared_registered_site"


def test_multi_parcel_shared_site_requires_all_parcels_for_the_reference():
    shared = {"name": "같은 대지 아파트", "currentFar": 220, "sourceUrl": REGISTER_URL,
              "singleParcel": False, "parcelCount": 2, "landAreaSqm": 1000,
              "floorAreaForRatioSqm": 2200, "sources": [], "parcelSourceUrl": REGISTER_URL}
    parcels = [{"pnu": str(i), "area": 500, "zone": "제3종일반주거지역", "sourceUrl": REGISTER_URL} for i in range(2)]
    result = statutory._shared_assessment({"basis": "national_residential_maximum"},
                                          {**shared, "verifiedParcels": parcels[:1]}, [], False, DAY)
    assert "targetFar" not in result
    assert "2곳 중 1곳" in result["reason"]
    result = statutory._shared_assessment({"basis": "national_residential_maximum"},
                                          {**shared, "verifiedParcels": parcels}, [], False, DAY)
    assert result["targetFar"] == 300
    assert result["status"] == "ready"
    assert result["headline"] == "재건축 사업성은 보통이에요."
    assert result["reason"] == "법령상 최대 용적률 300%는 현재 용적률 220%보다 80%p 높아요."


def test_unnamed_shared_register_requires_both_official_totals():
    pnu = "1129010300106090001"
    parts = {pnu: {"a": {("", 120, 2)}, "b": {("", 300, 4)}}}
    record = {"hhldCnt": "420", "mainBldCnt": "6"}
    assert evidence._unnamed_members(parts, [pnu], record) == {"a": {120}, "b": {300}}
    assert evidence._unnamed_members(parts, [pnu], {**record, "mainBldCnt": "7"}) == {}
    assert evidence._unnamed_members(parts, [pnu], {**record, "hhldCnt": "421"}) == {}
    parts[pnu]["a"].add(("", 120, 3))
    assert evidence._unnamed_members(parts, [pnu], record) == {}

def test_single_parcel_text_covers_missing_geometry_but_never_overrides_a_conflict(monkeypatch):
    pnu = "1129010300106090001"
    zone = "제3종일반주거지역"
    lot = {"pnu": pnu, "zone": zone, "area": 10_000, "sourceUrl": "https://www.eum.go.kr/example"}
    shared = {"name": "아파트", "pnu": pnu, "currentFar": 200, "landAreaSqm": 10_000,
              "floorAreaForRatioSqm": 20_000, "sourceUrl": REGISTER_URL, "singleParcel": True,
              "verifiedParcels": [lot], "sources": []}
    monkeypatch.setattr(parcel_zone_boundary, "compare", lambda *_: {"status": "boundary_missing"})
    assert statutory._shared_assessment({"basis": "national_residential_maximum"}, shared, [zone], False, DAY)["targetFar"] == 300
    assert "targetFar" not in statutory._shared_assessment({}, shared, ["제2종일반주거지역"], False, DAY)
    assert "targetFar" not in statutory._shared_assessment({}, {**shared, "landAreaSqm": 12_000}, [zone], False, DAY)
    monkeypatch.setattr(parcel_zone_boundary, "compare", lambda *_: {"status": "source_difference"})
    assert "targetFar" not in statutory._shared_assessment({}, shared, [zone], False, DAY)

def test_mixed_single_site_uses_weighted_limit_only_with_matching_land(monkeypatch):
    zones = ["제1종일반주거지역", "제3종일반주거지역"]
    source = {"zones": zones, "scope": "whole_site"}
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *_: source)
    geometry = {"boundaryStatus": "matched_mixed", "parcelAreaSqm": 10000,
                "zoneAreasSqm": dict(zip(zones, [330, 9670]))}
    monkeypatch.setattr(evidence, "reference_scenario", lambda *_: geometry.copy())
    profile = {"scope": "whole_registered_site", "status": "ready", "fetchedAt": DAY.isoformat(),
               "sourceUrl": REGISTER_URL, "floorAreaRatio": 240, "landAreaSqm": 10000}
    model = {"profile": profile}
    rated = statutory.evaluate(model, {}, day=DAY)
    assert rated["areaWeighted"] and rated["status"] == "ready"
    assert rated["targetFar"] == 296.7
    assert rated["differencePp"] == 56.7
    assert rated["referenceScenario"]["zoneSharesPercent"] == {zones[0]: 3.3, zones[1]: 96.7}
    assert rated["affectsOverallScore"] is False
    profile["landAreaSqm"] = 11000
    wrong_area = statutory.evaluate(model, {}, day=DAY)
    assert wrong_area["reasonCode"] == "mixed_geometry_area_conflict"
    assert wrong_area["needsReview"] and wrong_area["currentFar"] == 240
    assert "targetFar" not in wrong_area and wrong_area["stars"] is None
    profile["landAreaSqm"] = 10000
    geometry["zoneAreasSqm"] = dict(zip(zones, [330.01, 9669.99]))
    assert statutory.evaluate(model, {}, day=DAY)["reasonCode"] == "mixed_zone_limits_separate"


def test_mixed_approved_project_uses_matching_official_project_baseline(monkeypatch):
    zones = ["제1종일반주거지역", "제3종일반주거지역"]
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *_: {"zones": zones})
    baseline = {"currentFar": 140, "sourceUrl": "https://www.seoul.go.kr/verified-baseline"}
    plan = {"dataStatus": "ready", "status": "approved_plan_verified",
            "farEvidence": {"approved": {"sources": [{"verified": True, "url": "https://www.seoul.go.kr/verified-notice"}]}},
            "farAssessment": {"basis": "approved", "targetFar": 300, "currentFar": 140, "differencePp": 160,
                              "scope": "project_only", "stars": 5, "currentFarSource": baseline}}
    model = {"redevelopmentPlanning": {"complexId": "", "planning": plan}, "profile": {"floorAreaRatio": 190}}
    result = statutory.apply(model, {}, day=DAY)["statutoryAssessment"]
    assert result["basis"] == "approved" and result["approvedCapacity"]
    assert result["currentFar"] == 140 and result["targetFar"] == 300
    assert "사업시행 인가 용적률" in result["reason"]
    baseline["currentFar"] = 139
    assert statutory.evaluate(model, {}, day=DAY)["stars"] is None

def test_archive_does_not_infer_missing_attached_count_for_other_registers(monkeypatch):
    pnu = "1141011700107400000"
    archive = {"archiveAsOf": DAY.isoformat(), "archiveSha256": {"recap": "a" * 64},
               "singleParcelRecaps": {pnu: {"registerId": "verified", "landAreaSqm": 12000,
                                          "attachedParcelCount": 0}}}
    monkeypatch.setattr(evidence, "_shared_inputs", lambda *_: archive)
    assert evidence.archive_confirms_single_parcel(pnu, "verified", 12000, DAY)
    assert not evidence.archive_confirms_single_parcel(pnu, "other", 12000, DAY)
    assert not evidence.archive_confirms_single_parcel(pnu, "verified", 14000, DAY)
    archive["archiveAsOf"] = "2025-10-31"
    assert not evidence.archive_confirms_single_parcel(pnu, "verified", 12000, DAY)

def test_verified_single_parcel_uses_archive_for_omitted_count_and_string_area(monkeypatch):
    datum = {"scope": "whole_registered_site", "fetchedAt": DAY.isoformat(), "landAreaSqm": 10000,
             "registerId": "test-register"}
    parcel = {"sigunguCd": "11410", "bjdongCd": "11700", "platGbCd": "0", "bun": "0740", "ji": "0000"}
    ref = {"pnu": "1141011700107400000", "parcelAreaSqm": 10000}
    row = {**parcel, "mgmBldrgstPk": datum["registerId"], "platArea": "10000.00"}
    snapshot = {"recordType": "recap", "fetchedAt": DAY.isoformat(), "sourceUrl": REGISTER_URL,
                "records": [row], "totalCount": 1}
    monkeypatch.setattr(apartment_reconstruction, "_read", lambda *_: {"records": {}})
    monkeypatch.setattr(apartment_reconstruction, "register_entry", lambda *_args, **_kw:
                        {"status": "ok", "snapshot": snapshot})
    monkeypatch.setattr(evidence, "archive_confirms_single_parcel",
                        lambda pnu, ident, land, day: pnu == ref["pnu"] and ident == datum["registerId"] and land == 10000)
    assert regulatory._verified_single_parcel({}, datum, ref, DAY)
    row["bylotCnt"] = "1"
    assert not regulatory._verified_single_parcel({}, datum, ref, DAY)
    row["bylotCnt"] = "0"
    assert regulatory._verified_single_parcel({}, datum, ref, DAY)

def test_mixed_screening_reports_map_area_gap_as_bounded_hypothesis():
    from reconstruction_mixed_screening import evaluate

    subject = {"apartmentId": "fixture", "province": "시", "district": "구", "legalDong": "동", "jibun": "1"}
    assessment = {"status": "insufficient", "mixedZoning": True, "scope": "whole_site", "currentFar": 270.96,
                  "referenceScenario": {"boundaryStatus": "matched_mixed", "zoneLimits": {"a": 200, "b": 300},
                                        "zoneAreasSqm": {"a": 8054.89, "b": 13396.94}}}
    model = {"identity": subject, "profile": {"landAreaSqm": 22868.2}}
    review = evaluate(model, assessment, subject, DAY)
    assert review["outcome"] == "no_increase"
    assert review["target"]["basis"] == "unmatched_area_scenario"
    assert review["target"]["low"] == 258.58
    assert review["target"]["high"] == 264.78
    assert review["differencePp"] == {"low": -12.38, "high": -6.18}
    assert review["current"]["quality"] == "confirmed"
    assert review["affectsOverallScore"] is False and "stars" not in review
    assert evaluate(model, assessment, {**subject, "jibun": "2"}, DAY) is None


def test_mixed_screening_respects_an_estimated_current_range(monkeypatch):
    from reconstruction_mixed_screening import evaluate
    import renewal_ratio_supplement

    entity = {"apartmentId": "test"}
    monkeypatch.setattr(renewal_ratio_supplement, "for_entity", lambda *_: {"floorAreaRatio": {
        "value": 250, "indicativeRange": [230, 275], "estimated": True, "checkedAt": DAY.isoformat()}})
    assessment = {"status": "insufficient", "mixedZoning": True, "scope": "representative_parcel",
                  "referenceScenario": {"zoneLimits": {"a": 200, "b": 300}}}
    result = evaluate({"identity": entity}, assessment, entity, DAY)
    assert result["kind"] == "zoning_range" and result["outcome"] == "zone_limits_separate"
    assert result["differencePp"] == {"low": -75, "high": 70}
    assert result["current"]["quality"] == "estimated"
    assert result["target"]["basis"] == "zone_limits_scenario"
    assert "verdict" not in result and not result["affectsOverallScore"]
    assert result["growthPercent"] == {"low": -27.27272727, "high": 30.43478261}


def test_mixed_zone_reference_requires_same_score_across_the_confirmed_limits():
    from reconstruction_mixed_screening import evaluate

    entity = {"apartmentId": "mixed", "province": "서울특별시", "district": "성동구",
              "legalDong": "금호동4가", "jibun": "800"}
    zones = ["제2종일반주거지역", "제3종일반주거지역"]
    zoning = {"scope": "whole_site", "sourceUrl": "https://www.eum.go.kr/verified",
              "asOf": DAY.isoformat(), "zones": zones}
    plan = {"dataStatus": "ready", "status": "current_only"}
    fact = {"status": "confirmed", "scope": "whole_registered_site", "value": 315,
            "sourceUrl": REGISTER_URL, "sourceLabel": "건축물대장", "asOf": DAY.isoformat()}
    assessment = {"status": "insufficient", "reasonCode": "mixed_boundary_unverified", "mixedZoning": True,
                  "zones": zones, "scope": "whole_site", "zoningSource": zoning}
    model = {"identity": entity, "currentFloorAreaRatio": fact, "redevelopmentPlanning": {"planning": plan}}

    review = evaluate(model, assessment, entity, DAY)
    assert review["target"]["basis"] == "zone_limits_same_rating"
    assert (review["target"]["low"], review["target"]["high"]) == (250, 300)
    assert review["verdict"]["referencePoints"] == 1
    assert review["affectsOverallScore"] is False
    fact["value"] = 220
    assert "verdict" not in evaluate(model, assessment, entity, DAY)
    fact["value"] = 315
    plan["matchedAreas"] = [{"type": "district_unit_plan"}]
    assert "verdict" not in evaluate(model, assessment, entity, DAY)


def test_reviewed_zoning_can_be_compared_with_exact_single_register_parcel():
    from reconstruction_mixed_screening import evaluate

    parcel = {"sigunguCd": "11200", "bjdongCd": "11200", "platGbCd": "0", "bun": "0900", "ji": "0000"}
    entity = {"apartmentId": "single", "province": "서울특별시", "district": "성동구",
              "legalDong": "금호동4가", "jibun": "900", "cortarNo": "1120011200"}
    zone = "제3종일반주거지역"
    zoning = {"scope": "representative_parcel", "basis": "reviewed_representative_parcel",
              "pnu": "1120011200109000000", "parcelAreaSqm": 10000,
              "sourceUrl": "https://www.eum.go.kr/verified", "asOf": DAY.isoformat(), "zones": [zone]}
    fact = {"status": "confirmed", "scope": "whole_registered_site", "value": 290,
            "sourceUrl": REGISTER_URL, "sourceLabel": "건축물대장", "asOf": DAY.isoformat()}
    profile = {"scope": "whole_registered_site", "registeredParcel": parcel,
               "singleRegisteredParcel": True, "landAreaSqm": 10000}
    assessment = {"status": "insufficient", "reasonCode": "representative_zoning_only",
                  "reason": "대표 필지 확인", "zones": [zone], "scope": "representative_parcel",
                  "zoningSource": zoning}
    model = {"identity": entity, "currentFloorAreaRatio": fact, "profile": profile,
             "redevelopmentPlanning": {"planning": {"dataStatus": "ready", "status": "current_only"}}}

    review = evaluate(model, assessment, entity, DAY)
    assert review["verdict"]["referencePoints"] == 1
    assert review["preliminary"] and not review["affectsOverallScore"]
    zoning["parcelAreaSqm"] = 9500
    assert "verdict" not in evaluate(model, assessment, entity, DAY)
    zoning["parcelAreaSqm"] = 10000
    zoning["pnu"] = "1120011200109000001"
    assert "verdict" not in evaluate(model, assessment, entity, DAY)


def test_raemian_seokgwan_scores_the_majority_zone_as_a_reference():
    from reconstruction_mixed_screening import evaluate
    from reconstruction_screening_jev import request

    subject = {"apartmentId": "11290120120780"}
    zone = "제3종일반주거지역"
    assessment = {"status": "insufficient", "scope": "representative_parcel", "currentFar": 230.37,
                  "dominantZone": zone, "dominantZoneSharePercent": 98.61,
                  "referenceScenario": {"boundaryStatus": "matched_mixed",
                                        "zoneLimits": {"제1종일반주거지역": 200, zone: 300}}}
    result = evaluate({"identity": subject}, assessment, subject, DAY)
    assert result["kind"] == "comparison" and not result["affectsOverallScore"]
    target = result["target"]
    assert target["basis"] == "majority_parcel_zone_reference" and target["zone"] == zone
    assert target["low"] == target["high"] == 300 and target["sharePercent"] == 98.61
    assert result["verdict"]["targetFar"] == 300 and result["verdict"]["referencePoints"] == 3
    assert result["differencePp"] == {"low": 69.63, "high": 69.63}
    assert request(result) is None
    assessment["dominantZone"] = "제1종일반주거지역"
    assert evaluate({"identity": subject}, assessment, subject, DAY)["verdict"]["targetFar"] == 200
    assessment["referenceScenario"]["proposed"] = True
    assert "verdict" not in evaluate({"identity": subject}, assessment, subject, DAY)
    assessment["referenceScenario"]["proposed"] = False
    assessment["dominantZoneSharePercent"] = 50
    split = evaluate({"identity": subject}, assessment, subject, DAY)
    assert split["kind"] == "zoning_range" and "verdict" not in split
    legacy = {**split, "kind": "comparison", "outcome": "varies", "verdict": {"targetFar": 200}}
    assert request(legacy) is None


def test_mixed_area_conflict_can_score_a_parcel_reference_when_official_scope_matches():
    from reconstruction_mixed_screening import evaluate

    entity = {"apartmentId": "fixture"}
    broad = "제3종일반주거지역"
    narrow = "제2종일반주거지역"
    zoning = {"scope": "whole_site", "parcelAreaSqm": 10_000}
    scenario = {"boundaryStatus": "matched_mixed", "parcelAreaSqm": 10_200,
                "zoneAreasSqm": {broad: 9180, narrow: 1020}, "zoneLimits": {broad: 300, narrow: 250}}
    assessment = {"status": "insufficient", "scope": "whole_site", "currentFar": 240,
                  "reasonCode": "mixed_geometry_area_conflict", "zoningSource": zoning,
                  "dominantZone": broad, "dominantZoneSharePercent": 90, "referenceScenario": scenario}
    plan = {"dataStatus": "ready", "status": "current_only", "matchedAreas": [],
            "spatialReviewReason": "whole_site_or_applicable_plan_unverified"}
    model = {"identity": entity, "profile": {"landAreaSqm": 10_000},
             "redevelopmentPlanning": {"planning": plan}}
    result = evaluate(model, assessment, entity, DAY)
    assert result["verdict"]["referencePoints"] == 3 and result["verdict"]["targetFar"] == 300
    assert not result["affectsOverallScore"]

    for conflict in ({"matchedAreas": [{"areaId": "plan"}]}, {"dataStatus": "stale"},
                     {"spatialReviewReason": "parcel_boundary_missing"}):
        changed = {**model, "redevelopmentPlanning": {"planning": {**plan, **conflict}}}
        assert evaluate(changed, assessment, entity, DAY)["kind"] == "zoning_range"
    for conflict in ({"districtPlanName": "다른 계획"}, {"parcelAreaSqm": 9000}):
        changed = {**assessment, "zoningSource": {**zoning, **conflict}}
        assert evaluate(model, changed, entity, DAY)["kind"] == "zoning_range"


def test_missing_verified_zoning_keeps_residential_sensitivity_out_of_scores():
    from reconstruction_mixed_screening import evaluate

    subject = {"apartmentId": "fixture", "province": "시", "district": "구", "legalDong": "동", "jibun": "1"}
    model = {"identity": subject}
    row = {"status": "insufficient", "reasonCode": "verified_zoning_missing", "currentFar": 260}
    result = evaluate(model, row, subject, DAY)
    assert result["kind"] == "comparison" and result["outcome"] == "varies"
    assert result["target"]["basis"] == "hypothetical_residential_zones"
    assert result["verdict"]["grade"] == "unfavorable" and result["verdict"]["targetFar"] == 200
    assert result["differencePp"] == {"low": -60, "high": 40}
    assert not result["affectsOverallScore"] and "stars" not in result


def test_missing_current_far_shows_exact_threshold_and_recent_section_shows_age(monkeypatch):
    from reconstruction_mixed_screening import evaluate
    import renewal_ratio_supplement

    subject = {"apartmentId": "fixture", "province": "시", "district": "구", "legalDong": "동", "jibun": "1"}
    monkeypatch.setattr(renewal_ratio_supplement, "for_entity", lambda *_: {})
    row = {"status": "insufficient", "scope": "representative_parcel", "zones": ["제3종일반주거지역"]}
    threshold = evaluate({"identity": subject}, row, subject, DAY)
    assert threshold["kind"] == "threshold" and threshold["current"] is None
    assert threshold["target"]["low"] == threshold["target"]["high"] == 300
    assert "대표 필지" in threshold["target"]["label"] and not threshold["affectsOverallScore"]
    section = {**subject, "sectionIdentity": {"name": "1단지"}, "approvedAt": f"{DAY.year}-01"}
    result = evaluate({"identity": section}, row, section, DAY)
    assert result["kind"] == "verified_facts" and result["outcome"] == "recently_completed"
    assert str(DAY.year) in result["detail"] and not result["affectsOverallScore"]


def test_verified_conditional_plan_has_priority_even_for_a_single_zone(monkeypatch):
    zone = "제2종일반주거지역"
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *_: {"zones": [zone], "scope": "whole_site"})
    subject = {"apartmentId": "fixture"}
    profile = {"scope": "whole_registered_site", "status": "ready", "fetchedAt": DAY.isoformat(),
               "sourceUrl": REGISTER_URL, "floorAreaRatio": 195}
    plan = {"dataStatus": "ready", "status": "conditional_upgrade_verified",
            "farEvidence": {"conditionalMax": {"sources": [{"verified": True, "url": "https://www.seoul.go.kr/verified-notice"}]}},
            "farAssessment": {"basis": "conditionalMax", "targetFar": 330, "currentFar": 195,
                              "differencePp": 135, "scope": "whole_site", "stars": 5}}
    model = {"profile": profile, "redevelopmentPlanning": {"complexId": "fixture", "planning": plan}}
    result = statutory.evaluate(model, subject, day=DAY)
    assert result["basis"] == "conditionalMax" and result["targetFar"] == 330 and result["stars"] == 4
    plan["farEvidence"]["conditionalMax"]["sources"][0]["verified"] = False
    assert statutory.evaluate(model, subject, day=DAY)["basis"] == "national_residential_maximum"

    subject.update(province="시", district="구", legalDong="동", jibun="1")
    model["identity"] = subject
    plan["farEvidence"]["conditionalMax"]["sources"][0]["verified"] = True
    plan["farAssessment"]["scope"] = "representative_parcel"
    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *_: {"zones": [zone], "scope": "representative_parcel"})
    result = statutory.apply(model, subject, day=DAY)["statutoryAssessment"]
    assert result["reasonCode"] == "official_plan_comparison_unverified" and result["stars"] is None
    assert result["preliminaryReview"]["target"]["low"] == 330
    assert result["preliminaryReview"]["differencePp"] == {"low": 135, "high": 135}
    assert not result["preliminaryReview"]["affectsOverallScore"]


def test_commercial_parcel_uses_verified_plan_ceiling_in_reference_scenario(monkeypatch):
    import renewal_ratio_supplement

    zone = "일반상업지역"
    monkeypatch.setattr(regulatory, "planning_zoning_evidence",
                        lambda *_: {"zones": [zone], "scope": "representative_parcel"})
    monkeypatch.setattr(renewal_ratio_supplement, "for_entity", lambda *_: {})
    subject = {"apartmentId": "fixture", "province": "시", "district": "구", "legalDong": "동", "jibun": "1"}
    source = {"verified": True, "url": "https://www.seoul.go.kr/verified-notice"}
    plan = {"dataStatus": "ready", "status": "designated",
            "farEvidence": {"upper": {"sources": [source]}},
            "farAssessment": {"basis": "upper", "targetFar": 504.54,
                              "scope": "representative_parcel", "stars": None}}
    comparison = {"ratioEvidence": {"floorAreaRatio": {
        "value": 277.18, "estimated": True, "sourceUrls": [REGISTER_URL]}}}
    model = {"identity": subject, "aiReview": {"regulatoryComparison": comparison},
             "redevelopmentPlanning": {"complexId": "fixture", "planning": plan}}

    result = statutory.apply(model, subject, day=DAY)["statutoryAssessment"]
    scenario = result["preliminaryReview"]
    assert result["needsReview"] and result["stars"] is None
    assert scenario["target"]["low"] == scenario["target"]["high"] == 504.54
    assert scenario["target"]["label"] == "대표 필지의 공식 상한 용적률"
    assert scenario["source"]["url"] == source["url"]
    assert result["affectsOverallScore"] is False and scenario["affectsOverallScore"] is False

    source["verified"] = False
    result = statutory.apply(model, subject, day=DAY)["statutoryAssessment"]
    assert result["preliminaryReview"]["target"]["low"] == 1300


def test_271_percent_lot_and_screening_share_the_unfavorable_threshold(monkeypatch):
    from reconstruction_mixed_screening import evaluate as screening

    monkeypatch.setattr(regulatory, "planning_zoning_evidence", lambda *_: ZONE)
    entity = {"apartmentId": "fixture", "province": "시", "district": "구", "legalDong": "동", "jibun": "1"}
    model = {"identity": entity, "aiReview": {"regulatoryComparison": {"observed": {"floorAreaRatio": 271.23}}}}
    assessment = statutory.evaluate(model, entity, day=DAY)
    assert assessment["targetFar"] == 300 and assessment["differencePp"] == 28.77
    assert assessment["growthPercent"] == 10.61 and assessment["stars"] <= 2
    assert assessment["headline"] == "재건축 사업성은 안 좋아요."
    assert "10.6%" in assessment["scoreReason"] and "2점" in assessment["scoreReason"]
    preview = screening(model, {**assessment, "status": "insufficient"}, entity, DAY)
    assert preview["outcome"] == "limited_increase" and "재건축 사업성은 안 좋아요." in preview["headline"]
    assert not preview["affectsOverallScore"] and "stars" not in preview


def test_verified_and_scenario_headroom_agree_at_all_four_thresholds():
    from reconstruction_mixed_screening import evaluate as screening

    entity = {"apartmentId": "fixture", "province": "시", "district": "구", "legalDong": "동", "jibun": "1"}
    for target, stars, wording in [(219.99, 1, "안 좋아요"), (220, 2, "안 좋아요"),
                                   (249.99, 2, "안 좋아요"), (250, 3, "보통이에요"),
                                   (299.99, 3, "보통이에요"), (300, 4, "좋아요"),
                                   (399.99, 4, "좋아요"), (400, 5, "좋아요")]:
        scored = regulatory.site_assessment({"floorAreaRatio": 200}, {}, entity,
            {"ordinaryFar": target, "scoreBasis": "national_residential_maximum"}, False, comparison={})
        preview = screening({"identity": entity}, {"status": "insufficient", "currentFar": 200,
            "referenceScenario": {"zoneLimits": {"zone": target}}}, entity, DAY)
        assert scored["stars"] == stars == preview["verdict"]["referencePoints"]
        assert preview["headline"].endswith(f"재건축 사업성은 {wording}.")
        assert not preview["affectsOverallScore"]


def test_two_zone_limits_keep_the_growth_range_without_a_single_grade():
    from reconstruction_mixed_screening import evaluate

    entity = {"apartmentId": "fixture", "province": "시", "district": "구", "legalDong": "동", "jibun": "1"}
    assessment = {"status": "insufficient", "currentFar": 200,
                  "referenceScenario": {"zoneLimits": {"a": 230, "b": 250}}}
    result = evaluate({"identity": entity}, assessment, entity, DAY)
    assert result["kind"] == "zoning_range"
    assert result["growthPercent"] == {"low": 15, "high": 25}
    assert "verdict" not in result and not result["affectsOverallScore"]
    assert "stars" not in result


def test_crossing_review_calls_jev_once_and_publishes_only_a_supported_reference(monkeypatch, tmp_path):
    import reconstruction_screening_jev as jev_review
    import typesafe_jev
    from types import SimpleNamespace

    monkeypatch.setattr(jev_review, "CACHE_PATH", tmp_path / "screening.json")
    monkeypatch.setattr(typesafe_jev, "configured", lambda: True)
    reference = {"kind": "comparison", "outcome": "varies", "affectsOverallScore": False,
                 "current": {"low": 180, "high": 220, "value": 200, "quality": "estimated"},
                 "target": {"low": 250, "high": 250, "basis": "designated_zone_reference"},
                 "verdict": {"method": "lowest_growth", "grade": "unfavorable", "currentFar": 220,
                             "targetFar": 250, "growthPercent": {"low": 13.63636364, "high": 38.88888889}}}
    assessment = {"scope": "representative_parcel", "reasonCode": "verified_current_far_missing",
                  "stars": None, "preliminaryReview": reference}
    model = {"identity": {"apartmentId": "private-id", "address": "private-address"},
             "statutoryAssessment": assessment,
             "aiReview": {"regulatoryComparison": {"statutoryAssessment": assessment}}}
    calls = []
    def post(*args, **kwargs):
        payload = kwargs["json"]
        calls.append(payload)
        assert "private-id" not in json.dumps(payload) and "private-address" not in json.dumps(payload)
        candidates = payload["state"]["items"][0]["evidence"]["candidates"]
        assert candidates["reported_estimate"] == {"currentFar": 200, "targetFar": 250,
                                                   "grade": "typical", "growthPercent": 25}
        assert payload["questions"]["item_0_verdict"]["type"] == "choice"
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"answers": {"item_0_verdict": {
            "type": "choice", "choice": "reported_estimate", "confidence": .90,
            "probabilities": {"reported_estimate": .95, "lower_growth": .04, "insufficient_evidence": .01}}}})
    monkeypatch.setattr(typesafe_jev.requests, "post", post)
    result = jev_review.review_report(model)["statutoryAssessment"]["preliminaryReview"]
    assert result["verdict"]["method"] == "jev" and result["verdict"]["referencePoints"] == 3 and result["verdict"]["grade"] == "typical"
    assert result["headline"].endswith("재건축 사업성은 보통이에요.")
    assert result["verdict"]["selectedGrowthPercent"] == 25
    assert not result["affectsOverallScore"] and assessment["stars"] is None
    assert jev_review.review_report(model)["statutoryAssessment"]["preliminaryReview"] == result
    assert len(calls) == 1

    different = {**reference, "target": {"low": 200,"high": 300,"basis": "hypothetical_residential_zones"}}
    item = jev_review.request(different)
    assert set(item["evidence"]["candidates"]) == {"lower_growth"}
    monkeypatch.setattr(jev_review, "_cached", lambda *_: {jev_review._key(item): {
        "choice": "insufficient_evidence", "confidence": .9,"probabilities": {"insufficient_evidence": .95}}})
    unresolved = jev_review.apply(different)
    assert unresolved["verdict"]["jevStatus"] == "uncertain"
    assert unresolved["verdict"]["method"] == "lowest_growth"


def test_shared_site_calculates_coverage_from_verified_single_parcel(monkeypatch):
    zone = "제3종일반주거지역"
    shared = {"name": "공동 단지", "pnu": "fixture", "currentFar": None,
              "buildingCoverage": None, "buildingFootprintSqm": 11514.91,
              "landAreaSqm": None, "floorAreaForRatioSqm": 156458.92,
              "sourceUrl": REGISTER_URL, "singleParcel": True, "verifiedParcels": [], "sources": []}
    monkeypatch.setattr(parcel_zone_boundary, "compare", lambda *_: {
        "status": "matched_single", "parcelAreaSqm": 67510.18, "zoneAreasSqm": {zone: 67510.18},
    })
    assessment = statutory._shared_assessment(
        {"basis": "national_residential_maximum"}, dict(shared), [zone], False, DAY)
    assert assessment["sharedSite"]["buildingCoverage"] == 17.06
    assert assessment["currentFar"] == 231.76
    assert assessment["stars"] == 3

    monkeypatch.setattr(parcel_zone_boundary, "compare", lambda *_: {"status": "source_difference"})
    assessment = statutory._shared_assessment({}, dict(shared), [zone], False, DAY)
    assert assessment["sharedSite"]["buildingCoverage"] is None


def test_whole_shared_site_references_do_not_apply_to_a_member_or_wrong_parcel():
    day = dt.date(2026, 12, 17)
    site = {"pnu": "1171011100100890000", "name": "", "households": 5540, "memberCount": 3}
    assert evidence.reviewed_shared_coverage(site, day)["value"] == 12
    far = evidence.reviewed_shared_far(site, day)
    assert far["value"] == 137 and far["affectsScore"] is False
    assert evidence.reviewed_shared_far({**site, "memberCount": 1}, day) is None
    assert evidence.reviewed_shared_far({**site, "households": 1848}, day) is None
    assert evidence.reviewed_shared_coverage({**site, "households": 1848}, day) is None
    assert evidence.reviewed_shared_coverage({**site, "pnu": "1171011100100900000"}, day) is None
    assert evidence.reviewed_shared_coverage(site, day + dt.timedelta(days=181)) is None

    joint = {"pnu": "1135010200105560000", "name": "월계1,2단지주공아파트",
             "households": 4300, "memberCount": 2, "parcelCount": 2,
             "sourceUrl": REGISTER_URL, "buildingFootprintSqm": 17084.88}
    assert evidence.reviewed_shared_coverage(joint, day)["value"] == 16.68
    assert evidence.reviewed_shared_coverage({**joint, "parcelCount": 1}, day) is None


def test_registered_block_references_bind_to_their_own_numbered_complex(monkeypatch, tmp_path):
    import site_far_evidence
    from redevelopment_planning import identity

    monkeypatch.setattr(shared_data, "cache_path", lambda name: tmp_path / name)
    archive = site_far_evidence._read(site_far_evidence.PATH, site_far_evidence.stamp(site_far_evidence.PATH))
    ids = ("41285120457797", "41285120457798")
    rows = {row["identity"]["apartmentId"]: row for row in archive.values() if row["identity"]["apartmentId"] in ids}
    assert rows[ids[0]]["proof"]["pk"] != rows[ids[1]]["proof"]["pk"]
    assert "고풍로 161" in rows[ids[0]]["proof"]["roadAddress"]
    assert "고풍로 109" in rows[ids[1]]["proof"]["roadAddress"]

    for own_id, other_id in (ids, ids[::-1]):
        row = rows[own_id]
        entity = row["identity"]
        model = {"identity": identity(entity), "status": "identity_unverified"}
        for day in (dt.date(2026, 12, 22), dt.date(2026, 12, 23)):
            value = site_far_evidence.lookup(entity, model, "identity_unverified", day)
            assert value and value["value"] == 239.99 and value["affectsScore"] is False
        assert evidence.reference_only_review(entity)

        changed = {**entity, "apartmentId": other_id}
        assert site_far_evidence.lookup(changed, {**model, "identity": identity(changed)}, "identity_unverified", dt.date(2026, 12, 22)) is None
