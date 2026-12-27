"""Read Goyang and Incheon official gazettes alongside the national index."""
import datetime as dt
import html
import re
from urllib.parse import urlencode

from renewal_notices import GOYANG, GOYANG_DETAIL, INCHEON, INCHEON_DETAIL


def _text(fragment):
    return ' '.join(html.unescape(re.sub('<[^>]*>', ' ', fragment)).split())


def _rows(page):
    table = re.search(r'<tbody\b[^>]*>(.*?)</tbody>', page, re.S)
    if not table:
        raise ValueError('municipal notice table missing')
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', table[1], re.S):
        yield row, [_text(cell) for cell in re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S)]


def goyang_detail(fetch, url, number, published):
    page = fetch(url).decode('utf-8-sig')
    title = re.search(r'<h3 class="article-subject"[^>]*>(.*?)</h3>', page, re.S)
    body = re.search(r'<div class="article-detail"[^>]*>(.*?)</div>', page, re.S)
    text = _text(page)
    if not title or not body or number not in text or f'등록일 : {published}' not in text:
        raise ValueError('Goyang gazette details do not match the listing')
    return _text(title[1]), _text(body[1])


def goyang(fetch, cutoff):
    search = dict(context='NTIS', jndinm='OfrNotAncmtEJB', method='selectListOfrNotAncmt',
                  methodnm='selectListOfrNotAncmtHomepage', not_ancmt_se_code='01',
                  homepage_pbs_yn='Y', subCheck='Y', epcCheck='Y', ofr_pageSize='30',
                  not_ancmt_sj='특별정비')
    seen = set()
    for index in range(1, 31):
        page = fetch(GOYANG + '?' + urlencode(dict(search, pageIndex=index))).decode('utf-8-sig')
        rows = [(match[1], cells[1], cells[2], cells[4])
                for row, cells in _rows(page) if len(cells) == 5
                and (match := re.search(r"searchDetail\('(\d+)'\)", row))]
        if not rows:
            if re.search('조회된.*없습니다|등록된.*없습니다|자료가 없습니다|검색 결과가 없습니다', _text(page)):
                return
            raise ValueError('Goyang gazette rows missing')
        for key, number, title, published in rows:
            if key in seen:
                raise ValueError('Goyang gazette page repeated')
            seen.add(key)
            if dt.date.fromisoformat(published) < cutoff:
                continue
            if '특별정비' not in title or not re.fullmatch(r'고양시 고시 제\d{4}-\d+호', number):
                raise ValueError('Goyang gazette search results do not match')
            url = GOYANG_DETAIL + key
            title, _ = goyang_detail(fetch, url, number, published)
            yield dict(title=title, number=number, date=published, url=url)
        if len(rows) < 30 or min(row[3] for row in rows) < cutoff.isoformat():
            return
    raise ValueError('Goyang gazette pagination limit exceeded')


def incheon(fetch, cutoff):
    seen = set()
    for index in range(1, 31):
        params = urlencode(dict(srchGosigbn='N', srchTitle='특별정비',
                                srchReqymd=cutoff.isoformat(), curPage=index))
        page = fetch(INCHEON + '?' + params).decode('utf-8-sig')
        if 'board-nodata' in page and '등록된 게시물이 없습니다' in page:
            return
        rows = [(match[1], cells) for row, cells in _rows(page) if len(cells) == 6
                and (match := re.search(r'/IC010307/view\?sno=(\d+)&amp;gosigbn=N\b', row))]
        if not rows:
            raise ValueError('Incheon gazette rows missing')
        for key, (number, title, _, _, published, _) in rows:
            if key in seen or '특별정비' not in title or not re.fullmatch(r'\d{4}-\d+', number):
                raise ValueError('Incheon gazette search results do not match')
            seen.add(key)
            if dt.date.fromisoformat(published) >= cutoff:
                event = dict(title=title, number=f'인천광역시 고시 제{number}호',
                             date=published, url=INCHEON_DETAIL + key)
                full_title, _ = incheon_detail(fetch, event['url'], event['number'])
                yield dict(event, title=full_title)
        if len(rows) < 10:
            return
    raise ValueError('Incheon gazette pagination limit exceeded')


def incheon_detail(fetch, url, number):
    page = fetch(url).decode('utf-8-sig')
    title = re.search(r'<h4 class="board-view-title"[^>]*>(.*?)</h4>', page, re.S)
    body = re.search(r'<div class="board-view-contents"[^>]*>(.*?)</div>', page, re.S)
    body_text = _text(body[1]) if body else ''
    compact = re.sub(r'\s+', '', body_text).replace('–', '-').replace('－', '-')
    if not title or re.sub(r'\s+', '', number) not in compact:
        raise ValueError('Incheon gazette issuer or notice number is missing')
    return _text(title[1]), body_text
