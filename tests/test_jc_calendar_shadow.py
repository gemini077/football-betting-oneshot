import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import jc_calendar_shadow as shadow
import nowscore_markets as nowscore

NOW = datetime.fromisoformat("2026-12-24T20:00:00+08:00")


def rejected(day, *, now):
    return {
        "source": "nowscore_public_jc", "status": "BUSINESS_DATE_CONTRACT_REJECTED",
        "success": False, "matches": [], "fetched_at": now.isoformat(),
        "business_date_contract": {
            "surface": "nowscore_public_jc_sales", "selected_date": day, "requested_date": day,
            "date_selector_present": True, "valid": False, "conflicting_groups": {},
            "headers": [{"group": "周六", "date": "2026-12-26", "sales_window": "11:00--次日11:00"}],
        },
    }


@pytest.fixture
def source(tmp_path, monkeypatch):
    def read(now, diagnostics):
        diagnostics.update(status="READY", response_sha256="a" * 64,
                           updated_at="2026-12-24T11:00:02+08:00")
        return {"dates": ["2026-12-26"], "total_count": 17}

    monkeypatch.setattr(shadow, "_now", lambda: NOW)
    monkeypatch.setattr(shadow, "fetch_sales_calendar", Mock(side_effect=read))
    monkeypatch.setattr(shadow.daily, "ROOT", tmp_path / "runtime")
    for folder in ("prediction_universe", "base_prediction_jobs"):
        (shadow.daily.ROOT / "data" / folder).mkdir(parents=True)
    monkeypatch.setattr(shadow.daily, "fetch_nowscore_jc_schedule", Mock(side_effect=rejected))
    return shadow.SnapshotStore(tmp_path / "private")


def test_capture_and_independent_comparison_do_not_write_production_state(source, tmp_path):
    digest = shadow.capture(source)["digest"]
    summary = source.get(digest)
    assert set(summary) == {"schema", "source", "captured_at", "updated_at", "response_sha256", "first_date"}
    for tomorrow, day in [(False, "2026-12-24"), (True, "2026-12-25")]:
        result = shadow.compare(source, digest, tomorrow=tomorrow)
        assert result["status"] == "SHADOW_AGREEMENT" and result["business_date"] == day
    shadow.fetch_sales_calendar.assert_called_once()
    assert not list((tmp_path / "runtime").rglob("*.json"))
    assert source.get(digest) == summary


def test_source_failure_does_not_reuse_a_previous_capture(source, monkeypatch):
    first = shadow.capture(source)
    monkeypatch.setattr(shadow, "_now", lambda: NOW + timedelta(minutes=1))
    second = shadow.capture(source)
    assert first["digest"] != second["digest"]
    assert source.get(first["digest"])["captured_at"] == NOW.isoformat()

    def blocked(now, diagnostics):
        diagnostics.update(status="HTTP_ERROR", http_status=567)

    monkeypatch.setattr(shadow, "fetch_sales_calendar", blocked)
    assert shadow.capture(source) == {"status": "UNAVAILABLE", "reason": "HTTP_ERROR", "http_status": 567}
    assert len(list(source.root.iterdir())) == 2


@pytest.mark.parametrize("case", ["missing", "tampered", "extra", "large", "wrong_source",
                                  "future", "naive", "stale", "bad_hash", "time_order"])
def test_untrusted_input_rejected_before_second_source(source, case, monkeypatch, capsys):
    digest = shadow.capture(source)["digest"]
    path = source.path_for(digest)
    if case == "missing":
        path.unlink()
    elif case == "tampered":
        path.write_text("{}", encoding="utf-8")
    elif case == "large":
        path.write_bytes(b" " * 2049)
    elif case == "stale":
        monkeypatch.setattr(shadow, "_now", lambda: NOW + timedelta(minutes=30))
    else:
        delta = {
            "extra": {"matches": []},
            "wrong_source": {"source": "https://example.invalid"},
            "future": {"captured_at": (NOW + timedelta(seconds=1)).isoformat()},
            "naive": {"captured_at": "2026-12-24T19:50:00"},
            "bad_hash": {"response_sha256": "00"},
            "time_order": {"updated_at": (NOW + timedelta(seconds=1)).isoformat()},
        }[case]
        digest, _ = source.put({**source.get(digest), **delta})
    monkeypatch.setattr(sys, "argv", ["shadow", "--store", str(source.root), "compare", "--digest", digest])
    assert shadow.main() == 1
    assert json.loads(capsys.readouterr().out)["status"] == "REJECTED"
    shadow.daily.fetch_nowscore_jc_schedule.assert_not_called()


def test_rollover_during_comparison_rejects_recent_capture(source, monkeypatch):
    before = datetime.fromisoformat("2026-12-25T10:59:59+08:00")
    monkeypatch.setattr(shadow, "_now", lambda: before)
    digest = shadow.capture(source)["digest"]
    monkeypatch.setattr(shadow, "_now", Mock(side_effect=[before, before + timedelta(seconds=1)]))
    with pytest.raises(ValueError, match="EXPIRED"):
        shadow.compare(source, digest)


