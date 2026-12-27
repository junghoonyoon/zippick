"""Backtest the 2026-12-25 Seoul v9 cohort against its read-only shared snapshot."""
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
baseline = ROOT / 'outputs/seoul-review9'
out = ROOT / 'outputs/seoul-price-test'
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
sequences={}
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
        sequences[(i,q['선택㎡'])]=ls
assert sd.revision()==revision
from statistics import mean,median
from bisect import bisect_right
from functools import lru_cache
from math import ceil, floor
from price_evidence_review import extra_floor_history

@lru_cache(None)
def day(d):return dt.date.fromisoformat(d)
@lru_cache(None)
def month(d):return day(d).year*12+day(d).month
dates={k:[x[0] for x in v] for k,v in points.items()}
@lru_cache(None)
def ix(reg,d,lag=0):
    n=bisect_right(dates[reg],(day(d)-dt.timedelta(days=lag)).isoformat())-1
    if n>=0 and (day(d)-day(dates[reg][n])).days<=21:
        return float(points[reg][n][1])

def band(vals,ages,months,center=None):
    a=sorted((v,10 if d<=30 else 7 if d<=90 else 4) for v,d in zip(vals,ages))
    if len(a)>=10:
        trim=len(a)//10
        a=a[trim:-trim]
    def quantile(p):
        goal=sum(w for v,w in a)*p
        for v,w in a:
            goal-=w
            if goal<=0:return round(v/10000,2)*10000
    c=center or quantile(.5)
    width=(.04 if len(vals)>=10 else .05 if len(vals)>=5 else .07)+{6:0,12:.02,24:.04}[months]
    return c,min(quantile(.25),c*(1-width)),max(quantile(.75),c*(1+width))

def evaluate(reg,t,seq,delay=0,forced=None,mask=False):
    d,area,y,fl,_=t
    f=int(fl or 0)
    if f<=0:return dict(kind='층 미확인')
    past=[x for x in seq if x[0]<d and (day(d)-day(x[0])).days>delay and month(d)-month(x[0])<24 and x[4]=='중개거래']
    def close(x):
        h=int(x[3] or 0)
        return 1<=h<=3 if f<=3 else h>3 and abs(h-f)<=3
    def window(w):return [x for x in past if month(d)-month(x[0])<w]
    for w in (6,12,24):
        pool=window(w)
        if len(pool)>=3:break
    regular=[x for x in pool if close(x)]
    exact=[x for x in past if x[1]==area and close(x)]
    anchor=[x for x in exact if month(d)-month(x[0])<w]
    kind='기본'
    if forced or mask or len(regular)<3:
        kind='보강'
        if mask:
            if len(regular)<3 or len(anchor)<3 or w>=24:return dict(kind='가림 불가')
            exact=anchor[:2]+[x for x in exact if month(d)-month(x[0])>=w]
        if not forced:
            if len(pool)<3:return dict(kind='기간 거래 부족')
            if not anchor or w>=24:return dict(kind='유사층 부족')
        for mth in ([forced] if forced else [12,24]):
            sample=[x for x in exact if month(d)-month(x[0])<mth]
            if mth>w and len(sample)>=3:break
        if len(sample)<3:return dict(kind='유사층 부족')
    else:sample=regular;mth=w
    end=ix(reg,d,7)
    def adjust(tr):
        # Neither endpoint may use an index reading after the information cutoff.
        cutoff=(day(d)-dt.timedelta(days=7)).isoformat()
        ratios=[ix(reg,min(x[0],cutoff)) for x in tr]
        if not end or not all(ratios) or end>2*min(ratios):return None
        return [x[2]*end/i for x,i in zip(tr,ratios)]
    vals=adjust(sample)
    if not vals:return dict(kind='지수 부족')
    ages=[(day(d)-day(x[0])).days for x in sample]
    assert min(ages)>delay
    c,l,h=band(vals,ages,mth,median(vals) if kind=='보강' else None)
    base=adjust(pool)
    return dict(kind=kind,w=mth,n=len(vals),pred=round(c),lo=round(l),hi=round(h),
                err=abs(c/y-1)*100,bias=(c/y-1)*100,hit=int(l<=y<=h),width=(h-l)/c*100,
                naive=abs(median(x[2] for x in sample)/y-1)*100,
                recent=abs(median(base)/y-1)*100 if base else None,
                low=f<=3,anchor=len(anchor))
