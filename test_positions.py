"""Run with python -m unittest test_positions against a local Azurite Blob emulator."""

import os
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch
from uuid import uuid4

import pyarrow as pa
from azure.storage.blob import ContainerClient, generate_container_sas
from google.transit import gtfs_realtime_pb2

from function_app import in_peak_window
from positions import LOG, POLL, VICTORIA_POLL, decode, latest_victoria, distinct_positions, merge_day, pending_days, write_poll

DAY = date(2026, 12, 8)
START = datetime(2026, 12, 8, 22, tzinfo=timezone.utc)
DAILY = f"daily/date={DAY}/positions.parquet"
SNAPSHOTS = f"snapshots/date={DAY}/polls.parquet"


def sample_feed():
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = int(START.timestamp())
    entity = feed.entity.add(id="1")
    vehicle = entity.vehicle
    vehicle.vehicle.id = "001"
    vehicle.trip.trip_id = "009"
    vehicle.trip.start_date = "20261208"
    vehicle.trip.route_id = "6682"
    vehicle.timestamp = feed.header.timestamp
    vehicle.position.latitude = 49.32
    vehicle.position.longitude = -123.08
    return feed


class ObservationTests(unittest.TestCase):
    def test_permanent_pacific_time(self):
        for month in (6, 12):
            start = START.replace(month=month)
            self.assertFalse(in_peak_window(start - timedelta(seconds=1)))
            self.assertTrue(in_peak_window(start))
            self.assertTrue(in_peak_window(start + timedelta(hours=3, minutes=59)))
            self.assertFalse(in_peak_window(start + timedelta(hours=4)))

    def test_only_exact_timed_observations_collapse(self):
        row = {"vehicle_timestamp": START, "vehicle_id": "001", "trip_id": "01", "latitude": 49.3}
        rows = [row, row, dict(row, latitude=49.4), dict(row, trip_id="02"),
                dict(row, vehicle_timestamp=START + timedelta(seconds=30)),
                dict(row, vehicle_timestamp=None), dict(row, vehicle_timestamp=None)]
        table = pa.Table.from_pylist(rows, schema=POLL)
        self.assertTrue(distinct_positions(table).equals(table.slice(1)))


