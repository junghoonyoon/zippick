import datetime as dt
import json
import pytest
import apartment_development
import redevelopment_planning
import reconstruction_statutory as statutory
import special_renewal_scenario as scenario

DAY = dt.date(2026, 12, 18)
HANSOL = dict(apartmentId='41135100006261', province='경기도', district='성남분당구',
              legalDong='정자동', jibun='102')
MODEL = {'apartmentId': HANSOL['apartmentId']}


def test_hansol_cash_contribution_is_charged_once():
    s = scenario.for_apartment(HANSOL, MODEL, DAY)
    assert s['affectsOverallScore'] is False
    assert s['facts']['landSqm'] == 56280.7
    low, base, high = s['cases']
    assert [low['targetFar'], base['targetFar'], high['targetFar']] == [300, 326, 350]
    assert base['contributionEok'] == 1244
    assert base['farAreaSqm'] == 183475.1
    assert base['saleEquivalents'] == 303.2
    assert high['contributionEok'] == 1932.08
    assert s['comparison']['priceToCoverIncrementEok'] == 10.63
    cases, comparison = scenario.calculate(s['facts'], 1651, dict(scenario.ASSUMPTIONS, memberSupplySqm=109))
    assert cases[1]['saleEquivalents'] is None and cases[1]['shortfallSqm'] > 0
    assert comparison is None


def test_contribution_breakpoints():
    for target, points in [(300, 15), (326, 17.6), (400, 47.94), (450, 72.94)]:
        assert scenario.contribution_points(target, 150, 326, 450) == pytest.approx(points)
    assert scenario.contribution_points(375, 150, 326, 375) == pytest.approx(17.6 + 49 * .41)
    with pytest.raises(ValueError):
        scenario.contribution_points(376, 150, 326, 375)


def test_only_exact_members_and_no_conflicting_or_stronger_official_values(monkeypatch):
    for update in [dict(jibun='112'), dict(district='성남수정구'), dict(aggregate=True),
                   dict(apartmentId='41135100050260', jibun='112')]:
        entity = {**HANSOL, **update}
        assert scenario.for_apartment(entity, dict(apartmentId=entity['apartmentId']), DAY) is None
    assert scenario.for_apartment(HANSOL, MODEL, dt.date(2026, 7, 22)) is None
    for plan in [{'far': {'approved': 332}}, {'status': 'conflict'}, {'far': {'upper': 315}}]:
        data = dict(complexId=HANSOL['apartmentId'], planning=plan)
        assert scenario.for_apartment(HANSOL, dict(MODEL, redevelopmentPlanning=data), DAY) is None
    raw = apartment_development.special_zone(HANSOL, DAY)
    monkeypatch.setattr(apartment_development, 'special_zone', lambda *_: dict(raw, withdrawal=True))
    assert scenario.for_apartment(HANSOL, MODEL, DAY) is None


def _current(value):
    return dict(MODEL, status='reference_partial', identity=HANSOL,
                currentFloorAreaRatio=dict(status='confirmed', scope='whole_registered_site', value=value,
                                           sourceUrl='https://www.data.go.kr/data/15134735/openapi.do',
                                           sourceLabel='단지 전체 건축물대장', asOf='2026-11-13'))


