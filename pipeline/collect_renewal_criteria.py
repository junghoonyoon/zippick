"""Archive public municipal rules for a local, evidence-bound renewal review.

Does not modify collected shared snapshots. A zoning ordinance reference is not
an apartment's permitted building envelope. Every parsed value retains its clause.
"""
import argparse
import concurrent.futures
import datetime as dt
import gzip
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.request import Request, urlopen

import process_runtime


VERSION = "renewal-applicable-criteria-v1"
ZONES = ("제1종전용주거지역", "제2종전용주거지역", "제1종일반주거지역",
         "제2종일반주거지역", "제3종일반주거지역", "준주거지역", "중심상업지역",
         "일반상업지역", "근린상업지역", "유통상업지역", "전용공업지역",
         "일반공업지역", "준공업지역", "보전녹지지역", "생산녹지지역", "자연녹지지역",
         "보전관리지역", "생산관리지역", "계획관리지역", "농림지역", "자연환경보전지역")


class Visible(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in ("p", "br", "li", "div", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, value):
        if not self.hidden:
            self.parts.append(value)


def visible(raw):
    p = Visible()
    p.feed(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    return re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))


def _percent(s):
    s = s.replace(",", "").replace(" ", "")
    if "천" in s:
        a, b = s.split("천")
        return int(a or 1) * 1000 + int(b or 0)
    return float(s)


def parse_document(raw, *, city, day):
    text = visible(raw)
    flat = re.sub(r"\s+", " ", text)
    m = re.search(r"\[시행\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.", flat)
    if not m or city not in flat[:1100] or not re.search(r"(?:도시|군)계획\s*조례", flat[:1100]):
        raise ValueError("wrong ordinance title or jurisdiction")
    effective = dt.date(*map(int, m.groups()))
    if effective > day:
        raise ValueError("future ordinance")
    flat = re.split(r"부\s*칙\s*[<(（]", flat, maxsplit=1)[0]
    sections = list(re.finditer(r"제(\d+(?:의\d+)?)조\(([^)]+)\)", flat))
    values = {}
    for index, section in enumerate(sections):
        title = section[2]
        field = "buildingCoverageRatio" if "건폐율" in title else "floorAreaRatio" if "용적률" in title else None
        if not field or "용도지역" not in title or any(x in title for x in ("완화", "강화", "특례", "시장", "기타", "그 밖")):
            continue
        body = flat[section.end():sections[index + 1].start() if index + 1 < len(sections) else len(flat)]
        body = body.split("②", 1)[0]
        for zone in ZONES:
            zone_pattern = r"\s*".join(map(re.escape, zone))
            match = re.search(zone_pattern + r"\s*[:：]\s*(?:일반건축(?:물)?은\s*)?(?:100분의\s*([\d,천]+(?:\.\d+)?)|([\d,천\s]+(?:\.\d+)?)\s*(?:퍼센트|%))", body)
            if not match:
                continue
            number = _percent(match[1] or match[2])
            if number <= 0 or number > (100 if field == "buildingCoverageRatio" else 2000):
                raise ValueError("invalid percentage")
            row = values.setdefault(zone, {})
            if field in row and row[field] != number:
                raise ValueError("conflicting ordinary clauses")
            end = min(len(body), match.end() + 200)
            nxt = re.search(r"\s\d+\.\s*(?:제[123]종|준|일반|중심|근린|유통|보전|생산|자연|계획|농림)", body[match.end():end])
            if nxt:
                end = match.end() + nxt.start()
            row[field] = number
            row[field + "Clause"] = f"제{section[1]}조({title})"
            row[field + "Text"] = body[match.start():end].strip()
    if not any("floorAreaRatio" in row for row in values.values()):
        raise ValueError("ordinary FAR clause not parsed")
    if not any("buildingCoverageRatio" in row for row in values.values()):
        raise ValueError("ordinary coverage clause not parsed")
    return {"effectiveAt": effective.isoformat(), "title": flat[:250], "zones": values,
            "sha256": hashlib.sha256(raw).hexdigest()}, text


def fetch(url):
    # The system client uses the host's trusted certificate store. Keep TLS
    # verification enabled; bundled Python may not carry the host's CA chain.
    raw = process_runtime.run(["curl", "--fail", "--silent", "--show-error", "--location",
                             "--max-time", "25", "--user-agent",
                             "Zippick/1.0 public-criteria-review", url],
                            check=True, capture_output=True).stdout
    if len(raw) > 3_000_000:
        raise ValueError("response too large")
    return raw


