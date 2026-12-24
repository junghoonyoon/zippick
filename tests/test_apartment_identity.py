"""Regressions for parcel collisions across search, transactions, links and Jev."""
import json
import re
import shutil
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
import apartment_identity as identity
import budget_candidates as budget
import molit_transactions as molit
import real_estate_search as search
import naver_complex
import typesafe_jev as jev

PARCELS = ['1', '18-1', '1341', '1-11', '11-1', '111', '산1', '산1-11']
BASE = {'name': '현대', 'province': '서울특별시', 'district': '서초구', 'legalDong': '반포동'}


@pytest.mark.parametrize('parcel', PARCELS)
def test_parcel_identity_is_lossless_through_lookup_and_transactions(parcel):
    entities = [{**BASE, 'jibun': value, 'address': '서울특별시 서초구 반포동 ' + value} for value in PARCELS]
    with mock.patch.object(search, 'APARTMENT_MASTER', entities), mock.patch.object(budget, '_ENTITY_LOOKUP', None):
        matches = budget._find_entities('현대', '서초구', '반포동', parcel)
        assert [e['jibun'] for e in matches] == [parcel]
        assert budget._find_entity('현대', '서초구') is None
        selected = budget._price_lookup_entity({'name': '현대', 'region': '서초구', 'legalDong': '반포동', 'jibun': parcel})
        assert selected['jibun'] == parcel
    rows = [{'대표단지명': '현대', '법정동': '반포동', '지번': value} for value in PARCELS]
    assert [r['지번'] for r in rows if molit._row_matches_entity(r, selected)] == [parcel]
    items = [{'apartment': '현대', 'legalDong': '반포동', 'jibun': value} for value in PARCELS]
    source = next(r for r in rows if r['지번'] == parcel)
    assert [v['jibun'] for v in items if molit._matches_transaction(source, v, '현대')] == [parcel]
    assert len({naver_complex._cache_key('현대', '반포동', p) for p in PARCELS}) == len(PARCELS)


@pytest.mark.parametrize('raw,expected', [('001-011', '1-11'), ('산 01–011', '산1-11'), ('반포동 001-0', '1'), (None, ''), ('지구BL 3-11', '지구bl3-11')])
def test_only_formatting_is_normalized(raw, expected):
    assert identity.parcel_key(raw, '반포동') == expected


def test_address_fallback_requires_a_complete_parcel_and_never_a_road_number():
    assert identity.entity_parcel({**BASE, 'address': '서울특별시 서초구 반포동 18-1'}) == '18-1'
    assert identity.entity_parcel({**BASE, 'address': '서울특별시 서초구 반포대로 18-1'}) == ''
    assert identity.entity_parcel({**BASE, 'address': '서울특별시 서초구 반포동 18-1 101동'}) == ''
    assert not molit._row_matches_entity({'법정동': '반포동', '지번': '1'}, {**BASE, 'address': '서울특별시 서초구 반포동 18-1'})


def test_same_name_and_legacy_dedupe_key_never_merge_different_parcels():
    entities = [{**BASE, 'jibun': p, 'dedupeKey': 'legacy-same', 'households': 100} for p in ['1-11', '11-1']]
    assert len(search._merge_entities(entities)) == 2
    assert not budget._same_apartment_entity(*entities)
    with mock.patch.object(search, 'APARTMENT_MASTER', entities):
        suggestions = search.suggest_apartments('현대')
    assert {s['jibun'] for s in suggestions} == {'1-11', '11-1'}


def test_ids_survive_master_and_suggestions_and_prevent_merging():
    entities = [{**BASE, 'jibun': '1', 'apartmentId': value, 'households': 100} for value in ['A', 'B']]
    merged = search._merge_entities(entities)
    assert {e['apartmentId'] for e in merged} == {'A', 'B'}
    with mock.patch.object(search, 'APARTMENT_MASTER', merged), mock.patch.object(budget, '_ENTITY_LOOKUP', None):
        assert budget._find_entity('현대', '서초구', '반포동', '1') is None
        assert {s['apartmentId'] for s in search.suggest_apartments('현대')} == {'A', 'B'}


def test_numbered_name_does_not_override_parcel_or_dong():
    row = {'대표단지명': '현대1단지', '법정동': '중동', '지번': '1-11'}
    for dong, parcel in [('상중동', '1-11'), ('중동', '11-1')]:
        assert not molit._matches_transaction(row, {'apartment': '현대1단지', 'legalDong': dong, 'jibun': parcel}, '현대1단지')


