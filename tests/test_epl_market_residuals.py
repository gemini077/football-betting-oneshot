import math
from datetime import date, timedelta

import pytest

from greenfield.research import epl_market_residuals as replay


START = date(2023, 9, 1)


def game(offset, home="A", away="B", score=(2, 1)):
    return {"date": (START + timedelta(days=offset)).isoformat(), "team1": home, "team2": away,
            "score": {"ft": list(score)} if score is not None else [0, 0]}


def feature(rows, fixture):
    table = replay.history_features(rows)
    return table[fixture["date"], fixture["team1"], fixture["team2"]]


def test_prior_only_home_away_and_order_invariance():
    history = [game(i, score=(1, 0) if i < 5 else (1, 1)) for i in range(10)]
    target, future = game(10), game(11)
    expected = ((0.5, -0.6, -0.5), (-0.5, 0.6, 0.5))
    assert feature(history + [target, future], target) == expected
    changed = [game(10, score=(9, 0)), game(11, score=(0, 9))]
    assert feature(reversed(history + changed), target) == expected
    # All of the same team's prior appearances were at the opposite venue.
    reverse = game(10, "B", "A")
    assert feature(history + [reverse], reverse) == ((-0.5, 0.6, None), (0.5, -0.6, None))


def test_opponents_are_rated_before_each_meeting_not_today():
    # For each prior opponent, the five games before facing A have a +1 margin.
    games = []
    for i in range(10):
        for j in range(5):
            games.append(game(j, f"B{i}", f"C{i}", (2, 1)))
        games.append(game(i + 6, "A", f"B{i}", (7, 0)))
        games.append(game(i + 7, f"B{i}", f"C{i}", (0, 9)))
    target = game(30, "A", "D")
    assert feature(games + [target], target)[0] == (1.5, 1.0, 0.0)


def test_no_unknown_ft_as_draw_or_backfill_and_no_stale_history():
    target = game(11)
    rows = [game(i) for i in range(11)]
    rows[-1] = game(10, score=None)
    assert feature(rows + [target], target)[0] == (None, -1.0, None)
    last = game(375)
    assert feature(rows + [last], last)[0] == (None, None, None)
    assert replay.centered((None, 0.3, None), (1.0, 0.1, 0.4)) == pytest.approx((0, 0.2, 0))


def test_reject_ambiguous_or_overlapping_calendars():
    with pytest.raises(ValueError, match="ambiguous"):
        replay.history_features([game(0), game(0, "C", "A")])
    with pytest.raises(ValueError, match="overlapping"):
        replay.season_records([game(0)], [game(0)], [])


def test_unpriced_history_counts_but_target_prices_and_outcome_are_isolated():
    prior = [game(i) for i in range(9)]
    unpriced = game(10)
    target = game(11)
    prices = {"AvgH": "2", "AvgD": "3", "AvgA": "6", "Avg>2.5": "4", "Avg<2.5": "2",
              "AvgCH": "6", "AvgCD": "3", "AvgCA": "2", "AvgC>2.5": "2", "AvgC<2.5": "4"}
    first, = replay.season_records(prior, [unpriced, target], [(target, prices)])
    changed = game(11, score=(0, 4))
    second, = replay.season_records(prior, [unpriced, changed], [(changed, {**prices, "AvgCH": "3"})])
    assert first[1][0][0] == 1.0 and first[1] == second[1]
    assert first[2]["open"] == second[2]["open"]
    assert first[2]["close"] != second[2]["close"]
    assert first[3] != second[3]


def test_signal_means_by_side_ignore_only_missing_values():
    features = [((1.0, 0.0, 0.0), (0.5, 1.0, 0.5)), ((None, 1.0, -1.0), (1.5, -1.0, None))]
    assert replay.centers(features) == ((1.0, 0.5, -0.5), (1.0, 0.0, 0.5))
    assert replay.adjust(1.75, (0, 0, 0), (0.8, -0.1, 0.2)) == 1.75


def test_fitted_coefficients_satisfy_penalized_score_equations():
    observations = [(1.5, (1, -1, 0), 3), (2.2, (0, 1, 0.5), 0), (0.9, (-1, 1, 1), 0)] * 15
    beta = replay.fit_offsets(observations, range(3))
    for j in range(3):
        gradient = sum(x[j] * (actual - replay.adjust(rate, x, beta)) for rate, x, actual in observations)
        assert gradient == pytest.approx(25 * beta[j], abs=1e-9)
    single = replay.fit_offsets(observations, (0,))
    assert single[0] > 0 and single[1:] == (0.0, 0.0)
    with pytest.raises(ValueError, match="unstable"):
        replay.fit_offsets([(1, (1, 1, 1), 200)], (0,))


def test_week_resampling_uses_full_calendar_weeks_and_preserves_constant_delta():
    days = ["2024-12-30", "2025-01-01", "2025-01-06", "2025-01-13"]
    assert replay.weekly_interval(days, [0.25] * 4) == {"weeks": 3, "nll_delta_ci95": [0.25, 0.25]}
    with pytest.raises(ValueError, match="insufficient"):
        replay.weekly_interval(days[:3], [1] * 3)


def test_one_fit_per_phase_and_no_retraining_on_evaluation_or_supplement(monkeypatch):
    features = ((1.0, 0.5, 0.25), (-1.0, 0.0, -0.25))
    missing = ((None,) * 3,) * 2
    rates = {"open": (1.2, 1.0), "close": (1.5, 0.8)}
    fitted = []
    original = replay.train

    def train(records, means, phase):
        fitted.append((phase, {r[0] for r in records}))
        return original(records, means, phase)

    def cohorts(root):
        for year in (2023, 2024, 2025):
            rows = [{"date": f"{year}-09-01"}]
            yield f"{year}-{(year + 1) % 100}", [], rows, [None] * (380 if year != 2025 else 347), {}

    def records(prior, rows, matches):
        year = rows[0]["date"][:4]
        return [(f"{year}-09-{1 + 7 * (i % 3):02}", features if i else missing, rates, [1, 1])
                for i in range(len(matches))]

    monkeypatch.setattr(replay, "train", train)
    monkeypatch.setattr(replay.market, "matched_seasons", cohorts)
    monkeypatch.setattr(replay, "season_records", records)
    report = replay.replay(None)
    assert fitted == [(phase, {"2023-09-01", "2023-09-08", "2023-09-15"}) for phase in ("open", "close")]
    assert report["asof_verified_matches"] == 0
    for key, size in (("evaluation", 380), ("supplement", 347)):
        summary = report[key]
        assert summary["matches"] == size
        assert summary["all_signals_both_teams"] == size - 1
        for phase, (h, a) in rates.items():
            assert summary[phase]["joint"]["nll_delta"] == 0
            assert summary[phase]["complete_cases"]["matches"] == size - 1
            assert summary[phase]["market"]["mean_exact_nll"] == pytest.approx(h + a - math.log(h * a))
