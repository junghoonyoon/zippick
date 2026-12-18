"""Only the verified basic-plan FAR feeds the headroom rating. Costs remain illustrative."""
from functools import lru_cache
import json
import math
import re
from pathlib import Path

STANDARDS = Path(__file__).resolve().parents[1] / 'data/special_renewal_standards.json'
PARCEL_URL = 'https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?isNoScr=script&mode=search&pnu='

# Supply areas include residential common space. These are sensitivity inputs,
# not observed layouts, appraisals, membership counts or sales prices.
ASSUMPTIONS = dict(minMemberSqm=80, memberGrowth=0.05, saleSupplySqm=109, housingShare=0.90,
                   grossAreaFactor=1.35, constructionWonPer3_3Sqm=9_000_000,
                   contributionMode='cash')
ORDINANCE = 'https://www.law.go.kr/ordinInfoP.do?ordinSeq=2111433'


def contribution_points(target, previous, standard, maximum):
    """Seongnam ordinance art. 17. Rates apply only to each increment."""
    if not 0 < previous < standard <= maximum or not previous <= target <= maximum:
        raise ValueError('용적률 구간 불일치')
    first = (min(target, standard) - previous) * .10
    split = maximum - 50 if maximum - 50 > standard else maximum
    return first + max(0, min(target, split) - standard) * .41 + max(0, target - split) * .50


def _targets(base, cap, old):
    # Keep the original comparison for 326%. Other standards need distinct
    # neighbours, including where the standard is already the plan ceiling.
    low = 300 if 300 < base < 350 else base - 25
    high = 350 if 300 < base < 350 else base + 25
    if cap:
        high = min(high, cap)
    if old and low < old:
        low = (old + base) / 2
    return [('low', low), ('baseline', base)] + ([('high', high)] if high > base else [])


def calculate(facts, homes, assumptions):
    old, base, cap = facts.get('previousFar'), facts['standardFar'], facts.get('maximumFar')
    fee_base = facts.get('contributionEok')
    def points(target):
        if facts.get('firstRate'):
            return (min(target, base) - old) * facts['firstRate'] / 100 + max(0, target - base) * .41
        return contribution_points(target, old, base, cap)

    cases = []
    for kind, target in _targets(base, cap, old):
        area = facts['landSqm'] * target / 100
        fee = round(fee_base * points(target) / points(base), 2) if fee_base else None
        cost = area * assumptions['grossAreaFactor'] / 3.3 * assumptions['constructionWonPer3_3Sqm'] / 1e8
        member = assumptions.get('memberSupplySqm')
        spare = area * assumptions['housingShare'] - homes * member if member else None
        cases.append(dict(kind=kind, targetFar=target, farAreaSqm=round(area, 1),
                          contributionEok=fee, constructionEok=round(cost, 2),
                          saleEquivalents=round(spare / assumptions['saleSupplySqm'], 1)
                          if spare is not None and spare >= 0 else None,
                          shortfallSqm=math.ceil(-spare) if spare is not None and spare < 0 else None))
    comparison = None
    if len(cases) == 3 and fee_base and cases[1]['saleEquivalents'] is not None:
        added = facts['landSqm'] * (cases[2]['targetFar'] - base) / 100
        sales = added * assumptions['housingShare'] / assumptions['saleSupplySqm']
        cost_delta = added * assumptions['grossAreaFactor'] / 3.3 * assumptions['constructionWonPer3_3Sqm'] / 1e8
        fee_delta = cases[2]['contributionEok'] - facts['contributionEok']
        comparison = dict(extraSaleEquivalents=round(sales, 1), extraConstructionEok=round(cost_delta, 2),
                          extraContributionEok=round(fee_delta, 2),
                          priceToCoverIncrementEok=round((fee_delta + cost_delta) / sales, 2))
    return cases, comparison



@lru_cache(maxsize=2)
def _regional(path, stamp, standards_stamp):
    directory = json.loads(path.read_text())
    standards = json.loads(STANDARDS.read_text())
    groups = {}
    for member in directory['members'].values():
        parcels = groups.setdefault(member['name'], {})
        pnu = member['pnu']
        parcels[pnu] = parcels.get(pnu, 0) + member['households']
    return {name: row for name, row in standards.items() if name in groups
            and row['homes'] == sum(groups[name].values())
            and (not row.get('parcels') or (row['parcels'].keys() == groups[name].keys()
                 and math.isclose(sum(row['parcels'].values()), row['landSqm'])))}


