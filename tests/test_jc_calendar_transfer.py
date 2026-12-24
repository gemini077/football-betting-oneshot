import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.stub import Stubber

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import jc_calendar_transfer as transfer
from football_data.storage import SnapshotStore

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
BUCKET = "synthetic-only"
ENDPOINT = "https://storage.example.invalid"


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer.shadow, "_now", lambda: NOW)
    store = SnapshotStore(tmp_path / "publisher")
    summary = {
        "schema": transfer.shadow.SCHEMA, "source": transfer.shadow.SPORTTERY_SCHEDULE_API,
        "response_sha256": "a" * 64, "captured_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(), "first_date": "2026-12-26",
    }
    digest, path = store.put(summary)
    return store, digest, path.read_bytes()


@pytest.fixture
def client():
    config = transfer.SnapshotConfig(ENDPOINT, BUCKET, "us-east-1", "fixture-id", "fixture-secret")
    return transfer.build_s3_client(config)


def test_conditional_publish_and_pinned_read(client, snapshot, tmp_path):
    source, digest, raw = snapshot
    target = SnapshotStore(tmp_path / "reader")
    params = {"Bucket": BUCKET, "Key": f"jc-calendar/shadow/v1/{digest}.json"}
    with Stubber(client) as stub:
        stub.add_response("put_object", {}, {**params, "Body": raw, "ContentType": "application/json",
                                            "IfNoneMatch": "*"})
        stub.add_response("get_object", {"Body": io.BytesIO(raw), "ContentLength": len(raw)}, params)
        transfer.publish(client, BUCKET, source, digest)
        transfer.receive(client, BUCKET, target, digest)
        stub.assert_no_pending_responses()
    assert target.get(digest) == source.get(digest)


@pytest.mark.parametrize("case", ["oversized", "truncated", "changed", "expired", "wrong_digest", "extra"])
def test_bad_object_cannot_create_or_replace_a_file(case, snapshot, tmp_path, monkeypatch):
    source, digest, raw = snapshot
    target = SnapshotStore(tmp_path / "reader")
    original = target.put({"previous": True})[1]
    if case == "oversized":
        raw = b"x" * (transfer.LIMIT + 1)
    elif case == "expired":
        monkeypatch.setattr(transfer.shadow, "_now", lambda: NOW + timedelta(minutes=30))
    elif case == "changed":
        raw = raw.replace(b"2026-12-26", b"2026-12-27")
    elif case == "extra":
        digest, path = source.put({**source.get(digest), "raw_payload": "not allowed"})
        raw = path.read_bytes()
    elif case == "wrong_digest":
        digest = "b" * 64
    body = io.BytesIO(raw)
    client = Mock()
    client.get_object.return_value = {"Body": body, "ContentLength": len(raw) + int(case == "truncated")}
    with pytest.raises(ValueError):
        transfer.receive(client, BUCKET, target, digest)
    assert body.closed
    assert list(target.root.iterdir()) == [original]
    assert json.loads(original.read_bytes()) == {"previous": True}


def test_invalid_local_content_never_uploaded(snapshot):
    source, digest, raw = snapshot
    source.path_for(digest).write_bytes(raw + b" ")
    client = Mock()
    with pytest.raises(ValueError):
        transfer.publish(client, BUCKET, source, digest)
    client.put_object.assert_not_called()


def test_disconnect_then_new_attempt_succeeds_without_latest_fallback(snapshot, tmp_path):
    _, digest, raw = snapshot
    target = SnapshotStore(tmp_path / "reader")
    client = Mock()
    client.get_object.side_effect = [EndpointConnectionError(endpoint_url=ENDPOINT),
                                     {"Body": io.BytesIO(raw), "ContentLength": len(raw)}]
    with pytest.raises(EndpointConnectionError):
        transfer.receive(client, BUCKET, target, digest)
    assert not target.root.exists()
    transfer.receive(client, BUCKET, target, digest)
    assert target.path_for(digest).read_bytes() == raw
    assert client.get_object.call_args_list[0] == client.get_object.call_args_list[1]


def test_only_dedicated_role_and_https_allowed(monkeypatch):
    for name, value in {"ENDPOINT_URL": ENDPOINT, "BUCKET": BUCKET, "REGION": "us-east-1",
                        "PUBLISH_ACCESS_KEY_ID": "test", "PUBLISH_SECRET_ACCESS_KEY": "secret"}.items():
        monkeypatch.setenv("JC_SHADOW_" + name, value)
    monkeypatch.delenv("JC_SHADOW_RECEIVE_ACCESS_KEY_ID", raising=False)
    monkeypatch.setenv("FOOTBALL_DATA_SNAPSHOT_RUNTIME_ACCESS_KEY_ID", "other")
    assert transfer._config("PUBLISH").access_key_id == "test"
    with pytest.raises(transfer.SnapshotError):
        transfer._config("RECEIVE")
    monkeypatch.setenv("JC_SHADOW_ENDPOINT_URL", "http://example.invalid")
    with pytest.raises(ValueError):
        transfer._config("PUBLISH")


@pytest.mark.parametrize("role,code,status", [
    ("publish", 412, "ALREADY_EXISTS"), ("receive", 403, "ACCESS_DENIED"),
    ("receive", 404, "NOT_FOUND"), ("publish", 403, "ACCESS_DENIED"),
])
def test_service_rejection_is_redacted(client, snapshot, role, code, status, monkeypatch, capsys):
    source, digest, _ = snapshot
    monkeypatch.setattr(sys, "argv", ["transfer", role, "--store", str(source.root), "--digest", digest])
    monkeypatch.setattr(transfer, "_config", lambda _: Mock(bucket=BUCKET))
    monkeypatch.setattr(transfer, "build_s3_client", lambda _: client)
    with Stubber(client) as stub:
        stub.add_client_error("get_object" if role == "receive" else "put_object",
                              service_message="do not expose this", http_status_code=code)
        assert transfer.main() == 1
        stub.assert_no_pending_responses()
    assert json.loads(capsys.readouterr().out) == {"status": status}
