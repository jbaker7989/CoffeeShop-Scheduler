"""Evaluate certified-supervisor coverage from trusted operating and presence intervals."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

RULE_ID = "NYC-FPC-COVERAGE"
METRIC = "supervising_certified_staff_on_site"
LEGACY_COVERAGE_RULE = "COV-FPC"


def supervision_rule_minimum(metric, operator, unit, enforcement, value) -> Decimal | None:
    """Return the supported headcount threshold for exact supervision."""
    if (metric, operator, unit, enforcement) != (METRIC, ">=", "HEADCOUNT", "HARD"):
        return None
    if (not isinstance(value, Decimal) or not value.is_finite() or not 1 <= value <= 2**31 - 1
            or value != value.to_integral_value()):
        return None
    return value


@dataclass(frozen=True)
class Interval:
    """A nonempty half-open span on the UTC timeline."""

    start: datetime
    end: datetime

    def __post_init__(self):
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError("Supervision intervals require timezone-aware endpoints.")
        start, end = self.start.astimezone(UTC), self.end.astimezone(UTC)
        if end <= start:
            raise ValueError("Supervision intervals require a later end.")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)


@dataclass(frozen=True)
class SupervisorPresence:
    """Presence already scoped to valid credentials, authority and actual available time."""

    employee_id: int
    interval: Interval


@dataclass(frozen=True)
class Supervision:
    """Facts from a trusted producer for all applicable operations of one store."""

    tenant_id: str
    location_id: int
    window: Interval
    operating: tuple[Interval, ...]
    presence: tuple[SupervisorPresence, ...]

    def __post_init__(self):
        if any(span.start < self.window.start or span.end > self.window.end for span in self.operating):
            raise ValueError("Operating intervals must lie inside the supervision evidence window.")

    def covers(self, tenant_id: str, location_id: int, start: datetime, end: datetime) -> bool:
        return (
            self.tenant_id == tenant_id and self.location_id == location_id
            and self.window.start <= start.astimezone(UTC) < end.astimezone(UTC) <= self.window.end
        )

    def first_gap(self, minimum: int) -> Interval | None:
        return next((segment for segment, count in self.coverage_segments() if count < minimum), None)

    def coverage_segments(self):
        """Yield operating intervals paired with the distinct on-duty headcount."""
        for window in sorted(self.operating, key=lambda interval: interval.start):
            changes = defaultdict(Counter)
            changes[window.start]
            changes[window.end]
            for witness in self.presence:
                start = max(witness.interval.start, window.start)
                end = min(witness.interval.end, window.end)
                if start < end:
                    changes[start][witness.employee_id] += 1
                    changes[end][witness.employee_id] -= 1

            active = Counter()
            boundaries = sorted(changes)
            for start, end in zip(boundaries, boundaries[1:], strict=False):
                for employee_id, change in changes[start].items():
                    active[employee_id] += change
                    if not active[employee_id]:
                        del active[employee_id]
                yield Interval(start, end), len(active)
