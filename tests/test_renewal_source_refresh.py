import datetime as dt
import json
from unittest.mock import Mock

import pytest

import apartment_reconstruction as r
import collect_reconstruction_planning as parcels
import renewal_source_refresh as worker
import shared_data
from test_apartment_reconstruction import DAY, ENTITY, entry, ordinance_context


def test_network_failure_keeps_bound_register_and_fresh_zoning(monkeypatch, tmp_path):
    monkeypatch.setattr(shared_data, 'cache_path', lambda name: tmp_path / name)
    record = ordinance_context()
    record['lastError'] = dict(status='connection_error', errorCode='network')
    path = tmp_path / r.PLANNING_FILE
    path.write_text(json.dumps({'records': {ENTITY['apartmentId']: record}}))
    for area in (35.3, 41.9, 35.3):
        result = r.analyze(dict(ENTITY, areaLabel=str(area)), entry(), day=DAY)
        assert result['planningSourceStatus'] == 'last_good'
        assert result['currentFloorAreaRatio']['value'] == 160
        assert result['planningReference']['floorAreaRatio'] == 250
        assert not result['aiReview']['regulatoryComparison']['sourceState']
    changed = r.analyze(dict(ENTITY, jibun='320-12'), entry(), day=DAY)
    assert not changed.get('planningReference')
    assert changed['currentFloorAreaRatio']['status'] != 'confirmed'


def test_transient_register_failure_respects_original_date():
    record = entry()
    record['lastError'] = dict(status='connection_error', errorCode='503')
    result = r.analyze(ENTITY, record, context={}, day=DAY)
    assert result['registerSourceStatus'] == 'last_good'
    assert result['currentFloorAreaRatio']['value'] == 160
    old = r.analyze(ENTITY, record, context={}, day=DAY + dt.timedelta(days=181))
    assert old['currentFloorAreaRatio']['status'] != 'confirmed'
    assert old['registerSourceStatus'] == 'stale'


def test_stagger_retry_and_fair_queue():
    start = '2026-10-01T00:00:00+00:00'
    now = worker.timestamp(start)
    current = dict(checkedAt=start)
    dates = {worker.due_time(str(i), current) for i in range(20)}
    assert min(dates) >= now + 24 * 86400 and max(dates) < now + 29 * 86400
    assert len(dates) > 1
    for attempt, seconds in enumerate((900, 3600, 21600, 86400, 86400), 1):
        failed = dict(lastError=dict(errorCode='network', checkedAt=start, attempts=attempt))
        assert worker.cooldown(failed) == now + seconds
        assert worker.pick(['x'], {'x': failed}, now + seconds - 1, True) == (None, 0)
    assert worker.pick(['x', 'y'], {'x': failed}, now + 86400, True) == ('x', 2)
    assert worker.pick(['x', 'y'], {'x': failed}, now + 86400, False) == ('y', 2)
    older = dict(lastError=dict(status='no_records', checkedAt='2026-09-01'))
    assert worker.pick(['a', 'x'], {'a': older, 'x': failed}, now + 86400, True) == ('x', 2)


def test_tick_primary_only_persists_limit_and_rating_loss(tmp_path, monkeypatch):
    monkeypatch.setattr(shared_data, 'cache_path', lambda file: tmp_path / file)
    monkeypatch.setattr(shared_data, 'mode', lambda: 'replica')
    worker.tick()
    assert not (tmp_path / worker.STATE).exists()
    monkeypatch.setattr(shared_data, 'mode', lambda: 'primary')
    key = ENTITY['apartmentId']
    monkeypatch.setattr(worker, 'directory', lambda day: ({'planning': {key: ENTITY}, 'building': {}}, 1, {}))
    monkeypatch.setattr(worker, '_rating', Mock(side_effect=[('site', None), (None, 'missing')]))
    monkeypatch.setattr(parcels, '_BLOCKED_UNTIL', 0)
    monkeypatch.setattr(parcels, '_JOBS', {})
    collect = Mock(return_value=dict(processed=1, failed=1, requests=1, stoppedCode='429', finishedAt='test'))
    monkeypatch.setattr(parcels, 'collect', collect)
    worker.tick()
    state = json.loads((tmp_path / worker.STATE).read_text())
    assert state['planning']['ratingLosses'][key]['reason'] == 'missing'
    assert state['planning']['blockedUntil'] > state['nextAt']
    assert not parcels._JOBS
    state['nextAt'] = 0
    (tmp_path / worker.STATE).write_text(json.dumps(state))
    worker.tick()
    collect.assert_called_once()
