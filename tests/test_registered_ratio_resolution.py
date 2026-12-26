"""Real conflicting source attributes stay distinct from unverified physical areas."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import apartment_reconstruction as r
import building_register_crosscheck as cross
import collect_register_conflict_sources as collector
import collect_reconstruction_planning as parcels
from test_reconstruction_collection import public_html
from test_report_renewal_titles import renewal_run

DAY=dt.date(2026,11,17)
ROOT=Path(__file__).parent/'fixtures'
CASES=json.loads((ROOT/'registered_ratio_crosschecks_20261117.json').read_text())['cases']
BY_ID={c['entity']['apartmentId']:c for c in CASES}
H=json.loads((ROOT/'hansol4_register_20261117.json').read_text())
T=json.loads((ROOT/'hansol4_titles_20261117.json').read_text())


@pytest.mark.parametrize('c',CASES,ids=[c['entity']['apartmentId'] for c in CASES])
def test_all_51_actual_conflicts_have_exact_municipal_registered_attribute_confirmation(c):
    before=copy.deepcopy(c)
    p=cross.apply(c['entity'],c['profile'],c['crosscheck'],day=DAY)
    assert p['floorAreaRatio']>0
    issue=next(x for x in p['fieldIssues'] if x['field']=='floorAreaRatio')
    assert issue['resolvedValue']==issue['reportedValue']
    assert cross.resolved(issue)
    assert p['fieldSources']['floorAreaRatio']['scope']=='whole_registered_site'
    assert c==before # never rewrite a source record to make its arithmetic fit
    if p.get('areaIntegrity',{}).get('status')=='unresolved':
        assert p['landAreaSqm'] is p['floorAreaForRatioSqm'] is None
        assert p['originalLandAreaSqm']>0
        assert 'landAreaSqm' in p['crosscheck']['unresolvedAreaFields']


@pytest.mark.parametrize('change',['id','address','parcel','code','households','type','ratio','source','date','failure','entry_identity'])
def test_municipal_republication_does_not_override_conflicts_when_scope_or_ratio_differs(change):
    c=copy.deepcopy(BY_ID['11170120286127']);e=c['entity'];s=c['crosscheck']['municipalRecap'];row=s['records'][0]
    if change=='id':row['건축물대장일련번호']='other'
    elif change=='address':row['대지위치']='서울특별시 용산구 원효로1가 410'
    elif change=='parcel':row['주지번']='0410'
    elif change=='code':row['법정동코드']='1117011300'
    elif change=='households':row['세대수']='560'
    elif change=='type':row['대장종류코드명']='표제부'
    elif change=='ratio':row['용적률']='800'
    elif change=='source':s['sourceUrl']='https://example.org/copy'
    elif change=='date':s['fetchedAt']='2020-01-01'
    elif change=='failure':s['lastError']={'status':'connection_error'}
    else:c['crosscheck']['identity']['jibun']='410'
    p=cross.apply(e,c['profile'],c['crosscheck'],day=DAY)
    assert p['floorAreaRatio'] is None


def test_blank_legal_dong_code_still_needs_exact_full_address_and_register_id():
    c=BY_ID['11170120286127'];s=c['crosscheck']['municipalRecap'];rows=s['records']
    assert rows[0]['법정동코드']==''
    assert len(collector.select_seoul_rows(rows,c['entity'],c['profile']['registerId']))==1
    assert collector.select_seoul_rows(rows,{**c['entity'],'jibun':'410'},c['profile']['registerId'])==[]


@pytest.mark.parametrize('change',['missing_listing','wrong_pnu','wrong_households','wrong_id'])
def test_gyeonggi_portal_checks_membership_before_accepting_a_register(change):
    c=copy.deepcopy(BY_ID['41135100006261']);s=c['crosscheck']['portalRecap']
    if change=='missing_listing':s['listings']=[]
    elif change=='wrong_pnu':s['pnu']='4113510300101030000'
    elif change=='wrong_households':s['response']['buldInfoVo']['hhldCnt']='1650'
    else:s['response']['buldInfoVo']['mgmBldrgstPk']='other'
    assert cross.apply(c['entity'],c['profile'],c['crosscheck'],day=DAY)['floorAreaRatio'] is None


def test_complete_independent_parcels_recover_land_but_never_guess_a_decimal_place():
    c=BY_ID['41310100008622'];p=cross.apply(c['entity'],c['profile'],c['crosscheck'],day=DAY)
    assert p['originalLandAreaSqm']==7.869 and p['landAreaSqm']==7869
    assert p['areaIntegrity']['parcelCount']==3
    assert p['floorAreaRatio']==354.58
    assert p['fieldSources']['floorAreaRatio']['independentAreaValidation'] is True
    for change in ['incomplete','duplicate','wrong_parent','wrong_area']:
        bad=copy.deepcopy(c);s=bad['crosscheck']['siteParcels']
        if change=='incomplete':s['records'].pop()
        elif change=='duplicate':s['records'][1]=s['records'][0]
        elif change=='wrong_parent':s['parentRegisterId']='other'
        else:s['records'][0]['parcelAreaSqm']=100
        result=cross.apply(bad['entity'],bad['profile'],bad['crosscheck'],day=DAY)
        assert result['landAreaSqm'] is None
        assert result['floorAreaRatio']==354.58 # recorded percentage remains separately attributed


def test_impossible_coverage_is_not_restored_even_if_republished():
    c=BY_ID['41285100007898'];p=cross.apply(c['entity'],c['profile'],c['crosscheck'],day=DAY)
    assert p['floorAreaRatio']==119.94
    assert p['buildingCoverageRatio'] is None
    assert 'buildingCoverageRatio' in p['crosscheck']['unresolvedFields']


def test_hansol_real_sources_feed_one_partial_conclusion_star_and_explanation(monkeypatch):
    c=BY_ID['41135100006261'];entry={**T,**{k:v for k,v in c['crosscheck'].items() if k!='status'}}
    monkeypatch.setattr(cross,'entry_for',lambda e:entry)
    monkeypatch.setattr(r.shared_data,'status',lambda:{'status':'ready'})
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**kw:{'status':'out_of_coverage'})
    m=r.analyze(H['entity'],H['entry'],{},day=DAY);v=m['aiReview'];p=m['profile'];rating=v['rating']
    assert (p['floorAreaRatio'],p['buildingCoverageRatio'])==(148.11,13.15)
    assert p['cadastralLandAreaSqm']==58864.7 and p['landAreaSqm'] is None
    assert p['originalLandAreaSqm']==595923
    assert v['routeDecision']['status']=='deferred' # no verified rebuilding ceiling; no forced relative choice
    assert rating['points'] is v['possibilityDecision']['points'] is None
    assert not rating['partial'] and '재건축에 적용할 용적률은 별도 확인이 필요해요' in rating['headline']
    assert v['paidCalls']==0 and v['method']=='common_rules'
    renewal_run('const item=oldApartment();Object.assign(item,'+json.dumps(H['entity'],ensure_ascii=False)+');item.reconstructionConditions='+json.dumps(m,ensure_ascii=False)+r''';
const html=zippickDevelopmentHtml(item),stars=zippickSectionRatingData(item,'단지 변화',{});
assert.equal(stars?.points ?? null,null);
assert.doesNotMatch(html,/이 별점은 확인된 리모델링 조건만/);
assert.match(html,/사업 확정 용적률<\/th><td><strong>확정 수치 확인 전/);
assert.match(html,/148.11%/);assert.match(html,/13.15%/);
assert.match(html,/기재값/);assert.match(html,/대지·연면적은 계산에서 제외/);
assert.doesNotMatch(html,/595,923㎡|원본 용적률 148.11%가 면적으로/);
assert.doesNotMatch(html,/재건축 건축 여력 별점/);
''',extra=['zippickSectionRatingData'])


@pytest.mark.parametrize('city,district,dong,lot,address',[
    ('성남시','성남분당구','정자동','102','경기도 성남시 분당구 정자동 102'),
    ('고양시','고양일산동구','백석동','1136','경기도 고양시 일산동구 백석동 1136'),
])
def test_official_city_district_spelling_is_resolved_without_relaxing_parcel(city,district,dong,lot,address):
    e={'province':'경기도','city':city,'district':district,'legalDong':dong,'jibun':lot,'cortarNo':'4113510300'}
    assert parcels.parse_public_page(public_html(address),e,day=DAY)['address']==address
    with pytest.raises(parcels.PlanningError):parcels.parse_public_page(public_html(address+'-1'),e,day=DAY)
    with pytest.raises(parcels.PlanningError):parcels.parse_public_page(public_html(address.replace(city,'다른시')),e,day=DAY)


def test_collector_preserves_normal_municipal_record_and_stops_auth_errors(tmp_path,monkeypatch):
    c=copy.deepcopy(BY_ID['11170120286127']);path=tmp_path/'cross.json'
    c['crosscheck']['municipalRecap']['fetchedAt']='2020-01-01'
    path.write_text(json.dumps({'records':{c['entity']['apartmentId']:c['crosscheck']}}))
    monkeypatch.setattr(collector.shared_data,'require_writer',lambda:None)
    monkeypatch.setattr(r,'_conditions',lambda e:{'profile':c['profile']})
    def fail(*args):raise collector.SourceError('access_denied','429')
    result=collector.collect([c['entity'],{**c['entity'],'apartmentId':'other'}],fetcher=fail,output=path)
    assert result['failed']==1 and result['processed']==1 and result['unprocessed']==1
    stored=json.loads(path.read_text())['records'][c['entity']['apartmentId']]['municipalRecap']
    assert stored['records']==c['crosscheck']['municipalRecap']['records']
    assert stored['lastError']['errorCode']=='429'


def test_collector_reuses_recent_matching_source_without_any_provider_call(tmp_path,monkeypatch):
    c=copy.deepcopy(BY_ID['11170120286127']);path=tmp_path/'cross.json'
    c['crosscheck']['municipalRecap']['fetchedAt'] = dt.date.today().isoformat()
    path.write_text(json.dumps({'records':{c['entity']['apartmentId']:c['crosscheck']}}))
    monkeypatch.setattr(collector.shared_data,'require_writer',lambda:None)
    monkeypatch.setattr(r,'_conditions',lambda e:{'profile':c['profile']})
    stats=collector.collect([c['entity']],fetcher=lambda *a:pytest.fail('repeat request'),output=path)
    assert stats['reused']==stats['processed']==1 and stats['requests']==0


def test_invalid_new_archive_never_replaces_last_normal_csv(tmp_path,monkeypatch):
    import os,time
    path=tmp_path/'source_documents/seoul_recap_OA23051.csv';path.parent.mkdir()
    old='건축물대장일련번호,대지위치,용적률,세대수\n1,주소,100,20\n'.encode('cp949')
    path.write_bytes(old);os.utime(path,(time.time()-40*86400,)*2)
    monkeypatch.setattr(collector.shared_data,'cache_path',lambda name:tmp_path/name)
    class Reply:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self,*args):return b'<html>temporarily unavailable</html>'
    monkeypatch.setattr(collector,'urlopen',lambda *a,**kw:Reply())
    with pytest.raises(collector.SourceError):collector.PublicSources().seoul_rows()
    assert path.read_bytes()==old


def test_title_refresh_preserves_independent_municipal_and_parcel_sources(tmp_path,monkeypatch):
    import collect_building_crosschecks as titles
    e=BY_ID['41135100006261']['entity'];entry=copy.deepcopy(T)
    entry.update({k:v for k,v in BY_ID[e['apartmentId']]['crosscheck'].items() if k not in ('status','identity')})
    entry['snapshot']['fetchedAt']='2020-01-01';entry['checkedAt']='2020-01-01'
    path=tmp_path/'cross.json';path.write_text(json.dumps({'records':{e['apartmentId']:entry}}))
    monkeypatch.setattr(titles.shared_data,'require_writer',lambda:None)
    stats=titles.collect([e],fetcher=lambda *a,**kw:T['snapshot'],output=path)
    result=json.loads(path.read_text())['records'][e['apartmentId']]
    assert stats['success']==1
    for key in ('portalRecap','siteParcels'):assert result[key]==entry[key]


def test_recent_titles_do_not_prevent_missing_municipal_source_from_being_requested(tmp_path,monkeypatch):
    import collect_building_crosschecks as titles
    e=H['entity'];t=copy.deepcopy(T);t['checkedAt']=dt.date.today().isoformat()
    (tmp_path/'building_register_records.json').write_text(json.dumps({'records':{r.parcel_key(e):H['entry']}}))
    p=tmp_path/cross.FILE;p.write_text(json.dumps({'records':{e['apartmentId']:t}}))
    monkeypatch.setattr(titles.shared_data,'read_only',lambda:False)
    monkeypatch.setattr(titles.shared_data,'cache_path',lambda name:tmp_path/name)
    monkeypatch.setattr(titles,'_JOBS',{})
    monkeypatch.setattr(titles,'_BLOCKED_UNTIL',0)
    queued=[]
    class Future:
        def done(self):return False
    monkeypatch.setattr(titles._POOL,'submit',lambda fn:(queued.append(fn) or Future()))
    assert titles.request(e) is True and len(queued)==1
    source=copy.deepcopy(BY_ID[e['apartmentId']]['crosscheck']['portalRecap']);source['fetchedAt']=dt.date.today().isoformat()
    t['portalRecap']=source;p.write_text(json.dumps({'records':{e['apartmentId']:t}}))
    titles._JOBS.clear()
    assert titles.request(e) is False and len(queued)==1
