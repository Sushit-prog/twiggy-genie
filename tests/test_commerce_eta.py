from __future__ import annotations

import pytest

from twiggy_genie.commerce import eta


def test_haversine_known_distances() -> None:
    assert eta.haversine_km(12.97, 77.59, 12.97, 77.59) == pytest.approx(0.0)
    assert eta.haversine_km(0.0, 0.0, 1.0, 0.0) == pytest.approx(111.19, abs=0.2)
    assert eta.haversine_km(0.0, 0.0, 0.0, 90.0) == pytest.approx(10007.5, abs=2.0)


def test_haversine_rejects_invalid_coordinates() -> None:
    with pytest.raises(ValueError, match="coordinates out of range"):
        eta.haversine_km(91.0, 0.0, 0.0, 0.0)
    with pytest.raises(ValueError, match="coordinates out of range"):
        eta.haversine_km(0.0, -181.0, 0.0, 0.0)


def test_travel_minutes_formula() -> None:
    assert eta.travel_minutes(0.0) == 5
    assert eta.travel_minutes(1.0) == 8
    assert eta.travel_minutes(3.0) == 14
    assert eta.travel_minutes(10.0) == 35
    assert eta.travel_minutes(20.0) == 65


def test_travel_minutes_rejects_negative_distance() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        eta.travel_minutes(-1.0)


def test_order_eta_adds_preparation_to_travel() -> None:
    assert eta.order_eta_minutes(12.97, 77.59, 12.97, 77.59, 15) == 20
    assert eta.order_eta_minutes(0.0, 0.0, 1.0, 0.0, 20) == 359


def test_best_achievable_eta_uses_minimum_preparation() -> None:
    assert eta.best_achievable_eta_minutes(12.97, 77.59, 12.97, 77.59, [10, 25, 7]) == 12
    assert eta.best_achievable_eta_minutes(12.97, 77.59, 12.97, 77.59, []) is None


def test_eta_module_docstring_states_straight_line_approximation() -> None:
    assert eta.__doc__ is not None
    assert "Haversine" in eta.__doc__
    assert "not actual road distance" in eta.__doc__
