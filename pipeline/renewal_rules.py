"""One reproducible, free renewal assessment from the shared observed facts.

Policy bands describe product screening, never statutory eligibility, engineering
approval or financial returns. No model answer, key or inference cache is read.
"""
import hashlib
import json
import math
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

import building_register_crosscheck
import remodeling_age
import renewal_comparison

VERSION = 'renewal-common-rules-v2'
POLICY_PATH = Path(__file__).resolve().parents[1]/'data'/'renewal_screening_rules.json'
METHOD_VERSION = 'renewal-rule-method-v1'
LIMITATION = '확인된 건물 조건을 같은 기준으로 비교한 사전 검토예요. 구조 안전성·설계·사업비는 별도이며, 승인 확률이나 수익성을 뜻하지 않아요.'


@lru_cache(maxsize=4)
def _policy(stamp):
    value=json.loads(POLICY_PATH.read_text())
    if value['version']!=VERSION or abs(sum(value['weights'].values())-1)>1e-9:
        raise ValueError('invalid renewal screening policy')
    return value


def policy():
    stat=POLICY_PATH.stat()
    return _policy((stat.st_mtime_ns,stat.st_size))


def rounded(value):
    return float(Decimal(str(value)).quantize(Decimal('.1'),rounding=ROUND_HALF_UP))


def weighted_mean(rows):
    pairs=[(Decimal(str(value)),Decimal(str(weight))) for value,weight in rows]
    return float(sum(value*weight for value,weight in pairs)/sum(weight for _,weight in pairs))


def band(value,bands):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value): return None
    return next(points for upper,points in bands if upper is None or value<=upper+1e-9)


def grade(points):
    if points is None: return None
    p=policy()['gradeThresholds']
    return 'high' if points>=p['high'] else 'medium' if points>=p['medium'] else 'low'


def _dimension(key,points,reason,**extra):
    p=policy()
    return {'key':key,'label':p['labels'][key],'weight':p['weights'][key],
            'points':points,'status':'calculated' if points is not None else 'not_collected',
            'reason':reason,'capExplanation':reason if points is not None else None,**extra}


def _geometry(observed):
    p=policy();o=observed
    parts=[]
    for key,field,bands,label in [
        ('density','floorAreaRatio','remodelingFarBands','현재 용적률'),
        ('layout','buildingCoverageRatio','remodelingCoverageBands','건폐율')]:
        value=o.get(field);points=band(value,p[bands])
        parts.append({'key':key,'value':value,'points':points,'weight':p['remodelingGeometryWeights'][key],
            'label':label,'reason':f'{label} {value:g}% → {points:.1f}점' if points is not None else f'{label} 미수집으로 제외'})
    v=o.get('verticalReference');ratio=v['increasePercentOfCurrentFloors'] if v else None
    # These bands are lower-inclusive at 12% and 20%; the other bands are upper-inclusive.
    points=None if ratio is None else next(points for minimum,points in p['remodelingFloorGrowthMinimums'] if ratio>=minimum)
    parts.append({'key':'floors','value':ratio,'points':points,'weight':p['remodelingGeometryWeights']['floors'],
        'label':'층수 대비 조건부 증가 비율','reason':
        f'최고 {v["existingFloors"]:g}층에서 조건부 {v["conditionalAddedFloors"]}개 층은 {ratio:g}% → {points:.1f}점' if v else '동별 층수 미수집으로 제외'})
    known=[r for r in parts if r['points'] is not None]
    for row in parts:
        if row['points'] is None and (observed.get('excludedFieldReasons') or {}).get({'density':'floorAreaRatio','layout':'buildingCoverageRatio'}.get(row['key'])):
            row['reason']=observed['excludedFieldReasons'][{'density':'floorAreaRatio','layout':'buildingCoverageRatio'}[row['key']]]
    if not known: return None,parts
    return weighted_mean((r['points'],r['weight']) for r in known),parts


def _coordination(observed):
    p=policy();o=observed
    rows=[{'label':'대장 세대수','value':o.get('households'),'points':band(o.get('households'),p['householdCoordinationBands'])},
          {'label':'대장상 주건축물 수','value':o.get('mainBuildingCount'),'points':band(o.get('mainBuildingCount'),p['buildingCoordinationBands'])}]
    known=[r for r in rows if r['points'] is not None]
    return (sum(r['points'] for r in known)/len(known) if known else None),rows