def test_refresh_replaces_cached_preview_and_recomputes_rating(monkeypatch):
    monkeypatch.delenv(redevelopment_planning.FLAG, raising=False)
    original = dict(_current(148.11), statutoryAssessment={'targetFar': 300, 'stars': 5})
    r = redevelopment_planning.with_planning(original, HANSOL, day=DAY)
    assert r['specialRenewalScenario']['zoneNumber'] == '37'
    a = r['statutoryAssessment']
    assert (a['targetFar'], a['growthPercent'], a['differencePp'], a['stars']) == (326, 120.11, 177.89, 5)
    assert not a['legalMaximum'] and not a['approvedCapacity'] and not a['affectsOverallScore']
    assert a['basis'] == r['feasibility']['basisKind'] == 'special_renewal_standard'
    assert r['feasibility']['comparison']['referenceFloorAreaRatio'] == 326
    assert r['aiReview']['regulatoryComparison']['siteAssessment']['targetFar'] == 326
    assert 'specialRenewalScenario' not in original
    assert original['statutoryAssessment']['targetFar'] == 300
    newer = dict(r, projectPlan={'plannedFloorAreaRatio': 342})
    refreshed = redevelopment_planning.with_planning(newer, HANSOL, day=DAY)
    assert 'specialRenewalScenario' not in refreshed
    assert refreshed['statutoryAssessment']['basis'] != statutory.SPECIAL


def test_actual_star_boundary_and_unconfirmed_current_far():
    # At 160%, the general 300% target would give four stars.
    a = statutory.evaluate(_current(160), HANSOL, day=DAY)
    assert a['stars'] == 5 and a['growthPercent'] == 103.75
    assert statutory.evaluate(_current(165), HANSOL, day=DAY)['stars'] == 4
    unconfirmed = _current(160)
    unconfirmed['currentFloorAreaRatio']['status'] = 'unconfirmed'
    a = statutory.apply(unconfirmed, HANSOL, day=DAY)['statutoryAssessment']
    assert a['stars'] is None and not a.get('preliminaryReview')


def test_approved_project_takes_priority_over_special_standard():
    source = dict(url='https://www.seongnam.go.kr/notice', verified=True)
    approved = dict(basis='approved', scope='project_only', stars=4, targetFar=342,
                    currentFar=190, differencePp=152,
                    currentFarSource=dict(currentFar=190, sourceUrl=source['url']))
    plan = dict(dataStatus='ready', far={'approved': 342}, farAssessment=approved,
                farEvidence={'approved': {'sources': [source]}})
    model = dict(_current(148.11), redevelopmentPlanning=dict(complexId=HANSOL['apartmentId'], planning=plan))
    result = statutory.apply(model, HANSOL, day=DAY)
    assert 'specialRenewalScenario' not in result
    a = result['statutoryAssessment']
    assert (a['targetFar'], a['basis'], a['stars']) == (342, 'approved', 4)


def test_all_bound_districts_use_their_own_city_table(monkeypatch):
    import renewal_notices
    monkeypatch.setattr(renewal_notices, 'enrich', lambda entity, day, zone: zone)
    d = json.loads(apartment_development.BUNDANG_ZONES.read_text())
    assert len([r for r in d['zones'].values() if r.get('density')]) == 74
    numbers = []
    for aid, m in d['members'].items():
        e = dict(HANSOL, apartmentId=aid, legalDong=m['legalDong'], jibun=m['jibun'])
        s = scenario.for_apartment(e, dict(apartmentId=aid), DAY)
        z = d['zones'][m['zone']]
        if not z.get('density'):
            assert s is None
            continue
        assert s['zoneNumber'] == m['zone'] and s['existingHomes'] == z['homes']
        assert s['cases'][1]['contributionEok'] == z['density']['contributionEok']
        numbers.append(m['zone'])
    assert (len(set(numbers)), len(numbers)) == (53, 128)


def test_integrated_site_does_not_assume_large_homes_shrink():
    e = dict(HANSOL, apartmentId='41135100006260', jibun='111')
    s = scenario.for_apartment(e, dict(apartmentId=e['apartmentId']), DAY)
    assert s['assumptions']['memberSupplySqm'] == 109.1
    assert s['existingHomes'] == 1872
    assert s['cases'][1]['saleEquivalents'] < 1500


