"""Offline EPL comparison. Opening/closing labels lack per-quote timestamps."""

import argparse
import gzip
import hashlib
import json
from datetime import datetime
from pathlib import Path

from greenfield.research import epl_score_replay as baseline
from greenfield.research.gf214_preko_bet365_shadow import inverse_normalize, poisson_pmf, score_grid
from greenfield.research.gf215_preko_pair_blend import blend, rank
from scripts.market_score_math import fit_market_lambdas
from scripts.pme_champion_paired_audit import binom2


ARCHIVES = {
    "prior": ("data/2022-23_en1_original_snapshot_20261011.json",
              "8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b"),
    "partial": ("data/2025-26_en1.json",
                "d6070bdf731546ccf97767f062e8af4bd26dd309dee69f6092025bf9c78f43c1"),
    "markets": ("results/market_openclose_epl_2324_2425_760_independent_espn_audit.json.gz",
                "21926506643972ae96f5df5bac4b5861e01e67ee323a4f374941029c9e3168a0"),
    "supplement": ("results/gf129_loh2526_374_pregame_market_espn_research.json.gz",
                   "962c14b6cde286d869e1ad677f2d251a2209b6f2434e894f73bb07153df44606"),
}

# Exact labels in the pinned archives only. No fuzzy matching or score-based identity.
TEAMS = {
    "Arsenal": "Arsenal FC", "Aston Villa": "Aston Villa FC", "Bournemouth": "AFC Bournemouth",
    "Brentford": "Brentford FC", "Brighton": "Brighton & Hove Albion FC", "Burnley": "Burnley FC",
    "Chelsea": "Chelsea FC", "Crystal Palace": "Crystal Palace FC", "Everton": "Everton FC",
    "Fulham": "Fulham FC", "Ipswich": "Ipswich Town FC", "Leicester": "Leicester City FC",
    "Liverpool": "Liverpool FC", "Luton": "Luton Town FC", "Man City": "Manchester City FC",
    "Man United": "Manchester United FC", "Newcastle": "Newcastle United FC",
    "Nott'm Forest": "Nottingham Forest FC", "Sheffield United": "Sheffield United FC",
    "Southampton": "Southampton FC", "Tottenham": "Tottenham Hotspur FC",
    "West Ham": "West Ham United FC", "Wolves": "Wolverhampton Wanderers FC",
    "Leeds": "Leeds United FC", "Sunderland": "Sunderland AFC",
}


def read_archive(root, key):
    filename, expected = ARCHIVES[key]
    raw = (root / filename).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"unverified {key} archive")
    return json.loads(gzip.decompress(raw) if filename.endswith(".gz") else raw)


def index_markets(rows, supplement, seen):
    index = {}
    for row in rows:
        season = "2526" if supplement else row["season"]
        day = datetime.strptime(row["date" if supplement else "kickoff_day_original"], "%d/%m/%Y")
        event = row["espn_event_id" if supplement else "official_ESPN_event_id"]
        key = (season, day.date().isoformat(), TEAMS[row["home"]], TEAMS[row["away"]])
        if not event or event in seen or key in index:
            raise ValueError("missing or duplicate market identity")
        seen.add(event)
        index[key] = (
            row["official_espn_90m_score" if supplement else "fulltime_score"],
            row["avg_1x2_ou25_raw_odds" if supplement else "odds_raw_avg_1x2_ou25"],
        )
    return index


def pair_season(season, rows, index, *, partial=False):
    matched = []
    missing_market = missing_ft = 0
    for row in rows:
        key = (season, row["date"], row["team1"], row["team2"])
        if key not in index:
            missing_market += 1
            continue
        result, odds = index[key]
        if not isinstance(row["score"], dict):
            missing_ft += 1
            continue
        if result != row["score"]["ft"]:
            raise ValueError("conflicting regulation result")
        matched.append((row, odds))
    if len(matched) + missing_ft != sum(k[0] == season for k in index):
        raise ValueError("unmatched market date or orientation")
    if not partial and (missing_market or missing_ft):
        raise ValueError("incomplete primary cohort")
    return matched, {"missing_market": missing_market, "missing_ft": missing_ft}


