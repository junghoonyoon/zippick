"""Ratios, age and site scale never manufacture a feasibility verdict."""
import copy
import datetime as dt
import itertools
import json
from pathlib import Path

import pytest
import reconstruction_ai as ai
import renewal_evidence as evidence

DAY=dt.date(2026,11,19)
FIXTURE=json.loads((ai.config.ROOT/'tests/fixtures/woosung_zoning_20261116.json').read_text())


@pytest.fixture(autouse=True)
def independent_sources(monkeypatch):
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})
    monkeypatch.setattr(ai,'_development',lambda *a,**k:{'status':'not_found','projects':[]})
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a,**k:pytest.fail('No speculative inference'))


def case(age=26,far=254.2,bcr=22.87,hh=2399,buildings=41):
    e=copy.deepcopy(FIXTURE['entity']);m=copy.deepcopy(FIXTURE['model'])
    e.update(approvedAt=f'{DAY.year-age}-03-31',households=hh)
    m['profile'].update(floorAreaRatio=far,buildingCoverageRatio=bcr,households=hh,mainBuildingCount=buildings,landAreaSqm=50000)
    return e,m


def review(e,m):
    return evidence.review(e,m,ai.prepare(e,m,day=DAY))


def report_harness():
    # The live checkout has the current report harness; this repair worktree
    # intentionally does not copy unrelated frontend changes into its baseline.
    import importlib.util
    import sys
    for name in ['test_common_purchase_verdict','test_report_renewal_titles']:
        target=ai.config.ROOT/'tests'/f'{name}.py'
        if name in sys.modules and Path(sys.modules[name].__file__).samefile(target):
            continue
        spec=importlib.util.spec_from_file_location(name,target)
        module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
    return sys.modules['test_report_renewal_titles'],sys.modules['test_common_purchase_verdict']


@pytest.mark.parametrize('far,bcr,hh',list(itertools.product([None,100,150,218.7,254.2,350],[None,5,22.87,45],[200,4000])))
def test_every_ratio_band_and_scale_remains_unassessed(far,bcr,hh):
    e,m=case(far=far,bcr=bcr,hh=hh);v=review(e,m)
    assert v['rating']['points'] is v['possibilityDecision']['level'] is None
    assert v['routeDecision']['method'] is None
    assert all(method['points'] is None for method in v['rating']['methods'])
    assert v['comparison']['selectedPoints'] is None
    text=json.dumps(v['rating'],ensure_ascii=False)
    assert all(word not in text for word in ['추진 가능성은 낮게','추진 가능성은 높게','부담을 크게','옆으로 넓힐 여건은','사업성에 유리','사업성에 불리'])


def test_factual_scale_age_and_floor_values_remain_visible():
    e,m=case();m['profile'].update(floorScope='all_residential_buildings',floorSourceUrl='https://www.data.go.kr/test',minFloors=10,maxFloors=25)
    v=review(e,m);text=' '.join(row['text'] for row in v['rating']['conclusionReasons'])
    for value in ['254.2%','22.87%','2,399세대','41개','25층',e['approvedAt']]:assert value in text
    assert v['remodelingAge']['ageConditionMet'] is True
    assert v['rating']['points'] is None


@pytest.mark.parametrize('status',['stale','connection_error','identity_unverified','invalid_source','access_denied','loading','license_unverified'])
def test_source_failure_does_not_leak_old_cached_grade(status):
    e,m=case();m.update(status=status,aiReview={'rating':{'status':'ready','points':5,'headline':'추진 가능성은 높게 봐요'}})
    v=review(e,m)
    assert v['rating']['status']==('pending' if status=='loading' else 'unavailable')
    assert v['rating']['points'] is None and not v['rating']['conclusionReasons']


@pytest.mark.parametrize('target',[150,254.2,300])
def test_same_site_official_comparison_is_arithmetic_not_grade(target):
    e,m=case();p=ai.prepare(e,m,day=DAY)
    p['comparison']['state']['capacityMetrics']={'siteScopeVerified':True,'current':254.2,'target':target,'basisLabel':'공식 계획'}
    v=evidence.review(e,m,p);c=v['comparison']['capacityMetrics']
    assert c['differencePp']==round(target-254.2,2)
    assert c['additionalSaleUnits'] is None
    assert v['rating']['points'] is None and v['routeDecision']['method'] is None


