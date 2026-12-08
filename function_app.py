import logging
import os
from datetime import datetime, time, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import azure.functions as func
from bson import Binary
from pymongo import MongoClient, UpdateOne
from pymongo.errors import PyMongoError

from scraper import scrape_vehicle_positions

app = func.FunctionApp()
VANCOUVER = ZoneInfo("America/Vancouver")


def in_peak_window(now: datetime) -> bool:
    local_time = now.astimezone(VANCOUVER).time()
    return time(15, 0) <= local_time < time(19, 0)


@lru_cache(maxsize=1)
def vehicle_collection():
    client = MongoClient(os.environ["MONGO_URL"], timeoutMS=5000)
    database = client[os.getenv("MONGO_DATABASE", "vancouver_transit")]
    return database[os.getenv("MONGO_COLLECTION", "vehicle_positions")]


def compact_snapshot(documents):
    feed_hash = documents[0]["_id"].split(":", 1)[0]
    snapshot_id = bytes.fromhex(feed_hash)[:16]
    rows = []
    for document in documents:
        _, index = document["_id"].split(":", 1)
        vehicle = document.get("vehicle", {})
        trip = document.get("trip", {})
        position = document.get("position", {})
        fields = {
            "_id": Binary(snapshot_id + int(index).to_bytes(4, "big")),
            "vehicle_id": vehicle.get("id"),
            "trip_id": trip.get("trip_id"),
            "route_id": trip.get("route_id"),
            "service_date": trip.get("start_date"),
            "trip_start_time": trip.get("start_time"),
            "vehicle_timestamp": document.get("vehicle_timestamp"),
            "latitude": position.get("latitude"),
            "longitude": position.get("longitude"),
        }
        rows.append({key: value for key, value in fields.items() if value is not None})
    snapshot = {
        "_id": Binary(snapshot_id),
        "feed_hash": feed_hash,
        "feed_timestamp": documents[0]["feed_timestamp"],
        "fetched_at": documents[0]["fetched_at"],
        "vehicle_count": len(rows),
    }
    return snapshot, rows


@app.timer_trigger(
    schedule="*/15 * * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=False,
)
def collect_vehicle_positions(timer: func.TimerRequest) -> None:
    if not in_peak_window(datetime.now(timezone.utc)):
        return

    if timer.past_due:
        logging.warning("Vancouver vehicle position poll started late")

    missing_settings = [
        name for name in ("TRANSLINK_API_KEY", "MONGO_URL")
        if not os.getenv(name, "").strip()
    ]
    if missing_settings:
        message = (
            f"Vehicle poll skipped because these app settings are missing or blank: "
            f"{', '.join(missing_settings)}. Add them under Environment variables "
            "in the Azure Function App and save."
        )
        logging.error(message)
        raise RuntimeError(message)

    try:
        documents = scrape_vehicle_positions(os.environ["TRANSLINK_API_KEY"].strip())
    except (RuntimeError, ValueError) as error:
        message = f"Could not collect a TransLink snapshot. {error}. No rows were sent to MongoDB."
        logging.error(message)
        raise RuntimeError(message) from None

    logging.info(
        "TransLink poll succeeded. Received and decoded %d vehicle observations.",
        len(documents),
    )

    if not documents:
        logging.info("Vancouver feed contained no vehicle observations")
        return

    snapshot, rows = compact_snapshot(documents)
    operations = [
        UpdateOne({"_id": row["_id"]}, {"$setOnInsert": row}, upsert=True) for row in rows
    ]
    try:
        collection = vehicle_collection()
        snapshots = collection.database[f"{collection.name}_snapshots"]
        snapshot_filter = {"_id": snapshot["_id"], "feed_hash": snapshot["feed_hash"]}
        snapshots.update_one(snapshot_filter, {"$setOnInsert": snapshot}, upsert=True)
        result = collection.bulk_write(operations, ordered=False)
        snapshots.update_one(snapshot_filter, {"$set": {"complete": True}})
    except PyMongoError as error:
        message = (
            f"Fetched {len(operations)} vehicle observations from TransLink, but MongoDB "
            f"could not confirm the full write ({type(error).__name__}). "
            "Check that MONGO_URL is valid and the database user has write access "
            "from the Function App."
        )
        logging.error(message)
        raise RuntimeError(message) from None
    logging.info(
        "Stored TransLink snapshot in MongoDB. Received %d vehicle observations, "
        "inserted %d, and found %d already stored.",
        len(operations),
        result.upserted_count,
        result.matched_count,
    )