def test_jev_is_never_called_when_supplied_parcel_or_id_conflicts():
    candidates = [{**BASE, 'jibun': '11-1', 'apartmentId': 'B'}]
    with mock.patch.object(jev, 'configured', return_value=True), mock.patch.object(jev.requests, 'post') as post:
        for query in [{**BASE, 'jibun': '1-11'}, {**BASE, 'apartmentId': 'A'}]:
            assert jev.choose_apartment_identity(query, candidates)['selectedIndex'] is None
        post.assert_not_called()
    with mock.patch.object(search, 'APARTMENT_MASTER', candidates), mock.patch.object(budget, '_ENTITY_LOOKUP', None), mock.patch.object(jev, 'choose_apartment_identity') as choose:
        result = budget.resolve_apartment_identity('현대', '서초구', '반포동', '1-11')
        assert result['entity'] is None
        choose.assert_not_called()
        assert budget._price_lookup_entity({'name': '현대', 'region': '서초구', 'legalDong': '반포동', 'jibun': '1-11'}) is None


def test_jev_filtered_indices_and_cache_keep_original_candidate_order():
    candidates = [{**BASE, 'jibun': p} for p in ['11-1', '1-11']]
    response = mock.Mock()
    response.json.return_value = {'answers': {'apartment_identity': {'choice': 'candidate_0', 'probabilities': {'candidate_0': .99, 'no_match': .01}, 'confidence': .99}}}
    jev._CACHE.clear()
    with mock.patch.object(jev, 'configured', return_value=True), mock.patch.object(jev.requests, 'post', return_value=response):
        result = jev.choose_apartment_identity({**BASE, 'jibun': '1-11'}, candidates)
        assert result['selectedIndex'] == 1
        result = jev.choose_apartment_identity({**BASE, 'jibun': '1-11'}, list(reversed(candidates)))
        assert result['selectedIndex'] == 0


