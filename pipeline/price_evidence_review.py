"""Read-only review of selected-area trades. No price or score overrides."""
from bisect import bisect_right
from datetime import date
from statistics import median


def adjusted_prices(trades, on, points):
    """Use only a published weekly observation within 21 days of each date."""
    dates = [p[0] for p in points]

    def index(day):
        i = bisect_right(dates, day) - 1
        if i < 0 or (date.fromisoformat(day) - date.fromisoformat(dates[i])).days > 21:
            return None
        return float(points[i][1])

    end = index(on)
    values = []
    for trade in trades:
        start = index(trade[0])
        if not start or not end or start < 0 or end < 0 or end / start > 2:
            return None
        values.append(trade[2] * end / start)
    return values


def review_trade(target, trades, points):
    """Rows are [ISO day, sqm, ten thousand KRW, floor, type] from one complex.
    Caller must pass verified, uncancelled apartment trades only.
    """
    day, area, amount = target[:3]
    if amount <= 0 or area <= 0 or target[4] != '중개거래':
        raise ValueError('평가 거래 식별 실패')
    dt = date.fromisoformat(day)
    past = sorted((t for t in trades if t[1] == area and t[4] == '중개거래'
                   and t[2] > 0 and 0 < (dt - date.fromisoformat(t[0])).days <= 180),
                  key=lambda t: t[0], reverse=True)[:5]
    result = dict(count=len(past), center=None, gap=None, adjusted_gap=None,
                  flag='비교 부족', hold=False)
    if len(past) < 3:
        return result
    center = median(t[2] for t in past)
    gap = (amount - center) * 100 / center
    values = adjusted_prices(past, day, points)
    adj = (amount - median(values)) * 100 / median(values) if values else None
    # The recorded price stays visible even if the deal is held for review.
    hold = abs(gap) >= 30 and (adj is None or (abs(adj) >= 30 and adj * gap > 0))
    flag = ('우선 추천 보류' if hold else '특이 거래' if abs(gap) >= 20
            else '가격 차이' if abs(gap) >= 10 else '10% 미만')
    result.update(center=center, gap=round(gap, 2),
                  adjusted_gap=round(adj, 2) if adj is not None else None,
                  flag=flag, hold=hold)
    return result


def extra_floor_history(target, previous, points, today, window):
    """Separate supporting history only. Never replace the recent price band."""
    floor = int(target[3] or 0)
    if floor <= 0 or window >= 24:
        return None
    end = date.fromisoformat(today)
    chosen = []
    for t in previous:
        other = int(t[3] or 0)
        if t[0] >= target[0] or t[1] != target[1] or t[4] != '중개거래' or t[2] <= 0:
            continue
        if not (1 <= other <= 3 if floor <= 3 else other > 3 and abs(other - floor) <= 3):
            continue
        d = date.fromisoformat(t[0])
        age = 12 * (end.year - d.year) + end.month - d.month
        if 0 <= age < 24:
            chosen.append((age, t))
    # Require a recent anchor to avoid reviving an entirely historical market.
    if not any(age < window for age, _ in chosen):
        return None
    for months in (12, 24):
        subset = [t for age, t in chosen if age < months]
        if months > window and len(subset) >= 3:
            adjusted = adjusted_prices(subset, today, points)
            if adjusted:
                return months, len(subset), round(median(adjusted))
    return None
