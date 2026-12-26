"""Compare six floor models on the 2026-12-25 Seoul v9 cohort against its read-only shared snapshot."""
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
out = ROOT / 'outputs/seoul-floor-test'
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
    if f<=0:return {}
    end='2026-12-25' if asof else d
    cutoff=(day(end)-dt.timedelta(days=0 if asof else 7)).isoformat()
    current=ix(reg,cutoff)
    if not current:return {}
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
    if len(pool)<3:return {}
    def close(x,r):
        h=int(x[3] or 0)
        return 1<=h<=3 if f<=3 else h>3 and abs(h-f)<=r
    known=[x for x in pool if int(x[3] or 0)>0]
    def group(h):return 0 if h<=3 else 1 if h<=10 else 2
    samples={'A':[x for x in known if close(x,3)],'B':[x for x in known if close(x,5)],
             'C':[x for x in known if group(int(x[3]))==group(f)],
             'D':[x for x in known if (int(x[3])<=3)==(f<=3)],'E':known}
    if len(samples['A'])<3 and w<24:
        exact=[x for x in past if x[0]<d and x[1]==a and close(x,3)]
        if any(month(end)-month(x[0])<w for x in exact):
            for long in (12,24):
                if long<=w:continue
                sample=[x for x in exact if month(end)-month(x[0])<long]
                if len(sample)>=3:
                    samples['F']=sample
                    break
    result={}
    for k,s in samples.items():
        if len(s)<3:continue
        ratios=[ix(reg,min(cutoff,x[0])) for x in s]
        if not all(ratios) or current>2*min(ratios):continue
        vals=[x[2]*current/b for x,b in zip(s,ratios)]
        if k=='E':
            vals=[v*prem[day(end).year,level(f)]/prem[day(end).year,level(int(x[3]))] for x,v in zip(s,vals)]
        ages=[(day(end)-day(x[0])).days for x in s]
        c,l,h=band(vals,ages,long if k=='F' else w,median(vals) if k=='F' else None)
        if asof:
            if k!='F':
                age=(day(end)-day(d)).days
                half=(.04 if len(s)>=10 else .05 if len(s)>=5 else .07)+{6:0,12:.02,24:.04}[w]
                half+=.01*(age>60)+min(.04,max(0,age-120)/9000)
                l,h=round(min(l,c*(1-half))/10000,2)*10000,round(max(h,c*(1+half))/10000,2)*10000
            if q['9차계산'] and k!='E' and s==samples['A']:
                l,h=float(q['하한억'])*10000,float(q['상한억'])*10000
            sc=score(q,y,l,h)
            if q['9차계산'] and k!='E' and s==samples['A']:sc=int(q['9차계산'])
            result[k]=(sc,round(l),round(h),len(s))
        else:
            result[k]=(abs(c-y)/y*100, (c-y)/y*100,int(l<=y<=h),round(c),len(s))
    if 'A' in result:result['F']=result['A']
    return result

def batch(targets,lag=0):
    return [(q,t,evaluate(q,t,lag=lag)) for q,t in targets]
def latest(q):
    return next(x for x in sequences[key(q)] if x[:4]==[q['거래일'],float(q['거래㎡']),int(q['실거래만원']),q['층'].lstrip(chr(39))])
actual=batch(cases)
print('events',len(actual),flush=True)
latest_cases=[(q,latest(q)) for q in rows]
recent=batch(latest_cases)
delayed=batch([(q,t) for q,t in cases if t[0]>='2026'],30)
now=[(q,t,evaluate(q,t,True)) for q,t in latest_cases if q['단지경쟁력'] and q['주변평소차이변화%p'] and q['감지']!='우선 추천 보류' and (today-day(t[0])).days<=365]
def matched(g):return [(q,t,r) for q,t,r in g if len(r)==6]
def stats(g,k):
    a=[r[k] for q,t,r in g if k in r]
    if not a:return [0]+['—']*8
    e=sorted(x[0] for x in a)
    return [len(a)]+[round(v,3) for v in (median(e),mean(e),100*mean(x<=10 for x in e),100*mean(x>=20 for x in e),e[ceil(.9*len(a))-1],mean(x[1] for x in a),100*mean(x[2] for x in a),mean(x[4] for x in a))]
