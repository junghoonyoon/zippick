"""Recheck the 2026-12-25 Seoul v9 cohort against its read-only shared snapshot."""
import csv
import datetime as dt
import functools
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
import shared_data as sd

if len(sys.argv) > 1:
    sd.MIRROR_ROOT = Path(sys.argv[1])
revision = 'bef56a6b9c561387ad995300e6faeaa7a3ff7bf568761c0ec84caf97501a1e38'
if not sd.read_only() or sd.revision() != revision:
    raise SystemExit('9차 분석 당시의 공용 원본이 필요합니다.')
import real_estate_search as search
import molit_transactions as m
import apartment_identity as ai
import regional_price_index as ri
from price_evidence_review import review_trade, extra_floor_history
from price_valuation import _floor_comparison

today = dt.date(2026,12,25)
baseline = ROOT / 'outputs/seoul-v9'
out = ROOT / 'outputs/seoul-review9'
out.mkdir(exist_ok=True)
with (baseline / 'areas.csv').open(encoding='utf-8-sig') as f:
    rows = list(csv.DictReader(f))
entities = {e['apartmentId']:e for e in search.APARTMENT_MASTER if e.get('province','').startswith('서울')}
grouped = defaultdict(list)
for q in rows:
    grouped[q['고유번호']].append(q)
assert len(grouped)==7015 and len(rows)==15192
months = m._deal_months_for_day(60,today.isoformat())
assert m._deal_months(60)==months, '9차 기준월과 다릅니다.'
codes = {entities[i]['lawdCd'][:5] for i in grouped}
assert len(codes)==25
snapshot = ri.latest_snapshot()
assert snapshot
points = {k:ri.series_for_region('서울특별시 '+k,snapshot)['points'] for k in set(q['구'] for q in rows)}
# Keep the cache local to this offline run.
m._MONTH_MEMORY_CACHE_MAX=500
m.area_scope=functools.lru_cache(30000)(m.area_scope)
m._read_cached_month_memory=functools.lru_cache(450)(m._read_cached_month_memory)
for code in sorted(codes):
    for ym in months:
        if m._read_cached_month(code,ym,allow_stale=True) is None:
            raise RuntimeError((code,ym))
print('verified',len(codes)*len(months),flush=True)
for i,group in grouped.items():
    e=entities[i]
    trades=m.transactions_for_apartment_cached(ai.lookup_name(e) or e['name'],region=e['district'],
        area_label='',lookback_months=60,entity=e)
    for q in group:
        area='전용 '+q['선택㎡']+'㎡'
        assert m.area_scope(area)
        ls=[[t[k] for k in ('dealDate','exclusiveArea','dealAmountManwon','floor','dealType')]
            for t in trades if t['transactionKind']=='apartment' and m._is_market_transaction(t)
            and m._matches_area(t,area)]
        key=[q['거래일'],float(q['거래㎡']),int(q['실거래만원']),q['층'].lstrip(chr(39))]
        target=next(t for t in ls if t[:4]==key)
        assert target[0]==max(t[0] for t in ls)
        index=points[q['구']]
        review=review_trade(target,ls,index)
        previous=ls.copy()
        previous.remove(target)
        for w,start in [(6,'2026-07'),(12,'2026-01'),(24,'2025-01')]:
            pool=[t for t in previous if t[0]>=start]
            if len(pool)>=3:
                break
        info,_=_floor_comparison(dict(latestDealFloor=target[3],
            valuationTrades=[[t[0],t[2]/10000,t[3]] for t in pool]))
        n=info['sampleCount']
        own='24개월 부족' if len(pool)<3 else '층 부족' if n<3 else '확보'
        recent=sum(t[0]>='2026-07' for t in ls)
        years=Counter(t[0][:4] for t in ls if '2022'<=t[0]<'2026')
        hist=sum(v>=2 for v in years.values())
        peer=('확보' if q['주변평소차이변화%p'] else '최근 부족' if recent<2
              else '과거 부족' if hist<2 else '비교단지 부족')
        pub=bool(q['단지경쟁력']) and (today-dt.date.fromisoformat(target[0])).days<=365
        if pub:
            if (own=='확보')!=bool(q['상한억']):
                assert target[2]%100==50 and not q['9차계산'] and n==2
                q['상한억']=q['하한억']=''
                q['단지내가격']='자료 부족'
                q['가격근거']=q['근거상태']=q['보류구분']='두 가격 모두 부족'
                q['재검토']='반올림 경계에서 평가 거래 제외'
            assert (own==peer=='확보')==bool(q['9차계산'])
        extra=extra_floor_history(target,previous,index,today.isoformat(),w) if pub and own=='층 부족' else None
        q.update(직전표본수=review['count'],직전중앙만원=review['center'],감지=review['flag'],
                 지수보정차이율=review['adjusted_gap'],우선추천=bool(q['9차계산']) and not review['hold'],
                 단지근거=own if pub else q['보류구분'],기간개월=w,다른거래=len(pool),유사층=n,
                 주변근거=peer if pub else q['보류구분'],최근6개월=recent,과거충족연도=hist,
                 추가참고개월=extra[0] if extra else None,추가참고건수=extra[1] if extra else None,
                 추가참고중앙만원=extra[2] if extra else None)
        q['중앙대비%']=review['gap']