def summary(g):
    errors=sorted(x['err'] for x in g)
    if not errors:return [0]+['—']*9
    return [len(g),*[round(x,2) for x in (median(errors),mean(errors),errors[ceil(len(g)*.9)-1],100*mean(e<=10 for e in errors),100*mean(e>=20 for e in errors),mean(x['bias'] for x in g),100*mean(x['hit'] for x in g),mean(x['width'] for x in g),median(x['naive'] for x in g))]]
events=[];additional=[];masked=[];latest=[];seen=set()
for q in rows:
    i,r=q['고유번호'],q['구']
    seq=sequences[i,q['선택㎡']]
    first=next(t for t in seq if t[:4]==[q['거래일'],float(q['거래㎡']),int(q['실거래만원']),q['층'].lstrip(chr(39))])
    def test(t):
        return dict(id=i,reg=r,name=q['단지명'],area=t[1],date=t[0],price=t[2],floor=t[3],**evaluate(r,t,seq))
    latest.append(test(first))
    if q['추가참고개월']:
        extra=extra_floor_history(first,seq,points[r],'2026-12-25',int(q['기간개월']))
        assert extra==tuple(int(q[k]) for k in ['추가참고개월','추가참고건수','추가참고중앙만원'])
        direct=evaluate(r,first,seq,forced=extra[0])
        strict=evaluate(r,first,seq,delay=30)
        additional.append(dict(q=q,base=test(first),direct=direct,delay=strict))
    duplicates=Counter()
    for j,t in enumerate(seq):
        if t[0]<'2025' or t[4]!='중개거래':continue
        # Overlapping selection ranges must not count one sale twice.
        k=(i,*t,duplicates[tuple(t)])
        duplicates[tuple(t)]+=1
        if k in seen:continue
        seen.add(k)
        item=test(t)
        events.append(item)
        if item['kind']=='기본':
            alternative=evaluate(r,t,seq,mask=True)
            if 'err' in alternative:masked.append((item,alternative))
assert len(additional)==1311
for g in [latest,events,[x['base'] for x in additional],[x['direct'] for x in additional],[x['delay'] for x in additional]]:
    print(len(g),Counter(x['kind'] for x in g))
    for kind in ['기본','보강']:
        z=[x for x in g if x['kind']==kind]
        if z:print(kind,summary(z))
for g in zip(*masked):print('mask',summary(g))
from price_evidence_review import adjusted_prices
def score(q,d,l,h):
    z=(2*d-l-h)/(h-l)
    local=(min(100,90+100*(1-d/l)) if d<l else max(0,25-250*(d/h-1)) if d>h else 60-z*(30 if z<0 else 35))
    s=float(q['주변평소차이변화%p'])
    peer=min(100,max(0,60-s*(4 if s<0 else 6)))
    return floor(.7*float(q['단지경쟁력'])+.15*(peer+local)-min(15,max(0,100*(d/h-1)))+.50000000001)
def simulate(x):
    q=x['q']
    ls=sequences[q['고유번호'],q['선택㎡']]
    date='2026-12-25'
    f=int(q['층']);w=int(q['추가참고개월'])
    similar=[t for t in ls if t[0]<q['거래일'] and t[1]==float(q['거래㎡']) and t[4]=='중개거래'
             and month(date)-month(t[0])<w and (1<=int(t[3] or 0)<=3 if f<=3 else int(t[3] or 0)>3 and abs(int(t[3])-f)<=3)]
    vals=adjusted_prices(similar,date,points[q['구']])
    assert round(median(vals))==int(q['추가참고중앙만원'])
    c,l,h=band(vals,[(day(date)-day(t[0])).days for t in similar],w,median(vals))
    d=int(q['실거래만원'])
    x.update(mid=round(c),lower=round(l),upper=round(h),level='쌈' if d<l else '비쌈' if d>h else '적정')
    if not q['주변평소차이변화%p']:return
    s=float(q['주변평소차이변화%p'])
    x.update(sim=score(q,d,l,h),conflict=(s>3 and d<l) or (s< -3 and d>h),
             minus=score(q,d,.95*l,.95*h),plus=score(q,d,1.05*l,1.05*h))
    assert x['minus']<=x['sim']<=x['plus']
