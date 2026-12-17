from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.model_crud.activities import SleepStage
from app.schemas.utils import SourceMetadata

from .data_point_responses import TimeSeriesSample
from .summaries import SleepStagesSummary


class Workout(BaseModel):
    id: UUID
    type: str  # Should be WorkoutType enum ideally
    name: str | None = Field(None, example="Morning Run")
    start_time: datetime
    end_time: datetime
    zone_offset: str | None = None
    duration_seconds: int | None = None
    source: SourceMetadata
    calories_kcal: float | None = None
    distance_meters: float | None = None
    avg_heart_rate_bpm: int | None = None
    max_heart_rate_bpm: int | None = None
    avg_pace_sec_per_km: int | float | None = None
    elevation_gain_meters: float | None = None
    avg_power_watts: float | None = Field(None, description="Average power in watts (cycling power meter)")
    max_power_watts: float | None = Field(None, description="Maximum power in watts")
    avg_speed_mps: float | None = Field(None, description="Average speed in metres per second")
    max_speed_mps: float | None = Field(None, description="Maximum speed in metres per second")
    avg_cadence: float | None = Field(
        None, description="Average cadence as reported by the provider (rpm for cycling, spm for running)"
    )
    laps: list[dict[str, Any]] | None = Field(
        None,
        description=(
            "The workout's laps, in order: ``index``, ``start_time``, ``elapsed_seconds`` and, when known,"
            " ``distance_meters``, ``avg_heart_rate``, ``max_heart_rate``, ``avg_speed``, ``avg_power``,"
            " ``avg_cadence``"
        ),
    )
    workout_effort_score: float | None = Field(
        None, description="Effort the athlete rated on the watch (Apple, iOS 18+), 1-10"
    )
    estimated_workout_effort_score: float | None = Field(
        None, description="Effort Apple estimated for the workout (iOS 18+), 1-10"
    )


class WorkoutDetailed(Workout):
    heart_rate_samples: list[TimeSeriesSample] | None = None


class WorkoutStream(BaseModel):
    """Samples of one workout on a regular grid: ``t[i]`` seconds from the start.

    A column is ``None`` when the workout has no value for it at all; inside a
    column, ``None`` is a grid slot with no measurement (never interpolated).
    """

    workout_id: UUID
    provider: str
    start_time: datetime
    sample_rate_sec: float = Field(..., description="Seconds between two grid slots")
    t: list[float]
    heart_rate: list[float | None] | None = None
    power: list[float | None] | None = Field(None, description="Watts")
    speed: list[float | None] | None = Field(None, description="Metres per second")
    cadence: list[float | None] | None = None
    elevation: list[float | None] | None = Field(None, description="Metres")
    latitude: list[float | None] | None = None
    longitude: list[float | None] | None = None
    distance: list[float | None] | None = Field(None, description="Cumulative metres")
    temperature: list[float | None] | None = Field(None, description="Celsius")


class Macros(BaseModel):
    protein_g: float | None = None
    carbohydrates_g: float | None = None
    fat_g: float | None = None
    fiber_g: float | None = None


class Meal(BaseModel):
    id: UUID
    timestamp: datetime
    meal_type: Literal["breakfast", "lunch", "dinner", "snack"] | None = None
    name: str | None = None
    source: SourceMetadata
    calories_kcal: float | None = None
    macros: Macros | None = None
    water_ml: float | None = None


class Measurement(BaseModel):
    id: UUID
    type: Literal["weight", "blood_pressure", "body_composition", "temperature", "blood_glucose"]
    timestamp: datetime
    source: SourceMetadata
    values: dict[str, float | str] = Field(..., description="Measurement-specific values", example={"weight_kg": 72.5})


class SleepSession(BaseModel):
    id: UUID
    start_time: datetime
    end_time: datetime
    zone_offset: str | None = None
    source: SourceMetadata
    duration_seconds: int
    sleep_duration_seconds: int | None = None
    efficiency_percent: float | None = None
    stages: SleepStagesSummary | None = None
    sleep_stage_intervals: list[SleepStage] | None = None
    is_nap: bool = False


class MenstrualCycleRecord(BaseModel):
    id: UUID
    start_time: datetime
    end_time: datetime
    zone_offset: str | None = None
    source: SourceMetadata
    current_phase: int | None = None
    current_phase_type: str | None = None
    day_in_cycle: int | None = None
    cycle_length: int | None = None
    predicted_cycle_length: int | None = None
    is_predicted_cycle: bool | None = None
    period_length: int | None = None
    length_of_current_phase: int | None = None
    days_until_next_phase: int | None = None
    fertile_window_start: int | None = None
    length_of_fertile_window: int | None = None
    last_updated_at: datetime | None = None
    has_specified_cycle_length: bool | None = None
    has_specified_period_length: bool | None = None
    pregnancy_snapshot: list[dict] | None = None
    daily_flow: list[dict] | None = None
