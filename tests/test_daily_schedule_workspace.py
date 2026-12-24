from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import ANY, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from scripts import daily_schedule_workspace, probe_current_universe_rollover as probe
import fetch_sporttery
from base_prediction_jobs import sync_base_prediction_jobs
from prediction_universe import update_prediction_universe


OBSERVED = datetime.fromisoformat("2026-12-24T16:50:24+08:00")


def _rejected_day(day="2026-12-24"):
    return daily_schedule_workspace._nowscore_schedule_payload(day, {
        "status": "BUSINESS_DATE_CONTRACT_REJECTED", "success": False, "matches": [],
        "business_date_contract": {
            "surface": "nowscore_public_jc_sales", "selected_date": day,
            "requested_date": day, "date_selector_present": True, "valid": False,
            "requested_header": None, "conflicting_groups": {},
            "headers": [{"group": "周六", "date": "2026-12-26", "sales_window": "11:00--次日11:00"}],
        },
    })


def _official_list():
    return {
        "success": True, "errorCode": "0", "emptyFlag": False,
        "value": {
            "lastUpdateTime": "2026-12-24 11:00:02", "totalCount": 1,
            "matchDateList": [{"businessDate": "2026-12-26"}],
            "matchInfoList": [{
                "businessDate": "2026-12-26", "matchCount": 1,
                "subMatchList": [{"businessDate": "2026-12-26", "matchId": 2043681}],
            }],
        },
    }


def test_calendar_probe_and_refresh_report_same_block_without_retry(tmp_path):
    spec = next(s for s in probe.PROBES if s["id"] == "B_uniform_match_list")
    payloads = [_rejected_day(), _rejected_day("2026-12-25")]
    error = HTTPError(fetch_sporttery.SPORTTERY_SCHEDULE_API, 567, "blocked", {}, None)
    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
         patch.object(fetch_sporttery.urllib.request, "urlopen", side_effect=error) as request:
        daily_schedule_workspace._confirm_sales_gaps(payloads, OBSERVED)
        request.assert_called_once()
        result = probe._fetch_probe(spec, "2026-12-24")
    assert request.call_count == 2
    first, second = request.call_args_list
    assert first.args[0].full_url == second.args[0].full_url == spec["url"]
    assert first.args[0].headers == second.args[0].headers
    assert first.kwargs == second.kwargs == {"timeout": 15}
    assert result["waf_blocked"] and not result["success"]
    for payload in payloads:
        assert not payload["success"]
        state = daily_schedule_workspace._source_state(payload)
        evidence = state["diagnostics"]["official_sales_calendar"]
        assert evidence["status"] == result["calendar_status"] == "HTTP_ERROR"
        assert evidence["http_status"] == result["http_status"] == 567


@pytest.mark.parametrize("code,body,expected", [
    (200, json.dumps(_official_list()).encode(), "READY"),
    (200, b"<html>unavailable</html>", "INVALID_RESPONSE"),
    (206, json.dumps(_official_list()).encode(), "HTTP_ERROR"),
    (200, b'{"success": true}', "INVALID_CALENDAR"),
])
def test_calendar_probe_separates_source_readiness_from_historical_rows(code, body, expected):
    spec = next(s for s in probe.PROBES if s["id"] == "B_uniform_match_list")
    response = BytesIO(body)
    response.getcode = lambda: code
    with patch.object(probe, "datetime", wraps=datetime) as clock, \
         patch.object(fetch_sporttery.urllib.request, "urlopen", return_value=response) as request:
        clock.now.return_value = OBSERVED
        result = probe._fetch_probe(spec, "2026-09-01")
    request.assert_called_once()
    assert result["calendar_status"] == expected
    assert result["success"] is False
    assert result["available_business_dates"] == (["2026-12-26"] if expected == "READY" else [])


