"""Representative parcel identity and the production regulatory FAR comparison."""
import datetime as dt
import json

import pytest

import renewal_regulatory_assessment as rules
from test_report_renewal_titles import renewal_run

DAY = dt.date(2026, 11, 21)
PNU = '1156012600100230000'
ENTITY = {'apartmentId':'11560100001027','name':'양평동벽산블루밍아파트','province':'서울특별시',
          'district':'영등포구','legalDong':'양평동2가','cortarNo':'1156012600','jibun':'23'}


def reference(pnu=PNU, zones=('준공업지역',)):
    return {'pnu':pnu,'checkedAt':str(DAY),'zoneName':', '.join(zones),'zoneNames':list(zones),
            'sourceUrl':f'https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?pnu={pnu}'}


def test_mismatched_research_pnu_does_not_override_correct_official_parcel(monkeypatch):
    monkeypatch.setattr(rules, '_parcel_zoning', lambda *args: {})
    bad = {**reference('1156012600100240000'), 'status':'verified'}
    data = {'parcelResearch':{ENTITY['apartmentId']:{'identity':ENTITY,'reference':bad}}}
    assert rules._reference(ENTITY, {'planningReference':reference()}, data, DAY)['pnu'] == PNU
    assert rules._reference(ENTITY, {'planningReference':bad}, data, DAY) == {}
    assert rules._reference({**ENTITY,'cortarNo':''}, {'planningReference':reference()}, {}, DAY) == {}


def calculate(entity, ref, *, model=None, district_plan=''):
    zones = ref['zoneNames']
    rows, ordinance = rules._ordinary(entity,ref,zones,rules.dataset(),DAY)
    return rules.capacity_review(entity,model or {},{'floorAreaRatio':246.8,'landAreaSqm':10000},
                                 None,ref,ordinance,rows,one_zone=len(zones)==1,
                                 district_plan=district_plan,day=DAY)


def test_seoul_semi_industrial_basic_and_conditional_far_are_distinct():
    review, score = calculate(ENTITY, reference())
    assert review['targetFar'] == review['conditionalMaximumFar'] == 400
    assert review['differencePp'] == 153.2
    assert review['basisKind'] == score['scoreBasis'] == 'seoul_semi_industrial_scenario'
    assert '기본값은 250%' in review['summary'] and '심의 조건' in review['summary']
    assert '㎡' not in review['summary']
    mixed, score = calculate(ENTITY, reference(zones=('준공업지역', '제3종일반주거지역')))
    assert score is None and 'targetFar' not in mixed
    assert mixed['basisKind'] == 'parcel_zoning_review'
    assert '경계 지도에 차이' in mixed['summary']


@pytest.mark.parametrize('city,target,basis',[
    ('고양시',250,'apartment_ordinance'),
    ('포천시',270,'apartment_ordinance'),
    ('성남시',300,'municipal_reconstruction_reference'),
])
def test_local_apartment_or_renewal_clause_precedes_national_maximum(city,target,basis,monkeypatch):
    monkeypatch.setattr(rules.parcel_zone_boundary, 'compare', lambda *args: {'status': 'boundary_missing'})
    entity={**ENTITY,'province':'경기도','city':city}
    review, score = calculate(entity,reference(zones=('제3종일반주거지역',)))
    assert review['targetFar'] == target and score['scoreBasis'] == basis


def test_same_site_approved_plan_overrides_conditional_ceiling():
    model = {'basis':{'kind':'approved_plan','siteScopeVerified':True,'floorAreaRatio':370,
                      'landAreaSqm':10000,'checkedAt':str(DAY),'sourceUrl':'https://www.seoul.go.kr/test'}}
    review, score = calculate(ENTITY, reference(), model=model)
    assert review['targetFar'] == 370 and score['scoreBasis'] == 'approved_plan'
    assert 'conditionalMaximumFar' not in review


def test_regional_plan_requires_same_pnu_and_named_plan(monkeypatch):
    monkeypatch.setattr(rules.parcel_zone_boundary, 'compare', lambda *args: {'status': 'boundary_missing'})
    entity = {**ENTITY,'province':'경기도','city':'성남시'}
    ref = reference(zones=('제3종일반주거지역',))
    model = {'planningReference': ref, 'regionalPlan':{'status':'reference','target':326,'name':'분당',
              'districtPlanName':'분당','checkedAt':str(DAY),'sourceUrl':'https://www.seongnam.go.kr/test'}}
    review, score = calculate(entity,ref,model=model,district_plan='분당')
    assert review['targetFar'] == 326 and score['scoreBasis'] == 'municipal_plan_reference'
    review, score = calculate(entity,ref,model=model,district_plan='판교')
    assert review['targetFar'] == 300 and score['scoreBasis'] == 'municipal_reconstruction_reference'


