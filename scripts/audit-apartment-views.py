"""Offline cross-view checks on a verified, pinned production replica."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import apartment_identity as identity
import shared_data
import molit_transactions as m
import real_estate_search as search
import budget_candidates as budget


def inventory(dest):
    if not shared_data.read_only():
        raise RuntimeError("Run on a synced replica, never on the serving process")
    version = shared_data.data_revision()
    search.presale_catalogue.refresh()
    if not search.presale_catalogue.ready():
        raise RuntimeError("Presale catalogue is not ready")
    directory = shared_data.cache_path("molit_transactions")
    files = [p for p in directory.glob("*.json") if re.fullmatch(r"(?:presale_)?\d{5}_\d{6}", p.stem)]
    first = min(int(p.stem[-6:]) for p in files)
    now = int(m._deal_months(1)[0])
    months = (now // 100 - first // 100) * 12 + now % 100 - first % 100 + 1
    print(version, len(files), months, first, now, flush=True)
    manual = defaultdict(set)
    for r in budget._load_price_bands():
        entity = budget._price_lookup_entity(r)
        if entity and r.get("areaLabel"):
            manual[id(entity)].add(r["areaLabel"])
    cache, counts = {}, Counter()
    start = time.monotonic()
    ordered = sorted(enumerate(search.APARTMENT_MASTER), key=lambda pair: str(pair[1].get("lawdCd")))
    previous = None
    with dest.with_suffix(".part").open("w") as out:
        for pos, (index, e) in enumerate(ordered):
            if pos % 1000 == 0:
                print(pos, round(time.monotonic()-start,1), counts, flush=True)
            code = e.get("lawdCd")
            if previous != code:
                cache.clear()
                previous = code
            name, region = identity.lookup_name(e), e.get("district", "")
            sources = m.source_rows_for_entity(e, region)
            kinds = m._transaction_kinds_for_apartment(name, region, e)
            kinds = list(dict.fromkeys([*kinds, m.TRANSACTION_KIND_APARTMENT]))
            trades = {}
            for kind in kinds:
                monthly = {}
                for lawd in {c for r in sources for c in m.related_lawd_codes(m._row_lawd_cd(r))}:
                    for month in m._deal_months(months):
                        key = (kind,lawd,month)
                        if key not in cache:
                            cache[key] = m._read_cached_month(lawd,month,transaction_kind=kind,allow_stale=True)
                        if cache[key] is not None:
                            monthly[lawd,month] = cache[key]
                trades[kind] = m._matching_transactions(sources,name,"",months,monthly)
            sizes = sorted({float(t["exclusiveArea"]) for group in trades.values() for t in group
                            if float(t.get("exclusiveArea") or 0) > 0})
            counts["aggregate" if e.get("aggregate") else "trade" if sizes else
                   "no_trade" if sources else "no_source"] += 1
            counts["sizes"] += len(sizes)
            record = dict(index=index, entity=e, kinds=kinds, trades=trades, sizes=sizes, sources=len(sources),
                          manual=sorted(manual[id(e)]), version=version)
            out.write(json.dumps(record,ensure_ascii=False,separators=(",",":"))+"\n")
    if version != shared_data.data_revision():
        raise RuntimeError("Source changed during inventory")
    dest.with_suffix(".part").replace(dest)
    print("done", counts)


if __name__ == "__main__":
    inventory(Path(sys.argv[1]))
