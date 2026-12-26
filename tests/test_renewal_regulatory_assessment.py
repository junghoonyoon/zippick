"""Verified rules may guide investigation; they cannot create a permit or profit."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import reconstruction_statutory as statutory
import renewal_regulatory_assessment as subject

DAY = dt.date(2026, 11, 19)
ROOT = Path(__file__).resolve().parents[1]
PEERS = {'thresholds': {'floorAreaRatio': (200, 299), 'buildingCoverageRatio': (19, 49)}}


def test_seoul_snapshot_uses_matched_notice_first_without_live_parcel_reference(tmp_path, monkeypatch):
    identity = {"apartmentId": "11710100002287", "province": "서울특별시", "district": "송파구",
                "legalDong": "문정동", "jibun": "150", "name": "올림픽훼밀리타운"}
    forecast = subject.seoul_reconstruction_far.for_entity(identity)
    assert forecast["targetFar"] == 300
    notice = {"identity": identity, "pnu": forecast["representativePnu"], "kind": "site_notice",
              "floorAreaRatio": 297.5, "publishedAt": "2026-10-15", "checkedAt": DAY.isoformat(),
              "noticeNumber": "서울특별시 제2026-567호",
              "sourceUrl": "https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=645184",
              "financialEstimate": {"proportionalRate": 74.42, "examples": []}}
    path = tmp_path / "site_notices.json"
    path.write_text(json.dumps({"records": {identity["apartmentId"]: notice}}))
    monkeypatch.setattr(subject, "NOTICES_PATH", path)
    review, cap = subject.capacity_review(identity, {}, {"floorAreaRatio": 231.7}, None, {}, {}, [],
                                          one_zone=False, district_plan="", day=DAY)
    assert review["targetFar"] == 297.5
    assert review["financialEstimate"]["proportionalRate"] == 74.42
    assert review["financialEstimate"]["sourceUrl"] == notice["sourceUrl"]
    assert cap["scoreBasis"] == "site_notice"
    assert subject.seoul_reconstruction_far.for_entity({**identity, "jibun": "151"}) is None


def test_seoul_landscape_estimate_stays_distinct_from_a_confirmed_limit(monkeypatch):
    identity = {"apartmentId": "11305120096325", "province": "서울특별시", "district": "강북구",
                "legalDong": "수유동", "jibun": "403-17", "name": "세영"}
    monkeypatch.setattr(subject, "_site_notices", lambda _: {})
    _, parcel = subject.seoul_reconstruction_far.parcel_record(identity)
    reference = {"pnu": parcel["pnu"], "zoneNames": parcel["zones"], "sourceUrl": parcel["parcelSource"]}
    review, cap = subject.capacity_review(identity, {}, {}, None, reference, {}, [],
                                          one_zone=True, district_plan="", day=DAY)
    assert review["basisKind"] == "seoul_far_estimate"
    assert review["targetFar"] == 250 and review["estimateKind"] == "overlay"
    assert "경관지구" in review["reason"] and cap is None
    ambiguous = {**reference, "zoneNames": ["제1종일반주거지역", "제3종일반주거지역"]}
    review, cap = subject.capacity_review(identity, {}, {}, None, ambiguous, {}, [],
                                          one_zone=False, district_plan="", day=DAY)
    assert not review or review["basisKind"] != "seoul_far_estimate"
    assert cap is None


def test_hongjewon_uses_local_peers_and_their_density_boundaries():
    entity = dict(apartmentId='11410100000531', province='서울특별시', district='서대문구',
                  households=939, approvedAt='2000-06-14')
    comparison = subject.density_peer_comparison(entity, {})
    assert comparison['region'] == '서울특별시 서대문구'
    assert comparison['count'] == 14
    assert comparison['thresholds'] == {'floorAreaRatio': (261.37, 298.85), 'buildingCoverageRatio': (20.84, 24.56)}
    observed = dict(floorAreaRatio=269.77, buildingCoverageRatio=22)
    result = subject.site_assessment(observed, {}, entity, None, False, comparison=comparison)
    assert result['stars'] == 3
    assert '14곳과 비교했어요' in result['peerComparison']['summary']


def test_olympic_family_uses_regional_age_baseline_when_size_comparison_is_sparse():
    entity = dict(apartmentId="11710100002287", province="서울특별시", district="송파구",
                  approvedAt="1988-12-28", households=4494)
    comparison = subject.density_peer_comparison(entity, {})
    assert comparison["coverageFallback"]
    assert comparison["count"] == 109
    assert comparison["thresholds"] == {"buildingCoverageRatio": (18.42, 26.72)}
    plan = {"ordinaryFar": 297.5, "scoreBasis": "site_notice"}
    for coverage in (18, 19, 30):
        assessment = subject.site_assessment(
            {"floorAreaRatio": 231.7, "buildingCoverageRatio": coverage},
            {}, entity, plan, False, comparison=comparison, require_cap=True)
        assert assessment["stars"] == 3
        assert "109곳과 비교하면" in assessment["coverageImpact"]
        assert "별점" not in assessment["coverageImpact"]


@pytest.mark.parametrize(("coverage", "band"), [
    (18, "낮은 기준은 18.42% 이하"),
    (19, "낮은 기준 18.42%와 높은 기준 26.72% 사이"),
])
def test_coverage_describes_density_without_changing_reconstruction_points(coverage, band):
    comparison = {"thresholds": {"buildingCoverageRatio": (18.42, 26.72)}}
    assessment = subject.site_assessment(
        {"floorAreaRatio": 290, "buildingCoverageRatio": coverage},
        {}, {}, {"ordinaryFar": 300, "scoreBasis": "site_notice"}, False,
        comparison=comparison, require_cap=True)
    impact = assessment["coverageImpact"]
    assert assessment["stars"] == 1
    assert f"건폐율 {coverage}%" in impact
    assert band in impact
    assert "별점" not in impact


def test_old_complex_can_use_an_older_capital_area_coverage_sample():
    entity = dict(apartmentId="older-site", province="서울특별시", district="구로구",
                  approvedAt="1961-12-28", households=52)
    comparison = subject.density_peer_comparison(entity, {})
    assert comparison["coverageFallback"]
    assert comparison["region"] == "수도권"
    assert comparison["count"] >= 12
    assert "1941~1981년" in comparison["summary"]
    assert set(comparison["thresholds"]) == {"buildingCoverageRatio"}


def test_hongjewon_uses_300_for_reconstruction_and_displays_general_rule_separately():
    entity = dict(province='서울특별시')
    observed = dict(floorAreaRatio=269.77, buildingCoverageRatio=22, landAreaSqm=44300.1)
    reference = dict(zoneName='제3종일반주거지역', sourceUrl='https://www.eum.go.kr/')
    ordinance = dict(documentUrl='https://www.law.go.kr/')
    zones = [dict(zoneName='제3종일반주거지역', apartmentFar=250)]
    review, cap = subject.capacity_review(entity, {}, observed, None, reference, ordinance, zones,
                                          one_zone=True, district_plan='', day=DAY)
    assert review['rows'][0]['text'] == '대표 필지의 일반 용적률은 250%예요.'
    assert '30.23%p' in review['summary'] and '13,392㎡' not in review['summary']
    scoped_review, _ = subject.capacity_review(entity, {}, observed, True, reference, ordinance, zones,
                                                one_zone=True, district_plan='', day=DAY)
    assert '단지 전체의 일반 용적률은 250%' in scoped_review['rows'][0]['text']
    assert '13,392㎡' in scoped_review['summary']
    assert cap == {'ordinaryFar': 300, 'scoreBasis': 'reconstruction_reference'}
    result = subject.site_assessment(observed, {}, entity, cap, False, comparison=PEERS)
    assert result['stars'] == 2 and '11.2%' in result['scoreReason']
    assert '300%' in result['title'] and result['override'] == 'small_ordinary_margin'
    district_review, district_cap = subject.capacity_review(entity, {}, observed, None, reference, ordinance, zones,
                                                           one_zone=True, district_plan='별도 계획', day=DAY)
    assert district_cap == cap and '지구단위계획' in district_review['summary']
    plan = {'basis': dict(kind='approved_plan', siteScopeVerified=True, floorAreaRatio=285,
                          landAreaSqm=44300.1, checkedAt=DAY.isoformat(), sourceUrl='https://www.seoul.go.kr/')}
    review, cap = subject.capacity_review(entity, plan, observed, None, reference, ordinance, zones,
                                          one_zone=True, district_plan='별도 계획', day=DAY)
    assert '285%' in review['summary']
    assert cap == {'ordinaryFar': 285, 'scoreBasis': 'approved_plan'}
    assert subject.site_assessment(observed, {}, entity, cap, False, comparison=PEERS)['stars'] == 1


@pytest.mark.parametrize(('province', 'zone', 'ceiling'), [
    ('경기도', '제2종일반주거지역', 250),
    ('인천광역시', '제3종일반주거지역', 300),
])
def test_zone_ceiling_does_not_depend_on_city_ordinance_or_peer_count(monkeypatch, province, zone, ceiling):
    entity = {'province': province}
    observed = {'floorAreaRatio': 220}
    reference = {'zoneName': zone, 'sourceUrl': 'https://www.eum.go.kr/'}
    review, cap = subject.capacity_review(entity, {}, observed, None, reference, None, [],
                                          one_zone=True, district_plan='', day=DAY)
    assert review is cap is None
    zoning = {'zones': [zone], 'scope': 'whole_site', 'sourceUrl': reference['sourceUrl']}
    monkeypatch.setattr(subject, 'planning_zoning_evidence', lambda *_: zoning)
    model = {'status': 'ready', 'aiReview': {'regulatoryComparison': {'observed': observed}}}
    result = statutory.evaluate(model, entity, day=statutory.REVIEWED_AT)
    assert result['basis'] == 'national_residential_maximum'
    assert result['targetFar'] == ceiling and result['currentFar'] == 220 and result['stars'] in range(1, 6)
    assert result['approvedCapacity'] is result['affectsOverallScore'] is False


def test_500_needs_verified_site_decision_and_report_links_the_source():
    entity = dict(apartmentId='1', province='서울특별시')
    observed = dict(floorAreaRatio=290, landAreaSqm=15000)
    reference = dict(zoneName='제3종일반주거지역', sourceUrl='https://www.eum.go.kr/')
    source = 'https://www.seoul.go.kr/'
    decision = dict(floorAreaRatio=500, landAreaSqm=15000, checkedAt=DAY.isoformat(),
                    sourceUrl=source, scheme='station_longlease_500')
    def review(model):
        return subject.capacity_review(entity, model, observed, None, reference, None, [],
                                       one_zone=True, district_plan='', day=DAY)
    assert review({'stationDistanceM': 90})[0]['targetFar'] == 300
    project = dict(apartmentId='1', status='ready', identityMatch='district_dong_parcel_and_name',
                   scope='official_project_area', projectType='재건축', stageLabel='조합설립인가',
                   plannedFloorAreaRatio=285, checkedAt=DAY.isoformat(), sourceUrl=source)
    assert review({'projectPlan': project})[0]['targetFar'] == 285
    only_plan, scoring_cap = subject.capacity_review(entity, {'projectPlan': project}, {}, None, reference, None, [],
                                                     one_zone=True, district_plan='', day=DAY)
    assert scoring_cap is None and only_plan['targetFar'] == 285 and '현재 용적률 자료가 부족' in only_plan['summary']
    project['plannedFloorAreaRatio'] = 500
    assert review({'projectPlan': project})[0]['targetFar'] == 300
    assert review({'reliefReview': {'status': 'applied', 'selectedDecision': {**decision, 'landAreaSqm': 14000}}})[0]['targetFar'] == 300
    data, cap = review({'reliefReview': {'status': 'applied', 'selectedDecision': decision}})
    assert cap == {'ordinaryFar': 500, 'scoreBasis': 'approved_relief'}
    assert data['sources'][0]['url'] == source


def test_site_notice_takes_priority_over_apartment_ordinance_when_parcel_matches(monkeypatch):
    entity = dict(apartmentId='1', province='서울특별시', district='영등포구', legalDong='당산동', jibun='1')
    reference = dict(zoneName='준공업지역', pnu='1234567890123456789', sourceUrl='https://www.eum.go.kr/')
    ordinance = dict(documentUrl='https://www.law.go.kr/')
    rows = [dict(zoneName='준공업지역', generalFar=400, apartmentFar=250, apartmentFarClause='제50조')]
    notice = dict(identity=entity, pnu=reference['pnu'], floorAreaRatio=504.54, buildingSiteAreaSqm=12000,
                  publishedAt='2026-09-01', checkedAt=DAY.isoformat(), noticeNumber='서울시 제2026-500호',
                  sourceUrl='https://www.seoul.go.kr/')
    monkeypatch.setattr(subject, '_site_notices', lambda _: {'1': notice})
    def compare(parcel):
        return subject.capacity_review(entity, {}, {'floorAreaRatio': 220}, None, parcel, ordinance, rows,
                                       one_zone=True, district_plan='별도 계획', day=DAY)
    review, cap = compare(reference)
    assert cap == {'ordinaryFar': 504.54, 'scoreBasis': 'site_notice'}
    assert '같은 범위인지' in review['summary'] and '㎡' not in review['summary']
    review, cap = compare({**reference, 'pnu': 'different'})
    assert cap == {'ordinaryFar': 400, 'scoreBasis': 'seoul_semi_industrial_scenario'}
    assert review['conditionalMaximumFar'] == 400
    assert '공동주택 조례 기본값은 250%' in review['summary']
    assert '504.54%' not in review['summary']


def test_general_commercial_far_is_a_map_based_reference():
    reference = dict(zoneName='일반상업지역', sourceUrl='https://www.eum.go.kr/')
    ordinance = dict(documentUrl='https://www.law.go.kr/')
    rows = [dict(zoneName='일반상업지역', generalFar=800, farClause='제48조')]
    review, cap = subject.capacity_review({}, {}, {'floorAreaRatio': 300, 'landAreaSqm': 15000}, None, reference, ordinance, rows,
                                          one_zone=True, district_plan='', day=DAY)
    assert cap == {'ordinaryFar': 800, 'scoreBasis': 'commercial_zoning_reference'}
    assert '참고 별점' in review['summary'] and '㎡' not in review['summary']
    review, cap = subject.capacity_review({}, {}, {'floorAreaRatio': 300}, None, reference, ordinance, rows,
                                          one_zone=False, district_plan='', day=DAY)
    assert review is cap is None


def test_peer_search_broadens_only_within_province_and_keeps_age_and_size(monkeypatch):
    rows = [['self', '서대문구', 2000, 900, 600, 80],
            ['wrong_age', '서대문구', 1994, 900, 600, 80],
            ['wrong_size', '서대문구', 2000, 449, 600, 80]]
    rows += [[str(i), '서대문구' if i < 11 else '은평구', 1995, 1350, 200 + i, 20] for i in range(12)]
    snapshot = {'asOf': '2026-11-19', 'provinces': {'서울특별시': rows, '경기도': rows}}
    monkeypatch.setattr(subject, '_read_peers', lambda *_: snapshot)
    entity = dict(apartmentId='self', province='서울특별시', district='서대문구',
                  households=900, approvedAt='2000-06-14')
    comparison = subject.density_peer_comparison(entity, {})
    assert comparison['count'] == 12
    assert '서대문구에 비교할 단지가 11곳' in comparison['summary']
    assert comparison['thresholds'] == {'floorAreaRatio': (202.75, 208.25), 'buildingCoverageRatio': (20, 20)}
    rows.pop()
    fallback = subject.density_peer_comparison(entity, {})
    assert fallback['coverageFallback']
    assert fallback['region'] == '서울특별시 서대문구'
    assert fallback['thresholds'] == {'buildingCoverageRatio': (20, 20)}


@pytest.fixture
def case(monkeypatch):
    # Scenarios below explicitly change zoning. Keep the parcel map from overriding these inputs.
    monkeypatch.setattr(subject.parcel_zone_boundary, 'compare', lambda *_: {'status': 'boundary_missing'})
    data = copy.deepcopy(subject.dataset())
    # Pin the same complete-site proof on every machine, including a clean checkout.
    proof = data['siteProofs']['11680100001446']
    # Isolate ordinary-rule tests from live site-specific forecasts and supplements.
    proof['identity']['apartmentId'] = 'fixture-complete-site'
    data['siteProofs'] = {'fixture-complete-site': proof}
    entity = dict(proof['identity'], name='검증 단지', households=16, approvedAt='1990-01-01',
                  cortarNo=proof['pnu'][:10])
    model = dict(apartmentId=entity['apartmentId'], identity=proof['identity'].copy(), status='basis_missing',
                 profile=dict(scope='whole_registered_site', status='ready', households=16,
                              registerId=proof['registerId'], landAreaSqm=proof['landAreaSqm'],
                              fetchedAt=proof['registerFetchedAt'], sourceUrl=proof['registerSourceUrl'],
                              floorAreaRatio=250, buildingCoverageRatio=22),
                 planningReference=dict(pnu=proof['pnu'], parcelAreaSqm=proof['landAreaSqm'],
                                        sourceUrl=proof['parcelSourceUrl'], checkedAt=proof['parcelCheckedAt'],
                                        zoneName='제3종일반주거지역', zoneNames=['제3종일반주거지역'],
                                        districtPlanName='', districtPlans=[]))
    return entity, model, data


def assess(case, **kwargs):
    e, m, data = case
    return subject.evaluate(e, m, day=DAY, data=data, **kwargs)


def test_unchanged_ordinary_rule_only_guides_existing_building_review(case):
    value = assess(case)
    assert value['preferredMethod'] == 'remodeling'
    assert value['decisionScope'] == 'existing_building_reuse_ordinary_unchanged_rules'
    assert value['financialWinner'] is value['approvalProbability'] is value['points'] is None
    assert value['ordinaryComparison']['approvedCapacity'] is False
    assert value['ordinaryComparison']['additionalFloorAreaSqm'] is None
    assert value['ordinaryComparison']['ordinaryFar'] == 250


@pytest.mark.parametrize('mutation', ['missing_proof', 'attached', 'identity', 'snapshot', 'pnu', 'parcel_date'])
def test_scope_or_identity_mismatch_cannot_choose_method(case, mutation):
    e, m, data = case
    proof = data['siteProofs'][str(e['apartmentId'])]
    if mutation == 'missing_proof': data['siteProofs'] = {}
    elif mutation == 'attached': proof['attachedParcelCount'] = 1
    elif mutation == 'identity': proof['identity']['jibun'] = '9999'
    elif mutation == 'snapshot': m['profile']['fetchedAt'] = '2026-11-19T09:00:00'
    elif mutation == 'pnu': m['planningReference']['pnu'] = '9999'
    else: proof['parcelCheckedAt'] = '2026-11-18'
    value = assess(case)
    assert value['preferredMethod'] is None
    assert value['parcel']['wholeSiteZoningVerified'] is False


def test_same_area_without_raw_zero_attached_parcel_proof_is_insufficient(case):
    e, m, data = case
    del data['siteProofs'][str(e['apartmentId'])]['basis']
    assert m['profile']['landAreaSqm'] == m['planningReference']['parcelAreaSqm']
    assert assess(case)['preferredMethod'] is None


def test_district_plan_is_not_replaced_with_ordinary_cap(case):
    case[1]['planningReference']['districtPlanName'] = '단지 지구단위계획'
    value = assess(case)
    assert value['status'] == 'needs_site_plan'
    assert value['ordinaryComparison'] is None
    assert value['preferredMethod'] is None


def test_mixed_zones_never_use_highest_cap_or_average(case):
    e, m, data = case
    zones = ['제2종일반주거지역', '제3종일반주거지역']
    m['planningReference'].update(zoneName=','.join(zones), zoneNames=zones)
    data['siteProofs'][str(e['apartmentId'])]['zoneNames'] = zones
    value = assess(case)
    assert len(value['ordinanceReferences']) == 2
    assert value['ordinaryComparison'] is value['preferredMethod'] is None
    assert value['status'] == 'needs_mixed_zone_scope'


def test_below_cap_does_not_prove_reconstruction_wins(case):
    case[1]['profile']['floorAreaRatio'] = 100
    value = assess(case)
    assert value['status'] == 'both_methods_need_design'
    assert value['preferredMethod'] is value['financialWinner'] is None


def test_first_residential_zone_is_use_restriction_not_approved_extension(case):
    e, m, data = case
    zones = ['제1종일반주거지역']
    m['planningReference'].update(zoneName=zones[0], zoneNames=zones)
    data['siteProofs'][str(e['apartmentId'])]['zoneNames'] = zones
    value = assess(case)
    assert value['decisionScope'] == 'existing_building_reuse_current_zone'
    assert value['preferredMethod'] == 'remodeling'
    assert all(x['permitStatus'] == 'not_verified' for x in value['methods'])


@pytest.mark.parametrize('issue', ['stale', 'loading', 'connection_error', 'identity_unverified'])
def test_bad_global_source_clears_favorable_result(case, issue):
    value = assess(case, global_source_issue=issue)
    assert value['status'] == 'source_unavailable'
    assert value['preferredMethod'] is None
    assert value['observed'] == {}
    assert value['criteria'] == []


def test_wrong_apartment_model_never_leaks_comparison(case):
    case[1]['identity']['apartmentId'] = 'different'
    assert assess(case)['status'] == 'source_unavailable'


def test_future_amendment_cannot_reuse_old_unit_cap(case):
    e, m, data = case
    value = subject.evaluate(e, m, day=dt.date(2027, 3, 9), data=data)
    units = value['methods'][1]['unitLimit']
    assert units['percentage'] is units['maximumAdditionalHouseholds'] is None
    assert any(x['code'] == 'national_rule_review' for x in value['missingEvidence'])


def test_household_scope_conflict_prevents_unit_number(case):
    case[1]['profile']['householdScopeDiffers'] = True
    units = assess(case)['methods'][1]['unitLimit']
    assert units['maximumAdditionalHouseholds'] is None
    assert units['generalSaleUnits'] is None


def test_unresolved_registered_far_is_not_compared(case):
    case[1]['profile'].setdefault('fieldIssues', []).append({'field': 'floorAreaRatio', 'resolution': 'unresolved'})
    value = assess(case)
    assert 'floorAreaRatio' not in value['observed']
    assert value['ordinaryComparison'] is value['preferredMethod'] is None


def test_all_municipalities_have_verified_current_clauses():
    rows = subject.dataset()['municipalities']
    assert len(rows) == 33
    assert all(x['status'] == 'verified' and x['checkedAt'] == DAY.isoformat() for x in rows.values())
    assert sum(len(x['zones']) for x in rows.values()) == 609
    assert rows['서울특별시']['zones']['준공업지역']['apartmentFloorAreaRatio'] == 250
    assert rows['경기도|김포시']['zones']['제2종일반주거지역']['apartmentFloorAreaRatio'] == 230
    assert rows['경기도|포천시']['zones']['제2종일반주거지역']['apartmentFloorAreaRatio'] == 230


@pytest.mark.parametrize(('approved', 'status', 'method'), [
    ('2022-01-01', 'maintenance_now', None),
    ('1998-07-01', 'remodeling_age_first', 'remodeling'),
    ('1989-01-01', 'both_age_conditions_met', None),
])
def test_register_mismatch_preserves_catalogue_age_only(case, approved, status, method):
    entity, model, data = case
    entity['approvedAt'] = approved
    model['status'] = 'identity_unverified'
    result = assess(case)
    assert (result['status'], result['preferredMethod']) == (status, method)
    assert result['headline'].startswith('재건축 건축 여력')
    if status == 'remodeling_age_first':
        assert '단지 전체의 용적률' in result['headline']
        assert '28년이라 일반 재건축은 이르고, 증축형 리모델링은 검토할 수 있어요' in result['headline']
        assert result['siteAssessment'] is None
    assert result['observed'] == {} and result['ordinaryComparison'] is None
    assert not result['parcel']['wholeSiteZoningVerified']
    assert result['sourceState'] is None and len(result['methods']) == 2
    assert '연결' not in str(result['methods'])
    assert result['approvalProbability'] is result['financialWinner'] is None


def test_idless_supply_uses_planned_month_only_until_approval_is_verified():
    entity = dict(name='검증용', province='경기도', district='김포시', legalDong='풍무동',
                  jibun='30-1', status='분양권', plannedMoveInMonth='2028-07')
    model = dict(status='identity_unverified', identity={k: entity.get(k, '') for k in subject.IDENTITY_KEYS})
    result = subject.evaluate(entity, model, day=DAY)
    assert result['status'] == 'planned_housing' and '2028년 7월' in result['headline']
    assert result['catalogueSubject']['name'] == entity['name']
    assert result['sourceState'] is None and result['preferredMethod'] is None
    assert all(m['ageStatus'] == 'unknown' for m in result['methods'])
    entity['plannedMoveInMonth'] = '2025-07'
    assert subject.evaluate(entity, model, day=DAY)['status'] == 'approval_unconfirmed'


@pytest.mark.parametrize(('far', 'coverage', 'area_per_home', 'floor', 'grade'), [
    (130, 12, 60, 12, 'favorable'), (269.77, 27, 40, 20, 'limited'),
    (320, 51, 29, 30, 'limited'), (244, 18, 60, 15, 'limited'),
    (284, 50, 29, 26, 'limited'),
])
def test_site_grade_uses_verified_physical_inputs(case, monkeypatch, far, coverage, area_per_home, floor, grade):
    monkeypatch.setattr(subject, 'density_peer_comparison', lambda *_: PEERS)
    entity, model, data = case
    data['siteProofs'] = {}
    entity['households'] = 500
    model['profile'].update(floorAreaRatio=far, buildingCoverageRatio=coverage,
                            landAreaSqm=500 * area_per_home, households=500, householdScopeDiffers=False,
                            maxFloors=floor, floorScope='all_residential_buildings', fieldIssues=[], areaIntegrity={})
    result = assess(case)
    physical = result['siteAssessment']
    assert physical['grade'] == grade and physical['targetFar'] == 300
    assert {row['key']: row['value'] for row in physical['indicators']} == {
        'reconstructionHeadroom': round(100 * (300 - far) / far, 2),
        'buildingCoverageRatio': coverage, 'landPerHome': area_per_home, 'maxFloors': floor,
    }
    assert result['headline'] == physical['headline']
    assert result['financialWinner'] is result['approvalProbability'] is None


def test_scope_and_missing_data_do_not_create_grade(case):
    entity, model, _ = case
    model['planningReference'].update(zoneName='제2종일반주거지역, 제3종일반주거지역',
                                      zoneNames=['제2종일반주거지역', '제3종일반주거지역'])
    model['profile'].update(floorAreaRatio=130, buildingCoverageRatio=None, householdScopeDiffers=True,
                            floorScope='partial', fieldIssues=[])
    physical = assess(case)['siteAssessment']
    assert physical['stars'] is None
    assert '재건축에 적용할 용적률은 별도 확인이 필요해요' in physical['headline']
    assert assess(case, global_source_issue='stale')['siteAssessment'] is None
    model['profile'].update(floorAreaRatio=201802, buildingCoverageRatio=20)
    assert assess(case)['siteAssessment'] is None
    model['identity']['apartmentId'] = 'wrong'
    assert assess(case)['siteAssessment'] is None


def test_supplement_from_exact_site_scores_and_labels_estimates(case, monkeypatch):
    _, model, _ = case
    model['profile'].update(floorAreaRatio=None, buildingCoverageRatio=22)
    collected = {'floorAreaRatio': dict(value=240, estimated=True, method='유사 단지 비교',
                                       checkedAt=DAY.isoformat(), indicativeRange=[210, 260]),
                 'buildingCoverageRatio': dict(value=89, estimated=True, method='유사 단지 비교',
                                               checkedAt=DAY.isoformat())}
    monkeypatch.setattr(subject.renewal_ratio_supplement, 'for_entity', lambda _: collected)
    result = assess(case)
    assert result['observed']['floorAreaRatio'] == 240
    assert result['observed']['buildingCoverageRatio'] == 22
    assert result['ratioEvidence'] == {'floorAreaRatio': collected['floorAreaRatio']}
    assert result['siteAssessment']['usesEstimatedRatios'] is True
    assert '240%로 추정돼요' in result['capacityReview']['summary']
    assert assess(case, global_source_issue='stale')['ratioEvidence'] == {}


def test_importer_reads_only_current_values_and_needs_an_exact_identity():
    loader = subject.renewal_ratio_supplement
    identity = dict(apartmentId='same', name='테스트 단지', province='서울특별시', district='마포구',
                    legalDong='공덕동', jibun='101-1')
    row = dict(identity=identity, values={'currentFar': dict(value=250, estimated=True, source='유사 단지 비교')},
               plannedValues={'plannedBuildingCoverage': dict(value=25, estimated=False)})
    records = loader.build({'records': {'row': row}}, DAY.isoformat())['records']
    saved = records['\x1f'.join(loader.identity_key(identity))]
    assert set(saved) == {'floorAreaRatio'}
    assert '\x1f'.join(loader.identity_key({**identity, 'jibun': '101-2'})) not in records
    assert not loader.build({'records': {'row': row, 'duplicate': row}}, DAY.isoformat())['records']

def test_verified_ordinary_rule_overrides_relative_density():
    values = dict(floorAreaRatio=130, buildingCoverageRatio=12)
    for ordinary, restricted, reason in [({'ordinaryFar': 130}, False, 'ordinary_far_reached'),
                                         ({'ordinaryFar': 135}, False, 'small_ordinary_margin'),
                                         (None, True, 'new_apartment_restricted')]:
        physical = subject.site_assessment(values, {}, {}, ordinary, restricted, comparison=PEERS)
        assert (physical['grade'], physical['override']) == ('limited', reason)
        assert '130%' in physical['headline']
        assert '건폐율은 12%' in physical['headline']


@pytest.mark.parametrize(('far', 'coverage', 'grade', 'reasons'), [
    (130, 12, 'favorable', ('필요한 전체 면적이 적은 편', '건물이 덮은 땅이 적어')),
    (269.77, 22, 'typical', ('비슷한 단지들 사이에서 보통', '건폐율 22%도 보통')),
    (320, 51, 'limited', ('필요한 전체 면적이 큰 편', '건물이 덮은 땅이 많아')),
    (320, 12, 'typical', ('건물이 덮은 땅이 적어', '평가에 더 크게 반영')),
])
def test_site_headline_explains_both_density_indicators(far, coverage, grade, reasons):
    result = subject.site_assessment(dict(floorAreaRatio=far, buildingCoverageRatio=coverage), {}, {}, None, False, comparison=PEERS)
    assert result['grade'] == grade
    assert f'{far:g}%' in result['headline']
    assert f'{coverage:g}%' in result['headline']
    assert all(reason in result['headline'] for reason in reasons)


def test_typical_density_explains_three_stars_and_thresholds():
    observed = dict(floorAreaRatio=269.77, buildingCoverageRatio=22)
    result = subject.site_assessment(observed, {}, {}, None, False, comparison=PEERS)
    assert result['stars'] == 3
    assert '둘 다 보통' in result['scoreReason']
    assert '5점 만점에 3점' in result['scoreReason']
    assert result['densityCriteria'] == [
        {'label': '용적률', 'ranges': '좋음 200% 이하 · 보통 200% 초과~299% 미만 · 불리 299% 이상'},
        {'label': '건폐율', 'ranges': '좋음 19% 이하 · 보통 19% 초과~49% 미만 · 불리 49% 이상'},
    ]


@pytest.mark.parametrize(('far', 'coverage', 'land', 'expected'), [
    (130, 12, 40, 5), (130, 27, 30, 4), (244, 27, 40, 3),
    (320, 27, 60, 2), (320, 51, 40, 1),
])
def test_site_stars_include_exact_grade_boundaries(far, coverage, land, expected):
    inputs = dict(floorAreaRatio=far, buildingCoverageRatio=coverage, households=500,
                  landAreaSqm=500 * land, maxFloors=20)
    profile = {'floorScope': 'all_residential_buildings'}
    result = subject.site_assessment(inputs, profile, {}, None, False, comparison=PEERS)
    assert result['stars'] == expected
    assert result['headline'].startswith(result['title'])
    assert result['grade'] == ('favorable' if expected >= 4 else 'limited' if expected <= 2 else 'typical')


def test_site_stars_respect_verified_restrictions_and_missing_evidence():
    facts = dict(floorAreaRatio=130, buildingCoverageRatio=12)
    assert subject.site_assessment(facts, {}, {}, None, True, comparison=PEERS)['stars'] == 1
    assert subject.site_assessment(facts, {}, {}, {'ordinaryFar': 135}, False, comparison=PEERS)['stars'] == 2
    assert subject.site_assessment({'floorAreaRatio': 320}, {}, {}, {'ordinaryFar': 300}, False, comparison={})['stars'] is None
    assert subject.site_assessment({}, {}, {}, None, False, comparison=PEERS) is None


@pytest.mark.parametrize("floors,coverage,vertical,horizontal,total", [
    (10, 14, 5, 5, 5), (14, 20, 3, 3, 3), (15, 25, 5, 2, 5), (20, 30, 4, 1, 4),
    (29, 17, 3, 4, 4), (35, 30, 2, 1, 2), (30, 15, 3, 4, 4), (None, 17, None, 4, None),
    (61, 100, 1, 1, 1), (27, 49.62, 3, 1, 3), (60, None, 2, None, None),
    (True, 101, None, None, None), (2.4, 0, None, None, None),
])
def test_remodeling_grade_compares_existing_building(floors, coverage, vertical, horizontal, total):
    observed = {"buildingCoverageRatio": coverage, "maxFloors": floors}
    profile = {"floorScope": "all_residential_buildings"}
    for age in (False, True, None):
        assessment = subject.remodeling_site_assessment(observed, profile, age, True)
        assert (assessment["verticalScore"], assessment["horizontalScore"], assessment["stars"]) == (vertical, horizontal, total)
    stale = subject.remodeling_site_assessment(observed, profile, True, False)
    assert (stale["verticalScore"], stale["horizontalScore"], stale["stars"]) == (None, horizontal, None)


def test_verified_buildings_take_precedence_over_highest_floor_estimate():
    profile = {"floorScope": "all_residential_buildings", "residentialBuildingFloors": [
        {"name": "101동", "floors": 10}, {"name": "102동", "floors": 35}]}
    result = subject.remodeling_site_assessment({"buildingCoverageRatio": 34, "maxFloors": 35}, profile, True, True)
    assert [row["score"] for row in result["buildingEvaluations"]] == [5, 2]
    assert result["verticalEfficiency"] == pytest.approx(500 / 45)
    assert result["stars"] == 3


@pytest.mark.parametrize('attached,conflict,expected', [(0, False, True), (1, False, False), (None, False, False), (0, True, False)])
def test_missing_ratios_require_complete_matching_recap(case, monkeypatch, attached, conflict, expected):
    import apartment_reconstruction as registers
    entity, model, data = case
    model['status'] = 'partial'
    profile = model['profile']
    profile.update(floorAreaRatio=None, buildingCoverageRatio=None, landAreaSqm=None,
                   fetchedAt='2026-11-19', households=entity['households'], householdScopeDiffers=False)
    profile['fieldIssues'] = [{'field': 'floorAreaRatio', 'code': 'area_ratio_mismatch'}] if conflict else []
    pnu = next(iter(registers.building_register_identity.pnu_variants(entity, registers.parcel(entity), day=DAY)))
    row = dict(mgmBldrgstPk=profile['registerId'], platArea=0, vlRat=0, bcRat=0,
               hhldCnt=entity['households'], bylotCnt=attached, vlRatEstmTotArea=25000, archArea=2000)
    entry = dict(status='ok', snapshot=dict(recordType='recap', records=[row], totalCount=1,
                sourceUrl='https://www.data.go.kr/data/15134735/openapi.do', fetchedAt='2026-11-19'))
    monkeypatch.setattr(registers, '_read', lambda *args: {'records': {}})
    monkeypatch.setattr(registers, 'register_entry', lambda *args, **kwargs: entry)
    monkeypatch.setattr(registers, 'profile', lambda *args: profile)
    reference = dict(pnu=pnu, parcelAreaSqm=10000, sourceUrl='https://www.eum.go.kr/test?pnu='+pnu)
    recovered = subject.recover_missing_ratios(entity, model, reference, DAY)
    assert ('floorAreaRatio' in recovered) == expected
    if expected:
        assert recovered['floorAreaRatio']['value'] == 250
        assert recovered['buildingCoverageRatio']['value'] == 20
        assert recovered['floorAreaRatio']['basis'] == 'current_cadastral_area_estimate'
    model['identity']['jibun'] = '9999'
    assert subject.recover_missing_ratios(entity, model, reference, DAY) == {}


def test_ok_empty_recap_uses_existing_verified_single_site_proof(monkeypatch):
    import apartment_reconstruction as registers
    entity = dict(apartmentId='test', name='검증', province='서울특별시', district='노원구',
                  legalDong='월계동', jibun='320-11', cortarNo='1135010200', households=100)
    day = DAY
    empty = {'status': 'ok', 'snapshot': {'sourceUrl': 'https://www.data.go.kr/test',
             'recordType': 'recap', 'parcel': registers.parcel(entity), 'records': [], 'totalCount': 0,
             'fetchedAt': day.isoformat()}}
    proof = dict(status='ready', scope='whole_registered_site', floorAreaRatio=160,
                 buildingCoverageRatio=18, landAreaSqm=10000, fetchedAt=day.isoformat())
    monkeypatch.setattr(registers.building_register_single_site, 'for_entity', lambda *a, **kw: dict(proof))
    monkeypatch.setattr(registers.reconstruction_project_plans, 'for_apartment', lambda *a, **kw: {})
    value = registers._conditions(entity, empty, {}, day=day, source_confirmed=True)
    assert value['profile']['floorAreaRatio'] == 160
    assert value['profile']['buildingCoverageRatio'] == 18
    empty['lastError'] = 'access denied'
    value = registers._conditions(entity, empty, {}, day=day, source_confirmed=True)
    assert value['profile'].get('floorAreaRatio') is None