def test_current_zones_exclude_parenthetical_names_and_proposals():
    parse = rules.renewal_zoning_policy.zone_parts
    assert parse('준주거지역(기존: 제3종일반주거지역, 변경), 제2종일반주거지역(7층이하)') == (
        ['준주거지역', '제2종일반주거지역'], False)
    assert parse(['제3종일반주거지역(입안중)', '제2종일반주거지역']) == (
        ['제2종일반주거지역'], True)


def test_jamsil_ricenz_shows_confirmed_land_shares_and_existing_far():
    entity = {'apartmentId': '11710120099495', 'name': '리센츠', 'province': '서울특별시',
              'district': '송파구', 'legalDong': '잠실동', 'cortarNo': '1171010100', 'jibun': '22'}
    ref = reference('1171010100100220000', ('제2종일반주거지역(7층이하)', '제3종일반주거지역'))
    review, score = calculate(entity, ref)
    assert review['basisKind'] == 'parcel_zoning_review'
    assert '275.25%' in review['summary'] and '250%' not in review['summary']
    assert '98.53%' in review['rows'][0]['text'] and '1.47%' in review['rows'][1]['text']
    assert 'targetFar' not in review and score is None


def test_same_site_approved_far_precedes_mixed_parcel_land_shares():
    model = {'basis': {'kind': 'approved_plan', 'siteScopeVerified': True, 'floorAreaRatio': 370,
                       'landAreaSqm': 10000, 'checkedAt': str(DAY), 'sourceUrl': 'https://www.seoul.go.kr/test'}}
    review, score = calculate(ENTITY, reference(zones=('준공업지역', '제3종일반주거지역')), model=model)
    assert review['targetFar'] == 370 and score['scoreBasis'] == 'approved_plan'


def test_mixed_zone_without_scoring_cap_shows_real_local_peers_in_report():
    entity = rules._peer_identities()["11410100000506"]  # 문화촌현대
    model = {"apartmentId": entity["apartmentId"], "identity": entity, "status": "partial",
             "profile": {"scope": "whole_registered_site", "status": "partial",
                         "floorAreaRatio": 280.03, "buildingCoverageRatio": 20.39}}
    result = rules.evaluate(entity, model, day=DAY)
    assert result["siteAssessment"]["stars"] is None
    assert result["affectsOverallScore"] is False
    peers = result["referenceDensityPeers"]["peers"]
    assert len({p["apartmentId"] for p in peers}) == 3
    assert all(p["apartmentId"] != entity["apartmentId"] and p["legalDong"] == "홍제동" for p in peers)
    assert peers[0]["name"] == "홍제삼성래미안"
    assert peers[0]["floorAreaRatio"] == 265.6
    assert rules.evaluate(entity, model, day=DAY, global_source_issue="loading")["referenceDensityPeers"] is None

    payload = {**model, "version": "reconstruction-conditions-v1", "identity": result["identity"],
               "aiReview": {"rating": {"calculationVersion": "renewal-evidence-rules-v3"},
                            "regulatoryComparison": result}}
    values = json.dumps({"entity": entity, "model": payload}, ensure_ascii=False)
    renewal_run("const {entity, model}=" + values + r""";
const item=Object.assign(oldApartment(), entity, {reconstructionConditions:model});
const html=zippickReconstructionHtml(item);
assert.match(html, /참고 비교 단지.*자료 적음/);
assert.match(html, /홍제삼성래미안/);
assert.match(html, /용적률 265.6% · 건폐율 24.47%/);
assert.match(html, /별점 계산에는 쓰지 않았어요/);
assert.ok(html.indexOf('참고 비교 단지') < html.indexOf('판단 기준과 한계 보기'));
assert.doesNotMatch(html, /재건축 건축 여력 별점 5점 만점/);
""")


def test_reference_examples_relax_age_and_size_then_expand_regions(monkeypatch):
    entity = {**ENTITY, "approvedAt": "1960-01-01", "households": 600}
    local = {**entity, "apartmentId": "local", "name": "같은 동 단지", "jibun": "26"}
    other = {**entity, "apartmentId": "other", "name": "다른 지역 단지",
             "province": "인천광역시", "district": "서구", "legalDong": "가정동"}
    monkeypatch.setattr(rules, "_peer_identities", lambda: {"local": local, "other": other})
    snapshot = {"asOf": str(DAY), "provinces": {
        "서울특별시": [[entity["apartmentId"], "영등포구", 1960, 600, 190, 20],
                   ["local", "영등포구", 1995, 120, 200, 21]],
        "인천광역시": [["other", "서구", 1980, 620, 210, 22]],
    }}
    monkeypatch.setattr(rules, "_read_peers", lambda *args: snapshot)
    result = rules.reference_density_peers(entity, {})
    assert [p["apartmentId"] for p in result["peers"]] == ["local", "other"]
    assert "다른 시·도까지" in result["summary"]
    assert "준공연도나 세대수 차이가 큰" in result["summary"]


