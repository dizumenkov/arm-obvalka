"""Common model: unknown properties remain unknown, never synthetic zeroes."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Literal, Mapping

# Minor subsecond differences between the gateway and ARM wall clocks must not
# turn a fresh reading into a hard failure. Larger skew is unsafe for freshness.
MAX_FUTURE_CLOCK_SKEW_SECONDS = 0.5


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze(v) for v in value)
    return value


@dataclass(frozen=True)
class ReadingPolicy:
    max_age: float = 2.0
    require_stable: bool = True
    units_verified: bool = False
    allow_unknown_overload: bool = False
    require_sample_time: bool = False


@dataclass(frozen=True)
class ScaleReading:
    scale_id: str
    manufacturer: str
    source: str
    weight_kg: Decimal | None
    weight_kind: Literal["net", "gross", "indicated", "unknown"]
    division_g: Decimal | None
    stable: bool | None
    online: bool
    transport_connected: bool
    overload: bool | None
    observed_at: datetime | None
    received_at: datetime
    sampled_at: datetime | None
    sample_time_known: bool
    freshness: Literal["current", "stale", "unknown"]
    error_code: str | None = None
    error_message: str | None = None
    raw: Mapping | None = None

    def __post_init__(self):
        for value in (self.received_at, self.observed_at, self.sampled_at):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError("timezone-aware timestamps required")
        if self.sample_time_known != (self.sampled_at is not None):
            raise ValueError("inconsistent physical measurement time")
        for value in (self.weight_kg, self.division_g):
            if value is not None and (not isinstance(value, Decimal) or not value.is_finite()):
                raise ValueError("finite Decimal required")
        if self.division_g is not None and self.division_g <= 0:
            raise ValueError("positive division required")
        if not self.online or self.error_code or self.overload is True:
            object.__setattr__(self, "weight_kg", None)
            object.__setattr__(self, "division_g", None)
            object.__setattr__(self, "stable", None)
        if self.raw is not None:
            object.__setattr__(self, "raw", _freeze(self.raw))

    def is_usable(self, policy: ReadingPolicy, *, observation_age: float | None,
                  sample_age: float | None = None) -> bool:
        """Ages must be established by the runtime, not by arrival of a JSON message."""
        if not (self.online and self.transport_connected and not self.error_code
                and self.weight_kg is not None and self.freshness == "current"
                and self.observed_at is not None and policy.units_verified
                and observation_age is not None and 0 <= observation_age <= policy.max_age):
            return False
        if policy.require_stable and self.stable is not True:
            return False
        if self.overload is True or (self.overload is None and not policy.allow_unknown_overload):
            return False
        if policy.require_sample_time and not (self.sample_time_known and sample_age is not None
                                               and 0 <= sample_age <= policy.max_age):
            return False
        return True
