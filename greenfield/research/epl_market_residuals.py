"""Offline EPL market-error screen. No quote timestamps or serving integration."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import groupby
import json
import math
from pathlib import Path
from random import Random
from statistics import fmean

from greenfield.research import epl_market_pairs as market
from greenfield.research import epl_score_replay as baseline


SIGNALS = ("form", "opponents", "venue")
PHASES = ("open", "close")
RIDGE = 25.0  # GF-54 shared log-rate offset penalty.


@dataclass(frozen=True)
class Appearance:
    day: date
    side: int
    margin: int | None
    opponent_prior: float | None


def recent_margin(games, count):
    # A missing FT occupies its actual place. Never backfill it with an older result.
    last = games[-count:]
    if len(last) != count or any(g.margin is None for g in last):
        return None
    return fmean(g.margin for g in last)


def signals(games, side):
    form = recent_margin(games, 10)
    same_venue = recent_margin([g for g in games if g.side == side], 5)
    venue = None if form is None or same_venue is None else same_venue - form
    strengths = [g.opponent_prior for g in games[-10:] if g.opponent_prior is not None]
    opponents = fmean(strengths) if len(games) >= 10 and len(strengths) >= 5 else None
    return tuple(None if v is None else max(-1.5, min(1.5, v)) for v in (form, opponents, venue))


def history_features(schedule):
    """Build both teams' features before inserting any results from that source date."""
    history = defaultdict(list)
    output = {}
    ordered = sorted(schedule, key=lambda r: r["date"])
    for stamp, fixtures in groupby(ordered, key=lambda r: r["date"]):
        day = date.fromisoformat(stamp)
        pending = {}
        for row in fixtures:
            teams = row["team1"], row["team2"]
            if teams[0] == teams[1] or any(t in pending for t in teams):
                raise ValueError("ambiguous team calendar")
            prior = [[g for g in history[t] if 0 < (day - g.day).days <= 365] for t in teams]
            output[stamp, *teams] = tuple(signals(prior[i], i) for i in (0, 1))
            # Record opponent strength as it stood BEFORE this historical meeting.
            ft = row["score"]["ft"] if isinstance(row["score"], dict) else None
            for i, team in enumerate(teams):
                margin = None if ft is None else ft[i] - ft[1 - i]
                pending[team] = Appearance(day, i, margin, recent_margin(prior[1 - i], 5))
        for team, game in pending.items():
            history[team].append(game)
    return output


def centers(features):
    """Training-only means by side keep generic home advantage out of the signals."""
    return tuple(tuple(fmean(f[side][j] for f in features if f[side][j] is not None)
                       for j in range(len(SIGNALS))) for side in (0, 1))


def centered(values, means):
    # An unsupported signal contributes zero to the log offset.
    return tuple(0.0 if value is None else value - avg for value, avg in zip(values, means, strict=True))


def adjust(rate, x, beta):
    return rate * math.exp(math.fsum(v * b for v, b in zip(x, beta, strict=True)))


def fit_offsets(observations, active):
    """GF-54 ridge Poisson offset, one Newton coordinate at a time. No intercept."""
    beta = [0.0] * len(SIGNALS)
    if not observations:
        raise ValueError("no development observations")
    for _ in range(50):
        largest = 0.0
        for j in active:
            gradient = -RIDGE * beta[j]
            information = RIDGE
            for rate, x, actual in observations:
                current = adjust(rate, x, beta)
                gradient += x[j] * (actual - current)
                information += x[j] ** 2 * current
            step = gradient / information
            beta[j] += step
            if not math.isfinite(beta[j]) or abs(beta[j]) >= 1:
                raise ValueError("unstable log offset")
            largest = max(largest, abs(step))
        if largest < 1e-12:
            return tuple(beta)
    raise ValueError("offset solver did not converge")


def train(records, means, phase):
    observations = [(rates[phase][i], centered(features[i], means[i]), goals[i])
                    for _, features, rates, goals in records for i in (0, 1)]
    return {**{name: fit_offsets(observations, (i,)) for i, name in enumerate(SIGNALS)},
            "joint": fit_offsets(observations, range(len(SIGNALS)))}


