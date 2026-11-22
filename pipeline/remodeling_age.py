"""Dated age screening, independent of route preference and feasibility stars."""
import calendar
import datetime as dt
import re

VERSION = 'remodeling-age-v1'
LAW = 'https://www.law.go.kr/lsInfoP.do?joNo=000200&lsId=001809'
REVIEWED_AT = dt.date(2026, 11, 16)
LOCAL_SOURCES = {
    '서울특별시': ('서울특별시 공동주택 리모델링 지원에 관한 조례 제2조',
        'https://www.law.go.kr/ordinSc.do?menuId=3&query=서울특별시+공동주택+리모델링+지원에+관한+조례'),
    '경기도': ('경기도 공동주택 리모델링 활성화 및 지원에 관한 조례 제2조',
        'https://www.law.go.kr/LSW/ordinInfoP.do?ordinSeq=2178365'),
    '인천광역시': ('인천광역시 공동주택 리모델링 활성화 및 지원에 관한 조례 제2조',
        'https://www.law.go.kr/LSW/ordinInfoP.do?ordinSeq=1937105'),
}


def _date_bounds(value):
    text = str(value or '').strip()
    if re.fullmatch(r'\d{8}', text):
        text = f'{text[:4]}-{text[4:6]}-{text[6:]}'
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            day = dt.date.fromisoformat(text)
            return day, day, 'day'
        if re.fullmatch(r'\d{4}-\d{2}', text):
            year, month = map(int, text.split('-'))
            return dt.date(year, month, 1), dt.date(year, month, calendar.monthrange(year, month)[1]), 'month'
        if re.fullmatch(r'\d{4}', text):
            year = int(text)
            return dt.date(year, 1, 1), dt.date(year, 12, 31), 'year'
    except ValueError:
        pass
    return None


def review(entity, *, day):
    """Age alone permits investigation; it never selects a route or a score."""
    result = {'version': VERSION, 'status': 'unknown', 'ageConditionMet': None,
        'approvedAt': entity.get('approvedAt'), 'checkedAt': day.isoformat(),
        'thresholdYears': None, 'yearsSinceApprovalRange': None, 'headline': '',
        'affectsScore': False, 'approvalProbability': None,
        'requirements': '실제 증축 여부는 구조 안전성·증축 설계·주민 동의·공사비와 분담금에 달려 있어요.',
        'sources': [{'label': '주택법 제2조제25호', 'url': LAW}],
        'ruleReviewedAt': REVIEWED_AT.isoformat()}
    bounds = _date_bounds(entity.get('approvedAt'))
    if not bounds or bounds[0].year < 1900 or bounds[0] > day:
        return {**result, 'reasonCode': 'approval_date_missing_or_invalid'}
    earliest, latest, precision = bounds
    elapsed = lambda date: day.year-date.year-((day.month, day.day) < (date.month, date.day))
    ages = [max(0, elapsed(latest)), max(0, elapsed(earliest))]
    result.update(yearsSinceApprovalRange=ages, datePrecision=precision)
    local = LOCAL_SOURCES.get(entity.get('province'))
    # Regional ordinances may set a different term between 15 and under 20.
    # An unverified region never borrows Seoul's threshold.
    if not local or not 0 <= (day-REVIEWED_AT).days <= 365:
        return {**result, 'status': 'local_rule_unverified', 'reasonCode': 'local_rule_unverified'}
    result['sources'].append({'label': local[0], 'url': local[1]})
    result['thresholdYears'] = 15
    if ages[0] >= 15:
        age_text = str(ages[0]) if ages[0] == ages[1] else f'{ages[0]}~{ages[1]}'
        result.update(status='met', ageConditionMet=True,
            headline=f'준공 {age_text}년으로 리모델링 검토 연한을 채웠어요',
            reason=f'사용승인일 {entity["approvedAt"]} 기준으로 증축형 리모델링의 15년 연한을 채웠어요. 연한 충족은 사업 승인이나 증축 가능 확정을 뜻하지 않아요.')
    elif ages[1] < 15:
        result.update(status='not_yet', ageConditionMet=False, reasonCode='under_fifteen')
    else:
        result.update(status='date_uncertain', reasonCode='approval_date_precision')
    return result