def test_render_special_facts_in_existing_table_with_collapsed_sources():
    import re
    import subprocess
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / '앱화면/real-estate-search.html').read_text()
    functions = re.search(r'    function zippickFarBuildings\(.*?(?=    function zippickSpecialZoneHtml)', html, re.S).group()
    s = scenario.for_apartment(HANSOL, MODEL, DAY)
    rated = statutory.evaluate(_current(148.11), HANSOL, day=DAY)
    script = functions + '\nconst estimate=' + json.dumps(s) + ', rated=' + json.dumps(rated) + r''';
const esc=String, assert=require('node:assert/strict');
const data={complexId:estimate.apartmentId,planning:{status:'current_only',far:{}}};
const render=()=>zippickPlanningHtml(data, {}, "", null, false, null, estimate);
function verifyTable(markup) {
  const tables = markup.match(/<table [^>]*aria-label="재건축 주요 수치"[\s\S]*?<\/table>/g);
  assert.equal(tables.length,1);
  const table=tables[0];
  assert.match(table,/특별정비 기준 용적률<\/th><td><strong>326%<\/strong> <small>분당 37구역 전체/);
  assert.match(table,/특별정비 최대 용적률<\/th><td><strong>450%/);
  assert.match(table,/사업 확정 용적률<\/th><td><strong>확정 수치 확인 전/);
  assert.match(table,/공공기여 추정액<\/th><td><strong>1,244억 원.*300%일 때 1,062억 원.*350%일 때 1,932억 원/);
  assert.match(table,/공사비 추정액<\/th><td><strong>6,755억 원/);
  assert.match(table,/일반분양 추정<\/th><td><strong>303.2가구/);
  assert.equal((table.match(/<span>300%일 때 [^<]+<\/span><span>350%일 때 [^<]+<\/span>/g) || []).length,3);
  assert.doesNotMatch(table,/기준 용적률<\/th><td><strong>공식 기준 확인 전/);
  assert.doesNotMatch(markup,/data-zpr-special-economics|특별정비 용적률별 사업비|계산 가정과 출처 보기/);
  const proof=markup.match(/<details class="zpr-details"><summary>용적률 산정 근거<\/summary>[\s\S]*?<\/details>/g);
  assert.equal(proof.length,1);
  assert.match(proof[0],/왜 326%로 계산했나요.*분당 37구역.*한솔마을1/s);
  for (const text of ['제2026-171호', '#page=134', '#page=186', '#page=238','10.63억 원'])
    assert.ok(proof[0].includes(text));
  assert.doesNotMatch(markup.replace(proof[0],''),/왜 326%|10.63억 원/);
}
verifyTable(render());
const html=zippickPlanningHtml(data, {statutoryAssessment:rated}, "", null, false, null, estimate);
verifyTable(html);
verifyTable(zippickPlanningHtml(data, {statutoryAssessment:rated}, "", {text:"기존 사업",timeline:""}, false, null, estimate));
assert.match(html, /특별정비 기준 용적률<\/dt><dd>326%/);
assert.match(html, /data-current="148.11" data-target="326"/);
assert.match(html, /용적률 차이 \+177.89%p/);
assert.match(html, /120.1%/);
assert.doesNotMatch(html, /undefined|102\.6%|법령상 최대 기준/);
data.complexId='other';
assert.doesNotMatch(render(), /공공기여 추정액|왜 326%|특별정비 기준 용적률/);
data.complexId=estimate.apartmentId;
data.planning.far.approved=342;
assert.doesNotMatch(render(), /공공기여 추정액|왜 326%|특별정비 기준 용적률/);
'''
    subprocess.run(['node', '-e', script], check=True)


def _regional_members():
    d = json.loads(apartment_development.REGIONAL_ZONES.read_text())
    for aid, m in d['members'].items():
        province, district, dong, lot = m['address'].split()
        yield m['name'], dict(apartmentId=aid, province=province, district=district,
                              legalDong=dong, jibun=lot, name=m['complexName'])


