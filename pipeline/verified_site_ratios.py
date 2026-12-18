"""Whole-site FAR from independently reconciled public archives (display only)."""
import gzip
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from redevelopment_planning import identity
from renewal_regulatory_assessment import fresh, number, stamp

ARCHIVE = Path(__file__).resolve().parents[1] / 'data' / 'verified_site_ratios.json.gz'
HUB = 'https://www.hub.go.kr/portal/opn/lps/idx-lgcpt-pvsn-srvc-list.do'
REB = 'https://www.data.go.kr/data/15106861/fileData.do'
LABELS = {
    'sole': '단일 주건축물 대장·부속지번 대조',
    'recap': '총괄표제부·주건축물 대조',
    'permit': '사용승인 자료·현행 건축물대장 대조',
    'housing': '주택인허가·전체 표제부 면적으로 계산',
    'titles': '전체 동의 건축물대장 면적으로 계산',
}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def binding(entity):
    return {**identity(entity), **{k: entity.get(k) for k in
            ('name', 'cortarNo', 'households', 'approvedAt')}}


def _evidence(entry):
    """Renewing the observation time alone does not change the underlying facts."""
    if not entry:
        return None
    summary = {k: v for k, v in entry.items() if k != 'checkedAt'}
    snapshot = entry.get('snapshot')
    if snapshot:
        summary['snapshot'] = {k: v for k, v in snapshot.items() if k != 'fetchedAt'}
    return summary


def source_digest(entity, day):
    """A change to either live register invalidates the offline reconciliation."""
    import apartment_reconstruction as recon
    import building_register_identity as ids
    import building_register_single_site as sites
    import shared_data

    path = shared_data.cache_path(recon.FACT_FILE)
    records = recon._read(str(path), recon._stamp(path))['records']
    keys = [ids.parcel_key(p) for p in ids.variants(entity, recon.parcel(entity), day=day)]
    entries = [sites.entry_for(entity), *(records.get(k) for k in keys)]
    if not keys or not any(entries) or any(e and (e.get('lastError') or e.get('status')
            not in ('ok', 'no_records', 'not_collected')) for e in entries):
        return None
    return digest([keys, [_evidence(e) for e in entries]])


def matches_source(entity, day, expected, *, read_binding=None):
    """A newly checked empty successor parcel adds no building evidence."""
    if not expected:
        return False
    if (read_binding or source_digest)(entity, day) == expected:
        return True
    import apartment_reconstruction as recon
    import building_register_identity as ids
    import building_register_single_site as sites
    import shared_data

    parcels = ids.variants(entity, recon.parcel(entity), day=day)
    if not parcels:
        return False
    keys = [ids.parcel_key(p) for p in parcels]
    path = shared_data.cache_path(recon.FACT_FILE)
    records = recon._read(str(path), recon._stamp(path))['records']
    # A retry marker is not a changed register. Only ignore it when the
    # retained response is still fresh and its full evidence binding matches.
    prior = [records.get(k) for k in keys]
    if any(e and e.get('lastError') for e in prior):
        for i, entry in enumerate(prior):
            if not entry or not entry.get('lastError'):
                continue
            snapshot = entry.get('snapshot') or {}
            if (not recon.transient_without_snapshot(entry['lastError'])
                    or not fresh(snapshot.get('fetchedAt'), day)
                    or snapshot.get('parcel') != parcels[i]
                    or entry.get('status') not in ('ok', 'no_records')):
                return False
            prior[i] = {k: v for k, v in entry.items() if k != 'lastError'}
        title = sites.entry_for(entity)
        if title and title.get('lastError'):
            return False
        if digest([keys, [_evidence(e) for e in [title, *prior]]]) == expected:
            return True
    if len(parcels) < 2:
        return False
    latest = prior[-1] or {}
    if not recon.empty_recap(latest, parcels[-1], day) and not recon.transient_without_snapshot(latest):
        return False
    if not any(recon.empty_recap(records.get(key) or {}, parcel, day)
               for key, parcel in zip(keys[:-1], parcels[:-1])):
        return False
    # Verify the original parcel(s), title records and complete ordered key
    # list against the archived binding. No non-empty record is ever dropped.
    entries = [sites.entry_for(entity), *(records.get(k) for k in keys[:-1]), None]
    if any(e and (e.get("lastError") or e.get("status") not in ("ok", "no_records", "not_collected"))
           for e in entries):
        return False
    return digest([keys, [_evidence(e) for e in entries]]) == expected


@lru_cache(maxsize=1)
def _load(path, version):
    if not version:
        return {}
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        doc = json.load(stream)
    if doc['version'] != 1 or digest(doc['records']) != doc['sha256']:
        return {}
    return doc


def consistent(areas):
    if len(areas) != 6 or not all(number(x) for x in areas):
        return False
    land, footprint, coverage, gross, numerator, far = areas
    return (footprint <= land and numerator <= gross + 0.01 and coverage <= 100
            and 10 <= far <= 1800 and abs(far - numerator * 100 / land) <= 1
            and abs(coverage - footprint * 100 / land) <= 1)


def lookup(entity, model, reason, day):
    from current_floor_area_ratio import _fact

    if (reason not in ('no_records', 'official_value_missing', 'identity_unverified')
            or model.get('status') not in ('no_records', 'ready', 'partial', 'identity_unverified')
            or entity.get('aggregate') or entity.get('sectionIdentity')
            or not all(identity(entity).values()) or identity(model.get('identity') or {}) != identity(entity)):
        return None
    profile = model.get('profile') or {}
    if (profile.get('householdScopeDiffers') or profile.get('floorAreaRatio')
            or (profile.get('areaIntegrity') or {}).get('status') == 'unresolved'
            or any(issue.get('field') == 'floorAreaRatio' for issue in profile.get('fieldIssues', []))):
        return None
    try:
        doc = _load(ARCHIVE, stamp(ARCHIVE))
        row = doc.get('records', {}).get(str(entity['apartmentId']))
        if (not row or row['identity'] != binding(entity) or row['reason'] != reason
                or not all(fresh(doc[k], day) for k in ('registerDate', 'rebDate', 'published'))
                or not row['registerIds'] or not row['binding']
                or not consistent(row['areas']) or not matches_source(entity, day, row['binding'])):
            return None
        label = LABELS[row['method']]
        if row['method'] == 'permit':
            d = row['permitDate']
            label = f"{d[:4]}년 {d[4:6]}월 {row['kind']} 사용승인·현행 대장 대조"
        return _fact(row['areas'][5], HUB, label, doc['registerDate'], 'whole_registered_site',
                     buildingCoverageRatio=round(row['areas'][2], 4), affectsScore=False,
                     verification=row['method'], registerIds=row['registerIds'],
                     sourceUrls=[HUB, REB], scopeNote=label + ' · 단지 전체 기준이에요.')
    except (OSError, EOFError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return None
