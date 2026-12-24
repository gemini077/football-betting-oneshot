"""Retrospective GF-02 replay. Local files only, no odds, no serving or writes."""

import argparse
import hashlib
import json
import math
from datetime import date
from pathlib import Path

from greenfield.research.gf214_preko_bet365_shadow import poisson_pmf, score_grid, top_scores


PINS = {
    "2023-24": "03e13eafbf78dfe00d7e89dd3bf6643986eb6e8fd86c7664aeb8c5bc0bed88d0",
    "2024-25": "c3d18f552d83382cd4b6b21127adbbfe38e7f8618ddc979fb5404f2df07d0a75",
}
MODELS = ("pooled_league", "team_shrunk")
TOP = (1, 3, 5)


def load_season(directory, season):
    raw = (directory / f"{season}_en1.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != PINS[season]:
        raise ValueError(f"unverified snapshot for {season}")
    rows = json.loads(raw)["matches"]
    validate_season(rows, int(season[:4]))
    return rows


def validate_season(rows, year, *, allow_unscored=False):
    pairs = set()
    teams = set()
    for row in rows:
        home, away = row["team1"], row["team2"]
        if not home or not away or home == away or (home, away) in pairs:
            raise ValueError("invalid or duplicate fixture")
        pairs.add((home, away))
        teams.update((home, away))
        if not date(year, 8, 1) <= date.fromisoformat(row["date"]) <= date(year + 1, 6, 30):
            raise ValueError("out of season")
        score_data = row.get("score")
        if allow_unscored and score_data == [0, 0]:
            # The partial snapshot uses a list instead of an explicit FT field.
            continue
        goals = score_data.get("ft") if isinstance(score_data, dict) else None
        if not isinstance(goals, list) or len(goals) != 2 or any(type(g) is not int or g < 0 for g in goals):
            raise ValueError("invalid regulation score")
    if len(pairs) != 380 or len(teams) != 20:
        raise ValueError("incomplete season")


def fit(training):
    """GF-02 venue ratios with the original fixed prior of 12 league-average games."""
    means = tuple(math.fsum(r["score"]["ft"][i] for r in training) / len(training) for i in (0, 1))
    ratios = {}
    for venue in ("team1", "team2"):
        for team in {r[venue] for r in training}:
            games = [r["score"]["ft"] for r in training if r[venue] == team]
            ratios[venue, team] = tuple(
                (sum(g[i] for g in games) + 12 * mean) / (len(games) + 12) / mean
                for i, mean in enumerate(means)
            )
    return means, ratios


def rates(fitted, home, away):
    means, ratios = fitted
    h = ratios.get(("team1", home), (1, 1))
    a = ratios.get(("team2", away), (1, 1))
    adjusted = (means[0] * (h[0] * a[0]), means[1] * (a[1] * h[1]))
    return {name: tuple(min(4.5, max(0.25, x)) for x in values)
            for name, values in zip(MODELS, (means, adjusted))}


def score(lambdas, actual):
    # Use the existing grid only for ranking. Evaluate untruncated exact cells.
    ranking = top_scores(score_grid(*lambdas), 5)

    def probability(h, a):
        return poisson_pmf(lambdas[0], h) * poisson_pmf(lambdas[1], a)

    return score_ranked(ranking, probability, actual)


def score_ranked(ranking, probability, actual):
    observed = f"{actual[0]}-{actual[1]}"
    return {
        "hits": {k: observed in ranking[:k] for k in TOP},
        "nll": -math.log(probability(*actual)),
        "top3_mass": math.fsum(probability(*map(int, cell.split("-"))) for cell in ranking[:3]),
    }


def summarize(pairs, models=MODELS):
    reference, candidate = models
    result = {"matches": len(pairs)}
    for model in models:
        rows = [p[model] for p in pairs]
        result[model] = {
            "hits": {k: sum(r["hits"][k] for r in rows) for k in TOP},
            "mean_exact_nll": math.fsum(r["nll"] for r in rows) / len(rows),
            "mean_top3_mass": math.fsum(r["top3_mass"] for r in rows) / len(rows),
        }
    for k in TOP:
        base = [p[reference]["hits"][k] for p in pairs]
        team = [p[candidate]["hits"][k] for p in pairs]
        result[f"top{k}_paired"] = {
            "gained": sum(b and not a for a, b in zip(base, team)),
            "lost": sum(a and not b for a, b in zip(base, team)),
        }
    return result


def replay(directory):
    training = load_season(directory, "2023-24")
    evaluation = load_season(directory, "2024-25")
    train_end = max(r["date"] for r in training)
    eval_start = min(r["date"] for r in evaluation)
    if train_end >= eval_start:
        raise ValueError("training overlaps evaluation")
    fitted = fit(training)
    known = {r["team1"] for r in training}
    groups = {"both_known": [], "unseen_team": []}
    for row in evaluation:
        home, away = row["team1"], row["team2"]
        forecasts = rates(fitted, home, away)
        group = "both_known" if {home, away} <= known else "unseen_team"
        groups[group].append({m: score(values, row["score"]["ft"]) for m, values in forecasts.items()})
    return {
        "scope": "retrospective_only", "sha256": PINS,
        "training_end": train_end, "evaluation_start": eval_start,
        "all": summarize(groups["both_known"] + groups["unseen_team"]),
        **{name: summarize(pairs) for name, pairs in groups.items() if pairs},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory with the two pinned OpenFootball snapshots")
    print(json.dumps(replay(parser.parse_args().directory), indent=2, allow_nan=False))
