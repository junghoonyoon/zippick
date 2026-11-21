"""Read the official Gyeonggi PDF by columns; never rewrite the source PDF.

Run with the bundled PDF Python runtime. The independently published totals
must match before an extract can be imported into the shared project catalogue.
"""
import argparse
import collections
import datetime as dt
import hashlib
import json
from pathlib import Path
import re

STAGES=['조합설립인가','안전진단(1차)','건축심의','사업계획승인(리모델링 허가)','착공']


def extract(path):
    import pdfplumber
    records=[]
    with pdfplumber.open(path) as doc:
        for page in doc.pages:
            groups=[]
            for table in page.find_tables():
                for cell in table.cells:
                    if 55<cell[0]<60 and 89<cell[2]<93:
                        city=page.crop(cell).extract_text()
                        if city and city.endswith('시'):
                            groups.append((cell,city))
            lines=collections.defaultdict(list)
            for word in sorted(page.extract_words(),key=lambda w:(w['top'],w['x0'])):
                # One row uses a smaller year font, offset by half a point.
                y=next((y for y in reversed(lines) if abs(y-word['top'])<2),round(word['top'],1))
                lines[y].append(word)
            columns=[(90.9,190.6),(190.6,231.5),(231.5,273),(273,326),
                     (326,379),(379,432),(432,485),(485,539)]
            for y,words in sorted(lines.items()):
                cells=[' '.join(w['text'] for w in sorted(words,key=lambda w:w['x0']) if lo<=(w['x0']+w['x1'])/2<hi)
                       for lo,hi in columns]
                if not re.fullmatch(r'\d{4}',cells[2]) or not re.fullmatch(r'[\d,]+',cells[1]):
                    continue
                city=next(city for box,city in groups if box[1]<y<box[3])
                history=[]
                for stage,value in zip(STAGES,cells[3:]):
                    if not value:
                        continue
                    match=re.fullmatch(r"[’‘'](\d{2})\.(\d{1,2})\.(\d{1,2})\.*",value)
                    if not match:
                        raise ValueError((cells[0],stage,value))
                    date=dt.date(2000+int(match[1]),int(match[2]),int(match[3])).isoformat()
                    if date>'2026-09-30':
                        raise ValueError('future milestone in current inventory')
                    history.append({'stageLabel':stage,'date':date})
                records.append({'city':city,'name':cells[0],
                    'households':int(cells[1].replace(',','')),'buildYear':int(cells[2]),
                    'stageLabel':history[-1]['stageLabel'],'stageHistory':history,'sourcePage':page.page_number})
    counts=collections.Counter(r['stageLabel'] for r in records)
    if (len(records)!=50 or sum(r['households'] for r in records)!=50941
            or counts!=dict(zip(STAGES,[4,4,23,16,3]))):
        raise ValueError(('Published totals do not match',len(records),sum(r['households'] for r in records),dict(counts)))
    return {'sourceUrl':'https://www.gg.go.kr/opendata/openDataContent.do?gg_content_idx=11886&decodeIdx=5325',
        'attachmentUrl':'https://www.gg.go.kr/cmmn/download.do?idx=904630',
        'sourceDate':'2026-09-30','publishedAt':'2026-10-22','checkedAt':dt.date.today().isoformat(),
        'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'records':records}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    result=extract(args.pdf)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'total':len(result['records']),
        'stageCounts':dict(collections.Counter(r['stageLabel'] for r in result['records']))},ensure_ascii=False))