def market_rates(odds, phase):
    prefix = {"open": "Avg", "close": "AvgC"}[phase]
    wdl = inverse_normalize([odds[prefix + side] for side in ("H", "D", "A")])
    over, _ = inverse_normalize([odds[prefix + side] for side in (">2.5", "<2.5")])
    return fit_market_lambdas(wdl, {"2.5": over})


def mixed_score(team, market, actual):
    def grid(values):
        return {tuple(map(int, c["score"].split("-"))): c["probability"] for c in score_grid(*values)}

    def probability(h, a):
        return sum(poisson_pmf(x, h) * poisson_pmf(y, a) for x, y in (team, market)) / 2

    ranking = rank(blend(grid(team), grid(market)), 5)
    return baseline.score_ranked(ranking, probability, actual)


def evaluate(training, matches):
    if not matches or max(r["date"] for r in training) >= min(r["date"] for r, _ in matches):
        raise ValueError("empty or overlapping evaluation")
    fitted = baseline.fit(training)
    pairs = []
    for row, odds in matches:
        team = baseline.rates(fitted, row["team1"], row["team2"])["team_shrunk"]
        actual = row["score"]["ft"]
        scores = {"team": baseline.score(team, actual)}
        for phase in ("open", "close"):
            market = market_rates(odds, phase)
            scores[phase] = baseline.score(market, actual)
            scores[phase + "_blend"] = mixed_score(team, market, actual)
        pairs.append(scores)
    return pairs


def comparison(pairs):
    models, deltas = {}, {}
    for phase in ("open", "close"):
        for other in ("team", phase + "_blend"):
            summary = baseline.summarize(pairs, (phase, other))
            models[phase], models[other] = summary[phase], summary[other]
            top3 = summary["top3_paired"]
            deltas[other + "_minus_" + phase] = {
                "mean_exact_nll": models[other]["mean_exact_nll"] - models[phase]["mean_exact_nll"],
                "top3_paired": top3,
                "top3_exact_two_sided_p": binom2(top3["gained"], top3["lost"]),
            }
    return {"matches": len(pairs), "models": models, "deltas": deltas}


def matched_seasons(root):
    """Yield each validated season with its full calendar and matched subset in order."""
    prior = read_archive(root, "prior")["matches"]
    baseline.validate_season(prior, 2022)
    partial = read_archive(root, "partial")["matches"]
    baseline.validate_season(partial, 2025, allow_unscored=True)
    seen = set()
    markets = index_markets(read_archive(root, "markets")["rows"], False, seen)
    extra = index_markets(read_archive(root, "supplement")["games"], True, seen)
    if len(markets) != 760 or len(extra) != 374:
        raise ValueError("unexpected archive coverage")
    for season, label in (("2324", "2023-24"), ("2425", "2024-25"), ("2526", "2025-26")):
        supplemental = season == "2526"
        rows = partial if supplemental else baseline.load_season(root / "data", label)
        matches, excluded = pair_season(season, rows, extra if supplemental else markets,
                                        partial=supplemental)
        yield label, prior, rows, matches, excluded
        prior = rows


def replay(root):
    result = {"scope": "retrospective_only", "quote_timestamps_available": False,
              "asof_verified_matches": 0, "excluded": {}}
    primary = []
    for label, prior, _, matches, excluded in matched_seasons(root):
        pairs = evaluate(prior, matches)
        result["excluded"][label] = excluded
        if label == "2025-26":
            result["supplement_2025-26"] = comparison(pairs)
        else:
            result[label] = comparison(pairs)
            primary.extend(pairs)
    result["complete_seasons"] = comparison(primary)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="local greenfield directory containing data/ and results/")
    print(json.dumps(replay(parser.parse_args().root), indent=2, allow_nan=False))