@pytest.mark.skipif(not shutil.which('node'), reason='node required')
def test_frontend_identity_matches_server_parcels_and_rejects_id_conflicts():
    html = (ROOT / '앱화면/real-estate-search.html').read_text()
    funcs = '\n'.join(re.search(r'    function ' + name + r'\(.*?\n    \}', html, re.S).group() for name in ['parcelIdentityKey', 'candidateIdentityKey', 'sameCandidateIdentity', 'candidateMapEntryForApartment', 'aptSearchMapSelectionKey'])
    script = funcs + '''
const assert = require('node:assert/strict');
const compactText = v => String(v || '').replace(/[^0-9A-Za-z가-힣]/g, '').toLowerCase();
const candidateDisplayName = v => v.name;
const base = {name:'현대',region:'서초구',legalDong:'반포동'};
const a = {...base,jibun:'1-11'}, b = {...base,jibun:'11-1'};
assert.equal(sameCandidateIdentity(a,b),false);
assert.equal(sameCandidateIdentity(a,{...a,jibun:'001-011'}),true);
assert.equal(sameCandidateIdentity({...a,apartmentId:'A'},{...a,apartmentId:'B'}),false);
assert.equal(sameCandidateIdentity({...a,region:'서울 서초구'},{...a,region:'서울특별시 서초구'}),true);
assert.notEqual(candidateIdentityKey({...a,apartmentId:'A',complexNo:'1'}),candidateIdentityKey({...a,apartmentId:'A',complexNo:'2'}));
let candidateMapEntries = [{item:a},{item:b}];
assert.equal(candidateMapEntryForApartment(base),null);
assert.equal(candidateMapEntryForApartment({...base,jibun:'001-011'}).item,a);
candidateMapEntries = [{item:a}];
assert.equal(candidateMapEntryForApartment({...base,apartmentId:'other-identified-site'}),null);
assert.equal(candidateMapEntryForApartment(base),null);
candidateMapEntries = [{item:a},{item:{...a}}];
assert.equal(candidateMapEntryForApartment(a),null);
const district = {name:'현대',region:'중구',legalDong:'중앙동',jibun:'1'};
const seoul = {...district,province:'서울특별시'}, busan = {...district,province:'부산광역시'};
candidateMapEntries = [{item:busan}];
assert.equal(sameCandidateIdentity(seoul,busan),false);
assert.equal(candidateMapEntryForApartment(seoul),null);
const currentAptSearchItems = [{...a,areaLabel:'전용 59㎡'}];
const button = {dataset:{candidateMapKey:'stale-before-area-selection'},closest:() => ({dataset:{aptCardIndex:'0'}})};
assert.equal(aptSearchMapSelectionKey(button),candidateIdentityKey(currentAptSearchItems[0]));
currentAptSearchItems[0] = {...a,areaLabel:'전용 84㎡'};
assert.equal(aptSearchMapSelectionKey(button),candidateIdentityKey(currentAptSearchItems[0]));
'''
    script += 'console.log(JSON.stringify(' + json.dumps(PARCELS) + '.map(parcelIdentityKey)));'
    # map passes index as second argument; explicitly use the single-value wrapper.
    script = script.replace('.map(parcelIdentityKey)', '.map(value => parcelIdentityKey(value))')
    result = subprocess.run(['node'], input=script, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [identity.parcel_key(p) for p in PARCELS]


def test_region_province_is_not_discarded_when_district_names_repeat():
    entities = [
        {'name': '현대', 'province': province, 'district': '중구', 'legalDong': '중앙동', 'jibun': '1'}
        for province in ['서울특별시', '부산광역시']
    ]
    with mock.patch.object(search, 'APARTMENT_MASTER', entities), mock.patch.object(budget, '_ENTITY_LOOKUP', None):
        assert budget._find_entities('현대', '서울 중구', '중앙동', '1') == [entities[0]]
        assert not identity.satisfies({'region': '서울 중구'}, entities[1])


def test_alias_family_cannot_choose_a_child_by_alias_order():
    manual = {'name': '햇살마을', 'aliases': ['햇살마을1단지', '햇살마을2단지']}
    sources = [{**BASE, 'name': '햇살마을' + str(n) + '단지', 'jibun': str(n), 'dedupeKey': str(n)} for n in (1, 2)]
    for ordered in [sources, list(reversed(sources))]:
        linked = search._link_manual_apartments_to_source([manual], ordered)[0]
        assert not linked.get('jibun')
        assert not linked.get('dedupeKey')


def test_candidate_deduplication_keeps_different_parcels_with_same_legacy_key():
    entities = [{**BASE, 'jibun': p, 'dedupeKey': 'legacy-same'} for p in ['1-11', '11-1']]
    with mock.patch.object(search, 'APARTMENT_MASTER', entities), mock.patch.object(budget, '_ENTITY_LOOKUP', None):
        rows = [{**e, 'region': '서초구'} for e in entities]
        assert len(budget._dedupe_candidate_rows(rows)) == 2


def test_price_api_does_not_fallback_to_generic_estimate_for_ambiguous_or_wrong_id():
    import search_server
    entities = [{**BASE, 'jibun': p, 'apartmentId': str(n)} for n, p in enumerate(['1-11', '11-1'])]
    with mock.patch.object(search, 'APARTMENT_MASTER', entities), mock.patch.object(budget, '_ENTITY_LOOKUP', None), mock.patch.object(budget, 'apartment_candidate_result', return_value=None), mock.patch.object(search_server.rone_estimates, 'estimate') as estimate:
        for extra in [{}, {'legal_dong': '반포동', 'jibun': '1-11', 'apartment_id': 'wrong-id'}]:
            result, status = search_server._apartment_affordability({'name': '현대', 'region': '서초구', **extra})
            assert status == 200
            assert result['state'] == 'unavailable'
        estimate.assert_not_called()


def test_known_name_cannot_switch_to_another_known_complex_at_supplied_address():
    entities = [{**BASE, 'name': '원베일리', 'jibun': '1'},
                {**BASE, 'name': '퍼스티지', 'jibun': '18-1'}]
    with mock.patch.object(search, 'APARTMENT_MASTER', entities), mock.patch.object(budget, '_ENTITY_LOOKUP', None):
        assert budget._price_lookup_entity({'name': '원베일리', 'region': '서초구', 'legalDong': '반포동', 'jibun': '18-1'}) is None
        assert budget._price_lookup_entity({'name': '퍼스티지', 'region': '서초구', 'legalDong': '반포동', 'jibun': '18-1'}) == entities[1]
        with mock.patch.object(jev, 'choose_apartment_identity') as choose:
            assert budget.resolve_apartment_identity('원베일리', '서초구', '반포동', '18-1')['entity'] is None
            choose.assert_not_called()


def test_leader_context_cache_and_signals_keep_same_named_complexes_separate(monkeypatch):
    import search_server
    import momentum_signals

    first = {**BASE, "name": "현대", "jibun": "1-11", "apartmentId": "11110100000001"}
    second = {**first, "jibun": "11-1", "apartmentId": "11110100000002"}
    monkeypatch.setattr(search, "APARTMENT_MASTER", [first, second])
    monkeypatch.setattr(budget, "_ENTITY_LOOKUP", None)
    monkeypatch.setattr(search_server, "APARTMENT_LEADER_CONTEXT_CACHE", OrderedDict())
    seen = []

    def attach(rows, **kwargs):
        seen.append(rows[0]["apartmentId"])
        rows[0]["signals"] = {"leaderName": "현대", "leaderApartmentId": second["apartmentId"]}

    monkeypatch.setattr(momentum_signals, "attach_signals", attach)
    for entity in (first, second):
        payload, status = search_server._apartment_leader_context(
            entity["name"], entity["district"], legal_dong=entity["legalDong"],
            identities={"apartmentId": entity["apartmentId"]},
        )
        assert status == 200
        assert (payload["apartmentId"], payload["jibun"]) == (entity["apartmentId"], entity["jibun"])
    for dong, parcel in ((first["legalDong"], second["jibun"]), ("다른동", first["jibun"])):
        payload, status = search_server._apartment_leader_context(
            first["name"], first["district"], legal_dong=dong, jibun=parcel,
            identities={"apartmentId": first["apartmentId"]},
        )
        assert status == 404 and "signals" not in payload
    assert seen == [first["apartmentId"], second["apartmentId"]]
    assert not momentum_signals._same_leader_apartment(first, second)
    assert momentum_signals._same_leader_apartment({**first, "name": "공식 명칭"}, first)

    from threading import Thread
    from urllib.error import HTTPError
    from urllib.parse import urlencode
    from urllib.request import urlopen

    server = search_server.SearchServer(("127.0.0.1", 0), search_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/apartment-leader-context?"
        query = {"name": first["name"], "region": first["district"], "legal_dong": first["legalDong"],
                 "jibun": first["jibun"], "apartment_id": first["apartmentId"]}
        with urlopen(url + urlencode(query), timeout=5) as response:
            assert response.status == 200
            assert json.load(response)["apartmentId"] == first["apartmentId"]
        with pytest.raises(HTTPError) as error:
            urlopen(url + urlencode({**query, "jibun": second["jibun"]}), timeout=5)
        assert error.value.code == 404
        assert "signals" not in json.load(error.value)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not shutil.which("node"), reason="node required")
def test_chart_retry_and_navigation_preserve_the_other_same_named_complex():
    html = (ROOT / "앱화면/real-estate-search.html").read_text()
    names = [
        "parcelIdentityKey", "sameCandidateIdentity", "candidateIdentityKey", "leaderContextKey",
        "roneEstimateKey", "candidateLeaderEstimateItem", "candidateDistrictLeaderEstimateItem",
        "usableComparableEstimate", "requestComparableEstimate", "refreshRoneEstimatePanel",
        "aptPeerSelectedItem",
    ]
    functions = "\n".join(re.search(r"    (?:async )?function " + name + r"\(.*?\n    \}", html, re.S).group()
                          for name in names)
    script = r'''
const assert = require("node:assert/strict");
const compactText = v => String(v || "").replace(/[^0-9A-Za-z가-힣]/g, "").toLowerCase();
const candidateDisplayName = item => item.name;
const common = {name:"현대", region:"서울 노원구", legalDong:"하계동"};
const item = {...common,apartmentId:"A",jibun:"1-11",areaLabel:"59.4㎡",signals:{
  leaderName:"현대",leaderLegalDong:"하계동",leaderJibun:"11-1",leaderApartmentId:"B",
  districtLeaderName:"현대",districtLeaderLegalDong:"하계동",districtLeaderJibun:"11-2",districtLeaderApartmentId:"C",
}};
const donor = {...common,apartmentId:"B",jibun:"11-1",areaLabel:"84.22㎡"};
const currentAptSearchRivalItems = [item,donor];
const legacyPeer = {dataset:{aptPeerName:"현대",aptPeerRegion:common.region}};
assert.equal(aptPeerSelectedItem(legacyPeer).apartmentId,"");
const selectedPeer = {dataset:{...legacyPeer.dataset,aptPeerApartmentId:"B",
  aptPeerLegalDong:common.legalDong,aptPeerJibun:donor.jibun,aptPeerPreferredArea:"84.22"}};
assert.equal(aptPeerSelectedItem(selectedPeer).apartmentId,"B");
assert.equal(aptPeerSelectedItem(selectedPeer).jibun,"11-1");
assert.equal(aptPeerSelectedItem(selectedPeer).preferredArea,"84.22");
const roneEstimateCache = new Map();
const attempts = [];
let ambiguous = false;
const requestRoneEstimate = async target => {
  attempts.push({...target});
  if (ambiguous) throw Object.assign(new Error("단지 식별 실패"), {httpStatus:409});
  if (attempts.length === 1) return {payload:{adjustedTransactions:[]}};
  return {payload:{adjustedTransactions:[{price:10000}]}};
};
const roneEstimatePanelHtml = selected => selected.apartmentId;
const slots = [{innerHTML:""}, {innerHTML:""}];
const budgetResultEl = {querySelectorAll: () => [item,donor].map((row,index) => ({
  dataset:{candidateName:row.name,candidateKey:candidateIdentityKey(row)},querySelector:() => slots[index],
}))};
(async () => {
  const leader = candidateLeaderEstimateItem(item);
  const district = candidateDistrictLeaderEstimateItem(item);
  assert.deepEqual([leader.apartmentId,district.apartmentId], ["B","C"]);
  assert.notEqual(leaderContextKey(item), leaderContextKey({...item,apartmentId:"different"}));
  assert.notEqual(roneEstimateKey(item), roneEstimateKey({...item,apartmentId:"different"}));
  await requestComparableEstimate(leader);
  assert.deepEqual(attempts, [leader, leader]);
  ambiguous = true;
  await assert.rejects(() => requestComparableEstimate(district), error => error.httpStatus === 409);
  assert.deepEqual(attempts, [leader, leader, district]);
  refreshRoneEstimatePanel(donor, 24);
  assert.deepEqual(slots.map(slot => slot.innerHTML), ["","B"]);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run(["node"], input=functions + "\n" + script, text=True, check=True)


def test_chart_leaders_and_rival_candidates_never_cross_same_named_districts(monkeypatch):
    import momentum_signals as signals

    seoul = {**BASE, "region": "중구", "district": "중구", "legalDong": "신당동",
             "jibun": "22", "households": 500, "apartmentId": "11140100000001"}
    incheon = {**seoul, "province": "인천광역시", "legalDong": "신흥동", "jibun": "55",
               "households": 800, "apartmentId": "28110100000001"}
    monkeypatch.setattr(search, "APARTMENT_MASTER", [incheon, seoul])
    monkeypatch.setattr(signals, "_DISTRICT_LEADER_INDEX", None)
    monkeypatch.setattr(signals, "_DISTRICT_PEER_ENTITY_SIGNALS_CACHE", {})
    monkeypatch.setattr(signals, "_DISTRICT_ENTITY_SIGNALS_CACHE", {})
    monkeypatch.setattr(signals, "_ABSOLUTE_LEADER_CACHE", {})
    monkeypatch.setattr(signals.molit_transactions, "transactions_for_apartment", lambda *args, **kwargs: [])
    monkeypatch.setattr(signals.kakao_station_distances, "cached_station_lookup", lambda: {})
    monkeypatch.setattr(signals, "raw_signals", lambda *args, **kwargs: {"status": "ok", "momentumPct": 2})

    visited = []

    def rank(province, district, pairs, **kwargs):
        assert district == "중구"
        assert len(pairs) == 1 and pairs[0][0]["province"] == province
        visited.append(province)
        return {"rankings": {signals.apartment_leaders.DEFAULT_CATEGORY: [
            {"leaderId": signals.apartment_leaders._entity_id(pairs[0][0])}
        ]}}

    monkeypatch.setattr(signals.apartment_leaders, "calculate_rankings_from_pairs", rank)
    for target in (seoul, incheon, seoul):
        assert signals._absolute_leader("중구", [], province=target["province"])[0] == target
        assert [r for r, _ in signals._district_peer_entity_signals("중구", 550, province=target["province"])] == [target]
        assert [r for r, _ in signals._district_entity_signals(f'{target["province"]} 중구')] == [target]
        assert [r["region"] for r in signals.district_index_source_candidates(f'{target["province"]} 중구')] == [
            f'{target["province"]} 중구'
        ]
    assert visited == ["서울특별시", "인천광역시"]
    assert signals._absolute_leader("중구", []) == (None, None, None)
    assert signals._district_peer_entity_signals("중구", 550) == []
