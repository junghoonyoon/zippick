"""Recalculate all renewal assessments locally from one shared-source snapshot.

The historical command name is retained. No inference, API key or paid request
is used; existing raw source records remain read-only.
"""
import argparse
from collections import Counter
import datetime as dt
import json
from pathlib import Path
import shutil
import tempfile
import time


def catalogue(search):
    rows, excluded, seen = [], Counter(), set()
    for entity in search._search_entities():
        reason = ('aggregate' if entity.get('aggregate') else 'not_an_apartment' if not entity.get('apartmentId')
                  else 'duplicate_id' if entity['apartmentId'] in seen else None)
        if reason:
            excluded[reason] += 1
        else:
            seen.add(entity['apartmentId'])
            rows.append(entity)
    # Reproduce the reported complex before proceeding across all regions.
    rows.sort(key=lambda e: {'11200100000242':0,'11200100000232':1}.get(e['apartmentId'],2))
    return rows, dict(excluded)



def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--render-output',type=Path)
    parser.add_argument('--limit',type=int)
    parser.add_argument('--apartment-id',action='append',default=[])
    parser.add_argument('--as-of',type=dt.date.fromisoformat,default=dt.date.today())
    parser.add_argument('--dry-run',action='store_true')
    # Accepted for older commands, but there is no inference batching or budget.
    parser.add_argument('--only-remodeling',action='store_true')
    parser.add_argument('--batch-size',type=int,default=4)
    parser.add_argument('--workers',type=int,default=1)
    parser.add_argument('--max-requests',type=int)
    args=parser.parse_args()
    import apartment_reconstruction as r
    import real_estate_search as search
    import reconstruction_ai as ai
    import renewal_rules
    import shared_data
    import persistent_json_store as store
    source=shared_data.status()
    if source['status']!='ready': raise SystemExit('Shared source is not current: '+source['status'])
    entities,excluded=catalogue(search);total=len(entities)
    if args.apartment_id: entities=[e for e in entities if e['apartmentId'] in set(args.apartment_id)]
    if args.limit: entities=entities[:args.limit]
    start=time.monotonic();counts=Counter();regions={};rows=[];render=[]
    print(json.dumps({'stage':'common_rules','selected':len(entities),'paidCalls':0,'asOf':str(args.as_of),'sourceRevision':source.get('revision')},ensure_ascii=False),flush=True)
    root=shared_data.cache_path(r.FACT_FILE).parent.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='zippick-rule-snapshot-') as directory:
        snapshot=Path(directory)
        for name in (r.FACT_FILE,r.PLANNING_FILE,r.ORDINANCE_CHECK_FILE,r.reconstruction_project_plans.FILE,'apartment_station_distances.json','building_register_crosschecks.json','municipal_reconstruction_plans.json'):
            if (root/name).exists(): shutil.copyfile(root/name,snapshot/name)
        shared_data.cache_path=lambda name:snapshot/name
        shared_data.status=lambda:source
        for index,e in enumerate(entities):
            model=r.analyze(e,day=args.as_of);view=model['aiReview'];rating=view['rating']
            assert view['method']=='common_rules' and view['paidCalls']==0
            own=ai._development(e,args.as_of)
            counts['rating_'+rating['status']]+=1
            counts['route_'+view['routeDecision']['status']]+=1
            counts['method_'+str(view['routeDecision'].get('method'))]+=1
            counts['source_'+model['status']]+=1
            counts['level_'+str(view['possibilityDecision'].get('level'))]+=1
            region=regions.setdefault(e.get('province') or 'unknown',Counter());region['total']+=1;region[rating['status']]+=1
            rows.append({'apartmentId':e['apartmentId'],'name':e['name'],'province':e.get('province'),
                         'sourceStatus':model['status'],'aiReview':view})
            if args.render_output: render.append({'entity':e,'model':model,'own':own})
            if (index+1)%2000==0: print(json.dumps({'processed':index+1,'total':len(entities),'paidCalls':0}),flush=True)
    result={'calculationVersion':renewal_rules.VERSION,'asOf':str(args.as_of),'expectedTotal':total,'selected':len(entities),
            'processed':len(rows),'unprocessed':0,'excluded':excluded,'counts':dict(counts),
            'regions':{k:dict(v) for k,v in regions.items()},'sourceConnection':source,'sourceRevision':source.get('revision'),
            'requests':0,'paidCalls':0,'usage':{},'errors':[],'durationSeconds':round(time.monotonic()-start,2),'rows':rows}
    store.write_json_atomically(args.output,result)
    if args.render_output: store.write_json_atomically(args.render_output,render)
    print(json.dumps({k:v for k,v in result.items() if k!='rows'},ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