common=matched(actual)
extra=[v for v in recent if v[0]['추가참고개월']]
year=[v for v in actual if v[1][0]>='2026']
low=[v for v in actual if 0<int(v[1][3] or 0)<=3]
small=[v for v in actual if 0<int(v[0]['세대수'] or 0)<=120]
groups={'전체':actual,'공통':common,'최근평형':recent,'추가1311':extra,'저층':low,'소단지':small,'소단지 공통':matched(small),'저층 공통':matched(low),'2026년':year,'2026년 공통':matched(year),'신고지연':delayed,'신고지연 공통':matched(delayed),'기본불가':[v for v in actual if 'A' not in v[2]],'D·E 공통':[v for v in actual if 'D' in v[2] and 'E' in v[2]]}
metric={(label,k):stats(g,k) for label,g in groups.items() for k in modes}
def order(g,k):
    byid={}
    for q,t,r in sorted((v for v in g if k in v[2]),key=lambda v:(-v[2][k][0],-int(v[1][0].replace('-','')),key(v[0]))):
        byid.setdefault(q['고유번호'],(q,t,r))
    return list(byid.values())
budgets=(5,7,10,12,15,20,24,30)
rankings={(b,k):order([v for v in now if b*9800<=v[1][2]<=b*10300],k) for b in budgets for k in modes}
from html import escape
import shutil
def save(name,fields,records):
    with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(fields.split())
        for row in records:
            assert len(row)==len(fields.split())
            writer.writerow([round(v,4) if isinstance(v,float) else "'"+v if isinstance(v,str) and v.startswith(('=','+','@','-')) else v for v in row])
def table(head,records):
    def line(v,tag):
        return '<tr>'+''.join(f'<{tag}>'+escape(str(x))+f'</{tag}>' for x in v)+'</tr>'
    return '<div class="scroll"><table>'+line(head,'th')+''.join(line(r,'td') for r in records)+'</table></div>'
def identity(q,t):
    return [q[k] for k in ['구','동','단지명','고유번호','선택㎡']]+t[:4]
ident='구 동 단지 고유번호 선택㎡ 계약일 거래㎡ 거래만원 층'
for name,g in [('transactions',actual),('latest',recent),('additional',extra)]:
    save(name,ident+' '+' '.join(k+'예측만원 '+k+'오차% '+k+'가격대포함' for k in modes),
        (identity(q,t)+[r[k][j] if k in r else None for k in modes for j in (3,0,2)] for q,t,r in g))
district=[]
for region in sorted(set(q['구'] for q,t,r in common)):
    subset=[x for x in common if x[0]['구']==region]
    district.extend([[region,k,*stats(subset,k)] for k in modes])
save('accuracy','대상 방식 거래수 중앙오차% 평균오차% 오차10%이내비율 오차20%이상비율 오차90백분위 평균부호오차% 가격대포함률% 평균비교건수',[[lab,k,*v] for (lab,k),v in metric.items()]+district)
save('premiums','평가연도 층구간 상대가격',([y,['1','2','3','4~6','7~10','11~15','16이상'][k],v] for (y,k),v in sorted(prem.items())))
def warning(q,t,r,k):
    sc,l,h,n=r[k]
    flags=[]
    if q['감지']!='10% 미만':flags.append(q['감지'])
    f=int(t[3])
    if f<=3:
        flags.append('저층')
        if k=='E':
            w=int(q['기간개월'])
            same=sum(x!=t and x[0]<=t[0] and month('2026-12-25')-month(x[0])<w and 0<int(x[3] or 0)<=3 for x in sequences[key(q)])
            if not same:flags.append('저층 표본 없음')
    if int(q['세대수'] or 0)<=120:flags.append('소단지')
    if n==3:flags.append('3건')
    s=float(q['주변평소차이변화%p'])
    if (t[2]<l and s>3) or (t[2]>h and s< -3):flags.append('신호 충돌')
    if k=='F' and 'A' not in r:flags.append('과거 보강')
    return ' · '.join(flags) or '—'
