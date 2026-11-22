import remodeling_supply


def apartment(apartment_id, name, district, dong, lot, province="서울특별시"):
    return dict(apartmentId=apartment_id, name=name, province=province, district=district,
                legalDong=dong, jibun=lot)


def test_household_growth_uses_revised_local_peer_plans():
    entity = apartment("11710100002336", "거여5단지", "송파구", "거여동", "294")
    plan = remodeling_supply.review(entity)

    assert (plan["existingHouseholds"], plan["plannedHouseholds"], plan["addedHouseholds"]) == (605, 695, 90)
    assert plan["growthPercent"] == 14.9
    assert "generalSale" not in plan
    comparison = plan["comparison"]
    assert (comparison["count"], comparison["region"], comparison["direction"]) == (4, "송파구", "higher")
    assert comparison["medianGrowthPercent"] == 11.6
    assert next(peer for peer in comparison["peers"] if peer["name"].startswith("문정건영"))["growthPercent"] == 11.9


def test_plan_rejects_wrong_identity_and_partial_scope():
    entity = apartment("11710100002336", "거여5단지", "송파구", "거여동", "294")
    assert remodeling_supply.review(dict(entity, apartmentId="wrong")) is None
    assert remodeling_supply.review(dict(entity, jibun="293")) is None
    assert remodeling_supply.review(dict(entity, sectionIdentity="partial")) is None


def test_general_sale_and_joint_project_counts_come_from_published_sources():
    first = apartment("11710100002257", "가락(1차)쌍용아파트", "송파구", "가락동", "140")
    plan = remodeling_supply.review(first)
    assert plan["addedHouseholds"] == plan["generalSale"]["households"] == 277
    assert plan["generalSale"]["label"] == "일반분양 예정"

    joint = apartment("41117100006123", "신성아파트", "수원영통구", "영통동", "963-2", "경기도")
    plan = remodeling_supply.review(joint)
    assert plan["projectScope"] == "신성·신안·쌍용·진흥아파트"
    assert plan["existingHouseholds"] == 1616
    assert plan["addedHouseholds"] == 242


def test_suwon_projects_with_similar_names_use_their_own_approval():
    public = apartment("41117100006112", "벽적골주공휴먼시아8단지", "수원영통구",
                       "영통동", "972-2", "경기도")
    private = apartment("41117100006110", "두산아파트", "수원영통구",
                        "영통동", "973-3", "경기도")
    assert remodeling_supply.review(public)["plannedHouseholds"] == 1687
    assert remodeling_supply.review(private)["plannedHouseholds"] == 2035
    assert remodeling_supply.review(dict(public, jibun="973-3")) is None


def test_published_general_sale_can_differ_from_the_number_of_new_homes():
    entity = apartment("41135100006249", "느티마을(3단지)(공무원)", "성남분당구",
                       "정자동", "88", "경기도")
    plan = remodeling_supply.review(entity)
    assert plan["addedHouseholds"] == 103
    assert plan["generalSale"]["households"] == 102


def test_namsan_reported_counts_apply_only_to_private_housing():
    entity = apartment("11140100000123", "남산타운", "중구", "신당동", "844")
    plan = remodeling_supply.reference_plan(dict(entity, households=3116))
    assert plan["reported"] and plan["plannedHouseholds"] == 3583
    assert plan["generalSale"]["households"] == 467
    other = remodeling_supply.reference_plan(dict(entity, households=5150))
    assert not (other or {}).get("reported")