def test_regional_standards_cover_all_members_and_render_without_bundang_assumptions():
    import re
    import subprocess
    from pathlib import Path
    import reconstruction_funding
    rows = []
    for name, entity in _regional_members():
        model = {'apartmentId': entity['apartmentId']}
        s = scenario.for_apartment(entity, model, DAY)
        assert s['districtLabel'] == name
        targets = [c['targetFar'] for c in s['cases']]
        assert sorted(set(targets)) == targets
        assert s['cases'][1]['kind'] == 'baseline'
        assert s['facts']['standardFar'] == targets[1]
        assert all(c['constructionEok'] > 0 for c in s['cases'])
        assert scenario.for_apartment(dict(entity, jibun='999999'), model, DAY) is None
        assert scenario.for_apartment(entity, dict(model, projectPlan={'plannedFloorAreaRatio': 332}), DAY) is None
        assert reconstruction_funding.estimate(dict(model, specialRenewalScenario=s), entity)['targetFar'] == targets[1]
        rows.append(s)
    assert (len(rows), len({s['districtLabel'] for s in rows})) == (94, 23)
    assert {s['facts']['standardFar'] for s in rows} == {170,280,300,320,330,350,360,363,370,430}
    html = (Path(__file__).resolve().parents[1] / '앱화면/real-estate-search.html').read_text()
    functions = re.search(r'    function zippickFarBuildings\(.*?(?=    function zippickSpecialZoneHtml)', html, re.S).group()
    script = functions + r"""
const esc=String, assert=require('node:assert/strict');
for (const s of JSON.parse(require('fs').readFileSync(0,'utf8'))) {
  const markup=zippickPlanningHtml({complexId:s.apartmentId,planning:{status:'current_only',far:{}}},{},'',null,false,null,s);
  assert.ok(markup.includes(s.districtLabel));
  assert.ok(markup.includes('왜 '+s.facts.standardFar+'%로 계산했나요?'));
  assert.ok(markup.includes(s.sourceLabel));
  if (s.facts.planPriorFar) {
    assert.match(markup,/계획상 종전 용적률.*기존 주택 면적을 알 수 없어요/s);
    assert.doesNotMatch(markup,/종전 용적률이 필요해요|data-zpr-far-points/);
  }
  assert.equal(markup.includes("공람안 가정"), s.draft);
  assert.doesNotMatch(markup,/성남시|분당 |undefined|NaN|null%/);
  assert.equal(markup.includes('기준 금액 미확인'), !s.facts.contributionEok);
  assert.equal(markup.includes('산정 보류'), !s.assumptions.memberSupplySqm);
}
"""
    subprocess.run(['node', '-e', script], check=True, input=json.dumps(rows), text=True)


def test_guwol_district_plan_tile_seam_does_not_disable_verified_membership():
    e = next(e for name, e in _regional_members() if '구월 B1' in name)
    plan = dict(partialCoverage=True, matchedAreas=[dict(type='district_unit_plan', matchStatus='partial')])
    model = dict(_current(226.3), apartmentId=e['apartmentId'], identity=e,
                 redevelopmentPlanning=dict(complexId=e['apartmentId'], planning=plan))
    result = statutory.apply(model, e, day=DAY)
    s = result['specialRenewalScenario']
    assert s['draft'] and s['cases'][1]['contributionEok'] == 1361.19
    assert result['statutoryAssessment']['targetFar'] == 430
    assert result['feasibility']['comparison']['referenceFloorAreaRatio'] == 430
    plan['matchedAreas'][0]['type'] = 'special_maintenance_zone'
    assert scenario.for_apartment(e, model, DAY) is None
    plan['matchedAreas'] = []
    assert scenario.for_apartment(e, model, DAY) is None