def method_view(method,age,age_review,observed,metrics):
    from renewal_evidence import method_view as verified_method
    return verified_method(method,age,age_review,observed,metrics)
    p=policy();remodel=method=='remodeling'
    age_points=None if age is None else 1 if age<15 else 2 if not remodel and age<p['reconstructionAgeReference'] else 3
    fit=_dimension('fit',age_points,'연한은 검토의 출발점이므로 연식만으로는 최대 3점이에요.')
    if remodel:
        improvement,parts=_geometry(observed)
        reason=' · '.join(r['reason'] for r in parts)
    else:
        growth=metrics.get('increasePercentOfCurrent') if metrics else None
        improvement=band(growth,p['reconstructionGrowthBands']);parts=[]
        reason=(f'현재 규모 대비 {growth:g}% 증가 → {improvement:.1f}점. 공공주택·공공기여를 빼기 전 비교예요.'
                if improvement is not None else '현재 용적률과 같은 범위의 비교 기준이 없어 제외했어요.')
    improve=_dimension('improvement',rounded(improvement) if improvement is not None else None,reason,subcriteria=parts,unroundedPoints=improvement)
    scope,scope_parts=_coordination(observed)
    constraints=_dimension('constraints',rounded(scope) if scope is not None else None,
        '세대수와 주건축물 수로 공사할 범위를 비교해요. 실제 공사비를 계산한 값은 아니에요.',subcriteria=scope_parts)
    progress=_dimension('progress',None,'공식 승인 사업은 별도 단계 평가를 사용해요. 미확인 추진 상황은 합산에서 제외해요.')
    dimensions=[fit,improve,progress,constraints]
    core=[]
    if age_points is None: core.append('fit')
    if improvement is None: core.append('improvement')
    physical_count=sum(x['points'] is not None for x in parts) if remodel else bool(metrics)
    if remodel and (age_review['ageConditionMet'] is not True or physical_count<1 or (scope is None and physical_count<2)):
        core.append('verified_remodeling_conditions')
    complete_geometry=bool(observed.get('floorAreaRatio') and (observed.get('buildingCoverageRatio') or observed.get('maxFloors')))
    partial=not (observed.get('households') and observed.get('landAreaSqm') and (complete_geometry if remodel else metrics))
    known=[d for d in dimensions if d['points'] is not None]
    coverage=sum(d['weight'] for d in known)
    # Calculate from unrounded component means; round once for the representative star.
    values={'fit':age_points,'improvement':improvement,'constraints':scope}
    points=(weighted_mean((values[d['key']],d['weight']) for d in known) if coverage and not core else None)
    ceiling=None
    if not remodel and age is not None and age<p['reconstructionAgeReference']: ceiling=1 if age<15 else 2
    if not remodel and metrics and metrics['increasePercentOfCurrent']<=p['meaningfulRebuildingGrowthPercent']:
        ceiling=2 if ceiling is None else min(ceiling,2)
    if points is not None and ceiling is not None: points=min(points,ceiling)
    points=rounded(points) if points is not None else None
    negative=sorted((d for d in known if d['points']<3),key=lambda d:(d['points']-3)*d['weight'])
    basis=('coordination_burden' if negative and negative[0]['key']=='constraints' else
           'density_burden' if negative and negative[0]['key']=='improvement' else
           'layout_support' if improvement is not None and improvement>=3.5 else
           'manageable_scope' if scope is not None and scope>=3.5 else 'mixed_conditions')
    if basis=='layout_support' and (not remodel or not observed.get('buildingCoverageRatio')):
        basis='observed_support' if remodel else 'growth_support'
    if basis=='density_burden' and (not remodel or not (observed.get('floorAreaRatio') or observed.get('buildingCoverageRatio'))):
        basis='height_burden' if remodel else 'growth_burden'
    return {'version':METHOD_VERSION,'calculationVersion':VERSION,'calculationMethod':'common_rules',
        'method':method,'label':'리모델링' if remodel else '재건축','status':'ready' if points is not None else 'insufficient',
        'state':'provisional' if points is not None else 'insufficient','points':points,'dimensions':dimensions,
        'coverageWeight':round(coverage,2),'missingCoreFactors':list(dict.fromkeys(core)),
        'assessmentScope':'partial_conditions' if partial else 'confirmed_conditions','partial':partial,
        'routeConfigurationVerified':complete_geometry,'physicalCriteriaCount':physical_count,
        'scopeLabels':([{'density':'밀도','layout':'배치','floors':'층수'}[x['key']] for x in parts if x['points'] is not None] if remodel else ['증가 여력'] if metrics else [])+(['규모'] if scope is not None else []),
        'scoreCeiling':ceiling,'evaluatedFactors':len(known),'mainBasis':basis,
        'observed':observed,'approvalProbability':None,'affectsOverallScore':False,
        'assessmentReason':{'coordination_burden':'세대수와 건물 수가 많아 공사할 범위가 크다는 점을 반영했어요.',
            'density_burden':'현재 밀도와 배치에 따른 개선 여건이 평가를 낮췄어요.',
            'layout_support':'현재 밀도와 지상 배치 조건이 개선 여건을 받쳐요.',
            'observed_support':'확인된 건물 조건이 개선 검토를 뒷받침해요. 미확인 배치나 밀도를 강점으로 넣지 않았어요.',
            'height_burden':'층수 대비 조건부 증가 비율이 작다는 점을 반영했어요. 수직증축 허가를 판단한 것은 아니에요.',
            'growth_support':'현재 규모 대비 조건부 증가 여력이 평가를 뒷받침해요.',
            'growth_burden':'현재 규모 대비 증가 여력이 작다는 점을 반영했어요.',
            'manageable_scope':'세대수와 건물 수로 비교한 공사 범위가 작다는 점을 반영했어요.',
            'mixed_conditions':'확인한 건물 조건이 공통 기준에서 보통 수준이에요.'}[basis]}


