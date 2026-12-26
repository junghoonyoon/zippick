"""Display-only FAR evidence, kept outside the confirmed comparison and scoring fields."""
import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import apartment_identity
import building_register_identity
import building_register_single_site as titles
import renewal_ratio_supplement
from redevelopment_planning import identity, official_url
from renewal_regulatory_assessment import fresh, number, recover_missing_ratios, stamp

REFERENCES = Path(__file__).resolve().parents[1] / 'data' / 'current_far_references.json'


@lru_cache(maxsize=2)
def _references(version):
    try:
        return json.loads(REFERENCES.read_text())
    except (OSError, ValueError):
        return {}


def revision():
    import site_far_evidence
    import private_ratio_reference
    return (private_ratio_reference.revision(), stamp(Path(__file__)), stamp(REFERENCES), renewal_ratio_supplement.revision(),
            site_far_evidence.revision())


def _display(value, kind, label, urls, checked, note, **details):
    if not number(value) or not 10 <= value <= 1800:
        return None
    return dict(value=round(value, 2), kind=kind, sourceLabel=label, sourceUrl=urls[0],
                sourceUrls=urls, asOf=checked[:10], scopeNote=note, affectsScore=False, **details)


def _same_lot_titles(entity, parcel, snapshot, reference, day):
    """Use one land denominator only. Include ancillary titles once, never sum percentages."""
    rows = snapshot['records']
    lot = snapshot['parcel']
    land = titles._single_parcel_land(entity, parcel, reference, day)
    if not land or any(not isinstance(r, dict) for r in rows):
        return None
    ids = {str(r.get('mgmBldrgstPk') or '') for r in rows}
    if '' in ids or len(ids) != len(rows):
        return None
    households = titles._number(entity.get('households'))
    if not households:
        return None
    total = units = 0
    for row in rows:
        if (str(row.get('regstrKindCd')) not in ('2', '3') or row.get('mainPurpsCdNm') != '공동주택'
                or str(row.get('mainAtchGbCd')) not in ('0', '1') or not titles._zero(row.get('bylotCnt'))
                or any(str(row.get(k, '')).zfill(len(v)) != v for k, v in lot.items())
                or apartment_identity.phase_conflicts(entity.get('name'), row.get('bldNm'))):
            return None
        recorded = titles._number(row.get('platArea'))
        if recorded and abs(recorded - land) > 0.1:
            return None
        area = titles._number(row.get('vlRatEstmTotArea'))
        count = titles._number(row.get('hhldCnt'))
        value = titles._number(row.get('vlRat'))
        if not count and not titles._zero(row.get('hhldCnt')):
            return None
        if not area:
            if count or value or not titles._zero(row.get('vlRatEstmTotArea')) or not titles._zero(row.get('grndFlrCnt')):
                return None
            continue
        if value and abs(value - area * 100 / land) > 1:
            return None
        units += count or 0
        total += area
    if units != households:
        return None
    return _display(total * 100 / land, 'estimated', '동별 표제부·토지이음',
                    [snapshot['sourceUrl'], reference['sourceUrl']], min(snapshot['fetchedAt'], reference['checkedAt']),
                    '같은 필지의 동별 용적률 산정 연면적을 합쳐 토지 면적으로 나눴어요.',
                    numeratorAreaSqm=round(total, 4), landAreaSqm=land, registerIds=sorted(ids))