def test_ordinance_and_different_project_scope_cannot_be_actual_capacity():
    e,m=case();p=ai.prepare(e,m,day=DAY)
    p['comparison']['state']['capacityMetrics']={'siteScopeVerified':False,'current':254.2,'target':500,'basisLabel':'참고 조례'}
    v=evidence.review(e,m,p)
    assert v['comparison']['capacityMetrics'] is None
    assert v['comparison']['capacityReference']['target']==500
    assert v['comparison']['capacityReference']['differencePp'] is None
    assert v['comparison']['capacityReference']['increasePercentOfCurrent'] is None
    assert v['routeDecision']['method'] is None


def test_conflicting_ratio_is_excluded_even_if_original_payload_keeps_it():
    e,m=case();m['profile']['fieldIssues']=[{'field':'floorAreaRatio','code':'area_ratio_mismatch','reportedValue':254.2,'calculatedValue':140}]
    v=review(e,m);o=v['remodelingConditions']['observed']
    assert o['floorAreaRatio'] is None
    text=' '.join(row['text'] for row in v['rating']['conclusionReasons'])
    assert '254.2%' in text and '140%' in text and '맞지 않아' in text
    assert '254.2%. 현재 층 면적' not in text


def test_official_progress_is_preserved_without_predicting_success(monkeypatch):
    e,m=case();own={'status':'confirmed','projects':[{'name':'공식 사업','stageLabel':'조합설립인가'}],'rating':{'projectType':'remodeling'}}
    monkeypatch.setattr(ai,'_development',lambda *a,**k:own)
    v=review(e,m)
    assert v['rating']['status']=='official_project'
    assert v['routeDecision']['status']=='confirmed'
    assert v['rating']['points'] is None and v['possibilityDecision']['level'] is None


@pytest.mark.parametrize('target',[150,254.2,280,400])
def test_construction_comparison_never_labels_business_or_assigns_stars(target):
    old={'status':'assessed','direction':'favorable','headline':'사업성에 유리한 건축 조건이에요','reason':'사업비를 충당할 여지가 커요',
        'rating':{'points':5},'comparison':{'currentFloorAreaRatio':254.2,'referenceFloorAreaRatio':target,'siteScopeVerified':True}}
    v=evidence.construction_comparison(old)
    assert 'rating' not in v and v['direction']=='not_assessed'
    assert v['comparison']['differencePp']==round(target-254.2,2)
    assert '사업성에 유리' not in v['headline'] and '사업비를 충당' not in v['reason']


def test_actual_report_shows_facts_and_no_speculative_stars(monkeypatch):
    import os
    report,common=report_harness()
    if os.environ.get('RENEWAL_HTML'):
        monkeypatch.setattr(report,'HTML',Path(os.environ['RENEWAL_HTML']))
        monkeypatch.setattr(common,'HTML',Path(os.environ['RENEWAL_HTML']))
    e,m=case();m['aiReview']=review(e,m)
    report.renewal_run(r'''
const item=oldApartment();Object.assign(item,ENTITY);item.reconstructionConditions=MODEL;
const html=zippickDevelopmentHtml(item),stars=zippickSectionRatingData(item,'단지 변화',{});
assert.equal(stars,null);
const comparison=item.reconstructionConditions.aiReview.regulatoryComparison;
assert.ok(html.includes(comparison.siteAssessment?.title || comparison.headline));
assert.ok(html.includes(comparison.remodelingAssessment.title));
for(const fact of ['254.2%','22.87%','2,399세대','주건축물','41개'])assert.ok(html.includes(fact),fact);
assert.doesNotMatch(html,/두 방식의 별점|사업성에 유리|사업성에 불리/);
assert.match(html,/건축 여력 근거 보기/);
assert.ok(html.includes(comparison.limitation));
'''.replace('ENTITY',json.dumps(e,ensure_ascii=False)).replace('MODEL',json.dumps(m,ensure_ascii=False)),extra=['zippickSectionRatingData'])


def test_old_cached_rating_does_not_reappear_in_report(monkeypatch):
    import os
    report,common=report_harness()
    if os.environ.get('RENEWAL_HTML'):
        monkeypatch.setattr(report,'HTML',Path(os.environ['RENEWAL_HTML']))
        monkeypatch.setattr(common,'HTML',Path(os.environ['RENEWAL_HTML']))
    e,m=case();m['aiReview']={'version':'reconstruction-ai-v2','method':'common_rules',
        'rating':{'method':'common_rules','status':'ready','points':5,'calculationVersion':'renewal-common-rules-v2','headline':'추진 가능성은 높게 봐요'}}
    report.renewal_run(r'''
const item=oldApartment();Object.assign(item,ENTITY);item.reconstructionConditions=MODEL;
const html=zippickDevelopmentHtml(item),stars=zippickSectionRatingData(item,'단지 변화',{});
assert.doesNotMatch(html,/추진 가능성은 높게|5\.0\/5/);
assert.ok(stars?.points==null);
'''.replace('ENTITY',json.dumps(e,ensure_ascii=False)).replace('MODEL',json.dumps(m,ensure_ascii=False)),extra=['zippickSectionRatingData'])


