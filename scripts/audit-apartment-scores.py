"""Batch replay for audit-apartment-views.py inventory. Never import into a server.

Run with the same replica name as inventory, piping stdout to a file. Supply
optional start and stop offsets for parallel shards, then pass all output
files to audit-apartment-render.mjs. Each shard is an independent process.
"""
import datetime
from functools import lru_cache
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import apartment_identity as identity
import budget_candidates as budget
import education_environment as education
import kakao_station_distances as stations
import location_scores
import molit_transactions as sales
import momentum_signals
import real_estate_search as search
import report_price_comparison as comparison
import shared_data


class Inventory:
    """Reuse the official matcher results rather than reading every month per peer."""

    def __init__(self, file):
        self.version = shared_data.data_revision()
        self.file = file
        self.master = search.APARTMENT_MASTER
        self.offsets = {}
        pos = 0
        for line in file:
            index = int(line.split(b',', 1)[0].split(b':')[-1])
            self.offsets[index] = (pos, len(line))
            pos += len(line)
        if set(self.offsets) != set(range(len(self.master))):
            raise ValueError("Inventory and published master do not agree")
        self.by_id = {id(e): i for i, e in enumerate(self.master)}
        self.keys = {self.key(e): i for i, e in enumerate(self.master)}
        self.cached = sales.transactions_for_apartment_cached
        self.coordinates = comparison._entity_coordinates
        self.candidates = comparison._candidates
        self.coverage = sales.cached_month_coverage_for_apartment
        self.influence = location_scores.redevelopment_analysis.influence_score

    @staticmethod
    def key(e):
        return tuple(e.get(k) for k in ("apartmentId", "name", "district", "legalDong", "jibun"))

    @lru_cache(1600)
    def read(self, i):
        pos, size = self.offsets[i]
        row = json.loads(os.pread(self.file.fileno(), size, pos))
        if row["version"] != self.version or self.key(row["entity"]) != self.key(self.master[i]):
            raise ValueError(f"Source changed at {i}")
        return row

    @staticmethod
    @lru_cache(50000)
    def bounds(label):
        scope = sales.area_scope(label)
        if not scope:
            return 0, float("inf"), True
        return scope["minSqm"], scope["maxSqm"], scope["upperInclusive"]

    def transactions(self, name, region="", area_label="", lookback_months=sales.RECENT_LOOKBACK_MONTHS,
                     entity=None, **kwargs):
        i = self.by_id.get(id(entity))
        if i is None:
            i = self.keys.get(self.key(entity or {}))
        if i is None:
            return self.cached(name, region=region, area_label=area_label, lookback_months=lookback_months,
                               entity=entity, allow_stale=True)
        record = self.read(i)
        low, high, inclusive = self.bounds(area_label)
        start = sales._deal_months(lookback_months)[-1]

        def select(kind):
            return [t for t in record["trades"][kind]
                    if (low <= t["exclusiveArea"] <= high if inclusive else low <= t["exclusiveArea"] < high)
                    and t["dealDate"][:7].replace("-", "") >= start]

        kinds = record["kinds"]
        if len(kinds) == 1:
            return select(kinds[0])
        if len(sales._transaction_kinds_for_apartment(name, region, self.master[i])) > 1:
            return sales._dedupe_transactions([t for kind in kinds for t in select(kind)])
        return max(map(select, kinds), key=sales._latest_trade_date)

    def band(self, name, region="", area_label="", lookback_months=sales.RECENT_LOOKBACK_MONTHS, entity=None):
        trades = self.transactions(name, region, area_label, lookback_months, entity)
        return sales._with_transaction_scope(
            sales._price_band_payload(name, region, area_label, lookback_months, trades), entity)

    @lru_cache(None)
    def point(self, i):
        return self.coordinates(self.master[i])

    @lru_cache(20)
    def peers(self, i, tier):
        return self.candidates(self.master[i], dict(tier))

    @lru_cache(8)
    def months(self, i, window):
        e = self.master[i]
        return self.coverage(e["name"], region=e["district"], entity=e, lookback_months=window)

    def use_local_index(self):
        # Process-local I/O adapters. Never write price bands or derived scores into shared data.
        sales.transactions_for_apartment = sales.transactions_for_apartment_cached = self.transactions
        sales.price_band_for_apartment = self.band
        comparison._entity_coordinates = lambda e, snapshot=None: (
            self.coordinates(e, snapshot) if snapshot is not None or id(e) not in self.by_id
            else self.point(self.by_id[id(e)]))
        comparison._candidates = lambda target, tier: self.peers(self.by_id[id(target)], tuple(tier.items()))
        sales.cached_month_coverage_for_apartment = lambda name, region, entity, lookback_months: (
            self.months(self.by_id[id(entity)], lookback_months))
        location_scores.supply_forecast.outlook = lru_cache(200)(location_scores.supply_forecast.outlook)


