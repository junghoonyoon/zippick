"""A restored connection must replace withheld results without deleting facts."""
import copy
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest
import apartment_reconstruction as reconstruction
import renewal_regulatory_assessment as assessment
import shared_data
import search_server

DAY = dt.date(2026, 11, 19)
FIXTURE = json.loads((search_server.config.ROOT / 'tests/fixtures/woosung_zoning_20261116.json').read_text())


def test_connection_failure_and_recovery_change_candidate_cache_key_with_same_raw_data(monkeypatch):
    state = {'status': 'stale', 'errorReason': 'ssh_timeout'}
    monkeypatch.setattr(shared_data, 'status', lambda: dict(state))
    monkeypatch.setattr(search_server, 'BUDGET_SOURCE_REVISIONS', ['unchanged source files'])
    arguments = {'budget': '9', 'region': '노원구', 'all_matches': True}
    source_version = shared_data.data_revision()
    error_key = search_server._budget_cache_key(arguments)
    cached_reports = {error_key: 'withheld due to SSH failure'}
    state.clear()
    state.update(status='ready', lastCheckedAt='2026-11-19T16:34:10Z')
    restored_key = search_server._budget_cache_key(arguments)
    assert shared_data.data_revision() == source_version
    assert restored_key != error_key
    assert restored_key not in cached_reports
    state['lastCheckedAt'] = '2026-11-19T16:35:10Z'
    assert search_server._budget_cache_key(arguments) == restored_key
    state.update(status='stale', errorReason='ssh_timeout')
    assert search_server._budget_cache_key(arguments) == error_key


def test_pending_is_not_a_failed_connection_and_recovery_restores_verified_facts():
    e, m = copy.deepcopy(FIXTURE['entity']), copy.deepcopy(FIXTURE['model'])
    m['profile'].update(floorAreaRatio=218.7, buildingCoverageRatio=22)
    pending = assessment.evaluate(e, {**m, 'status': 'loading'}, day=DAY)
    assert pending['sourceState'] == 'loading'
    assert '불러오고 있어요' in pending['headline']
    assert '못해' not in pending['headline']
    assert pending['preferredMethod'] is None and pending['observed'] == {}
    failed = assessment.evaluate(e, {**m, 'status': 'stale'}, day=DAY)
    assert failed['sourceState'] == 'stale'
    assert failed['observed'] == {} and failed['preferredMethod'] is None
    restored = assessment.evaluate(e, m, day=DAY)
    assert restored['sourceState'] is None
    assert restored['status'] != 'source_unavailable'
    assert restored['observed']['floorAreaRatio'] == 218.7
    assert restored['observed']['buildingCoverageRatio'] == 22


def report_modules():
    # The active checkout owns the current report; the worktree is an earlier baseline.
    for name in ['test_common_purchase_verdict', 'test_report_renewal_titles']:
        path = search_server.config.ROOT / 'tests' / (name + '.py')
        if name in sys.modules and Path(sys.modules[name].__file__).samefile(path):
            continue
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules['test_report_renewal_titles'], sys.modules['test_common_purchase_verdict']


def test_actual_report_has_retry_after_failure_and_finishes_after_recovery(monkeypatch):
    report, common = report_modules()
    html = Path(os.environ['REPORT_HTML']) if os.environ.get('REPORT_HTML') else common.HTML
    monkeypatch.setattr(report, 'HTML', html)
    monkeypatch.setattr(common, 'HTML', html)
    e, m = copy.deepcopy(FIXTURE['entity']), copy.deepcopy(FIXTURE['model'])
    states = []
    for status in ['stale', 'loading', m['status']]:
        model = copy.deepcopy(m)
        model['status'] = status
        reg = assessment.evaluate(e, model, day=DAY)
        model['aiReview'] = {'version': 'reconstruction-ai-v2', 'method': 'common_rules',
                            'rating': {'calculationVersion': 'renewal-evidence-rules-v3', 'points': None},
                            'regulatoryComparison': reg}
        states.append(model)
    report.renewal_run('const models=' + json.dumps(states, ensure_ascii=False) + ';const entity=' + json.dumps(e, ensure_ascii=False) + r''';
const spinnerHtml=(size)=>`<span class="loading-spinner loading-spinner--${size}"></span>`;
const item=oldApartment(); Object.assign(item,entity);
item.reconstructionConditions=models[0];
let html=zippickReconstructionHtml(item);
assert.match(html,/data-reconstruction-retry/);
assert.doesNotMatch(html,/role="status"/);
item.reconstructionConditions=models[1];
html=zippickReconstructionHtml(item);
assert.match(html,/role="status"/);
assert.doesNotMatch(html,/data-reconstruction-retry/);
item.reconstructionConditions=models[2];
html=zippickReconstructionHtml(item);
const recovered=models[2].aiReview.regulatoryComparison;
assert.match(html,/현재 용적률/);
assert.ok(html.includes(String(recovered.observed.floorAreaRatio) + '%'));
assert.doesNotMatch(html,/data-reconstruction-retry|role="status"|최신 원본 연결이 필요해요/);
''')


def test_report_renders_a_supply_result_only_on_its_own_card(monkeypatch):
    report, common = report_modules()
    html = Path(os.environ.get('REPORT_HTML') or common.HTML)
    for module in (report, common):
        monkeypatch.setattr(module, 'HTML', html)
    entity = {'name':'예정단지', 'province':'경기도', 'district':'김포시', 'legalDong':'풍무동',
              'address':'풍무동 사업부지 A블록', 'jibun':'', 'apartmentId':'',
              'status':'입주예정', 'plannedMoveInMonth':'2028-07'}
    model = {'version':'reconstruction-conditions-v1', 'status':'identity_unverified', 'apartmentId':'',
             'identity':{k:entity.get(k, '') for k in assessment.IDENTITY_KEYS}}
    value = assessment.evaluate(entity, model, day=DAY)
    model['aiReview'] = {'rating':{'calculationVersion':'renewal-evidence-rules-v3'},'regulatoryComparison':value}
    report.renewal_run('const row=' + json.dumps({**entity, 'reconstructionConditions':model},ensure_ascii=False) + r''';
const html=zippickReconstructionHtml(row);
assert.match(html,/2028년 7월 입주 예정/);
assert.doesNotMatch(html,/data-reconstruction-retry/);
for (const change of [{name:'인접단지'}, {address:'B블록'}, {legalDong:'다른 동'}, {apartmentId:'official'}]) {
  assert.equal(zippickReconstructionModel({...row,...change}),null);
}
''')
