"""Compare catalogue overlaps with the official notice index and reviewed originals."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from html import unescape
from io import BytesIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import redevelopment_planning as planning
import redevelopment_planning_import as importer

INDEX_URL = "https://www.eum.go.kr/web/op/sv/svItemDet.jsp?dataCd=008&dataTypeCd=CSV"
DETAIL = "https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq="
GENERIC = {"지구단위계획구역", "정비구역", "특별계획구역", "주거용지", "공동주택용지", "미분류"}
PLAN_TITLE = re.compile(r"지구단위|정비계획|정비구역|특별계획|사업시행계획|재건축|재개발|주택건설사업")


def normalized(text):
    return re.sub(r"[^가-힣a-z0-9]", "", text.lower())


def index_rows(archive):
    with ZipFile(archive) as outer:
        name, = (name for name in outer.namelist() if name.endswith(".xlsx"))
        content = outer.read(name)
    with ZipFile(BytesIO(content)) as book:
        strings = ["".join(cell.itertext()) for cell in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        with book.open("xl/worksheets/sheet1.xml") as stream:
            events = ET.iterparse(stream, events=("start", "end"))
            _, root = next(events)
            sheet = None
            for event, row in events:
                kind = row.tag.rsplit("}", 1)[-1]
                if event == "start" and kind == "sheetData":
                    sheet = row
                if event != "end" or kind != "row":
                    continue
                cells = {}
                for cell in row:
                    value = "".join(cell.itertext())
                    if cell.get("t") == "s":
                        value = strings[int(value)]
                    cells[cell.get("r")[0]] = value
                if row.get("r") == "1":
                    if tuple(cells.get(col) for col in "ABCD") != ("고시번호", "고시일", "접속URL", "고시명"):
                        raise ValueError("unexpected official notice index columns")
                elif all(cells.get(col) for col in "ABCD"):
                    yield dict(zip(("number", "date", "url", "title"), (cells[col] for col in "ABCD")))
                sheet.remove(row)


def recent_rows(folder):
    for path in sorted(folder.glob("*.html")):
        page = path.read_bytes().decode("cp949", errors="replace")
        yield from page_rows(page)


def page_rows(page):
    for row in re.findall(r'<tr class="center">(.*?)</tr>', page, re.S):
        fields = re.search(
            r'<td[^>]*>\s*(20\d\d-\d\d-\d\d)\s*</td>\s*<td[^>]+title="([^"]+)"[^>]*>.*?'
            r"gvGosiDet.jsp\?seq=(\d+)[^']*'\s+title='([^']*)'", row, re.S)
        if fields:
            day, number, seq, title = fields.groups()
            yield {"number": unescape(number), "date": day, "url": DETAIL + seq, "title": unescape(title)}


def area_term(name):
    bare = re.sub(r"(?:지구단위계획구역|지구단위계획|특별계획구역|재건축사업|재건축정비구역|정비구역)$", "", name)
    return "" if name in GENERIC else normalized(bare)


def find_notices(notices, terms, registered, as_of):
    prefixes = defaultdict(set)
    for term in terms:
        if len(term) >= 3:
            prefixes[term[:3]].add(term)
    matches = defaultdict(dict)
    by_number = defaultdict(dict)
    count, latest = 0, ""
    for notice in notices:
        if (not planning.date(notice["date"]) or notice["date"] > as_of
                or not planning.official_url(notice["url"])):
            continue
        count += 1
        latest = max(latest, notice["date"])
        number = re.search(r"\d{4}-\d+", notice["number"])
        if number and number[0] in registered:
            by_number[number[0]][notice["url"]] = notice
        if not PLAN_TITLE.search(notice["title"]):
            continue
        title = normalized(notice["title"])
        for offset in range(len(title) - 2):
            for term in prefixes.get(title[offset:offset + 3], ()):
                end = offset + len(term)
                if title.startswith(term, offset) and not (
                    end < len(title) and title[end].isdigit() and term[-1].isdigit()
                ):
                    matches[term][notice["url"]] = notice
    return matches, by_number, count, latest


def review(snapshot, audit, notices, register, reviewed_manifests, originals=None):
    candidates = {key: row for key, row in audit["complexes"].items() if row["state"] == "plan_overlap_needs_review"}
    areas = snapshot["planningAreas"]
    terms = {key: area_term(areas[key]["name"]) for row in candidates.values() for key in row["matches"]}
    registered = {m[0] for key, row in register.items() if key in candidates
                  and (m := re.search(r"\d{4}-\d+", row["noticeNumber"]))}
    by_term, by_number, count, latest = find_notices(notices, set(terms.values()), registered, snapshot["asOf"])
    checked = set()
    originals = originals or {}
    for manifest in reviewed_manifests:
        compiled = importer.compile_snapshot(manifest)
        for key, match in compiled["complexPlanningMatches"].items():
            row = candidates[key]
            if (row["identity"] != match["identity"]
                    or not any(m.get("wholeSitePnu") == row["pnu"] and m["matchStatus"] == "confirmed"
                               for m in match["matches"])):
                raise ValueError(f"{key}: reviewed file does not agree with the batch parcel")
            previous = snapshot["complexPlanningMatches"][key]
            known = {m["areaId"] for m in match["matches"]}
            match["matches"].extend(m for m in previous["matches"] if m["areaId"] not in known)
            snapshot["complexPlanningMatches"][key] = match
            checked.add(key)
        for table in ("planningAreas", "planningDocuments", "planningRules"):
            for key, value in compiled[table].items():
                if key in snapshot[table] and snapshot[table][key] != value:
                    raise ValueError(f"{key}: reviewed file conflicts with installed {table}")
                snapshot[table][key] = value

    results = {}
    for key, row in candidates.items():
        hit = {}
        identity = row["identity"]
        district = normalized(identity["district"])
        dong = normalized(identity["legalDong"])
        for area_id in row["matches"]:
            for url, notice in by_term.get(terms[area_id], {}).items():
                title = normalized(notice["title"])
                number = normalized(notice["number"])
                # Broad same-name hits remain review candidates, with a corroborating locality.
                if district in number or district in title or dong in title or len(terms[area_id]) >= 6:
                    hit[url] = notice
        old = register.get(key) or {}
        if old.get("identity") == identity and old.get("pnu") == row["pnu"] and planning.official_url(old.get("sourceUrl")):
            hit[old["sourceUrl"]] = {"number": old["noticeNumber"], "date": old["publishedAt"],
                                     "url": old["sourceUrl"], "title": "기존 필지 연결 고시", "exactParcelReference": True}
            num = re.search(r"\d{4}-\d+", old["noticeNumber"])
            if num:
                for url, notice in by_number.get(num[0], {}).items():
                    if district in normalized(notice["number"]) or dong in normalized(notice["title"]):
                        hit[url] = notice
        shortlist = [dict(notice) for notice in sorted(
            hit.values(), key=lambda n: (n["date"], n["url"]), reverse=True)[:3]]
        lot = identity["jibun"].replace(identity["legalDong"], "").strip()
        for notice in shortlist:
            files = originals.get(notice["url"])
            if files is None:
                continue
            texts = [file["text"] for file in files if file.get("text")]
            explicit_lot = re.compile(re.escape(identity["legalDong"]) + r"\s*" + re.escape(lot) + r"(?![0-9-])")
            notice["originalCheck"] = (
                "parcel_text_found" if any(explicit_lot.search(value) for value in texts)
                else "text_extracted" if texts else "ocr_needed" if files else "unavailable")
            notice["originalHashes"] = [file["sha256"] for file in files]
        record = snapshot["complexPlanningMatches"][key]
        runtime = planning.evaluate(identity, None, snapshot, day=planning.date(snapshot["asOf"]))["planning"]
        verified_far = any(runtime["far"].values())
        if key in checked and not verified_far:
            raise ValueError(f"{key}: no reviewed FAR survives evaluation")
        if verified_far:
            reason = "verified_original"
        elif all((m.get("intersectionRatio") or 0) < 0.01 for m in record["matches"]):
            reason = "boundary_fragment"
        elif any(n.get("originalCheck") in ("text_extracted", "parcel_text_found") for n in shortlist):
            reason = "original_scope_needs_review"
        elif any(n.get("originalCheck") == "ocr_needed" for n in shortlist):
            reason = "notice_original_needs_ocr"
        elif shortlist and all(n.get("originalCheck") == "unavailable" for n in shortlist):
            reason = "notice_original_unavailable"
        elif shortlist:
            reason = "notice_candidate_needs_original_review"
        else:
            reason = "notice_candidate_not_found"
        result = {"reason": reason, "candidates": shortlist}
        if verified_far:
            result["verifiedRuleIds"] = [source["ruleId"] for source in runtime["sources"]]
        record["noticeReview"] = result
        results[key] = {"identity": identity, "pnu": row["pnu"], **result}
    summary = {"total": len(results), "originalSourcesAttempted": len(originals),
               "originalSourcesRetrieved": sum(bool(files) for files in originals.values()), "reasons": dict(Counter(row["reason"] for row in results.values())),
               "indexRows": count, "latestIndexedNotice": latest, "indexUrl": INDEX_URL}
    snapshot["noticeReviewCoverage"] = summary
    snapshot.pop("sourceVersion", None)
    snapshot["sourceVersion"] = sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    planning.validate_snapshot(snapshot)
    return {"summary": summary, "rows": results, "sourceVersion": snapshot["sourceVersion"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("snapshot", "overlaps", "index", "recent", "register", "output", "audit"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--reviewed", type=Path, action="append", default=[])
    parser.add_argument("--originals", type=Path)
    args = parser.parse_args()
    paths = [args.snapshot, args.overlaps, args.index, args.register, *args.reviewed, args.output, args.audit]
    if args.originals:
        paths.append(args.originals)
    if len({path.resolve() for path in paths}) != len(paths):
        parser.error("inputs, audit and output paths must be distinct")
    snapshot = importer.read(args.snapshot)
    overlaps = importer.read(args.overlaps)
    if snapshot["sourceVersion"] != overlaps["sourceVersion"]:
        raise ValueError("overlap audit does not match input snapshot")

    def notices():
        yield from index_rows(args.index)
        yield from recent_rows(args.recent)

    result = review(snapshot, overlaps, notices(), importer.read(args.register)["records"],
                    [importer.read(path) for path in args.reviewed],
                    importer.read(args.originals) if args.originals else None)
    importer.write(args.audit, result)
    importer.install_snapshot(args.output, snapshot)
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
