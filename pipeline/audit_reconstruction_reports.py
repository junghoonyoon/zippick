"""Inspect every catalogue apartment against one immutable shared snapshot."""
import argparse
from collections import Counter, defaultdict
import datetime as dt
import hashlib
import json
from pathlib import Path
import time


def inspect(entity, include_render=False):
    import apartment_reconstruction as r
    model = r.analyze(entity)
    assessment = model['feasibility']
    rating = assessment.get('rating') or {}
    errors = []
    compared = assessment['status'] in ('assessed', 'conditional')
    if compared:
        comparison = assessment.get('comparison') or {}
        current, target = comparison.get('currentFloorAreaRatio'), comparison.get('referenceFloorAreaRatio')
        if not r.number(current) or not r.number(target):
            errors.append('comparison_without_values')
        else:
            gap = target - current
            direction = 'unfavorable' if gap <= 0 else 'limited' if gap / target <= r.LIMITED_HEADROOM_RATIO else 'favorable'
            if assessment['direction'] != direction:
                errors.append('wrong_direction')
            if comparison.get('siteScopeVerified') and rating.get('points') != {'favorable': 5, 'limited': 3, 'unfavorable': 1}[direction]:
                errors.append('wrong_rating')
        if not comparison.get('siteScopeVerified') and comparison.get('differencePp') is not None:
            errors.append('unverified_site_gap')
    elif rating.get('points') is not None:
        errors.append('score_without_evidence')
    relief = model.get('reliefReview') or {}
    import reconstruction_relief as policy
    review_rows = relief.get('rows') or []
    if {row.get('scheme') for row in review_rows} != set(policy.SOURCES) or len(review_rows) != len(policy.SOURCES):
        errors.append('missing_relief_review')
    if rating and (assessment.get('basisKind') not in ('verified_relief', 'approved_plan')
                   or not (assessment.get('comparison') or {}).get('siteScopeVerified')):
        errors.append('unverified_ceiling_scored')
    for row in review_rows:
        if row.get('status') == 'applied' and not row.get('decision'):
            errors.append('relief_without_decision')
    ai = model.get('aiReview') or {}
    ai_rows = ai.get('rows') or []
    if ai.get('version') != 'reconstruction-ai-v2' or {row.get('scheme') for row in ai_rows} != set(policy.SOURCES)|{'remodeling'}:
        errors.append('missing_ai_review')
    if [op.get('type') for op in ai.get('opinions',[])] != ['reconstruction','remodeling']:
        errors.append('missing_separate_project_opinions')
    if ai.get('approvalProbability') is not None or ai.get('affectsScore') is not False:
        errors.append('ai_as_approval_probability_or_score')
    preference=ai.get('comparison') or {}
    if preference.get('version')!='renewal-comparison-v3':
        errors.append('missing_method_comparison')
    if preference.get('status') in ('pending','error'):
        errors.append('unfinished_capacity_comparison')
    if preference.get('status')=='ready':
        if preference.get('method')=='typesafe_jev':
            if not preference.get('evidence') or preference.get('basisCode') not in ('reconstruction','remodeling','defer'):
                errors.append('capacity_judgment_without_evidence')
        elif preference.get('method')!='evidence_gate' or preference.get('basisCode') not in ('missing_comparative_evidence','young_building'):
            errors.append('unsupported_capacity_gate')
        if preference.get('preferredMethod') not in (None,'reconstruction','remodeling'):
            errors.append('capacity_judgment_as_route_superiority')
    if preference.get('affectsScore') is not False or preference.get('approvalProbability') is not None:
        errors.append('preference_as_score_or_approval')
    import renewal_rating
    ai_rating=ai.get('rating') or {}
    if ai_rating.get('version')!=renewal_rating.VERSION:
        errors.append('missing_ai_rating')
    if ai_rating.get('status') in ('pending','error'):
        errors.append('unfinished_ai_rating')
    if ai_rating.get('approvalProbability') is not None or ai_rating.get('affectsOverallScore') is not False:
        errors.append('ai_rating_as_approval_or_overall_score')
    if ai_rating.get('status')=='ready':
        if not ai_rating.get('conclusionReasons'):
            errors.append('missing_concrete_conclusion_reasons')
        business=ai_rating.get('businessAssessment') or {}
        if business.get('status')!='not_assessed' or business.get('level') is not None:
            errors.append('unassessed_finances_given_a_grade')
        if any(word in ai_rating.get('headline','') for word in ('사업성은 보통','사업성은 좋아','사업성은 낮아','먼저 검토')):
            errors.append('unsupported_route_or_financial_grade')
        if business.get('includesConstructionCost') is not False:
            errors.append('business_level_without_cost_limitation')
        metrics=ai_rating.get('capacityMetrics')
        if metrics:
            expected_increase=round(100*(metrics['target']-metrics['current'])/metrics['current'],4)
            if metrics['increasePercentOfCurrent']!=expected_increase:
                errors.append('wrong_actual_floor_area_increase')
            if metrics['additionalSaleUnits'] is not None:
                errors.append('invented_additional_sale_units')
        zoning=ai_rating.get('zoningReview') or {}
        if zoning:
            if zoning.get('siteApproved') is not False or zoning.get('approvalProbability') is not None:
                errors.append('conditional_zone_as_approval')
            current=zoning.get('currentFloorAreaRatio');target=zoning.get('conditionalMaximumFar')
            if (zoning.get('mixedZones') or zoning.get('proposedZoningUnresolved')) and target is not None:
                errors.append('mixed_zone_given_one_ceiling')
            if current is not None and current!=(model.get('profile') or {}).get('floorAreaRatio'):
                errors.append('zoning_scenario_not_bound_to_actual_far')
            if current and target and zoning.get('hypotheticalDifferencePp')!=round(target-current,2):
                errors.append('wrong_zone_scenario_difference')
    if ai_rating.get('status') in ('ready','insufficient') and ai_rating.get('methods'):
        methods=ai_rating['methods']
        if {v.get('method') for v in methods}!={'reconstruction','remodeling'}:
            errors.append('missing_method_ratings')
        for method in methods:
            used=[d for d in method['dimensions'] if d['points'] is not None]
            coverage=sum(d['weight'] for d in used)
            expected=round(sum(d['points']*d['weight'] for d in used)/coverage,1) if coverage else None
            missing_core=[k for k in ('fit','improvement') if next(d for d in method['dimensions'] if d['key']==k)['points'] is None]
            cap=method.get('scoreCeiling')
            final=min(expected,cap) if expected is not None and cap is not None else expected
            if missing_core: final=None
            if abs(method['coverageWeight']-coverage)>.001 or method['weightedPoints']!=expected or method['points']!=final:
                errors.append('wrong_calibrated_rating')
            if method.get('missingCoreFactors')!=missing_core:
                errors.append('wrong_missing_core_factors')
            for dim in method['dimensions']:
                if dim['status']=='not_collected' and dim['points'] is not None:
                    errors.append('missing_factor_scored')
                if dim.get('scoreCeiling') is not None and dim['points']>dim['scoreCeiling']:
                    errors.append('dimension_exceeds_age_or_growth_cap')
            if method['method']=='remodeling' and method['points'] is not None:
                errors.append('remodeling_score_without_structural_extension_source')
        chosen=next((v for v in methods if v['method']==(ai.get('routeDecision') or {}).get('method')),None)
        expected_selected=(chosen or {}).get('points') if (ai.get('routeDecision') or {}).get('status')=='selected' else None
        if ai_rating['points']!=expected_selected: errors.append('wrong_selected_method_rating')
        if (ai_rating['points'] is None)!=(ai_rating['status']=='insufficient'):
            errors.append('wrong_rating_completion_state')
        if ai_rating.get('businessAssessment',{}).get('level') is not None:
            errors.append('calibrated_star_as_profit_grade')
    elif ai_rating.get('status')!='ready' and ai_rating.get('points') is not None:
        errors.append('score_without_valid_rating')
    if preference.get('status') in ('ready','not_required'):
        route=ai.get('routeDecision');possibility=ai.get('possibilityDecision')
        if not route or not possibility or route.get('stage')!=1 or possibility.get('stage')!=2:
            errors.append('missing_two_stage_decision')
        elif route!=preference.get('routeDecision') or route!=ai_rating.get('routeDecision') or possibility!=preference.get('possibilityDecision') or possibility!=ai_rating.get('possibilityDecision'):
            errors.append('two_stage_decision_not_shared')
        if ai_rating.get('headline')!=preference.get('headline'):
            errors.append('title_and_rating_not_shared')
        if '실제 사업성' in preference.get('headline',''):
            errors.append('unassessed_finances_in_title')
        if possibility and possibility.get('status')=='assessed':
            points=ai_rating.get('points')
            if points is None or possibility.get('points')!=points or possibility.get('method')!=route.get('method'):
                errors.append('possibility_score_not_selected_route')
            elif possibility.get('level')!=('high' if points>=3.5 else 'medium' if points>=2.5 else 'low'):
                errors.append('possibility_level_and_score_disagree')
        elif ai_rating.get('points') is not None:
            errors.append('unassessed_possibility_has_star')
    for row in ai_rows:
        scenario = row.get('scenario')
        if scenario:
            current = (model.get('profile') or {}).get('floorAreaRatio')
            if (row['status'] not in ('possible', 'tentative', 'limited') or scenario.get('kind') != 'hypothetical_only'
                    or scenario.get('siteScopeVerified') is not False or scenario.get('currentFloorAreaRatio') != current
                    or scenario.get('differencePp') != round(scenario['assumedFloorAreaRatio'] - current, 2)):
                errors.append('invalid_ai_scenario')
        if row['status'] == 'possible' and row.get('method') != 'typesafe_jev':
            errors.append('ai_judgment_without_jev')
    # Facts belong to the site; selecting a different home size cannot change them.
    for area in ('59', '84', '59'):
        if r.analyze({**entity, 'areaLabel': area}) != model:
            errors.append('area_changes_site_facts')
            break
    output={'apartmentId': entity['apartmentId'], 'name': entity['name'],
            'province': entity.get('province'), 'district': entity.get('district'),
            'legalDong': entity.get('legalDong'), 'jibun': entity.get('jibun'),
            'status': model['status'], 'assessment': assessment['status'],
            'direction': assessment['direction'], 'points': rating.get('points'),
            'basisKind': assessment.get('basisKind'), 'reason': assessment.get('reason'),
            'currentFloorAreaRatio': (model.get('profile') or {}).get('floorAreaRatio'),
            'aiReview': ai,
            'relief': [{k: row.get(k) for k in ('scheme', 'status', 'reason', 'missingInputs', 'decision')} for row in review_rows],
            'errors': errors}
    if include_render:
        import apartment_development
        fields=('version','apartmentId','identity','status','profile','planningReference','feasibility','reason','limitation')
        minimal={key:model.get(key) for key in fields}
        minimal['aiReview']={key:ai.get(key) for key in ('version','rating','comparison','limitation','routeDecision','possibilityDecision')}
        minimal['aiReview'].update(rows=[],opinions=[])
        output['renderCase']={'entity':entity,'model':minimal,'own':apartment_development.for_apartment(entity)}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--render-cases',type=Path)
    args = parser.parse_args()
    import apartment_reconstruction as r
    import real_estate_search as search
    import shared_data
    if not shared_data.read_only():
        raise SystemExit('Use replica mode; this audit never collects or writes source facts.')
    source_status = shared_data.status()
    if source_status['status'] != 'ready':
        raise SystemExit('Shared snapshot is not current: ' + source_status['status'])
    root = shared_data.cache_path(r.FACT_FILE).parent.resolve(strict=True)
    # Pin a validated, immutable generation while the live replica keeps syncing.
    shared_data.cache_path = lambda name: root / name
    shared_data.status = lambda: source_status
    entities, excluded, seen = [], Counter(), set()
    for entity in search._search_entities():
        if entity.get('aggregate'):
            excluded['aggregate'] += 1
        elif not entity.get('apartmentId'):
            excluded['not_an_apartment'] += 1
        elif entity['apartmentId'] in seen:
            excluded['duplicate_id'] += 1
        else:
            seen.add(entity['apartmentId'])
            entities.append(entity)
    started = time.monotonic()
    counts, regions, rows, render_cases = Counter(), defaultdict(Counter), [], []
    for index, entity in enumerate(entities, 1):
        try:
            row = inspect(entity,include_render=bool(args.render_cases))
            case=row.pop('renderCase',None)
            if case: render_cases.append(case)
        except Exception as exc:
            row = {'apartmentId': entity['apartmentId'], 'name': entity['name'],
                   'status': 'exception', 'assessment': 'unknown', 'points': None,
                   'errors': [type(exc).__name__]}
        rows.append(row)
        for counter in (counts, regions[entity.get('province', '')]):
            counter['total'] += 1
            counter['status_' + row['status']] += 1
            counter['assessment_' + row['assessment']] += 1
            counter['scored' if row['points'] is not None else 'unscored'] += 1
            counter['errors'] += bool(row['errors'])
            for review in row.get('relief', []):
                counter['relief_' + review['scheme'] + '_' + review['status']] += 1
            counter['ai_' + (row.get('aiReview') or {}).get('status', 'missing')] += 1
            preference=(row.get('aiReview') or {}).get('comparison') or {}
            counter['comparison_'+preference.get('status','missing')] += 1
            ai_rating=(row.get('aiReview') or {}).get('rating') or {}
            counter['rating_'+ai_rating.get('status','missing')] += 1
            counter['preferred_'+str(preference.get('preferredMethod'))] += 1
            for review in (row.get('aiReview') or {}).get('rows', []):
                counter['ai_row_' + review['status']] += 1
        if index % 2000 == 0:
            print(f'{index}/{len(entities)}', flush=True)
    result = {'checkedAt': dt.datetime.now(dt.timezone.utc).isoformat(),
              'sourceRevision': root.name, 'sourceConnection': source_status,
              'durationSeconds': round(time.monotonic() - started, 2),
              'catalogueDigest': hashlib.sha256(json.dumps(entities, sort_keys=True).encode()).hexdigest(),
              'expectedTotal': len(entities), 'excluded': dict(excluded),
              'counts': dict(counts), 'regions': dict(regions), 'rows': rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    if args.render_cases:
        args.render_cases.write_text(json.dumps(render_cases,ensure_ascii=False))
    print(json.dumps({k: v for k, v in result.items() if k != 'rows'}, ensure_ascii=False))
    raise SystemExit(bool(counts['errors']))


if __name__ == '__main__':
    main()