def test_leading_gap_uses_only_corroborated_empty_inventory(tmp_path):
    payloads = [_rejected_day(), _rejected_day("2026-12-25")]
    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
         patch.object(fetch_sporttery, "fetch_json", return_value=_official_list()) as fetch:
        daily_schedule_workspace._confirm_sales_gaps(payloads, OBSERVED)
    fetch.assert_called_once_with(fetch_sporttery.SPORTTERY_SCHEDULE_API, retries=1, diagnostics=ANY)
    for payload in payloads:
        day = payload["business_date"]
        universe = update_prediction_universe(day, payload, root=tmp_path / "universe")
        assert universe["status"] == "EMPTY_CONFIRMED"
        assert universe["source"] == "sporttery.cn" and universe["fixtures"] == []
        evidence = universe["last_fetch"]["fallback_provenance"]
        assert evidence["rejected_nowscore"]["status"] == "BUSINESS_DATE_CONTRACT_REJECTED"
        assert evidence["official_sales_calendar"]["dates"] == ["2026-12-26"]
        assert evidence["rejected_nowscore"]["diagnostics"]["official_sales_calendar"]["status"] == "READY"
        assert daily_schedule_workspace._source_state(payload)["diagnostics"]["official_sales_calendar"]["first_date"] == "2026-12-26"
        jobs = sync_base_prediction_jobs(
            day, universe_root=tmp_path / "universe", jobs_root=tmp_path / "jobs",
            coverage_registry={}, historical_records=[],
        )
        assert jobs["status"] == "EMPTY_CONFIRMED" and jobs["jobs"] == []


@pytest.mark.parametrize("case", [
    "unavailable", "stale", "future_clock", "truncated", "bad_group", "bad_row",
    "date_index_mismatch", "duplicate_id", "different_start", "target_listed", "invalid_time",
])
def test_uncorroborated_gaps_remain_rejected(tmp_path, case):
    official = _official_list()
    value = official["value"]
    group = value["matchInfoList"][0]
    row = group["subMatchList"][0]
    if case == "unavailable":
        official = None
    elif case == "stale":
        value["lastUpdateTime"] = "2026-12-24 10:59:59"
    elif case == "future_clock":
        value["lastUpdateTime"] = "2026-12-24 16:51:00"
    elif case == "invalid_time":
        value["lastUpdateTime"] = "unknown"
    elif case == "truncated":
        value["totalCount"] = 2
    elif case == "bad_group":
        group["matchCount"] = 2
    elif case == "bad_row":
        row["businessDate"] = "2026-12-24"
    elif case == "date_index_mismatch":
        value["matchDateList"] = []
    elif case == "duplicate_id":
        group["subMatchList"].append(row)
        value["totalCount"] = group["matchCount"] = 2
    else:
        day = "2026-12-24" if case == "target_listed" else "2026-12-27"
        group["businessDate"] = row["businessDate"] = value["matchDateList"][0]["businessDate"] = day
    payloads = [_rejected_day()]
    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
         patch.object(fetch_sporttery, "fetch_json", return_value=official):
        daily_schedule_workspace._confirm_sales_gaps(payloads, OBSERVED)
    assert payloads[0]["status"] == "BUSINESS_DATE_CONTRACT_REJECTED"
    assert payloads[0]["success"] is False
    expected = {
        "unavailable": "FETCH_ERROR", "stale": "STALE_CALENDAR", "future_clock": "FUTURE_TIMESTAMP",
        "invalid_time": "INVALID_TIMESTAMP", "different_start": "FIRST_DATE_MISMATCH",
        "target_listed": "FIRST_DATE_MISMATCH",
    }
    assert payloads[0]["diagnostics"]["official_sales_calendar"]["status"] == expected.get(case, "INVALID_CALENDAR")


def test_sales_calendar_expires_at_shanghai_11am_not_midnight(tmp_path):
    payloads = [_rejected_day("2026-12-25")]
    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
         patch.object(fetch_sporttery, "fetch_json", return_value=_official_list()):
        daily_schedule_workspace._confirm_sales_gaps(
            payloads, datetime.fromisoformat("2026-12-25T02:59:59+00:00")
        )
        assert payloads[0]["status"] == "EMPTY_CONFIRMED"
        payloads = [_rejected_day("2026-12-25")]
        daily_schedule_workspace._confirm_sales_gaps(
            payloads, datetime.fromisoformat("2026-12-25T03:00:00+00:00")
        )
        assert payloads[0]["status"] == "BUSINESS_DATE_CONTRACT_REJECTED"