def weekly_interval(days, losses):
    """Resample entire source-calendar weeks, preserving paired fixture losses."""
    weeks = defaultdict(list)
    for day, loss in zip(days, losses, strict=True):
        weeks[date.fromisoformat(day).isocalendar()[:2]].append(loss)
    if len(weeks) < 3:
        raise ValueError("insufficient calendar weeks")
    blocks = [(math.fsum(weeks[key]), len(weeks[key])) for key in sorted(weeks)]
    rng = Random(232)
    estimates = []
    for _ in range(5000):
        sampled = rng.choices(blocks, k=len(blocks))
        totals, counts = zip(*sampled)
        estimates.append(math.fsum(totals) / sum(counts))
    estimates.sort()
    return {"weeks": len(weeks), "nll_delta_ci95": [estimates[125], estimates[4875]]}


def complete(features):
    return all(None not in side for side in features)


def compare(records, means, phase, models):
    pairs = []
    for _, features, rates, goals in records:
        original = rates[phase]
        inputs = [centered(features[i], means[i]) for i in (0, 1)]
        scores = {"market": baseline.score(original, goals)}
        for name, beta in models.items():
            updated = tuple(adjust(original[i], inputs[i], beta) for i in (0, 1))
            scores[name] = baseline.score(updated, goals)
        pairs.append(scores)
    result = {}
    for name in models:
        summary = baseline.summarize(pairs, ("market", name))
        losses = [p[name]["nll"] - p["market"]["nll"] for p in pairs]
        result["market"] = summary["market"]
        result[name] = {**summary[name], "nll_delta": fmean(losses),
                        "top3_paired": summary["top3_paired"],
                        **weekly_interval([r[0] for r in records], losses)}
    supported = [p for p, (_, features, _, _) in zip(pairs, records, strict=True) if complete(features)]
    if supported:
        result["complete_cases"] = baseline.summarize(supported, ("market", "joint"))
    return result


def season_records(prior, rows, matches):
    if max(r["date"] for r in prior) >= min(r["date"] for r in rows):
        raise ValueError("overlapping seasons")
    features = history_features(prior + rows)
    return [(r["date"], features[r["date"], r["team1"], r["team2"]],
             {phase: market.market_rates(odds, phase) for phase in PHASES}, r["score"]["ft"])
            for r, odds in matches]


def coverage(records):
    sides = [side for _, features, _, _ in records for side in features]
    return {"matches": len(records), "team_appearances": len(sides),
            "supported": {name: sum(s[i] is not None for s in sides) for i, name in enumerate(SIGNALS)},
            "all_signals_both_teams": sum(complete(f) for _, f, _, _ in records)}


def replay(root):
    cohorts = iter(market.matched_seasons(root))
    label, prior, rows, matches, excluded = next(cohorts)
    if label != "2023-24" or len(matches) != 380 or any(excluded.values()):
        raise ValueError("expected complete 2023-24 development season")
    training = season_records(prior, rows, matches)
    means = centers([r[1] for r in training])
    models = {phase: train(training, means, phase) for phase in PHASES}
    result = {"scope": "retrospective_only", "asof_verified_matches": 0, "signals": SIGNALS,
              "development": {"season": label, **coverage(training), "means": means, "beta": models}}
    for expected, cohort in zip(("2024-25", "2025-26"), cohorts, strict=True):
        label, prior, rows, matches, excluded = cohort
        if label != expected or max(r[0] for r in training) >= min(r["date"] for r in rows):
            raise ValueError("invalid evaluation season")
        records = season_records(prior, rows, matches)
        key = "evaluation" if label == "2024-25" else "supplement"
        result[key] = {"season": label, **coverage(records), "excluded": excluded,
                       **{p: compare(records, means, p, models[p]) for p in PHASES}}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="local greenfield directory with pinned data/ and results/")
    print(json.dumps(replay(parser.parse_args().root), indent=2, allow_nan=False))
