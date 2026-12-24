import hashlib
import json
import math
from itertools import permutations

import pytest

from greenfield.research import epl_score_replay as replay


def season(year):
    return [
        {"date": f"{year}-09-01", "team1": f"T{h}", "team2": f"T{a}", "score": {"ft": [2, 1]}}
        for h, a in permutations(range(20), 2)
    ]


@pytest.mark.parametrize("defect", ["duplicate", "incomplete", "invalid_ft", "missing_ft", "wrong_date"])
def test_reject_invalid_cohort(defect):
    rows = season(2023)
    if defect == "duplicate":
        rows[1] = {**rows[0], "date": "2023-10-10"}
    elif defect == "incomplete":
        rows.pop()
    elif defect == "invalid_ft":
        rows[0]["score"]["ft"] = [True, 1]
    elif defect == "missing_ft":
        rows[0]["score"] = {"ht": [0, 1]}
    else:
        rows[0]["date"] = "2024-08-01"
    with pytest.raises(ValueError):
        replay.validate_season(rows, 2023)


def test_hash_precedes_parsing(tmp_path):
    (tmp_path / "2023-24_en1.json").write_bytes(b"not the pinned snapshot")
    with pytest.raises(ValueError, match="unverified snapshot"):
        replay.replay(tmp_path)


def test_venue_strengths_and_neutral_unseen_teams():
    rows = season(2023)
    for row in rows:
        if row["team1"] == "T0":
            row["score"]["ft"] = [4, 0]
    fitted = replay.fit(rows)
    assert replay.rates(fitted, "new", "other")["team_shrunk"] == fitted[0]
    home, away = replay.rates(fitted, "T0", "new")["team_shrunk"]
    assert home == pytest.approx((19 * 4 + 12 * 2.1) / 31)
    assert away == pytest.approx(12 * 0.95 / 31)
    assert replay.rates(fitted, "T0", "new")["pooled_league"] == fitted[0]


def test_untruncated_exact_loss_and_paired_counts():
    miss = replay.score((1.1, 1.1), (13, 0))
    assert miss["nll"] == pytest.approx(2.2 - 13 * math.log(1.1) + math.lgamma(14))
    hit = replay.score((1.1, 1.1), (1, 1))
    assert hit["hits"] == {1: True, 3: True, 5: True}
    assert hit["top3_mass"] == pytest.approx(math.exp(-2.2) * (1.21 + 2 * 1.1))
    pairs = [{"pooled_league": a, "team_shrunk": b}
             for a, b in [(hit, hit), (hit, miss), (miss, hit), (miss, hit)]]
    assert replay.summarize(pairs)["top3_paired"] == {"gained": 2, "lost": 1}


def test_replay_is_offline_and_holdout_results_do_not_change_forecasts(tmp_path, monkeypatch):
    training = season(2023)
    evaluation = season(2024)
    for row in evaluation:
        for side in ("team1", "team2"):
            if row[side] == "T0":
                row[side] = "new"

    def save(key, rows):
        raw = json.dumps({"matches": rows}).encode()
        monkeypatch.setitem(replay.PINS, key, hashlib.sha256(raw).hexdigest())
        (tmp_path / f"{key}_en1.json").write_bytes(raw)

    save("2023-24", training)
    save("2024-25", evaluation)
    first = replay.replay(tmp_path)
    assert first["unseen_team"]["matches"] == 38
    assert first["both_known"]["matches"] == 342
    for row in evaluation:
        row["score"]["ft"] = [9, 7]
    save("2024-25", evaluation)
    second = replay.replay(tmp_path)
    for model in replay.MODELS:
        before, after = first["all"][model], second["all"][model]
        assert before["hits"][5] == 380 and after["hits"][5] == 0
        assert before["mean_top3_mass"] == after["mean_top3_mass"]