def test_mixed_plan_compares_far_counted_areas_using_each_land_area():
    notice = {"buildingSiteAreaSqm": 8500, "ratioLabel": "건축계획",
              "siteProof": {"registerId": "123", "parcels": [{"parcelAreaSqm": 10000}]}}
    profile = {"registerId": "123", "scope": "whole_registered_site", "fetchedAt": str(DAY),
               "floorAreaForRatioSqm": 20000, "sourceUrl": rules.REGISTER_ARCHIVE_URL}
    review = {"targetFar": 300, "rows": [], "sources": []}
    rules._compare_mixed_plan_area(review, notice, {"profile": profile}, DAY, 200, False)
    assert review["areaComparison"] == {"currentSqm": 20000, "plannedSqm": 25500,
                                        "changePercent": 27.5, "planLabel": "건축계획",
                                        "currentEstimated": False}
    assert review["sources"][0]["url"] == rules.REGISTER_ARCHIVE_URL

    review = {"targetFar": 300, "rows": [], "sources": []}
    rules._compare_mixed_plan_area(review, notice, {"profile": {**profile, "registerId": "other"}}, DAY, 200, False)
    assert "areaComparison" not in review
    missing_numerator = {**profile, "floorAreaForRatioSqm": None}
    rules._compare_mixed_plan_area(review, notice, {"profile": missing_numerator}, DAY, 200, True)
    assert "areaComparison" not in review
    rules._compare_mixed_plan_area(review, notice, {"profile": missing_numerator}, DAY, 200, False)
    assert review["areaComparison"]["currentEstimated"] is True


def test_reference_examples_exclude_same_address_without_id(monkeypatch):
    entity = {**ENTITY, "apartmentId": "", "name": "기존 단지"}
    alias = {**entity, "apartmentId": "alias"}
    peer = {**alias, "apartmentId": "peer", "name": "주변 단지", "jibun": "25"}
    monkeypatch.setattr(rules, "_peer_identities", lambda: {"alias": alias, "peer": peer})
    snapshot = {"asOf": str(DAY), "provinces": {
        "서울특별시": [["alias", ENTITY["district"], 1995, 600, 190, 20],
                   ["peer", ENTITY["district"], 1995, 600, 200, 21]],
    }}
    monkeypatch.setattr(rules, "_read_peers", lambda *args: snapshot)
    comparison = rules.reference_density_peers(entity, {})
    assert [row["apartmentId"] for row in comparison["peers"]] == ["peer"]
    assert comparison["sourceUrl"].startswith("https://www.hub.go.kr/")


def test_mixed_residential_ordinary_range_requires_site_proof_and_underbuilds_current():
    entity = rules._peer_identities()["11410100000506"]
    zones = ("제1종일반주거지역", "제2종일반주거지역(7층이하)", "제3종일반주거지역")
    ref = reference("1141011100104630000", zones=zones)
    names, _ = rules.renewal_zoning_policy.zone_parts(zones)
    rows, ordinance = rules._ordinary(entity, ref, names, rules.dataset(), DAY)

    def compare(far=280.03, whole=True, district_plan="", estimate=False):
        return rules.capacity_review(
            entity, {}, {"floorAreaRatio":far, "landAreaSqm":25955.1}, None, ref, ordinance, rows,
            one_zone=False, district_plan=district_plan, day=DAY, whole_site=whole, estimated_far=estimate
        )

    review, cap = compare()
    assert review["targetFar"] == 250 and review["differencePp"] == -30.03
    assert review["basisKind"] == "mixed_ordinary_upper_reference"
    assert any(row["url"] == ordinance["documentUrl"] for row in review["sources"])
    site = rules.site_assessment({"floorAreaRatio":280.03}, {}, entity, cap, False, comparison={}, require_cap=True)
    assert 1 <= site["stars"] <= 2
    assert "현행 일반 기준" in site["title"]
    for options in ({"whole":False}, {"far":245}, {"district_plan":"별도 계획"}, {"estimate":True}):
        review, cap = compare(**options)
        assert review["basisKind"] == "parcel_zoning_review" and cap is None