def test_wrong_selector_internal_gap_and_past_days_do_not_trigger_official_request():
    wrong = _rejected_day()
    wrong["business_date_contract"]["selected_date"] = "2026-12-26"
    gap = _rejected_day()
    gap["business_date_contract"]["headers"].insert(
        0, {"group": "周三", "date": "2026-12-23", "sales_window": "11:00--次日11:00"}
    )
    with patch.object(fetch_sporttery, "fetch_json") as fetch:
        daily_schedule_workspace._confirm_sales_gaps([wrong, gap, _rejected_day("2026-12-23")], OBSERVED)
        fetch.assert_not_called()


@pytest.mark.parametrize("folder", ["prediction_universe", "base_prediction_jobs"])
def test_empty_inventory_never_supersedes_saved_matches_or_jobs(tmp_path, folder):
    directory = tmp_path / "data" / folder
    directory.mkdir(parents=True)
    path = directory / "2026-12-24.json"
    path.write_text(json.dumps({"business_date": "2026-12-24", "status": "READY",
                                "fixtures": [{"matchId": 1}], "jobs": [{"status": "FROZEN"}]}))
    payloads = [_rejected_day()]
    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
         patch.object(fetch_sporttery, "fetch_json", return_value=_official_list()):
        daily_schedule_workspace._confirm_sales_gaps(payloads, OBSERVED)
    assert payloads[0]["success"] is False
    assert payloads[0]["diagnostics"]["official_sales_calendar"]["status"] == "SAVED_SCHEDULE_PRESENT"


def _fetched_row(
    business_date: str = "2026-09-01",
    *,
    kickoff_date: str | None = None,
) -> dict:
    kickoff_date = kickoff_date or (
        date.fromisoformat(business_date) + timedelta(days=1)
    ).isoformat()
    sales_url = (
        "https://cp.nowscore.com/buy/jingcai.aspx"
        f"?typeID=101&oddstype=2&date={business_date}"
    )
    return {
        "nowscore_id": 2913701,
        "home_team": "主队",
        "away_team": "客队",
        "home_team_en": "Home FC",
        "away_team_en": "Away FC",
        "kickoff_local": f"{kickoff_date}T00:30+08:00",
        "business_date": business_date,
        "business_date_source": "nowscore_public_jc_sales",
        "business_date_source_url": sales_url,
        "match_number": "周二001",
        "match_number_source": "nowscore_public_jc_sales",
        "sales_row_id": "5510001",
        "cansale": "true",
        "jc_membership": "VERIFIED",
        "jc_membership_source": "nowscore_public_jc_sales",
        "jc_membership_evidence": {
            "source": "nowscore_public_jc_sales",
            "selected_date": business_date,
            "business_date": business_date,
            "sales_window": "11:00--次日11:00",
        },
        "source_surface": sales_url,
        "source_url": sales_url,
        "fetched_at": "2026-09-01T12:00:00+08:00",
        "date_provenance": {
            "expected_business_date": business_date,
            "source_date_value": f"{kickoff_date} 00:30",
            "business_date": business_date,
            "business_date_source": "nowscore_public_jc_sales",
            "business_date_source_url": sales_url,
            "sales_window": "11:00--次日11:00",
        },
        "schedule_source_date": business_date,
        "schedule_source_date_format": "month_day",
    }


