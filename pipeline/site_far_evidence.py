"""Dated, site-specific references. These never populate the scoring value."""
import gzip
import json
from functools import lru_cache
from pathlib import Path

from redevelopment_planning import identity, official_url
from renewal_regulatory_assessment import fresh, number, stamp
from verified_site_ratios import digest, source_digest, matches_source

PATH = Path(__file__).resolve().parents[1] / 'data' / 'site_far_evidence.json.gz'


def valid_source(url):
    return official_url(url) or url in (
        'https://www.vworld.kr/dtmk/dtmk_ntads_s002.do?svcCde=NA&dsId=18',
        'https://www.vworld.kr/dtmk/dtmk_ntads_s002.do?svcCde=NA&dsId=23')


def binding(entity, day):
    from apartment_reconstruction import parcel
    from building_register_single_site import entry_for

    if parcel(entity):
        return source_digest(entity, day)
    # An old block address has no cadastral key. Bind the exact catalogue
    # identity and any cross-check, even when the latter is absent.
    return digest([subject(entity), entry_for(entity)])


def subject(entity):
    result = {**identity(entity), 'name': entity.get('name'),
              'households': entity.get('households') or 0, 'cortarNo': entity.get('cortarNo') or ''}
    if not result['apartmentId']:
        result.update(address=entity.get('address') or '', status=entity.get('status') or '',
                      approvedAt=entity.get('approvedAt') or '')
    return result


def revision():
    return stamp(PATH), stamp(Path(__file__))


@lru_cache(maxsize=1)
def _read(path, version):
    if not version:
        return {}
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        archive = json.load(f)
    if archive['version'] != 1 or digest(archive['records']) != archive['checksum']:
        return {}
    return archive['records']


def lookup(entity, model, reason, day):
    from current_far_display import _display

    if (reason not in ('no_records', 'identity_unverified', 'official_value_missing',
                       'reference_partial', 'register_conflict')
            or model.get('status') not in ('ready', 'partial', 'no_records',
                                           'reference_partial', 'identity_unverified')
            or entity.get('aggregate') or entity.get('sectionIdentity')
            or not entity.get('name') or not entity.get('legalDong') or not entity.get('district')
            or not (entity.get('jibun') or entity.get('address'))
            or identity(model.get('identity') or {}) != identity(entity)):
        return None
    try:
        bound = subject(entity)
        row = _read(PATH, stamp(PATH)).get(digest(bound))
        if (not row or row['identity'] != bound or row['reason'] != reason
                or not fresh(row['checked'], day) or not fresh(row['asOf'], day)
                or not row['urls'] or not all(valid_source(u) for u in row['urls'])):
            return None
        kind = row['kind']
        if kind not in ('estimated', 'reference', 'planned'):
            return None
        if kind == 'planned' and (entity.get('apartmentId') or
                entity.get('status') not in ('입주예정', '분양권') or entity.get('approvedAt')):
            return None
        if entity.get('apartmentId') and not matches_source(entity, day, row.get('binding'), read_binding=binding):
            return None
        if reason == 'register_conflict' and row['scope'] != 'independent_areas':
            return None
        details = {}
        if kind == 'estimated' or 'land' in row:
            land, numerator = number(row.get('land')), number(row.get('numerator'))
            if not land or not numerator or abs(100 * numerator / land - row['value']) > .02:
                return None
            details.update(landAreaSqm=land, numeratorAreaSqm=numerator)
        return _display(row['value'], kind, row['label'], row['urls'], row['asOf'],
                        row['note'], scope=row['scope'], **details)
    except (OSError, EOFError, TypeError, ValueError, KeyError, AttributeError, IndexError):
        return None
