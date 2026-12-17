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
                or not consistent(row['areas']) or source_digest(entity, day) != row['binding']):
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
