"""집픽 5차. 단지와 선택 평형의 공통 점수. 가격과 개인 조건은 별도로 표시한다."""
import datetime
import math
import re

import competition_peers
import liquidity_history

VERSION = "complex-competitiveness-v5"
CENTRES = ((37.4979, 127.0276), (37.5216, 126.9243), (37.5716, 126.9769))


def curve(value, anchors):
    if value is None:
        return None
    if value <= anchors[0][0]:
        return anchors[0][1]
    for (a, b), (x, y) in zip(anchors, anchors[1:]):
        if value <= x:
            return b + (value-a)*(y-b)/(x-a)
    return anchors[-1][1]


def nearest_km(lat, lon):
    if not lat or not lon:
        return None
    def distance(x, y):
        a = math.sin(math.radians(lat-x)/2)**2
        b = math.cos(math.radians(lat))*math.cos(math.radians(x))*math.sin(math.radians(lon-y)/2)**2
        return 12742 * math.asin(math.sqrt(a+b))
    return round(min(distance(*p) for p in CENTRES), 2)


def trading(activity, quarters, weak, median):
    if activity is None:
        return None, None, None
    persistence = min(6, quarters)
    if median is None:
        return persistence, None, None
    relative = min(16, 4+2*activity, 32*activity/(3*max(3, median)))
    stress = None if weak is None else min(8, 8*weak/max(3, median/4))
    return persistence, relative, stress


def trade_facts(row, entity):
    history = liquidity_history.for_apartment(row, entity)
    row["liquidityHistory"] = history
    months = history["months"][-24:]
    if len(months) != 24:
        return {}
    area = re.findall(r"\d+(?:\.\d+)?", history["areaLabel"])
    sqm = float(area[0]) if len(area) == 1 else float(row.get("latestDealExclusiveArea") or 0)
    if not sqm or not entity.get("province") or not entity.get("district"):
        return {}
    active = [m["count"] > 0 for m in months]
    weak = competition_peers.weak_months(entity, [m["period"] for m in months])
    pool = competition_peers.index(entity["province"])
    count, median = competition_peers.peers(pool, entity["apartmentId"], int(entity["households"]), sqm)
    return dict(activity=sum(active), quarters=sum(any(active[k:k+3]) for k in range(0, 24, 3)),
                weak=sum(active[k] for k in weak) if weak is not None else None,
                count=count, median=median, start=months[0]["period"], end=months[-1]["period"])


def grade_for(score):
    if score is None:
        return ""
    return "매우 좋음" if score >= 80 else "좋음" if score >= 65 else "보통" if score >= 50 else "확인 필요"