def _fetched_success(business_date: str = "2026-09-01") -> dict:
    sales_url = (
        "https://cp.nowscore.com/buy/jingcai.aspx"
        f"?typeID=101&oddstype=2&date={business_date}"
    )
    return {
        "source": "nowscore_public_jc",
        "primary_source": "nowscore_public_jc_sales",
        "url": sales_url,
        "source_surface": sales_url,
        "business_date_source": "nowscore_public_jc_sales",
        "business_date_source_url": sales_url,
        "surface": "nowscore_public_jc_sales",
        "fetch_time": "2026-09-01T12:00:00+08:00",
        "fetched_at": "2026-09-01T12:00:00+08:00",
        "date": business_date,
        "business_date": business_date,
        "success": True,
        "status": "OK",
        "jc_contract": {
            "valid": True,
            "surface": "nowscore_public_jc_sales",
            "date_anchor": "SelDate + niDate header date",
            "sales_window": "11:00--次日11:00",
            "selected_date": business_date,
            "requested_date": business_date,
        },
        "business_date_contract": {
            "valid": True,
            "surface": "nowscore_public_jc_sales",
            "date_anchor": "SelDate + niDate header date",
            "sales_window": "11:00--次日11:00",
            "selected_date": business_date,
            "requested_date": business_date,
        },
        "jc_flagged_row_count": 1,
        "duplicate_nowscore_id_count": 0,
        "ambiguous_nowscore_id_count": 0,
        "matches": [_fetched_row(business_date)],
    }


def _fetched_not_yet_published(business_date: str = "2026-09-03") -> dict:
    payload = _fetched_success(business_date)
    payload.update({
        "success": False,
        "status": "NOT_YET_PUBLISHED",
        "matches": [],
    })
    contract = payload["business_date_contract"]
    contract.update({
        "valid": False,
        "selected_date": business_date,
        "requested_date": business_date,
        "date_selector_present": True,
        "headers": [
            {"group": "\u5468\u4e00", "date": "2026-09-01", "sales_window": "11:00--\u6b21\u65e511:00"},
            {"group": "\u5468\u4e8c", "date": "2026-09-02", "sales_window": "11:00--\u6b21\u65e511:00"},
        ],
        "requested_header": None,
        "conflicting_groups": {},
        "publication_status": "NOT_YET_PUBLISHED",
    })
    payload["jc_contract"] = dict(contract)
    payload["diagnostics"] = {"business_date_page_status": "NOT_YET_PUBLISHED"}
    return payload


def test_nowscore_schedule_payload_preserves_verified_fixture_provenance():
    payload = daily_schedule_workspace._nowscore_schedule_payload(
        "2026-09-01", _fetched_success()
    )

    assert payload["source"] == "nowscore_public_jc"
    assert payload["schedule_scope"] == "jc"
    assert payload["success"] is True
    assert payload["matches"][0]["matchId"] == "2913701"
    assert payload["matches"][0]["nowscore_id"] == 2913701
    assert payload["matches"][0]["jc_membership"] == "VERIFIED"
    assert payload["matches"][0]["jc_membership_source"] == "nowscore_public_jc_sales"
    assert payload["matches"][0]["matchNum"] == "周二001"
    assert payload["matches"][0]["sales_row_id"] == "5510001"
    assert payload["matches"][0]["cansale"] == "true"
    assert payload["matches"][0]["matchDate"] == "2026-09-02"
    assert payload["matches"][0]["source_surface"].startswith("https://cp.nowscore.com/buy/")


def test_nowscore_schedule_payload_preserves_not_yet_published_state_and_provenance():
    payload = daily_schedule_workspace._nowscore_schedule_payload(
        "2026-09-03", _fetched_not_yet_published()
    )

    assert payload["success"] is False
    assert payload["status"] == "NOT_YET_PUBLISHED"
    assert payload["matches"] == []
    assert payload["business_date_contract"]["requested_header"] is None
    assert payload["diagnostics"]["business_date_page_status"] == "NOT_YET_PUBLISHED"


def test_nowscore_schedule_payload_accepts_next_calendar_day_kickoff():
    payload = daily_schedule_workspace._nowscore_schedule_payload(
        "2026-08-31", _fetched_success("2026-08-31")
    )

    assert payload["success"] is True
    assert payload["business_date"] == "2026-08-31"
    assert payload["matches"][0]["businessDate"] == "2026-08-31"
    assert payload["matches"][0]["matchDate"] == "2026-09-01"


