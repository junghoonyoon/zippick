"""Verified building facts are not a model of approval or financial feasibility."""
import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path

import building_register_crosscheck
import remodeling_age

VERSION = 'renewal-evidence-rules-v3'
METHOD_VERSION = 'renewal-rule-method-v1'
POLICY_PATH = Path(__file__).resolve().parents[1]/'data'/'renewal_evidence_rules.json'
LIMITATION = '현재 건물과 공식 계획의 확인된 수치만 비교해요. 용적률·건폐율·연식·규모만으로 추진 가능성이나 수익성을 평가하지 않아요.'
HEADLINE = '재건축·리모델링 추진 가능성은 아직 판단할 수 없어요. 실제 설계와 구조 안전을 확인하지 못했어요.'


@lru_cache(maxsize=4)
def _policy(stamp):
    value=json.loads(POLICY_PATH.read_text())
    if value['version']!=VERSION or value['assessmentMode']!='verified_facts_only':
        raise ValueError('invalid renewal evidence policy')
    return value


def policy():
    stat=POLICY_PATH.stat()
    return _policy((stat.st_mtime_ns,stat.st_size))


def _number(value):
    return value if not isinstance(value,bool) and isinstance(value,(int,float)) and math.isfinite(value) and value>0 else None


def method_view(method,age,age_review,observed,metrics):
    """Legacy consumers receive facts, never fabricated feasibility points."""
    return {'version':METHOD_VERSION,'calculationVersion':VERSION,'calculationMethod':'common_rules',
        'method':method,'label':'리모델링' if method=='remodeling' else '재건축',
        'status':'insufficient','state':'insufficient','points':None,'dimensions':[],
        'coverageWeight':0,'missingCoreFactors':['verified_design','structural_safety'],
        'assessmentScope':'verified_facts_only','partial':False,'routeConfigurationVerified':False,
        'physicalCriteriaCount':sum(_number(observed.get(k)) is not None for k in ('floorAreaRatio','buildingCoverageRatio')),
        'scopeLabels':[],'scoreCeiling':None,'evaluatedFactors':0,'mainBasis':'not_assessed',
        'observed':observed,'approvalProbability':None,'affectsOverallScore':False,
        'assessmentReason':'현재 건물 수치만으로는 실제로 증축하거나 새로 지을 수 있는지 판단할 수 없어요.'}


def construction_comparison(assessment):
    """Keep source-verified arithmetic; discard old finance/difficulty labels."""
    result={**assessment,'direction':'not_assessed','assessmentScope':'verified_facts_only'}
    result.pop('rating',None)
    result.pop('classificationNote',None)
    c=result.get('comparison') or {}
    current,target=c.get('currentFloorAreaRatio'),c.get('referenceFloorAreaRatio')
    if not (_number(current) and _number(target)):
        result.update(headline='현재 자료로 추진 가능성과 사업성은 판단할 수 없어요.',
            reason='현재 건물 수치만으로 설계·구조 안전·사업비를 정할 수 없어요.')
        return result
    if c.get('siteScopeVerified') is not True:
        result.update(headline='현재 용적률과 참고 기준의 땅 범위가 같은지는 확인되지 않았어요.',
            evidenceHeading='다른 범위일 수 있는 수치를 참고로 표시해요.',
            reason='두 비율의 차이를 단지의 증축 가능 면적이나 사업성으로 해석하지 않았어요.')
        result['comparison']={**c,'differencePp':None,'relationship':'scope_unverified'}
        return result
    gap=round(target-current,2)
    relation=f'{abs(gap):g}%p '+('높아요' if gap>0 else '낮아요') if gap else '같아요'
    headline=f'확인된 기준의 용적률은 현재보다 {relation}.'
    result.update(headline=headline,evidenceHeading=headline,
        reason='같은 땅 범위의 용적률 차이예요. 늘어날 집 수·공사비·추가분담금을 계산한 결과는 아니에요.')
    result['comparison']={**c,'differencePp':gap,'relationship':'higher_reference' if gap>0 else 'lower_reference' if gap<0 else 'equal'}
    return result


def withheld_rating(*,official=False,source_issue=None):
    """Shared gate for deprecated entry points and cached model answers."""
    return {'version':'renewal-rating-v3','calculationVersion':VERSION,'method':'common_rules',
        'status':'official_project' if official else 'pending' if source_issue=='loading' else 'unavailable' if source_issue else 'insufficient',
        'state':'pending' if source_issue=='loading' else 'missing','points':None,'ratio':None,'stars':None,
        'title':'재건축·리모델링 확인 자료','scoreText':'추진 가능성 판단 보류','headline':HEADLINE,
        'methods':[],'weights':{},'preferredMethod':None,'approvalProbability':None,'affectsOverallScore':False,
        'businessAssessment':{'status':'not_assessed','level':None,'includesConstructionCost':False,'includesOwnerContribution':False}}