def evaluate(km, ride, size, age, station, education, supply, facts):
    active, quarters, weak, median = (facts.get(k) for k in ("activity", "quarters", "weak", "median"))
    sustained, relative, stress = trading(active, quarters, weak, median)
    # Preserve the precision of the 5차 calibration inputs before rescaling.
    def normalized(percent, base, weight):
        return None if percent is None else round(percent*base/100, 3)*weight/base
    distance = curve(km, [(3,100),(8,70),(15,40),(25,0)])
    transit = curve(ride, [(15,100),(30,75),(45,45),(60,20),(75,0)])
    scale = curve(size or None, [(1,.5),(50,1),(100,2),(200,3),(300,4),(500,5.5),
                                 (800,6.5),(1000,7),(1500,7.5),(2000,8)])
    building = curve(age, [(5,100),(10,85),(15,70),(20,55),(25,40),(30,25),(35,15)])
    groups = [
        ("demand", "입지", [
            ("centre", "업무지구 거리", 15, normalized(distance,12,15), f"강남·여의도·광화문 중 가장 가까운 곳까지 직선 {km}km"),
            ("hub_ride", "업무지구 이동", 12, normalized(transit,10,12), f"세 업무지구 중 빠른 두 곳까지 지하철 평균 {ride}분"),
            ("station", "역 접근성", 10, normalized(station[0],7,10), station[1]),
            ("education", "교육 환경", 8, normalized(education[0],6,8), education[1])]),
        ("market", "거래", [
            ("continuity", "꾸준한 거래", 6, sustained, f"최근 2년을 3개월씩 나눈 8구간 중 {quarters}구간에 거래됐어요."),
            ("peer_activity", "비슷한 단지 대비 거래", 16, relative,
             f"24개월 중 {active}개월 거래 · 비슷한 규모와 평형 {facts.get('count')}곳의 중앙값 {median}개월" +
             (f" · 최대 {4+2*active}점" if active is not None and active < 6 else "")),
            ("weak_months", "시장이 약할 때 거래", 8, stress, f"지역 가격 상승률이 가장 낮은 6개월 중 {weak}개월에 거래됐어요. 상승한 달도 포함될 수 있어요.")]),
        ("product", "규모·연식", [
            ("households", "세대수", 8, round(scale,3) if scale is not None else None, f"{size:,}세대"),
            ("age", "연식", 10, normalized(building,7,10), f"준공 후 {age}년")]),
        ("supply", "주변 입주 물량", [
            ("supply_pressure", "향후 3년 입주 물량", 7, normalized(supply[0],5,7), supply[1])])]
    parts, missing, total, used = [], [], 0, 0
    for key, label, metrics in groups:
        details = []
        maximum = sum(m[2] for m in metrics)
        subtotal = 0
        for code, title, weight, points, reason in metrics:
            ok = points is not None
            if ok:
                subtotal += points
                used += weight
            else:
                missing.append(title)
            details.append(dict(key=code,label=title,maxPoints=weight,points=round(points,3) if ok else None,
                                score=round(100*points/weight) if ok else None,status="ok" if ok else "missing",
                                reason=reason if ok else "자료가 부족해 판단할 수 없어요."))
        total += subtotal
        ok = all(d["points"] is not None for d in details)
        parts.append(dict(key=key,label=label,maxPoints=maximum,points=round(subtotal,3) if ok else None,
                          score=round(100*subtotal/maximum) if ok else None,status="ok" if ok else "missing",
                          reason=" · ".join(d["label"] for d in details) if len(details)>1 else details[0]["reason"],
                          details=details))
    score = None if missing else math.floor(total+0.50000000001)
    grade = grade_for(score)
    return dict(status="insufficient" if missing else "ok",scoreFormulaVersion=VERSION,score=score,
                title="단지 경쟁력",label=grade,parts=parts,missing=missing,coverage=used/100,tradeFacts=facts,
                summary="입지 45점, 거래 30점, 규모와 연식 18점, 주변 입주 물량 7점을 더해요. 현재 가격은 따로 봐요.")


def calculate(row, entity, observed):
    entity = entity or {}
    hubs = (row.get("commuteProfile") or {}).get("hubs") or {}
    rides = sorted(h["rideMinutes"] for h in hubs.values() if h.get("rideMinutes") is not None)
    ride = sum(rides[:2])/2 if len(rides)>=2 else None
    km = nearest_km(float(row.get("latitude") or 0), float(row.get("longitude") or 0))
    size = int(entity.get("households") or 0)
    approved = str(entity.get("approvedAt") or "")
    age = max(0, datetime.date.today().year-int(approved[:4])) if approved[:4].isdigit() else None
    facts = {}
    if (size and entity.get("apartmentId") and row.get("name") and row.get("priceIdentityVerified") is True
            and row.get("latestDealPriceEok") and str(row.get("latestDealDate") or "") >= approved
            and row.get("latestTradeStatus") not in ("no_selected_area_trade", "no_trade")
            and entity.get("status") not in ("분양권", "입주예정") and not entity.get("aggregate")):
        facts = trade_facts(row, entity)
    def metric(key):
        m = observed[key]
        return m["score"], m["reason"]
    return evaluate(km, ride, size, age, metric("station"), metric("education"), metric("supply_pressure"), facts)
