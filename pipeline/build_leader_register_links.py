"""Rebuild the reviewed sale links from the Korean Real Estate Board register.

    .venv/bin/python pipeline/build_leader_register_links.py /path/to/20260831.csv

Source: https://www.data.go.kr/data/15106861/fileData.do (CP949, 2026-08-31).
Use the 2025 master to verify former parcels and the common MOLIT replica to
verify actual names. Never export individual transactions or presale prices.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

import shared_data

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUTPUT = DATA / "leader_register_links.csv"
REB_SHA256 = "87272863d9c2edcd69d1a5319eb5755c288f13e8d0525dafb92c10a54c3cb00d"
FIELDS = (
    "단지고유번호,필지고유번호,시도,자치구,법정동,지번,주소,대표단지명,단지명_공시가격,"
    "단지명_건축물대장,단지명_도로명주소,단지종류명,세대수,사용승인일,상태,kaptCode,거래명,이전지번,출처"
).split(",")
NAMES = ("단지명_공시가격", "단지명_건축물대장", "단지명_도로명주소")
KAPT_CODES = {"11230120447352": "A10023083", "11680120444095": "A10023348"}

# Closed review list. Rebuilding must not grant a blanket exemption to every
# public brand or select another building on a shared provisional parcel.
# Exact names on the REB register, ignoring only whitespace and letter case.
EXACT = set("""
11230120447352 11290120452184 11305120459019 11350100002600 11350100002601 11350120447086
11380120447549 11410120440467 11440120394407 11470120444436 11500120330992 11545120457959
11590120107176 11620120064867 11620120064868 11680120180009 11680120444095 11710120455459
11740120452372 28110120457896 28140120123816 28140120133613 28140120427162 28177120381483
28177120444507 28177120455276 28177120456041 28177120456811 28185120455479 28185120455802
28185120455875 28185120457561 28185120457727 28200120054600 28200120157199 28200120301516
28200120301622 28200120456879 28237120455530 28237120455857 28237120456694 28245120451000
28260120143519 28260120455251 28260120455265 28260120455760 28260120457594 28260120458800 28710120452526
28710120452527 41131120428933 41133120133330 41135120420495 41135120420612 41135120420617
41135120430027 41135120430310 41150120095552 41150120095553 41150120330173 41150120340698
41150120399921 41150120455616 41150120458058 41173120071455 41173120459599 41194120359740
41196120054268 41196120059802 41196120059803 41196120088052 41196120130383 41210120125260
41210120125261 41210120132732 41210120133869 41210120447958 41220120071181 41220120393737
41220120455272 41220120457938 41220120458730 41220120458951 41250120428581 41273120116845
41273120124785 41273120157292 41281120164494 41281120316539 41285120432633 41285120457797
41285120457798 41287120452443 41310120343724 41310120457232 41360120102139 41360120102140
41360120102141 41360120443504 41360120450253 41360120455422 41370120136265 41370120355301
41370120451931 41370120455586 41370120458824 41390120130767 41390120339979 41390120396205
41410120130452 41410120392978 41430120073523 41430120073524 41430120447802 41450120357063
41450120362386 41450120381227 41461120443462 41461120451078 41463120059964 41463120102589
41463120121528 41463120121529 41480120456016 41480120457746 41550120359109 41550120449430
41570120130766 41570120450073 41590120090380 41590120097035 41590120344043 41590120359714
41590120382853 41590120392028 41590120396117 41590120450509 41590120456101 41590120457635
41610120453371 41630120387148 41630120446669 41630120455567 41650120453752 41670120445952
41830120455451
""".split())

# Reviewed aliases on the same full legal address. No global name substitutions.
ALIASES = {
    "11320100248508": "대우파크힐(쌍문동이안)",
    "11380120131724": "은평뉴타운 제각말 푸르지오(5-4단지)",
    "11380120131737": "은평뉴타운 제각말 푸르지오(5-1단지)",
    "11380120131751": "은평뉴타운 제각말 푸르지오(5-3단지)",
    "11470100003201": "목동청구한신아파트",
    "11590100050773": "삼성래미안2",
    "11590120072101": "포스코더샵",
    "28200120332966": "엘에이치청아안",
    "28237120162437": "부평LH2단지",
    "28260120324150": "엘에이치웨스턴블루힐",
    "41113120312992": "호매실한신",
    "41135120420505": "판교퍼스트힐푸르지오A2",
    "41194120054305": "소새울역중흥에스클래스",
    "41210120135776": "광명역세권휴먼시아3단지",
    "41281120162803": "A9블럭신원마을호반베르디움",
    "41281120392024": "DMC 호반 써밋",
    "41390120386980": "호반베르디움더숲",
    "41410120293507": "삼성마을6단지",
    "41430120120819": "위브호수마을1단지",
    "41430120166461": "의왕내손e편한세상",
    "41430120385012": "의왕백운 해링턴 플레이스 1단지",
    "41450120402501": "하남힐즈파크푸르지오1단지",
    "41461120362421": "역북지웰푸르지오",
    "41463100008471": "금화마을4단지주공그린빌",
    "41463120035763": "어은목마을경남아너스빌아파트",
    "41465100008433": "서원마을현대홈타운",
    "41465120132494": "신봉동일하이빌4단지",
    "41480100007684": "장미1(230-1)",
    "41480100007685": "장미2(230-2)",
    "41480100007686": "장미3(233-6)",
    "41480120450006": "해오름마을1단지중흥S-클래스에듀하이",
    "41480120452842": "해오름마을8단지운정자이퍼스트시티",
    "41480120453473": "해오르마을2단지디에트르에듀타운",
    "41590100255207": "느치미마을주공뜨란채3단지",
    "41590120064686": "시범다은마을포스코더샵",
}


def canonical(value):
    return "".join(value.split()).casefold()


def read_register(path, encoding, reviewed):
    rows = {}
    with path.open(encoding=encoding, newline="") as stream:
        for raw in csv.DictReader(stream):
            identifier = raw["단지고유번호"].strip()
            if identifier not in reviewed:
                continue
            if identifier in rows:
                raise ValueError(f"중복 단지번호 {identifier}")
            rows[identifier] = {key: value.strip() for key, value in raw.items()}
    return rows


def sales_for_sites(root, district_codes):
    # Import here so unit tests of address validation can run independently.
    import molit_transactions as transactions

    sales = defaultdict(set)
    for district in sorted(district_codes):
        for code in transactions.related_lawd_codes(district):
            for month in range(6, 12):
                ym = f"2026{month:02}"
                path = root / f"{code}_{ym}.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                if (not data.get("complete") or data["lawdCd"] != code
                        or data["transactionKind"] != "apartment" or data["dealYmd"] != ym):
                    raise ValueError(f"매매 자료 확인 필요 {path.name}")
                for item in data["items"]:
                    if (item.get("transactionKind") != "apartment"
                            or item.get("isCanceled") or not transactions._is_market_transaction(item)
                            or (item.get("dealAmountManwon") or 0) <= 0
                            or (item.get("exclusiveArea") or 0) <= 0
                            or item["dealDate"][:7].replace("-", "") != ym):
                        continue
                    sales[district, item["legalDong"], item["jibun"]].add(item["apartment"])
    return sales


def link(row, previous, sales):
    identifier = row["단지고유번호"]
    pnu = row["필지고유번호"]
    province, district, *parts = row["주소"].split()
    # Keep the entire 동 + lot from 주소. PNU in the 2026 file can lack
    # the sub-lot suffix even for sites such as 전농동 620-47.
    end = 2 if parts[0].endswith(("읍", "면")) and parts[1].endswith("리") else 1
    dong = " ".join(parts[:end])
    lot = " ".join(parts[end:])
    if (not lot or row["단지종류"] != "1" or not row["사용승인일"]
            or not re.fullmatch(r"\d{19}", pnu) or int(row["세대수"]) <= 0):
        raise ValueError(f"단지 기본 정보 확인 필요 {identifier}")
    if previous:
        old_district = previous.get("자치구") or previous.get("시군구")
        if (previous["단지고유번호"] != identifier or previous["시도"] != province
                or old_district != district or previous["세대수"] != row["세대수"]
                or previous["필지고유번호"][:10] != pnu[:10]
                or not previous["지번"]):
            raise ValueError(f"기존 단지와 불일치 {identifier}")
    names = {canonical(row[key]) for key in NAMES if row[key]}
    if identifier in ALIASES:
        names.add(canonical(ALIASES[identifier]))
    matched = sorted(name for name in sales.get((pnu[:5], dong, lot), ()) if canonical(name) in names)
    if not matched:
        raise ValueError(f"법정동·지번·거래명 일치 매매 없음 {identifier}")
    labels = [r.get(k, "") for r in (row, previous) for k in ("대표단지명", *NAMES, "상태")]
    if any("임대" in text for text in labels + matched):
        raise ValueError(f"임대 명시 {identifier}")
    result = {k: row[k] for k in ("단지고유번호", "필지고유번호", "주소", "세대수", "사용승인일", *NAMES)}
    result.update({
        "시도": province, "자치구": district, "법정동": parts[end - 1], "지번": " ".join(parts[1:]),
        "대표단지명": previous.get("대표단지명") or row["단지명_공시가격"] or matched[0],
        "단지종류명": "아파트", "상태": "사용승인", "kaptCode": KAPT_CODES.get(identifier, ""),
        "거래명": "|".join(matched), "이전지번": previous.get("지번", ""),
        "출처": "한국부동산원 단지 식별정보 2026-08-31 · 국토교통부 아파트 매매 2026-06~11",
    })
    return result


def build(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != REB_SHA256:
        raise ValueError("검토한 2026-08-31 한국부동산원 파일과 다릅니다.")
    reviewed = EXACT | ALIASES.keys()
    current = read_register(path, "cp949", reviewed)
    if current.keys() != reviewed:
        raise ValueError(f"원본 단지번호 누락 {sorted(reviewed - current.keys())}")
    previous = {}
    for directory, region in [(ROOT / "outputs" / "seoul_apartments_20260703", "서울시"),
                              (DATA, "경기도"), (DATA, "인천광역시")]:
        master = directory / f"{region}_아파트_단지_목록_한국부동산원_20250918.csv"
        previous.update(read_register(master, "utf-8-sig", reviewed))
    source = shared_data.status()
    print(source["status"], source.get("revision"))
    if source["status"] == "unavailable":
        raise ValueError("공용 원본을 읽을 수 없습니다.")
    root = shared_data.cache_path("molit_transactions").resolve(strict=True)
    sales = sales_for_sites(root, {r["필지고유번호"][:5] for r in current.values()})
    rows = [link(current[x], previous.get(x, {}), sales) for x in sorted(reviewed)]
    # Keep a damaged 2025 master from reclassifying existing sites as new.
    if len(previous) != 128:
        raise ValueError("검토한 기존 단지 128곳과 일치하지 않습니다.")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("register", type=Path)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    rows = build(args.register)
    temp = args.output.with_suffix(".csv.tmp")
    with temp.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(args.output)
    print(f"단지 {len(rows)}곳 · 신규 {sum(not row['이전지번'] for row in rows)}곳")


if __name__ == "__main__":
    main()