def test_region_refresh_with_multiple_rates_and_no_duplicate_high_case(monkeypatch):
    monkeypatch.delenv(redevelopment_planning.FLAG, raising=False)
    for name, target in [('중동 은하마을', 350), ('평촌 A-19구역',330), ('일산 정발마을 2·3단지',170)]:
        e = next(e for n,e in _regional_members() if n == name)
        m = dict(_current(150), apartmentId=e['apartmentId'], identity=e, statutoryAssessment={'targetFar':300})
        result = redevelopment_planning.with_planning(m, e, day=DAY)
        assert result['statutoryAssessment']['targetFar'] == target
        if name == '중동 은하마을':
            assert [c['targetFar'] for c in result['specialRenewalScenario']['cases']] == [325,350]


def test_designated_district_with_partial_parcel_never_rates_the_entire_apartment():
    e = next(e for name, e in _regional_members() if e['apartmentId'] == '41410100007553')
    plan = dict(partialCoverage=True, matchedAreas=[
        dict(type='maintenance_zone', matchStatus='partial', boundaryScope='representative_parcel')])
    model = dict(_current(220), apartmentId=e['apartmentId'], identity=e,
                 redevelopmentPlanning=dict(complexId=e['apartmentId'], planning=plan))
    r = statutory.apply(model, e, day=DAY)
    assert r['specialRenewalScenario']['districtOnly']
    assert r['statutoryAssessment']['targetFar'] == 330
    assert r['statutoryAssessment']['reasonCode'] == 'partial_district'
    assert r['statutoryAssessment']['stars'] is None
    plan['multipleSpecialAreas'] = True
    assert scenario.for_apartment(e, model, DAY) is None


def test_reference_does_not_replace_site_stars_or_use_the_contribution_ratio():
    entity = dict(HANSOL, apartmentId='41135100006268', name='파크타운',
                  legalDong='수내동', jibun='51', households=749)
    model = dict(apartmentId=entity['apartmentId'], identity=entity, status='identity_unverified',
                 currentFloorAreaRatio=dict(status='unconfirmed', reason='identity_unverified'))
    result = statutory.apply(model, entity, day=DAY)
    assert result['statutoryAssessment']['stars'] is None
    assert result['currentFloorAreaRatio']['status'] == 'unconfirmed'
    s = result['specialRenewalScenario']
    r = s['referenceRating']
    assert (r['scope'], r['currentFar'], r['targetFar'], r['stars'], r['page']) == ('district', 211.8, 326, 4, 134)
    assert r['affectsOverallScore'] is False
    for state in ('connection_error', 'loading', 'stale', 'invalid_source'):
        output = statutory.apply(dict(model, status=state), entity, day=DAY)
        assert 'referenceRating' not in output.get('specialRenewalScenario', {})
    assert 'referenceRating' not in statutory.apply(_current(148.11), dict(HANSOL, households=1651),
                                                     day=DAY)['specialRenewalScenario']
    assert 'referenceRating' not in scenario.with_reference_rating(
        scenario.for_apartment(entity, model, DAY), dict(entity, households=750), model, DAY)


def test_incheon_draft_site_and_joint_inventory_use_exact_members():
    for aid, homes, far, scope in [('28177100005513', 390, 251, 'plan_site'),
                                    ('28245100009503', 1004, 249.99, 'plan_group')]:
        e = next(e for _, e in _regional_members() if e['apartmentId'] == aid)
        e['households'] = homes
        m = dict(apartmentId=aid, identity=e, status='partial')
        s = statutory.apply(m, e, day=DAY)['specialRenewalScenario']
        r = s['referenceRating']
        assert s['draft'] and r['scope'] == scope and r['currentFar'] == far
        assert r['targetFar'] == s['facts']['standardFar'] and r['addressPage'] == 79
        assert r['currentFar'] != s['facts']['previousFar']
        assert 'referenceRating' not in scenario.with_reference_rating(
            dict(scenario.for_apartment(e, m, DAY), districtOnly=True), e, m, DAY)


