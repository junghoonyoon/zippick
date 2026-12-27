"""Read dated milestones from published municipal records."""
import datetime as dt
import re

# Spreadsheet columns must explicitly describe an achieved event.
GG_STAGES = {
    '기본계획수립(정비예정구역고시일)': '기본계획수립',
    '정비구역지정': '정비구역지정',
    '추진위승인(최초)': '추진위원회승인',
    '조합설립인가(최초)': '조합설립인가',
    '사업시행인가(최초)': '사업시행인가',
    '관리처분인가(최초)': '관리처분인가',
    '착공일': '착공신고', '일반분양일': '일반분양', '준공일': '준공',
}


def event_date(value, cutoff):
    if isinstance(value, (int, float)):
        if not 10000 <= value <= 80000 or value != int(value):
            return None
        day = dt.date(1899, 12, 30) + dt.timedelta(days=int(value))
    elif isinstance(value, str):
        match = re.fullmatch(r"\s*['‘’`]?(\d{2}|\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})[.일]?\s*", value)
        if not match:
            return None
        y,m,d = map(int, match.groups())
        if len(match[1]) == 2:
            y += 1900 if y > cutoff.year % 100 else 2000
        try:
            day = dt.date(y,m,d)
        except ValueError:
            return None
    else:
        return None
    return day.isoformat() if dt.date(1950, 1, 1) <= day <= cutoff else None


def gyeonggi_events(header, subheader, row, cutoff, url):
    records = []
    for col, value in header.items():
        key = re.sub(r'\s+', '', str(value or ''))
        stage = GG_STAGES.get(key)
        if key == '정비구역지정' and subheader.get(col) != '최초':
            continue
        if stage and (date := event_date(row.get(col), cutoff)):
            records.append(dict(stageLabel=stage, date=date, sourceUrl=url))
    return records


def nowon_events(page, cutoff, url):
    from html import unescape
    step = re.search(r'<ul id="stepItems">(.*?)</ul>', page, re.S)
    if not step:
        raise ValueError('unrecognized_nowon_progress')
    return [dict(stageLabel=unescape(stage.strip()), date=date, sourceUrl=url)
            for stage, value in re.findall(r'<p>\s*([^<]+)<span class="redevelop-progress-date">([^<]*)', step[1])
            if (date := event_date(value, cutoff))]


def incheon_small_events(row, cutoff, url):
    stages = {18:'건축심의', 19:'사업시행계획인가', 20:'관리처분계획인가', 21:'착공', 22:'준공'}
    if row.get(5) == '조합장' or '조합설립' in str(row.get(10)):
        stages[17] = '조합설립인가'
    return [dict(stageLabel=stage, date=date, sourceUrl=url) for col, stage in sorted(stages.items())
            if (date := event_date(row.get(col), cutoff))]
