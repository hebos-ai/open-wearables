"""Hebos M4 + M6 (2026-12-17): laps, pauses and Apple's workout effort of SDK workouts.

Pure helpers only (no database): ``workout_laps`` and ``workout_extras``.
"""

from datetime import datetime, timedelta, timezone

from app.services.apple.healthkit.workout_laps import (
    laps_from_sdk_workout,
    moving_seconds_from_sdk_workout,
    pause_seconds_from_sdk_workout,
)
from app.services.workout_extras import laps_from_segments, pick_effort

START = datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc)
END = START + timedelta(minutes=60)


def _iso(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).isoformat()


class TestLapsFromHealthKit:
    def test_segments_win_over_laps_and_markers_are_dropped(self) -> None:
        laps = [
            {"type": "lap", "startDate": _iso(0), "endDate": _iso(1), "duration": 60},
            {"type": "marker", "startDate": _iso(5), "endDate": _iso(5)},
            {"type": "segment", "startDate": _iso(30), "endDate": _iso(60), "duration": 1800},
            {"type": "segment", "startDate": _iso(0), "endDate": _iso(30), "duration": 1800},
        ]
        out = laps_from_sdk_workout(laps, START, END)
        assert out == [
            {"kind": "lap", "start_time": _iso(0), "elapsed_seconds": 1800.0, "index": 0},
            {"kind": "lap", "start_time": _iso(30), "elapsed_seconds": 1800.0, "index": 1},
        ]

    def test_only_laps_with_their_distance(self) -> None:
        laps = [
            {"type": "lap", "startDate": _iso(0), "endDate": _iso(2), "distanceM": 50},
            {"type": "lap", "startDate": _iso(2), "endDate": _iso(4), "distanceM": 50.0},
        ]
        out = laps_from_sdk_workout(laps, START, END)
        assert out is not None
        assert [x["distance_meters"] for x in out] == [50.0, 50.0]
        assert [x["index"] for x in out] == [0, 1]

    def test_only_markers_is_no_laps(self) -> None:
        assert laps_from_sdk_workout([{"type": "marker", "startDate": _iso(1), "endDate": _iso(1)}], START, END) is None
        assert laps_from_sdk_workout(None, START, END) is None
        assert laps_from_sdk_workout([], START, END) is None


class TestLapsFromHealthConnect:
    def test_untyped_laps_are_laps_cut_to_the_workout(self) -> None:
        laps = [
            {"startDate": _iso(-5), "endDate": _iso(10), "distanceM": 2000},
            {"startDate": _iso(10), "endDate": _iso(20), "distanceM": None},
            {"startDate": _iso(20), "endDate": _iso(20)},  # no time: not a lap
            {"startDate": "no", "endDate": _iso(25)},
        ]
        out = laps_from_sdk_workout(laps, START, END)
        assert out == [
            {"kind": "lap", "start_time": _iso(0), "elapsed_seconds": 600.0, "distance_meters": 2000.0, "index": 0},
            {"kind": "lap", "start_time": _iso(10), "elapsed_seconds": 600.0, "index": 1},
        ]


class TestPauses:
    def test_pause_segments_come_off_the_wall_clock(self) -> None:
        segments = [
            {"type": "running", "startDate": _iso(0), "endDate": _iso(20)},
            {"type": "other_39", "startDate": _iso(20), "endDate": _iso(30)},
            {"type": "pause", "startDate": _iso(25), "endDate": _iso(35)},  # overlaps: counts once
            {"type": "rest", "startDate": _iso(40), "endDate": _iso(45)},  # a rest is not a pause
        ]
        assert pause_seconds_from_sdk_workout(segments, START, END) == 900.0
        assert moving_seconds_from_sdk_workout(segments, START, END) == 2700

    def test_without_pauses_there_is_nothing_to_take_away(self) -> None:
        assert moving_seconds_from_sdk_workout(None, START, END) is None
        running = [{"type": "running", "startDate": _iso(0), "endDate": _iso(60)}]
        assert moving_seconds_from_sdk_workout(running, START, END) is None

    def test_a_pause_outside_the_workout_is_cut(self) -> None:
        segments = [{"type": "other_39", "startDate": _iso(55), "endDate": _iso(70)}]
        assert pause_seconds_from_sdk_workout(segments, START, END) == 300.0


class TestLapsFromSegments:
    def test_only_laps_in_order(self) -> None:
        segments = [
            {"kind": "split", "index": 0, "elapsed_seconds": 10},
            {"kind": "lap", "index": 1, "elapsed_seconds": 20},
            {"kind": "lap", "index": 0, "elapsed_seconds": 30},
        ]
        assert [s["elapsed_seconds"] for s in laps_from_segments(segments) or []] == [30, 20]
        assert laps_from_segments(None) is None
        assert laps_from_segments([{"kind": "split"}]) is None


class TestPickEffort:
    def test_the_sample_closest_to_the_start_within_the_margin(self) -> None:
        samples = [
            (START + timedelta(hours=3), 9.0),  # another workout
            (START + timedelta(seconds=30), 6.0),
            (START, 5.0),
        ]
        assert pick_effort(samples, START, END) == 5.0

    def test_nothing_near_or_out_of_scale(self) -> None:
        assert pick_effort([(START - timedelta(hours=1), 5.0)], START, END) is None
        assert pick_effort([(START, 0.0), (START, 11.0)], START, END) is None
        assert pick_effort([], START, END) is None

    def test_naive_instants_are_utc(self) -> None:
        assert pick_effort([(START.replace(tzinfo=None), 7.25)], START, END) == 7.2