class BlobTests(unittest.TestCase):
    def setUp(self):
        self.container = ContainerClient.from_connection_string(
            "UseDevelopmentStorage=true", "test-" + uuid4().hex
        )
        self.container.create_container()
        self.addCleanup(self.container.close)
        self.addCleanup(self.container.delete_container)

    def read(self, name, schema):
        return decode(self.container.download_blob(name).readall(), schema).to_pylist()

    def test_notebook_reads_polls_and_archive(self):
        from download import download_positions

        feed = sample_feed()
        for i in range(2):
            write_poll(self.container, feed, "a" * 64, START + timedelta(seconds=i))
        token = generate_container_sas(
            self.container.account_name, self.container.container_name,
            account_key=self.container.credential.account_key,
            permission="rl", expiry=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        with patch.dict(os.environ, {"POSITIONS_CONTAINER_URL": self.container.url + "?" + token}):
            route = feed.entity[0].vehicle.trip.route_id
            before = download_positions(route, "20261208", "20261208")
            merge_day(self.container, DAY)
            after = download_positions(route, "20261208", "20261208")
            self.assertEqual(len(before), 1)
            self.assertTrue(before.equals(after))

    def test_vancouver_stays_on_its_original_schema(self):
        feed = sample_feed()
        feed.entity[0].vehicle.position.speed = 3.25
        name, _ = write_poll(self.container, feed, "a" * 64, START)
        self.assertNotIn("speed_mps", self.read(name, POLL)[0])

    def test_map_uses_recent_polls_across_midnight(self):
        now = START - timedelta(hours=15)
        self.assertIsNone(latest_victoria(self.container, now))
        feed = sample_feed()
        v = feed.entity[0].vehicle
        v.trip.route_id = "95-VIC"
        v.timestamp = int(now.timestamp()) - 15
        v.position.latitude = 48.43
        v.position.speed = 10
        write_poll(self.container, feed, "a" * 64, now - timedelta(seconds=15), schema=VICTORIA_POLL)
        snapshot = latest_victoria(self.container, now)
        self.assertEqual(snapshot["vehicles"][0]["route"], "95")
        self.assertEqual(snapshot["vehicles"][0]["speed"], 36)
        self.assertNotIn("trip_id", snapshot["vehicles"][0])
        v.position.speed = 0
        write_poll(self.container, feed, "b" * 64, now, schema=VICTORIA_POLL)
        self.assertEqual(latest_victoria(self.container, now)["vehicles"][0]["speed"], 0)
        self.assertEqual(latest_victoria(self.container, now + timedelta(seconds=290))["vehicles"], [])
        self.assertIsNone(latest_victoria(self.container, now + timedelta(seconds=301)))

    def test_victoria_speed_and_midnight(self):
        from download import download_positions
        from function_app import collect_victoria_positions

        feed = sample_feed()
        vehicle = feed.entity[0].vehicle
        vehicle.trip.route_id = "95-VIC"
        vehicle.trip.start_date = "20261207"
        midnight = START - timedelta(hours=15)
        with patch("function_app.storage", return_value=self.container) as client, patch(
            "function_app.fetch_snapshot"
        ) as fetch:
            for i, speed in enumerate([None, 0.0, 10.5, 10.5]):
                if speed is not None:
                    vehicle.position.speed = speed
                fetch.return_value = (feed, str(i) * 64, midnight + timedelta(seconds=15 * i))
                collect_victoria_positions(Mock(past_due=False))
            fetch.assert_called_with(bct=True)
            client.assert_called_with("vehicle-positions-vic")

        token = generate_container_sas(
            self.container.account_name, self.container.container_name,
            account_key=self.container.credential.account_key,
            permission="rl", expiry=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        with patch.dict(os.environ, {"VICTORIA_POSITIONS_CONTAINER_URL": self.container.url + "?" + token}):
            before = download_positions("95-VIC", "20261208", "20261208", victoria=True)
            merge_day(self.container, DAY, schema=VICTORIA_POLL)
            after = download_positions("95-VIC", "20261208", "20261208", victoria=True)
            self.assertTrue(before.equals(after))
        self.assertEqual([r["speed_mps"] for r in self.read(DAILY, VICTORIA_POLL)], [None, 0.0, 10.5])
        self.assertEqual(len(self.read(SNAPSHOTS, LOG)), 4)
        self.assertNotIn("speed_mps", POLL.names)

    def test_repeated_polls_and_empty_snapshot(self):
        feed = sample_feed()
        for seconds in (0, 15, 15):
            write_poll(self.container, feed, "a" * 64, START + timedelta(seconds=seconds))
        feed.ClearField("entity")
        feed.header.ClearField("timestamp")
        write_poll(self.container, feed, "b" * 64, START + timedelta(hours=3))
        write_poll(self.container, sample_feed(), "c" * 64, START + timedelta(days=1))
        tomorrow = DAY + timedelta(days=1)
        self.assertEqual(list(pending_days(self.container, tomorrow)), [DAY])
        merge_day(self.container, DAY)
        self.assertEqual(self.read(DAILY, POLL)[0]["vehicle_id"], "001")
        self.assertEqual(len(self.read(DAILY, POLL)), 1)
        self.assertEqual([r["vehicle_count"] for r in self.read(SNAPSHOTS, LOG)], [1, 1, 0])
        self.assertEqual(list(pending_days(self.container, tomorrow)), [])
        self.assertEqual(len(list(self.container.list_blob_names(name_starts_with="polls/"))), 1)

    def test_failed_publish_and_partial_cleanup(self):
        for i in range(2):
            write_poll(self.container, sample_feed(), "a" * 64, START + timedelta(seconds=i))
        upload = self.container.upload_blob

        def interrupt(name, *args, **kwargs):
            if name == DAILY:
                raise TimeoutError
            return upload(name, *args, **kwargs)

        with patch.object(self.container, "upload_blob", interrupt):
            with self.assertRaises(TimeoutError):
                merge_day(self.container, DAY)
        self.assertEqual(len(list(self.container.list_blob_names(name_starts_with="polls/"))), 2)
        with patch.object(self.container, "delete_blob", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                merge_day(self.container, DAY)
        first = next(iter(self.container.list_blob_names(name_starts_with="polls/")))
        self.container.delete_blob(first)
        merge_day(self.container, DAY)
        self.assertEqual(len(self.read(SNAPSHOTS, LOG)), 2)
        self.assertEqual(len(list(self.container.list_blob_names(name_starts_with="polls/"))), 0)

    def test_replaced_poll_survives_cleanup_retry(self):
        name, _ = write_poll(self.container, sample_feed(), "a" * 64, START)
        with patch.object(self.container, "delete_blob", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                merge_day(self.container, DAY)
        self.container.upload_blob(name, b"replacement", overwrite=True)
        with self.assertRaisesRegex(ValueError, "modified polls"):
            merge_day(self.container, DAY)
        self.assertEqual(self.container.download_blob(name).readall(), b"replacement")
