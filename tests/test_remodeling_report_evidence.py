from datetime import date

import renewal_regulatory_assessment as rules


DAY = date(2026, 11, 21)
RICENZ = {"apartmentId": "11710120099495", "name": "리센츠", "province": "서울특별시",
          "district": "송파구", "legalDong": "잠실동", "jibun": "22", "approvedAt": "2008-07-31"}


def test_collected_remodeling_facts_reach_the_regulatory_report():
    model = {"identity": RICENZ, "apartmentId": RICENZ["apartmentId"],
             "status": "identity_unverified", "profile": {}}
    review = rules.evaluate(RICENZ, model, day=DAY)
    assessment = review["remodelingAssessment"]
    assert assessment["stars"] == 4
    assert assessment["highestResidentialFloors"]["value"] == 33
    assert assessment["buildingCoverage"]["value"] == 15.17
    assert not assessment["buildingCoverage"]["estimated"]
    assert any(row["url"] == "https://www.data.go.kr/data/15106866/fileData.do" for row in review["sources"])


def test_remodeling_evidence_requires_an_exact_subject_and_current_snapshot():
    assert rules._remodeling_evidence(RICENZ, DAY)
    assert not rules._remodeling_evidence({**RICENZ, "jibun": "23"}, DAY)
    assert not rules._remodeling_evidence({**RICENZ, "sectionIdentity": "1"}, DAY)
    assert not rules._remodeling_evidence(RICENZ, date(2027, 11, 21))


def test_collected_floor_can_use_an_available_coverage_estimate():
    evidence = rules._remodeling_evidence(RICENZ, DAY)
    assessment = rules.remodeling_site_assessment(
        {"buildingCoverageRatio": 22.63}, {}, True, True,
        evidence={"floor": evidence["floor"]},
        coverage_evidence={"estimated": True, "sourceUrls": ["https://www.vworld.kr/"]},
    )
    assert assessment["stars"] == 3
    assert assessment["buildingCoverage"]["estimated"]
    assert assessment["buildingCoverage"]["value"] == 22.63


def test_missing_floor_or_coverage_does_not_invent_a_rating():
    evidence = rules._remodeling_evidence(RICENZ, DAY)
    assessment = rules.remodeling_site_assessment(
        {}, {}, True, True, evidence={"floor": evidence["floor"]},
    )
    assert assessment["stars"] is None
    assert assessment["highestResidentialFloors"]["value"] == 33
    assert "단지 전체 건폐율" in assessment["reason"]


def test_registered_current_coverage_precedes_a_collected_ratio():
    evidence = rules._remodeling_evidence(RICENZ, DAY)
    assessment = rules.remodeling_site_assessment(
        {"buildingCoverageRatio": 20, "maxFloors": 14}, {"floorScope": "all_residential_buildings"},
        True, True, evidence=evidence,
    )
    assert assessment["highestResidentialFloors"]["value"] == 14
    assert assessment["buildingCoverage"]["value"] == 20
    assert assessment["maxAddedFloors"] == 2