def _title_evidence(entity, parcel, day, reference):
    """The title may report a building ratio even when the full parcel set is unknown."""
    try:
        entry = titles.entry_for(entity) or {}
    except (ValueError, OSError, TypeError):
        return None
    snapshot = entry.get('snapshot') or {}
    rows = snapshot.get('records') or []
    stored = entry.get('identity') or {}
    lot = snapshot.get('parcel')
    if (entry.get('status') != 'ok' or entry.get('lastError')
            or identity(stored) != identity(entity) or stored.get('cortarNo') != entity.get('cortarNo')
            or snapshot.get('recordType') not in (None, 'title')
            or not official_url(snapshot.get('sourceUrl')) or not fresh(snapshot.get('fetchedAt'), day)
            or snapshot.get('referenceMonth') and not fresh(str(snapshot['referenceMonth']) + '-01', day)
            or lot not in building_register_identity.variants(entity, parcel, day=day)
            or not isinstance(rows, list) or not rows or snapshot.get('totalCount') != len(rows)):
        return None
    if len(rows) > 1:
        published = _supplement(entity, parcel, day)
        if published and published['kind'] == 'reference':
            return published
        return _same_lot_titles(entity, parcel, snapshot, reference, day)
    row = rows[0]
    households = titles._number(entity.get('households'))
    if (not isinstance(row, dict) or not row.get('mgmBldrgstPk') or not households
            or titles._number(row.get('hhldCnt')) != households
            or str(row.get('regstrKindCd')) not in ('2', '3') or str(row.get('mainAtchGbCd')) != '0'
            or row.get('mainPurpsCdNm') != '공동주택'
            or any(str(row.get(k, '')).zfill(len(v)) != v for k, v in lot.items())
            or apartment_identity.phase_conflicts(entity.get('name'), row.get('bldNm'))):
        return None
    far, area, land, coverage, floors = [titles._number(row.get(k)) for k in
        ('vlRat', 'vlRatEstmTotArea', 'platArea', 'bcRat', 'grndFlrCnt')]
    if far and ((land and area and abs(far - area * 100 / land) > 1)
                or (coverage and floors and far > coverage * (floors + 1))):
        return None
    source = [snapshot['sourceUrl']]
    checked = snapshot['fetchedAt']
    details = dict(registerId=str(row['mgmBldrgstPk']), scope='registered_building')
    if far:
        if not land or not area:
            other = _supplement(entity, parcel, day)
            if other and other['kind'] == 'reference' and abs(other['value'] - far) > 1:
                return None
        return _display(far, 'reference', '건축물대장 표제부', source, checked,
                        '세대수가 일치하는 건물의 수치예요. 단지 전체 대지 범위는 확인되지 않았어요.', **details)
    if not area or not titles._main_residential_title(row, lot):
        return None
    if not land:
        land = titles._single_parcel_land(entity, parcel, reference, day)
        if not land:
            return None
        source.append(reference['sourceUrl'])
        checked = min(checked, reference['checkedAt'])
    return _display(area * 100 / land, 'estimated', '표제부 면적 계산' if len(source) == 1 else '표제부·토지이음',
                    source, checked, '용적률 산정 연면적을 대지면적으로 나눠 추정했어요.',
                    numeratorAreaSqm=area, landAreaSqm=land, **details)


def _supplement(entity, parcel, day):
    row = renewal_ratio_supplement.for_entity(entity).get('floorAreaRatio') or {}
    if not fresh(row.get('checkedAt'), day) or not isinstance(row.get('estimated'), bool):
        return None
    urls = row.get('sourceUrls')
    if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
        return None
    # Only site-specific estimates with a cadastral link or a documented permit.
    # Exclude neighbours, GIS footprints, inferred floor counts and anonymous estimates.
    government = [u for u in urls if official_url(u)]
    kb = [u for u in urls if re.fullmatch(r'https://(?:www\.)?kbland\.kr/(?:se/)?c/\d+/?', u)]
    if row['estimated']:
        if (len(government) != len(urls) or len(urls) < 2
                or row.get('method') not in ('공개 건물 면적과 대지면적으로 계산', '건축물대장과 공적 면적 자료',
                                             '대장 면적 ÷ 동일 단독 필지 지적면적', '주택인허가 대지·동별 면적 계산')):
            return None
        lots = building_register_identity.pnu_variants(entity, parcel, day=day)
        land = [u for u in urls if urlsplit(u).hostname == 'www.eum.go.kr']
        permit = all(u.startswith('https://www.hub.go.kr/portal/opn/tyb/') for u in urls)
        if not permit and (len(land) != 1 or parse_qs(urlsplit(land[0]).query).get('pnu') not in [[p] for p in lots]
                           or not any(urlsplit(u).hostname in ('www.hub.go.kr', 'www.data.go.kr') for u in urls)):
            return None
        return _display(row.get('value'), 'estimated', '인허가 면적' if permit else '건축물 면적·토지이음',
                        urls, row['checkedAt'], '공개 면적으로 추정했어요. 실제 대지 범위와 다를 수 있어요.')
    if kb:
        return _display(row.get('value'), 'reference', 'KB부동산', kb, row['checkedAt'],
                        '민간 단지 정보에 기재된 수치예요.')
    if not government:
        return None
    host = urlsplit(government[0]).hostname
    label = {'www.hub.go.kr': '건축HUB', 'openab.seoul.go.kr': '서울시 건축물 정보',
             'www.data.go.kr': '공공데이터포털', 'www.songpa.go.kr': '송파구'}.get(host)
    if not label:
        return None
    if '인허가' in str(row.get('method')):
        label += ' 인허가 자료'
    return _display(row.get('value'), 'reference', label, government, row['checkedAt'],
                    '수집 자료에 기재된 값이에요. 단지 전체와 범위가 다를 수 있어요.')


