"""Review low-floor estimates and price intervals on the 2026-12-25 Seoul v9 cohort against its read-only shared snapshot."""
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
out = ROOT / 'outputs/seoul-e-review'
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

def score(q,d,l,h):
    z=(2*d-l-h)/(h-l)
    local=(min(100,90+100*(1-d/l)) if d<l else max(0,25-250*(d/h-1)) if d>h else 60-z*(30 if z<0 else 35))
    s=float(q['주변평소차이변화%p'])
    peer=min(100,max(0,60-s*(4 if s<0 else 6)))
    return floor(.7*float(q["단지경쟁력"])+.15*(peer+local)-min(15,max(0,100*(d/h-1)))+.50000000001)
def key(q):return q['고유번호'],q['선택㎡']

modes='ABCDEF'
def level(f):
    return bisect_right((2,3,4,7,11,16), f)

# Estimate typical floor premiums from prior-year matched apartment, area and quarter.
training=defaultdict(lambda:defaultdict(list))
cases=[]
seen=set()
for q in rows:
    duplicates=Counter()
    for t in sequences[key(q)]:
        if t[4]!='중개거래':continue
        identity=(q['고유번호'],*t,duplicates[tuple(t)])
        duplicates[tuple(t)]+=1
        if identity in seen:continue
        seen.add(identity)
        d,a,y,fl,_=t
        if d>='2025':cases.append((q,t))
        if '2023'<=d<'2026' and int(fl or 0)>0:
            training[(q['고유번호'],a,d[:4],(day(d).month-1)//3)][level(int(fl))].append(y)
pairs=defaultdict(list)
for (_,_,yr,_),bins in training.items():
    ref=bins.get(3,[])+bins.get(4,[])
    if ref:
        for k,v in bins.items():pairs[int(yr)+1,k].append(median(v)/median(ref))
prem={k:median(v) for k,v in pairs.items()}
print('premiums',prem,flush=True)

def evaluate(q,t,asof=False,lag=0):
    d,a,y,fl,_=t
    reg=q['구']
    f=int(fl or 0)
    if f<=0:return None
    end='2026-12-25' if asof else d
    cutoff=(day(end)-dt.timedelta(days=0 if asof else 7)).isoformat()
    current=ix(reg,cutoff)
    if not current:return None
    past=[]
    removed=False
    for x in sequences[key(q)]:
        if x[4]!='중개거래' or month(end)-month(x[0])>=24:continue
        if asof:
            if x==t and not removed:
                removed=True
                continue
            if x[0]>d:continue
        elif (day(d)-day(x[0])).days<=lag:continue
        past.append(x)
    for w in (6,12,24):
        pool=[x for x in past if month(end)-month(x[0])<w]
        if len(pool)>=3:break
    if len(pool)<3:return None
    s=[x for x in pool if int(x[3] or 0)>0]
    if len(s)<3:return None
    ratios=[ix(reg,min(cutoff,x[0])) for x in s]
    if not all(ratios) or current>2*min(ratios):return None
    vals=[x[2]*current/b for x,b in zip(s,ratios)]
    vals=[v*prem[day(end).year,level(f)]/prem[day(end).year,level(int(x[3]))] for x,v in zip(s,vals)]
    ages=[(day(end)-day(x[0])).days for x in s]
    c,l,h=band(vals,ages,w)
    if asof:
        age=(day(end)-day(d)).days
        half=(.04 if len(s)>=10 else .05 if len(s)>=5 else .07)+{6:0,12:.02,24:.04}[w]
        half+=.01*(age>60)+min(.04,max(0,age-120)/9000)
        l,h=round(min(l,c*(1-half))/10000,2)*10000,round(max(h,c*(1+half))/10000,2)*10000
    lows=[v for x,v in zip(s,vals) if int(x[3])<=3]
    same=[v for x,v in zip(s,vals) if int(x[3])==f]
    # As in E, every comparison is in target-floor prices.
    return dict(c=c,l=l,h=h,n=len(s),low=f<=3,nlow=len(lows),same=len(same),
                local=median(lows) if lows else None,exact=median(same) if same else None,
                cur=end,w=w,y=y)
def latest(q):
    return next(x for x in sequences[key(q)] if x[:4]==[q['거래일'],float(q['거래㎡']),int(q['실거래만원']),q['층'].lstrip(chr(39))])
actual=[(q,t,evaluate(q,t)) for q,t in cases]
latest_cases=[(q,latest(q)) for q in rows]
recent=[(q,t,evaluate(q,t)) for q,t in latest_cases]
delayed=[(q,t,evaluate(q,t,lag=30)) for q,t in cases if t[0]>='2026']
now=[(q,t,evaluate(q,t,True)) for q,t in latest_cases if q['단지경쟁력'] and q['주변평소차이변화%p'] and q['감지']!='우선 추천 보류' and (today-day(t[0])).days<=365]
allok=[v for v in actual if v[2]]
train=[x for q,t,x in allok if t[0]<'2026']
test=[v for v in allok if v[1][0]>='2026']
def center(x,method):
    c=x['c']
    if not x['low'] or not x['nlow']:return c
    n=x['nlow']
    anchor=x['local']
    if method=='보완' and n>=3:return c
    wt={'보완':.15 if n==1 else .25,'기존':0,'소폭':n/(n+6),'혼합':n/(n+3),'우선':.6 if n>=3 else .25 if n==2 else .15,'저층만':1}[method]
    if wt==0:return c
    return round((c+wt*(anchor-c))/100)*100
def errors(xs,m):
    e=[abs(center(x,m)-x['y'])/x['y']*100 for x in xs]
    return [len(e),round(mean(e),4),round(median(e),4),round(100*mean(v<=10 for v in e),3),round(100*mean(v>=20 for v in e),3)]
variants=['기존','소폭','혼합','우선','저층만']
def category(x):
    return '저층' if x['low'] else '일반'
def quantile(g,p):return sorted(g)[ceil(len(g)*p)-1]
def fit(g,method):
    residuals=defaultdict(list)
    for x in g:
        c=center(x,method)
        residuals[category(x)].append(abs(x['y']/c-1))
    return {k:ceil(quantile(v,.8)*200)/200 for k,v in residuals.items()}
method='보완'
width=fit(train,method)
print('width',width)
def bounds(x,typ):
    if typ=='기존':return x['c'],x['l'],x['h']
    c=center(x,method if typ!='폭만' else '기존')
    a=width[category(x)] if typ!='층만' else 0
    return c,min(x['l']+c-x['c'],c*(1-a)),max(x['h']+c-x['c'],c*(1+a))
def measures(g,typ):
    err=[];hit=[];widths=[];loss=[];low=[];high=[]
    for q,t,x in g:
        c,l,h=bounds(x,typ)
        y=t[2]
        err.append(abs(c-y)*100/y)
        hit.append(l<=y<=h)
        low.append(y<l);high.append(y>h)
        widths.append((h-l)/c*100)
        loss.append((h-l+10*max(l-y,y-h,0))/y*100)
    return [len(err)]+[round(v,3) for v in (median(err),mean(err),mean(z<=10 for z in err)*100,mean(z>=20 for z in err)*100,mean(hit)*100,mean(widths),mean(loss),mean(low)*100,mean(high)*100)]
groups={'2026 전체':test,'1~3층':[v for v in test if v[2]['low']],'4층 이상':[v for v in test if not v[2]['low']],'저층 표본 0':[v for v in test if v[2]['low'] and not v[2]['nlow']],'저층 표본 1~2':[v for v in test if v[2]['low'] and v[2]['nlow'] in (1,2)],'저층 표본 3 이상':[v for v in test if v[2]['low'] and v[2]['nlow']>=3],'소단지':[v for v in test if 0<int(v[0]['세대수'] or 0)<=120],'신고지연':[v for v in delayed if v[2]],'추가1311':[v for v in recent if v[0]['추가참고개월'] and v[2]],'2025 기준설정':[v for v in allok if v[1][0]<'2026']}
for label,g in groups.items():print(label,measures(g,'기존'),measures(g,'보완'))
print('low comparisons',[(k,errors([x for q,t,x in groups['1~3층']],k)) for k in variants])
def current(v):
    q,t,x=v
    for k in ('기존','보완','폭만','층만'):
        c,l,h=bounds(x,k)
        l=round(l/100)*100;h=round(h/100)*100
        d=t[2];s=float(q['주변평소차이변화%p'])
        x[k]=(score(q,d,l,h),l,h,('쌈' if d<l else '비쌈' if d>h else '적정'),(s>3 and d<l) or (s< -3 and d>h))
    x['hold']=x['low'] and not x['nlow']
eligible=[v for v in now if v[2]]
for v in eligible:current(v)
budgets=[5,7,10,12,15,20,24,30]
def rank(g,k,hold=False):
    order={}
    for q,t,x in sorted(g,key=lambda v:(-v[2][k][0],-int(v[1][0].replace('-','')),key(v[0]))):
        if not hold or not x['hold']:order.setdefault(q['고유번호'],(q,t,x))
    return list(order.values())
compare={}
def desc(v,k):
    q,t,x=v
    return (q['단지명'],t[3],t[2],x[k][0],x['nlow'],x['n'],q['감지'])
for b in budgets:
    g=[v for v in eligible if b*9800<=v[1][2]<=b*10300]
    a=rank(g,'기존');z=rank(g,'보완',True);u=rank(g,'보완')
    compare[b]=(a,z,u)
    print(b,len(a),len(z),len({key(q)[0] for q,t,x in a[:10]}&{key(q)[0] for q,t,x in z[:10]}),desc(a[0],'기존'),desc(z[0],'보완'),desc(u[0],'보완'))
for idx,k in [(0,'기존'),(1,'보완'),(2,'보완')]:
    tops=[v for b in budgets for v in compare[b][idx][:10]]
    print(idx,'top',Counter(q['감지'] for q,t,x in tops),sum(x['low'] for q,t,x in tops),sum(x[k][4] for q,t,x in tops),sum(x['n']==3 for q,t,x in tops),sum(x[k][0]>=80 for q,t,x in tops))
    print('all',len(rank(eligible,k,idx==1)),Counter(x[k][3] for q,t,x in eligible),sum(x[k][0]>=80 for q,t,x in eligible),sum(x[k][0]>=80 and not x['hold'] for q,t,x in eligible))
print('moves',Counter(x['보완'][0]-x['기존'][0] for q,t,x in eligible))
print('hold',sum(x['hold'] for q,t,x in eligible))
print('changed',Counter((x['기존'][3],x['보완'][3]) for q,t,x in eligible))
from html import escape
import shutil
def save(name,fields,records):
    with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(fields.split())
        for row in records:
            assert len(row)==len(fields.split())
            writer.writerow([round(v,5) if isinstance(v,float) else "'"+v if isinstance(v,str) and v.startswith(('=','+','@','-')) else v for v in row])
def table(head,g):
    def tag(v,t):return '<tr>'+''.join(f'<{t}>'+escape(str(x))+f'</{t}>' for x in v)+'</tr>'
    return '<div><table>'+tag(head.split(),'th')+''.join(tag(row,'td') for row in g)+'</table></div>'
groups['전체 기간']=allok
groups['하반기']=[v for v in test if v[1][0]>='2026-07']
for r in sorted(points):groups[r]=[v for v in test if v[0]['구']==r]
metrics={(label,k):measures(g,k) for label,g in groups.items() for k in ('기존','층만','폭만','보완')}
save('accuracy','대상 방식 건수 중앙오차% 평균오차% 10%이내비율 20%이상비율 가격대포함률 평균폭% 구간손실 쌈비율 비쌈비율',([a,k,*v] for (a,k),v in metrics.items()))
def ident(q,t):return [q[k] for k in ('구','동','단지명','고유번호','선택㎡')]+t[:4]
ids='구 동 단지 고유번호 선택㎡ 계약일 거래㎡ 실거래만원 층'
def hist(q,t,x):
    values=ident(q,t)
    if not x:return values+['']*10
    for k in ('기존','보완'):
        c,l,h=bounds(x,k)
        values+=[c,l,h,abs(c-t[2])*100/t[2],int(l<=t[2]<=h)]
    return values
for name,g in [('transactions',actual),('latest',recent),('additional',groups['추가1311'])]:
    save(name,ids+' 기존예측만원 기존하단 기존상단 기존오차율 기존포함 보완예측만원 보완하단 보완상단 보완오차율 보완포함',(hist(*v) for v in g))
prior=ROOT/'outputs/seoul-floor-test'
def read(name):
    with (prior/(name+'.csv')).open(encoding='utf-8-sig') as f:return list(csv.DictReader(f))
assert [(b,q['고유번호'],q['선택㎡'],x['기존'][0]) for b,(a,z,u) in compare.items() for q,t,x in a[:10]]==[(int(q['예산억']),q['고유번호'],q['선택㎡'],int(q['점수'])) for q in read('top10') if q['방식']=='E']
assert len(actual)==131024 and len(allok)==103508 and len(test)==49570
with (prior/'transactions.csv').open(encoding='utf-8-sig') as f:
    for old,(q,t,x) in zip(csv.DictReader(f),actual,strict=True):
        assert old['고유번호']==q['고유번호'] and old['계약일']==t[0] and old['E예측만원']==(str(round(x['c'])) if x else '')
back={key(q):x for q,t,x in recent}
def detail(q,t,x):
    return ident(q,t)+[x['n'],x['nlow'],q['단지경쟁력'],q['주변평소차이변화%p'],q['감지'],x['hold'],*x['기존'],*x['보완']]
fields=ids+' 비교건수 저층건수 경쟁력 주변차이%p 특이거래판별 저층보류 기존점수 기존하한 기존상한 기존판단 기존충돌 보완점수 보완하한 보완상한 보완판단 보완충돌'
save('scores',fields,(detail(*v) for v in eligible))
summary=[];boards='';full=[];top=[]
for b,(a,z,u) in compare.items():
    overlap=len({key(q)[0] for q,t,x in a[:10]}&{key(q)[0] for q,t,x in z[:10]})
    summary.append([b,len(a),len(z),overlap,a[0][0]['단지명'],z[0][0]['단지명'],z[0][2]['보완'][0]])
    for j,(label,g,k) in enumerate([('기존 E',a,'기존'),('보완 E',z,'보완'),('보완 E · 보류 전',u,'보완')]):
        board=[]
        for pos,(q,t,x) in enumerate(g,1):
            v=[b,label,pos]+detail(q,t,x)
            full.append(v)
            if pos>10:continue
            top.append(v)
            sc,l,h,state,conflict=x[k]
            notes=[]
            if x['hold']:notes.append('저층 근거 없음')
            elif x['low']:notes.append(f"저층 {x['nlow']}건")
            if q['감지']=='비교 부족':notes.append('특이거래 판단 부족')
            if q['감지']=='특이 거래':notes.append('특이 거래')
            if conflict:notes.append('신호 충돌')
            if x['n']==3:notes.append('비교 3건')
            err=abs(bounds(back[key(q)],k)[0]-t[2])*100/t[2]
            board.append([pos,q['단지명'],q['구'],t[1],t[3],t[2]/10000,sc,state,f'{l/10000:g}~{h/10000:g}',f'{err:.1f}%',' · '.join(notes) or '—'])
        boards+=f'<article id="b{b}_{j}" hidden><p><b>{b}억 · {label}</b>　{len(g)}곳 중 상위 10곳</p>'+table('순위 단지 구 거래㎡ 층 거래억 점수 판단 가격대억 계약시오차 주의',board)+'</article>'
for name,rs in [('top10',top),('candidates',full)]:save(name,'예산억 방식 순위 '+fields,rs)
head='예산억 기존후보 보완후보 상위10곳유지 기존1위 보완1위 보완점수'
save('budgets',head,summary)
def metrics_table(labels):
    return table('대상 방식 거래수 평균오차 10%이내 가격대포함 평균폭',[[s,k,f'{v[0]:,}']+[f'{v[i]:.2f}%' for i in (2,3,5,6)] for s in labels for k in ('기존','보완') for v in [metrics[s,k]]])
page="""<!DOCTYPE html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>집픽 | E안 저층·가격대 검증</title>
<style>body{font:16px/1.65 system-ui;color:#16253b;background:#f2f6fb;margin:auto;padding:18px;max-width:1160px}section{background:white;border-radius:16px;padding:20px;margin:16px 0}h1{font-size:clamp(24px,4vw,36px);line-height:1.35}h2{font-size:20px}div{overflow:auto}td,th{white-space:nowrap;padding:10px;border-bottom:1px solid #e0e7ef;text-align:right;font-size:14px}td:nth-child(2),th:nth-child(2){text-align:left}table{width:100%;border-collapse:collapse}th{background:#eff4fc}a,summary,b{color:#1857a0}a{display:inline-block;padding:8px}summary{cursor:pointer}small{color:#567}select{padding:10px;font:inherit;border:1px solid #b1bfd3;border-radius:9px;background:white;margin:4px}strong{color:#914807}</style>
<main><small>집픽　/　서울 25개 구　·　2026.12.25 기준　·　서비스 미적용</small>
<h1>가격대에 들어온 거래가 늘고, 예상 가격의 오차는 비슷해요</h1>
<p>2025년 거래로 설정한 폭을 2026년 거래에 적용했어요. 가격대 포함률은 68.68%에서 78.22%로 높아졌어요. 거래가가 예상보다 높은 비율은 여전히 16.12%로, 낮은 비율 5.66%보다 높아요.</p>
<section><h2>예산별 상위 10곳</h2><select id="budget" aria-label="예산">"""+''.join(f'<option value="{b}">{b}억</option>' for b in budgets)+"""</select><select id="mode" aria-label="방식"><option value="1">보완 E</option><option value="0">기존 E</option><option value="2">보완 E · 보류 전</option></select>"""+boards+"""
<p>계약시 오차는 계약 직전에 추정한 가격과 실제 거래가의 차이예요. 점수와 가격대는 12월 25일 기준이에요. 특이거래 판단 부족은 직전 180일 동일 면적 표본이 3건 미만이라는 뜻이에요.</p>
<p><strong>12억 신도림동아2차</strong>는 2층 거래지만 비교한 8건은 모두 4층 이상이에요. 점수는 90점으로 남기고 우선 추천만 보류했어요.</p>"""+table(head,summary)+"""</section>
<section><h2>2026년 같은 거래로 비교했어요</h2>"""+metrics_table(['2026 전체','1~3층','4층 이상','저층 표본 0','저층 표본 1~2','저층 표본 3 이상','소단지','신고지연','추가1311'])+'<details><summary>25개 구 비교</summary>'+metrics_table(sorted(points))+"""</details></section>
<section><h2>검증 방법</h2>
<p>2025년 53,938건으로 최소 폭을 정하고 2026년 49,570건을 비교했어요. 오차는 실제 가격에서 벗어난 금액을 실제 가격으로 나눈 값이에요. 폭은 상단과 하단의 차이를 예상가로 나눈 값이에요. 신고지연은 직전 30일 거래를 모두 뺀 검사예요.</p>
<p>1~3층을 평가할 때 같은 단지·선택 면적의 저층 거래가 1건이면 보정한 저층 중앙값을 15%, 2건이면 25% 섞었어요. 3건 이상이면 기존 E안을 유지해요. 저층 거래가 없으면 기존 중심값을 남기고 우선 추천을 보류해요. 2025년 오차의 80%를 덮는 최소 폭을 0.5%p 단위로 올려서 저층은 중심값에서 양쪽 7%, 나머지는 6.5%로 정했어요. 기존 폭이 더 넓으면 유지해요.</p>
<p>가격 예측에는 계약일 전 거래와 7일 전까지의 구별 주간 지수를 썼어요. 실제 신고·지수 수정 이력은 완전히 복원할 수 없어요. 2026년 결과도 살펴보면서 저층 보정 규칙을 선택해 독립적인 미래 성능 검증은 아니에요. 9차 배점, 98~103% 예산, 특이 거래 보류 기준은 그대로예요.</p>"""+''.join(f'<a href="{n}.csv">{s}</a>' for n,s in [('top10','상위 10곳'),('candidates','전체 후보'),('scores','평형별 점수'),('accuracy','검증 통계'),('additional','추가 1,311개'),('transactions','전체 거래')])+"""</section></main>
<script>const b=document.getElementById('budget'),m=document.getElementById('mode');function show(){for(const a of document.querySelectorAll('article'))a.hidden=a.id!=='b'+b.value+'_'+m.value}b.onchange=m.onchange=show;show()</script></html>"""
(out/'index.html').write_text(page)
shutil.make_archive(str(out),'zip',out)
