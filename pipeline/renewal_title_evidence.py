"""Bound building comparisons only. These never confer site or project ratings."""
from collections import Counter
from functools import lru_cache
import gzip
import json
from pathlib import Path

import apartment_identity
import building_register_identity as ids
import building_register_single_site as titles
from redevelopment_planning import identity, official_url
from renewal_regulatory_assessment import fresh
from building_register_single_site import _number as number
from verified_site_ratios import REB, digest

FILE = Path(__file__).resolve().parents[1] / "data" / "renewal_title_directory.json.gz"


def build(source):
    """Index the official apartment basic-information extract used by build_verified_site_ratios."""
    rows = json.loads(Path(source).read_text())
    counts = Counter(r['주소'] for entries in rows.values() for r in entries)
    records = {}
    for key, entries in rows.items():
        if len(entries) != 1:
            continue
        r = entries[0]
        lot = r['필지고유번호']
        if key != r['단지고유번호'] or counts[r["주소"]] != 1 or not lot:
            continue
        records[key] = [lot, r['주소'], r['동수'], r['세대수'], r['사용승인일']]
    with gzip.open(FILE, 'wt', encoding='utf8') as stream:
        json.dump(dict(source=REB, asOf='2026-08-31', records=records, checksum=digest(records)),
                  stream, ensure_ascii=False, sort_keys=True)


@lru_cache(maxsize=1)
def directory():
    with gzip.open(FILE, 'rt', encoding='utf8') as stream:
        data = json.load(stream)
    if data['source'] != REB or digest(data['records']) != data['checksum']:
        raise ValueError('invalid REB directory')
    return data


def lookup(entity, model, assessment, day):
    from apartment_reconstruction import parcel
    fact = model.get('currentFloorAreaRatio') or {}
    plan = (model.get('redevelopmentPlanning') or {}).get('planning') or {}
    if (model.get('status') not in ('no_records', 'partial', 'reference_partial', 'identity_unverified')
            or fact.get('status') != 'unconfirmed' or fact.get('reason') == 'official_sources_disagree'
            or model.get('planningReferenceStatus') == 'stale'
            or (plan and (plan.get('dataStatus') != 'ready' or plan.get('status') == 'conflict' or plan.get('conflicts')))
            or assessment.get('reasonCode') not in ('verified_current_far_missing', 'building_source_unavailable')
            or len(assessment.get('zones') or []) != 1 or assessment.get('sharedSite')
            or entity.get('aggregate') or entity.get('sectionIdentity')
            or identity(model.get('identity') or {}) != identity(entity)):
        return None
    try:
        db = directory()
        basic = db['records'].get(str(entity.get('apartmentId')))
        if not basic or not fresh(db['asOf'], day):
            return None
        entry = titles.entry_for(entity) or {}
        lot = parcel(entity)
        if not lot:
            return None
        return _check(entity, model, basic, entry, lot, day)
    except (KeyError, ValueError, OSError, TypeError, AttributeError, EOFError):
        return None