def _facts(observed,age_review,metrics):
    rows=[]
    if age_review.get('reason'):
        rows.append({'label':'연한 조건','text':age_review['reason']})
    for key,label,meaning in [
        ('floorAreaRatio','현재 용적률','현재 층 면적의 합을 땅 넓이와 비교한 비율이에요. 이 값만으로 증축 가능 면적을 정할 수 없어요.'),
        ('buildingCoverageRatio','건폐율','땅에서 건물이 차지한 비율이에요. 나머지 땅을 모두 증축에 쓸 수 있다는 뜻은 아니에요.')]:
        value=observed.get(key)
        if _number(value):rows.append({'label':label,'text':f'{value:g}%. '+meaning})
        else:
            text=(observed.get('excludedFieldReasons') or {}).get(key) or f'{label}을 확인하지 못했어요.'
            rows.append({'label':label,'text':text})
    size=[]
    if _number(observed.get('households')):size.append(f'대장 {observed["households"]:,.0f}세대')
    if _number(observed.get('mainBuildingCount')):size.append(f'주건축물 {observed["mainBuildingCount"]:g}개')
    if size:rows.append({'label':'단지 규모','text':' · '.join(size)+'. 건물 규모를 나타내는 자료이며, 공사비나 추진 가능성 점수로 환산하지 않았어요.'})
    if _number(observed.get('maxFloors')):
        rows.append({'label':'건물 층수','text':f'확인된 최고층은 {observed["maxFloors"]:g}층이에요. 현재 층수만으로 실제 증축 가능한 층수를 정하지 않았어요.'})
    if _number(observed.get('landAreaSqm')):
        rows.append({'label':'대지면적','text':f'대장상 {observed["landAreaSqm"]:,.1f}㎡예요. 현재 땅의 크기이며 증축 가능한 땅의 면적은 아니에요.'})
    if metrics:
        gap=metrics['differencePp']
        relation=f'{abs(gap):g}%p '+('높아요' if gap>0 else '낮아요') if gap else '같아요'
        rows.append({'label':'같은 범위의 공식 기준 비교','text':f'현재 용적률 {metrics["current"]:g}%, 공식 기준 {metrics["target"]:g}%로 기준이 현재보다 {relation}. 비율의 차이이며 일반분양 물량·공사비·사업성을 뜻하지 않아요.'})
    for key,text in (observed.get('excludedFieldReasons') or {}).items():
        if key not in ('floorAreaRatio','buildingCoverageRatio'):rows.append({'label':'사용하지 않은 자료','text':text})
    cross=observed.get('crosscheck') or {}
    if cross.get('reason'):rows.append({'label':'공식 자료 대조','text':cross['reason']})
    rows.append({'label':'판단에 필요한 자료','text':'리모델링은 증축 설계·구조 안전 검토, 재건축은 같은 사업구역의 적용 계획이 필요해요. 사업성은 공사비·분양 수입·추가분담금 자료가 있어야 판단할 수 있어요.'})
    return rows