def test_zone_only_reference_renders_as_district_and_rejects_unrelated_or_conflicting_plan():
    import re
    import subprocess
    from pathlib import Path
    import search_server
    entity = apartment_development.zone_only_entities()['41135200618478']
    m = search_server._zone_only_report(entity)['report']['reconstructionConditions']
    s = m['specialRenewalScenario']
    assert s['referenceRating']['scope'] == 'district'
    assert not m.get('statutoryAssessment')
    html = (Path(__file__).resolve().parents[1] / '앱화면/real-estate-search.html').read_text()
    functions = re.search(r'    function zippickFarBuildings\(.*?(?=    function zippickSpecialZoneHtml)', html, re.S).group()
    script = functions + r"""
const esc=String, assert=require('node:assert/strict');
const s=JSON.parse(require('fs').readFileSync(0,'utf8'));
const data={complexId:s.apartmentId,planning:{status:'current_only',far:{}}};
const render=()=>zippickPlanningHtml(data,{},'',null,false,null,s);
assert.match(render(),/구역 전체 참고 별점.*연면적 증가 여력은 매우 높아요/s);
assert.match(render(),/구역 현황 용적률.*85.2%.*특별정비 기준 용적률.*250%/s);
assert.match(render(),/용적률 산정 근거.*현황표 135쪽/s);
assert.doesNotMatch(render(),/data-zpr-business-rated|단지 기준으로 복원|별점 보류/);
data.planning.far.approved=300;
assert.doesNotMatch(render(),/data-zpr-rating-scope/);
delete data.planning.far.approved;
s.referenceRating.apartmentId='unrelated';
assert.doesNotMatch(render(),/data-zpr-rating-scope/);
"""
    subprocess.run(['node', '-e', script], input=json.dumps(s), text=True, check=True)


def test_no_trade_size_offers_renewal_report_for_exact_member_or_exit_reference(monkeypatch):
    import search_server as server
    import station_site_overlap
    entity = dict(HANSOL, name='한솔4단지주공')
    monkeypatch.setattr(server.budget_candidates, 'apartment_candidate_result', lambda **kw: None)
    monkeypatch.setattr(server.budget_candidates, '_price_lookup_entity', lambda *args: entity)
    monkeypatch.setattr(server, '_molit_area_options_with_fallback', lambda *a, **kw: ([], 24))
    params = dict(name=entity['name'], region=entity['district'], apartment_id=entity['apartmentId'], min_area=59)
    data, code = server._apartment_affordability(params)
    assert code == 200 and data['priceStatus'] == 'no_trade_area'
    assert data['renewalReportId'] == entity['apartmentId']
    assert server._apartment_affordability(dict(params, apartment_id='other'))[0]['renewalReportId'] is None
    entity['jibun'] = '112'
    monkeypatch.setattr(station_site_overlap, 'for_apartment', lambda _: {})
    assert server._apartment_affordability(params)[0]['renewalReportId'] is None
    monkeypatch.setattr(station_site_overlap, 'for_apartment', lambda _: {'exitReference': {'percent': 56.76}})
    assert server._apartment_affordability(params)[0]['renewalReportId'] == entity['apartmentId']
    assert server._apartment_affordability(dict(params, apartment_id='other'))[0]['renewalReportId'] is None


def test_parcel_reference_requires_all_households_and_single_lot(monkeypatch):
    import reconstruction_gap_evidence as gap
    ids = {'41285100008011':208, '41285100008009':204, '41285100008007':178}
    lot = '4128510500107870000'
    e = next(e for _, e in _regional_members() if e['apartmentId'] == '41285100008011')
    s = scenario.for_apartment(e, dict(apartmentId=e['apartmentId']), DAY)
    site = dict(memberCount=3, registeredHouseholds=590, singleParcel=True, currentFar=None,
                floorAreaForRatioSqm=87031.97, landAreaSqm=None, checkedAt=DAY.isoformat(),
                sourceUrl='https://www.data.go.kr/data/15134735/openapi.do')
    monkeypatch.setattr(gap, 'shared_register_site', lambda *a, **kw: site)
    check = lambda: scenario._register_reference(e, {}, DAY, s, lot, ids)
    assert check()['currentFar'] == 183.4 and check()['scope'] == 'shared_parcel'
    site['singleParcel'] = False
    assert check() is None
    site.update(singleParcel=True, registeredHouseholds=589)
    assert check() is None


