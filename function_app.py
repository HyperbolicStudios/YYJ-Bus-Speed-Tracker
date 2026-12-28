import logging
import os
from datetime import datetime, time, timezone
from functools import lru_cache

import azure.functions as func
from azure.storage.blob import ContainerClient

from positions import VANCOUVER, merge_day, pending_days, write_poll
from scraper import fetch_snapshot

app = func.FunctionApp()


def in_peak_window(now: datetime) -> bool:
    local_time = now.astimezone(VANCOUVER).time()
    return time(15, 0) <= local_time < time(19, 0)


CONTAINER_NAME = os.getenv("POSITIONS_CONTAINER", "").strip() or "vehicle-positions-van"


@lru_cache(maxsize=1)
def storage():
    connection = os.getenv("AzureWebJobsStorage", "").strip()
    if not connection:
        raise RuntimeError("Set AzureWebJobsStorage in the Function App environment variables.")
    return ContainerClient.from_connection_string(connection, CONTAINER_NAME)


@app.timer_trigger(schedule="*/15 * * * * *", arg_name="timer", use_monitor=False)
def collect_vehicle_positions(timer: func.TimerRequest) -> None:
    if not in_peak_window(datetime.now(timezone.utc)):
        return

    if timer.past_due:
        logging.warning("Vancouver vehicle position poll started late.")
    key = os.getenv("TRANSLINK_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Set TRANSLINK_API_KEY in the Function App environment variables.")
    container = storage()
    try:
        feed, feed_id, fetched_at = fetch_snapshot(key)
    except (RuntimeError, ValueError) as error:
        logging.error("TransLink poll failed. %s No poll file was written.", error)
        raise
    logging.info("TransLink poll succeeded. Decoded %d feed entities.", len(feed.entity))
    try:
        name, count = write_poll(container, feed, feed_id, fetched_at)
    except Exception:
        logging.exception("Poll write failed. Check AzureWebJobsStorage and the private "
                          "%s container. The upload is unconfirmed.", CONTAINER_NAME)
        raise
    logging.info("Azure Blob stored %d vehicle rows in %s.", count, name)


# Vancouver has observed UTC-7 year-round since March 2026.
@app.timer_trigger(schedule="0 15 7 * * *", arg_name="timer", use_monitor=True)
@app.retry(strategy="fixed_delay", max_retry_count="3", delay_interval="00:10:00")
def merge_vehicle_positions(timer: func.TimerRequest) -> None:
    container = storage()
    today = datetime.now(VANCOUVER).date()
    failures = []
    for day in pending_days(container, today):
        try:
            merge_day(container, day)
        except Exception:
            logging.exception("Merge failed for %s. Unverified polls are retained for retry.", day)
            failures.append(day.isoformat())
    if failures:
        raise RuntimeError(f"Check merge logs for these Vancouver dates: {', '.join(failures)}")