def test_attach_nowscore_bindings_uses_current_jc_rows_without_legacy_schedule_fetch():
    payloads = [daily_schedule_workspace._nowscore_schedule_payload(
        "2026-09-01", _fetched_success()
    )]

    def prebind(home, away, kickoff, schedule, *, fixture=None):
        assert home == "主队"
        assert away == "客队"
        assert schedule[0]["nowscore_id"] == 2913701
        assert fixture is payloads[0]["matches"][0]
        return {
            "status": "EXACT_MATCH",
            "nowscore_id": 2913701,
            "match_confidence": 1.0,
            "home_team": "主队",
            "away_team": "客队",
        }

    with patch.object(
        daily_schedule_workspace, "fetch_nowscore_schedule", side_effect=AssertionError
    ), patch.object(daily_schedule_workspace, "prebind_match", side_effect=prebind):
        result = daily_schedule_workspace.attach_nowscore_bindings(payloads)

    assert result["status"] == "OK_PUBLIC_JC"
    assert result["bound"] == 1
    assert result["ambiguous"] == 0
    assert payloads[0]["matches"][0]["nowscoreMatchStatus"] == "EXACT_MATCH"


def test_successful_lookahead_cannot_refresh_stale_empty_day(tmp_path, capsys):
    target = _rejected_day()
    lookahead = {"business_date": "2026-12-25", "source": "sporttery.cn",
                 "success": True, "status": "EMPTY_CONFIRMED", "matches": []}
    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
         patch.object(daily_schedule_workspace, "fetch_nowscore_jc_schedule", return_value={}), \
         patch.object(daily_schedule_workspace, "_nowscore_schedule_payload", side_effect=[target, lookahead]), \
         patch.object(daily_schedule_workspace, "fetch_sales_calendar", return_value=None), \
         patch.object(daily_schedule_workspace, "update_prediction_universe", return_value={"status": "EMPTY_CONFIRMED"}), \
         patch.object(daily_schedule_workspace, "sync_base_prediction_jobs", return_value={"status": "EMPTY_CONFIRMED"}), \
         patch.object(daily_schedule_workspace, "build") as build, \
         patch.object(sys, "argv", ["daily_schedule_workspace.py", "--date", "2026-12-24"]):
        assert daily_schedule_workspace.main() == 1
    assert json.loads(capsys.readouterr().out)["refresh_status"] == "failed_kept_previous_workspace"
    build.assert_not_called()


def test_main_keeps_both_universe_snapshots_failed_without_secondary_schedule_provider(tmp_path):
    failed = {
        "source": "nowscore_public_jc",
        "url": "https://live.nowscore.com/schedule.aspx?f=ft1",
        "source_surface": "https://live.nowscore.com/schedule.aspx?f=ft1",
        "backing_data_url": "https://live.nowscore.com/data/ft1.js",
        "fetch_time": "2026-09-01T12:00:00+08:00",
        "fetched_at": "2026-09-01T12:00:00+08:00",
        "date": "2026-09-01",
        "success": False,
        "matches": [],
        "status": "FETCH_ERROR",
        "error": "HTTP 567",
    }

    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
        patch.object(daily_schedule_workspace, "fetch_nowscore_jc_schedule", side_effect=[failed, failed]), \
        patch.object(daily_schedule_workspace, "attach_nowscore_bindings", return_value={"status": "FETCH_ERROR"}), \
        patch.object(daily_schedule_workspace, "update_prediction_universe", return_value={"status": "FETCH_FAILED"}), \
        patch.object(daily_schedule_workspace, "sync_base_prediction_jobs", return_value={"status": "BLOCKED_UNIVERSE"}), \
        patch.object(sys, "argv", [
            "daily_schedule_workspace.py",
            "--date",
            "2026-09-01",
            "--fetch-only",
        ]):
        assert daily_schedule_workspace.main() == 1

    snapshots = sorted((tmp_path / "data" / "schedule_updates").glob("*/*.json"))
    assert len(snapshots) == 2
    for snapshot_path in snapshots:
        saved = json.loads(snapshot_path.read_text(encoding="utf-8"))
        assert saved["source"] == "nowscore_public_jc"
        assert saved["status"] == "FETCH_ERROR"
        assert saved["matches"] == []


