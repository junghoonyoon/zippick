"""Two explicit stages: comparative route fit, then that route's conditions."""
import copy
import pytest
import renewal_comparison as comparison
import renewal_rating as rating
from test_reconstruction_ai import DAY
from test_renewal_zoning_policy import prepared, answers, isolated_ai, no_live_development


def case(age=23,current=269.82,target=300):
    state=copy.deepcopy(prepared()['state'])
    state['catalogueFacts'].update(yearsSinceApproval=age,buildingAge=age,
                                  approvedAt=f'{DAY.year-age}-03-31' if age is not None else None)
    state['facts']['floorAreaRatio']=current
    state['zoning']['zoneName']='준공업지역' if target==400 else '제3종일반주거지역'
    return state,comparison.prepare(state,day=DAY)


def verdict(p,key='remodeling',probability=.96):
    return comparison.review(p,{'checkedAt':DAY.isoformat(),'answers':{
        comparison.SCHEME:{'choice':key,'probabilities':{key:probability}}}},configured=True)



@pytest.mark.parametrize('age,current,target',[(23,269.82,300),(40,180,300),(40,350,300),(40,270,400),(None,None,300)])
@pytest.mark.parametrize('choice',['reconstruction','remodeling','defer'])
def test_observed_density_and_an_ai_choice_cannot_select_a_superior_route(age,current,target,choice):
    _,p=case(age,current,target);v=verdict(p,choice)
    assert v['preferredMethod'] is None and v['selectedPoints'] is None
    assert v['routeDecision']['method'] is None
    assert v['possibilityDecision']['points'] is v['possibilityDecision']['level'] is None
