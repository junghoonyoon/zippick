"""Observed age and actual growth constrain every apartment's stars."""
import copy
import hashlib
import json

import pytest
import config
import renewal_rating as rating
from test_renewal_rating import selected_review
from test_reconstruction_ai import DAY, isolated_ai
from test_renewal_zoning_policy import prepared, answers, no_live_development


def scored(age,current,target=300,raw=4):
    p=copy.deepcopy(prepared()['rating'])
    p['state']['catalogue'].update(yearsSinceApproval=age,buildingAge=age)
    p['state']['building']['floorAreaRatio']=current
    p['state']['capacity']=({'current':current,'target':target,'differencePp':target-current,
                            'kind':'conditional_policy_scenario'} if current and target else None)
    return selected_review(p,answers(p,reconstruction=raw,remodeling=4))



@pytest.mark.parametrize('age,current,target',[(10,140,300),(23,269.82,300),(40,180,300),(40,350,300),(None,None,500)])
def test_age_and_far_arithmetic_do_not_calibrate_an_approval_score(age,current,target):
    v=scored(age,current,target)
    assert v['points'] is None and v['preferredMethod'] is None
    assert v['methods']==[]


def test_perfect_model_answers_cannot_restore_retired_stars():
    for raw in [0,2,4]:assert scored(40,180,500,raw)['points'] is None