def collect_region(item, folder, *, day):
    key, city, rule, old_check = item
    source = rule.get("verificationUrl") or old_check.get("sourceUrl") or rule["sourceUrl"]
    archive = folder / "municipal"
    archive.mkdir(exist_ok=True, parents=True)
    name = key.replace("|", "_")
    try:
        landing = fetch(source)
        seq = re.search(r'id="ordinSeq"\s+value="(\d+)"', landing.decode("utf-8"))
        if not seq:
            raise ValueError("current ordinance sequence missing")
        url = f"https://www.law.go.kr/LSW/ordinInfoR.do?ordinSeq={seq[1]}&gubun=ELIS&chrClsCd=010202"
        raw = fetch(url)
        with gzip.open(archive / (name + ".html.gz"), "wb") as f:
            f.write(raw)
        (archive / (name + ".txt")).write_text(visible(raw))
        row, text = parse_document(raw, city=city, day=day)
        # A changed ordinance needs review instead of inheriting the old values.
        if row["effectiveAt"] != rule.get("effectiveAt"):
            raise ValueError("current ordinance changed since reviewed baseline")
        for zone, baseline in rule.get("zones", {}).items():
            for field in ("floorAreaRatio", "buildingCoverageRatio"):
                parsed = row["zones"].get(zone, {}).get(field)
                if parsed is not None and baseline.get(field) != parsed:
                    clause = row["zones"][zone].get(field + "Text", "")
                    value = baseline.get(field)
                    if field != "floorAreaRatio" or "공동주택" not in clause or not re.search(rf"\b{value:g}\s*(?:퍼센트|%)", clause):
                        raise ValueError(f"reviewed baseline conflicts: {zone} {field}")
                if field == "floorAreaRatio" and parsed is not None:
                    row["zones"][zone]["apartmentFloorAreaRatio"] = baseline[field]
                    if baseline.get("reconstructionFloorAreaRatio"):
                        row["zones"][zone]["reconstructionFloorAreaRatio"] = baseline["reconstructionFloorAreaRatio"]
                        row["zones"][zone]["reconstructionRequirements"] = baseline["reconstructionRequirements"]
        with gzip.open(archive / (name + ".html.gz"), "wb") as f:
            f.write(raw)
        (archive / (name + ".txt")).write_text(text)
        row.update(status="verified", checkedAt=day.isoformat(), sourceUrl=source,
                   documentUrl=url, jurisdictionKey=key, scope="zone_general_reference",
                   siteCapacityVerified=False, autoParsed=True)
        return key, row
    except Exception as exc:
        return key, {"status": "unverified", "sourceUrl": source, "checkedAt": day.isoformat(),
                     "error": str(exc)[:180], "zones": {}}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source-root", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--day", default=dt.date.today().isoformat())
    p.add_argument("--retry-unverified", action="store_true")
    a = p.parse_args()
    day = dt.date.fromisoformat(a.day)
    rules = json.loads((a.source_root / "data/reconstruction_ordinances.json").read_text())["records"]
    checks = json.loads((a.source_root / "pipeline/cache/shared_source/current/reconstruction_ordinance_verification.json").read_text())["records"]
    jobs = [(province + "|" + city if "municipalities" in entry else province, city, row,
             checks.get(province + "|" + city if "municipalities" in entry else province, {}))
            for province, entry in rules.items()
            for city, row in (entry.get("municipalities") or {province: entry}).items()]
    a.output.mkdir(exist_ok=True, parents=True)
    prior = a.output / "municipal-criteria.json"
    out = json.loads(prior.read_text()).get("municipalities", {}) if a.retry_unverified and prior.exists() else {}
    if a.retry_unverified:
        jobs = [job for job in jobs if out.get(job[0], {}).get("status") != "verified"]
    # Four bounded read-only requests; no application credentials or paid inference.
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(collect_region, job, a.output, day=day) for job in jobs]
        for future in concurrent.futures.as_completed(futures):
            key, row = future.result()
            out[key] = row
            print(key, row["status"], len(row["zones"]), row.get("error", ""), flush=True)
    result = {"version": VERSION, "checkedAt": day.isoformat(), "municipalities": out}
    (a.output / "municipal-criteria.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({"total": len(out), "verified": sum(r["status"] == "verified" for r in out.values())}), flush=True)


if __name__ == "__main__":
    main()
