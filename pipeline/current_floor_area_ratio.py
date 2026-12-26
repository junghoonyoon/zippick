"""Official existing floor-area ratios and the scope each source describes."""
import json
from functools import lru_cache
from pathlib import Path

from redevelopment_planning import identity, official_url
from renewal_regulatory_assessment import fresh, number


NOTICES = Path(__file__).resolve().parents[1] / 'data' / 'official_current_floor_area_ratios.json'


@lru_cache(maxsize=1)
def _notices():
    return json.loads(NOTICES.read_text(encoding='utf-8'))


def _fact(value, source_url, label, as_of, scope, **details):
    return {'status': 'confirmed', 'value': round(value, 4), 'sourceUrl': source_url,
            'sourceLabel': label, 'asOf': as_of, 'scope': scope, **details}


def _register(profile, day):
    from building_register_crosscheck import resolved

    scope_review = profile.get('floorAreaScopeReview') or {}
    if (profile.get('scope') != 'whole_registered_site'
            or (profile.get('householdScopeDiffers') and scope_review.get('status') != 'confirmed')
            or profile.get('status') not in ('ready', 'partial')
            or not official_url(profile.get('sourceUrl')) or not fresh(profile.get('fetchedAt'), day)):
        return None
    for issue in profile.get('fieldIssues', []):
        if issue.get('field') == 'floorAreaRatio' and not resolved(issue):
            return {'status': 'unconfirmed', 'reason': 'register_conflict'}
    value = number(profile.get('floorAreaRatio'))
    coverage = number(profile.get('buildingCoverageRatio'))
    floors = number(profile.get('maxFloors')) if profile.get('floorScope') == 'all_residential_buildings' else None
    if value and (value > 10000 or floors and coverage and value > coverage * (floors + 1)):
        return {'status': 'unconfirmed', 'reason': 'register_conflict'}
    label = '단지 전체 건축물대장'
    if not value:
        from reconstruction_gap_evidence import scoped_register_far

        calculated = scoped_register_far(profile, day)
        if not calculated:
            return None
        value = calculated['value']
        label = '단지 전체 건축물대장 면적으로 계산'
    return _fact(value, profile['sourceUrl'], label, profile['fetchedAt'][:10], 'whole_registered_site')


def resolve(entity, model, day):
    from current_far_display import lookup

    fact = _official_fact(entity, model, day)
    if fact['status'] == 'unconfirmed':
        if fact.get('reason') == 'register_title_area_disagrees':
            from current_far_display import _display

            profile = model['profile']
            proof = profile['floorAreaScopeReview']
            if fresh(profile.get('fetchedAt'), day):
                evidence = _display(proof['registerFar'], 'reference', '건축물대장',
                                    [profile['sourceUrl'], proof['sourceUrl']], profile['fetchedAt'],
                                    '총괄대장에 적힌 값이에요. 동별 대장의 면적과 차이가 있어요.')
                if evidence:
                    return {**fact, 'displayEvidence': evidence}
        import verified_site_ratios

        site = verified_site_ratios.lookup(entity, model, fact.get('reason'), day)
        if site:
            return site
        evidence = lookup(entity, model, fact.get('reason'), day)
        if not evidence:
            import site_far_evidence
            evidence = site_far_evidence.lookup(entity, model, fact.get('reason'), day)
        if not (model.get('statutoryAssessment') or {}).get('sharedSite'):
            import private_ratio_reference as refs
            if not evidence or (evidence.get('kind') == 'reference' and refs.provider(evidence.get('sourceUrl'))):
                private = refs.reference(entity, model, day, 'far', fact)
                if not evidence or private and private['sourceLabel'] == '호갱노노':
                    evidence = private
            saved = refs.saved_web_far(entity, model, day)
            if evidence and saved:
                fact['savedWebEvidence'] = saved
            elif saved:
                evidence = saved
        if evidence:
            fact['displayEvidence'] = evidence
    return fact


