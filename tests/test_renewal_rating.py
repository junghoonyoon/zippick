import copy
import json
from types import SimpleNamespace

import pytest
import apartment_reconstruction as r
import reconstruction_ai as ai
import renewal_rating as rating
from test_reconstruction_ai import DAY,FIXTURE,response,isolated_ai
from test_reconstruction_project_opinions import WALL
from test_report_renewal_titles import renewal_run

REAL_DEVELOPMENT=ai._development


def prepare():
    model=r.analyze(FIXTURE['entity'],FIXTURE['entry'],FIXTURE['context'],day=DAY)
    return model,ai.prepare(FIXTURE['entity'],model,day=DAY)['rating']


def answered(p,reconstruction=1,remodeling=2):
    import renewal_zoning_policy
    return {'checkedAt':DAY.isoformat(),'answers':{key:(
                {'choice':'conditional_candidate'} if key==renewal_zoning_policy.SCHEME else
                {'score':reconstruction if key.startswith('reconstruction') else remodeling})
            for key in p['state']['schemes']}}


def selected_review(p,value,**kwargs):
    # Unit-test stage two independently of the route selector.
    import renewal_comparison
    state=p['state']
    raw={'identity':state['identity'],'facts':state.get('building') or {},'zoning':state.get('zoning') or {},
         'catalogueFacts':state.get('catalogue') or {},'ownDevelopment':{}}
    cp=renewal_comparison.prepare(raw,day=p['day'])
    selection=renewal_comparison.review(cp,None,configured=True)
    selection.update(status='ready',preferredMethod='reconstruction',basisCode='reconstruction',
                     routeDecision={'stage':1,'status':'selected','method':'reconstruction','label':'재건축','reason':'선택된 방식의 별점을 독립 검사해요.'})
    kwargs.setdefault('comparison',selection)
    return rating.review(p,value,**kwargs)



@pytest.mark.parametrize('raw',[0,1,2,3,4,99,None])
def test_every_legacy_model_score_is_ignored(raw):
    _,p=prepare();v=selected_review(p,answered(p,raw,raw))
    assert v['points'] is None and v['preferredMethod'] is None
    assert v['status']=='insufficient' and v['methods']==[]
    assert v['approvalProbability'] is None and v['affectsOverallScore'] is False


@pytest.mark.parametrize('issue',['stale','loading','identity_unverified'])
def test_legacy_rating_retains_source_failure_state(issue):
    _,p=prepare();p['sourceIssue']=issue;v=rating.review(p,answered(p,4,4))
    assert v['status']==('pending' if issue=='loading' else 'unavailable') and v['points'] is None


def test_official_stage_is_not_a_speculative_possibility_grade():
    _,p=prepare();p['officialActive']=True
    v=rating.review(p,answered(p,4,4))
    assert v['status']=='official_project' and v['points'] is None
