"""Hebos: a phone workout reaches the analysis like a Garmin one.

A 30-minute Apple Watch run (heart rate every 5 s, distance every 3 s, steps every
5 s, GPS route with altitude every second) and a 30-minute ride with a power meter
(power and cadence every second) are imported through the mobile SDK path and read
back as the workout stream: every column Garmin gives (heart rate, speed, cadence,
elevation, latitude/longitude, distance, power) is there, on a 1 s grid.

- running cadence = steps per minute of the watch (both feet, like Garmin's
  ``stepsPerMinute``); the phone's own steps in the same window are not added
- a ride never gets a cadence from wrist "steps": its cadence is the pedal's
- a pause (gap) adds no cadence
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.models import DataSource, EventRecord
from app.services.apple.healthkit.import_service import ImportService
from app.services.workout_stream_service import (
    pick_increment_series,
    steps_to_cadence_points,
    workout_stream_service,
)
from tests.factories import UserFactory

START = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)
WATCH = {
    "name": "Apple Watch de Ana",
    "bundleIdentifier": "com.apple.health.6F3A",
    "productType": "Watch7,2",
    "deviceModel": "Watch",
}
IPHONE = {
    "name": "iPhone de Ana",
    "bundleIdentifier": "com.apple.health.81C2",
    "productType": "iPhone16,1",
    "deviceModel": "iPhone",
}
RUN_SEC = 30 * 60
RIDE_SEC = 30 * 60


@pytest.fixture(autouse=True)
def mock_sleep_redis() -> Any:
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    with (
        patch("app.services.apple.healthkit.sleep_service.get_redis_client", return_value=mock_redis),
        patch("app.integrations.celery.tasks.finalize_stale_sleep_task.finalize_stale_sleeps"),
    ):
        yield mock_redis


@pytest.fixture
def import_service() -> ImportService:
    return ImportService(log=logging.getLogger("test"))


def _iso(start: datetime, seconds: float) -> str:
    return (start + timedelta(seconds=seconds)).isoformat()


def _record(start: datetime, kind: str, s: int, gap: int, value: float, unit: str, source: dict) -> dict[str, Any]:
    return {
        "id": f"{kind}-{source['bundleIdentifier']}-{s}",
        "type": kind,
        "value": value,
        "unit": unit,
        "startDate": _iso(start, s),
        "endDate": _iso(start, s + gap),
        "zoneOffset": "+01:00",
        "source": source,
    }


def apple_watch_run() -> dict[str, Any]:
    """30 min at ~3.3 m/s (5:03 min/km), 168-172 spm, a 40 m climb and back."""
    records: list[dict[str, Any]] = []
    for s in range(0, RUN_SEC, 5):
        records.append(
            _record(START, "HKQuantityTypeIdentifierHeartRate", s, 0, 140 + (s // 60) % 20, "count/min", WATCH)
        )
        # 14 steps in 5 s = 168 spm; every 4th window 15 = 180 spm.
        records.append(
            _record(START, "HKQuantityTypeIdentifierStepCount", s, 5, 15 if s % 20 == 0 else 14, "count", WATCH)
        )
    for s in range(0, RUN_SEC, 3):
        records.append(_record(START, "HKQuantityTypeIdentifierDistanceWalkingRunning", s, 3, 10.0, "m", WATCH))
    # The iPhone in the pocket counts the same run in coarse chunks: never added.
    for s in range(0, RUN_SEC, 60):
        records.append(_record(START, "HKQuantityTypeIdentifierStepCount", s, 60, 170, "count", IPHONE))
        records.append(_record(START, "HKQuantityTypeIdentifierDistanceWalkingRunning", s, 60, 200.0, "m", IPHONE))
    route = [
        {
            "timestamp": _iso(START, s),
            "latitude": 39.4699 + s * 2.5e-5,
            "longitude": -0.3763,
            "altitudeM": 15.0 + (40.0 * s / 900 if s <= 900 else 40.0 * (RUN_SEC - s) / 900),
            "horizontalAccuracyM": 4.0,
            "verticalAccuracyM": 3.0,
            "speedMps": 3.3,
        }
        for s in range(0, RUN_SEC + 1)
    ]
    return {
        "provider": "apple",
        "sdkVersion": "0.16.0",
        "syncTimestamp": "2026-12-13T09:00:00Z",
        "data": {
            "records": records,
            "workouts": [
                {
                    "id": "8A1F0D2E-RUN",
                    "type": "running",
                    "startDate": _iso(START, 0),
                    "endDate": _iso(START, RUN_SEC),
                    "zoneOffset": "+01:00",
                    "source": WATCH,
                    "values": [
                        {"type": "duration", "value": RUN_SEC, "unit": "s"},
                        {"type": "distance", "value": 6000, "unit": "m"},
                        {"type": "stepCount", "value": 5100, "unit": "count"},
                        {"type": "elevationAscended", "value": 40, "unit": "m"},
                    ],
                    "route": route,
                }
            ],
        },
    }


def apple_watch_ride(start: datetime) -> dict[str, Any]:
    """30 min with a power meter: 200-260 W, 85-95 rpm."""
    records: list[dict[str, Any]] = []
    for s in range(0, RIDE_SEC):
        records.append(_record(start, "HKQuantityTypeIdentifierCyclingPower", s, 0, 200 + (s % 60), "W", WATCH))
        records.append(
            _record(start, "HKQuantityTypeIdentifierCyclingCadence", s, 0, 85 + (s % 10), "count/min", WATCH)
        )
    for s in range(0, RIDE_SEC, 5):
        records.append(_record(start, "HKQuantityTypeIdentifierHeartRate", s, 0, 130 + (s // 120), "count/min", WATCH))
        records.append(_record(start, "HKQuantityTypeIdentifierStepCount", s, 5, 3, "count", WATCH))
        records.append(_record(start, "HKQuantityTypeIdentifierDistanceCycling", s, 5, 45.0, "m", WATCH))
    return {
        "provider": "apple",
        "sdkVersion": "0.16.0",
        "syncTimestamp": "2026-12-13T12:00:00Z",
        "data": {
            "records": records,
            "workouts": [
                {
                    "id": "8A1F0D2E-RIDE",
                    "type": "cycling",
                    "startDate": _iso(start, 0),
                    "endDate": _iso(start, RIDE_SEC),
                    "zoneOffset": "+01:00",
                    "source": WATCH,
                    "values": [{"type": "duration", "value": RIDE_SEC, "unit": "s"}],
                }
            ],
        },
    }


def _workout(db: Session, user_id: Any, kind: str) -> EventRecord:
    return (
        db.query(EventRecord)
        .join(DataSource, EventRecord.data_source_id == DataSource.id)
        .filter(DataSource.user_id == user_id, EventRecord.category == "workout", EventRecord.type == kind)
        .one()
    )


def _values(column: list[float | None] | None) -> list[float]:
    return [v for v in (column or []) if v is not None]


class TestStepsToCadence:
    def test_steps_per_minute_both_feet(self) -> None:
        points = steps_to_cadence_points([(START, 14.0), (START + timedelta(seconds=5), 15.0)])
        assert points == [(START, "cadence", 168.0)]

    def test_no_cadence_across_a_pause(self) -> None:
        points = steps_to_cadence_points(
            [(START, 14.0), (START + timedelta(seconds=300), 14.0), (START + timedelta(seconds=305), 1.0)]
        )
        assert points == [(START + timedelta(seconds=300), "cadence", 168.0)]

    def test_health_connect_minute_records(self) -> None:
        points = steps_to_cadence_points([(START, 165.0), (START + timedelta(seconds=60), 170.0)])
        assert points == [(START, "cadence", 165.0)]


class TestOneDeviceOnly:
    def test_the_workouts_device_wins_over_a_denser_phone(self) -> None:
        watch, phone = uuid4(), uuid4()
        rows = [(START + timedelta(seconds=s), 1, 10.0, watch) for s in range(0, 30, 10)]
        rows += [(START + timedelta(seconds=s), 1, 2.0, phone) for s in range(0, 30, 1)]
        picked = pick_increment_series(rows, watch)
        assert len(picked) == 3
        assert all(v == 10.0 for _, v in picked)

    def test_without_the_workouts_device_the_densest_single_series(self) -> None:
        a, b = uuid4(), uuid4()
        rows = [(START + timedelta(seconds=s), 1, 1.0, a) for s in range(0, 10)]
        rows += [(START + timedelta(seconds=s), 1, 9.0, b) for s in range(0, 3)]
        assert len(pick_increment_series(rows, uuid4())) == 10

    def test_nothing_to_pick(self) -> None:
        assert pick_increment_series([], uuid4()) == []


class TestAppleWatchRunLikeGarmin:
    def test_every_garmin_column_on_a_one_second_grid(self, import_service: ImportService, db: Session) -> None:
        user = UserFactory()
        import_service.load_data(db, apple_watch_run(), str(user.id))

        stream = workout_stream_service.get_stream(db, user.id, _workout(db, user.id, "running").id)

        assert stream is not None
        assert stream["provider"] == "apple"
        assert stream["sample_rate_sec"] == 1
        assert len(stream["t"]) == RUN_SEC + 1
        for column in ("heart_rate", "speed", "cadence", "elevation", "latitude", "longitude", "distance"):
            assert _values(stream[column]), f"{column} missing"
        assert stream["power"] is None

        cadence = _values(stream["cadence"])
        assert min(cadence) == pytest.approx(168.0)
        assert max(cadence) == pytest.approx(180.0)
        # Speed from the watch's 10 m every 3 s, not mixed with the phone's chunks.
        assert set(round(v, 2) for v in _values(stream["speed"])) == {3.33}
        # 600 increments of 10 m: the phone's 6 km are not added on top.
        assert max(_values(stream["distance"])) == pytest.approx(6000.0)
        elevation = _values(stream["elevation"])
        assert min(elevation) == pytest.approx(15.0)
        assert max(elevation) == pytest.approx(55.0)
        assert _values(stream["heart_rate"])[0] == 140


class TestAppleWatchRideLikeGarmin:
    def test_power_and_pedal_cadence_never_wrist_steps(self, import_service: ImportService, db: Session) -> None:
        user = UserFactory()
        import_service.load_data(db, apple_watch_ride(START + timedelta(hours=3)), str(user.id))

        stream = workout_stream_service.get_stream(db, user.id, _workout(db, user.id, "cycling").id)

        assert stream is not None
        assert stream["sample_rate_sec"] == 1
        power = _values(stream["power"])
        assert len(power) >= RIDE_SEC - 1
        assert min(power) == 200
        assert max(power) == 259
        cadence = _values(stream["cadence"])
        assert min(cadence) == 85
        assert max(cadence) == 94
        assert _values(stream["heart_rate"])
        assert max(_values(stream["distance"])) == pytest.approx(16200.0)
