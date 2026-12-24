"""Transfer one pinned shadow calendar summary. Never read production credentials."""
from __future__ import annotations

import argparse
import json
import os
import re
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError

import jc_calendar_shadow as shadow
from football_data.runtime_snapshot import SnapshotConfig, SnapshotError, build_s3_client
from football_data.storage import SnapshotStore, canonical_json_bytes, content_sha256

PREFIX = "jc-calendar/shadow/v1/"
LIMIT = 2048


def _config(role: str) -> SnapshotConfig:
    def setting(name: str) -> str:
        return os.environ.get("JC_SHADOW_" + name, "").strip()

    endpoint = setting("ENDPOINT_URL")
    url = urlsplit(endpoint)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.query or url.fragment or url.path not in ("", "/")):
        raise ValueError("INVALID_ENDPOINT")
    return SnapshotConfig(endpoint, setting("BUCKET"), setting("REGION"),
                          setting(role + "_ACCESS_KEY_ID"), setting(role + "_SECRET_ACCESS_KEY"))


def _key(digest: str) -> str:
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("INVALID_DIGEST")
    return PREFIX + digest + ".json"


def _verified(raw: bytes, digest: str) -> dict:
    if len(raw) > LIMIT:
        raise ValueError("TOO_LARGE")
    summary = json.loads(raw.decode("utf-8"))
    if content_sha256(summary) != digest or raw != canonical_json_bytes(summary) + b"\n":
        raise ValueError("CONTENT_MISMATCH")
    shadow._check(summary, shadow._now())
    return summary


def publish(client, bucket: str, store: SnapshotStore, digest: str) -> None:
    key = _key(digest)
    path = store.path_for(digest)
    if path.is_symlink() or not path.is_file():
        raise ValueError("SNAPSHOT_UNAVAILABLE")
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    _verified(raw, digest)
    client.put_object(Bucket=bucket, Key=key, Body=raw, ContentType="application/json", IfNoneMatch="*")


def receive(client, bucket: str, store: SnapshotStore, digest: str) -> None:
    response = client.get_object(Bucket=bucket, Key=_key(digest))
    with closing(response["Body"]) as stream:
        size = response["ContentLength"]
        if not 0 < size <= LIMIT:
            raise ValueError("INVALID_LENGTH")
        raw = stream.read(LIMIT + 1)
        if len(raw) != size:
            raise ValueError("INCOMPLETE")
    summary = _verified(raw, digest)
    if store.path_for(digest).is_symlink():
        raise ValueError("INVALID_TARGET")
    store.put(summary)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("publish", "receive"))
    parser.add_argument("--digest", required=True, help="exact digest received independently from the publisher")
    parser.add_argument("--store", type=Path, default=shadow.DEFAULT_STORE)
    args = parser.parse_args()
    try:
        config = _config(args.role.upper())
        client = build_s3_client(config)
        action = publish if args.role == "publish" else receive
        action(client, config.bucket, SnapshotStore(args.store), args.digest)
    except ClientError as error:
        code = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        status = {401: "ACCESS_DENIED", 403: "ACCESS_DENIED", 404: "NOT_FOUND",
                  412: "ALREADY_EXISTS"}.get(code, "STORE_ERROR")
    except SnapshotError:
        status = "CONFIG_UNAVAILABLE"
    except (BotoCoreError, OSError):
        status = "TRANSFER_FAILED"
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        status = "REJECTED"
    else:
        print(json.dumps({"status": "PUBLISHED" if args.role == "publish" else "RECEIVED",
                          "digest": args.digest}))
        return 0
    # No provider error strings, request URLs, bucket names or credentials in logs.
    print(json.dumps({"status": status}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