def lookup(entity, model, reason, day):
    from apartment_reconstruction import parcel

    lot = parcel(entity)
    if (reason not in ('identity_unverified', 'no_records', 'official_value_missing', 'reference_partial', 'not_collected')
            or not lot or not all(identity(entity).values()) or not entity.get('name')
            or model.get('status') in ('stale', 'loading', 'invalid_source', 'connection_error', 'access_denied')
            or identity(model.get('identity') or {}) != identity(entity)):
        return None
    profile = model.get('profile') or {}
    if (profile.get('areaIntegrity') or {}).get('status') == 'unresolved' or any(
            issue.get('field') == 'floorAreaRatio' for issue in profile.get('fieldIssues', [])):
        return None
    if profile.get('householdScopeDiffers') or reason == 'reference_partial':
        if (profile.get('householdScopeDiffers') and profile.get('scope') == 'whole_registered_site'
                and official_url(profile.get('sourceUrl')) and fresh(profile.get('fetchedAt'), day)
                and number(profile.get('households')) and number(entity.get('households'))):
            return _display(profile.get('floorAreaRatio'), 'reference', '세대수가 다른 대장',
                            [profile['sourceUrl']], profile['fetchedAt'],
                            f"대장은 {profile['households']:,.0f}세대, 단지 목록은 {entity['households']:,}세대예요.",
                            scope='different_households')
        return None
    curated = _references(stamp(REFERENCES)).get(str(entity['apartmentId'])) or {}
    if (curated.get('identity') == identity(entity) and curated.get('name') == entity['name']
            and curated.get('households') == entity.get('households') and fresh(curated.get('asOf'), day)
            and re.fullmatch(r'https://kbland\.kr/se/c/\d+', curated.get('sourceUrl') or '')):
        return _display(curated['value'], 'reference', 'KB부동산', [curated['sourceUrl']], curated['asOf'],
                        '주소와 세대수를 대조한 민간 단지 정보예요.')
    ref = model.get('planningReference') or {}
    if (model.get('planningReferenceStatus') == 'stale' or model.get('planningSourceStatus') in ('stale', 'connection_error', 'identity_unverified')
            or not fresh(ref.get('checkedAt'), day) or not official_url(ref.get('sourceUrl'))
            or not titles._single_parcel_land(entity, lot, ref, day)):
        ref = {}
    if reason == 'no_records':
        title = _title_evidence(entity, lot, day, ref)
        if title:
            return title
    if reason == 'official_value_missing':
        ratio = recover_missing_ratios(entity, model, ref, day).get('floorAreaRatio')
        if ratio:
            return _display(ratio['value'], 'estimated', '대장·토지이음' if len(ratio['sourceUrls']) > 1 else '대장 면적 계산',
                            ratio['sourceUrls'], min(profile['fetchedAt'], ref.get('checkedAt') or profile['fetchedAt']), '용적률 산정 연면적과 대지면적으로 추정했어요.',
                            numeratorAreaSqm=ratio['numeratorAreaSqm'], landAreaSqm=ratio['landAreaSqm'])
    evidence = _supplement(entity, lot, day)
    if not evidence and reason in ('official_value_missing', 'identity_unverified'):
        from reconstruction_gap_evidence import CATALOGUE_PATH, _catalogue_indexes

        lots = building_register_identity.pnu_variants(entity, lot, day=day)
        shared_lots = _catalogue_indexes(stamp(CATALOGUE_PATH))[1]
        if lots and not any(pnu in shared_lots for pnu in lots):
            if title := _title_evidence(entity, lot, day, ref):
                return title
    if not evidence:
        return None
    if reason == 'no_records':
        try:
            entry = titles.entry_for(entity) or {}
        except (ValueError, OSError, TypeError):
            return None
        rows = (entry.get('snapshot') or {}).get('records') or []
        if len(rows) == 1 and isinstance(rows[0], dict):
            raw = rows[0]
            far = titles._number(raw.get('vlRat'))
            land = titles._number(raw.get('platArea'))
            area = titles._number(raw.get('vlRatEstmTotArea'))
            if (far and (abs(far - evidence['value']) > 1 or land and area and abs(area * 100 / land - far) > 1)
                    or apartment_identity.phase_conflicts(entity.get('name'), raw.get('bldNm'))):
                return None
            if raw.get('mainPurpsCdNm') != '공동주택' or titles._number(raw.get('hhldCnt')) != titles._number(entity.get('households')):
                evidence.update(scope='registered_building', scopeNote='해당 건물의 참고값이에요. 주거 세대와 범위가 다를 수 있어요.')
    return evidence
