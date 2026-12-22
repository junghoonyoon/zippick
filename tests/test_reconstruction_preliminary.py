"""Contract for provisional comparisons and district-level inventory."""
import copy
import datetime as dt

import pytest

import reconstruction_advisory as advisory
import reconstruction_mixed_screening as screening
from redevelopment_planning import identity

DAY = dt.date(2026, 12, 17)
SEOUL = {"apartmentId": "11230100000195", "province": "서울특별시", "district": "동대문구",
         "legalDong": "회기동", "jibun": "65", "name": "청량리신현대아파트", "households": 736}
SECOND, THIRD = "제2종일반주거지역", "제3종일반주거지역"


def sample():
    fact = {"status": "unconfirmed", "reason": "official_value_missing", "displayEvidence": {
        "kind": "reference", "value": 204, "sourceLabel": "KB부동산", "sourceUrl": "https://kbland.kr/c/1236",
        "asOf": "2026-11-21", "affectsScore": False}}
    model = {"status": "partial", "identity": identity(SEOUL), "currentFloorAreaRatio": fact,
             "planningReference": {"parcelAreaSqm": 32760, "checkedAt": "2026-11-15"},
             "redevelopmentPlanning": {"complexId": SEOUL["apartmentId"], "planning": {"dataStatus": "ready"}}}
    assessment = {"status": "insufficient", "reasonCode": "mixed_site_building_scope",
                  "scope": "representative_parcel", "zones": [SECOND, THIRD],
                  "zoningSource": {"parcelAreaSqm": 32760},
                  "referenceScenario": {"zoneLimits": {SECOND: 250, THIRD: 300},
                                        "boundaryStatus": "matched_mixed", "parcelAreaSqm": 32755,
                                        "zoneAreasSqm": {SECOND: 112, THIRD: 32643}}}
    return model, assessment


def test_hoegi_parcel_not_approved_capacity():
    model, a = sample()
    original = copy.deepcopy(model)
    p = screening.evaluate(model, a, SEOUL, DAY)
    assert p["target"]["low"] == 299.83 and p["target"]["basis"] == "parcel_area_weighted"
    assert p["verdict"]["referencePoints"] == 3
    assert p["preliminary"] and not p["affectsOverallScore"] and p["financialStatus"] == "not_assessed"
    assert original == model and "stars" not in a
    stage = advisory.stage_record(SEOUL, DAY)
    assert "자문" in stage["stageLabel"]
    s = advisory.supply(model, SEOUL, DAY)
    assert s["growthPercent"] == 32.34 and s["addedHouseholds"] == 238 and s["plannedHouseholds"] == 974
    assert "generalSaleHouseholds" not in s
    model["planningReference"]["parcelAreaSqm"] = 25000
    assert "growthPercent" not in advisory.supply(model, SEOUL, DAY)


def test_changdong_industrial_site_is_not_a_residential_approval():
    model, _ = sample()
    e = dict(SEOUL, apartmentId="11320100000430", district="도봉구", legalDong="창동",
             jibun="807", name="쌍용", households=1352)
    model["identity"] = identity(e)
    model["redevelopmentPlanning"]["complexId"] = e["apartmentId"]
    model["currentFloorAreaRatio"]["displayEvidence"].update(value=292, sourceUrl="https://kbland.kr/se/c/1183")
    a = {"status": "insufficient", "reasonCode": "verified_current_far_missing",
         "zones": ["준공업지역"], "scope": "representative_parcel"}
    p = screening.evaluate(model, a, e, DAY)
    assert p["verdict"]["currentFar"] == 292 and p["verdict"]["targetFar"] == 400
    assert p["verdict"]["referencePoints"] == 3 and "아파트" in p["useRestriction"]
    assert advisory.lookup(e, DAY) is None


