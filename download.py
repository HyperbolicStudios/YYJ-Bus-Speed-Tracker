"""Read Route 240 sample files or fetch positions and the matching GTFS tables."""

import os
from datetime import date
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

import pandas as pd
from dotenv import load_dotenv
from pymongo import MongoClient

DATA = Path(__file__).parent / "data"
GTFS_URL = "https://gtfs-static.translink.ca/gtfs/google_transit.zip"


def normalize_positions(records):
    """Keep repeated snapshots so the notebook can show the deduplication step."""
    rows = []
    for record in records:
        trip = record.get("trip", record)
        vehicle = record.get("vehicle", {})
        position = record.get("position", record)
        rows.append({
            "service_date": trip.get("start_date") or record.get("service_date"),
            "trip_id": trip.get("trip_id"),
            "vehicle_id": vehicle.get("id") or record.get("vehicle_id"),
            "vehicle_timestamp": record.get("vehicle_timestamp"),
            "latitude": position.get("latitude"),
            "longitude": position.get("longitude"),
        })
    if not rows:
        raise ValueError("No positions found for the selected route and dates.")
    frame = pd.DataFrame(rows)
    frame["vehicle_timestamp"] = pd.to_datetime(frame.vehicle_timestamp, utc=True)
    return frame


def download_positions(route_id, start, end):
    load_dotenv(DATA.parent / ".env")
    dates = {"$gte": start, "$lte": end}
    query = {"$or": [
        {"route_id": route_id, "service_date": dates},
        {"trip.route_id": route_id, "trip.start_date": dates},
    ]}
    fields = ["trip_id", "vehicle_id", "service_date", "vehicle_timestamp",
              "latitude", "longitude", "trip", "vehicle", "position"]
    with MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=15000) as client:
        database = client[os.getenv("MONGO_DATABASE", "vancouver_transit")]
        collection = database[os.getenv("MONGO_COLLECTION", "vehicle_positions")]
        return normalize_positions(collection.find(query, fields))


def read_schedule(source, route, start, end):
    """Filter a GTFS zip to one route before loading the large stop_times table."""
    with ZipFile(source) as archive:
        def read(name, key=None, ids=None):
            with archive.open(name + ".txt") as stream:
                if key is None:
                    return pd.read_csv(stream, dtype=str, keep_default_na=False)
                chunks = pd.read_csv(stream, dtype=str, keep_default_na=False, chunksize=100_000)
                return pd.concat([part[part[key].isin(ids)] for part in chunks], ignore_index=True)

        info = read("feed_info").iloc[0]
        if not info.feed_start_date <= start <= end <= info.feed_end_date:
            raise ValueError("Select a GTFS archive covering the entire study period.")
        routes = read("routes")
        route_id = routes.loc[routes.route_short_name == route, "route_id"].item()
        trips = read("trips", "route_id", [route_id])
        times = read("stop_times", "trip_id", set(trips.trip_id))
        stops = read("stops", "stop_id", set(times.stop_id))
        shapes = read("shapes", "shape_id", set(trips.shape_id))

        # Resolve each service day, including holiday additions and cancellations.
        calendar = read("calendar").set_index("service_id")
        exceptions = read("calendar_dates")
        active = []
        for day in pd.date_range(start, end):
            stamp = day.strftime("%Y%m%d")
            weekday = day.day_name().lower()
            regular = (calendar.start_date <= stamp) & (calendar.end_date >= stamp)
            services = set(calendar.index[regular & (calendar[weekday] == "1")])
            changes = exceptions[exceptions.date == stamp]
            services.update(changes.loc[changes.exception_type == "1", "service_id"])
            services.difference_update(changes.loc[changes.exception_type == "2", "service_id"])
            active.append(trips[trips.service_id.isin(services)].assign(service_date=stamp))

    return route_id, pd.concat(active, ignore_index=True), times, stops, shapes


def load_data(route, start_date, end_date, sample=True, archive=None):
    """Return positions, active trips, stop times, stops and shapes."""
    start = date.fromisoformat(start_date).strftime("%Y%m%d")
    end = date.fromisoformat(end_date).strftime("%Y%m%d")
    if sample:
        if route != "240" or not "20261205" <= start <= end <= "20261207":
            raise ValueError("The sample covers Route 240 on December 5–7, 2026.")
        archive = DATA / "sample_gtfs.zip"
    elif archive is None:
        with urlopen(GTFS_URL, timeout=60) as response:
            archive = BytesIO(response.read())

    route_id, trips, times, stops, shapes = read_schedule(archive, route, start, end)
    if sample:
        positions = pd.concat([
            pd.read_csv(
                DATA / f"positions_{day:%Y-%m-%d}.csv",
                dtype={"service_date": str, "trip_id": str, "vehicle_id": str},
                parse_dates=["vehicle_timestamp"],
                float_precision="round_trip",
            )
            for day in pd.date_range(start, end)
        ], ignore_index=True)
    else:
        positions = download_positions(route_id, start, end)
    return positions, trips, times, stops, shapes
