"""Real report rendering and unit checks for non-scoring current FAR evidence."""
import datetime as dt
import json

import pytest

import apartment_reconstruction as registers
import current_far_display as display
from current_floor_area_ratio import resolve, with_scoped_evidence
from redevelopment_planning import identity
from test_report_loading import run_js

DAY = dt.date(2026, 12, 16)
URL = 'https://www.data.go.kr/data/15134735/openapi.do'
APT = dict(apartmentId='11230100000159', name='전농우성', province='서울특별시', district='동대문구',
           legalDong='전농동', jibun='6', households=1234, cortarNo='1123010400')


def model(entity, state='no_records'):
    return dict(status=state, version=registers.VERSION, identity=identity(entity),
                apartmentId=entity['apartmentId'], profile={})


def test_kb_data_does_not_become_an_official_ratio_or_enter_scoring():
    data = model(APT, 'partial')
    f = resolve(APT, data, DAY)
    assert f['status'] == 'unconfirmed' and 'value' not in f and 'scope' not in f
    assert f['displayEvidence']['value'] == 228 and not f['displayEvidence']['affectsScore']
    assert f['displayEvidence']['sourceUrl'] == 'https://kbland.kr/se/c/1216'
    assert registers.feasibility(data) == registers.feasibility({**data, 'currentFloorAreaRatio': f})
    shared = with_scoped_evidence(f, dict(scope='shared_registered_site', sharedSite=True,
                                         currentFar=208, currentFarSource={'sourceUrl': URL}))
    assert shared['value'] == 208 and 'displayEvidence' not in shared
    data['profile'] = dict(scope='whole_registered_site', status='ready', floorAreaRatio=223,
                           sourceUrl=URL, fetchedAt=DAY.isoformat())
    assert resolve(APT, data, DAY)['value'] == 223
    data['profile']['fieldIssues'] = [{'field': 'floorAreaRatio'}]
    assert resolve(APT, data, DAY) == {'status': 'unconfirmed', 'reason': 'register_conflict'}


@pytest.mark.parametrize('status', ['loading', 'stale', 'access_denied', 'connection_error', 'invalid_source'])
def test_unavailable_source_does_not_show_old_or_other_site_data(status):
    assert 'displayEvidence' not in resolve(APT, model(APT, status), DAY)
    assert 'displayEvidence' not in resolve({**APT, 'jibun': '6-1'}, model(APT), DAY)


@pytest.mark.parametrize('state', ['no_records', 'partial', 'identity_unverified'])
def test_title_sum_needs_all_rows_households_and_one_verified_parcel(monkeypatch, state):
    entity = {**APT, 'name': '검증', 'apartmentId': 'testing', 'households': 40}
    lot, pnu = registers.parcel(entity), registers.parcel_pnu(entity)
    ref = dict(pnu=pnu, kind='parcel_zoning', parcelAreaSqm=1000, zoneCoverageVerified=False,
               sourceUrl='https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?pnu='+pnu, checkedAt='2026-12-10')
    base = dict(lot, regstrKindCd='3', mainPurpsCdNm='공동주택', mainAtchGbCd='0', bldNm='검증',
                hhldCnt=20, bylotCnt=0, vlRatEstmTotArea=1100, platArea=1000, vlRat=110)
    rows = [dict(base, mgmBldrgstPk=str(i)) for i in (1, 2)]
    snap = dict(records=rows, totalCount=2, parcel=lot, sourceUrl=URL, fetchedAt='2026-12-09')
    monkeypatch.setattr(display.titles, 'entry_for', lambda e: dict(status='ok', identity=e, snapshot=snap))
    data = dict(model(entity, state), planningReference=ref)
    def result():
        return resolve(entity, data, DAY).get('displayEvidence')
    assert result()['kind'] == 'estimated' and result()['value'] == 220
    for patch in (dict(bylotCnt=1), dict(mgmBldrgstPk='1'), dict(hhldCnt=10), dict(platArea=1100),
                  dict(vlRat=90), dict(vlRatEstmTotArea=0), dict(bun='9999')):
        rows[1] = {**base, 'mgmBldrgstPk': '2', **patch}
        assert not result()
    rows[1] = dict(base, mgmBldrgstPk='2')
    snap['totalCount'] = 3
    assert not result()
    snap['totalCount'] = 2
    ref['sourceUrl'] += '1'
    assert not result()


@pytest.mark.parametrize('patch', [
    {'sourceUrls': []}, {'sourceUrls': ['https://kbland.kr.example.com/se/c/1']},
    {'checkedAt': '2025-01-01'}, {'value': 0}, {'value': 20000},
    {'estimated': True, 'method': '시군구 유사단지 추가 추정', 'sourceUrls': [URL]},
])
def test_reject_unusable_supplements(monkeypatch, patch):
    row = dict(estimated=False, sourceUrls=[URL], value=230, checkedAt=DAY.isoformat())
    monkeypatch.setattr(display.renewal_ratio_supplement, 'for_entity', lambda _: {'floorAreaRatio': {**row, **patch}})
    assert not display._supplement(APT, registers.parcel(APT), DAY)


def test_real_summary_and_details_keep_the_reference_label():
    data = model(APT, 'partial')
    data['currentFloorAreaRatio'] = resolve(APT, data, DAY)
    run_js(['zippickReconstructionModel', 'zippickCurrentFarDisplay', 'zippickReportFloorAreaRatioText',
            'zippickReconstructionSourceIsOfficial', 'zippickOwnDevelopmentModel',
            'zippickReconstructionFeasibility', 'zippickReconstructionHtml'],
           'const esc=String; const item=' + json.dumps(dict(APT, reconstructionConditions=data)) + ';' + """
const model = item.reconstructionConditions;
assert.match(zippickReportFloorAreaRatioText(item), /228%.*참고값/);
assert.match(zippickReconstructionHtml(item), /228% · 참고값/);
assert.doesNotMatch(zippickReconstructionHtml(item), /KB부동산|kbland.kr/);
assert.doesNotMatch(zippickReportFloorAreaRatioText(item), /KB부동산/);
assert.equal(zippickCurrentFarDisplay(model).value,undefined);
model.currentFloorAreaRatio.displayEvidence.kind='estimated';
assert.match(zippickReportFloorAreaRatioText(item),/약 228%.*추정값/);
model.status='loading';
assert.doesNotMatch(zippickReportFloorAreaRatioText(item),/228%/);
""")