# Recheck every half-step that had an eligible band, against the common report.
# Scores are frozen for the comparison. Only show corrected evidence separately.
import search_server
for q in rows:
    q.setdefault('재검토','')
    if int(q['실거래만원']) % 100 != 50 or not (q['상한억'] or q['재검토']):
        continue
    e = entities[q['고유번호']]
    report = search_server._apartment_report(e['name'], e['district'],
        area_label='전용 '+q['선택㎡']+'㎡', entity_override=e)['report']
    assert report['latestDealDate']==q['거래일']
    val = report['valuation']
    if q['재검토']:
        assert val['status']=='unavailable' or val.get('referenceOnly') is True
        continue
    assert val.get('referenceOnly') is False
    fair = val['fairPrice']
    if (float(q['하한억']),float(q['상한억'])) != (fair['lowEok'],fair['highEok']):
        q.update(재검토='반올림 경계 가격대 재계산', 보정하한억=fair['lowEok'], 보정상한억=fair['highEok'])
assert sd.revision()==revision
with (out/'areas.csv').open('w',encoding='utf-8-sig',newline='') as f:
    writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for q in rows for k in q)))
    writer.writeheader()
    writer.writerows(rows)
print(Counter(q['감지'] for q in rows))
# Audit rank changes by budget, keeping a separate diagnostic row even for held deals.
import shutil
from html import escape

def save(name, records):
    fields = list(dict.fromkeys(k for q in records for k in q))
    with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fields)
        w.writeheader()
        w.writerows(records)

def rank(pool):
    unique={}
    for q in sorted(pool,key=lambda x:(-int(x['9차계산']),-int(x['거래일'].replace('-','')),x['고유번호'],x['선택㎡'])):
        unique.setdefault(q['고유번호'],q)
    return list(unique.values())

def table(head,g):
    def row(fields,tag):
        return '<tr>'+''.join(f'<{tag}>{escape(str(x))}</{tag}>' for x in fields)+'</tr>'
    return '<div><table>'+row(head.split(),'th')+''.join(row(x,'td') for x in g)+'</table></div>'

with (baseline/'top10.csv').open(encoding='utf-8-sig') as f:
    old=list(csv.DictReader(f))
main=[q for q in rows if q['대표']=='True']
assert len(main)==7015
save('apartments',main)
save('special',[q for q in rows if q['감지'] in ('특이 거래','우선 추천 보류')])
save('additional',[q for q in rows if q['추가참고개월']])
covered={x['고유번호'] for x in main if str(x['우선추천'])=='True'}
save('other_areas',[q for q in rows if str(q['우선추천'])=='True' and q['고유번호'] not in covered])
summary=[];tops=[];bybudget=[];parts=''
for b in (5,7,10,12,15,20,24,30):
    g=[q for q in rows if b*9800<=int(q['실거래만원'])<=b*10300]
    a=rank([q for q in g if q['9차계산']])
    z=rank([q for q in g if str(q['우선추천'])=='True'])
    def key(q):return (q['고유번호'],q['선택㎡'])
    assert list(map(key,a[:10]))==[key(q) for q in old if int(q['예산억'])==b]
    before={key(q):i for i,q in enumerate(a,1)}
    after={key(q):i for i,q in enumerate(z,1)}
    def rec(q):return dict(예산억=b,기존순위=before.get(key(q)),보완순위=after.get(key(q)),**q)
    bybudget.extend(map(rec,g))
    tops.extend(map(rec,z[:10]))
    summary.append([b,len(a),len(z),len(z[:10]),a[0]['단지명'],z[0]['단지명'],sum(bool(x['추가참고개월']) for x in g)])
    parts+=f'<section id="b{b}"><h2>{b}억 · {b*.98:g}~{b*1.03:g}억</h2>'
    parts+=table('현재 기존 단지 구 거래㎡ 실거래억 점수 감지 직전대비 지수보정후 가격자료',
        [[after[key(q)],before[key(q)],q['단지명'],q['구'],q['거래㎡'],int(q['실거래만원'])/10000,
          q['9차계산'],q['감지'],*[str(q[k])+'%' if q[k] not in ('',None) else '—' for k in ('중앙대비%','지수보정차이율')],q['근거상태']] for q in z[:10]])
    parts+='<a href="#top">예산 선택으로</a></section>'
