import json
import logging
import os
from datetime import datetime, time, timezone
from functools import lru_cache, partial

import azure.functions as func
from azure.storage.blob import ContainerClient

from positions import POLL, VANCOUVER, VICTORIA_POLL, latest_victoria, merge_day, pending_days, write_poll
from scraper import fetch_snapshot

app = func.FunctionApp()


def in_peak_window(now: datetime) -> bool:
    local_time = now.astimezone(VANCOUVER).time()
    return time(15, 0) <= local_time < time(19, 0)


CONTAINER_NAME = os.getenv("POSITIONS_CONTAINER", "").strip() or "vehicle-positions-van"
VICTORIA_CONTAINER = os.getenv("VICTORIA_POSITIONS_CONTAINER", "").strip() or "vehicle-positions-vic"


@lru_cache(maxsize=2)
def storage(name):
    if VICTORIA_CONTAINER == CONTAINER_NAME:
        raise RuntimeError("Victoria and Vancouver require different storage containers.")
    connection = os.getenv("AzureWebJobsStorage", "").strip()
    if not connection:
        raise RuntimeError("Set AzureWebJobsStorage in the Function App environment variables.")
    return ContainerClient.from_connection_string(connection, name)


@app.timer_trigger(schedule="*/15 * * * * *", arg_name="timer", use_monitor=False)
def collect_vehicle_positions(timer: func.TimerRequest) -> None:
    if not in_peak_window(datetime.now(timezone.utc)):
        return

    if timer.past_due:
        logging.warning("Vancouver vehicle position poll started late.")
    key = os.getenv("TRANSLINK_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Set TRANSLINK_API_KEY in the Function App environment variables.")
    collect_poll(CONTAINER_NAME, "TransLink", POLL, partial(fetch_snapshot, key))


@app.timer_trigger(schedule="*/15 * * * * *", arg_name="timer", use_monitor=False)
def collect_victoria_positions(timer: func.TimerRequest) -> None:
    if timer.past_due:
        logging.warning("Victoria vehicle position poll started late.")
    collect_poll(VICTORIA_CONTAINER, "BC Transit", VICTORIA_POLL, partial(fetch_snapshot, bct=True))


def collect_poll(container_name, provider, schema, fetch):
    container = storage(container_name)
    try:
        feed, feed_id, fetched_at = fetch()
    except (RuntimeError, ValueError) as error:
        logging.error("%s poll failed. %s No poll file was written.", provider, error)
        raise
    logging.info("%s poll succeeded. Decoded %d feed entities.", provider, len(feed.entity))
    try:
        name, count = write_poll(container, feed, feed_id, fetched_at, schema=schema)
    except Exception:
        logging.exception("Poll write failed. Check AzureWebJobsStorage and the private "
                          "%s container. The upload is unconfirmed.", container_name)
        raise
    if schema is VICTORIA_POLL:
        speeds = sum(entity.vehicle.position.HasField("speed") for entity in feed.entity
                     if entity.HasField("vehicle"))
        logging.info("Victoria stored %d of %d vehicle rows with reported speed in %s.", speeds, count, name)
    else:
        logging.info("Azure Blob stored %d vehicle rows in %s.", count, name)


# Vancouver has observed UTC-7 year-round since March 2026.
@app.timer_trigger(schedule="0 15 7 * * *", arg_name="timer", use_monitor=True)
@app.retry(strategy="fixed_delay", max_retry_count="3", delay_interval="00:10:00")
def merge_vehicle_positions(timer: func.TimerRequest) -> None:
    merge_completed_days(CONTAINER_NAME, POLL)


@app.timer_trigger(schedule="0 30 7 * * *", arg_name="timer", use_monitor=True)
@app.retry(strategy="fixed_delay", max_retry_count="3", delay_interval="00:10:00")
def merge_victoria_positions(timer: func.TimerRequest) -> None:
    merge_completed_days(VICTORIA_CONTAINER, VICTORIA_POLL)


def merge_completed_days(container_name, schema):
    container = storage(container_name)
    today = datetime.now(VANCOUVER).date()
    failures = []
    for day in pending_days(container, today):
        try:
            merge_day(container, day, schema=schema)
        except Exception:
            logging.exception("Merge failed for %s. Unverified polls are retained for retry.", day)
            failures.append(day.isoformat())
    if failures:
        raise RuntimeError(f"Check merge logs for these dates in {container_name}: {', '.join(failures)}")

@app.route(route="victoria/positions", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def victoria_map(req: func.HttpRequest) -> func.HttpResponse:
    """The public map can only read the latest BC Transit snapshot."""
    try:
        snapshot = latest_victoria(storage(VICTORIA_CONTAINER), datetime.now(timezone.utc))
    except Exception:
        logging.exception("Unable to load the latest Victoria poll for the public map.")
        snapshot = None
    return func.HttpResponse(
        json.dumps(snapshot, separators=(",", ":"), allow_nan=False),
        status_code=200 if snapshot else 503,
        mimetype="application/json",
        headers={
            "Cache-Control": "public, max-age=5" if snapshot else "no-store",
            "Access-Control-Allow-Origin": "https://hyperbolicstudios.github.io",
        },
    )
