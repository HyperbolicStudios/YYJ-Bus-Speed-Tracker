"""Run with python -m unittest test_positions against a local Azurite Blob emulator."""

import unittest
import os
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pyarrow as pa
from azure.storage.blob import ContainerClient, generate_container_sas
from google.transit import gtfs_realtime_pb2

from function_app import in_peak_window
from positions import LOG, POLL, decode, distinct_positions, merge_day, pending_days, write_poll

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