def test_legacy_public_entry_points_withhold_injected_model_grades():
    import renewal_rating,renewal_comparison,remodeling_conditions,renewal_rules
    e,m=case();p=ai.prepare(e,m,day=DAY);answer={'answers':{'anything':{'score':4}}}
    for v in [renewal_rating.review(p['rating'],answer),remodeling_conditions.review(p['remodeling'],answer)]:
        assert v['points'] is None
    assert renewal_rules.review(e,m,p)['rating']['points'] is None
    assert renewal_comparison.review(p['comparison'],answer,configured=True)['selectedPoints'] is None


def test_retired_calibration_helpers_cannot_return_points():
    import renewal_rules,renewal_rating,remodeling_conditions
    e,m=case();p=ai.prepare(e,m,day=DAY)
    assert renewal_rules.method_view('remodeling',40,{'ageConditionMet':True},p['remodeling']['state']['observed'],None)['points'] is None
    assert 'missing' in renewal_rating.calibration(p['rating']['state'],'reconstruction','improvement')
    v=remodeling_conditions.review(p['remodeling'],{'answers':{}})
    assert '판단 보류' in str(remodeling_conditions.reasons(v))


@pytest.mark.parametrize(('years', 'mode'), [(9, 'new'), (10, 'expandable'), (19, 'expandable'), (20, None), (24, None)])
def test_report_age_display_boundaries(monkeypatch, years, mode):
    import os
    report, common = report_harness()
    preview = Path(os.environ.get('RENEWAL_HTML', str(report.HTML)))
    monkeypatch.setattr(report, 'HTML', preview)
    monkeypatch.setattr(common, 'HTML', preview)
    e, m = case(age=years)
    m['aiReview'] = review(e, m)
    report.renewal_run(r"""
const item=oldApartment(); Object.assign(item, ENTITY); item.reconstructionConditions=MODEL;
const html=zippickDevelopmentHtml(item);
if (MODE) assert.ok(html.includes('data-renewal-display="'+MODE+'"'),html);
else assert.doesNotMatch(html,/data-renewal-display="(?:new|expandable)"/);
if (MODE==='new') {
  const summary=html.split('<details class="zpr-evidence-details">')[0];
  assert.doesNotMatch(summary,/class="zpr-renewal-option"|사업성 별점/);
  assert.match(html,/<summary>단지 건축 자료 보기/);
  assert.match(html,/연식은 강점/);
}
if (MODE==='expandable') assert.match(html,/<details class="zpr-evidence-details"><summary>재건축·리모델링 조건 비교 보기/);
""".replace('ENTITY', json.dumps(e, ensure_ascii=False)).replace('MODEL', json.dumps(m, ensure_ascii=False)).replace('MODE', json.dumps(mode)))


@pytest.mark.parametrize('project_type', ['reconstruction', 'redevelopment'])
def test_active_project_preserves_official_stage_without_physical_assessment(monkeypatch, project_type):
    import os
    report, common = report_harness()
    preview = Path(os.environ.get('RENEWAL_HTML', str(report.HTML)))
    monkeypatch.setattr(report, 'HTML', preview)
    monkeypatch.setattr(common, 'HTML', preview)
    e, m = case(age=47)
    m['aiReview'] = review(e, m)
    regulatory = m['aiReview']['regulatoryComparison']
    regulatory.update(capacityReview=None, siteAssessment=None, ratioEvidence={})
    report.renewal_run(r"""
const item=oldApartment(); Object.assign(item, ENTITY); item.reconstructionConditions=MODEL;
attach(item,'재건축','사업시행인가');
item.futureTransformation.ownDevelopment.projects[0].projectType=KIND;
const html=zippickDevelopmentHtml(item);
assert.match(html,/사업시행/);
assert.doesNotMatch(html,/리모델링 평가|재건축·리모델링 조건 비교 보기|data-renewal-display="new"/);
assert.doesNotMatch(html,/재건축 건축 여력 별점|data-zpr-business-rated|data-reconstruction-funding-rated/);
""".replace('ENTITY', json.dumps(e, ensure_ascii=False)).replace('MODEL', json.dumps(m, ensure_ascii=False)).replace('KIND', json.dumps(project_type)))
