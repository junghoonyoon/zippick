import copy
import datetime as dt

import kakao_station_distances as stations
import living_area_context as context
import living_area_sources as sources


DAY = dt.date(2026, 11, 2)


def test_shared_road_address_matches_only_complete_identity(monkeypatch):
    row = next(r for r in context.read(context.POINTS_PATH)['rows']
               if r['apt_cd'] == 'A13071302')
    identity = {'apartmentId': '11230120330456', 'name': '래미안 크레시티',
                'province': '서울특별시', 'district': '동대문구',
                'legalDong': '전농동', 'jibun': '690', 'households': 2397}
    record = {'status': 'ok', 'source':'kakao-local-v2', 'fetchedAt':'2026-10-30T00:00:00+00:00', 'address': '서울특별시 동대문구 전농동 690',
              'apartmentName': '래미안 크레시티', 'matchedAddress': '서울 동대문구 사가정로 65'}
    monkeypatch.setattr(stations, 'cached_record', lambda _: record)
    rows = {(row['sgg_addr'], row['emd_addr']): [row]}
    assert context.exact_binding(identity, rows, day=DAY)['sourceRecordId'] == row['apt_cd']
    for change in ({'jibun': '691'}, {'name': '다른 단지'}, {'households': 2398},
                   {'district': '중구'}, {'legalDong': '답십리동'}):
        assert context.exact_binding({**identity, **change}, rows, day=DAY) is None
    assert context.exact_binding(identity, {(row['sgg_addr'], row['emd_addr']): [row, copy.deepcopy(row)]}, day=DAY) is None
    record['matchedAddress'] = '서울 동대문구 사가정로 66'
    assert context.exact_binding(identity, rows, day=DAY) is None
    record['matchedAddress'] = '서울 동대문구 사가정로 65'
    record['status'] = 'error'
    assert context.exact_binding(identity, rows, day=DAY) is None


def test_real_complex_official_center_and_living_area_rating(monkeypatch):
    import future_transformation as future
    import living_area
    import living_area_metro
    identity = future.registry_entity('11230120330456')
    record = {'status': 'ok', 'source':'kakao-local-v2', 'fetchedAt':'2026-10-30T00:00:00+00:00', 'address': '서울특별시 동대문구 전농동 690',
              'apartmentName': '래미안 크레시티', 'matchedAddress': '서울 동대문구 사가정로 65'}
    monkeypatch.setattr(stations, 'cached_record', lambda _: record)
    monkeypatch.setattr(living_area_metro, 'exact_point', lambda *args, **kwargs: None)
    report = living_area.analyze(identity, day=DAY)
    assert report['center']['evidenceIds'] == ['seoul-apartment:A13071302']
    assert report['planRating']['subScores']['housing'] is not None
    assert report['planRating']['subScores']['transport'] is not None
    assert report['planRating']['status'] == 'ready'


def test_living_area_revision_tracks_shared_station_record(monkeypatch):
    import shared_data
    monkeypatch.setattr(shared_data, 'market_revision', lambda: 'snapshot-one')
    monkeypatch.setattr(stations, 'cache_revision', lambda: 'station-one')
    before = sources.revision()
    monkeypatch.setattr(stations, 'cache_revision', lambda: 'station-two')
    assert sources.revision() != before
    monkeypatch.setattr(stations, 'cache_revision', lambda: 'station-one')
    monkeypatch.setattr(shared_data, 'market_revision', lambda: 'snapshot-two')
    assert sources.revision() != before


def test_shared_location_fallback_requires_identity_and_never_collects_on_replica(monkeypatch):
    import living_area_metro as metro
    import shared_data
    identity = {'apartmentId':'example', 'name':'단지', 'province':'서울특별시',
                'district':'동대문구', 'legalDong':'전농동', 'jibun':'690'}
    record = {'status':'ok', 'source':'kakao-local-v2', 'apartmentName':'단지',
              'address':'서울특별시 동대문구 전농동 690', 'matchedAddress':'서울 동대문구 사가정로 65',
              'latitude':37.57, 'longitude':127.05, 'fetchedAt':'2026-10-30T00:00:00+00:00'}
    monkeypatch.setattr(stations, 'cached_record', lambda _: record)
    monkeypatch.setattr(metro, 'audited_center', lambda *args: None)
    monkeypatch.setattr(shared_data, 'read_only', lambda: True)
    monkeypatch.setattr(metro, '_center', lambda *args: (_ for _ in ()).throw(AssertionError('external lookup')))
    assert metro.center_for(identity, DAY)['coordinateBasis'] == 'address_geocode'
    for key, wrong in [('apartmentName', '다른 단지'), ('address', '서울특별시 동대문구 전농동 691'),
                       ('matchedAddress', '서울 중구 세종대로 1'), ('coordinateMatchType', 'apartment_keyword'),
                       ('fetchedAt', '2025-01-01T00:00:00+00:00'), ('fetchedAt', '2026-11-03T00:00:00+00:00')]:
        bad = {**record, key: wrong}
        monkeypatch.setattr(stations, 'cached_record', lambda _, value=bad: value)
        assert metro.center_for(identity, DAY) is None


def test_shared_center_accepts_city_and_exact_village_lot(monkeypatch):
    import living_area_metro as metro
    identity = {'apartmentId':'example', 'name':'단지', 'province':'경기도',
                'district':'가평군', 'legalDong':'읍내리', 'jibun':'읍내리 299-3'}
    record = {'status':'ok', 'source':'kakao-local-v2', 'apartmentName':'단지',
              'address':'경기도 가평군 읍내리 읍내리 299-3',
              'matchedAddress':'경기 가평군 가평읍 가화로 10', 'latitude':37.8,
              'longitude':127.5, 'fetchedAt':'2026-10-30T00:00:00+00:00'}
    monkeypatch.setattr(stations, 'entity_address', lambda _: record['address'])
    monkeypatch.setattr(stations, 'cached_record', lambda _: record)
    assert metro.shared_station_center(identity, DAY) is not None
    record['matchedAddress'] = '경기 남양주시 가화로 10'
    assert metro.shared_station_center(identity, DAY) is None


def test_same_lot_with_different_households_cannot_bind_to_official_point(monkeypatch):
    row = {'apt_cd':'code', 'apt_nm':'같은이름', 'sgg_addr':'노원구', 'emd_addr':'상계동',
           'daddr':'666', 'apt_rdn_addr':'서울 노원구 노원로 564', 'tnohsh':2294}
    identity = {'name':'같은이름', 'district':'노원구', 'legalDong':'상계동',
                'jibun':'666', 'households':360}
    assert context.exact_binding(identity, {('노원구', '상계동'):[row]}) is None
