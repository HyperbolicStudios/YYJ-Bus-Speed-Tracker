import argparse
import json
import os
from datetime import datetime, timezone
from hashlib import sha256
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2

TRANSLINK_FEED_URL = "https://gtfsapi.translink.ca/v3/gtfsposition"
BCT_FEED_URL = "https://bct.tmix.se/gtfs-realtime/vehicleupdates.pb?operatorIds=48"
MAX_FEED_BYTES = 15 * 1024 * 1024


def download_feed(url):
    request = Request(
        url,
        headers={
            "User-Agent": "YYJ-Bus-Speed-Tracker/1.0",
            "Accept": "application/x-protobuf, application/octet-stream, */*",
        },
    )
    try:
        with urlopen(request, timeout=5) as response:
            payload = response.read(MAX_FEED_BYTES + 1)
    except HTTPError as error:
        raise RuntimeError(f"GTFS feed returned HTTP {error.code}") from None
    except (URLError, OSError):
        raise RuntimeError("GTFS feed download failed") from None

    if len(payload) > MAX_FEED_BYTES:
        raise ValueError("GTFS feed exceeds the download size limit")

    feed = gtfs_realtime_pb2.FeedMessage()
    try:
        feed.ParseFromString(payload)
    except DecodeError:
        raise ValueError("Feed returned invalid GTFS Realtime protobuf") from None
    if not feed.IsInitialized():
        raise ValueError("Feed is missing required GTFS Realtime fields")

    return feed, sha256(payload).hexdigest()


def vehicle_documents(feed, feed_id, fetched_at):
    feed_timestamp = None
    if feed.header.HasField("timestamp"):
        feed_timestamp = datetime.fromtimestamp(feed.header.timestamp, timezone.utc)

    for index, entity in enumerate(feed.entity):
        if not entity.HasField("vehicle"):
            continue

        position = MessageToDict(entity.vehicle, preserving_proto_field_name=True)
        vehicle_timestamp = position.pop("timestamp", None)
        yield {
            "_id": f"{feed_id}:{index}",
            "entity_id": entity.id,
            "feed_timestamp": feed_timestamp,
            "fetched_at": fetched_at,
            "vehicle_timestamp": (
                datetime.fromtimestamp(int(vehicle_timestamp), timezone.utc)
                if vehicle_timestamp is not None else None
            ),
            **position,
        }


def fetch_snapshot(api_key: str | None = None, *, bct: bool = False):
    if bct:
        url = BCT_FEED_URL
    else:
        if not api_key:
            raise ValueError("Set TRANSLINK_API_KEY to fetch the TransLink feed.")
        url = f"{TRANSLINK_FEED_URL}?{urlencode({'apikey': api_key})}"
    feed, feed_id = download_feed(url)
    return feed, feed_id, datetime.now(timezone.utc)


def scrape_vehicle_positions(api_key: str | None = None, *, bct: bool = False) -> list[dict]:
    feed, feed_id, fetched_at = fetch_snapshot(api_key, bct=bct)
    return list(vehicle_documents(feed, feed_id, fetched_at))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch one live vehicle position snapshot.")
    parser.add_argument("--bct", action="store_true", help="Use the BC Transit feed for local testing.")
    args = parser.parse_args()

    try:
        documents = scrape_vehicle_positions(os.environ.get("TRANSLINK_API_KEY"), bct=args.bct)
    except (RuntimeError, ValueError) as error:
        raise SystemExit(str(error)) from None

    print(json.dumps(documents, indent=2, default=datetime.isoformat))