for x in additional:simulate(x)
sim=[x for x in additional if 'sim' in x]
for g in [sim,[x for x in sim if x['q']['추가참고개월']=='12'],[x for x in sim if x['q']['추가참고개월']=='24']]:
 print('sim',len(g),sum(x['conflict'] for x in g),sum(x['q']['감지']=='우선 추천 보류' for x in g))
 for k in (65,80):print(k,*[sum(x[v]>=k for x in g) for v in ['minus','sim','plus']],sum(x['minus']<k<=x['plus'] for x in g))
 print('10pt',sum(x['plus']-x['minus']>=10 for x in g))
print('examples')
for x in sorted([x for x in sim if 'err' in x['direct']],key=lambda x:-x['direct']['err'])[:5]:
 q=x['q'];print(q['단지명'],q['거래㎡'],q['거래일'],q['실거래만원'],x['direct']['pred'],x['direct']['err'],x['sim'],q['감지'])
for x in [v for v in sim if v['sim']>=80 and (v['minus']<70 or v['conflict'] or v['direct'].get('err',0)>20)][:6]:
 print(x['q']['단지명'],x['q']['거래㎡'],x['q']['실거래만원'],x['mid'],x['sim'],x['minus'],x['conflict'],x['direct'].get('err'))
def key(q):return q['고유번호'],q['선택㎡']
def trial(q):
 return int(q['9차계산']) if q['9차계산'] else sim_map[key(q)]['sim']
sim_map={key(x['q']):x for x in sim}
def rank(g):
 z={}
 for q in sorted(g,key=lambda q:(-trial(q),-int(q['거래일'].replace('-','')),key(q))):z.setdefault(q['고유번호'],q)
 return list(z.values())
res=[]
for b in [5,7,10,12,15,20,24,30]:
 g=[q for q in rows if b*9800<=int(q['실거래만원'])<=b*10300 and q['감지']!='우선 추천 보류']
 a=rank([q for q in g if q['9차계산']]);z=rank([q for q in g if q['9차계산'] or key(q) in sim_map])
 res.append([b,len(a),len(z),sum(key(q) in sim_map for q in z[:10]),a[0]['단지명'],z[0]['단지명'],trial(z[0])])
print(res)
import json,shutil
from html import escape
def save(name,head,records):
    with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        labels=head.split()
        writer.writerow(labels)
        for values in records:
            assert len(labels)==len(values)
            writer.writerow([round(v,4) if isinstance(v,float) else "'"+v if isinstance(v,str) and v.startswith(('=','+','@','-')) else v for v in values])
cols='reg name id area floor date price kind w n pred lo hi err bias hit naive recent'.split()
for name,g in [('transactions',events),('latest',latest)]:
    save(name,'구 단지 고유번호 거래㎡ 층 계약일 실제만원 방법또는제외사유 개월 표본 예측만원 하한만원 상한만원 절대오차율% 부호오차율% 가격대포함 미보정오차율% 최근전체층오차율%',([x.get(k) for k in cols] for x in g))
save('paired','구 단지 고유번호 거래㎡ 층 계약일 실제만원 기본예측만원 보강예측만원 기본오차율% 보강오차율%',([a[k] for k in cols[:7]]+[a['pred'],b['pred'],a['err'],b['err']] for a,b in masked))
full=[]
for x in additional:
    q=x['q']
    full.append([q[k] for k in '구 단지명 고유번호 선택㎡ 거래㎡ 거래일 실거래만원 추가참고개월 추가참고건수'.split()]+[x['direct'].get(k) for k in ('pred','err','lo','hi','kind')]+[x['base']['kind'],x['base'].get('err'),x['delay']['kind'],x['delay'].get('err'),q['감지'],q['단지경쟁력'],q['주변평소차이변화%p']]+[x.get(k) for k in ('mid','lower','upper','level','sim','minus','plus','conflict')])
save('additional','구 단지 고유번호 선택㎡ 거래㎡ 거래일 실제만원 보강개월 현재표본 계약시점예측만원 오차율% 계약시점하한만원 계약시점상한만원 고정기간결과 당시선택방식 당시선택오차율% 신고지연방식 신고지연오차율% 특이거래 단지경쟁력 주변차이%p 현재중앙만원 가정하한만원 가정상한만원 가정구간 가정점수 가격대5%하향시 가격대5%상향시 충돌',full)
def subset(g,kind):
    return [x for x in g if x['kind']==kind]