def is_member(entity):
    import apartment_development as dev
    aid = str(entity.get('apartmentId') or '')
    path = dev.BUNDANG_ZONES if entity.get('district') == '성남분당구' else dev.REGIONAL_ZONES
    return aid in dev._zone_snapshot(path, path.stat().st_mtime_ns)['members']


def _regional_plan(zone, day):
    from apartment_development import REGIONAL_ZONES as path
    row = _regional(path, path.stat().st_mtime_ns, STANDARDS.stat().st_mtime_ns).get(zone['name'])
    if not row or max(row['date'], row.get('siteDate', '')) > day.isoformat():
        return None
    if row.get('siteUrl') and row['siteUrl'] != (zone.get('designation') or {}).get('url'):
        return None
    latest = zone.get('latestNotice') or {}
    reviewed = row.get('reviewedChange') or {}
    if reviewed and reviewed['date'] > day.isoformat():
        return None
    if latest.get('kind') == 'change' and (
            not reviewed or latest.get('method') != 'zone'
            or any(latest.get(k) != reviewed[k] for k in ('date', 'number', 'url'))):
        return None
    facts = {k: row[k] for k in ('standardFar', 'maximumFar', 'landSqm', 'previousFar', 'districtCurrentFar',
                                 'contributionEok', 'firstRate', 'planPriorFar') if k in row}
    return dict(zoneNumber=zone['name'], zoneName=zone['name'], districtLabel=zone['name'],
                existingHomes=row['homes'], sourceUrl=row['url'], sourceLabel=row['label'],
                baseDate=row['date'], basis=row['label'], inventoryPage=row.get('page'),
                draft=bool(row.get('draft')), reason=row['reason'], facts=facts,
                feePage=row.get('feePage'), siteUrl=row.get('siteUrl'), siteLabel=row.get('siteLabel'),
                sitePage=row.get('sitePage'), note=row.get('note'),
                **({'reviewedChange': reviewed} if reviewed else {}),
                parcels=[dict(pnu=k, area=v, url=PARCEL_URL+k+'&s_type=1&selGbn=umd')
                         for k,v in row.get('parcels', {}).items()])


def _bundang_plan(zone):
    facts = zone.get('density')
    if not facts or not facts.get('housingType') or (zone.get('plan') or {}).get('number') != '2026-171':
        return None
    plan = zone['plan']
    label = f"분당 {zone['number']}구역"
    return dict(zoneNumber=zone['number'], zoneName=zone['name'], districtLabel=label,
                existingHomes=zone['existingHomes'], sourceUrl=zone['reportUrl'],
                sourceLabel=f"성남시 고시 제{plan['number']}호", baseDate=plan['date'],
                basis=plan['number'], inventoryPage=zone['page'], facts=facts,
                reason=f"성남시가 주택 공급 목표와 대지면적을 고려해 정한 {facts['housingType']} 기준을 적용했어요.",
                feePage=facts['page'], ordinanceUrl=ORDINANCE,
                combined='결합' in (zone.get('designation') or {}).get('title',''))


def _partial_special(plan):
    # District-unit-plan tile seams do not contradict an independently
    # reviewed member list. Unknown or partial special boundaries still block it.
    if not plan.get('partialCoverage'):
        return False
    partial = [a for a in plan.get('matchedAreas', []) if a.get('matchStatus') == 'partial']
    return not partial or any(a.get('type') != 'district_unit_plan' for a in partial)


