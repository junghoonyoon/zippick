import json

import pytest

import apartment_reconstruction
import naver_complex_details
import real_estate_search
from test_report_loading import run_js


@pytest.mark.parametrize(("query", "code", "dong", "lot", "complex_no", "far", "coverage", "zone"), [
    ("마포태영", "11440100000713", "대흥동", "660", "1147", 344, 22, "제3종일반주거지역"),
    ("창전동 태영", "11440100050801", "창전동", "439", "3441", 281, 18, "제2종일반주거지역"),
])
def test_reviewed_naver_density_in_report_and_search(query, code, dong, lot, complex_no, far, coverage, zone):
    for results in (real_estate_search.suggest_apartments(query), real_estate_search.suggest_entities(query)):
        assert [(row["apartmentId"], row["legalDong"], row["jibun"]) for row in results] == [(code, dong, lot)]

    entity = real_estate_search.CATALOGUE_BY_ID[code]
    wrong_lot = {**entity, "jibun": "1"}
    assert naver_complex_details.for_entity(wrong_lot) is None
    model = apartment_reconstruction.analyze(entity, entry={}, context={})
    detail = model["naverComplexDetails"]
    assert (detail["floorAreaRatio"], detail["buildingCoverageRatio"], detail["zoneName"]) == (far, coverage, zone)
    assert detail["sourceUrl"] == f"https://fin.land.naver.com/complexes/{complex_no}"

    run_js(["reportDensityHtml", "zippickReconstructionModel", "zippickCurrentFarDisplay",
            "zippickReconstructionPlanningData", "zippickPlanningHtml"], f"""
const item = {json.dumps({"apartmentId": code, "legalDong": dong, "jibun": lot, "reconstructionConditions": model})};
const esc = String;
const zippickReconstructionSourceIsOfficial = () => true;
const current = zippickCurrentFarDisplay(item.reconstructionConditions);
assert.match(reportDensityHtml(item), /용적률 {far}%.*건폐율 {coverage}%/);
assert.equal(reportDensityHtml({{...item, jibun: "1"}}), "");
const table = zippickPlanningHtml(zippickReconstructionPlanningData(item.reconstructionConditions), {{}}, "", null, false, current);
assert.match(table, /{zone}.*네이버 지적편집도/);
assert.match(table, /현재 용적률.*{far}%.*네이버 부동산 단지정보/);
assert.match(table, /건폐율.*{coverage}%/);
""")


def test_mapo_taeyoung_keeps_the_register_figure_alongside_reviewed_naver_details():
    entity = real_estate_search.CATALOGUE_BY_ID["11440100000713"]
    detail = naver_complex_details.for_entity(entity)
    run_js(["zippickCurrentFarDisplay", "zippickFarBuildings", "zippickPlanningHtml"], rf"""
const esc = String;
const zippickReconstructionSourceIsOfficial = () => true;
const current = zippickCurrentFarDisplay({{
  status:"reference_partial", naverComplexDetails:{json.dumps(detail)},
  currentFloorAreaRatio:{{status:"unconfirmed", displayEvidence:{{
    value:344.09, kind:"reference", scope:"different_households", affectsScore:false,
    sourceUrl:"https://www.data.go.kr/data/15134735/openapi.do", sourceLabel:"건축물대장",
    asOf:"2026-12-18", scopeNote:"대장은 1,992세대, 단지 목록은 1,424세대예요.",
  }}}},
}});
assert.equal(current.value,344);
const html = zippickPlanningHtml({{planning:{{status:"current_only",dataStatus:"ready"}}}}, {{
  statutoryAssessment:{{scope:"representative_parcel", preliminaryReview:{{
    kind:"threshold",outcome:"current_missing",affectsOverallScore:false,
    target:{{low:300,high:300,basis:"designated_zone_reference",label:"법령상 최대"}},
  }}}},
}}, "", null, false, current);
assert.match(html,/data-zpr-far-reference/);
assert.match(html,/대장 용적률 참고값 344\.09%, 대표 필지 상한 참고값 300%/);
assert.match(html,/1,992세대.*1,424세대/);
assert.doesNotMatch(html,/data-zpr-far-points/);
""")