def agg(label,g):return [label]+summary(g)
stats=[agg(k,subset(events,k)) for k in ['기본','보강']]
stats.extend(agg('같은 거래 '+label,list(g)) for label,g in zip(['기본','가림'],zip(*masked)))
for w in (12,24,None):
    stats.append(agg(f'{w}개월' if w else '전체 보강 검증',[x['direct'] for x in additional if (not w or int(x['q']['추가참고개월'])==w) and 'err' in x['direct']]))
stats.extend([agg('계약 당시 보강',subset([x['base'] for x in additional],'보강')),agg('30일 지연 보강',subset([x['delay'] for x in additional],'보강'))])
for label,g in [('최근',latest),('2025',[x for x in events if x['date']<'2026']),('2026',[x for x in events if x['date']>='2026'])]+[(k,[x for x in events if x['reg']==k]) for k in sorted(points)]:
    for k in ['기본','보강']:stats.append(agg(label+' '+k,subset(g,k)))
sh='조건 거래수 중앙오차% 평균오차% 90백분위오차% 10%이내비율 20%이상비율 평균방향% 가격대포함률% 평균가격대폭% 지수미보정중앙오차%'
save('stats',sh,stats)
rh='예산억 기존대상 가정대상 신규상위건수 기존1위 가정1위 가정1위점수'
save('budgets',rh,res)
def table(h,g):
    def line(a,t):return '<tr>'+''.join(f'<{t}>{escape(str(x))}</{t}>' for x in a)+'</tr>'
    return '<div class="scroll"><table>'+line(h.split(),'th')+''.join(line(x,'td') for x in g)+'</table></div>'
