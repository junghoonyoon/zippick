"""Extract public complex labels for the catalogue from saved K-apt HTML.

For each code in 11, 28, 41 save <code>.html from
https://www.k-apt.go.kr/cmmn/introMmentPop.do?bjdCode=<code>&searchOccuDate=202610&upYn=Y
then run python pipeline/import_management_names.py DIRECTORY.
Only identity fields are retained. No prices or service data are imported.
"""
import csv
import html
from pathlib import Path
import re
import sys

import real_estate_search as search


def extract(directory):
    addresses = {row["address"] for row in search.APARTMENT_MASTER if row.get("apartmentId")}
    records = set()
    for code in ("11", "28", "41"):
        content = (directory / f"{code}.html").read_text(encoding="utf-8")
        before = len(records)
        for tr in re.findall(r"<tr>(.*?)</tr>", content, re.S):
            fields = [html.unescape(value.strip()) for value in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if len(fields) != 6:
                continue
            name, _, households, approved, _, address = fields
            address = " ".join(address.split())
            if address not in addresses or not households or not re.search(r"\d+\s*단지", name):
                continue
            records.add((address, int(households.replace(",", "")), approved, name))
        if len(records) == before:
            raise ValueError(f"{code} 지역의 단지 목록이 비어 있어요.")
    return sorted(records)


if __name__ == "__main__":
    rows = extract(Path(sys.argv[1]))
    path = search.config.ROOT / "data" / "apartment_management_names_202610.csv"
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["address", "households", "approvedAt", "name"])
        writer.writerows(rows)
    temporary.replace(path)
