"""Regression checks for the local playtest pacing report."""

import json

import pytest

from skeleton.app.playtest_timing import analyze_times


def test_first_record_has_descriptive_results_only():
    result = analyze_times([4.25], 4.25)
    assert result["runs"] == 1 and result["missed_target"] == 0
    assert result["median_seconds"] == result["fastest_seconds"] == result["slowest_seconds"] == 4.25
    assert result["forecast_seconds"] is None and result["interval_seconds"] is None
    assert result["backtest"]["predictions"] == 0
    assert result["backtest"]["mean_absolute_error_seconds"] is None
    assert result["backtest"]["next_method"] is None
    assert "four" in result["cautions"][-1]


def test_short_history_gives_estimate_but_withholds_inadequately_supported_range():
    result = analyze_times([1, 4.5, 3, 1.5], 3)
    assert result["forecast_seconds"] == 2.5
    assert result["backtest"]["next_method"] == "rolling_mean"
    assert result["missed_target"] == 1
    assert result["interval_seconds"] is None
    assert analyze_times([4] * 11, 4)["interval_seconds"] is None
    assert analyze_times([4] * 12, 4)["interval_seconds"] == [4, 4]


def test_forecast_scores_only_predictions_issued_before_each_completion():
    # Before run five the estimate is 28. The first miss is 5 seconds,
    # then each last-run prediction misses by 2. Retrospectively using
    # the final winner on every run would incorrectly report an MAE of 2.
    times = list(range(31, 8, -2))
    result = analyze_times(times, 20)
    assert result["backtest"]["predictions"] == 8
    assert result["backtest"]["mean_absolute_error_seconds"] == (5 + 7 * 2) / 8
    assert result["backtest"]["last_run_mean_absolute_error_seconds"] == 2
    assert result["backtest"]["next_method"] == "last_run"
    assert result["forecast_seconds"] == 9
    # The conservative conformal rank for eight misses at 80% is eight.
    assert result["interval_seconds"] == [4, 14]
    assert result["median_seconds"] == 20 and result["missed_target"] == 6
    assert analyze_times(times[::-1], 20)["forecast_seconds"] == 31
    assert times == list(range(31, 8, -2))


def test_extremes_are_bounded_reproducible_and_independent_of_the_design_goal():
    times = [0.001, 86400] * 128
    first = analyze_times(times, 0.001)
    assert first == json.loads(json.dumps(analyze_times(times, 0.001), allow_nan=False))
    second = analyze_times(times, 86400)
    assert first["missed_target"] == 128 and second["missed_target"] == 0
    assert first["forecast_seconds"] == second["forecast_seconds"]
    assert first["backtest"] == second["backtest"]
    assert first["interval_seconds"] == second["interval_seconds"]
    assert 0 <= first["interval_seconds"][0] <= first["forecast_seconds"] <= first["interval_seconds"][1]


@pytest.mark.parametrize(
    "value", [True, None, "1", [], -1, 0, 0.0001, 86401, float("inf"), float("nan"), 10**400]
)
def test_invalid_durations_fail_before_analysis(value):
    with pytest.raises(ValueError):
        analyze_times([1, value], 2)
    with pytest.raises(ValueError):
        analyze_times([1], value)


@pytest.mark.parametrize("runs", [(), (1,), None, {}, [], [1] * 257])
def test_invalid_run_list_rejected(runs):
    with pytest.raises(ValueError):
        analyze_times(runs, 2)