def review(entity,model,prepared):
    p=policy();cp=prepared['comparison'];state=cp['state']
    age_review=remodeling_age.review(entity,day=prepared['day'])
    bounds=age_review.get('yearsSinceApprovalRange');age=bounds[0] if bounds else None
    observed=dict(prepared['remodeling']['state']['observed'])
    profile=model.get('profile') or {};exclusions={}
    for issue in profile.get('fieldIssues',[]):
        if building_register_crosscheck.resolved(issue):continue
        key=issue.get('field');label={'floorAreaRatio':'용적률','buildingCoverageRatio':'건폐율'}.get(key)
        if not label:continue
        observed[key]=None
        if issue.get('code')=='area_ratio_mismatch':
            exclusions[key]=f'원본 {label} {issue["reportedValue"]:g}%가 면적으로 계산한 {issue["calculatedValue"]:g}%와 맞지 않아 사용하지 않았어요.'
        else:exclusions[key]=f'원본 {label} {issue["reportedValue"]:g}%가 가능한 범위를 벗어나 사용하지 않았어요.'
    if (profile.get('areaIntegrity') or {}).get('status')=='unresolved' or (
            any(x.get('code')=='area_ratio_mismatch' and not building_register_crosscheck.resolved(x) for x in profile.get('fieldIssues',[]))
            and 'landAreaSqm' not in (profile.get('crosscheck') or {}).get('verifiedFields',[])):
        observed['landAreaSqm']=None
        exclusions['landAreaSqm']='비율과 면적이 서로 맞지 않아 대지면적을 이용하는 계산도 제외했어요.'
    observed.update(excludedFieldReasons=exclusions,crosscheck=profile.get('crosscheck') or {})
    source_issue=cp.get('sourceIssue') or (model.get('status') if model.get('status') in (
        'stale','connection_error','invalid_source','access_denied','identity_unverified','license_unverified','loading') else None)
    if source_issue=='identity_unverified':
        age_review.update(status='identity_unverified',ageConditionMet=None,headline='')
    metrics=state.get('capacityMetrics')
    # A municipal ceiling, master-plan scenario, or differently bounded project
    # is not the apartment's approved capacity. Preserve it only as a reference.
    reference=({**metrics,'differencePp':None,'increasePercentOfCurrent':None,'additionalSaleUnits':None,
        'financialFeasibility':'not_assessed'} if metrics and not metrics.get('siteScopeVerified') else None)
    if not (metrics and metrics.get('siteScopeVerified') is True and _number(metrics.get('current'))
            and _number(metrics.get('target')) and metrics['current']==observed.get('floorAreaRatio')):
        metrics=None
    if metrics:
        metrics={**metrics,'differencePp':round(metrics['target']-metrics['current'],2),
            'increasePercentOfCurrent':round(100*(metrics['target']-metrics['current'])/metrics['current'],4),
            'financialFeasibility':'not_assessed','additionalSaleUnits':None}
    if source_issue:
        observed={key:None for key in observed};metrics=None;reference=None
    own=prepared['state'].get('ownDevelopment') or {}
    active=own.get('status')=='confirmed' and bool(own.get('projects'))
    headline=HEADLINE
    if source_issue:
        headline='건물 자료를 불러오고 있어요' if source_issue=='loading' else '단지와 최신 원본의 연결을 확인하지 못해 판단을 보류했어요.'
    elif active:headline='공식 자료로 확인한 현재 추진 단계를 표시해요.'
    elif metrics:
        gap=metrics['differencePp'];relation=f'{abs(gap):g}%p '+('높아요' if gap>0 else '낮아요') if gap else '같아요'
        headline=f'공식 기준의 용적률은 현재보다 {relation}. 이 차이만으로 추진 가능성은 판단할 수 없어요.'
    route={'stage':1,'status':'confirmed' if active else 'deferred','method':(own.get('rating') or {}).get('projectType') if active else None,
        'label':'공식 추진 단계' if active else '판단 보류','reason':'공식 사업 단계만 표시해요.' if active else
        '연식·용적률·건폐율·세대수·건물 수만으로 두 방식의 우열을 정하지 않았어요.',
        'basisCode':'official_progress' if active else 'no_verified_comparative_design','approvalProbability':None}
    possibility={'stage':2,'status':'official_progress' if active else 'pending' if source_issue=='loading' else 'unavailable' if source_issue else 'insufficient',
        'method':route['method'],'scope':'not_assessed','level':None,'label':'판단 보류','points':None,
        'approvalProbability':None,'basis':'verified_facts_only','reason':headline,'reasonCode':source_issue or 'design_and_structural_evidence_missing'}
    reasons=[] if source_issue or active else _facts(observed,age_review,metrics)
    zoning=state.get('zoningPolicy') or {}
    if not source_issue and not active and zoning:
        reference_parts=[zoning['rawZoneName']] if zoning.get('rawZoneName') else []
        for field,label in [('basicApartmentFar','지역 조례의 기본 용적률'),('conditionalMaximumFar','조건부 참고 용적률')]:
            if _number(zoning.get(field)):reference_parts.append(f'{label} {zoning[field]:g}%')
        if reference_parts:
            reasons.append({'label':'용도지역 참고 기준','text':' · '.join(reference_parts)+'. 단지 전체에 적용된 승인값으로 쓰지 않았고, 증축 가능 면적도 계산하지 않았어요.'})
    missing=[] if active else [r['text'] for r in reasons if r['label'] in ('판단에 필요한 자료','사용하지 않은 자료') or '확인하지 못했어요' in r['text'] or '사용하지 않았어요' in r['text']]
    methods=[] if active else [method_view(m,age,age_review,observed,metrics) for m in ('reconstruction','remodeling')]
    fingerprint=hashlib.sha256(json.dumps([VERSION,p,state['identity'],observed,age_review,metrics,reference,
        prepared['state']['zoning'],prepared['state']['projectPlan'],own,source_issue],sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
    selection={'version':'renewal-comparison-v3','status':'not_required' if active else 'pending' if source_issue=='loading' else 'unavailable' if source_issue else 'ready',
        'method':'common_rules','calculationVersion':VERSION,'fingerprint':fingerprint,'headline':headline,'conclusionTitle':headline,
        'conclusionSubtitle':None,'reason':route['reason'],'routeDecision':route,'possibilityDecision':possibility,
        'preferredMethod':None,'selectedPoints':None,'capacityMetrics':metrics,'capacityReference':reference,
        'officialProjects':cp.get('officialProjects',[]),'approvalProbability':None,'affectsScore':False,'evidence':[],
        'businessAssessment':{'status':'not_assessed','level':None,'includesConstructionCost':False,'includesOwnerContribution':False,
            'missingInputs':['construction_cost','general_sale_revenue','public_contribution_cost']}}
    sources=list(p.get('sources') or [])
    sources.extend(age_review.get('sources') or [])
    sources.extend((state.get('zoningPolicy') or {}).get('sources') or [])
    for url,label in [(profile.get('sourceUrl'),'건축물대장'),(profile.get('floorSourceUrl'),'동별 건축물대장'),
                      ((profile.get('crosscheck') or {}).get('sourceUrl'),'공식 대조 자료')]:
        if url and not any(s['url']==url for s in sources):sources.append({'label':label,'url':url})
    rating={'version':'renewal-rating-v3','method':'common_rules','calculationVersion':VERSION,
        'partial':False,'assessmentScope':'verified_facts_only','status':'official_project' if active else 'pending' if source_issue=='loading' else 'unavailable' if source_issue else 'insufficient',
        'state':'pending' if source_issue=='loading' else 'missing','points':None,'ratio':None,'stars':None,
        'scoreText':'공식 추진 단계 사용' if active else '건물 자료 불러오는 중' if source_issue=='loading' else '추진 가능성 판단 보류',
        'title':'재건축·리모델링 확인 자료','headline':headline,'conclusionTitle':headline,'conclusionSubtitle':None,
        'methods':methods,'weights':{},'preferredMethod':None,'routeDecision':route,'possibilityDecision':possibility,
        'conclusionReasons':reasons,'ruleSummary':p['rules'],'limitation':LIMITATION,'fingerprint':fingerprint,
        'approvalProbability':None,'affectsOverallScore':False,'businessAssessment':selection['businessAssessment'],
        'coverageWeight':0,'zoningReview':state.get('zoningPolicy'),'missingReasons':missing,
        'fieldIssues':[x for x in profile.get('fieldIssues',[]) if not building_register_crosscheck.resolved(x)],
        'evidenceSources':sources}
    remodel=next((m for m in methods if m['method']=='remodeling'),method_view('remodeling',age,age_review,observed,None))
    return {'version':'reconstruction-ai-v2','method':'common_rules','calculationVersion':VERSION,'fingerprint':fingerprint,
        'status':selection['status'] if source_issue else 'ready','headline':headline,'comparison':selection,'rating':rating,
        'rows':[],'opinions':[],'remodelingAge':age_review,'remodelingConditions':remodel,'routeDecision':route,
        'possibilityDecision':possibility,'limitation':LIMITATION,'approvalProbability':None,'affectsScore':False,
        'paidCalls':0,'sourceIssue':source_issue}


# Keep the old probability/score gate, then add the separately scoped comparison
# of current legal rules. Never restore the retired density-band grading model.
_verified_facts_review = review


def review(entity, model, prepared):
    import renewal_regulatory_assessment
    result = _verified_facts_review(entity, model, prepared)
    comparison = renewal_regulatory_assessment.evaluate(
        entity, model, result, day=prepared['day'],
        global_source_issue=prepared['comparison'].get('sourceIssue'))
    result['regulatoryComparison'] = comparison
    if comparison['status'] not in ('source_unavailable', 'official_project'):
        title = comparison['headline']
        result['headline'] = title
        for key in ('rating', 'comparison'):
            result[key].update(headline=title, conclusionTitle=title)
    result['fingerprint'] = hashlib.sha256((result['fingerprint'] + comparison['fingerprint']).encode()).hexdigest()
    return result