def test_audited_reference_only_site_does_not_gain_stars_when_zoning_is_confirmed():
    entity = {"apartmentId": "11500120008576", "province": "서울특별시", "district": "강서구",
              "legalDong": "내발산동", "jibun": "735", "name": "청솔샤르망아파트", "households": 46}
    model, _ = sample()
    model["identity"] = identity(entity)
    evidence = model["currentFloorAreaRatio"]["displayEvidence"]
    evidence.update(value=245.55, sourceLabel="서울시 건축물 정보",
                    sourceUrl="https://openab.seoul.go.kr/build/detail.do?mgmBldrgstPk=101716744")
    assessment = {"status": "insufficient", "reasonCode": "verified_current_far_missing",
                  "zones": [SECOND], "scope": "representative_parcel"}

    review = screening.evaluate(model, assessment, entity, DAY)

    assert evidence["value"] == 245.55
    assert review["target"]["low"] == review["target"]["high"] == 250
    assert review["kind"] == "threshold"
    assert "verdict" not in review and not review["affectsOverallScore"]

    refreshed = screening.evaluate(model, assessment, entity, dt.date(2026, 12, 22))
    target = refreshed["target"]
    assert (target["low"], target["high"]) == (200, 300)
    assert target["basis"] == "audited_reference_range" and "250%" in target["note"]
    assert refreshed["kind"] == "threshold" and "verdict" not in refreshed
    assert not refreshed["affectsOverallScore"]

    other = dict(entity, jibun="736")
    model["identity"] = identity(other)
    unreviewed = screening.evaluate(model, assessment, other, DAY)
    assert unreviewed["verdict"]["referencePoints"] == 1


@pytest.mark.parametrize("change", [
    {"sourceUrl": "https://kbland.kr.example.org/c/1236"}, {"kind": "planned"},
    {"asOf": "2025-12-10"}, {"asOf": "2027-12-01"}, {"value": float("nan")},
    {"scope": "different_households"}, {"scope": "registered_building"}, {"scope": "shared_land"},
    {"numeratorAreaSqm": 10, "landAreaSqm": 300}, {"affectsScore": True}])
def test_unsafe_evidence_not_promoted(change):
    model, a = sample()
    model["currentFloorAreaRatio"]["displayEvidence"].update(change)
    assert "verdict" not in screening.evaluate(model, a, SEOUL, DAY)


@pytest.mark.parametrize("change", [{"boundaryStatus": "source_difference"}, {"parcelAreaSqm": 32700},
                                     {"proposed": True}, {"zoneAreasSqm": {SECOND: 32755}}])
def test_partial_coverage_does_not_generate_weighted_limit(change):
    model, a = sample()
    a["referenceScenario"].update(change)
    assert "verdict" not in screening.evaluate(model, a, SEOUL, DAY)


def test_avoid_cross_project_growth():
    model, a = sample()
    assert not advisory.lookup(dict(SEOUL, households=738), DAY)
    assert not advisory.lookup(dict(SEOUL, jibun="66"), DAY)
    assert not advisory.lookup(SEOUL, dt.date(2027, 3, 1))
    plan = model["redevelopmentPlanning"]["planning"]
    plan["project"] = dict(scope="integrated", plannedHouseholds=1600, projectName="공동")
    assert advisory.supply(model, SEOUL, DAY) is None
    plan["project"]["scope"] = "single_complex"
    assert advisory.supply(model, SEOUL, DAY)["addedHouseholds"] == 864
    plan["status"] = "conflict"
    assert not advisory.supply(model, SEOUL, DAY)
    assert "verdict" not in screening.evaluate(model, a, SEOUL, DAY)



def test_preloaded_project_index_has_same_stage():
    import apartment_development as development
    entity = dict(SEOUL, approvedAt="1989-05-26", cortarNo="1123010800", lawdCd="11230")
    direct = development.for_apartment(entity, day=DAY)
    batch = development.for_apartment(entity, day=DAY, registry=development.index())
    assert direct["status"] == batch["status"] == "confirmed"
    assert batch["projects"] == direct["projects"]
    assert batch["projects"][0]["matchedSubjectApartmentId"] == entity["apartmentId"]
