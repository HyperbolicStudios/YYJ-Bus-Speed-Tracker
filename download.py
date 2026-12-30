"""Read Route 240 sample files or fetch positions and the matching GTFS tables."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

import pandas as pd
from dotenv import load_dotenv
import pyarrow as pa
import pyarrow.compute as pc
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import ContainerClient

from positions import POLL, VICTORIA_POLL, decode, distinct_positions

DATA = Path(__file__).parent / "data"
GTFS_URL = "https://gtfs-static.translink.ca/gtfs/google_transit.zip"


def download_positions(route_id, start, end, *, victoria=False):
    """Read daily archives or live polls. Victoria uses collection dates and includes speed_mps."""
    load_dotenv(DATA.parent / ".env")
    setting = "VICTORIA_POSITIONS_CONTAINER_URL" if victoria else "POSITIONS_CONTAINER_URL"
    schema = VICTORIA_POLL if victoria else POLL
    container = ContainerClient.from_container_url(os.environ[setting])
    fields = ["trip_id", "vehicle_id", "service_date", "vehicle_timestamp", "latitude", "longitude"]

    if victoria:
        fields.extend(["route_id", "trip_start_time", "speed_mps"])

    def read_route(name):
        table = decode(container.download_blob(name).readall(), schema)
        matching = pc.equal(table["route_id"], str(route_id))
        # Victoria runs through midnight. Include trips from the previous service day.
        if not victoria:
            matching = pc.and_(matching, pc.and_(pc.greater_equal(table["service_date"], start),
                                                 pc.less_equal(table["service_date"], end)))
        return table.filter(matching)

    tables = []
    with container, ThreadPoolExecutor(max_workers=8) as pool:
        for day in pd.date_range(start, end):
            daily = f"daily/date={day:%Y-%m-%d}/positions.parquet"
            if container.get_blob_client(daily).exists():
                tables.append(read_route(daily))
                continue
            prefix = f"polls/date={day:%Y-%m-%d}/"
            names = sorted(container.list_blob_names(name_starts_with=prefix))
            try:
                polls = list(pool.map(read_route, names))
            except ResourceNotFoundError:
                # Cleanup may have started between listing and downloading.
                polls = [read_route(daily)]
            if polls:
                tables.append(distinct_positions(pa.concat_tables(polls)))
    if not tables or not any(len(table) for table in tables):
        raise ValueError("No positions found for the selected route and dates.")
    return pa.concat_tables(tables).select(fields).to_pandas()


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
