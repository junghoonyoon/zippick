import datetime as dt

import pytest

import site_far_evidence as sites
from current_floor_area_ratio import resolve
from redevelopment_planning import identity

DAY = dt.date(2026, 12, 16)


def archive():
    return sites._read(sites.PATH, sites.stamp(sites.PATH))


def sample(name):
    row, = [r for r in archive().values() if r['identity']['name'] == name]
    e = dict(row['identity'])
    m = dict(status='no_records' if e['apartmentId'] else 'identity_unverified',
             identity=identity(e))
    return e, m, row


def test_parcels_are_summed_once_and_values_stay_out_of_scoring(monkeypatch):
    e, m, r = sample('개포2차현대아파트')
    monkeypatch.setattr(sites, 'binding', lambda *_: r['binding'])
    fact = resolve(e, m, DAY)
    assert fact['status'] == 'unconfirmed' and 'value' not in fact
    a = fact['displayEvidence']
    assert a['kind'] == 'estimated' and a['affectsScore'] is False
    assert a['landAreaSqm'] == 1168.3 + 1378.7
    assert a['numeratorAreaSqm'] == 4736.87
    assert a['value'] == round(4736.87 / 2547 * 100, 2)
    assert len([u for u in a['sourceUrls'] if 'eum.go.kr' in u]) == 2


def test_unbuilt_project_has_only_a_plan():
    e, m, r = sample('산성역 헤리스톤')
    fact = resolve(e, m, DAY)
    assert fact['status'] == 'unconfirmed' and 'value' not in fact
    assert fact['displayEvidence']['kind'] == 'planned'
    assert not sites.lookup(dict(e, approvedAt='2026-12-15'), m, r['reason'], DAY)


@pytest.mark.parametrize('key', ['jibun', 'name', 'households', 'cortarNo', 'apartmentId',
                                 'aggregate', 'sectionIdentity'])
def test_other_entities_do_not_inherit_evidence(key):
    e, m, r = sample('개포2차현대아파트')
    e[key] = 'changed'
    m['identity'] = identity(e)
    assert sites.lookup(e, m, r['reason'], DAY) is None


def test_altered_register_and_expired_evidence_are_rejected(monkeypatch):
    e, m, r = sample('개포2차현대아파트')
    monkeypatch.setattr(sites, 'binding', lambda *_: 'changed')
    assert not sites.lookup(e, m, r['reason'], DAY)
    monkeypatch.setattr(sites, 'binding', lambda *_: r['binding'])
    assert not sites.lookup(e, m, r['reason'], DAY + dt.timedelta(days=181))
    assert not sites.lookup(e, m, r['reason'], DAY - dt.timedelta(days=1))
    assert not sites.lookup(e, m, 'official_sources_disagree', DAY)
    for status in ('loading', 'stale', 'connection_error', 'invalid_source', 'access_denied'):
        assert not sites.lookup(e, dict(m, status=status), r['reason'], DAY)


def test_no_unsupported_ratio_or_cross_site_average():
    for key, row in archive().items():
        assert key == sites.digest(row['identity'])
        assert row['urls'] and all(sites.valid_source(url) for url in row['urls'])
        assert 10 <= row['value'] <= 1800
        assert row['kind'] in ('planned', 'reference', 'estimated')
        if row['kind'] == 'estimated':
            assert abs(row['value'] - row['numerator'] * 100 / row['land']) <= .005001
        if row['kind'] == 'planned':
            assert row['scope'] == 'approved_plan'
        if row['reason'] == 'register_conflict':
            assert row['scope'] == 'independent_areas'