top=[];full=[]
for (b,k),g in rankings.items():
    for pos,(q,t,r) in enumerate(g,1):
        sc,l,h,n=r[k]
        assert b*9800<=t[2]<=b*10300 and q['감지']!='우선 추천 보류'
        rec=[b,k,pos,*identity(q,t),sc,l,h,n,q['세대수'],q['단지경쟁력'],q['주변평소차이변화%p'],warning(q,t,r,k)]
        full.append(rec)
        if pos<=10:top.append(rec)
for name,g in [('top10',top),('candidates',full)]:
    save(name,'예산억 방식 순위 '+ident+' 점수 하한만원 상한만원 표본수 세대수 경쟁력 주변차이%p 참고',g)
with (baseline/'top10.csv').open(encoding='utf-8-sig') as f:
    previous=list(csv.DictReader(f))
assert [(x[0],x[6],x[7],x[12]) for x in top if x[1]=='A']==[(int(q['예산억']),q['고유번호'],q['선택㎡'],int(q['9차계산'])) for q in previous]
def summary_table(lab):
    return table('방식 거래수 중앙오차 평균오차 10%이내 20%이상 가격대포함'.split(),
        [[k,f'{v[0]:,}']+[f'{v[i]:.2f}%' if v[0] else '—' for i in (1,2,3,4,7)] for k in modes for v in [metric[lab,k]]])
page="""<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>집픽 | 서울 층별 가격 검증</title>
<style>body{background:#f2f5fb;color:#18263a;max-width:1160px;margin:auto;padding:18px;font:16px/1.65 system-ui}section{background:white;padding:18px;border-radius:18px;margin:16px 0}h1{line-height:1.3;font-size:clamp(24px,4vw,36px)}h2{font-size:20px}th,td{padding:10px;white-space:nowrap;text-align:right;font-size:14px;border-bottom:1px solid #e3eaff}table{width:100%;border-collapse:collapse}th{background:#eef4fc}td:first-child,th:first-child{text-align:left}.scroll{overflow:auto}small{color:#526782}a,summary,strong{color:#105cae}a{display:inline-block;padding:8px}summary{cursor:pointer}button,select{padding:9px;border-radius:8px;border:1px solid #c6d6ea;background:white;font:inherit}button{margin:3px;cursor:pointer}button.active{background:#154c9e;color:white}tr:nth-child(even){background:#f8fbff}.warn{color:#954e02}</style>
<main><small>집픽　/　서울 25개 구　·　2026.12.25 기준　·　서비스 미적용</small>
<h1>E안이 거래가를 가장 잘 맞혔지만 적정 가격대는 좁아요</h1>
<p>같은 거래에서 E안이 10% 이내로 맞힌 비율은 92.53%예요. 반면 예상 가격대 안에 실제 거래가가 들어간 비율은 63.52%예요. 상위 추천에 반영하기 전에 가격대 폭과 저층 비교 근거를 확인할 필요가 있어요.</p>
<section><h2>같은 거래 49,097건 비교</h2>
<p>A는 앞뒤 3층, B는 앞뒤 5층, C는 1~3층·4~10층·11층 이상, D는 1~3층과 4층 이상으로 나눠요. A와 B도 저층은 따로 봐요. E는 전체 층의 거래가를 층별로 보정해요. F는 A가 어려울 때 과거 거래로 보강해요.</p>"""+summary_table('공통')+"""
<p>실제 거래와의 차이를 실제 거래가로 나눴어요. 중앙오차 3%는 절반이 3% 이내였다는 뜻이에요. 공통 표본에서는 F가 A를 그대로 사용해요.</p>"""+''.join('<details><summary>'+escape(lab)+'</summary>'+summary_table(lab)+'</details>' for lab in groups if lab!='공통')+"""</section>
<section><h2>예산별 상위 10곳</h2><p>최대 구매가 98~103% 안에서 점수가 가장 높은 평형을 단지마다 하나씩 골랐어요. 비교 부족은 특이 거래를 검사할 동일 면적 거래가 적다는 뜻이에요. 가격대는 12월 25일 기준 시험값이에요.</p>
<label>최대 구매가 <select id="budget">"""+''.join(f'<option value="{b}">{b}억</option>' for b in budgets)+"""</select></label>　<span id="tabs">"""+''.join(f'<button data-mode="{k}">{k}안</button>' for k in modes)+"""</span>"""
for b in budgets:
    for k in modes:
        z=rankings[b,k]
        rws=[]
        for j,(q,t,r) in enumerate(z[:10],1):
            sc,l,h,n=r[k]
            rws.append([j,q['단지명'],q['구'],t[1],t[3],t[2]/10000,sc,f'{l/10000:g}~{h/10000:g}',n,warning(q,t,r,k)])
        page+=f'<article id="v{b}{k}" hidden><p><strong>{b}억 · {k}안</strong>　{len(z)}곳 중 {len(rws)}곳</p>'+table('순위 단지 구 거래㎡ 층 실거래억 점수 가격대억 표본수 참고'.split(),rws)+'</article>'
