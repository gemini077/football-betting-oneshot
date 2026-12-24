"""Private, read-only comparison of a local JC calendar with the sales page.

The expected snapshot digest must come from a trusted channel. This tool
cannot publish a schedule, run a prediction or authorize a durable write.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import daily_schedule_workspace as daily
from automation_cycle import active_business_dates, next_business_date
from fetch_sporttery import SPORTTERY_SCHEDULE_API, fetch_sales_calendar
from football_data.storage import SnapshotStore

SCHEMA = "jc.sales-calendar.shadow.v1"
MAX_AGE = timedelta(minutes=30)
FIELDS = {"schema", "source", "response_sha256", "captured_at", "updated_at", "first_date"}
DEFAULT_STORE = Path(__file__).resolve().parents[1] / "data/source_cache/jc_calendar_shadow"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _check(summary: dict, now: datetime) -> None:
    if (not isinstance(summary, dict) or set(summary) != FIELDS
            or not all(isinstance(field, str) for field in summary.values())
            or summary["schema"] != SCHEMA or summary["source"] != SPORTTERY_SCHEDULE_API
            or not re.fullmatch("[0-9a-f]{64}", summary["response_sha256"])):
        raise ValueError("INVALID_SUMMARY")
    captured = datetime.fromisoformat(summary["captured_at"])
    updated = datetime.fromisoformat(summary["updated_at"])
    first = date.fromisoformat(summary["first_date"])
    if (not captured.tzinfo or not updated.tzinfo or first.isoformat() != summary["first_date"]
            or not updated <= captured <= now):
        raise ValueError("INVALID_TIME")
    if now - captured >= MAX_AGE or active_business_dates(updated)[0] != active_business_dates(now)[0]:
        raise ValueError("EXPIRED")


def capture(store: SnapshotStore) -> dict:
    diagnostics = {}
    start = _now()
    calendar = fetch_sales_calendar(start, diagnostics)
    if not calendar:
        return {"status": "UNAVAILABLE", "reason": diagnostics["status"],
                "http_status": diagnostics.get("http_status")}
    # Timestamp after the full response and validation, never at file transfer.
    received = _now()
    if received < start:
        raise ValueError("INVALID_TIME")
    summary = {
        "schema": SCHEMA, "source": SPORTTERY_SCHEDULE_API,
        "response_sha256": diagnostics["response_sha256"],
        "captured_at": received.isoformat(), "updated_at": diagnostics["updated_at"],
        "first_date": calendar["dates"][0],
    }
    _check(summary, received)
    digest, _ = store.put(summary)
    return {"status": "CAPTURED", "digest": digest, "captured_at": summary["captured_at"]}


def compare(store: SnapshotStore, digest: str, *, tomorrow: bool = False) -> dict:
    path = store.path_for(digest)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2048:
        raise ValueError("SNAPSHOT_UNAVAILABLE")
    summary = store.get(digest)
    start = _now()
    _check(summary, start)
    active, _ = active_business_dates(start)
    day = next_business_date(active) if tomorrow else active
    if not all((daily.ROOT / "data" / name).is_dir()
               for name in ("prediction_universe", "base_prediction_jobs")):
        raise ValueError("MISSING_LOCAL_STATE")
    fetched = daily.fetch_nowscore_jc_schedule(day, now=start)
    payload = daily._nowscore_schedule_payload(day, fetched)
    first = daily._first_later_sales_day(payload)
    # A slow source request may cross either the freshness cutoff or 11:00.
    finished = _now()
    if finished < start:
        raise ValueError("INVALID_TIME")
    _check(summary, finished)
    result = {"business_date": day, "source_status": payload["status"],
              "captured_at": summary["captured_at"], "checked_at": finished.isoformat(),
              "digest": digest}
    if payload["status"] == "FETCH_ERROR":
        return {**result, "status": "SALES_PAGE_UNAVAILABLE"}
    contract = payload.get("business_date_contract") or {}
    if (payload["status"] == "BUSINESS_DATE_CONTRACT_REJECTED"
            and not payload.get("error") and not fetched.get("matches")
            and isinstance(contract, dict) and contract.get("explicit_no_current_events") is True
            and contract.get("surface") == "nowscore_public_jc_sales"
            and contract.get("date_selector_present") is True and contract.get("conflicting_groups") == {}
            and contract.get("selected_date") == contract.get("requested_date") == day
            and contract.get("headers") == [] and contract.get("valid") is False):
        if summary["first_date"] <= day:
            return {**result, "status": "CALENDAR_NOT_LATER"}
        if daily._has_saved_schedule(day):
            return {**result, "status": "SAVED_SCHEDULE_PRESENT"}
        return {**result, "status": "SHADOW_NO_CURRENT_EVENTS",
                "calendar_first_date": summary["first_date"]}
    if not first:
        return {**result, "status": "NO_LEADING_GAP_EVIDENCE"}
    if first != summary["first_date"]:
        return {**result, "status": "FIRST_DATE_MISMATCH"}
    if daily._has_saved_schedule(day):
        return {**result, "status": "SAVED_SCHEDULE_PRESENT"}
    return {**result, "status": "SHADOW_AGREEMENT", "first_date": first}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("capture")
    check = commands.add_parser("compare")
    check.add_argument("--digest", required=True)
    check.add_argument("--tomorrow", action="store_true")
    args = parser.parse_args()
    store = SnapshotStore(args.store)
    try:
        result = capture(store) if args.action == "capture" else compare(store, args.digest, tomorrow=args.tomorrow)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError) as error:
        reason = str(error) if str(error) in {
            "EXPIRED", "INVALID_TIME", "INVALID_SUMMARY", "SNAPSHOT_UNAVAILABLE", "MISSING_LOCAL_STATE",
        } else "UNVERIFIABLE"
        result = {"status": "REJECTED", "reason": reason}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"CAPTURED", "SHADOW_AGREEMENT", "SHADOW_NO_CURRENT_EVENTS"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
