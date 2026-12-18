"""Parcel evidence shared by renewal-only, full reports and map analysis."""
import logging
import re
from functools import lru_cache
from pathlib import Path
from time import monotonic

import redevelopment_planning as planning
import shared_data


@lru_cache(maxsize=2)
def _source_ready(token, interval):
    return shared_data.status()['status'] == 'ready'


def for_apartment(entity, day):
    if entity.get('sectionIdentity') or entity.get('aggregate'):
        return {}
    try:
        path, token = planning._snapshot_key()
        snapshot = planning._read_snapshot(path, token)
        if not snapshot or (snapshot.get('synthetic') and shared_data.mode() != 'isolated'):
            return {'status': 'not_collected'}
        record = snapshot['complexPlanningMatches'].get(str(entity['apartmentId']))
        if not record or record['identity'] != planning.identity(entity):
            return {}
        stale = (shared_data.read_only() and Path(path).name == planning.FILE
                 and not _source_ready(token, int(monotonic() // 10)))
        return from_snapshot(entity, day, snapshot, stale)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        logging.getLogger(__name__).warning('Planning boundary lookup failed', exc_info=True)
        return {'status': 'error'}


def from_snapshot(entity, day, snapshot, stale=False):
    plan = planning.evaluate(entity, None, snapshot, day=day,
                             data_status='stale' if stale else 'ready')['planning']
    areas = []
    for match in plan['matchedAreas']:
        if (match['matchStatus'] not in ('confirmed', 'needs_review')
                or match.get('intersectionRatio') != 1
                or match['matchMethod'] not in ('polygon', 'parcel_union')
                or match['areaStatus'] not in ('unknown', 'designated')
                or not planning.official_url(match.get('geometrySourceUrl'))):
            continue
        source = snapshot['planningDocuments'].get((match.get('parcelScopeBasis') or {}).get('documentId'))
        verified = (match['matchStatus'] == 'confirmed' and match['areaStatus'] == 'designated'
                    and source and source['reviewStatus'] == 'verified'
                    and planning.official_url(source['sourceUrl'])
                    and planning.in_effect(source, day, 'effectiveFrom', 'effectiveTo', require_start=True))
        if any(day - planning.date(value) > planning.BOUNDARY_MAX_AGE
               for value in (match['geometryAsOf'], plan['boundaryAsOf'])):
            stale = True
        areas.append(dict(id=match['areaId'], name=match['name'], type=match['type'],
                          scope=match['boundaryScope'], verified=bool(verified),
                          url=source['sourceUrl'] if verified else match['geometrySourceUrl'],
                          date=source['announcedAt'] if verified else match['geometryAsOf']))
    status = 'stale' if stale else plan['dataStatus']
    out = dict(status=status, areas=areas, version=plan['sourceVersion'])
    if status == 'ready' and not plan.get('multipleSpecialAreas'):
        if plan.get('project'):
            out['project'] = plan['project']
        # Only share membership across documented parcels of the same *small*
        # planning block. A broader district plan cannot link multiple projects.
        for area in areas:
            if area['verified'] and area['type'] == 'special_planning_zone':
                group = snapshot['planningAreas'][area['id']]
                out['groupParcels'] = list(group.get('documentedWholeParcels', {}))
    return out


def joint_project(evidence, row, entity):
    if not evidence.get('groupParcels') or row.get('projectType') != 'reconstruction':
        return False
    numbers = re.findall(r'\d+', row['name'])
    if len(numbers) < 2 or not re.search(r'\d\s*[,·ㆍ]\s*\d', row['name']):
        return False
    block = next(a for a in evidence['areas'] if a['verified'] and a['type'] == 'special_planning_zone')
    if numbers != re.findall(r'\d+', block['name']) or row.get('legalDong') != entity.get('legalDong'):
        return False
    def lot(pnu):
        return str(int(pnu[11:15])) + (f'-{int(pnu[15:])}' if int(pnu[15:]) else '')
    parcels = [pnu for pnu in evidence['groupParcels'] if re.fullmatch(r'\d{10}1\d{8}', pnu)]
    return (len({pnu[:10] for pnu in parcels}) == 1
            and {row.get('jibun'), entity.get('jibun')} <= {lot(pnu) for pnu in parcels})


def designation(evidence, apartment_id):
    project = evidence.get('project') or {}
    if '재건축' not in project.get('projectName', ''):
        return None
    for source in project['sources']:
        title = re.sub(r'\s+', '', source['title'])
        if (not source.get('verified') or not planning.official_url(source['url'])
                or '정비구역' not in title or '사업시행자지정' not in title
                or re.search('해제|취소|예정|공람|제안|지정안', title)):
            continue
        return dict(id=project['projectId'], name=project['projectName'], projectTypeLabel='재건축',
                    projectType='reconstruction', sourceId='verified-project-membership',
                    sourcePriority=75, matchedSubjectApartmentId=apartment_id,
                    matchMethod='verified_planning_membership', sourceUrl=source['url'],
                    sourceDate=source['announcedAt'], checkedAt=source['verifiedAt'],
                    stageLabel='사업시행자지정', stageAsOf=source['effectiveFrom'],
                    stageHistory=[*(project.get('stageHistory') or []),
                                  dict(stageLabel='정비구역 지정', date=source['announcedAt'],
                                       sourceUrl=source['url'])])
    return None
