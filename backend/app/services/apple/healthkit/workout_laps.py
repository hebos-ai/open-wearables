"""Laps and pauses of a workout sent by the mobile SDK (Hebos M6, 2026-12-17).

The SDK already sends, inside each workout:

- **HealthKit**: ``laps`` built from ``HKWorkout.workoutEvents`` (``type`` ``lap`` /
  ``segment`` / ``marker``, with ``startDate``, ``endDate``, ``duration`` and, for a
  lap, ``distanceM`` from ``HKMetadataKeyLapLength``), and the ``duration`` statistic
  is ``HKWorkout.duration``, which already leaves the pauses out.
- **Health Connect**: ``laps`` (``ExerciseLap``: ``startDate``, ``endDate``,
  ``distanceM``) and ``segments`` (``ExerciseSegment``: ``startDate``, ``endDate``,
  ``type``). A pause is a segment of type ``EXERCISE_SEGMENT_TYPE_PAUSE`` (39), which
  the SDK sends as ``other_39`` (its type map has no name for it). The ``duration``
  statistic is the wall clock, pauses included.

Until now both were dropped. Here they become:

- ``laps_from_sdk_workout``: the workout's laps in the same shape the FIT parser
  stores in ``workout_details.segments`` (``kind: "lap"``, ``index``, ``start_time``,
  ``elapsed_seconds``, ``distance_meters``), so ``Workout.laps`` reads them the same
  way whatever the source.
- ``moving_seconds_from_sdk_workout``: the time in motion — the wall clock minus the
  Health Connect pause segments. ``None`` when there is nothing to take away (HealthKit
  already sends it as ``duration``).

Pure functions: no database, no network.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

#: Health Connect ``ExerciseSegment.EXERCISE_SEGMENT_TYPE_PAUSE`` = 39. The SDK maps the
#: segment types it knows to a name and the rest to ``other_<n>``.
PAUSE_SEGMENT_TYPES = frozenset({"pause", "other_39"})

#: HealthKit event types that are a lap. A ``segment`` is what the athlete marks on the
#: watch (double tap) and what Apple Fitness lists as the workout's segments; a ``lap``
#: is written by the watch on its own (pool lengths, track laps). With both, the
#: segments are the athlete's laps.
_HEALTHKIT_LAP_TYPES = ("segment", "lap")

#: Laps beyond this are not laps (clinic-back keeps at most 500 too).
MAX_LAPS = 500


def _instant(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _clip(start: datetime, end: datetime, lo: datetime, hi: datetime) -> float:
    """Seconds of ``[start, end]`` that fall inside ``[lo, hi]``."""
    a = max(start, lo)
    b = min(end, hi)
    return max(0.0, (b - a).total_seconds())


def laps_from_sdk_workout(
    laps: list[dict[str, Any]] | None,
    workout_start: datetime,
    workout_end: datetime,
) -> list[dict[str, Any]] | None:
    """The workout's laps, in order, as ``workout_details.segments`` entries.

    HealthKit sends ``type`` on each entry: the ``segment`` events win over the
    ``lap`` ones (see ``_HEALTHKIT_LAP_TYPES``) and ``marker`` is never a lap. Health
    Connect sends no ``type``: every entry is a lap. An entry without a valid start and
    end, or with no time, is dropped; one that sticks out of the workout is cut to it.
    ``None`` when nothing is left (never an empty list).
    """
    if not laps:
        return None
    entries = [x for x in laps if isinstance(x, dict)]
    typed = [x for x in entries if isinstance(x.get("type"), str)]
    if typed:
        chosen: list[dict[str, Any]] = []
        for kind in _HEALTHKIT_LAP_TYPES:
            chosen = [x for x in typed if str(x["type"]).lower() == kind]
            if chosen:
                break
        # An untyped entry beside typed ones is not a HealthKit event either.
        entries = chosen
    start_bound = workout_start if workout_start.tzinfo else workout_start.replace(tzinfo=timezone.utc)
    end_bound = workout_end if workout_end.tzinfo else workout_end.replace(tzinfo=timezone.utc)

    out: list[tuple[datetime, dict[str, Any]]] = []
    for entry in entries[: MAX_LAPS * 2]:
        start = _instant(entry.get("startDate"))
        end = _instant(entry.get("endDate"))
        if start is None or end is None or end <= start:
            continue
        start = max(start, start_bound)
        end = min(end, end_bound)
        if end <= start:
            continue
        lap: dict[str, Any] = {
            "kind": "lap",
            "start_time": start.isoformat(),
            "elapsed_seconds": round((end - start).total_seconds(), 2),
        }
        distance = _number(entry.get("distanceM"))
        if distance is not None and distance >= 0:
            lap["distance_meters"] = round(distance, 2)
        out.append((start, lap))
    if not out:
        return None
    out.sort(key=lambda x: x[0])
    return [{**lap, "index": i} for i, (_, lap) in enumerate(out[:MAX_LAPS])]


def pause_seconds_from_sdk_workout(
    segments: list[dict[str, Any]] | None,
    workout_start: datetime,
    workout_end: datetime,
) -> float:
    """Seconds the workout was paused: the Health Connect pause segments inside it.

    Overlapping pauses count once.
    """
    if not segments:
        return 0.0
    lo = workout_start if workout_start.tzinfo else workout_start.replace(tzinfo=timezone.utc)
    hi = workout_end if workout_end.tzinfo else workout_end.replace(tzinfo=timezone.utc)
    spans: list[tuple[datetime, datetime]] = []
    for seg in segments:
        if not isinstance(seg, dict) or str(seg.get("type", "")).lower() not in PAUSE_SEGMENT_TYPES:
            continue
        start = _instant(seg.get("startDate"))
        end = _instant(seg.get("endDate"))
        if start is None or end is None or end <= start:
            continue
        spans.append((max(start, lo), min(end, hi)))
    spans = sorted((a, b) for a, b in spans if b > a)
    total = 0.0
    current: tuple[datetime, datetime] | None = None
    for a, b in spans:
        if current is None or a > current[1]:
            if current is not None:
                total += _clip(current[0], current[1], lo, hi)
            current = (a, b)
        else:
            current = (current[0], max(current[1], b))
    if current is not None:
        total += _clip(current[0], current[1], lo, hi)
    return total


def moving_seconds_from_sdk_workout(
    segments: list[dict[str, Any]] | None,
    workout_start: datetime,
    workout_end: datetime,
) -> int | None:
    """Wall clock minus the pauses, in whole seconds. ``None`` without pauses."""
    paused = pause_seconds_from_sdk_workout(segments, workout_start, workout_end)
    if paused <= 0:
        return None
    wall = (workout_end - workout_start).total_seconds()
    moving = int(round(wall - paused))
    return moving if moving > 0 else None
