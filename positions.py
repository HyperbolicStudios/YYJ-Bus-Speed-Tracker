"""Live vehicle snapshots and daily archives in a private Azure Blob container."""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError

from scraper import vehicle_documents

VANCOUVER = timezone(timedelta(hours=-7), "Pacific")
UTC_TIME = pa.timestamp("ms", tz="UTC")
OBSERVATION = pa.schema([
    ("vehicle_id", pa.string()),
    ("trip_id", pa.string()),
    ("route_id", pa.string()),
    ("service_date", pa.string()),
    ("trip_start_time", pa.string()),
    ("vehicle_timestamp", UTC_TIME),
    ("latitude", pa.float32()),
    ("longitude", pa.float32()),
])
POLL = pa.schema([
    *OBSERVATION,
    ("snapshot_id", pa.string()),
    ("feed_timestamp", UTC_TIME),
    ("fetched_at", UTC_TIME),
])
VICTORIA_POLL = POLL.append(pa.field("speed_mps", pa.float32()))
LOG = pa.schema([
    ("blob", pa.string()),
    ("etag", pa.string()),
    ("snapshot_id", pa.string()),
    ("feed_timestamp", UTC_TIME),
    ("fetched_at", UTC_TIME),
    ("vehicle_count", pa.int32()),
])


def encode(table):
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="zstd", row_group_size=65536)
    return sink.getvalue().to_pybytes()


def decode(data, schema):
    table = pq.ParquetFile(pa.BufferReader(data)).read(use_threads=False)
    if not table.schema.equals(schema):
        raise ValueError("Unexpected vehicle archive schema")
    return table


def write_poll(container, feed, feed_id, fetched_at, *, schema=POLL):
    rows = []
    for doc in vehicle_documents(feed, feed_id, fetched_at):
        trip = doc.get("trip", {})
        position = doc.get("position", {})
        rows.append({
            "vehicle_id": doc.get("vehicle", {}).get("id"),
            "trip_id": trip.get("trip_id"),
            "route_id": trip.get("route_id"),
            "service_date": trip.get("start_date"),
            "trip_start_time": trip.get("start_time"),
            "vehicle_timestamp": doc["vehicle_timestamp"],
            "latitude": position.get("latitude"),
            "longitude": position.get("longitude"),
            "speed_mps": position.get("speed"),
            "snapshot_id": feed_id,
            "feed_timestamp": doc["feed_timestamp"],
            "fetched_at": fetched_at,
        })

    # A successful empty feed still contributes a poll to the coverage log.
    header = feed.header
    metadata = {
        "snapshot_id": feed_id,
        "fetched_at": fetched_at.isoformat(),
        "feed_timestamp": str(header.timestamp) if header.HasField("timestamp") else "",
        "vehicle_count": str(len(rows)),
    }
    day = fetched_at.astimezone(VANCOUVER).date()
    stamp = fetched_at.astimezone(timezone.utc).strftime("%H%M%S%fZ")
    name = f"polls/date={day}/{stamp}_{feed_id}.parquet"
    payload = encode(pa.Table.from_pylist(rows, schema=schema))
    try:
        container.upload_blob(name, payload, metadata=metadata, overwrite=False)
    except ResourceExistsError:
        if container.download_blob(name).readall() != payload:
            raise ValueError(f"Conflicting poll at {name}") from None
    return name, len(rows)


def latest_victoria(container, now):
    """Only expose map fields from a recent completed Victoria poll, including at midnight."""
    for minutes_ago in range(6):
        minute = (now - timedelta(minutes=minutes_ago)).astimezone(timezone.utc)
        local_day = minute.astimezone(VANCOUVER).date()
        prefix = f"polls/date={local_day}/{minute:%H%M}"
        name = max((n for n in container.list_blob_names(name_starts_with=prefix)
                    if n.endswith(".parquet")), default=None)
        if not name:
            continue
        blob = container.download_blob(name)
        meta = blob.properties.metadata
        fetched = datetime.fromisoformat(meta["fetched_at"])
        if (now - fetched).total_seconds() > 300:
            return None
        table = decode(blob.readall(), VICTORIA_POLL)
        vehicles = []
        for row in table.to_pylist():
            lat, lon = row["latitude"], row["longitude"]
            if lat is None or lon is None or not (48.2 <= lat <= 49 and -124.4 <= lon <= -122.9):
                continue
            observed = row["vehicle_timestamp"]
            if observed and (now - observed).total_seconds() > 300:
                continue
            speed = row["speed_mps"]
            vehicles.append({
                "id": row["vehicle_id"],
                "route": (row["route_id"] or "").removesuffix("-VIC"),
                "lat": lat, "lon": lon,
                "speed": round(speed * 3.6, 1) if speed is not None and 0 <= speed < float("inf") else None,
                "time": int(observed.timestamp()) if observed else None,
            })
        return {"fetched": int(fetched.timestamp()), "vehicles": vehicles}
    return None