@pytest.mark.parametrize('aid,scope,current,target,page', [
    ('30170100011673', 'district', 226, 363, 7),
    ('30170100011629', 'district', 220, 363, 7),
    ('30230100011743', 'district', 231, 370, 7),
    ('26320100004340', 'district', 267.54, 370, 7),
    ('26350100004528', 'district', 258.9, 360, 7),
    ('41192100007119', 'district', 218.1, 350, 166),
    ('41285200008025', 'published_site', 97.8, 170, 150),
    ('41285200008026', 'published_site', 97, 170, 150),
    ('41410100007569', 'reviewed_site', 225.6, 330, 168),
    ('41410100007553', 'district_estimate', 215.31, 330, 168),
    ('41410100007549', 'district_estimate', 225.62, 330, 168),
])
def test_municipal_inventory_scope(aid, scope, current, target, page):
    e = next(e for _, e in _regional_members() if e['apartmentId'] == aid)
    e['households'] = json.loads(apartment_development.REGIONAL_ZONES.read_text())['members'][aid]['households']
    m = dict(apartmentId=aid, identity=e, status='partial')
    if scope == 'district_estimate':
        m['redevelopmentPlanning'] = dict(complexId=aid, planning=dict(partialCoverage=True, matchedAreas=[
            dict(type='maintenance_zone', matchStatus='partial', boundaryScope='representative_parcel')]))
    result = statutory.apply(m, e, day=DAY)
    s = result['specialRenewalScenario']
    assert result['statutoryAssessment']['stars'] is None
    r = s['referenceRating']
    assert (r['scope'], r['currentFar'], r['targetFar'], r['page']) == (scope, current, target, page)
    assert not r['affectsOverallScore']
    assert 'referenceRating' not in scenario.with_reference_rating(
        scenario.for_apartment(e, m, DAY), dict(e, households=e['households']+1), m, DAY)


def test_plan_prior_is_not_a_current_ratio_or_a_rating():
    for name, e in _regional_members():
        if not name.startswith('평촌'):
            continue
        aid = e['apartmentId']
        e['households'] = json.loads(apartment_development.REGIONAL_ZONES.read_text())['members'][aid]['households']
        m = dict(apartmentId=aid, identity=e, status='partial')
        s = scenario.for_apartment(e, m, DAY)
        assert s['facts']['planPriorFar'] == (206 if 'A-18' in name else 207)
        assert 'districtCurrentFar' not in s['facts']
        assert 'referenceRating' not in scenario.with_reference_rating(s, e, m, DAY)


def test_only_reviewed_amendment_keeps_district_scenario(monkeypatch):
    e = next(e for name, e in _regional_members() if name == '평촌 A-18구역')
    m = dict(apartmentId=e['apartmentId'])
    zone = apartment_development.special_zone(e, DAY)
    event = dict(kind='change', method='zone', date='2026-06-15', number='경기도 안양시 고시 제2026-118호',
                 url='https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=639256')
    monkeypatch.setattr(apartment_development, 'special_zone', lambda *_: dict(zone, latestNotice=event))
    s = scenario.for_apartment(e, m, DAY)
    assert s['facts']['standardFar'] == 330 and s['facts']['maximumFar'] == 360
    assert s['reviewedChange']['page'] == 6
    original = event.copy()
    for change in [dict(kind='withdrawal'), dict(url=event['url']+'0'), dict(date='2026-07-01'),
                   dict(number='제2026-119호'), dict(method='parcel')]:
        event = dict(original, **change)
        assert scenario.for_apartment(e, m, DAY) is None
