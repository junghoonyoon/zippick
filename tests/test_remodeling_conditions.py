import copy
import json

import pytest
import remodeling_conditions as conditions
import renewal_comparison
import reconstruction_ai as ai
from test_reconstruction_ai import DAY, isolated_ai, response
from test_renewal_zoning_policy import FIXTURE
from test_report_renewal_titles import renewal_run


def case(**updates):
    entity=copy.deepcopy(FIXTURE['entity']);entity['approvedAt']='2006-03-31'
    model=copy.deepcopy(FIXTURE['model'])
    model['profile'].update(mainBuildingCount=20,parkingSpaces=1693,**updates)
    model['planningReference']={}
    p=ai.prepare(entity,model,day=DAY)
    return entity,model,p['remodeling'],p['comparison']


def answer(p,score=2,basis='mixed_conditions',route='remodeling'):
    answers={key:{'score':score} for key in p['state']['questions']}
    answers[conditions.BASIS]={'choice':basis}
    if p['routeNeeded']:answers[conditions.ROUTE]={'choice':route,'probabilities':{route:.96}}
    return {'checkedAt':DAY.isoformat(),'answers':answers}



@pytest.mark.parametrize('raw',[0,1,2,3,4])
def test_legacy_model_answers_cannot_grade_observed_remodeling_conditions(raw):
    e,m,p,cp=case();v=conditions.review(p,answer(p,raw))
    assert v['points'] is None and v['status']=='insufficient'
    assert v['observed']==p['state']['observed']
    assert v['approvalProbability'] is None


def test_verified_floors_remain_observations_without_extension_approval():
    e,m,p,cp=case(minFloors=10,maxFloors=35,floorScope='all_residential_buildings',floorSourceUrl='https://www.data.go.kr/test')
    v=conditions.review(p,answer(p,4))
    assert v['observed']['maxFloors']==35 and v['points'] is None
    assert v['observed']['verticalReference']['approved'] is False


def test_cached_answers_never_trigger_paid_evaluation(monkeypatch,isolated_ai):
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a,**k:pytest.fail('No paid inference'))
    e,m,p,cp=case();assert ai.evaluate_many([(e,m)],day=DAY)['paidCalls']==0
    assert ai.review(e,m,day=DAY)['rating']['points'] is None
