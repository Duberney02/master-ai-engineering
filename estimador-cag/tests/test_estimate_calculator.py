"""Deterministic calculator (Session 12, group 4). Pure Python: no LLM, no I/O."""

import math

import pytest

from app.generation.agentic.estimate_calculator import (
    CONTINGENCY_FACTOR,
    CalculationComponent,
    CalculationError,
    calculate,
)


def _c(name, *hours, ids=None):
    return CalculationComponent(name, tuple(hours), tuple(ids if ids is not None else range(1, len(hours) + 1)))


def test_even_count_uses_the_mean_of_the_two_middle_values():
    # median(940, 1150) = 1045 -> x1.15 = 1201.75 -> 1201.8 (ROUND_HALF_UP, not float luck)
    result = calculate([_c("backend", 940, 1150)])
    assert result.components[0].median_hours == 1045.0
    assert result.components[0].estimated_hours == 1201.8


def test_odd_count_uses_the_middle_value_regardless_of_order():
    a = calculate([_c("backend", 100, 300, 200)])
    b = calculate([_c("backend", 300, 200, 100)])
    assert a.components[0].median_hours == 200.0 and a.components[0].estimated_hours == 230.0
    assert (
        a == calculate([_c("backend", 100, 200, 300)])
        and a.components[0].estimated_hours == b.components[0].estimated_hours
    )


def test_single_reference_gets_the_contingency():
    assert calculate([_c("mobile", 780)]).components[0].estimated_hours == 897.0


def test_contingency_is_fifteen_percent_and_applied_once():
    assert float(CONTINGENCY_FACTOR) == 0.15
    result = calculate([_c("a", 100), _c("b", 200)])
    assert [c.estimated_hours for c in result.components] == [115.0, 230.0]
    assert result.known_subtotal_hours == 345.0  # plain sum: 100+200 = 300 * 1.15, not 1.15 applied again on the total


def test_rounding_is_half_up_to_one_decimal_and_consistent():
    # 10.5 * 1.15 = 12.075 -> 12.1 ; 1.3 * 1.15 = 1.495 -> 1.5 ; Decimal avoids binary-float surprises
    assert calculate([_c("x", 10.5)]).components[0].estimated_hours == 12.1
    assert calculate([_c("x", 1.3)]).components[0].estimated_hours == 1.5
    assert calculate([_c("x", 3)]).components[0].estimated_hours == 3.5  # 3.45 -> 3.5


def test_subtotal_is_the_sum_of_rounded_components():
    result = calculate([_c("x", 10.5), _c("y", 1.3)])
    assert result.known_subtotal_hours == pytest.approx(12.1 + 1.5)


def test_breakdown_keeps_every_component_in_order_with_sources():
    result = calculate([_c("backend", 120, 140, ids=[9, 3]), _c("sap"), _c("mobile", 60, ids=[5])])
    assert [c.name for c in result.components] == ["backend", "sap", "mobile"]
    assert result.components[0].source_ids == (3, 9) and result.components[0].reference_count == 2
    assert result.components[1].reference_count == 0


def test_unbudgeted_component_has_unknown_hours_not_zero_and_is_not_in_the_total():
    result = calculate([_c("backend", 100), _c("sap")])
    sap = result.components[1]
    assert sap.unbudgeted and sap.estimated_hours is None and sap.median_hours is None
    assert result.known_subtotal_hours == 115.0
    assert result.unbudgeted_components == ("sap",)
    assert result.complete is False


def test_known_subtotal_is_labelled_as_not_the_project_total():
    summary = calculate([_c("backend", 100), _c("sap")]).to_dict()["summary"]
    assert "KNOWN SUBTOTAL" in summary and "NOT the total" in summary and "sap" in summary and "not zero" in summary


def test_complete_estimate_is_flagged_complete():
    result = calculate([_c("a", 100), _c("b", 50)])
    assert result.complete and result.unbudgeted_components == ()
    assert "all 2 components" in result.to_dict()["summary"]


def test_all_components_without_references_have_no_subtotal_instead_of_zero():
    result = calculate([_c("a"), _c("b")])
    assert result.known_subtotal_hours is None and result.complete is False
    assert result.to_dict()["total_hours"] is None
    assert [c.estimated_hours for c in result.components] == [None, None]
    assert "unknown, not zero" in result.to_dict()["summary"]


@pytest.mark.parametrize("bad", [-1, 0, math.nan, math.inf, -math.inf, True, "10", None])
def test_invalid_reference_values_are_rejected(bad):
    with pytest.raises(CalculationError):
        calculate([CalculationComponent("a", (bad,), (1,))])


def test_blank_and_duplicate_names_are_rejected():
    with pytest.raises(CalculationError):
        calculate([_c("  ", 10)])
    with pytest.raises(CalculationError):
        calculate([_c("Backend  API", 10), _c("backend api", 20)])


def test_no_components_is_not_complete():
    result = calculate([])
    assert result.components == () and result.known_subtotal_hours is None and not result.complete


def test_equivalent_inputs_give_identical_results_and_serialization():
    one = calculate([_c("a", 940, 1150, ids=[1, 2]), _c("b", 780, ids=[3])])
    two = calculate([_c("a", 1150, 940, ids=[2, 1]), _c("b", 780, ids=[3])])
    assert one == two and one.to_dict() == two.to_dict()
    assert one.to_dict()["components"][0]["estimated_hours"] == 1201.8


def test_result_is_json_serializable():
    import json

    json.dumps(calculate([_c("a", 100), _c("b")]).to_dict())