def _reasons(method,age_review,metrics,zoning):
    o=method['observed'];rows=[]
    if method['method']=='reconstruction' and age_review.get('yearsSinceApprovalRange'):
        lower,upper=age_review['yearsSinceApprovalRange'];text=str(lower) if lower==upper else f'{lower}~{upper}'
        rows.append({'label':'연식 조건','text':f'사용승인일 {age_review["approvedAt"]} 기준으로 {text}년이 지났어요. 30년은 노후도 비교 기준이며 사업 승인 자격을 확정하는 값은 아니에요.'})
    elif age_review.get('reason'): rows.append({'label':'연식 조건','text':age_review['reason']})
    if method['method']=='remodeling':
        for part in method['dimensions'][1]['subcriteria']:
            text=part['reason']
            if part['key']=='density' and part['points'] is not None:
                text+=' · 기존 건물을 유지하며 공간을 늘리는 부담의 비교값이에요. 법적 허용 용적률이 아니에요.'
            elif part['key']=='layout' and part['points'] is not None:
                text+=' · 지상 배치를 비교한 값이며, 남은 땅이 모두 증축 가능한 땅은 아니에요.'
            elif part['key']=='floors' and part['points'] is not None:
                text+=' · 최고층 건물만의 조건부 비교이며 단지 전체 증축량이나 승인이 아니에요.'
            rows.append({'label':part['label'],'text':text})
    if metrics:
        label=metrics.get('basisLabel') or '비교 기준'
        rows.append({'label':'재건축 증가 여력','text':f'현재 {metrics["current"]:g}% → {label} {metrics["target"]:g}%, 차이 {metrics["differencePp"]:g}%p, 현재 규모 대비 {metrics["increasePercentOfCurrent"]:.1f}%예요. 실제 일반분양 물량은 아니에요.'})
        if metrics.get('requirements'):
            rows.append({'label':'비교 기준의 적용 조건','text':' / '.join(metrics['requirements'])+'. 개별 단지에 이 용적률이 승인됐다는 뜻은 아니에요.'})
    if o.get('households'):
        size=f'대장 {o["households"]:,.0f}세대'
        if o.get('mainBuildingCount'): size+=f' · 주건축물 {o["mainBuildingCount"]:g}개'
        d=method['dimensions'][3]
        rows.append({'label':'공사 규모','text':size+f' → {d["points"]:.1f}점이에요. 세대수와 건물 수로 공사 범위를 비교한 점수예요.'})
    elif o.get('mainBuildingCount'):
        rows.append({'label':'공사 규모','text':f'대장상 주건축물 {o["mainBuildingCount"]:g}개 → {method["dimensions"][3]["points"]:.1f}점이에요. 세대수는 미확인으로 제외했어요.'})
    if method.get('partial'):
        rows.append({'label':'부분 평가 범위','text':'확인된 연식·건물 조건만 합산한 별점이에요. 빠진 항목을 0점으로 넣거나 단지 전체의 승인 가능성으로 확대하지 않았어요.'})
        if not o.get('households') and not o.get('mainBuildingCount'):
            rows.append({'label':'공사 규모 제외','text':'세대수·주건축물 수가 없어 공사 규모 항목은 합산에서 제외했어요.'})
        if not o.get('landAreaSqm') and not (o.get('excludedFieldReasons') or {}).get('landAreaSqm'):
            rows.append({'label':'대지면적 제외','text':'대지면적은 미확인이어서 면적을 이용하는 계산은 제외했어요.'})
    for field,text in (o.get('excludedFieldReasons') or {}).items():
        if method['method']=='reconstruction' or field=='landAreaSqm':rows.append({'label':'평가에서 제외한 조건','text':text})
    cross=o.get('crosscheck') or {}
    if cross.get('status') in ('verified','verified_partial','checked_unresolved'):
        rows.append({'label':'다른 공식 자료 대조','text':cross['reason']})
    elif cross.get('status')=='identity_unverified':
        rows.append({'label':'다른 공식 자료 대조','text':'다른 공식 대장도 조회했지만 세대수·건물 범위가 맞지 않아 추가 수치를 사용하지 않았어요.'})
    elif cross.get('status') in ('connection_error','access_denied','stale','invalid_source'):
        rows.append({'label':'다른 공식 자료 대조','text':'다른 공식 대장의 연결·최신 상태를 확인하지 못해, 그 자료의 수치는 추가하지 않았어요.'})
    if zoning:
        basic=zoning.get('basicApartmentFar');target=zoning.get('conditionalMaximumFar')
        text=zoning['rawZoneName']
        if basic: text+=f' · 확인한 기본 기준 {basic:g}%'
        if target: text+=f' · 일반 정비의 조건부 법령 참고 {target:g}%. '+ ' / '.join(zoning['requirements'])
        else: text+=' · 지역별 적용값 또는 용도지역별 면적이 없어 하나의 용적률 상한으로 계산하지 않았어요.'
        rows.append({'label':'용도지역별 기준','text':text})
    rows.append({'label':'별도 확인할 조건','text':'구조 안전성·증축 설계·공사비·분담금은 미확인이에요. 없는 값은 0점으로 넣지 않았어요.'})
    return rows


