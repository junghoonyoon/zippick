"""Classify public news for manual review. Run against the frozen URL list."""
import json
import sys
from pathlib import Path
import benchmark_resident_news as bench

ROOT = Path("outputs/luna2")
MODEL = "openai/gpt-6-luna"
RULES = """
아래 순서로 판단한다.
1. 먼저 기사에서 재건축 대상 아파트 이름을 찾는다. 행정구 이름에서 구를 떼거나 회사 이름에서 일부를 잘라 단지명으로 쓰지 않는다. 다른 단지이거나 명시한 법정동이 다르면 U. 다른 동네 기사에 대상 동네가 한 번 나와도 U.
2. 신도시명은 법정동이 아니다. 같은 도시·마을 이름의 통합사업은 구역 문자나 대표 지번 차이만으로 배제하지 않는다. 다만 구역 이름만 일치하고 개별 단지 포함이 불분명하거나 대상의 특정 차수가 기사에서 빠지면 H. 지번이 일치하거나 여러 차수가 명시되면 포함 가능. 한 기사 안의 다른 사업 설명을 섞지 않는다.
3. 지자체가 해당 재건축의 공람·심의·고시·자문을 수행했거나 추진위 구성을 승인했으면 O. 단순 업무협약, 선정, 신청, 추진위 자체 활동, 안전진단, 승인 예정은 H.
4. 통합안도 주민제안서의 구체적인 내용이 설명회 등에서 이미 공개됐으면 향후 접수 예정이어도 R. 준비위가 제시한 명확한 목표도 R. 단지명만 주어이고 누가 제안했는지 불명확하거나 가정에 따른 추산·신탁사 발표뿐이면 H. R은 주민 주체와 공개 사실을 드러내는 인용을 우선한다.
"""
def run(rows):
    bench.run(ROOT, MODEL, rows, 6)

if __name__ == '__main__':
    bench.PROMPT += RULES
    if sys.argv[1] == 'old':
        rows = json.loads(Path('outputs/resident-100/sample.json').read_text())
    else:
        rows = json.loads((ROOT / (sys.argv[1]+'.json')).read_text())
    run(rows)


def decision(row, result):
    """Conservative post-checks for article triage, never an approval decision."""
    import re
    item = bench.article(row)
    text = re.sub(r'\s+', '', item['title'] + item['text'])
    _, district, dong, parcel, name = row['target'].split(maxsplit=4)
    stem = name.removesuffix("아파트").strip()
    label = result["label"]
    if district.removesuffix("구") == stem and name not in text and district in text:
        return "U"
    if label == "U" and stem.endswith("마을") and stem in text and district[:2] in text:
        return "H"
    if label in ("O", "R") and parcel + "번지" not in text:
        if stem.endswith("차") and re.search(r'\d+차$', stem) and stem not in text:
            return "H"
        if stem == dong.removesuffix('동') and name not in text and stem in text:
            return "H"
    if label == "H" and ("가로주택정비사업" in item["title"] or
                         (stem not in text and re.search("한강변|한강벨트|금융권|세제개편", item["title"]))):
        return "U"
    if label == "H" and dong in text and stem in text and "통합재건축" not in text:
        lots = re.findall(re.escape(dong) + r"(\d+(?:-\d+)?)번지", text)
        if lots and parcel not in lots and stem+"아파트" not in text:
            return "U"
    if label == "H" and stem in text and re.search(
            r"주민공람을(?:실시하고있|마쳤|마친|진행중)|재공람등|통합심의신청을접수했",text):
        return "O"
    if label == "R":
        if stem == dong.removesuffix("동") and stem+"아파트" not in text:
            return "H"
        if not re.search(r"주민제안서|준비위|재준위|주민대표|주민측|주민들이|소유주들이|추진위원회는", text):
            return "H"
        if not re.search(r"\d+(?:층|가구|세대|%)|설계안|주민제안서", text):
            return "H"
        pieces = re.split(r"\.{3,}|…+",result["evidence"])
        if not result["exact"] and not (len(pieces)>1 and all(
                x.strip() in item["text"] for x in pieces) and max(map(len,pieces))>=10):
            return "H"
    return label
