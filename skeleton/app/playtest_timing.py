"""Local pacing feedback for completed playtests of a single level."""

from __future__ import annotations

from statistics import fmean, median

_WARMUP = 4
_WINDOW = 8
_CALIBRATION = 8


def _duration(value: int | float) -> float:
    # Check the bound before float conversion, including for arbitrary-size integers.
    if type(value) not in (int, float) or not 0.001 <= value <= 86400:
        raise ValueError("Use 0.001 to 86400 seconds for each completion and the target.")
    return float(value)


def _forecast(times: list[float]) -> tuple[float | None, list[float] | None, dict]:
    """Simulate each next run in order, then use all observed runs to predict one more."""
    backtest: dict[str, int | float | str | None] = {
        "predictions": 0,
        "mean_absolute_error_seconds": None,
        "last_run_mean_absolute_error_seconds": None,
        "next_method": None,
        "window_runs": _WINDOW,
        "nominal_coverage": 0.8,
    }
    if len(times) < _WARMUP:
        return None, None, backtest

    from skeleton.jeeves.predictive import (
        ForecastMethod,
        ForecastObservation,
        HistoricalForecaster,
        HistoricalSeries,
    )
    from skeleton.jeeves.probabilistic import conformal_quantile

    errors: list[float] = []
    last_errors: list[float] = []
    mean_errors: list[float] = []
    estimate: float | None = None
    interval = None
    observations = tuple(ForecastObservation(i, t) for i, t in enumerate(times))
    for stop in range(_WARMUP, len(times) + 1):
        series = HistoricalSeries("playtest-seconds", observations[max(0, stop - _WINDOW):stop])
        average = HistoricalForecaster.fit(series, ForecastMethod.MEAN).forecast(1)[0].predicted
        last = series.values[-1]
        # Both candidates see only the earlier runs. Score the chosen prediction
        # before updating the rolling contest, including when the winner changes.
        use_last = sum(last_errors[-_WINDOW:]) < sum(mean_errors[-_WINDOW:])
        predicted = last if use_last else average
        if stop == len(times):
            backtest["next_method"] = "last_run" if use_last else "rolling_mean"
            estimate = round(predicted, 3)
            if len(errors) >= _CALIBRATION:
                radius = conformal_quantile(errors, alpha=0.2)
                interval = [max(0.0, round(predicted - radius, 3)), round(predicted + radius, 3)]
            break
        actual = times[stop]
        errors.append(abs(predicted - actual))
        last_errors.append(abs(last - actual))
        mean_errors.append(abs(average - actual))

    if errors:
        backtest["predictions"] = len(errors)
        backtest["mean_absolute_error_seconds"] = round(fmean(errors), 3)
        backtest["last_run_mean_absolute_error_seconds"] = round(fmean(last_errors), 3)
    return estimate, interval, backtest


def analyze_times(seconds: list[int | float], target_seconds: int | float) -> dict:
    """Review 1–256 ordered completions. A finish at the time limit counts as on time."""
    if type(seconds) is not list or not 1 <= len(seconds) <= 256:
        raise ValueError("Provide 1 to 256 completed runs in play order.")
    target = _duration(target_seconds)
    times = [_duration(value) for value in seconds]
    missed = sum(value > target for value in times)
    estimate, interval, backtest = _forecast(times)
    cautions = ["Compare completed runs on the same build. Abandoned runs are excluded."]
    if estimate is None:
        cautions.append("Record at least four completions for a next-run estimate.")
    elif interval is None:
        cautions.append("Record at least twelve completions for a timing range.")
    else:
        cautions.append(
            "The range uses past errors and aims for 80% coverage. Practice and player changes can reduce it."
        )
    if missed * 2 >= len(times):
        guidance = "Review slow sections and checkpoint spacing before tightening the time limit."
    elif missed:
        guidance = "Replay the runs over target and check where players lost time."
    else:
        guidance = "Try the same time limit with a new player before raising the difficulty."
    return {
        "runs": len(times),
        "target_seconds": target,
        "median_seconds": round(median(times), 3),
        "fastest_seconds": min(times),
        "slowest_seconds": max(times),
        "missed_target": missed,
        "forecast_seconds": estimate,
        "interval_seconds": interval,
        "backtest": backtest,
        "guidance": guidance,
        "cautions": cautions,
    }