save('top10',tops)
save('budget_areas',bybudget)
print('top',len(tops),Counter(x['감지'] for x in tops))
print('evidence',Counter(q['단지근거'] for q in main),Counter(q['주변근거'] for q in main))
print('extra',sum(bool(q['추가참고개월']) for q in rows),sum(bool(q['추가참고개월']) for q in main))
page="""<!DOCTYPE html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>집픽 | 서울 9차 검증</title>
<style>body{font:16px/1.7 system-ui;background:#f4f7fa;color:#16263b;margin:auto;padding:24px;max-width:1150px}h1{font-size:clamp(25px,4vw,38px);line-height:1.3}section{background:white;border-radius:16px;padding:18px;margin:20px 0}div{overflow:auto}table{width:100%;font-size:14px;white-space:nowrap;border-collapse:collapse}td,th{padding:11px;text-align:left;border-bottom:1px solid #e5ebf2}th{color:#435574;background:#eff4fc}a{color:#155cc1;display:inline-block;padding:8px}strong{color:#985012}h2{font-size:20px}small{color:#455d78}</style>
<main id="top"><small>집픽　/　서울 25개 구　·　2026.12.25 고정 원본　·　서비스 미적용</small>
<h1>7억에서 1위가 바뀌고 나머지 예산은 그대로예요</h1>
<p>월곡두산위브 59.855㎡는 7억 중개거래가 확인됐어요. 직전 5건 중앙값보다 35.78%, 성북구 시세를 반영해도 36.70% 낮아 81점을 유지하고 우선 추천만 보류했어요. <strong>같은 가격에 다시 살 수 있는지는 알 수 없어요.</strong></p>
<nav>"""+''.join(f'<a href="#b{x[0]}">{x[0]}억</a>' for x in summary)+'</nav>'+table('예산억 기존대상 보완대상 표시 기존1위 보완1위 추가참고평형',summary)+"""
<section><h2>실거래가와 점수는 그대로 유지했어요</h2>
<p>같은 단지와 같은 실제 면적에서 계약일 전 180일의 중개거래 3~5건을 비교했어요. 차이가 10%부터 가격 차이, 20%부터 특이 거래예요. 30% 이상이고 구별 주간 지수 보정 후에도 같은 방향으로 30% 이상이면 우선 추천을 보류해요. 지수가 없으면 30% 이상 거래는 보류해요. 표본이 부족하면 판단하지 않아요.</p>
<p>최대 구매가의 98~103%에 해당하는 거래 중 종합점수가 있는 단지에서 최고점 평형을 골랐어요. 동점은 거래일이 최근인 순서로 보고 이어서 단지 번호와 선택 면적 문자열 순으로 정렬했어요. 층과 수리 상태는 특이 거래 판정에 반영하지 않았어요.</p>
<p>기존 가격대는 최근 기간을 우선해요. 추가 참고는 그 기간 내 유사층 거래가 있는 경우에만 같은 실제 면적의 유사층 거래를 12개월 또는 24개월로 넓혀 3건 이상 확인하고 주간 지수로 보정한 중앙값이에요. 점수에는 넣지 않았어요.</p></section>
<nav>"""+''.join(f'<a href="{k}.csv">{v}</a>' for k,v in [('top10','상위 결과'),('special','20% 이상 차이'),('additional','추가 참고'),('other_areas','다른 평형'),('apartments','대표 평형'),('areas','전체 평형'),('budget_areas','예산별 전체')])+'</nav>'+parts+'</main></html>'
(out/'index.html').write_text(page)
shutil.make_archive(str(out),'zip',out)
