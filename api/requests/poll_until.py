"""Pure data schema and terminal-state predicate evaluator for ``poll_until``.

Kept free of FastAPI and DB imports so requests, fixtures, and the run
engine all share the same strict validation and predicate semantics.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from api.shared.jsonpath import is_valid_json_path

POLL_TIMEOUT_MS_MIN = 100
POLL_TIMEOUT_MS_MAX = 3_600_000  # 60 minutes (supports 5-20 min Device Farm runs)
POLL_TIMEOUT_MS_DEFAULT = 1_200_000  # 20 minutes

POLL_INTERVAL_MS_MIN = 10
POLL_INTERVAL_MS_MAX = 300_000  # 5 minutes
POLL_INTERVAL_MS_DEFAULT = 5_000  # 5 seconds
POLL_MAX_INTERVAL_MS_DEFAULT = 30_000  # 30 seconds

POLL_BACKOFF_MIN = 1.0
POLL_BACKOFF_MAX = 10.0
POLL_BACKOFF_DEFAULT = 1.5

POLL_MAX_POLLS_MIN = 1
POLL_MAX_POLLS_MAX = 2_000

PollScalar = StrictStr | StrictInt | StrictFloat | StrictBool


def _validate_scalars(values: list[PollScalar] | None) -> list[PollScalar] | None:
    if values is None:
        return None
    for v in values:
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            raise ValueError("poll_until predicate values must be finite numbers")
    return values


def _scalar_matches(observed: Any, candidates: list[PollScalar]) -> bool:
    """Strict scalar equality that never treats bool as int (True != 1)."""
    obs_is_bool = isinstance(observed, bool)
    for item in candidates:
        if obs_is_bool != isinstance(item, bool):
            continue
        if observed == item:
            return True
    return False


class PollUntilConfig(BaseModel):
    """Async polling policy for a request step.

    Exactly one terminal-state predicate must be set:
      - ``terminal_values``: stop when ``path`` resolves to one of these scalars.
      - ``pending_values``: stop when ``path`` resolves and is NOT in these scalars.
      - ``exists``: when ``True``, stop when ``path`` resolves to a non-null value.
    """

    model_config = ConfigDict(extra="forbid")

    path: StrictStr = Field(..., min_length=1, max_length=500)
    terminal_values: list[PollScalar] | None = Field(
        default=None, min_length=1, max_length=32
    )
    pending_values: list[PollScalar] | None = Field(
        default=None, min_length=1, max_length=32
    )
    exists: StrictBool | None = None
    timeout_ms: StrictInt = Field(
        default=POLL_TIMEOUT_MS_DEFAULT,
        ge=POLL_TIMEOUT_MS_MIN,
        le=POLL_TIMEOUT_MS_MAX,
    )
    interval_ms: StrictInt = Field(
        default=POLL_INTERVAL_MS_DEFAULT,
        ge=POLL_INTERVAL_MS_MIN,
        le=POLL_INTERVAL_MS_MAX,
    )
    max_interval_ms: StrictInt | None = Field(
        default=None,
        ge=POLL_INTERVAL_MS_MIN,
        le=POLL_INTERVAL_MS_MAX,
    )
    backoff_factor: StrictFloat | StrictInt = Field(
        default=POLL_BACKOFF_DEFAULT,
        ge=POLL_BACKOFF_MIN,
        le=POLL_BACKOFF_MAX,
        allow_inf_nan=False,
    )
    max_polls: StrictInt | None = Field(
        default=None,
        ge=POLL_MAX_POLLS_MIN,
        le=POLL_MAX_POLLS_MAX,
    )

    @field_validator("path")
    @classmethod
    def _check_path(cls, v: str) -> str:
        if not is_valid_json_path(v):
            raise ValueError(f"poll_until.path does not match JSONPath-lite grammar: {v!r}")
        return v

    @field_validator("terminal_values", "pending_values")
    @classmethod
    def _check_finite_scalars(cls, v: list[PollScalar] | None) -> list[PollScalar] | None:
        return _validate_scalars(v)

    @model_validator(mode="after")
    def _check_predicate_and_intervals(self) -> PollUntilConfig:
        if self.exists is False:
            raise ValueError("poll_until.exists must be true when specified")
        modes = sum(
            (
                self.terminal_values is not None,
                self.pending_values is not None,
                self.exists is True,
            )
        )
        if modes != 1:
            raise ValueError(
                "poll_until requires exactly one predicate: "
                "terminal_values, pending_values, or exists=true"
            )
        if self.max_interval_ms is not None and self.max_interval_ms < self.interval_ms:
            raise ValueError("poll_until.max_interval_ms must be >= interval_ms")
        return self

    def effective_max_interval_ms(self) -> int:
        if self.max_interval_ms is not None:
            return self.max_interval_ms
        return max(self.interval_ms, POLL_MAX_INTERVAL_MS_DEFAULT)

    def delay_seconds_for_poll(self, poll_number: int) -> float:
        """Backoff delay (seconds) after ``poll_number`` (1-indexed)."""
        raw_ms = self.interval_ms * (float(self.backoff_factor) ** max(0, poll_number - 1))
        capped_ms = min(float(self.effective_max_interval_ms()), raw_ms)
        return capped_ms / 1000.0

    def is_terminal(self, observed: Any, *, missing_sentinel: Any) -> bool:
        """Return True iff ``observed`` satisfies the configured terminal predicate."""
        if observed is missing_sentinel:
            return False
        if self.terminal_values is not None:
            return _scalar_matches(observed, self.terminal_values)
        if self.pending_values is not None:
            return not _scalar_matches(observed, self.pending_values)
        # exists is True: stop once path resolves to any non-null value.
        return observed is not None
