"""Inconsistent source values must not be described as uncollected facts."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import apartment_reconstruction as r
import reconstruction_ai as ai
from test_report_renewal_titles import renewal_run

FIXTURE=json.loads((Path(__file__).parent/'fixtures/hansol4_register_20261117.json').read_text())
DAY=dt.date(2026,11,17)


@pytest.fixture(autouse=True)
def no_external_inference(monkeypatch):
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a,**kw:pytest.fail('Inference forbidden'))
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**kw:{'status':'out_of_coverage'})


def model(entry=None):
    return r.analyze(FIXTURE['entity'],entry or FIXTURE['entry'],{'identity':{}},day=DAY)


def test_reported_hansol4_conflict_keeps_original_values_and_no_score():
    m=model();p=m['profile'];v=m['aiReview'];rating=v['rating']
    assert p['registerId']=='10891118009'
    assert p['floorAreaRatio'] is p['buildingCoverageRatio'] is None
    assert p['landAreaSqm']==595923 and p['floorAreaForRatioSqm']==88752.3
    issues={i['field']:i for i in p['fieldIssues']}
    assert issues['floorAreaRatio']['reportedValue']==148.11
    assert issues['floorAreaRatio']['calculatedValue']==14.89
    assert issues['buildingCoverageRatio']['reportedValue']==13.15
    assert issues['buildingCoverageRatio']['calculatedValue']==1.32
    assert v['routeDecision']['status']=='deferred'
    assert rating['points'] is v['possibilityDecision']['points'] is None
    text=' '.join(rating['missingReasons'])
    assert '148.11%' in text and '14.89%' in text
    assert '13.15%' in text and '1.32%' in text and '사용하지 않았어요' in text
    assert '현재 용적률이 없어요' not in text
    renewal_run('const item=oldApartment();Object.assign(item,'+json.dumps(FIXTURE['entity'],ensure_ascii=False)+');item.reconstructionConditions='+json.dumps(m,ensure_ascii=False)+r''';
const html=zippickReconstructionHtml(item);
assert.match(html,/대장에 적힌 용적률.*평가에서 제외했어요/s);
assert.doesNotMatch(html,/595,923㎡|재건축 건축 여력 별점/);
assert.match(html,/148\.11%.*14\.89%/s);
assert.match(html,/13\.15%.*1\.32%/s);
assert.doesNotMatch(html,/현재 용적률이 없어요|0\.0\/5/);
assert.ok(zippickSectionRatingData(item,'단지 변화',{})?.points==null);
''',extra=['zippickSectionRatingData'])


def test_missing_source_fields_are_distinct_from_conflicting_source_values():
    entry=copy.deepcopy(FIXTURE['entry'])
    entry['snapshot']['records'][0].update(vlRat=0,bcRat=0)
    m=model(entry)
    assert m['profile']['fieldIssues']==[]
    assert '현재 용적률을 확인하지 못했어요.' in m['aiReview']['rating']['missingReasons']
    assert m['aiReview']['rating']['points'] is None


def test_only_mismatched_field_is_excluded_and_explanations_change_fingerprint():
    entry=copy.deepcopy(FIXTURE['entry'])
    row=entry['snapshot']['records'][0]
    row['vlRat']=14.89
    m=model(entry)
    assert m['profile']['floorAreaRatio']==14.89
    assert m['profile']['buildingCoverageRatio'] is None
    assert [x['field'] for x in m['profile']['fieldIssues']]==['buildingCoverageRatio']
    first=model()['aiReview']
    row['vlRat']=149.11
    second=model(entry)['aiReview']
    assert first['rating']['points'] is second['rating']['points'] is None
    assert first['fingerprint']!=second['fingerprint']