def test_newly_listed_dates_and_source_failure_cannot_confirm_gap(source, monkeypatch):
    digest = shadow.capture(source)["digest"]
    wrong_day, _ = source.put({**source.get(digest), "first_date": "2026-12-25"})
    assert shadow.compare(source, wrong_day)["status"] == "FIRST_DATE_MISMATCH"
    monkeypatch.setattr(shadow.daily, "fetch_nowscore_jc_schedule",
                        Mock(return_value={"status": "FETCH_ERROR", "success": False, "matches": []}))
    assert shadow.compare(source, digest)["status"] == "SALES_PAGE_UNAVAILABLE"


NOTICE = '<tr class="ni"><td colspan="20">竞彩暂没有开出当期赛事</td></tr>'
EMPTY_PAGE = f"""<html><script>var SelDate='2026-12-24';</script>
<select onchange="location='?date='+this.options[this.selectedIndex].value"></select>
<table id="MatchTable">
<tr class="ttis">{'<td>标题</td>' * 12}</tr>
<tr class="ttis">{'<td>选项</td>' * 4}</tr>
{NOTICE}</table></html>"""


def use_sales_page(monkeypatch, html):
    monkeypatch.setattr(shadow.daily, "fetch_nowscore_jc_schedule", nowscore.fetch_nowscore_jc_schedule)
    monkeypatch.setattr(nowscore, "_fetch_bytes", Mock(return_value=html.encode()))


def test_notice_is_shadow_only_and_never_implies_a_first_date(source, monkeypatch):
    digest = shadow.capture(source)["digest"]
    use_sales_page(monkeypatch, EMPTY_PAGE)
    result = shadow.compare(source, digest)
    assert result["source_status"] == "BUSINESS_DATE_CONTRACT_REJECTED"
    assert result["status"] == "SHADOW_NO_CURRENT_EVENTS"
    assert "first_date" not in result and result["calendar_first_date"] == "2026-12-26"
    assert shadow.compare(source, digest, tomorrow=True)["status"] == "NO_LEADING_GAP_EVIDENCE"
    same, _ = source.put({**source.get(digest), "first_date": "2026-12-24"})
    assert shadow.compare(source, same)["status"] == "CALENDAR_NOT_LATER"
    path = shadow.daily.ROOT / "data/base_prediction_jobs/2026-12-24.json"
    saved = b'{"business_date":"2026-12-24","status":"READY","jobs":[{"status":"FROZEN"}]}'
    path.write_bytes(saved)
    assert shadow.compare(source, digest)["status"] == "SAVED_SCHEDULE_PRESENT"
    assert path.read_bytes() == saved


@pytest.mark.parametrize("html", [
    EMPTY_PAGE.replace(NOTICE, ""),
    EMPTY_PAGE.replace(NOTICE, NOTICE * 2),
    EMPTY_PAGE.replace("暂没有", "暂未"),
    EMPTY_PAGE.replace("MatchTable", "OtherTable"),
    EMPTY_PAGE.replace("</html>", ""),
    EMPTY_PAGE.replace("</table>", ""),
    EMPTY_PAGE.replace("onchange", "disabled"),
    EMPTY_PAGE.replace("</script>", "var SelDate='2026-12-25';</script>"),
    EMPTY_PAGE.replace(NOTICE, NOTICE + "<tr><td>001</td></tr>"),
    EMPTY_PAGE.replace("</html>", "<tr id='row_1'></tr></html>"),
    EMPTY_PAGE.replace("</html>", "<tr class='niDate'></tr></html>"),
])
def test_no_notice_from_ambiguous_or_incomplete_page(source, monkeypatch, html):
    digest = shadow.capture(source)["digest"]
    use_sales_page(monkeypatch, html)
    assert shadow.compare(source, digest)["status"] == "NO_LEADING_GAP_EVIDENCE"


def test_missing_runtime_state_is_not_an_empty_schedule(source, tmp_path, monkeypatch):
    digest = shadow.capture(source)["digest"]
    monkeypatch.setattr(shadow.daily, "ROOT", tmp_path / "sparse")
    with pytest.raises(ValueError, match="MISSING_LOCAL_STATE"):
        shadow.compare(source, digest)
    shadow.daily.fetch_nowscore_jc_schedule.assert_not_called()


def test_existing_jobs_veto_a_match_and_stay_unchanged(source):
    digest = shadow.capture(source)["digest"]
    path = shadow.daily.ROOT / "data/base_prediction_jobs/2026-12-24.json"
    saved = b'{"business_date":"2026-12-24","status":"READY","jobs":[{"status":"FROZEN"}]}'
    path.write_bytes(saved)
    assert shadow.compare(source, digest)["status"] == "SAVED_SCHEDULE_PRESENT"
    assert path.read_bytes() == saved