def test_main_reports_all_future_dates_not_yet_published_without_rebuilding_workspace(
    tmp_path, capsys
):
    fetched = [
        _fetched_not_yet_published("2026-09-03"),
        _fetched_not_yet_published("2026-09-04"),
    ]

    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
        patch.object(daily_schedule_workspace, "fetch_nowscore_jc_schedule", side_effect=fetched), \
        patch.object(daily_schedule_workspace, "attach_nowscore_bindings", return_value={"status": "NO_PUBLIC_JC_ROWS"}), \
        patch.object(daily_schedule_workspace, "update_prediction_universe", side_effect=lambda business_date, payload: {
            "status": payload["status"],
            "source": payload["source"],
            "fetched_at": payload["fetched_at"],
            "fixture_count": 0,
            "source_fixture_count": 0,
        }), \
        patch.object(daily_schedule_workspace, "sync_base_prediction_jobs", return_value={"status": "BLOCKED_UNIVERSE"}) as mocked_sync, \
        patch.object(daily_schedule_workspace, "build", side_effect=AssertionError("workspace rebuild")), \
        patch.object(sys, "argv", [
            "daily_schedule_workspace.py", "--date", "2026-09-03"
        ]):
        assert daily_schedule_workspace.main() == 0

    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "NOT_YET_PUBLISHED"
    assert output["refresh_status"] == "not_yet_published"
    assert output["workspace_rebuilt"] is False
    assert output["business_dates"] == ["2026-09-03", "2026-09-04"]
    assert [row["status"] for row in output["source_states"]] == [
        "NOT_YET_PUBLISHED", "NOT_YET_PUBLISHED"
    ]
    assert [row["status"] for row in output["base_prediction_jobs"]] == [
        "SKIPPED", "SKIPPED"
    ]
    assert not mocked_sync.called
    snapshots = sorted((tmp_path / "data" / "schedule_updates").glob("*/*.json"))
    assert len(snapshots) == 2
    assert all(
        json.loads(path.read_text(encoding="utf-8"))["status"] == "NOT_YET_PUBLISHED"
        for path in snapshots
    )


def test_main_keeps_usable_data_on_mixed_ready_and_not_yet_published_dates(
    tmp_path, capsys
):
    fetched = [
        _fetched_success("2026-09-03"),
        _fetched_not_yet_published("2026-09-04"),
    ]

    with patch.object(daily_schedule_workspace, "ROOT", tmp_path), \
        patch.object(daily_schedule_workspace, "fetch_nowscore_jc_schedule", side_effect=fetched), \
        patch.object(daily_schedule_workspace, "attach_nowscore_bindings", return_value={"status": "OK_PUBLIC_JC"}), \
        patch.object(daily_schedule_workspace, "update_prediction_universe", side_effect=lambda business_date, payload: {
            "status": "READY" if payload["success"] else payload["status"],
            "source": payload["source"],
            "fetched_at": payload["fetched_at"],
            "fixture_count": len(payload["matches"]),
            "source_fixture_count": len(payload["matches"]),
        }), \
        patch.object(daily_schedule_workspace, "sync_base_prediction_jobs", return_value={"status": "READY"}) as mocked_sync, \
        patch.object(daily_schedule_workspace, "build", side_effect=AssertionError("fetch-only expected")), \
        patch.object(sys, "argv", [
            "daily_schedule_workspace.py", "--date", "2026-09-03", "--fetch-only"
        ]):
        assert daily_schedule_workspace.main() == 0

    output = json.loads(capsys.readouterr().out)
    assert output["refresh_status"] == "partial_success"
    assert output["workspace_rebuilt"] is False
    assert output["source_states"][0]["status"] == "OK"
    assert output["source_states"][1]["status"] == "NOT_YET_PUBLISHED"
    assert [row["status"] for row in output["base_prediction_jobs"]] == [
        "READY", "SKIPPED"
    ]
    assert mocked_sync.call_count == 1