def small(g):return table('조건 거래수 중앙오차 평균오차 10%이내 20%이상 가격대포함',[[x[0],f'{x[1]:,}']+[str(x[i])+'%' for i in [2,3,5,6,8]] for x in g])
page="""<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>집픽 | 서울 가격 검증</title>
<style>body{font:16px/1.65 system-ui;color:#162537;background:#f2f5fb;max-width:1080px;margin:auto;padding:24px}h1{font-size:clamp(24px,4vw,36px);line-height:1.35}section{background:white;border-radius:18px;padding:18px;margin:18px 0}h2{font-size:21px}td,th{font-size:14px;padding:10px;border-bottom:1px solid #e3eaf2;text-align:right;white-space:nowrap}table{border-collapse:collapse;width:100%}td:first-child,th:first-child{text-align:left}th{background:#f4f8ff}strong,a,summary{color:#155aba}a{display:inline-block;padding:8px}.scroll{overflow:auto}small{color:#566883}input,select{padding:10px;border:1px solid #afc3da;border-radius:8px;font:inherit;max-width:94%}summary{cursor:pointer}</style>
<main><small>집픽　/　서울 25개 구 · 2026.12.25 고정 자료 · 서비스 미적용</small>
<h1>보강 가격은 참고용으로 두는 편이 안전해요</h1>
<p>보강 가격을 9차에 넣을 수 있는 906개 평형 중 103개가 80점 이상이에요. 가격대가 5%만 내려가도 80점 이상은 53개로 줄어요. 가격대가 높게 잡히면 실제보다 저렴해 보일 수 있어요.</p>
<section><h2>같은 거래에서도 최근 거래를 가리면 오차가 커져요</h2>"""+small(stats[:4])+"""
<p>2025년부터 2026년 12월 25일까지 거래 중 131,024건을 검사했어요. 65,640건에서 가격을 계산했고 65,384건은 거래·층·지수 자료가 부족했어요. 기본과 보강의 대상이 달라 같은 거래로도 시험했어요. 최근 동일 면적·비슷한 층 거래를 두 건만 남긴 뒤 과거 자료를 더했어요.</p>
<p>오차는 예측값과 실제 거래가 차이를 실제 거래가로 나눈 절댓값이에요. 중앙오차가 5%라면 절반의 거래가 5% 이내로 맞았다는 뜻이에요. 가격대가 넓으면 포함률도 높아질 수 있어요.</p><details><summary>연도별·구별 결과</summary>"""+small(stats[11:])+"""</details></section>
<section><h2>추가 1,311개 중 1,244개에서 계약 시점 가격을 계산했어요</h2>"""+small(stats[4:9])+"""
<p>기존 보강 기간을 고정하고 계약일 이전 거래로 다시 계산했어요. 67개는 당시 지수가 부족했어요. 계약 당시의 조건으로 기간까지 다시 고르면 202개는 기본, 1,049개는 보강, 60개는 계산 보류예요. 30일 지연은 직전 30일 거래를 전부 뺀 경우예요.</p>
<p>아래 예측가는 계약 시점 기준이고, 가정 점수는 12월 25일 기준이에요. 주변 가격 근거가 없으면 점수는 비워뒀어요.</p>
<input id="q" placeholder="구 또는 단지 이름" aria-label="단지 검색"> <select id="filter" aria-label="결과 필터"><option>전체</option><option>12개월</option><option>24개월</option><option>오차 20% 이상</option><option>가정 80점 이상</option><option>신호 충돌</option><option>지수 부족</option></select><p id="count"></p><div class="scroll"><table><thead><tr><th>단지</th><th>구</th><th>거래㎡</th><th>기간</th><th>계약일</th><th>실제 억</th><th>예측 억</th><th>오차</th><th>가정 점수</th></tr></thead><tbody id="body"></tbody></table></div><button id="more">30개 더 보기</button></section>
<section><h2>점수에 넣으면 8개 예산 중 4개에서 1위가 바뀌어요</h2>"""+table(rh,res)+"""
<p>특이 거래 보류 기준과 예산 98~103%를 유지했어요. 신규 상위 건수는 보강 평형이 상위 10곳 안에 들어간 수예요. 가격대와 점수를 시험한 결과이며 실제 추천이 아니에요.</p></section>
<section><h2>검증 방법과 한계</h2><p>기본은 6·12·24개월 순으로 비교 거래가 3건 이상인 가장 최근 기간을 고르고 1~3층 또는 4층 이상에서 앞뒤 3층을 비교했어요. 보강은 같은 실제 면적의 비슷한 층에서 최근 거래 한 건 이상과 총 3건 이상을 요구했어요. 구별 주간 지수는 계약일 7일 전까지만 사용했어요.</p>
<p>기본은 최근 거래 가중 중앙값, 보강은 지수 보정 후 중앙값이에요. 가격대는 25~75백분위에 기존 표본 수와 기간별 최소 폭을 적용한 시험값이에요. 실제 신고 시각과 당시 지수 수정 이력은 없어 완전한 실시간 재현은 어려워요. 현재 남은 계약을 기준으로 검사했고 층 외에 내부 수리, 조망 등은 통제하지 않았어요.</p>"""+''.join(f'<a href="{k}.csv">{v}</a>' for k,v in [('additional','1,311개 상세'),('stats','통계'),('transactions','검사 거래'),('paired','동일 거래 실험'),('latest','최신 평형'),('budgets','예산별 비교')])+"""</section></main><script>
const rows="""+json.dumps([[x[i] for i in (1,0,4,7,5,6,9,10,25,28)] for x in full],ensure_ascii=False).replace('<','\\u003c')+""";
const $=id=>document.getElementById(id);let n=30;
function paint(){
const query=$('q').value.replaceAll(' ','');const i=$('filter').selectedIndex;
const g=rows.filter(x=>(x[0]+x[1]).replaceAll(' ','').includes(query)&&[true,x[3]==12,x[3]==24,x[7]>=20,x[8]>=80,x[9],x[7]==null][i]).sort((a,b)=>b[7]-a[7]);
$('count').textContent=g.length+'개 · 오차 큰 순';$('body').replaceChildren();
for(const x of g.slice(0,n)){const tr=$('body').insertRow();for(const v of [...x.slice(0,5),x[5]/10000,x[6]==null?'—':x[6]/10000,x[7]==null?'—':x[7].toFixed(1)+'%',x[8]??'—'])tr.insertCell().textContent=v}
$('more').hidden=n>=g.length}
$('filter').onchange=$('q').oninput=()=>{n=30;paint()};$('more').onclick=()=>{n+=30;paint()};paint()
</script></html>"""
(out/'index.html').write_text(page)
shutil.make_archive(str(out),'zip',out)