def review(entity,model,prepared):
    # Retired score policy: public results use verified facts only.
    import renewal_evidence
    return renewal_evidence.review(entity,model,prepared)
    p=policy();cp=prepared['comparison'];state=cp['state'];metrics=state.get('capacityMetrics')
    age_review=remodeling_age.review(entity,day=prepared['day'])
    bounds=age_review.get('yearsSinceApprovalRange');age=bounds[0] if bounds else None
    age_upper=bounds[1] if bounds else None
    age_label=str(age) if bounds and bounds[0]==bounds[1] else f'{bounds[0]}~{bounds[1]}' if bounds else ''
    zoning=state.get('zoningPolicy')
    if metrics and (state.get('capacity') or {}).get('kind') not in ('verified_site_reference','verified_project_plan') and (not zoning or zoning.get('localOrdinanceStatus')!='reviewed'):
        metrics=None
        state={**state,'capacity':None,'capacityMetrics':None}
    observed=dict(prepared['remodeling']['state']['observed'])
    profile=model.get('profile') or {}
    exclusions={}
    for issue in profile.get('fieldIssues',[]):
        if building_register_crosscheck.resolved(issue):continue
        name={'floorAreaRatio':'용적률','buildingCoverageRatio':'건폐율'}.get(issue.get('field'))
        if not name:continue
        if issue.get('code')=='area_ratio_mismatch':
            exclusions[issue['field']]=f'원본 {name} {issue["reportedValue"]:g}%가 면적으로 계산한 {issue["calculatedValue"]:g}%와 맞지 않아 평가에서 제외했어요.'
        else:exclusions[issue['field']]=f'원본 {name} {issue["reportedValue"]:g}%가 가능한 범위를 벗어나 평가에서 제외했어요.'
    if (profile.get('areaIntegrity') or {}).get('status')=='unresolved' or (any(x.get('code')=='area_ratio_mismatch' and not building_register_crosscheck.resolved(x) for x in profile.get('fieldIssues',[])) and 'landAreaSqm' not in (profile.get('crosscheck') or {}).get('verifiedFields',[])):
        observed['landAreaSqm']=None
        exclusions['landAreaSqm']='비율과 면적이 서로 맞지 않아 대지면적을 이용하는 계산도 제외했어요.'
    observed.update(excludedFieldReasons=exclusions,crosscheck=profile.get('crosscheck') or {})
    if not observed.get('floorAreaRatio') or metrics and any(not isinstance(metrics.get(k),(int,float)) or not math.isfinite(metrics[k]) for k in ('current','target','differencePp','increasePercentOfCurrent')):
        metrics=None
        state={**state,'capacity':None,'capacityMetrics':None}
    own=prepared['state'].get('ownDevelopment') or {}
    active=own.get('status')=='confirmed' and bool(own.get('projects'))
    source_issue=cp['sourceIssue'] or (model.get('status') if model.get('status') in ('stale','connection_error','invalid_source','access_denied','identity_unverified','license_unverified','loading') else None)
    identity_bad=source_issue=='identity_unverified'
    if identity_bad: age_review.update(status='identity_unverified',ageConditionMet=None,headline='')
    if source_issue:
        observed={key:None for key in observed}
        metrics=None
        state={**state,'capacity':None,'capacityMetrics':None}
    methods=[method_view(m,age,age_review,observed,metrics) for m in ('reconstruction','remodeling')]
    rebuild,remodel=methods
    route=None;reason='두 방식의 차이를 가를 실제 건물 조건이 부족해요.'
    if not active and not source_issue and age is not None:
        if age_upper<15: reason='현재 건물을 유지·관리할 시기예요.'
        elif remodel['status']=='ready' and remodel['routeConfigurationVerified'] and age_upper<p['reconstructionAgeReference']:
            route='remodeling';reason=f'준공 {age_label}년으로 리모델링 연한을 채웠고, 현재 용적률 {observed["floorAreaRatio"]:g}%와 배치·규모를 확인했어요. 재건축 노후도 비교 기준인 30년 전이라 기존 건물을 고쳐 쓰는 방향을 먼저 골랐어요.'
        elif age>=p['reconstructionAgeReference'] and metrics and metrics['increasePercentOfCurrent']>p['meaningfulRebuildingGrowthPercent'] and rebuild['status']=='ready':
            route='reconstruction';reason=f'준공 {age_label}년이고 현재 건축 규모 대비 {metrics["increasePercentOfCurrent"]:.1f}% 늘리는 비교 경로가 있어요. 연식과 증가 여력을 함께 보고 새로 짓는 방향을 골랐어요.'
        elif age>=p['reconstructionAgeReference'] and metrics and remodel['status']=='ready' and observed.get('buildingCoverageRatio') and observed['buildingCoverageRatio']<=30:
            route='remodeling';reason=f'재건축 증가 여력이 현재 대비 {metrics["increasePercentOfCurrent"]:.1f}%로 작고, 건폐율 {observed["buildingCoverageRatio"]:g}%의 기존 배치도 확인돼 고쳐 쓰는 방향을 골랐어요. 그 방향이 실제 추진 가능성까지 높다는 뜻은 아니에요.'
    route_decision={'stage':1,'status':'selected' if route else 'deferred','method':route,
        'label':{'reconstruction':'재건축','remodeling':'리모델링'}.get(route,'판단 보류'),
        'reason':reason,'basisCode':'common_observed_conditions','approvalProbability':None}
    selection={'version':'renewal-comparison-v3','status':'ready','routeDecision':route_decision,
        'headline':'두 방식 중 더 맞는 쪽을 고를 근거가 부족해요','reason':reason,'method':'common_rules',
        'capacityMetrics':metrics,'businessAssessment':{'status':'not_assessed','level':None,
            'includesConstructionCost':False,'includesOwnerContribution':False,
            'missingInputs':['construction_cost','general_sale_revenue','public_contribution_cost']},
        'approvalProbability':None,'affectsScore':False,
        'evidence':[{'label':'연식·건축 규모 비교','yearsSinceApproval':age if bounds and bounds[0]==bounds[1] else None,'yearsSinceApprovalRange':bounds,**(metrics or {})}],
        'officialProjects':cp.get('officialProjects',[])}
    decision=renewal_comparison.combine(selection,methods,state)
    chosen=next((m for m in methods if m['method']==decision['possibilityDecision'].get('method')),None)
    top=decision['selectedPoints'];root_status='ready' if top is not None else 'insufficient'
    if source_issue:
        top=None
        decision['selectedPoints']=None
        root_status='unavailable';decision.update(status='unavailable',headline='원본 연결이 끝나야 건물 조건을 비교할 수 있어요')
        if source_issue=='license_unverified': decision['headline']='건축 자료의 이용 조건이 아직 확인되지 않았어요'
        elif source_issue=='identity_unverified': decision['headline']='단지와 건축 자료의 연결이 아직 확인되지 않았어요'
        decision['possibilityDecision'].update(status='unavailable',reasonCode=source_issue,points=None,level=None,label=None)
        if source_issue=='loading':
            root_status='pending';decision.update(status='pending',headline='건물 자료를 불러오고 있어요')
            decision['possibilityDecision']['status']='pending'
    if active:
        root_status='official_project';top=None
        decision.update(status='not_required',headline='공식 추진 단계를 사용해요',preferredMethod=None,selectedPoints=None,
            routeDecision={'stage':1,'status':'confirmed','method':(own.get('rating') or {}).get('projectType'),'reason':'공식 추진 자료를 사용해요.'},
            possibilityDecision={'stage':2,'status':'official_progress','method':(own.get('rating') or {}).get('projectType'),'points':None,'level':None})
        remodel={**remodel,'status':'not_required','state':'missing','points':None,'dimensions':[]}
    selection.update(decision,calculationVersion=VERSION,fingerprint=None)
    fingerprint=hashlib.sha256(json.dumps([VERSION,p,state['identity'],observed,{k:v for k,v in age_review.items() if k!='checkedAt'},metrics,own,source_issue,(model.get('profile') or {}).get('fieldIssues',[])],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    selection['fingerprint']=fingerprint
    reasons=_reasons(chosen,age_review,metrics,state.get('zoningPolicy')) if chosen and top is not None else []
    if route and reasons: reasons.append({'label':'방식 선택 이유','text':reason})
    partial=bool(chosen and chosen.get('partial') and top is not None)
    title=('리모델링' if chosen and chosen['method']=='remodeling' else '재건축·리모델링')+' 사전 추진 가능성'
    summary=['연식은 검토의 출발점으로 최대 3점만 반영해요.',
        '연식 외에 실제 건물 조건과 공사 규모가 확인되면 그 항목만 부분 평가해요. 대지면적을 쓰지 않는 계산은 그 면적이 없어도 할 수 있어요. 연식만으로는 별점을 만들지 않아요.',
        '리모델링 용적률 구간: 150% 이하 4점, 250% 이하 3점, 300% 이하 2점, 그 초과 1점이에요.',
        '건폐율 구간: 20% 이하 4점, 30% 이하 3점, 40% 이하 2점, 그 초과 1점이에요.',
        '층수 대비 조건부 증가 비율은 20% 이상 4점, 12% 이상 3점, 그 미만 2점이에요. 동별 층수가 없으면 제외해요.',
        '공사 규모는 세대수 300·1,000·2,000세대와 주건축물 5·15·30개 구간을 기준으로 4·3·2·1점을 비교해요. 법적 기준이나 실제 공사비가 아니에요.',
        '재건축은 현재 규모 대비 증가율 0·15·35·70% 구간에 1·2·3·4·5점을 매겨요. 이른 연식이나 작은 증가 여력의 상한은 다른 항목으로 상쇄하지 않아요.',
        '연식 30%·개선 여건 30%·확인된 추진 상황 25%·공사 규모 15% 중 확인된 항목만 다시 비중을 맞춰 계산해요.',
        '3.5점 이상 높음, 2.5점 이상 보통, 그 미만 낮음이에요. 집픽의 사전 비교 기준이며 승인 확률이나 사업 수익성이 아니에요.']
    rating={'version':'renewal-rating-v3','method':'common_rules','calculationVersion':VERSION,
        'partial':partial,'assessmentScope':chosen.get('assessmentScope') if chosen else None,
        'status':root_status,'state':'ready' if top is not None else 'pending' if root_status=='pending' else 'missing','points':top,'ratio':top/5 if top is not None else 0,
        'stars':f'{top:.1f}' if top is not None else '—','scoreText':f'{top:.1f}/5 · '+('부분 평가' if partial else '사전 검토') if top is not None else '공식 추진 단계 사용' if active else '건물 자료 불러오는 중' if root_status=='pending' else '원본 연결 확인 필요' if source_issue else '자료 부족',
        'title':title,'headline':decision['headline'],'conclusionTitle':decision.get('conclusionTitle'),'conclusionSubtitle':decision.get('conclusionSubtitle'),'methods':[] if active else methods,'weights':p['weights'],
        'preferredMethod':decision.get('preferredMethod'),'routeDecision':decision['routeDecision'],
        'possibilityDecision':decision['possibilityDecision'],'conclusionReasons':reasons,'ruleSummary':summary,
        'limitation':LIMITATION,'fingerprint':fingerprint,'approvalProbability':None,'affectsOverallScore':False,
        'businessAssessment':selection['businessAssessment'],'coverageWeight':chosen['coverageWeight'] if chosen and top is not None else 0,
        'zoningReview':state.get('zoningPolicy')}
    rating['evidenceSources']=list((state.get('zoningPolicy') or {}).get('sources') or [])
    cross=profile.get('crosscheck') or {}
    if cross.get('sourceUrl') and cross.get('status') in ('verified','verified_partial','checked_unresolved'):
        rating['evidenceSources'].append({'label':'국토교통부 동별 건축물대장' if cross['sourceUrl']=='https://www.data.go.kr/data/15134735/openapi.do' else '대조한 지자체 건축물대장','url':cross['sourceUrl']})
    if metrics and metrics.get('sourceUrl') and not any(s['url']==metrics['sourceUrl'] for s in rating['evidenceSources']):
        rating['evidenceSources'].append({'label':metrics.get('basisLabel') or '재건축 비교 기준','url':metrics['sourceUrl']})
    if profile.get('floorSourceUrl') and not any(s['url']==profile['floorSourceUrl'] for s in rating['evidenceSources']):
        rating['evidenceSources'].append({'label':'국토교통부 동별 건축물대장','url':profile['floorSourceUrl']})
    for proof in profile.get('fieldSources',{}).values():
        for url in [proof.get('sourceUrl'),*proof.get('parcelSources',[])]:
            if url and not any(s['url']==url for s in rating['evidenceSources']):
                rating['evidenceSources'].append({'label':'공식 원본 대조 근거','url':url})
    missing=[]
    issues={row['field']:row for row in (model.get('profile') or {}).get('fieldIssues',[]) if row.get('field') and not building_register_crosscheck.resolved(row)}
    def mismatch(field,label):
        issue=issues.get(field)
        if issue and issue.get('code')=='area_ratio_mismatch':
            return f'원본 {label} {issue["reportedValue"]:g}%가 면적으로 계산한 {issue["calculatedValue"]:g}%와 맞지 않아 평가에서 제외했어요.'
        if issue and issue.get('code')=='out_of_range':
            return f'원본 {label} {issue["reportedValue"]:g}%가 가능한 범위를 벗어나 평가에서 제외했어요.'
        return None
    if age_review.get('ageConditionMet') is not True: missing.append('아직 연한을 채우지 않았거나 사용승인일·지역 기준이 확인되지 않았어요.')
    if not observed.get('floorAreaRatio'): missing.append(mismatch('floorAreaRatio','용적률') or '단지 전체의 현재 용적률이 없어요.')
    if not observed.get('buildingCoverageRatio') and not observed.get('maxFloors'):
        issue=mismatch('buildingCoverageRatio','건폐율')
        missing.append(issue+' 동별 층수 자료도 없어요.' if issue else '건폐율·동별 층수가 없어 배치 조건을 비교하지 못했어요.')
    if not observed.get('households'): missing.append('단지 전체 세대수가 확인되지 않았어요.')
    if not observed.get('landAreaSqm'): missing.append(exclusions.get('landAreaSqm') or '단지 전체 대지면적이 없어요.')
    rating['missingReasons']=missing if (top is None or partial) and not active else []
    rating['fieldIssues']=list(issues.values())
    return {'version':'reconstruction-ai-v2','method':'common_rules','calculationVersion':VERSION,
        'fingerprint':fingerprint,'status':'ready' if root_status in ('ready','insufficient','official_project') else root_status,
        'headline':decision['headline'],'comparison':selection,'rating':rating,'rows':[],'opinions':[],
        'remodelingAge':age_review,'remodelingConditions':remodel,
        'routeDecision':decision['routeDecision'],'possibilityDecision':decision['possibilityDecision'],
        'limitation':LIMITATION,'approvalProbability':None,'affectsScore':False,'paidCalls':0,'sourceIssue':source_issue}