page+='''<p class="warn">12억 E안 1위 신도림동아2차는 2층이지만 비교 8건은 모두 4층 이상이에요. 7억·15억 E안 1위도 저층이고 특이 거래를 판별할 표본이 부족해요.</p></section><section><h2>예산별 후보 수</h2>'''+table(['예산',*modes],[[f'{b}억']+[len(rankings[b,k]) for k in modes] for b in budgets])+'''
<h2>검증 방법</h2><p>서울 7,015개 단지 15,192개 평형을 검사했어요. 2025년부터 2026년 12월 25일까지 중개거래 131,024건에서 계약 당일 이후 자료를 빼고 지역 주간 지수를 계약일 7일 전까지만 사용했어요. 실제 신고 시각과 과거 지수 수정 이력은 복원할 수 없어요. 신고지연 검사는 2026년 거래에서 직전 30일 자료를 뺐어요.</p>
<p>선택 면적에서 6·12·24개월 순으로 3건 이상인 기간을 먼저 골랐어요. E안은 직전 연도 같은 단지·면적·분기의 4~10층 가격에 대한 층별 비율을 서울 전체에서 구했어요. 1층·2층·3층·4~6층·7~10층·11~15층·16층 이상으로 구분했어요. F안은 최근 유사층 거래가 최소 한 건 있을 때 동일 실제 면적 과거 자료까지 3건 이상으로 보강해요.</p>
<p>9차 단지 경쟁력 70%, 주변 15%, 단지 내 15%와 추가 감점, 특이 거래 보류를 유지했어요. A와 동일한 비교 자료는 기존 값을 재사용하고 변경된 가격대는 거래 수·기간에 따른 최소 폭을 사용했어요. 동점은 최신 거래일, 단지 번호, 선택 면적 문자열 순이에요. 실제 매물 가격을 보장하지 않아요.</p>'''+''.join(f'<a href="{n}.csv">{v}</a>' for n,v in [('top10','TOP 10'),('accuracy','정확도'),('candidates','예산별 후보'),('additional','보강 1,311개'),('latest','최신 거래'),('transactions','전체 거래'),('premiums','층별 보정')])+'''</section></main>
<script>
const budget=document.querySelector('#budget'),buttons=document.querySelectorAll('button'),articles=document.querySelectorAll('article');
let mode='E';function paint(){for(const a of articles)a.hidden=a.id!=='v'+budget.value+mode;for(const b of buttons)b.classList.toggle('active',b.dataset.mode===mode)}
budget.onchange=paint;for(const b of buttons)b.onclick=()=>{mode=b.dataset.mode;paint()};paint()
</script></html>'''
(out/'index.html').write_text(page)
shutil.make_archive(str(out),'zip',out)
