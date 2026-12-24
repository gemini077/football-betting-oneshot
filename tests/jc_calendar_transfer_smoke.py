"""Exercise transfer on two CI runners with synthetic data and no storage credentials."""
import base64
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from io import BytesIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import jc_calendar_transfer as transfer

BUCKET = "synthetic-only"


def send(store):
    now = datetime.now(timezone.utc)
    digest, _ = store.put({
        "schema": transfer.shadow.SCHEMA, "source": transfer.shadow.SPORTTERY_SCHEDULE_API,
        "response_sha256": "0" * 64, "captured_at": now.isoformat(), "updated_at": now.isoformat(),
        "first_date": (now + timedelta(days=2)).date().isoformat(),
    })
    transport = Mock()
    transfer.publish(transport, BUCKET, store, digest)
    transport.put_object.assert_called_once()
    body = transport.put_object.call_args.kwargs["Body"]
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print("digest=" + digest, file=out)
        print("sample=" + base64.b64encode(body).decode("ascii"), file=out)
    print("Synthetic summary exported to the dependent job.")


def receive(store):
    raw = base64.b64decode(os.environ["SYNTHETIC_SAMPLE"], validate=True)
    expected = os.environ["EXPECTED_DIGEST"]
    transport = Mock()
    transport.get_object.return_value = {"Body": BytesIO(raw), "ContentLength": len(raw)}
    transfer.receive(transport, BUCKET, store, expected)
    transport.get_object.assert_called_once_with(Bucket=BUCKET, Key=transfer.PREFIX + expected + ".json")
    if store.get(expected)["response_sha256"] != "0" * 64:
        raise ValueError("unexpected fixture")
    print("Verified synthetic summary on a separate runner. No live storage used.")


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        {"send": send, "receive": receive}[sys.argv[1]](transfer.SnapshotStore(temp))
