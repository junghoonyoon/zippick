import datetime as dt

import living_area_context as context
import living_area_metro as metro
import pytest


@pytest.mark.parametrize(('address', 'lot'), [
    ('서울특별시 동대문구 전농2동 6번지', '6'), ('6번지', '6'), ('6-1번지', '6-1'),
    ('산6번지', '산6'), ('서울특별시 중구 전농동 6번지', None),
    ('전농동 6번지 외 2필지', None), ('전농동 6번지 2동', None),
    ('답십리동 6번지', None), ('전농로 6', None)])
def test_complete_official_parcel(address, lot):
    assert context._official_lot({'emd_addr':'전농동','sgg_addr':'동대문구','daddr':address}) == lot


def test_old_catalogue_id_needs_same_full_parcel_and_own_name(monkeypatch):
    import kakao_station_distances as stations
    import shared_data
    identity = {'name':'전농 우성','province':'서울특별시','district':'동대문구','legalDong':'전농동',
                'apartmentId':'11230100000159','jibun':'6','dedupeKey':'전농우성|서울특별시|동대문구|전농동'}
    old_id = stations._legacy_entity_id(identity)
    def audited(bound, day):
        return {'latitude':37.577,'longitude':127.064} if bound['apartmentId']==old_id and bound['jibun']=='6' else None
    monkeypatch.setattr(metro, 'audited_center', audited)
    monkeypatch.setattr(metro, 'shared_station_center', lambda *_: None)
    monkeypatch.setattr(shared_data, 'read_only', lambda: True)
    day = dt.date(2026,12,12)
    assert metro.center_for(identity,day)
    for conflict in [{'name':'다른 단지'}, {'jibun':'6-1'}, {'dedupeKey':'다른단지'}]:
        assert metro.center_for({**identity, **conflict},day) is None

def test_known_alias_does_not_move_a_point_across_parcels(monkeypatch):
    import kakao_station_distances as stations
    import shared_data
    identity = {'name':'새이름', 'dedupeKey':'새이름|서울특별시|중랑구|중화동',
                'apartmentId':'new', 'province':'서울특별시','district':'중랑구',
                'legalDong':'중화동','jibun':'462','aliases':['옛 이름']}
    alias_id = stations._legacy_entity_id({'dedupeKey':'옛이름|서울특별시|중랑구|중화동'})
    point = {'latitude':37.5,'longitude':127.0}
    monkeypatch.setattr(metro,'audited_center',lambda bound,day: point if bound['apartmentId']==alias_id and bound['jibun']=='462' else None)
    monkeypatch.setattr(metro,'shared_station_center',lambda *_: None)
    monkeypatch.setattr(shared_data,'read_only',lambda:True)
    assert metro.center_for(identity, dt.date.today()) == point
    assert metro.center_for({**identity,'jibun':'461'}, dt.date.today()) is None

def test_readonly_snapshot_cache_keeps_computed_living_area(tmp_path, monkeypatch):
    import future_transformation as future
    path = tmp_path/'readonly.sqlite'
    future._connection(path).close()
    connect = future._connection
    def readonly(*args):
        db = connect(*args)
        db.execute('PRAGMA query_only=ON')
        return db
    monkeypatch.setattr(future, '_connection', readonly)
    monkeypatch.setattr(future.living_area, 'analyze', lambda *a,**kw: {'planRating':{'status':'ready','score':3.2}})
    entity = {'apartmentId':'verified-test'}
    result = future.public_facts(future.analyze(entity, entity, path=path))
    assert result['planRating']['score'] == 3.2