def for_apartment(entity, model, day):
    if entity.get('sectionIdentity') or entity.get('aggregate') or not is_member(entity):
        return None
    import apartment_development
    aid = str(entity.get('apartmentId') or '')
    data = model.get('redevelopmentPlanning') or {}
    plan = data.get('planning') or {}
    if (not aid or str(model.get('apartmentId')) != aid or (data and data.get('complexId') != aid)
            or plan.get('multipleSpecialAreas')
            or plan.get('synthetic') or plan.get('conflicts') or plan.get('status') == 'conflict'
            or any(v is not None for v in (plan.get('far') or {}).values())
            or (model.get('projectPlan') or {}).get('plannedFloorAreaRatio')
            or (model.get('statutoryAssessment') or {}).get('officialReference')):
        return None
    zone = apartment_development.special_zone(entity, day) or {}
    latest_kind = (zone.get('latestNotice') or {}).get('kind')
    if (not zone or zone.get('withdrawal') or latest_kind == 'withdrawal'
            or (latest_kind == 'change' and zone.get('kind') != 'regional')):
        return None
    detail = _regional_plan(zone, day) if zone.get('kind') == 'regional' else _bundang_plan(zone)
    if not detail:
        return None
    if _partial_special(plan):
        # A designated district can still be illustrated as a whole.
        # Never apply it to an individual site with ambiguous coverage.
        partial = [a for a in plan.get('matchedAreas', []) if a.get('matchStatus') == 'partial']
        if (not zone.get('designation') or not partial or
                any(a.get('type') != 'maintenance_zone' or a.get('boundaryScope') != 'representative_parcel'
                    for a in partial)):
            return None
        detail['districtOnly'] = True
    facts, homes = detail['facts'], detail['existingHomes']
    def valid(v):
        return type(v) in (float, int) and math.isfinite(v) and v > 0
    old, base, cap = facts.get('previousFar'), facts.get('standardFar'), facts.get('maximumFar')
    if (type(homes) is not int or homes <= 0 or not valid(base) or not valid(facts.get('landSqm'))
            or (old is not None and (not valid(old) or old >= base))
            or (cap is not None and (not valid(cap) or cap < base))
            or (facts.get('contributionEok') is not None and
                (not valid(facts['contributionEok']) or not old or not (cap or facts.get('firstRate'))))):
        return None
    assumptions = dict(ASSUMPTIONS)
    if old and facts.get('category') != '4-2':
        before = facts['landSqm'] * old / 100 * ASSUMPTIONS['housingShare'] / homes
        assumptions['memberSupplySqm'] = max(ASSUMPTIONS['minMemberSqm'],
            round(before * (1 + ASSUMPTIONS['memberGrowth']), 1))
    cases, comparison = calculate(facts, homes, assumptions)
    return dict(detail, apartmentId=aid, scope='basic_plan_district', status='illustrative',
                affectsOverallScore=False, assumptions=assumptions, cases=cases, comparison=comparison)


def _register_reference(entity, model, day, scenario, pnu, members):
    from reconstruction_gap_evidence import shared_register_site
    lot = next((p for p in scenario.get('parcels', []) if p['pnu'] == pnu), None)
    if len(members) == 1:
        # Require independent agreement between the register profile and the
        # single parcel in the district inventory, down to both raw areas.
        profile = model.get('profile') or {}
        if (not lot or profile.get('scope') != 'whole_registered_site' or profile.get('fieldIssues')
                or profile.get('households') != entity.get('households') or not profile.get('floorAreaForRatioSqm')):
            return None
    site = shared_register_site(entity, model, pnu, day, plan_members=members)
    if not site or site['registeredHouseholds'] != sum(members.values()) or site['memberCount'] != len(members):
        return None
    source = dict(scope='shared_register', sourceLabel='공동 대지 건축물대장',
                  sourceUrl=site['sourceUrl'], asOf=site['checkedAt'], homes=site['registeredHouseholds'])
    if len(members) > 1 and site['currentFar']:
        return dict(source, currentFar=site['currentFar'])
    # For a single parcel, use only the FAR numerator. Total floor space includes
    # underground floors. Never substitute it, or use a partial parcel area.
    if (lot and site['singleParcel'] and not site['landAreaSqm'] and site['floorAreaForRatioSqm']
            and lot['area'] > 0):
        floor = site['floorAreaForRatioSqm']
        if len(members) == 1 and floor != profile['floorAreaForRatioSqm']:
            return None
        source['sourceLabel'] = '건축물대장'
        return dict(source, scope='shared_parcel' if len(members) > 1 else 'site_parcel',
                    currentFar=round(100 * floor / lot['area'], 2),
                    landSqm=lot['area'], floorSqm=floor, parcelUrl=lot['url'])
    return None


def _reviewed_inventory(plan, directory, name):
    """Check every existing parcel before using municipal ground-floor-and-up totals."""
    sites = plan.get('existingSites', {})
    lots = plan.get('parcels', {})
    if not sites or sites.keys() != lots.keys() or not plan.get('siteInventoryPage'):
        return False
    for pnu, site in sites.items():
        members = [m for m in directory.values() if m['pnu'] == pnu]
        if (len(members) != 1 or members[0]['name'] != name or members[0]['households'] != site['homes']
                or not site.get('reviewedFloorSqm') or lots[pnu] <= 0
                or round(100 * site['reviewedFloorSqm'] / lots[pnu], 1) != site['currentFar']):
            return False
    return True


