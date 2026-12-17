"""Reconcile complete HUB archive extracts with REB's apartment catalogue.

Run offline after extract_verified_sites.py. No API calls during report rendering.
"""
from collections import Counter, defaultdict
from datetime import date
import gzip
import json
from pathlib import Path
import re
import sys

import apartment_identity
import verified_site_ratios as sites


def number(x):
    return float(x or 0)


def clean(name):
    return re.sub('[^가-힣a-z0-9]', '', (name or '').lower()).removesuffix('아파트')


def total(rows, index):
    return round(sum(number(r[index]) for r in rows), 5)


def equal(a, b):
    return abs(number(a) - number(b)) <= 0.01


def decision_key(e, r):
    import hashlib
    q = {k: e[k] for k in ('name', 'province', 'district', 'legalDong', 'jibun', 'address', 'cortarNo')}
    candidate = {k: e[k] for k in ('province', 'district', 'legalDong', 'jibun', 'cortarNo')}
    candidate.update(name=r[7], address=r[5], households=r[40])
    return hashlib.sha256(json.dumps([q, candidate], sort_keys=True).encode()).hexdigest()


def extract(root, day):
    def read(name):
        return json.loads((root / (name + '.json')).read_text())

    entities, reb, base, lots, recaps, titles, permits, housing, buildings, complexes, land = map(
        read, ('entities', 'reb', 'base', '0305', '0302', '0303', '0101', '0201', '0202', '0212', '0215'))
    floors = read('floors')
    decisions = {}
    for line in (root / 'zpjev.jsonl').read_text().splitlines():
        item = json.loads(line)
        decisions[item['key']] = item['answer']
    owners = defaultdict(set)
    inverse = defaultdict(set)
    for i, entity in entities.items():
        for key in entity['keys']:
            owners[key].add(i)
    for key, rows in lots.items():
        for _, sub, _ in rows:
            inverse[sub].add(key)
    outcomes = {}
    records = {}

    def verify(i, e, reason):
        if e.get('sectionIdentity') or e.get('aggregate') or len(reb.get(i, [])) != 1:
            return 'identity'
        h = reb[i][0]
        hh = e.get('households')
        approval = h['사용승인일'].replace('-', '')
        if (not hh or h['단지고유번호'] != i or h['주소'] != e['address']
                or number(h['세대수']) != hh or h['사용승인일'] != e.get('approvedAt')
                or len(approval) != 8 or not approval.isdigit()):
            return 'identity'
        keys = [k for k in e['keys'] if titles.get(k)]
        if len(keys) != 1 or any(recaps.get(k) for k in e['keys'] if k not in keys):
            return 'parcel'
        key = keys[0]
        if h['필지고유번호'][:10] not in [k[:10] for k in e['keys']] or len(owners[key]) != 1:
            return 'parcel_shared'
        t = titles[key]
        g = base.get(key, [])
        c = recaps.get(key, [])
        main = [r for r in t if r[23] == '0']
        residential = [r for r in main if number(r[40]) > 0]
        if c and number(c[0][33]) == hh and total(residential, 40) != hh:
            # Some older titles include retail premises in the unit column.
            # Only separate them if the residential subset exactly reproduces the recap.
            residential = [r for r in residential if r[35] == '공동주택' or
                           '아파트' in r[36] or '공동주택' in r[36]]
        if (not residential or (not c and total(t, 40) != hh) or total(residential, 40) != hh
                or len(residential) != number(h['동수'])):
            return 'scope'
        if any(r[60] != approval or r[3] != '3' or not (r[35] == '공동주택'
                or '아파트' in r[36] or '공동주택' in r[36]) for r in residential):
            return 'date_or_use'
        if (len(c) > 1 or len(g) != len(t) + len(c) or len({r[0] for r in g}) != len(g)
                or {r[0] for r in g} != {r[0] for r in t+c} or any(not r[0] for r in g)):
            return 'register_count'
        if c and (number(c[0][33]) != hh or number(c[0][35]) != len(main)):
            return 'recap_scope'
        if c and any(r[1] != c[0][0] for r in g if r[4] != '1'):
            return 'parent'
        if not c and len(t) == 1 and g[0][1]:
            return 'parent'
        linked = defaultdict(set)
        for pk, lot, _ in lots.get(key, []):
            linked[pk].add(lot)
        related = set().union(*linked.values())
        if (any(not re.fullmatch(r'\d{19}', lot) or owners[lot] or recaps.get(lot)
                or titles.get(lot) or inverse[lot] - {key} for lot in related)
                or inverse[key] - {key} or any(len(linked[r[0]]) != number(r[17]) for r in g)
                or any(len(linked[r[0]]) != number(r[16]) for r in t)):
            return 'bylot'
        aliases = {clean(h[f]) for f in ('단지명_공시가격', '단지명_건축물대장', '단지명_도로명주소')} - {''}
        name = clean(e['name'].replace('('+e['jibun']+')', ''))
        if not name:
            return 'name'
        proof = {'identity': sites.binding(e), 'reason': reason, 'parcel': key,
                 'approval': approval, 'buildingCount': len(residential), 'lots': sorted(related),
                 'registerIds': sorted(r[0] for r in t+c), 'rebRecordHash': sites.digest(h)}
        for r in residential:
            title = clean(r[7])
            if apartment_identity.phase_conflicts(e['name'], r[7]):
                return 'phase'
            if title and (title == name or (r[22] and r[7].endswith(r[22])
                    and clean(r[7][:-len(r[22])]) == name)):
                continue
            if not title:
                if (clean(e['name']) not in aliases or not h['도로명주소']
                        or (' '+h['도로명주소']+' ') not in (' '+r[6]+' ')
                        or not r[5].endswith(' '+e['legalDong']+' '+e['jibun']+'번지')):
                    return 'anonymous'
                continue
            if (name in aliases or clean(e['name']) in aliases) and title in aliases:
                continue
            if len(t) != 1:
                return 'alias'
            d = decisions.get(decision_key(e, r), {})
            if (d.get('status') != 'matched' or d['selectedIndex'] != 0
                    or not .88 <= d['selectionProbability'] <= 1 or not .8 <= d['confidence'] <= 1):
                return 'alias'
            proof['jev'] = d
        current = c[0] if c else t[0] if len(t) == 1 else None
        start = 24 if c else 25
        values = list(map(number, current[start:start+6])) if current else []
        gross = total(t, 28)
        # Shared accessory area can be repeated on every main title.
        if c and not equal(gross, values[3]):
            repeated = {number(r[48]) for r in residential}
            if (len(repeated) == 1 and not any(r[23] == '1' for r in t)
                    and equal(gross + next(iter(repeated)), values[3])):
                gross = values[3]
        if c and (not equal(gross, values[3]) or apartment_identity.phase_conflicts(e['name'], c[0][9])):
            return 'gross_or_phase'
        approvals = permits.get(key, [])
        approved = [p for p in approvals if p[39] and approval <= p[39] <= '20261031']
        newest = max((p[39] for p in approved), default='')
        matches = [p for p in approved if p[39] == newest and number(p[31]) == hh
                   and number(p[27]) == len(main) and equal(p[24], gross)
                   and not apartment_identity.phase_conflicts(e['name'], p[2])
                   and sites.consistent(list(map(number, p[21:27])))]
        permit = matches[0] if len(matches) == 1 else None
        if len(matches) > 1 or (values and any(values[j] and abs(values[j]-number(p[21+j])) > 1
                for p in matches for j in (0, 4, 5))):
            return 'conflict'
        if values and sites.consistent(values):
            if c:
                return dict(proof, method='recap', areas=values)
            r = t[0]
            f = floors.get(r[0], {})
            accessory = (number(r[47]) > 0 and number(r[48]) > 0
                         and equal(f.get('main1'), r[48])
                         and equal(f.get('level20'), values[4])
                         and (equal(f.get('gross'), values[3]) or
                              equal(f.get('gross', 0)-f.get('level30', 0), values[3])))
            if accessory:
                proof['floorCheck'] = f
            if (not number(r[43]) or values[5] > values[2]*(number(r[43])+1)
                    or any(r[j] != '0' for j in (47, 48)) and not (permit or accessory)):
                return 'accessory_or_floors'
            if permit:
                proof['permitId'] = permit[0]
            return dict(proof, method='sole', areas=values)
        if (permit and current and not any(p[38] > newest or p[39] > newest for p in approvals)
                and (permit[20] != '신축' or permit[39] == approval)
                and (not permit[2] or clean(permit[2]) in aliases | {name})
                and number(permit[28]) == number(current[36 if c else 47])
                and not values[5] and all(not values[j] or abs(values[j]-number(permit[21+j])) <= 1
                                          for j in (0, 1, 2, 4))):
            return dict(proof, method='permit', areas=list(map(number, permit[21:27])),
                        permitId=permit[0], permitDate=newest, kind=permit[20])
        if (len(t) > 1 and all(r[23]=='0' and number(r[40]) > 0 for r in t) and len({r[25] for r in t}) == 1 and len({r[1] for r in g if r[4] != '1'}) == 1
                and len({tuple(sorted(linked[r[0]])) for r in t}) == 1 and equal(total(t, 28), gross)
                and all(r[47] == r[48] == '0' and sites.consistent(list(map(number, r[25:31]))) for r in t)):
            area = number(t[0][25])
            numerator, footprint = total(t, 29), total(t, 26)
            calculated = [area, footprint, footprint*100/area, gross, numerator, numerator*100/area]
            if sites.consistent(calculated) and (not c or all(not values[j] or
                    abs(values[j]-calculated[j]) <= 1 for j in range(6))):
                return dict(proof, method='titles', areas=calculated)
        if values and values[5]:
            return 'inconsistent_ratio'
        numerator = total(t, 29)
        footprint = total(t, 26)
        if not numerator or not footprint or any(not number(r[29]) for r in residential):
            return 'area_missing'
        if c and equal(gross, total(t, 28)) and values[0] and all(number(r[29]) for r in main) and all(
                number(r[29]) or (r[23] == '1' and not number(r[43])) for r in t):
            area = values[0]
            calculated = [area, footprint, footprint*100/area, gross, numerator, numerator*100/area]
            if (sites.consistent(calculated) and all(not values[j] or equal(values[j], calculated[j])
                    for j in (1, 4)) and (not values[2] or abs(values[2]-calculated[2]) <= 1)):
                return dict(proof, method='titles', areas=calculated)
        # Require two independently reported sets of building areas and the same site totals.
        projects = [p for p in housing.get(key, []) if p[27] == approval and number(p[17]) == hh
                    and number(p[15]) == len(main) and equal(p[16], gross) and not p[22]]
        if len(projects) != 1:
            return 'housing'
        project = projects[0]
        components = [r for r in buildings.get(key, []) if r[1] == project[0]]
        site = [r for r in land.get(key, []) if r[0] == project[0] and r[1] == '1']
        if (len(site) != 1 or len(components) != len(t) or len(set(r[0] for r in components)) != len(t)
                or Counter(tuple(map(number, r[31:33]+r[34:35])) for r in components)
                != Counter(tuple(map(number, r[26:27]+r[28:30])) for r in t)):
            return 'housing_details'
        managed = complexes.get(key, [])
        areas = {(r[0], number(r[24])) for r in managed if equal(r[25], gross)
                 and equal(r[26], footprint) and number(r[24]) > 0}
        if len(areas) != 1 or (not c and len({r[1] for r in g}) != 1):
            return 'housing_land'
        pk, area = areas.pop()
        if any(r[0] == pk and (not equal(r[24], area) or not equal(r[25], gross)) for r in managed):
            return 'housing_land'
        calculated = [area, footprint, footprint*100/area, gross, numerator, numerator*100/area]
        if not sites.consistent(calculated) or (values and any(values[j] and
                abs(values[j]-calculated[j]) > 1 for j in (0, 1, 2, 4, 5))):
            return 'housing_conflict'
        return dict(proof, method='housing', areas=calculated, housingId=project[0], complexId=pk)

    for item in read('zpnew_base')['records']:
        fact = item['currentFloorAreaRatio']
        if fact['status'] == 'confirmed':
            continue
        i = item['identity']['apartmentId']
        if not i:
            continue
        reason = fact.get('reason')
        result = (verify(i, entities[i], reason) if reason in
                  ('no_records', 'official_value_missing', 'identity_unverified') else reason)
        if isinstance(result, dict):
            result['binding'] = sites.source_digest(entities[i], day)
            if result['binding']:
                records[i] = result
                outcomes[i] = result['method']
            else:
                outcomes[i] = 'live_source'
        else:
            outcomes[i] = result
    (root / 'verified_outcomes.json').write_text(json.dumps(outcomes))
    return records


if __name__ == '__main__':
    root = Path(sys.argv[1])
    records = extract(root, date.fromisoformat(sys.argv[2]))
    doc = dict(version=1, registerDate='2026-10-31', published='2026-11-20', rebDate='2026-08-31',
               sources=json.loads((root/'site_sources.json').read_text()), records=records, sha256=sites.digest(records))
    Path(sys.argv[3]).write_bytes(gzip.compress(json.dumps(doc, ensure_ascii=False,
        sort_keys=True, separators=(',', ':')).encode(), mtime=0))
    print(len(records), Counter(r['method'] for r in records.values()),
          sum('jev' in r for r in records.values()))
    print(Counter(json.loads((root / 'verified_outcomes.json').read_text()).values()))
