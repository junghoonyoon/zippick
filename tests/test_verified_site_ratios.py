import copy
import datetime as dt

import pytest

import verified_site_ratios as sites
from current_floor_area_ratio import resolve
from redevelopment_planning import identity

DAY = dt.date(2026, 12, 16)


def example(apt_id='11710120410881'):
    doc = sites._load(sites.ARCHIVE, sites.stamp(sites.ARCHIVE))
    row = doc['records'][apt_id]
    e = dict(row['identity'])
    model = {'status': 'no_records', 'identity': identity(e)}
    return e, model, row


def test_archive_only_contains_traceable_sites():
    doc = sites._load(sites.ARCHIVE, sites.stamp(sites.ARCHIVE))
    assert len(doc['sources']) == 11
    used = set()
    for i, row in doc['records'].items():
        assert row['method'] in sites.LABELS and row['identity']['apartmentId'] == i
        assert row['registerIds'] and row['buildingCount'] > 0
        assert sites.consistent(row['areas'])
        assert not used.intersection(row['registerIds'])
        used.update(row['registerIds'])
        if 'jev' in row:
            assert row['jev']['status'] == 'matched'
            assert row['jev']['confidence'] >= .80
            assert row['jev']['selectionProbability'] >= .88


def test_songpa_residential_and_commercial_buildings_reconcile(monkeypatch):
    entity, model, row = example()
    monkeypatch.setattr(sites, 'source_digest', lambda *_: row['binding'])
    fact = resolve(entity, model, DAY)
    assert fact['value'] == round(120147.33 * 100 / 43504.4, 4)
    assert fact['buildingCoverageRatio'] == round(8963.44 * 100 / 43504.4, 4)
    assert len(fact['registerIds']) == 23 and fact['verification'] == 'housing'
    assert fact['scope'] == 'whole_registered_site' and not fact['affectsScore']


@pytest.mark.parametrize('key', ['name', 'jibun', 'households', 'approvedAt', 'cortarNo',
                                 'aggregate', 'sectionIdentity'])
def test_nearby_or_different_complex_never_inherits_value(monkeypatch, key):
    e, model, row = example()
    monkeypatch.setattr(sites, 'source_digest', lambda *_: row['binding'])
    e[key] = 'changed'
    model['identity'] = identity(e)
    assert sites.lookup(e, model, row['reason'], DAY) is None


@pytest.mark.parametrize('status', ['loading', 'connection_error', 'stale', 'access_denied', 'invalid_source'])
def test_no_fallback_during_outages(monkeypatch, status):
    e, model, row = example()
    monkeypatch.setattr(sites, 'source_digest', lambda *_: row['binding'])
    assert not sites.lookup(e, dict(model, status=status), row['reason'], DAY)


def test_changed_sources_conflicts_and_age_invalidate_proof(monkeypatch):
    e, model, row = example()
    monkeypatch.setattr(sites, 'source_digest', lambda *_: 'changed')
    assert not sites.lookup(e, model, row['reason'], DAY)
    monkeypatch.setattr(sites, 'source_digest', lambda *_: row['binding'])
    for day in (dt.date(2026, 11, 19), dt.date(2027, 3, 1)):
        assert not sites.lookup(e, model, row['reason'], day)
    for reason in ('register_conflict', 'official_sources_disagree', 'reference_partial'):
        assert not sites.lookup(e, model, reason, DAY)
    for profile in ({'householdScopeDiffers': True}, {'fieldIssues': [{'field':'floorAreaRatio'}]},
                    {'areaIntegrity': {'status':'unresolved'}}, {'floorAreaRatio': 193}):
        assert not sites.lookup(e, dict(model, profile=profile), row['reason'], DAY)


def test_gross_floor_area_must_not_replace_eligible_area():
    _, _, row = example()
    areas = copy.copy(row['areas'])
    areas[4] = areas[3]
    assert not sites.consistent(areas)


def test_corrupt_archive_is_not_a_confirmation(tmp_path):
    path = tmp_path / 'archive.gz'
    path.write_bytes(b'not gzip')
    e, model, row = example()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sites, 'ARCHIVE', path)
        assert sites.lookup(e, model, row['reason'], DAY) is None


def test_same_empty_recap_is_stable_after_refresh_but_new_records_invalidate():
    old = {'status': 'no_records', 'checkedAt': '2026-11-15',
           'snapshot': {'fetchedAt': '2026-11-15', 'records': [], 'totalCount': 0}}
    new = copy.deepcopy(old)
    new['checkedAt'] = new['snapshot']['fetchedAt'] = '2026-12-16'
    assert sites._evidence(old) == sites._evidence(new)
    new['snapshot']['records'].append({'vlRat': 201})
    assert sites._evidence(old) != sites._evidence(new)
