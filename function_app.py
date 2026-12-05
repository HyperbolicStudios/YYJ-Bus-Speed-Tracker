import logging
import os
from datetime import datetime, time, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import azure.functions as func
from pymongo import MongoClient, UpdateOne
from pymongo.errors import PyMongoError

from scraper import scrape_vehicle_positions

app = func.FunctionApp()
VANCOUVER = ZoneInfo("America/Vancouver")


def in_peak_window(now: datetime) -> bool:
    local_time = now.astimezone(VANCOUVER).time()
    return time(16, 0) <= local_time < time(17, 0)


@lru_cache(maxsize=1)
def vehicle_collection():
    client = MongoClient(os.environ["MONGO_URL"], timeoutMS=5000)
    database = client[os.getenv("MONGO_DATABASE", "vancouver_transit")]
    return database[os.getenv("MONGO_COLLECTION", "vehicle_positions")]


@app.timer_trigger(
    schedule="*/10 * * * * *",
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

    operations = [
        UpdateOne({"_id": document["_id"]}, {"$setOnInsert": document}, upsert=True)
        for document in documents
    ]
    if not operations:
        logging.info("Vancouver feed contained no vehicle observations")
        return

    try:
        result = vehicle_collection().bulk_write(operations, ordered=False)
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
