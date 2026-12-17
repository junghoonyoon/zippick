import datetime as dt
import json

import apartment_reconstruction
from current_floor_area_ratio import resolve
from redevelopment_planning import identity
from test_report_loading import run_js


DAY = dt.date(2026, 12, 9)
GREEN = {'apartmentId': '11350100002592', 'province': '서울특별시', 'district': '노원구',
         'legalDong': '중계동', 'jibun': '502-1', 'name': '중계그린1단지', 'households': 3481}
URL = 'https://www.data.go.kr/data/15134735/openapi.do'


def test_seoul_publication_is_scoped_to_the_exact_project_subject():
    model = {'identity': identity(GREEN), 'status': 'identity_unverified'}
    fact = resolve(GREEN, model, DAY)
    assert fact['value'] == 191 and fact['scope'] == 'official_project_area'
    assert fact['sourceUrl'].startswith('https://www.seoul.go.kr/')
    neighbor = {**GREEN, 'jibun': '502-2'}
    assert resolve(neighbor, {**model, 'identity': identity(neighbor)}, DAY)['status'] == 'unconfirmed'


def test_only_matching_official_values_are_used():
    entity = {**GREEN, 'apartmentId': 'different'}
    profile = {'status': 'partial', 'scope': 'whole_registered_site', 'floorAreaRatio': 194,
               'sourceUrl': URL, 'fetchedAt': '2026-12-01'}
    model = {'identity': identity(entity), 'status': 'partial', 'profile': profile}
    assert resolve(entity, model, DAY)['value'] == 194
    area = {**profile, 'floorAreaRatio': None, 'landAreaSqm': 1000, 'floorAreaForRatioSqm': 1975}
    assert resolve(entity, {**model, 'profile': area}, DAY)['value'] == 197.5
    assert resolve(entity, {**model, 'profile': {**profile, 'householdScopeDiffers': True}}, DAY)['status'] == 'unconfirmed'
    project = {'status': 'ready', 'apartmentId': entity['apartmentId'], 'subjectHouseholdsMatch': True,
               'identityMatch': 'district_dong_parcel_and_name', 'sourceUrl': URL, 'existingFloorAreaRatio': 200}
    assert resolve(entity, {**model, 'projectPlan': project}, DAY)['reason'] == 'official_sources_disagree'
    assert resolve(entity, {**model, 'profile': {}, 'projectPlan': {**project, 'subjectHouseholdsMatch': False}}, DAY)['status'] == 'unconfirmed'


def test_legacy_peer_estimate_is_not_rendered_in_summary_or_details():
    fact = resolve(GREEN, {'status': 'identity_unverified', 'identity': identity(GREEN)}, DAY)
    base = {'version': apartment_reconstruction.VERSION, 'identity': identity(GREEN),
            'apartmentId': GREEN['apartmentId'], 'status': 'identity_unverified', 'profile': {},
            'statutoryAssessment': {'preliminaryReview': {'current': {'quality': 'estimated',
                                                                      'low': 45.3, 'high': 248.5, 'value': 204.6}}}}
    run_js(['zippickReconstructionModel', 'zippickCurrentFarDisplay', 'zippickReportFloorAreaRatioText',
            'zippickReconstructionSourceIsOfficial', 'zippickOwnDevelopmentModel',
            'zippickReconstructionFeasibility', 'zippickReconstructionHtml'],
           f'const item = {json.dumps(GREEN)}; const model = {json.dumps(base)}; const fact = {json.dumps(fact)};'
           + '''
const esc = String;
item.reconstructionConditions = {...model, currentFloorAreaRatio:fact};
assert.match(zippickReportFloorAreaRatioText(item), /기존 용적률은 191%/);
let html = zippickReconstructionHtml(item);
assert.match(html, /191%/);
assert.match(html, /www.seoul.go.kr/);
assert.doesNotMatch(html, /204.6|45.3|248.5/);
item.reconstructionConditions.currentFloorAreaRatio = {status:'unconfirmed'};
assert.equal(zippickReportFloorAreaRatioText(item), '용적률 확인 안 됨');
assert.match(zippickReconstructionHtml(item), /용적률 확인 안 됨/);
assert.doesNotMatch(zippickReconstructionHtml(item), /204.6|45.3|248.5/);
''')