def _check(entity, model, basic, entry, lot, day):
    pnu, address, blocks, homes, approval = basic
    snap = entry.get('snapshot') or {}
    rows = snap.get('records') or []
    stored = entry.get('identity') or {}
    land_key = snap.get('parcel')
    # Some REB records store only the main lot in the PNU. Require the
    # exact sub-lot in both the unique address and the official title.
    variants = ids.pnu_variants(entity, lot, day=day)
    match = pnu in variants or (address.endswith(" " + str(entity.get("jibun")))
        and any(pnu == key[:15] + '0000' and key[15:] != '0000' for key in variants))
    if (not rows or entry.get('status') != 'ok' or entry.get('lastError')
            or identity(stored) != identity(entity) or stored.get('cortarNo') != entity.get('cortarNo')
            or not address or address != entity.get('address') or not approval or approval != entity.get('approvedAt')
            or not number(homes) or number(homes) != number(entity.get('households'))
            or not number(blocks) or not match
            or land_key not in ids.variants(entity, lot, day=day)
            or snap.get('recordType') != 'title' or not official_url(snap.get('sourceUrl'))
            or len(rows) != snap.get('totalCount') or not fresh(snap.get('fetchedAt'), day)
            or snap.get('referenceMonth') and not fresh(snap['referenceMonth']+'-01', day)):
        return None
    keys = {str(r.get('mgmBldrgstPk') or '') for r in rows}
    if '' in keys or len(keys) != len(rows):
        return None
    if any(str(r.get('regstrKindCd')) not in ('2', '3')
           or any(str(r.get(k, '')).zfill(len(v)) != v for k, v in land_key.items())
           or apartment_identity.phase_conflicts(entity.get('name'), r.get('bldNm')) for r in rows):
        return None
    main = [r for r in rows if str(r.get('mainAtchGbCd')) == '0' and number(r.get('hhldCnt'))]
    if len(main) != number(blocks) or any(r.get('useAprDay') != approval.replace('-', '') for r in main):
        return None
    ref = model.get('planningReference') or {}
    sources = [dict(label='건축물대장 표제부', url=snap['sourceUrl']), dict(label='한국부동산원 단지 정보', url=REB)]
    if len(rows) == 1:
        row = rows[0]
        if (not number(row.get('hhldCnt')) or number(row.get('hhldCnt')) < number(homes)
                or not any(use in str(row.get('etcPurps')) + str(row.get('mainPurpsCdNm'))
                           for use in ('아파트', '공동주택', '도시형생활주택'))):
            return None
        land, area, value = (number(row.get(k)) for k in ('platArea','vlRatEstmTotArea','vlRat'))
        if land and area and value and abs(100 * area / land - value) > 1:
            return None
        if not value and not land and area and titles._zero(row.get('bylotCnt')) and titles._zero(row.get('atchBldCnt')) and number(row['hhldCnt']) == number(homes):
            land = titles._single_parcel_land(entity, lot, ref, day)
            if land:
                sources.append(dict(label='토지이음 필지 면적', url=ref['sourceUrl']))
        if not value:
            value = 100 * area / land if land and area else None
        if not value:
            return None
        label = '건물 전체 용적률'
        note = '주소와 사용승인일이 같은 한 동의 전체 수치예요. 아파트 외 시설도 포함될 수 있어요.'
        if len(sources) == 3:
            label = '필지 면적 기준 추정 용적률'
            note = '한 동의 용적률 산정 연면적을 토지이음에서 확인한 필지 면적으로 나눴어요.'
        elif number(row['hhldCnt']) != number(homes):
            note = '대장과 단지의 세대수가 달라요. 아파트 외 시설을 포함할 수 있는 건물 전체 수치예요.'
    else:
        land = titles._single_parcel_land(entity, lot, ref, day)
        def area_known(row):
            return number(row.get('vlRatEstmTotArea')) or (
                str(row.get('mainAtchGbCd')) == '1' and titles._zero(row.get('grndFlrCnt'))
                and titles._zero(row.get('vlRatEstmTotArea')) and number(row.get('ugrndFlrCnt')))
        if (not land or sum(number(r.get('hhldCnt')) for r in main) != number(homes)
                or any(not titles._zero(r.get('bylotCnt')) or not area_known(r)
                       or (number(r.get('platArea')) and abs(number(r['platArea'])-land) > .1)
                       or str(r.get('mainAtchGbCd')) not in ('0','1') for r in rows)):
            return None
        value = 100 * sum(float(r['vlRatEstmTotArea']) for r in rows) / land
        sources.append(dict(label='토지이음 필지 면적', url=ref['sourceUrl']))
        label = '동별 면적 기준 추정 용적률'
        note = '동 수와 세대수가 일치해 각 동의 용적률 산정 연면적을 합쳐 필지 면적으로 나눴어요.'
    existing = (model.get('currentFloorAreaRatio') or {}).get('displayEvidence') or {}
    if (model['currentFloorAreaRatio'].get('reason') == 'register_conflict'
            and (existing.get('scope') != 'independent_areas' or not number(existing.get('value'))
                 or abs(value - number(existing['value'])) > .01)):
        return None
    if existing.get('scope') == 'different_households' and len(rows) > 1:
        return None
    if not 10 <= value <= 1800 or (number(existing.get('value')) and abs(value-number(existing['value']))>1):
        return None
    value = round(value, 2)
    return dict(low=value, high=value, value=value, label=label, note=note, quality='reference',
                sources=sources, displayOnly=True, registerIds=sorted(keys), asOf=snap['fetchedAt'][:10])


if __name__ == '__main__':
    import sys
    build(sys.argv[1])
