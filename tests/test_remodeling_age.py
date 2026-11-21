"""A missing comparative choice must not hide a verified 15-year age condition."""
import copy
import datetime as dt
import json

import pytest
import remodeling_age
import reconstruction_ai as ai
from test_reconstruction_ai import DAY, isolated_ai
from test_renewal_zoning_policy import FIXTURE
from test_report_renewal_titles import renewal_run


@pytest.mark.parametrize('province', ['서울특별시', '경기도', '인천광역시'])
@pytest.mark.parametrize('approved,status', [
    ('2011-11-17', 'not_yet'), ('2011-11-16', 'met'), ('2006-11-16', 'met'),
    ('2011-11', 'date_uncertain'), ('2011', 'date_uncertain'), ('2010-11', 'met'),
    ('20111116', 'met'), ('2027-01-01', 'unknown'), ('2011-02-30', 'unknown'),
    ('2011-13', 'unknown'), ('', 'unknown')])
def test_actual_anniversary_and_incomplete_dates(province, approved, status):
    result = remodeling_age.review({'province': province, 'approvedAt': approved}, day=DAY)
    assert result['status'] == status
    assert result['ageConditionMet'] is (True if status == 'met' else False if status == 'not_yet' else None)
    assert result['affectsScore'] is False and result['approvalProbability'] is None
    assert bool(result['headline']) == (status == 'met')


def test_unknown_region_or_age_only_cannot_inherit_a_verified_age_requirement():
    for entity in ({'province': '부산광역시', 'approvedAt': '2006-11-16'},
                   {'province': '서울특별시', 'buildingAge': 20}):
        view = remodeling_age.review(entity, day=DAY)
        assert view['ageConditionMet'] is None and not view['headline']


def test_leap_day_and_stale_rule_review_never_assert_early_eligibility():
    e = {'province': '서울특별시', 'approvedAt': '2012-02-29'}
    assert remodeling_age.review(e, day=dt.date(2027, 2, 28))['ageConditionMet'] is False
    assert remodeling_age.review(e, day=dt.date(2027, 3, 1))['ageConditionMet'] is True
    assert remodeling_age.review(e, day=dt.date(2028, 3, 1))['status'] == 'local_rule_unverified'


def test_shared_ai_output_preserves_age_screening_without_selecting_or_scoring_a_route(monkeypatch, isolated_ai):
    e = copy.deepcopy(FIXTURE['entity']); e['approvedAt'] = '2006-11-16'
    model = copy.deepcopy(FIXTURE['model']); model['profile'] = {}; model['planningReference'] = {}
    monkeypatch.setattr(ai, '_development', lambda *a: {'status': 'not_found', 'projects': []})
    result = ai.review(e, model, day=DAY)
    assert result['comparison']['routeDecision']['status'] == 'deferred'
    assert result['remodelingAge']['ageConditionMet'] is True
    assert result['rating']['points'] is None and result['routeDecision']['method'] is None
    for area in ['59', '84', '59']:
        assert ai.review({**e, 'areaLabel': area}, model, day=DAY)['remodelingAge'] == result['remodelingAge']
    wrong = {**model, 'apartmentId': 'another'}
    assert ai.review(e, wrong, day=DAY)['remodelingAge']['ageConditionMet'] is None


@pytest.mark.parametrize('approved', ['2006-11-16', '1992-04-27'])
def test_actual_renderer_leads_with_missing_design_and_keeps_age_as_evidence(approved,monkeypatch):
    e=copy.deepcopy(FIXTURE['entity']);e['approvedAt']=approved
    model=copy.deepcopy(FIXTURE['model']);model['profile']['buildingCoverageRatio']=None
    monkeypatch.setattr(ai,'_development',lambda *a,**k:{'status':'not_found','projects':[]})
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})
    model['aiReview']=ai.review(e,model,day=DAY)
    renewal_run(r'''
const item=oldApartment();Object.assign(item,ENTITY);item.reconstructionConditions=MODEL;
for(const areaLabel of ['59','84','59']){
 const selected={...item,areaLabel},html=zippickDevelopmentHtml(selected);
 assert.ok(html.includes(MODEL.aiReview.rating.conclusionTitle));
 assert.match(html,/15년 연한/);assert.match(html,/구조 안전/);
 assert.doesNotMatch(html,/추진 가능성은 낮게|추진 가능성은 높게|두 방식의 별점/);
 assert.equal(zippickSectionRatingData(selected,'단지 변화',{}),null);
}
attach(item);
assert.equal(zippickSectionRatingData(item,'단지 변화',{}).points,2.5);
'''.replace('ENTITY',json.dumps(e,ensure_ascii=False)).replace('MODEL',json.dumps(model,ensure_ascii=False)),extra=['zippickSectionRatingData'])
