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

    api_key = os.environ.get("TRANSLINK_API_KEY")
    if not api_key or not os.environ.get("MONGO_URL"):
        raise RuntimeError("Set TRANSLINK_API_KEY and MONGO_URL before polling")

    operations = [
        UpdateOne({"_id": document["_id"]}, {"$setOnInsert": document}, upsert=True)
        for document in scrape_vehicle_positions(api_key)
    ]
    if not operations:
        logging.info("Vancouver feed contained no vehicle observations")
        return

    try:
        result = vehicle_collection().bulk_write(operations, ordered=False)
    except PyMongoError as error:
        raise RuntimeError(f"MongoDB vehicle write failed ({type(error).__name__})") from None
    logging.info(
        "Stored %d new vehicle observations out of %d in the feed",
        result.upserted_count,
        len(operations),
    )
