"""Only a complete, matching official second record can supply new facts."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import apartment_reconstruction as r
import building_register_crosscheck as cross
import collect_building_crosschecks as collector
import building_hub

DAY=dt.date(2026,11,17)
ROOT=Path(__file__).parent/'fixtures'
H=json.loads((ROOT/'hansol4_register_20261117.json').read_text())
T=json.loads((ROOT/'hansol4_titles_20261117.json').read_text())


def apply(entry=None,profile=None):
    return cross.apply(H['entity'],profile or r.profile(H['entity'],H['entry']),entry if entry is not None else T,day=DAY)


def test_actual_other_official_record_verifies_floors_without_guessing_conflicting_ratios():
    p=apply()
    assert p['crosscheck']['status']=='verified_partial'
    assert p['crosscheck']['verifiedFields']==['minFloors','maxFloors']
    assert p['crosscheck']['matchedHouseholds']==1651
    assert p['residentialBuildingCount']==17
    assert (p['minFloors'],p['maxFloors'])==(10,25)
    assert p['floorAreaRatio'] is p['buildingCoverageRatio'] is None
    assert p['landAreaSqm']==595923 # raw, never silently change a decimal place
    assert p['floorScope']=='all_residential_buildings'


def test_floor_crosscheck_does_not_claim_a_conflict_for_valid_whole_site_ratios():
    profile=r.profile(H['entity'],H['entry'])
    profile.update(floorAreaRatio=148.11,buildingCoverageRatio=13.15,fieldIssues=[])
    p=apply(profile=profile)
    assert p['crosscheck']['status']=='verified_partial'
    assert p['floorAreaRatio']==148.11 and p['buildingCoverageRatio']==13.15
    assert '충돌' not in p['crosscheck']['reason']
    assert '전체 주거동' in p['crosscheck']['reason']


def test_taejin_recorded_title_ratio_is_visible_but_never_used_as_site_ratio():
    fixture=json.loads((ROOT/'taejin_register_titles_20261118.json').read_text())
    p=cross.apply(fixture['entity'],fixture['profile'],fixture['entry'],day=dt.date(2026,11,18))
    reference=p['floorAreaRatioReference']
    assert reference['value']==271.21
    assert reference['residentialBuildingCount']==5
    assert reference['matchedHouseholds']==356
    assert reference['siteScopeVerified'] is reference['affectsScore'] is False
    assert p['floorAreaRatio'] is None
    assert 'floorAreaRatio' not in p['crosscheck']['verifiedFields']
    for change in ('missing_ratio','different_ratio','wrong_households','wrong_identity','stale','recap_conflict'):
        bad=copy.deepcopy(fixture)
        row=bad['entry']['snapshot']['records'][0]
        if change=='missing_ratio':row['vlRat']=None
        elif change=='different_ratio':row['vlRat']=270
        elif change=='wrong_households':row['hhldCnt']+=1
        elif change=='wrong_identity':bad['entry']['identity']['jibun']='264'
        elif change=='stale':bad['entry']['snapshot']['fetchedAt']='2020-01-01'
        elif change=='recap_conflict':bad['profile']['fieldIssues']=[{'field':'floorAreaRatio','code':'area_ratio_mismatch'}]
        result=cross.apply(bad['entity'],bad['profile'],bad['entry'],day=dt.date(2026,11,18))
        assert 'floorAreaRatioReference' not in result, change
        assert result['floorAreaRatio'] is None


@pytest.mark.parametrize('change',['wrong_identity','wrong_lot','missing_page','duplicate','wrong_scope','phase','stale','source','failed'])
def test_incomplete_or_unmatched_second_source_is_not_verified(change):
    t=copy.deepcopy(T);snapshot=t['snapshot'];rows=snapshot['records']
    if change=='wrong_identity':t['identity']['apartmentId']='other'
    elif change=='wrong_lot':rows[0]['bun']='0103'
    elif change=='missing_page':rows.pop()
    elif change=='duplicate':rows.append(rows[0]);snapshot['totalCount']+=1
    elif change=='wrong_scope':rows[0]['hhldCnt']+=1
    elif change=='phase':rows[0]['bldNm']='한솔마을5단지'
    elif change=='stale':snapshot['fetchedAt']='2020-01-01'
    elif change=='source':snapshot['sourceUrl']='https://unofficial.example.com/'
    elif change=='failed':t['lastError']={'status':'connection_error'}
    p=apply(t)
    assert not p.get('maxFloors')
    assert p['crosscheck']['verifiedFields']==[]
    assert p['floorAreaRatio'] is None


def test_bad_floor_does_not_invent_complete_residential_height():
    t=copy.deepcopy(T);t['snapshot']['records'][0]['grndFlrCnt']=0
    assert apply(t)['crosscheck']['status']=='checked_unresolved'
    assert apply(t).get('maxFloors') is None


def test_single_whole_site_title_can_corroborate_reported_ratios_with_independent_areas():
    t=copy.deepcopy(T);rows=t['snapshot']['records'];row=copy.deepcopy(rows[0])
    row.update(hhldCnt=1651,platArea=60000,archArea=7890,bcRat=13.15,vlRatEstmTotArea=88866,vlRat=148.11,bylotCnt=0,atchBldCnt=0,atchBldArea=0)
    t['snapshot'].update(records=[row],totalCount=1)
    p=apply(t)
    assert p['crosscheck']['status']=='verified'
    assert p['floorAreaRatio']==148.11 and p['buildingCoverageRatio']==13.15
    assert p['landAreaSqm']==60000
    assert p['originalLandAreaSqm']==595923
    assert all(x['resolution']=='verified_title' for x in p['fieldIssues'])
    assert p['fieldSources']['floorAreaRatio']['scope']=='sole_main_building_whole_site'


def test_multiple_buildings_never_turn_per_building_ratios_into_a_site_average():
    t=copy.deepcopy(T)
    for row in t['snapshot']['records']:row.update(platArea=60000,bcRat=13.15,vlRat=148.11)
    p=apply(t)
    assert p['floorAreaRatio'] is p['buildingCoverageRatio'] is None


def test_collector_reuses_identity_and_preserves_success_on_quota_stop(tmp_path):
    p=tmp_path/'titles.json'
    first=copy.deepcopy(T);first['snapshot']['fetchedAt']='2020-01-01';first['checkedAt']='2020-01-01'
    p.write_text(json.dumps({'records':{H['entity']['apartmentId']:first}}))
    calls=[]
    def denied(*a,**kw):calls.append(a);raise building_hub.BuildingHubError('blocked','429')
    stats=collector.collect([H['entity'],{**H['entity'],'apartmentId':'other'}],fetcher=denied,output=p)
    assert stats['failed']==1 and stats['processed']==1 and stats['unprocessed']==1
    assert stats['stoppedCode']=='429' and len(calls)==1
    stored=json.loads(p.read_text())['records'][H['entity']['apartmentId']]
    assert stored['snapshot']==first['snapshot'] and stored['lastError']['errorCode']=='429'


def test_collector_does_not_requery_a_recent_matching_response(tmp_path):
    recent = copy.deepcopy(T)
    recent['snapshot']['fetchedAt'] = dt.date.today().isoformat()
    p=tmp_path/'titles.json';p.write_text(json.dumps({'records':{H['entity']['apartmentId']:recent}}))
    stats=collector.collect([H['entity']],fetcher=lambda *a,**kw:pytest.fail('Should reuse'),output=p)
    assert stats['requests']==0 and stats['reused']==stats['processed']==1


def test_replica_never_starts_provider_collection(monkeypatch):
    monkeypatch.setattr(collector.shared_data,'read_only',lambda:True)
    assert collector.request(H['entity']) is False


def test_a_numbered_residential_building_without_households_prevents_complete_scope():
    t=copy.deepcopy(T);row=copy.deepcopy(t['snapshot']['records'][0])
    row.update(mgmBldrgstPk='extra-unknown',dongNm='418동',hhldCnt=0)
    t['snapshot']['records'].append(row);t['snapshot']['totalCount']+=1
    assert apply(t)['crosscheck']['status']=='identity_unverified'
    assert apply(t).get('maxFloors') is None


def test_positive_annex_footprint_prevents_treating_main_building_ratio_as_whole_site():
    t=copy.deepcopy(T);row=copy.deepcopy(t['snapshot']['records'][0])
    row.update(hhldCnt=1651,platArea=60000,archArea=7890,bcRat=13.15,vlRatEstmTotArea=88866,vlRat=148.11)
    annex={**row,'mgmBldrgstPk':'annex','mainAtchGbCd':'1','hhldCnt':0,'archArea':100}
    t['snapshot'].update(records=[row,annex],totalCount=2)
    p=apply(t)
    assert p['floorAreaRatio'] is p['buildingCoverageRatio'] is None


@pytest.mark.parametrize('field,value',[('bylotCnt',1),('atchBldCnt',1),('atchBldArea',6.6)])
def test_one_title_with_attached_land_or_annex_cannot_supply_the_whole_site_ratio(field,value):
    t=copy.deepcopy(T);row=copy.deepcopy(t['snapshot']['records'][0])
    row.update(hhldCnt=1651,platArea=60000,archArea=7890,bcRat=13.15,vlRatEstmTotArea=88866,
               vlRat=148.11,bylotCnt=0,atchBldCnt=0,atchBldArea=0)
    row[field]=value
    t['snapshot'].update(records=[row],totalCount=1)
    p=apply(t)
    assert p['floorAreaRatio'] is p['buildingCoverageRatio'] is None
    assert p['landAreaSqm']==595923
    assert not any(x.get('scope')=='sole_main_building_whole_site' for x in p.get('fieldSources',{}).values())
