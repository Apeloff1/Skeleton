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


def _pacing(times: list[float], target: float) -> dict:
    """Summarize recorded completions, without assuming independent players."""
    from skeleton.ai.mathematics import median_absolute_deviation, quantile

    ordered = sorted(times)
    # A recommendation must cover the requested share in the observed
    # sample. An interpolated percentile between observations can miss it.
    limits = []
    for share in (50, 75, 90, 95):
        index = (len(times) * share + 99) // 100 - 1
        limit = ordered[index]
        limits.append({
            "percent": share,
            "seconds": limit,
            "covered_runs": sum(t <= limit for t in times),
        })
    return {
        "on_time_percent": round(100 * sum(t <= target for t in times) / len(times), 2),
        "median_absolute_deviation_seconds": round(median_absolute_deviation(times), 4),
        "p90_seconds": round(quantile(times, 0.9), 4),
        "observed_limits": limits,
    }


def compare_times(previous_ms: list[int], current_ms: list[int], target_ms: int) -> dict:
    """Compare two validated sessions at a single deadline, in milliseconds."""
    from skeleton.ai.mathematics import median as midpoint, quantile, wasserstein_distance_1d

    before, after = previous_ms, current_ms
    if before == after or before[:len(after)] == after:
        raise ValueError("The second export must contain new times.")
    # The Game Room exports the full timer history. A later snapshot of
    # the same run list must not count earlier observations a second time.
    appended = after[:len(before)] == before
    if appended:
        after = after[len(before):]

    def percent(values):
        return 100 * sum(t <= target_ms for t in values) / len(values)

    return {
        "mode": "appended" if appended else "separate",
        "previous_runs": len(before),
        "current_runs": len(after),
        "common_target_seconds": target_ms / 1000,
        "previous_on_time_percent": round(percent(before), 2),
        "current_on_time_percent": round(percent(after), 2),
        "on_time_change_points": round(percent(after) - percent(before), 2),
        "median_change_seconds": round((midpoint(after) - midpoint(before)) / 1000, 4),
        "p90_change_seconds": round((quantile(after, 0.9) - quantile(before, 0.9)) / 1000, 4),
        "wasserstein_seconds": round(wasserstein_distance_1d(before, after) / 1000, 4),
    }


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
        "pacing": _pacing(times, target),
        "guidance": guidance,
        "cautions": cautions,
    }
