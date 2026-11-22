"""Current public evaluation: reproducible rules with no model or inference cache."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import reconstruction_ai as ai
import renewal_rules as rules
from test_report_renewal_titles import renewal_run

DAY=dt.date(2026,11,17)
FIXTURE=json.loads((Path(__file__).parent/'fixtures/woosung_zoning_20261116.json').read_text())


@pytest.fixture(autouse=True)
def no_inference(monkeypatch):
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a,**kw:pytest.fail('Paid inference is forbidden'))
    monkeypatch.setattr(ai.typesafe_jev,'configured',lambda:False)


def case(age=20,far=270,coverage=22,households=1300,buildings=20,land=50000):
    e=copy.deepcopy(FIXTURE['entity']);m=copy.deepcopy(FIXTURE['model'])
    e.update(approvedAt=f'{DAY.year-age}-03-31',households=households)
    m['profile'].update(floorAreaRatio=far,buildingCoverageRatio=coverage,households=households,
        mainBuildingCount=buildings,landAreaSqm=land,parkingSpaces=None)
    return e,m



@pytest.mark.parametrize('age,far,coverage',[(10,100,5),(20,218.7,22),(40,350,45),(40,None,None)])
def test_observed_conditions_never_become_unvalidated_possibility_grades(age,far,coverage):
    e,m=case(age=age,far=far,coverage=coverage)
    v=ai.review(e,m,day=DAY)
    assert v['rating']['points'] is v['possibilityDecision']['level'] is None
    assert v['routeDecision']['method'] is None
    assert v['comparison']['selectedPoints'] is None
    assert v['paidCalls']==0


@pytest.mark.parametrize('status',['connection_error','stale','identity_unverified','loading','invalid_source'])
def test_failed_sources_cannot_reuse_old_scores(status):
    e,m=case();m['aiReview']={'rating':{'points':5,'status':'ready'}};m['status']=status
    v=ai.review(e,m,day=DAY)
    assert v['rating']['points'] is None
    assert v['rating']['status']==('pending' if status=='loading' else 'unavailable')


def test_size_and_floors_remain_facts_without_a_cost_or_approval_inference():
    e,m=case(households=3000,buildings=40)
    m['profile'].update(floorScope='all_residential_buildings',floorSourceUrl='https://www.data.go.kr/test',minFloors=10,maxFloors=35)
    v=ai.review(e,m,day=DAY);text=' '.join(row['text'] for row in v['rating']['conclusionReasons'])
    assert '3,000세대' in text and '40개' in text and '35층' in text
    assert v['rating']['points'] is None


def test_same_source_ignores_cached_answers_and_selected_flat_area(monkeypatch):
    e,m=case();before=ai.review(e,m,day=DAY)
    monkeypatch.setattr(ai,'_cached',lambda *a:pytest.fail('Retired inference cache must not be read'))
    for area in ['59','84','59']:assert ai.review({**e,'areaLabel':area},m,day=DAY)==before
    assert ai.evaluate_many([(e,m)],day=DAY)['paidCalls']==0


def test_official_progress_remains_separate(monkeypatch):
    e,m=case();monkeypatch.setattr(ai,'_development',lambda *a:{'status':'confirmed','projects':[{'stageLabel':'조합설립인가'}],'rating':{'projectType':'remodeling'}})
    v=ai.review(e,m,day=DAY)
    assert v['rating']['status']=='official_project' and v['routeDecision']['status']=='confirmed'
    assert v['rating']['points'] is None