def with_reference_rating(scenario, entity, model, day):
    """A comparison for the published scope only. Never promote it to a site fact."""
    import apartment_development as dev
    from redevelopment_planning import official_url
    from renewal_regulatory_assessment import reconstruction_headroom, reconstruction_headroom_stars

    if (not scenario or scenario['status'] != 'illustrative'
            or scenario['baseDate'] > day.isoformat()):
        return scenario
    if not (official_url(scenario['sourceUrl']) or re.fullmatch(
            r'https://tongtong\.lh\.or\.kr/nohu/aps/10156/api/aps/ancmntPbanc/download\?pstNo=\d+&atchFileDtlId=\d+',
            scenario['sourceUrl'] or '')):
        return scenario
    bundang = entity.get('district') == '성남분당구'
    path = dev.BUNDANG_ZONES if bundang else dev.REGIONAL_ZONES
    directory = dev._zone_snapshot(path, path.stat().st_mtime_ns)['members']
    member = directory.get(scenario['apartmentId'])
    key = 'zone' if bundang else 'name'
    if (not member or member[key] != scenario['zoneNumber'] or entity.get('households') != member['households']
            or scenario['apartmentId'] != str(entity.get('apartmentId'))):
        return scenario
    pnu = member['pnu']
    group = {k: v['households'] for k, v in directory.items() if v['pnu'] == pnu}
    if any(directory[k][key] != member[key] for k in group):
        return scenario
    facts = scenario['facts']
    source = dict(sourceLabel=scenario['sourceLabel'], sourceUrl=scenario['sourceUrl'],
                  asOf=scenario['baseDate'])
    plan = {} if bundang else _regional(path, path.stat().st_mtime_ns, STANDARDS.stat().st_mtime_ns)[member[key]]
    site = plan.get('existingSites', {}).get(pnu)
    evidence = None
    if scenario.get('districtOnly'):
        if not _reviewed_inventory(plan, directory, member[key]):
            return scenario
        floor = sum(v['reviewedFloorSqm'] for v in plan['existingSites'].values())
        evidence = dict(source, scope='district_estimate', homes=plan['homes'], page=plan['siteInventoryPage'],
                        landSqm=plan['landSqm'], floorSqm=round(floor, 1),
                        currentFar=round(100 * floor / plan['landSqm'], 2))
    elif site and site.get('reviewedFloorSqm'):
        if not _reviewed_inventory(plan, directory, member[key]):
            return scenario
        evidence = dict(source, scope='reviewed_site', homes=site['homes'], currentFar=site['currentFar'],
                        page=plan['siteInventoryPage'])
    elif site and not plan.get('draft'):
        if (len(group) != 1 or site['homes'] != member['households'] or not plan.get('siteInventoryPage')
                or not site.get('landSqm') or site['landSqm'] != plan.get('parcels', {}).get(pnu)):
            return scenario
        evidence = dict(source, **site, scope='published_site', page=plan['siteInventoryPage'])
    elif site and site['homes'] == sum(group.values()) and plan.get('siteInventoryPage'):
        evidence = dict(source, **site, scope='plan_site' if len(group) == 1 else 'plan_group',
                        page=plan['siteInventoryPage'], addressPage=plan['addressPage'])
    elif not entity.get('zoneOnly'):
        evidence = _register_reference(entity, model, day, scenario, pnu, group)
    if not evidence and facts.get('districtCurrentFar') and scenario.get('inventoryPage'):
        evidence = dict(source, scope='district', page=plan.get('currentPage', scenario['inventoryPage']),
                        homes=scenario['existingHomes'], currentFar=facts['districtCurrentFar'])
    if not evidence:
        return scenario
    current, target = evidence['currentFar'], facts['standardFar']
    if type(current) not in (int, float) or not 0 < current <= 1800:
        return scenario
    growth = reconstruction_headroom(current, target)
    rating = dict(evidence, targetFar=target, growthPercent=round(growth, 2), stars=reconstruction_headroom_stars(growth),
                  affectsOverallScore=False, apartmentId=scenario['apartmentId'], zoneNumber=scenario['zoneNumber'])
    return dict(scenario, referenceRating=rating)
