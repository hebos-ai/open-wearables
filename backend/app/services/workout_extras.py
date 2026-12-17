"""What a workout carries besides its summary (Hebos M4 + M6, 2026-12-17).

- **Laps** (``laps_from_segments``): the ``kind: "lap"`` entries of
  ``workout_details.segments`` — the FIT laps (Garmin, Wahoo…) and, since M6, the laps
  the mobile SDK sends (HealthKit workout events, Health Connect ``ExerciseLap``).
- **The watch's effort** (``effort_scores_for_workouts``): Apple's workout effort
  (iOS 18+, 1-10). HealthKit keeps it as a quantity sample related to the workout —
  ``workoutEffortScore`` when the athlete rates it on the watch or in Fitness,
  ``estimatedWorkoutEffortScore`` when Apple estimates it — and the SDK uploads it as
  any other record, so it lands in ``data_point_series`` (series 183 / 184). Its dates
  are the workout's, so a workout's effort is the sample of the same user that starts
  closest to it, within ``EFFORT_MARGIN``. The athlete may rate it hours later: the
  sample comes in a later sync and the consumer reads it again (``workout_metrics``
  webhook, then ``GET /events/workouts``).

Health Connect has no such value: nothing is inferred there.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.database import DbSession
from app.models import DataPointSeries, DataSource
from app.schemas.enums import SeriesType, get_series_type_id

#: A sample this far from the workout is not its effort.
EFFORT_MARGIN = timedelta(minutes=5)

EFFORT_FIELDS: dict[SeriesType, str] = {
    SeriesType.workout_effort_score: "workout_effort_score",
    SeriesType.estimated_workout_effort_score: "estimated_workout_effort_score",
}


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def laps_from_segments(segments: Any) -> list[dict[str, Any]] | None:
    """The laps among a workout's stored segments, in order. ``None`` without any."""
    if not isinstance(segments, list):
        return None
    laps = [s for s in segments if isinstance(s, dict) and s.get("kind") == "lap"]
    if not laps:
        return None
    return sorted(laps, key=lambda s: (s.get("index") is None, s.get("index") or 0, str(s.get("start_time") or "")))


def pick_effort(samples: Iterable[tuple[datetime, Decimal | float]], start: datetime, end: datetime) -> float | None:
    """The effort (1-10, one decimal) of the sample closest to ``start`` within the workout ± margin."""
    lo = _aware(start) - EFFORT_MARGIN
    hi = _aware(end) + EFFORT_MARGIN
    best: tuple[float, float] | None = None
    for at, value in samples:
        at = _aware(at)
        if at < lo or at > hi:
            continue
        v = float(value)
        if not (0 < v <= 10):
            continue
        distance = abs((at - _aware(start)).total_seconds())
        if best is None or distance <= best[0]:
            best = (distance, v)
    return round(best[1], 1) if best else None


def effort_scores_for_workouts(
    db_session: DbSession,
    user_id: UUID,
    workouts: list[tuple[UUID, datetime, datetime]],
) -> dict[UUID, dict[str, float | None]]:
    """``{record_id: {"workout_effort_score": x, "estimated_workout_effort_score": y}}``.

    One query for all the workouts of one user (``workouts`` = ``(id, start, end)``).
    A workout without any effort sample is absent from the result.
    """
    if not workouts:
        return {}
    ids = {get_series_type_id(t): field for t, field in EFFORT_FIELDS.items()}
    lo = min(_aware(s) for _, s, _ in workouts) - EFFORT_MARGIN
    hi = max(_aware(e) for _, _, e in workouts) + EFFORT_MARGIN
    rows = (
        db_session.query(
            DataPointSeries.recorded_at,
            DataPointSeries.value,
            DataPointSeries.series_type_definition_id,
        )
        .join(DataSource, DataSource.id == DataPointSeries.data_source_id)
        .filter(
            DataSource.user_id == user_id,
            DataPointSeries.series_type_definition_id.in_(list(ids)),
            DataPointSeries.recorded_at >= lo,
            DataPointSeries.recorded_at <= hi,
        )
        .all()
    )
    by_field: dict[str, list[tuple[datetime, Decimal]]] = {f: [] for f in ids.values()}
    for recorded_at, value, type_id in rows:
        by_field[ids[type_id]].append((recorded_at, value))

    out: dict[UUID, dict[str, float | None]] = {}
    for record_id, start, end in workouts:
        found = {field: pick_effort(samples, start, end) for field, samples in by_field.items()}
        if any(v is not None for v in found.values()):
            out[record_id] = found
    return out