def _official_fact(entity, model, day):
    if (not entity.get('apartmentId') or entity.get('aggregate') or entity.get('sectionIdentity')
            or not all(entity.get(field) for field in ('province', 'district', 'legalDong', 'jibun'))
            or identity(model.get('identity') or {}) != identity(entity)):
        return {'status': 'unconfirmed', 'reason': 'identity_unverified'}

    notice = _notices().get(str(entity['apartmentId'])) or {}
    if (notice.get('identity') == identity(entity) and official_url(notice.get('sourceUrl'))
            and notice.get('asOf', '9999') <= day.isoformat() and number(notice.get('value'))):
        return _fact(notice['value'], notice['sourceUrl'], notice['sourceLabel'], notice['asOf'],
                     notice['scope'], scopeNote=notice['scopeNote'])

    plan = model.get('projectPlan') or {}
    project_far = number(plan.get('existingFloorAreaRatio'))
    plan_matches = (plan.get('status') == 'ready' and str(plan.get('apartmentId')) == str(entity['apartmentId'])
                    and plan.get('identityMatch') == 'district_dong_parcel_and_name'
                    and plan.get('subjectHouseholdsMatch') is True and official_url(plan.get('sourceUrl')))
    register = model.get('profile') or {}
    if model.get('status') not in ('loading', 'stale', 'connection_error', 'invalid_source', 'access_denied'):
        registered = _register(register, day)
        if registered:
            if (registered['status'] == 'confirmed' and plan_matches and project_far
                    and abs(registered['value'] - project_far) > 1):
                return {'status': 'unconfirmed', 'reason': 'official_sources_disagree'}
            return registered
    if plan_matches and project_far:
        return _fact(project_far, plan['sourceUrl'], plan.get('sourceLabel') or '지자체 정비사업 자료',
                     plan.get('sourceDate'), 'official_project_area')

    if (model.get('status') not in ('stale', 'connection_error', 'invalid_source', 'access_denied')
            and (register.get('floorAreaScopeReview') or {}).get('status') == 'reference'):
        return {'status': 'unconfirmed', 'reason': 'register_title_area_disagrees'}

    from apartment_reconstruction import parcel
    from building_register_identity import pnu_variants
    from reconstruction_gap_evidence import mixed_density_archive

    if model.get('status') not in ('stale', 'connection_error', 'invalid_source', 'access_denied'):
        for pnu in pnu_variants(entity, parcel(entity), day=day):
            archive = mixed_density_archive(entity, pnu, day)
            if archive and archive['quality'] == 'reference':
                source = archive['sources'][0]
                return _fact(archive['value'], source['url'], source['label'], None, 'whole_registered_site')

    status = model.get('status')
    if status == 'loading':
        return {'status': 'loading'}
    if status in ('connection_error', 'invalid_source', 'access_denied'):
        return {'status': 'unconfirmed', 'reason': status}
    if status == 'stale':
        return {'status': 'unconfirmed', 'reason': 'stale'}
    return {'status': 'unconfirmed', 'reason': 'official_value_missing' if status in ('ready', 'partial') else status}


def with_scoped_evidence(fact, assessment):
    """Use a confirmed project or shared-site baseline with its own scope label."""
    if fact['status'] != 'unconfirmed':
        return fact
    source = assessment.get('currentFarSource') or {}
    value = number(assessment.get('currentFar'))
    if not value or not official_url(source.get('sourceUrl')):
        shared = assessment.get('sharedSite') or {}
        if reference := shared.get('farReference'):
            return {**fact, 'displayEvidence': reference}
        return fact
    if assessment.get('scope') == 'project_only' and source.get('currentFar') == value:
        return _fact(value, source['sourceUrl'], source.get('sourceLabel') or '공식 정비사업 자료', None, 'official_project_area',
                     scopeNote='사업 구역 전체의 기존 용적률이에요.')
    if assessment.get('scope') == 'shared_registered_site' and assessment.get('sharedSite'):
        return _fact(value, source['sourceUrl'], source.get('sourceLabel') or '공동 대지 건축물대장', None, 'shared_registered_site',
                     scopeNote='여러 단지가 함께 쓰는 대지의 용적률이에요.')
    return fact
