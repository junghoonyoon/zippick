import datetime as dt

import pytest

import reconstruction_funding as funding


ENTITY = {"apartmentId": "11410100000531", "province": "서울특별시", "district": "서대문구", "households": 939}
PRICE = funding.local_price(ENTITY)


def model(current=269.77, target=300, *, estimate_kind=None, **fields):
    return {
        "aiReview": {"regulatoryComparison": {
            "capacityReview": {"targetFar": target, "basisKind": "seoul_far_estimate", "estimateKind": estimate_kind},
            "observed": {"floorAreaRatio": current, "landAreaSqm": 44300.1, "households": 939},
        }},
        **fields,
    }


@pytest.mark.parametrize(("current", "target", "grade"), [
    (269.77, 300, "불리"), (250, 300, "보통"), (225, 300, "좋음"),
    (250, 250, "불리"), (250, 340, "좋음"),
])
def test_grade_uses_both_coverages_and_the_applied_far(current, target, grade):
    result = funding.estimate(model(current, target), ENTITY, PRICE)
    assert result["grade"] == grade
    assert result["coverageLow"] <= result["coverageHigh"]


def test_shared_register_evidence_does_not_authorize_single_complex_funding_estimates():
    shared = model(225, 300, statutoryAssessment={"sharedSite": {"pnu": "1141012000103850000"}})
    result = funding.estimate(shared, ENTITY, PRICE)
    assert result["reasonCode"] == "shared_site_project_finances_missing"
    assert result["plannedHouseholds"] is None
    assert result["generalSaleHouseholds"] is None
    assert result["stars"] is None
    assert result["affectsOverallScore"] is False


def test_hongje_estimate_sets_aside_member_and_public_areas():
    result = funding.estimate(model(estimate_kind="standard"), ENTITY, PRICE)
    assert result["generalSaleHouseholds"] == 6
    assert result["memberAreaSqm"] == pytest.approx(125483.8, abs=0.1)
    assert result["publicAreaSqm"] == pytest.approx(6696.0, abs=0.1)
    assert result["reliefAllocation"] == pytest.approx({
        "publicPp": 15.115, "memberExpansionPp": 13.4885, "generalSalePp": 1.6265,
    })
    assert result["revenueWon"] == 6_600_000_000
    assert result["coverageLow"] == pytest.approx(1.12, abs=0.03)
    assert result["coverageHigh"] == pytest.approx(1.55, abs=0.03)
    assert result["stars"] == 1
    assert result["grossAreaIsEstimate"]
    assert "reliefAllocation" not in funding.estimate(model(target=250, estimate_kind="overlay"), ENTITY, PRICE)


@pytest.mark.parametrize(("current", "price_multiplier", "expected"), [
    (269.77, 2, ("불리", 2)),
    (250, 1, ("보통", 3)),
    (225, 1, ("좋음", 4)),
    (225, 2, ("좋음", 5)),
])
def test_stars_agree_with_the_coverage_grade(current, price_multiplier, expected):
    price = {**PRICE, "won": PRICE["won"] * price_multiplier}
    result = funding.estimate(model(current), ENTITY, price)
    assert (result["grade"], result["stars"]) == expected


def test_official_allocations_and_cost_area_override_assumptions():
    supply = {"plannedFloorAreaRatio": 310, "plannedHouseholds": 1100, "memberHouseholds": 950,
              "publicHousingHouseholds": 100, "buildingSiteAreaSqm": 45000, "grossBuildingAreaSqm": 190000}
    result = funding.estimate(model(reconstructionSupply=supply), ENTITY, PRICE)
    assert (result["allocation"], result["generalSaleHouseholds"], result["targetFar"]) == ("plan_balance", 50, 310)
    assert result["grossBuildingAreaSqm"] == 190000
    assert not result["grossAreaIsEstimate"]
    result = funding.estimate(model(reconstructionSupply={**supply, "generalSaleHouseholds": 0}), ENTITY)
    assert result["status"] == "estimated"
    assert result["coverageLow"] == result["coverageHigh"] == 0


def test_missing_scope_or_price_is_not_a_negative_grade():
    assert funding.estimate(model(target=None), ENTITY, PRICE)["status"] == "unavailable"
    assert funding.estimate(model(profile={"householdScopeDiffers": True}), ENTITY, PRICE)["status"] == "unavailable"
    assert funding.estimate(model(), ENTITY)["priceRequired"]
    supply = {"stale": True, "plannedFloorAreaRatio": 400, "generalSaleHouseholds": 300}
    assert funding.estimate(model(reconstructionSupply=supply), ENTITY, PRICE)["generalSaleHouseholds"] == 27


