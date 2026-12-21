"""Build the Route 240 gate-to-gate chart from MongoDB NDJSON and static GTFS."""

import argparse
import csv
import json
import math
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo


ROUTE_ID = "6682"
GATES = {
    "forbes": (-123.08486540, 49.32002256),
    "grand": (-123.05632328, 49.32397985),
}
DIRECTIONS = {
    "0": ("EB", "forbes", "grand"),
    "1": ("WB", "grand", "forbes"),
}
MAX_GPS_GAP_SECONDS = 90
MAX_GPS_OFFSET_METRES = 75
MAX_GATE_BRACKET_KM = 1
VANCOUVER = ZoneInfo("America/Vancouver")


def read_vehicle_time(value):
    if isinstance(value, dict):
        value = value["$date"]
    if isinstance(value, dict):
        return datetime.fromtimestamp(int(value["$numberLong"]) / 1000, timezone.utc)
    if not isinstance(value, str):
        raise ValueError("Vehicle timestamp must be ISO 8601 or MongoDB Extended JSON")
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("Vehicle timestamp has no UTC offset")
    return timestamp


def load_observations(source):
    trips = defaultdict(dict)
    missing = 0
    with source.open(encoding="utf-8-sig") as records:
        for number, line in enumerate(records, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            trip = row.get("trip") or {}
            if (row.get("route_id") or trip.get("route_id")) != ROUTE_ID:
                continue
            key = (
                row.get("service_date") or trip.get("start_date"),
                row.get("trip_id") or trip.get("trip_id"),
                row.get("vehicle_id") or (row.get("vehicle") or {}).get("id"),
                row.get("trip_start_time") or trip.get("start_time") or "",
            )
            if not all(key[:3]):
                missing += 1
                continue
            points = trips[key]
            when = row.get("vehicle_timestamp")
            if not when:
                missing += 1
                continue
            position = row.get("position") or {}
            lon = row.get("longitude", position.get("longitude"))
            lat = row.get("latitude", position.get("latitude"))
            at = read_vehicle_time(when)
            if lon is None or lat is None:
                missing += 1
                points.setdefault(at, None)
                continue
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError(f"Invalid coordinates on input line {number}")
            coords = (lon, lat)
            if points.get(at) not in (None, coords):
                raise ValueError(f"Conflicting positions for a repeated vehicle timestamp on line {number}")
            points[at] = coords
    if not trips:
        raise ValueError(f"No observations for GTFS route ID {ROUTE_ID}")
    return trips, missing


def gtfs_rows(archive, name):
    with TextIOWrapper(archive.open(f"{name}.txt"), encoding="utf-8-sig", newline="") as source:
        yield from csv.DictReader(source)


def load_schedule(source, instances):
    trip_ids = {key[1] for key in instances}
    with ZipFile(source) as archive:
        trips = {r["trip_id"]: r for r in gtfs_rows(archive, "trips") if r["trip_id"] in trip_ids}
        if trips.keys() != trip_ids or any(r["route_id"] != ROUTE_ID for r in trips.values()):
            raise ValueError("Static GTFS does not contain every input trip for route 240")
        files = archive.namelist()
        calendar = {r["service_id"]: r for r in gtfs_rows(archive, "calendar")} if "calendar.txt" in files else {}
        exceptions = {(r["service_id"], r["date"]): r["exception_type"]
                      for r in gtfs_rows(archive, "calendar_dates")} if "calendar_dates.txt" in files else {}
        for day, trip_id, _, _ in instances:
            weekday = datetime.strptime(day, "%Y%m%d").strftime("%A").lower()
            service = trips[trip_id]["service_id"]
            schedule = calendar.get(service)
            regular = schedule and schedule["start_date"] <= day <= schedule["end_date"] and schedule[weekday] == "1"
            if exceptions.get((service, day), "1" if regular else "2") != "1":
                raise ValueError(f"Static GTFS does not schedule trip {trip_id} on {day}")
        schedules = defaultdict(list)
        for row in gtfs_rows(archive, "stop_times"):
            if row["trip_id"] in trips:
                schedules[row["trip_id"]].append(row)
        shape_ids = {trip["shape_id"] for trip in trips.values()}
        shapes = defaultdict(list)
        for row in gtfs_rows(archive, "shapes"):
            if row["shape_id"] in shape_ids:
                shapes[row["shape_id"]].append((
                    int(row["shape_pt_sequence"]), float(row["shape_dist_traveled"]),
                    *project_xy(float(row["shape_pt_lon"]), float(row["shape_pt_lat"])),
                ))
    return trips, schedules, shapes


def project_xy(lon, lat):
    """Local metric projection centred on the North Vancouver study area."""
    return (lon + 123) * 111195 * math.cos(math.radians(49.32)), (lat - 49) * 111195


def shape_segments(vertices):
    vertices = sorted(vertices)
    segments = []
    for (_, low, x0, y0), (_, high, x1, y1) in zip(vertices, vertices[1:]):
        dx, dy = x1 - x0, y1 - y0
        if high > low and (dx or dy):
            segments.append((low, high, x0, y0, dx, dy, dx * dx + dy * dy))
    return segments


def nearest_position(coords, segments):
    x, y = project_xy(*coords)
    best_offset, best_distance = math.inf, None
    for low, high, x0, y0, dx, dy, length in segments:
        fraction = max(0, min(1, ((x - x0) * dx + (y - y0) * dy) / length))
        offset = math.hypot(x - x0 - fraction * dx, y - y0 - fraction * dy)
        if offset < best_offset:
            best_offset, best_distance = offset, low + fraction * (high - low)
    return best_offset, best_distance


def shape_gates(shapes):
    calibrated = {}
    for shape_id, points in shapes.items():
        segments = shape_segments(points)
        anchors = {}
        for name, coords in GATES.items():
            offset, distance = nearest_position(coords, segments)
            if offset >= 25:
                raise ValueError(f"Gate {name} is more than 25 m from GTFS shape {shape_id}")
            anchors[name] = distance
        calibrated[shape_id] = segments, anchors
    return calibrated


def gate_crossings(observations, segments, anchors):
    projected = []
    for at, coords in sorted(observations.items()):
        offset, distance = nearest_position(coords, segments) if coords else (math.inf, None)
        projected.append((at.timestamp(), distance if offset <= MAX_GPS_OFFSET_METRES else None))
    crossings = {}
    for (before, low), (after, high) in zip(projected, projected[1:]):
        elapsed = after - before
        if low is None or high is None or not 0 < elapsed <= MAX_GPS_GAP_SECONDS:
            continue
        for name, station in anchors.items():
            if (name not in crossings and low < station <= high
                    and station - low <= MAX_GATE_BRACKET_KM and high - station <= MAX_GATE_BRACKET_KM):
                crossings[name] = before + elapsed * (station - low) / (high - low)
    return crossings


def clock_seconds(value):
    hours, minutes, seconds = map(int, value.split(":"))
    return hours * 3600 + minutes * 60 + seconds


def scheduled_crossing(schedule, station):
    index = bisect_left([distance for distance, _, _ in schedule], station)
    if not 0 < index < len(schedule):
        raise ValueError("A gate is not bracketed by scheduled stops")
    low, _, departure = schedule[index - 1]
    high, arrival, _ = schedule[index]
    return departure + (arrival - departure) * (station - low) / (high - low)


def analyze(observations, trips, schedules, shapes):
    calibrated = shape_gates(shapes)
    parsed_schedules = {}
    for trip_id, rows in schedules.items():
        ordered = sorted(rows, key=lambda row: int(row["stop_sequence"]))
        schedule = [(float(row["shape_dist_traveled"] or 0),
                     clock_seconds(row["arrival_time"]), clock_seconds(row["departure_time"]))
                    for row in ordered]
        if any(a[0] >= b[0] or a[2] > b[1] for a, b in zip(schedule, schedule[1:])):
            raise ValueError(f"Non-increasing shape distance or invalid stop times for trip {trip_id}")
        parsed_schedules[trip_id] = schedule
    totals = Counter()
    chart = {"WB": [], "EB": []}
    for (_day, trip_id, bus, _start_time), points in sorted(observations.items()):
        trip = trips[trip_id]
        direction, entry, exit = DIRECTIONS[trip["direction_id"]]
        segments, anchors = calibrated[trip["shape_id"]]
        if anchors[entry] >= anchors[exit]:
            raise ValueError(f"Gate order is reversed on static trip {trip_id}")
        observed = gate_crossings(points, segments, anchors)
        totals[direction, len(observed)] += 1
        if len(observed) < 2:
            continue
        actual_duration = observed[exit] - observed[entry]
        if actual_duration <= 0:
            raise ValueError(f"Observed gate order is reversed on trip {trip_id}")
        schedule = parsed_schedules[trip_id]
        scheduled_entry = scheduled_crossing(schedule, anchors[entry])
        scheduled_duration = scheduled_crossing(schedule, anchors[exit]) - scheduled_entry
        if scheduled_duration <= 0:
            raise ValueError(f"Nonpositive scheduled zone duration for trip {trip_id}")
        local = datetime.fromtimestamp(observed[entry], VANCOUVER)
        chart[direction].append([
            local.date().isoformat(), trip_id, bus, local.strftime("%H:%M:%S.%f")[:-3],
            round(actual_duration, 1), round(scheduled_duration, 1), round(scheduled_entry),
        ])
    return chart, totals


def render(chart):
    if not any(chart.values()):
        raise ValueError("No trips have two usable gate crossings")
    dates = sorted({date.fromisoformat(row[0]) for rows in chart.values() for row in rows})
    start, end = dates[0], dates[-1]
    if start == end:
        label = f"{start:%B} {start.day}, {start.year}"
    elif (start.year, start.month) == (end.year, end.month):
        label = f"{start:%B} {start.day}–{end.day}, {start.year}"
    else:
        label = f"{start:%B} {start.day}, {start.year} – {end:%B} {end.day}, {end.year}"
    template = (Path(__file__).parent / "templates" / "gate_to_gate.tmpl").read_text(encoding="utf-8")
    payload = json.dumps(chart, separators=(",", ":")).replace("<", r"\u003c")
    return template.replace("__CHART_DATES__", label).replace("__CHART_DATA__", payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path, help="MongoDB NDJSON export, original or compact row schema")
    parser.add_argument("gtfs", type=Path, help="TransLink static GTFS ZIP covering the service dates")
    parser.add_argument("--output", required=True, type=Path, help="Path for the standalone HTML chart")
    args = parser.parse_args()
    try:
        observations, missing = load_observations(args.observations)
        chart, counts = analyze(observations, *load_schedule(args.gtfs, observations))
        args.output.write_text(render(chart), encoding="utf-8")
    except (KeyError, ValueError, OSError) as error:
        parser.exit(1, f"Cannot build chart: {error}\n")
    for direction in ("WB", "EB"):
        print(f"{direction}: {counts[direction, 2]} with both gates, "
              f"{counts[direction, 1]} with one, {counts[direction, 0]} with neither")
    if missing:
        print(f"{missing} rows lacked a trip key, vehicle timestamp, or coordinates.")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