def distinct_positions(table):
    """Keep the earliest copy, including every observation with a missing GPS time."""
    if not len(table):
        return table
    # An index unique to each untimed row prevents grouping unknown timestamps.
    table = table.sort_by([("fetched_at", "ascending")])
    index = pa.array(range(len(table)), type=pa.int64())
    untimed = pc.if_else(pc.is_null(table["vehicle_timestamp"]), index, -1)
    # Treat a corrected speed as a different observation, even at the same GPS time.
    keys = table.drop(["snapshot_id", "feed_timestamp", "fetched_at"]).append_column("untimed", untimed)
    groups = keys.append_column("row", index).group_by(keys.column_names, use_threads=False).aggregate(
        [("row", "min")]
    )
    first = groups["row_min"]
    return table.take(first.take(pc.sort_indices(first)))


def pending_days(container, today):
    # Only unfinished dates still have poll files. Include missed nights after downtime.
    dates = set()
    for name in container.list_blob_names(name_starts_with="polls/date="):
        if name.endswith(".parquet"):
            day = date.fromisoformat(name.split("/")[1].removeprefix("date="))
            if day < today:
                dates.add(day)
    return sorted(dates)


def read_poll(container, blob, schema):
    meta = blob.metadata
    feed_time = meta["feed_timestamp"]
    record = {
        "blob": blob.name,
        "etag": blob.etag,
        "snapshot_id": meta["snapshot_id"],
        "feed_timestamp": datetime.fromtimestamp(int(feed_time), timezone.utc) if feed_time else None,
        "fetched_at": datetime.fromisoformat(meta["fetched_at"]),
        "vehicle_count": int(meta["vehicle_count"]),
    }
    data = container.download_blob(
        blob.name, etag=blob.etag, match_condition=MatchConditions.IfNotModified
    ).readall()
    table = decode(data, schema)
    if len(table) != record["vehicle_count"] or pc.any(
        pc.not_equal(table["snapshot_id"], record["snapshot_id"])
    ).as_py():
        raise ValueError(f"Snapshot count or ID mismatch in {blob.name}")
    return record, table


def verified_upload(container, name, table, metadata=None):
    payload = encode(table)
    digest = sha256(payload).hexdigest()
    if metadata is not None:
        metadata = {**metadata, "positions_sha256": digest}
    container.upload_blob(name, payload, overwrite=False, metadata=metadata)
    if container.download_blob(name).readall() != payload:
        raise ValueError(f"Read-back verification failed for {name}")
    return digest


def merge_day(container, day, *, schema=POLL):
    prefix = f"polls/date={day}/"
    polls = sorted(
        (blob for blob in container.list_blobs(name_starts_with=prefix, include=["metadata"])
         if blob.name.endswith(".parquet")),
        key=lambda blob: blob.name,
    )
    if not polls:
        return

    daily = f"daily/date={day}/positions.parquet"
    log = f"snapshots/date={day}/polls.parquet"
    if container.get_blob_client(daily).exists():
        # A previous run may have stopped after publishing or partway through cleanup.
        archive = container.download_blob(daily)
        metadata = archive.properties.metadata
        log_data = container.download_blob(log).readall()
        if (sha256(archive.readall()).hexdigest() != metadata["positions_sha256"]
                or sha256(log_data).hexdigest() != metadata["log_sha256"]):
            raise ValueError(f"Failed archive verification for {day}")
        covered = {row["blob"]: row["etag"] for row in decode(log_data, LOG).to_pylist()}
        if any(covered.get(blob.name) != blob.etag for blob in polls):
            raise ValueError(f"Unmerged or modified polls for {day}. Retaining all remaining inputs.")
    else:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda blob: read_poll(container, blob, schema), polls))
        records, tables = zip(*results)
        snapshots = pa.Table.from_pylist(records, schema=LOG).sort_by([("fetched_at", "ascending")])
        positions = distinct_positions(pa.concat_tables(tables).combine_chunks())
        positions = positions.sort_by([(key, "ascending") for key in
                                       ("route_id", "service_date", "trip_id", "vehicle_timestamp")])
        # Publish the daily file last, so readers can switch over atomically.
        if container.get_blob_client(log).exists():
            log_data = container.download_blob(log).readall()
            if not decode(log_data, LOG).equals(snapshots):
                raise ValueError(f"Snapshot log conflicts with input files for {day}")
            log_hash = sha256(log_data).hexdigest()
        else:
            log_hash = verified_upload(container, log, snapshots)
        verified_upload(container, daily, positions, {"log_sha256": log_hash})
        logging.info("Verified %s. %d polls, %d source rows, %d distinct observations.",
                     daily, len(polls), sum(len(t) for t in tables), len(positions))

    def remove_poll(blob):
        try:
            container.delete_blob(blob.name, etag=blob.etag,
                                  match_condition=MatchConditions.IfNotModified)
        except ResourceNotFoundError:
            pass  # Already removed by a concurrent retry.

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(remove_poll, polls))
    logging.info("Completed cleanup for %s (%d poll files).", day, len(polls))
