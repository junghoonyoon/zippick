"""Reconcile isolated references from the November 2026 leader review."""
import importlib.util
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit-leader-rankings.py"
spec = importlib.util.spec_from_file_location("audit_leader_rankings", SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

LAGRANDE = ("11230", "apartment", "이문동", "432", "래미안라그란데", 59)
OCTOBER = ("202610", 0)
NOVEMBER = ("202611", 13)


def test_original_review_contains_only_the_307_unique_keys():
    keys = audit.review_keys()
    assert LAGRANDE in keys
    assert len(set(keys)) == len(keys) == 307
    assert all(len(k) == 6 and k[-1] in (59, 84) and k[1] in ("apartment", "presale") for k in keys)
    assert sum(k[1] == "presale" for k in keys) == 47


def test_a_single_missing_trade_is_not_a_complete_link():
    trace = audit.Trace([])
    group = LAGRANDE
    refs = {OCTOBER: OCTOBER, NOVEMBER: NOVEMBER}
    trace.owners["one"] = {"leaderId": "one"}
    trace.matches[group, OCTOBER].add("one")
    result = audit.assess(group, refs, trace, {})
    assert result["status"] == "partial"
    assert result["missing"] == [NOVEMBER]
    assert result["linked"] == 1
    trace.matches[group, NOVEMBER].add("one")
    assert audit.assess(group, refs, trace, {})["status"] == "linked"


def test_different_owners_are_distinct_from_a_duplicate_trade():
    trace = audit.Trace([])
    refs = {OCTOBER: OCTOBER, NOVEMBER: NOVEMBER}
    for uid, ref in zip(("one", "two"), refs):
        trace.owners[uid] = {"leaderId": uid}
        trace.matches[LAGRANDE, ref].add(uid)
    assert audit.assess(LAGRANDE, refs, trace, {})["status"] == "split"
    trace.matches[LAGRANDE, NOVEMBER].add("one")
    result = audit.assess(LAGRANDE, refs, trace, {})
    assert result["status"] == "duplicate"
    assert result["duplicates"] == [{"ref": NOVEMBER, "owners": ["one", "two"]}]


def test_exclusion_evidence_does_not_count_as_a_link():
    trace = audit.Trace([])
    refs = {OCTOBER: OCTOBER, NOVEMBER: NOVEMBER}
    assert audit.assess(LAGRANDE, {}, trace, {})["status"] == "absent"
    assert audit.assess(LAGRANDE, refs, trace, {})["status"] == "unlinked"
    trace.other_feed[LAGRANDE, OCTOBER].append({"selectedKind": "presale"})
    assert audit.assess(LAGRANDE, refs, trace, {})["status"] == "unlinked"
    trace.other_feed[LAGRANDE, NOVEMBER].append({"selectedKind": "presale"})
    result = audit.assess(LAGRANDE, refs, trace, {})
    assert result["status"] == "alternateFeed"
    assert result["linked"] == 0
    assert len(result["evidence"]) == len(result["missing"]) == 2


def test_sales_only_feed_needs_matching_source_id_and_parcel():
    group = next(k for k in audit.review_keys() if k[4] == "송도자이더스타" and k[1] == "presale")
    code, kind, dong, lot, name, _ = group
    entity = audit.search.CATALOGUE_BY_ID["28185120453802"]
    register = next(r for r in audit.sales.source_rows_for_entity(entity)
                    if r["단지고유번호"] == entity["apartmentId"])
    item = dict(transactionKind=kind, legalDong=dong, jibun=lot, apartment=name)
    trace = audit.Trace([])
    info = audit.owner(entity)
    # Isolate the two 99㎡ transactions from the other sizes on this register.
    # They establish a sale feed without satisfying the 84㎡ price threshold.
    trace.sales_only[code, dong, lot].append((info, register, audit.Counter({99: 2}), "2026-10-20"))
    trace.check_sales_only(group, group, item)
    report = audit.assess(group, {group: group}, trace, {})
    assert report["status"] == "singleFeed"
    assert report["linked"] == 0
    evidence = report["evidence"][0]["singleFeed"][0]
    assert evidence["allAreaSales6m"] == 2
    assert evidence["sameAreaSales6m"] == 0
    assert evidence["sameAreaEligible"] is False
    assert evidence["salesOnly"]["apartmentId"] == entity["apartmentId"]
    other = next(k for k in audit.review_keys() if k[4] == "힐스테이트레이크송도4차")
    trace.check_sales_only(other, other, item)
    assert audit.assess(other, {other: other}, trace, {})["status"] == "unlinked"


def test_explicit_rental_label_stays_separate_from_missing_trade():
    group = next(k for k in audit.review_keys() if k[4] == "디엠씨해링턴플레이스엔에이치에프(임대)")
    report = audit.assess(group, {group: group}, audit.Trace([]), audit.rental_index())
    assert report["status"] == "rentalFlag"
    assert report["linked"] == 0
    assert report["evidence"][0]["excludedRegister"][0]["apartmentId"] == "41281120392604"
