from pydantic import BaseModel, ConfigDict, Field
from typing import Any

from src.constants.workflow import Decision, RunStatus


class RunCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=2, max_length=140)
    dataset_id: int = Field(gt=0)
    settings: dict[str, Any] = Field(default_factory=dict, max_length=20)


class RunInfo(BaseModel):
    id: int
    label: str
    dataset_id: int
    created_at: str
    status: RunStatus
    settings: dict
    decision: str | None
    signed_run_id: int | None = None


class ReviewCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    decision: Decision
    note: str = Field(min_length=4, max_length=1000)


class ReviewInfo(ReviewCreate):
    run_id: int
    created_at: str


class CorrectionInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    batch_id: str = Field(min_length=1, max_length=64)
    estimated_dry_min: int | None = Field(default=None, ge=1, le=1440)
    wetness_pct: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


class RevisionCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    corrections: list[CorrectionInput] = Field(min_length=1, max_length=512)
    now_min: int = Field(default=0, ge=0, le=10080)
    hung_batch_ids: list[str] = Field(default_factory=list, max_length=512)
