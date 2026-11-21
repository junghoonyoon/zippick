"""A province selection includes every district and keeps ranking scope visible."""
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlencode

import pytest
import apartment_leaders as leaders
import search_server

ROOT = Path(__file__).resolve().parents[1]


def entity(name, sido, district):
    return dict(name=name, province=sido, district=district, legalDong='가동',
                dedupeKey=name, apartmentId=name, households=700, approvedAt='2020-01-01')


def trades(price):
    return [dict(dealDate=f'2026-{month:02d}-15', dealAmountManwon=price,
                 exclusiveArea=area) for month in (5, 6) for area in (59.8, 84.8)]


def invoke(params):
    response = []
    handler = object.__new__(search_server.Handler)
    handler.path = '/api/apartment-leaders?' + urlencode(params)
    handler._apply_rate_limit = lambda parsed: True
    handler._json = lambda payload, status=200: response.append((status, payload))
    handler.do_GET()
    assert len(response) == 1
    return response[0]


@pytest.mark.parametrize('sido,districts', [
    ('서울특별시', ['강남구', '성동구']),
    ('경기도', ['성남분당구', '수원영통구']),
])
@pytest.mark.parametrize('area', ['70-89', '50-69'])
def test_province_api_ranks_all_districts_and_keeps_identity(monkeypatch, tmp_path, sido, districts, area):
    rows = [entity('첫단지', sido, districts[0]), entity('둘단지', sido, districts[1]),
            entity('다른시도', '부산광역시', '해운대구')]
    monkeypatch.setattr(search_server, '_observe_source_revision', lambda: None)
    monkeypatch.setattr(leaders.real_estate_search, 'APARTMENT_MASTER', rows)
    monkeypatch.setattr(leaders, 'CACHE_DIR', tmp_path)
    monkeypatch.setattr(leaders.kakao_station_distances, 'cached_station', lambda row: {})
    monkeypatch.setattr(leaders, '_load_transactions', lambda entities, *_: [
        (row, trades(100000 if row['name'] == '첫단지' else 200000)) for row in entities])
    params = dict(sido=sido, areaBucket=area, referenceMonth='2026-06', category='price')
    status, full = invoke(params)
    assert status == 200
    assert full['region'] == dict(sido=sido, sigungu='')
    assert [row['apartmentName'] for row in full['items']] == ['둘단지', '첫단지']
    assert {row['sigungu'] for row in full['items']} == set(districts)
    assert full['items'][0]['apartmentId'] == '둘단지'
    assert all(sido + ' 전체 상위' in row['reasons'][0] for row in full['items'])
    assert invoke({**params, 'sigungu': ''})[1]['items'] == full['items']
    status, district = invoke({**params, 'sigungu': districts[0]})
    assert status == 200
    assert [row['apartmentName'] for row in district['items']] == ['첫단지']
    assert districts[0] + ' 상위' in district['items'][0]['reasons'][0]
    assert len(list(tmp_path.glob('*.json'))) == 2
    for category in ('residence', 'new_build', 'value', 'leadership'):
        status, result = invoke({**params, 'category': category})
        assert status == 200
        assert result['region'] == full['region']


def test_api_still_requires_province(monkeypatch):
    monkeypatch.setattr(search_server, '_observe_source_revision', lambda: None)
    status, payload = invoke(dict(sigungu='강남구'))
    assert status == 400
    assert payload['error'] == '시·도를 선택해 주세요.'


def test_frontend_province_selection_restore_request_and_rank_labels():
    html = (ROOT / '앱화면/real-estate-search.html').read_text()
    names = ['gyeonggiRegionParts', 'syncLeaderSubdistricts', 'syncLeaderDistricts',
             'leaderSelectedRegionText', 'fetchLeaderRanking', 'leaderRankPresentation']
    # Extract complete top-level functions; execute the actual UI logic in Node.
    functions = []
    for name in names:
        match = re.search(r'^    (?:async )?function ' + name + r'\(', html, re.M)
        assert match, name
        end = html.index('\n    }', match.start()) + 6
        functions.append(html[match.start():end])
    script = r'''
const assert = require('node:assert/strict');
function select() { return { value:'', disabled:false, required:false, innerHTML:'', setAttribute(){} }; }
const leaderSido=select(), leaderCity=select(), leaderSigungu=select();
const leaderCityField={hidden:true}, leaderForm={dataset:{}}, leaderSigunguLabel={};
const leaderRegions=[{sido:'서울특별시',sigungu:['강남구','성동구']},
 {sido:'경기도',sigungu:['가평군','성남분당구','수원영통구']}];
const GYEONGGI_DISTRICT_CITY_PREFIXES=['고양','부천','성남','수원','안산','안양','용인'];
const esc=String;
const leaderAreaProfiles={}, activeLeaderAreaBucket='70-89';
const leaderAreaText=String, leaderScoreText=String, leaderPriceText=String, leaderGrowthText=String;
const leaderMetaHtml=()=>'';
let requested;
const fetch=async url=>{requested=new URL(url,'http://localhost');return {ok:true,json:async()=>({items:[]})};};
''' + '\n'.join(functions) + r'''
(async()=>{
 leaderSido.value='서울특별시'; syncLeaderDistricts();
 assert.equal(leaderSigungu.value,''); assert.match(leaderSigungu.innerHTML,/>서울특별시 전체</);
 assert.equal(leaderSelectedRegionText(),'서울특별시 전체');
 await fetchLeaderRanking('price',10); assert.equal(requested.searchParams.get('sigungu'),'');
 syncLeaderDistricts('성동구'); assert.equal(leaderSigungu.value,'성동구');
 assert.equal(leaderSelectedRegionText(),'서울특별시 성동구');
 leaderSido.value='경기도'; syncLeaderDistricts();
 assert.equal(leaderCity.value,''); assert.equal(leaderCity.required,false);
 assert.equal(leaderSigungu.value,''); assert.equal(leaderSigungu.disabled,true);
 assert.equal(leaderSelectedRegionText(),'경기도 전체');
 await fetchLeaderRanking('price',10); assert.equal(requested.searchParams.get('sido'),'경기도');
 assert.equal(requested.searchParams.get('sigungu'),'');
 syncLeaderDistricts('성남분당구'); assert.equal(leaderCity.value,'성남시');
 assert.match(leaderSigungu.innerHTML,/>분당구</);
 leaderCity.value=''; syncLeaderSubdistricts(); assert.equal(leaderSigungu.value,'');
 leaderSido.value='서울특별시'; syncLeaderDistricts('');
 assert.equal(leaderSigungu.value,''); assert.equal(leaderSigungu.disabled,false);
 const card=CARD_HELPER({rank:1,sigungu:'강남구',apartmentName:'예시'},
   {category:'price',region:{sido:'서울특별시',sigungu:''},areaTarget:84});
 assert.equal(card.rankLabel,'서울특별시 전체 대장아파트');
 console.log('province selection, restoration, API scope and rank labels passed');
})().catch(error=>{console.error(error);process.exit(1)});
'''.replace('CARD_HELPER', 'leaderRankPresentation')
    result = subprocess.run(['node', '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
