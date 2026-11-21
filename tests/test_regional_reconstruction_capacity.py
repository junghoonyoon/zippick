"""One source-bound FAR comparison drives route, stars, reasons and chart."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import apartment_reconstruction as r
import reconstruction_ai as ai
import municipal_renewal_policy as regional
import collect_reconstruction_ordinance as collector
import renewal_zoning_policy
from test_report_renewal_titles import renewal_run

DAY=dt.date(2026,11,18)
ROOT=Path(__file__).parent/'fixtures'
H=json.loads((ROOT/'hansol4_register_20261117.json').read_text())
T=json.loads((ROOT/'hansol4_titles_20261117.json').read_text())
RATIOS=json.loads((ROOT/'registered_ratio_crosschecks_20261117.json').read_text())['cases']
PLANS=json.loads((ROOT/'municipal_master_plans_20261118.json').read_text())


@pytest.fixture
def source(tmp_path,monkeypatch):
    monkeypatch.setattr(r.shared_data,'cache_path',lambda n:tmp_path/n)
    monkeypatch.setattr(r.shared_data,'status',lambda:{'status':'ready'})
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a,**kw:pytest.fail('Paid inference forbidden'))
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**kw:{'status':'out_of_coverage'})
    (tmp_path/regional.PLAN_FILE).write_text(json.dumps(PLANS))
    (tmp_path/r.ORDINANCE_CHECK_FILE).write_text(json.dumps({'records':{}}))
    import building_register_crosscheck as cross
    extra=next(x['crosscheck'] for x in RATIOS if x['entity']['apartmentId']==H['entity']['apartmentId'])
    cross_entry={**T,**{k:v for k,v in extra.items() if k!='status'}}
    monkeypatch.setattr(cross,'entry_for',lambda e:cross_entry if e['apartmentId']==H['entity']['apartmentId'] else None)
    return tmp_path


def parcel_context(entity,zone='제3종일반주거지역',plan='분당'):
    ref={'scope':'representative_parcel','zoneCoverageVerified':False,'license':'공공누리 출처표시',
         'pnu':r.parcel_pnu(entity),'sourceUrl':'https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?pnu='+r.parcel_pnu(entity),
         'checkedAt':str(DAY),'parcelAreaSqm':56280.7,'zoneNames':[zone],
         'districtPlans':['지구단위계획구역('+plan+')'] if plan else []}
    return {'identity':dict(entity),'parcelReference':ref}


def test_hansol_uses_official_apartment_326_not_city_average_315_or_unverified_378(source):
    e=H['entity'];m=r.analyze(e,H['entry'],parcel_context(e),day=DAY);v=m['aiReview'];cap=v['comparison']['capacityMetrics']
    assert m['profile']['buildingUse']=='아파트'
    assert m['planningReference']['floorAreaRatio']==280
    assert m['planningReference']['reconstructionFloorAreaRatio']==300
    assert m['regionalPlan']['target']==cap['target']==326
    assert cap['current']==148.11 and cap['differencePp']==177.89
    assert cap['increasePercentOfCurrent']==pytest.approx(120.1067)
    assert cap['kind']=='official_master_plan_reference' and cap['siteScopeVerified'] is False
    assert v['routeDecision']['method']=='reconstruction' and v['routeDecision']['status']=='selected'
    assert v['rating']['points']==v['possibilityDecision']['points']==3.6
    assert v['rating']['partial'] and v['possibilityDecision']['level']=='high'
    assert '공식 기본계획' in v['headline'] and '높게' in v['headline']
    assert v['rating']['conclusionTitle']==v['comparison']['conclusionTitle']=='확인된 조건으로 보면 재건축 가능성은 높은 편이에요.'
    assert '148.11%' in v['rating']['conclusionSubtitle'] and '326%' in v['rating']['conclusionSubtitle']
    assert '120.1%' in v['rating']['conclusionSubtitle']
    assert '%' not in v['rating']['conclusionTitle']
    assert v['rating']['businessAssessment']['level'] is None and v['paidCalls']==0
    reasons=str(v['rating']['conclusionReasons'])
    assert all(x in reasons for x in ['326%','177.89%p','120.1%','특별정비계획','승인됐다는 뜻은 아니에요'])
    assert '378%' not in reasons
    renewal_run('const item=oldApartment();Object.assign(item,'+json.dumps(e,ensure_ascii=False)+');item.reconstructionConditions='+json.dumps(m,ensure_ascii=False)+r''';
const html=zippickDevelopmentHtml(item),stars=zippickSectionRatingData(item,'단지 변화',{});
assert.match(html,/<h5>확인된 조건으로 보면 재건축 가능성은 높은 편이에요.<\/h5>/);
assert.match(html,/<p class="zpr-renewal-subtitle">확인된 증가 여력·규모 조건에서는/);
assert.equal(stars.points,3.6);assert.match(stars.scoreText,/부분 평가/);
assert.ok(html.includes(item.reconstructionConditions.aiReview.rating.conclusionTitle || item.reconstructionConditions.aiReview.rating.headline));
assert.match(html,/공식 기본계획 아파트 기준<\/span><strong>326%<\/strong>/);
assert.match(html,/대표 지번 조례 용적률<\/th><td>280%<\/td>/);
assert.match(html,/177.89%p/);assert.match(html,/120.1%/);
assert.doesNotMatch(html,/서울 외 지역은 계획 용적률|방식 선택 보류/);
''',extra=['zippickSectionRatingData'])


def test_unnamed_or_wrong_plan_falls_back_to_reviewed_city_reconstruction_exception(source):
    e=H['entity']
    for name in ['', '판교', '지구단위계획구역']:
        m=r.analyze(e,H['entry'],parcel_context(e,plan=name),day=DAY);v=m['aiReview'];cap=v['comparison']['capacityMetrics']
        assert cap['target']==300 and cap['kind']=='municipal_reconstruction_ordinance'
        assert cap['increasePercentOfCurrent']==pytest.approx(102.5522)
        assert v['routeDecision']['method']=='reconstruction'
        assert '정비사업 조례' in v['headline']


def test_date_annotation_does_not_drop_a_named_district_plan(source):
    e=H['entity'];c=parcel_context(e);c['parcelReference']['districtPlans']=['지구단위계획구역(2020-10-31)(분당)']
    m=r.analyze(e,H['entry'],c,day=DAY)
    assert m['planningReference']['districtPlanName']=='분당'
    assert m['aiReview']['comparison']['capacityMetrics']['target']==326


@pytest.mark.parametrize('change',['city','scope','draft','stale','source','use','zone','conflicting_plan'])
def test_plan_matching_never_borrows_a_nearby_or_inapplicable_maximum(source,change):
    data=copy.deepcopy(PLANS);row=data['records']['분당-2035'];e=H['entity'];ref={'districtPlanName':'분당','zoneName':'제3종일반주거지역'};building={'buildingUse':'아파트'}
    if change=='city':row['city']='고양시'
    elif change=='scope':row['targetScope']='city_average_density'
    elif change=='draft':row['status']='draft'
    elif change=='stale':row['checkedAt']='2020-01-01'
    elif change=='source':row['sourceUrl']='https://example.com/copy'
    elif change=='use':building['buildingUse']='연립주택'
    elif change=='zone':ref['zoneName']='제2종일반주거지역'
    else:data['records']['duplicate']={**row,'apartmentFarByZone':{'제3종일반주거지역':378}}
    (source/regional.PLAN_FILE).write_text(json.dumps(data))
    result=regional.regional_plan(e,ref,DAY,building=building)
    assert result['status']!='reference'


@pytest.mark.parametrize('city,base,target', [('수원시',230,300),('성남시',280,300),('고양시',250,250),('부천시',280,280),('용인시',290,290),('포천시',270,270),('과천시',300,300)])
def test_city_specific_baseline_and_reconstruction_exceptions_do_not_become_national_300(source,city,base,target):
    e={**H['entity'],'apartmentId':'other','city':city,'district':city}
    ref=r._parcel_reference(e,parcel_context(e,plan=''),DAY)
    p=renewal_zoning_policy.prepare({'identity':e,'zoning':ref},reference=ref,day=DAY)
    assert p['basicApartmentFar']==base and p['comparisonFloorAreaRatio']==target
    if city=='고양시':assert p['comparisonKind']=='municipal_ordinance_reference' # 300% in this clause is a remodeling exception


def test_unreviewed_city_and_mixed_zones_do_not_get_a_comparison_maximum(source):
    e={**H['entity'],'city':'지원밖시','district':'지원밖시'}
    ref=r._parcel_reference(e,parcel_context(e),DAY)
    p=renewal_zoning_policy.prepare({'identity':e,'zoning':ref},reference=ref,day=DAY)
    assert p['comparisonFloorAreaRatio'] is None
    e=H['entity'];ref=r._parcel_reference(e,parcel_context(e),DAY)
    ref['zoneName']='제2종일반주거지역, 제3종일반주거지역'
    assert renewal_zoning_policy.prepare({'identity':e,'zoning':ref},reference=ref,day=DAY)['comparisonFloorAreaRatio'] is None


def test_changed_city_ordinance_does_not_use_old_numerical_rules_or_another_city_check(source):
    e=H['entity'];rule=r.ordinance_rules(e)
    check={'status':'verified','effectiveAt':'2027-01-01','checkedAt':str(DAY),'sourceUrl':rule['verificationUrl']}
    (source/r.ORDINANCE_CHECK_FILE).write_text(json.dumps({'records':{'경기도|성남시':check}}))
    ref=r._parcel_reference(e,parcel_context(e),DAY)
    assert ref.get('floorAreaRatio') is None and ref['ordinanceStatus']=='changed'
    (source/r.ORDINANCE_CHECK_FILE).write_text(json.dumps({'records':{'경기도|고양시':check}}))
    ref=r._parcel_reference(e,parcel_context(e),DAY)
    assert ref['floorAreaRatio']==280


def test_same_whole_project_plan_has_priority_and_mismatched_area_does_not_supply_a_target(source):
    e=H['entity'];m={'profile':{'scope':'whole_registered_site','landAreaSqm':10000},'projectPlan':{
        'status':'ready','apartmentId':e['apartmentId'],'identityMatch':'district_dong_parcel_and_name','projectType':'재건축(공동)',
        'plannedFloorAreaRatio':350,'projectAreaSqm':10000,'checkedAt':str(DAY),'sourceUrl':'https://data.seoul.go.kr/test'}}
    assert regional.project_capacity(m,e,day=DAY)['target']==350
    for change in ['area','id','stale','type']:
        bad=copy.deepcopy(m)
        if change=='area':bad['projectPlan']['projectAreaSqm']=12000
        elif change=='id':bad['projectPlan']['apartmentId']='other'
        elif change=='stale':bad['projectPlan']['checkedAt']='2020-01-01'
        else:bad['projectPlan']['projectType']='재개발'
        assert regional.project_capacity(bad,e,day=DAY) is None


def test_official_own_project_still_hides_comparison_after_new_plan_connection(source,monkeypatch):
    monkeypatch.setattr(ai,'_development',lambda *a,**kw:{'status':'confirmed','projects':[{'name':'한솔4','stageLabel':'추진위원회승인'}],
        'rating':{'projectType':'reconstruction','stageLabel':'추진위원회승인'}})
    m=r.analyze(H['entity'],H['entry'],parcel_context(H['entity']),day=DAY)
    assert m['aiReview']['rating']['status']=='official_project'
    assert m['aiReview']['rating']['points'] is None


def test_current_version_collector_reuses_city_checks_and_preserves_records_on_quota(source,monkeypatch):
    rule=r.ordinance_rules(H['entity']);key='경기도|성남시'
    monkeypatch.setattr(collector.shared_data,'require_writer',lambda:None)
    monkeypatch.setattr(collector,'configured_regions',lambda:[(key,'성남시',rule),(key+'other','다른시',rule)])
    old={'status':'verified','effectiveAt':rule['effectiveAt'],'checkedAt':str(DAY),'sourceUrl':rule['verificationUrl']}
    (source/collector.FILE).write_text(json.dumps({'records':{key:old}}))
    from urllib.error import HTTPError
    def blocked(*a,**kw):raise HTTPError('https://www.law.go.kr',429,'quota',{},None)
    result=collector.collect_regions(opener=blocked)
    assert result['reused']==1 and result['failed']==1 and result['stoppedCode']=='429'
    saved=json.loads((source/collector.FILE).read_text())['records'][key]
    assert saved==old