def replay(index, i):
    entity, record = index.master[i], index.read(i)
    if entity.get("aggregate") or not entity.get("district"):
        return
    root = {**entity, "region": entity["district"], "name": identity.lookup_name(entity),
            **budget._building_profile(entity)}
    found = budget._price_lookup_entity(root)
    root.update(stations.cached_station(entity) or {})
    root.update(stations.cached_coordinates(entity) or {})
    root.update(budget._candidate_identity_fields(root, entity))
    root["educationEnvironment"] = education.education_environment_for_entity(entity, allow_remote_lookup=False)
    # The project layer depends on coordinates, not floor area or price.
    influence = index.influence(root, entity)
    location_scores.redevelopment_analysis.influence_score = lambda row, site: (
        influence if site is entity else index.influence(row, site))
    for area in [*record["sizes"], *record["manual"]]:
        label = area if isinstance(area, str) else sales.area_value(area)
        row = {**root, "areaLabel": label, "tradeAreaScope": sales.area_scope(label)}
        check = dict(row)
        budget._apply_live_price(row, entity=entity)
        cached = sales.cached_market_bundle_for_apartment(
            root["name"], region=entity["district"], area_label=label, entity=entity,
            lookback_months=sales.config.MOLIT_STALE_TRANSACTION_LOOKBACK_MONTHS)
        if cached["band"]:
            budget._apply_live_band(check, cached["band"], cached["comparison"], include_jeonse=False)
        if row.get("latestDealPriceEok"):
            budget.attach_price_comparison(row, entity, label)
            momentum_signals.attach_signals([row])
        score = location_scores.score_for_candidate(row, entity)
        fields = ("latestDealPriceEok", "latestDealDate", "latestDealExclusiveArea", "latestDealFloor",
                  "recentAveragePriceEok", "midPriceEok", "transactionCount", "tradeLookbackMonths")
        errors = [k for k in fields if row.get(k) != check.get(k)]
        if not found or index.key(found) != index.key(entity):
            errors.append("identity")
        if row.get("buildYear") and row["buildingAge"] != max(0, datetime.date.today().year-row["buildYear"]):
            errors.append("age")
        # Reuse common non-price evidence, calculate the list score on the cached price fields.
        other = {**row, **check}
        location_scores.attach_scores([other], lambda _: found)
        if score.get("score") != other["locationScore"].get("score"):
            errors.append("score")
        yield [i, area, *(row.get(k) for k in fields[:4]), row["buildingAge"], score["score"],
               row.get("signals", {}).get("score"), row.get("priceComparison", {}).get("status"),
               row.get("midPriceEok"), row.get("recentAveragePriceEok"), score.get("status"),
               row.get("tradeLookbackMonths"), row.get("transactionCount"), row.get("jeonseDataStatus"),
               row.get("signals", {}).get("status"), errors]


if __name__ == "__main__":
    if not shared_data.read_only():
        raise RuntimeError("A pinned read-only replica is required")
    search.presale_catalogue.refresh()
    with open(sys.argv[1], "rb") as file:
        index = Inventory(file)
        index.use_local_index()
        start, stop = map(int, sys.argv[2:4]) if len(sys.argv) > 2 else (0, len(index.master))
        for pos, i in enumerate(list(index.offsets)[start:stop]):
            for result in replay(index, i):
                print(json.dumps(result, ensure_ascii=False))
            if pos % 250 == 0:
                print(start + pos, file=sys.stderr)
        if index.version != shared_data.data_revision():
            raise RuntimeError("Replica changed during scan")
