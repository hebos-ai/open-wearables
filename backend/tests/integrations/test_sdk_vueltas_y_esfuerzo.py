"""Hebos M4 + M6 (2026-12-17): SDK workouts with their laps and effort.

- HealthKit: the laps of ``HKWorkout.workoutEvents`` are kept.
- Health Connect: ``ExerciseLap`` entries are kept and the pause segments come off the
  wall clock (owner's decision of 17-12-2026: the time in motion drives the load).
- Apple's workout effort (``workoutEffortScore`` / ``estimatedWorkoutEffortScore``
  records) reaches ``GET /events/workouts`` and the ``workout.created`` webhook.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from app.models import DataSource, EventRecord
from app.schemas.model_crud.activities import EventRecordQueryParams
from app.services.apple.healthkit.import_service import ImportService
from app.services.event_record_service import event_record_service
from tests.factories import UserFactory

START = datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc)
APPLE_SOURCE = {"name": "Apple Watch", "bundleIdentifier": "com.apple.health", "deviceType": "watch"}
HC_SOURCE = {"appId": "com.google.android.apps.fitness", "deviceModel": "Pixel Watch 2", "deviceType": "watch"}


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


def _iso(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).isoformat()


def _payload(provider: str, workout: dict[str, Any], records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "provider": provider,
        "sdkVersion": "1.0.0",
        "syncTimestamp": "2026-12-17T09:00:00Z",
        "data": {"workouts": [workout], "records": records or []},
    }


def _apple_run(**extra: Any) -> dict[str, Any]:
    return {
        "id": "hk-run-1",
        "type": "running",
        "startDate": _iso(0),
        "endDate": _iso(70),
        "zoneOffset": "+01:00",
        "source": APPLE_SOURCE,
        # HKWorkout.duration: 70 min of wall clock, 10 of them paused.
        "values": [{"type": "duration", "value": 3600, "unit": "s"}],
        **extra,
    }


def _effort(kind: str, value: float, at: float = 0) -> dict[str, Any]:
    return {
        "id": f"{kind}-{value}",
        "type": f"HKQuantityTypeIdentifier{kind}",
        "startDate": _iso(at),
        "endDate": _iso(70),
        "zoneOffset": "+01:00",
        "source": APPLE_SOURCE,
        "value": value,
        "unit": "appleEffortScore",
    }


def _the_workout(db: Session, user_id: Any) -> EventRecord:
    return (
        db.query(EventRecord)
        .join(DataSource, EventRecord.data_source_id == DataSource.id)
        .filter(DataSource.user_id == user_id, EventRecord.category == "workout")
        .one()
    )


def _listed(db: Session, user_id: Any) -> Any:
    params = EventRecordQueryParams(start_datetime=START - timedelta(days=1), end_datetime=START + timedelta(days=1))
    return event_record_service.get_workouts(db, user_id, params).data


class TestHealthKit:
    def test_laps(self, import_service: ImportService, db: Session) -> None:
        user = UserFactory()
        laps = [
            {"type": "segment", "startDate": _iso(0), "endDate": _iso(35), "duration": 2100},
            {"type": "segment", "startDate": _iso(35), "endDate": _iso(70), "duration": 2100},
            {"type": "marker", "startDate": _iso(10), "endDate": _iso(10)},
        ]
        import_service.load_data(db, _payload("apple", _apple_run(laps=laps)), str(user.id))

        record = _the_workout(db, user.id)
        assert record.duration_seconds == 3600
        assert record.workout_detail.moving_time_seconds == 3600
        [workout] = _listed(db, user.id)
        assert workout.duration_seconds == 3600
        assert [lap["elapsed_seconds"] for lap in workout.laps] == [2100.0, 2100.0]
        assert workout.laps[1]["start_time"] == _iso(35)

    def test_effort_rated_and_estimated(self, import_service: ImportService, db: Session) -> None:
        user = UserFactory()
        records = [_effort("WorkoutEffortScore", 5), _effort("EstimatedWorkoutEffortScore", 6.4)]
        import_service.load_data(db, _payload("apple", _apple_run(), records), str(user.id))

        [workout] = _listed(db, user.id)
        assert workout.workout_effort_score == 5.0
        assert workout.estimated_workout_effort_score == 6.4

    def test_effort_rated_later_is_read_on_the_next_listing(self, import_service: ImportService, db: Session) -> None:
        user = UserFactory()
        import_service.load_data(db, _payload("apple", _apple_run()), str(user.id))
        [before] = _listed(db, user.id)
        assert before.workout_effort_score is None

        later = _payload("apple", _apple_run(), [_effort("WorkoutEffortScore", 8)])
        later["data"]["workouts"] = []
        import_service.load_data(db, later, str(user.id))
        [after] = _listed(db, user.id)
        assert after.workout_effort_score == 8.0

    @patch("app.services.event_record_service.svix_service")
    @patch("app.services.event_record_service.on_workout_created")
    def test_webhook_carries_laps_and_effort(
        self, mock_emit: MagicMock, mock_svix: MagicMock, import_service: ImportService, db: Session
    ) -> None:
        mock_svix.is_enabled.return_value = True
        user = UserFactory()
        # The effort sample already stored (an earlier sync); in the same sync the
        # workouts are written before the records, and a later effort reaches the
        # consumer through its own series webhook (welabox re-reads the workout).
        effort_first = _payload("apple", _apple_run(), [_effort("EstimatedWorkoutEffortScore", 7)])
        effort_first["data"]["workouts"] = []
        import_service.load_data(db, effort_first, str(user.id))
        db.commit()
        laps = [{"type": "lap", "startDate": _iso(0), "endDate": _iso(70), "distanceM": 10000}]
        import_service.load_data(db, _payload("apple", _apple_run(laps=laps)), str(user.id))
        db.commit()  # the webhook fires after commit

        kwargs = mock_emit.call_args.kwargs
        assert kwargs["laps"][0]["distance_meters"] == 10000.0
        assert kwargs["estimated_workout_effort_score"] == 7.0
        assert kwargs["workout_effort_score"] is None


class TestHealthConnect:
    def test_laps_and_pauses(self, import_service: ImportService, db: Session) -> None:
        user = UserFactory()
        workout = {
            "id": "hc-run-1",
            "type": "RUNNING",
            "startDate": _iso(0),
            "endDate": _iso(70),
            "zoneOffset": "+01:00",
            "source": HC_SOURCE,
            # Health Connect's duration is the wall clock.
            "values": [{"type": "duration", "value": 4200, "unit": "s"}],
            "laps": [
                {"startDate": _iso(0), "endDate": _iso(30), "distanceM": 5000},
                {"startDate": _iso(40), "endDate": _iso(70), "distanceM": 5000},
            ],
            "segments": [{"type": "other_39", "startDate": _iso(30), "endDate": _iso(40), "repetitions": 0}],
        }
        import_service.load_data(db, _payload("google", workout), str(user.id))

        [listed] = _listed(db, user.id)
        # 70 min of wall clock, 10 paused: 60 in motion.
        assert listed.duration_seconds == 3600
        record = _the_workout(db, user.id)
        assert record.workout_detail.moving_time_seconds == 3600
        assert [lap["distance_meters"] for lap in listed.laps] == [5000.0, 5000.0]
        assert listed.workout_effort_score is None
        assert listed.estimated_workout_effort_score is None