def test_transaction_price_reference_requires_the_correct_area_and_date():
    day = dt.date(2026, 11, 22)
    trade = {"latestDealExclusiveArea": 84.8, "latestDealPriceEok": 11, "latestDealDate": "2026-11-01"}
    assert funding.trade_price(trade, day=day)["won"] == 1_100_000_000
    assert funding.trade_price({**trade, "latestDealExclusiveArea": 59.8}, day=day) is None
    assert funding.trade_price({**trade, "latestDealDate": "2025-11-01"}, day=day) is None


def test_olympic_funding_uses_six_index_adjusted_contracts():
    entity = {"apartmentId": "11710100002287", "province": "서울특별시", "district": "송파구", "legalDong": "문정동"}
    supply = {"plannedFloorAreaRatio": 297.5, "plannedHouseholds": 6787, "memberHouseholds": 4494,
              "publicHousingHouseholds": 798, "generalSaleHouseholds": 1495, "buildingSiteAreaSqm": 289128.2,
              "allocationEstimated": True}
    result = funding.estimate(model(reconstructionSupply=supply), entity, {**PRICE, "won": 2_500_000_000})
    basis = result["comparableCost"]
    assert (basis["indexMonth"], basis["indexValue"], len(basis["cases"])) == ("2026-09", 139.48, 6)
    assert basis["cases"][0]["adjustedUnitCostWon"] == round(381687000000 / 155794 * 3.3 * 139.48 / 131.02)
    assert basis["unitCostLowWon"] < basis["unitCostMedianWon"] < basis["unitCostHighWon"]
    assert result["costLowWon"] < result["costMedianWon"] < result["costHighWon"]
    assert result["coverageLow"] == pytest.approx(85, abs=1)
    assert result["coverageHigh"] == pytest.approx(133, abs=1)
    assert (result["allocation"], result["grade"], result["stars"]) == ("household_scenario", "좋음", 5)
    assert funding.estimate(model(reconstructionSupply=supply), {**entity, "legalDong": "잠실동"})["status"] == "unavailable"


def test_cost_comparison_requires_five_distinct_contracts_with_index_data():
    record = funding._cost_comparables()["11710100002287"]
    cases = record["cases"]
    assert funding._comparable_cost_basis({**record, "cases": cases[:4] + [cases[0]]}) is None
    assert funding._comparable_cost_basis({**record, "cases": cases[:4] + [{**cases[4], "date": "2025-01-03"}]}) is None


def test_census_peers_fill_missing_dimensions_and_cost_without_inventing_a_price(monkeypatch):
    entity = {**ENTITY, "approvedAt": "2000-01-01"}
    sample = {"currentFar": 200, "scenarioFar": 280, "coverage": 20, "landPerHome": 29,
              "count": 23, "landSampleCount": 19, "region": "서대문구", "filters": []}
    monkeypatch.setattr(funding, "_peer_scenario", lambda *_: sample)
    review = {"aiReview": {"regulatoryComparison": {"version": "renewal-regulatory-v1", "observed": {}}}}
    partial = funding.estimate(review, entity)
    assert (partial["reportedTargetFar"], partial["currentFar"], partial["targetFar"]) == (None, 200, 280)
    assert partial["estimatedFields"][:4] == ["currentFar", "targetFar", "buildingCoverage", "land"]
    assert partial["costLowWon"] > 0 and partial["priceRequired"] and "stars" not in partial
    assert partial["plannedHouseholds"] == sum(partial[key] for key in ("memberHouseholds", "publicHousingHouseholds", "generalSaleHouseholds"))
    result = funding.estimate(review, entity, {**PRICE, "regional": True})
    assert result["referenceRating"] and result["coverageHigh"] > result["coverageLow"] > 0


def test_official_total_and_public_homes_are_kept_when_member_count_is_missing():
    supply = {"plannedFloorAreaRatio": 310, "plannedHouseholds": 1100, "existingHouseholds": 939,
              "publicHousingHouseholds": 100, "buildingSiteAreaSqm": 45000}
    result = funding.estimate(model(reconstructionSupply=supply), ENTITY, PRICE)
    assert (result["memberHouseholds"], result["publicHousingHouseholds"], result["generalSaleHouseholds"]) == (939, 100, 61)
    assert result["allocation"] == "published_total_scenario"
    assert result["estimatedFields"] == ["memberHouseholds"]


def test_published_contract_is_used_only_for_the_exact_complex():
    entity = {"apartmentId": "11710100002359", "province": "서울특별시", "district": "송파구",
              "legalDong": "잠실동", "jibun": "320"}
    result = funding.estimate(model(), entity)
    assert result["contractDate"] == "2025-02-28"
    assert result["costLowWon"] == result["costHighWon"] == 381_687_000_000
    assert "contractDate" not in funding.estimate(model(), {**entity, "jibun": "321"})
