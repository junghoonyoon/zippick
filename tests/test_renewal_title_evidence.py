import datetime as dt

import pytest

import reconstruction_mixed_screening as screening
import renewal_title_evidence as evidence
from apartment_reconstruction import parcel
from redevelopment_planning import identity


@pytest.fixture
def case(monkeypatch):
    entity = dict(apartmentId='test', province='서울특별시', district='종로구', name='테스트',
                  legalDong='청운동', cortarNo='1111010100', jibun='108-3', households=20,
                  approvedAt='2000-01-01', address='서울특별시 종로구 청운동 108-3')
    basic = ['1111010100101080000', entity['address'], 1, 20, entity['approvedAt']]
    monkeypatch.setattr(evidence, 'directory', lambda: dict(asOf='2026-08-31', records={'test': basic}))
    lot = parcel(entity)
    row = dict(lot, mgmBldrgstPk='1', regstrKindCd='3', mainAtchGbCd='0', hhldCnt=20,
               useAprDay='20000101', mainPurpsCdNm='공동주택', platArea=100, vlRatEstmTotArea=150,
               vlRat=150, bylotCnt=0, atchBldCnt=0)
    snap = dict(records=[row], totalCount=1, parcel=lot, recordType='title',
                sourceUrl='https://www.hub.go.kr/', fetchedAt='2026-11-17')
    monkeypatch.setattr(evidence.titles, 'entry_for', lambda _: dict(status='ok', identity=entity, snapshot=snap))
    model = dict(status='no_records', identity=identity(entity), currentFloorAreaRatio=dict(status='unconfirmed'))
    assessment = dict(status='insufficient', reasonCode='verified_current_far_missing',
                      zones=['제3종일반주거지역'], scope='representative_parcel')
    return lambda: screening.evaluate(model, assessment, entity, dt.date(2026, 12, 18)), model, snap, row, basic


def test_unique_address_with_main_lot_only(case):
    run, model, snap, row, basic = case
    review = run()
    assert review['preliminary'] and not review['affectsOverallScore']
    assert review['verdict']['referencePoints'] and review['verdict']['currentFar'] == 150
    row['hhldCnt'] = 30
    assert '세대수가 달라요' in run()['useRestriction']


def test_reject_ambiguous_scope(case):
    run, model, snap, row, basic = case
    for record, key, bad in [(row, 'ji', '0004'), (row, 'useAprDay', '20000102'),
                             (snap, 'totalCount', 2), (snap, 'fetchedAt', '2020-01-01'),
                             (basic, 1, '다른 주소'), (basic, 2, 2), (row, 'vlRat', 200)]:
        old = record[key]
        record[key] = bad
        assert not run().get('verdict')
        record[key] = old
    model['currentFloorAreaRatio']['reason'] = 'register_conflict'
    assert not run().get('verdict')


def test_complete_titles_only(case, monkeypatch):
    run, model, snap, row, basic = case
    model['planningReference'] = dict(sourceUrl='https://www.eum.go.kr/')
    monkeypatch.setattr(evidence.titles, '_single_parcel_land', lambda *args: 200)
    row.update(platArea=0, vlRat=0)
    assert run()['verdict']['currentFar'] == 75
    basic[2] = snap['totalCount'] = 2
    row.update(hhldCnt=10)
    second = dict(row)
    snap['records'].append(second)
    assert not run().get('verdict')
    second['mgmBldrgstPk'] = '2'
    assert run()['verdict']['currentFar'] == 150
    second['vlRatEstmTotArea'] = 0
    assert not run().get('verdict')
