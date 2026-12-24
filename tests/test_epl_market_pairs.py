import math
from itertools import permutations

import pytest

from greenfield.research import epl_market_pairs as replay


ODDS = {
    "AvgH": "2", "AvgD": "3", "AvgA": "6", "Avg>2.5": "4", "Avg<2.5": "2",
    "AvgCH": "6", "AvgCD": "3", "AvgCA": "2", "AvgC>2.5": "2", "AvgC<2.5": "4",
}
MARKET = {
    "season": "2324", "home": "Man City", "away": "Man United",
    "kickoff_day_original": "03/03/2024", "official_ESPN_event_id": "1",
    "fulltime_score": [3, 1], "odds_raw_avg_1x2_ou25": ODDS,
}
MATCH = {"team1": "Manchester City FC", "team2": "Manchester United FC",
         "date": "2024-03-03", "score": {"ft": [3, 1]}}


def test_archive_digest_checked_before_decompression(tmp_path):
    path = tmp_path / replay.ARCHIVES["markets"][0]
    path.parent.mkdir()
    path.write_bytes(b"not the pinned bytes")
    with pytest.raises(ValueError, match="unverified"):
        replay.read_archive(tmp_path, "markets")


@pytest.mark.parametrize("change", [
    {"home": "Man United", "away": "Man City"},
    {"kickoff_day_original": "04/03/2024"},
    {"fulltime_score": [1, 3]},
])
def test_no_reversed_dates_or_conflicting_results(change):
    index = replay.index_markets([{**MARKET, **change}], False, set())
    with pytest.raises(ValueError):
        replay.pair_season("2324", [MATCH], index, partial=True)


def test_duplicate_events_and_fixtures_fail_closed():
    for change in ({"official_ESPN_event_id": "2"}, {"home": "Chelsea"}):
        with pytest.raises(ValueError, match="duplicate"):
            replay.index_markets([MARKET, {**MARKET, **change}], False, set())
    with pytest.raises(KeyError):
        replay.index_markets([{**MARKET, "home": "Manchester"}], False, set())


def test_supplement_never_imputes_or_uses_an_absent_ft_as_a_draw():
    source = {"date": "03/03/2026", "home": "Man City", "away": "Man United",
              "espn_event_id": "2", "official_espn_90m_score": [0, 0], "avg_1x2_ou25_raw_odds": ODDS}
    index = replay.index_markets([source], True, set())
    missing = {**MATCH, "date": "2026-03-03", "score": [0, 0]}
    other = {**MATCH, "date": "2026-03-03", "team1": "Chelsea FC"}
    pairs, counts = replay.pair_season("2526", [missing, other], index, partial=True)
    assert pairs == [] and counts == {"missing_market": 1, "missing_ft": 1}
    with pytest.raises(ValueError, match="incomplete"):
        replay.pair_season("2526", [missing], index)
    draw = {**missing, "score": {"ft": [0, 0]}}
    assert replay.pair_season("2526", [draw], index, partial=True)[0] == [(draw, ODDS)]


def test_distinct_price_columns_and_no_closing_fallback(monkeypatch):
    monkeypatch.setattr(replay, "fit_market_lambdas", lambda wdl, ou: (wdl, ou["2.5"]))
    for phase, expected in [("open", [1/2, 1/3, 1/6, 1/3]), ("close", [1/6, 1/3, 1/2, 2/3])]:
        wdl, over = replay.market_rates(ODDS, phase)
        assert [*wdl, over] == pytest.approx(expected)
    with pytest.raises(ValueError):
        replay.market_rates({**ODDS, "AvgH": "nan"}, "open")
    with pytest.raises(KeyError):
        replay.market_rates({k: v for k, v in ODDS.items() if k != "AvgH"}, "open")


def test_blend_averages_probabilities_not_rates_or_losses():
    mixed = replay.mixed_score((1, 1), (2, 3), [0, 0])
    assert mixed["nll"] == pytest.approx(-math.log((math.exp(-2) + math.exp(-5)) / 2))
    assert mixed == replay.mixed_score((2, 3), (1, 1), [0, 0])


def test_only_earlier_season_can_train_and_all_arms_share_matches():
    matches, _ = replay.pair_season("2324", [MATCH], replay.index_markets([MARKET], False, set()))
    with pytest.raises(ValueError, match="overlapping"):
        replay.evaluate([MATCH], matches)
    result = replay.comparison(replay.evaluate([{**MATCH, "date": "2023-03-03"}], matches))
    assert result["matches"] == 1
    assert set(result["models"]) == {"team", "open", "close", "open_blend", "close_blend"}
    for key, delta in result["deltas"].items():
        candidate, market = (result["models"][k] for k in key.split("_minus_"))
        assert delta["mean_exact_nll"] == candidate["mean_exact_nll"] - market["mean_exact_nll"]
        assert delta["top3_exact_two_sided_p"] == 1.0
        paired = delta["top3_paired"]
        assert paired["gained"] - paired["lost"] == candidate["hits"][3] - market["hits"][3]


def test_previous_season_only_and_supplement_never_enters_primary(monkeypatch, tmp_path):
    fixtures = list(permutations(list(replay.TEAMS)[:20], 2))

    def season(year):
        return [{"date": f"{year}-08-15", "team1": replay.TEAMS[h], "team2": replay.TEAMS[a],
                 "score": [0, 0] if year == 2025 and i < 27 else {"ft": [1, 0]}}
                for i, (h, a) in enumerate(fixtures)]

    archives = {
        "prior": {"matches": season(2022)}, "partial": {"matches": season(2025)},
        "markets": {"rows": [
            {**MARKET, "season": code, "kickoff_day_original": f"15/08/{year}", "home": h, "away": a,
             "official_ESPN_event_id": f"{code}-{i}", "fulltime_score": [1, 0]}
            for code, year in (("2324", 2023), ("2425", 2024)) for i, (h, a) in enumerate(fixtures)
        ]},
        "supplement": {"games": [
            {"date": "15/08/2025", "home": h, "away": a, "espn_event_id": f"2526-{i}",
             "official_espn_90m_score": [1, 0], "avg_1x2_ou25_raw_odds": ODDS}
            for i, (h, a) in enumerate(fixtures[:374])
        ]},
    }
    monkeypatch.setattr(replay, "read_archive", lambda root, key: archives[key])
    monkeypatch.setattr(replay.baseline, "load_season", lambda root, label: season(int(label[:4])))
    trained = []

    def evaluate(training, pairs):
        trained.append(training[0]["date"])
        return pairs

    monkeypatch.setattr(replay, "evaluate", evaluate)
    monkeypatch.setattr(replay, "comparison", len)
    result = replay.replay(tmp_path)
    assert trained == ["2022-08-15", "2023-08-15", "2024-08-15"]
    assert result["complete_seasons"] == 760 and result["supplement_2025-26"] == 347
    assert result["excluded"]["2025-26"] == {"missing_ft": 27, "missing_market": 6}
    assert result["asof_verified_matches"] == 0
