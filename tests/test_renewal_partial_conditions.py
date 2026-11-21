"""Partial stars describe exactly the observed conditions, never missing facts."""
import copy
import json
from pathlib import Path

import pytest
import reconstruction_ai as ai
import apartment_reconstruction as r
import building_register_crosscheck as cross
from test_renewal_common_rules import case,DAY
from test_report_renewal_titles import renewal_run

ROOT=Path(__file__).parent/'fixtures'
H=json.loads((ROOT/'hansol4_register_20261117.json').read_text())
T=json.loads((ROOT/'hansol4_titles_20261117.json').read_text())


@pytest.fixture(autouse=True)
def safe(monkeypatch):
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a,**kw:pytest.fail('Inference forbidden'))
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**kw:{'status':'out_of_coverage'})



def test_verified_height_is_preserved_without_grading_missing_ratios(monkeypatch):
    monkeypatch.setattr(cross,'entry_for',lambda e:T)
    m=r.analyze(H['entity'],H['entry'],{},day=DAY);v=m['aiReview']
    assert v['routeDecision']['status']=='deferred'
    assert v['rating']['points'] is v['possibilityDecision']['points'] is None
    o=v['remodelingConditions']['observed']
    assert o['maxFloors']==25 and o['floorAreaRatio'] is o['buildingCoverageRatio'] is None
    text=' '.join(row['text'] for row in v['rating']['conclusionReasons'])
    assert '25층' in text and '148.11%' in text and '14.89%' in text


@pytest.mark.parametrize('field',['floorAreaRatio','buildingCoverageRatio','landAreaSqm','households'])
def test_one_missing_field_preserves_the_other_source_facts(field):
    e,m=case();m['profile'][field]=None;v=ai.review(e,m,day=DAY)
    assert v['remodelingConditions']['observed'][field] is None
    assert v['rating']['points'] is None and v['routeDecision']['method'] is None


def test_height_and_scale_only_cannot_establish_remodeling_feasibility():
    e,m=case();m['profile'].update(floorAreaRatio=None,buildingCoverageRatio=None,floorScope='all_residential_buildings',floorSourceUrl='https://www.data.go.kr/test',minFloors=10,maxFloors=50)
    v=ai.review(e,m,day=DAY)
    assert v['rating']['points'] is None
    assert '50층' in str(v['rating']['conclusionReasons'])
