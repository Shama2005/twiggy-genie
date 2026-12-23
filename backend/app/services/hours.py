"""Restaurant opening-hours and real-time IST availability evaluation."""

import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
_OPEN_HOURS_PATTERN = re.compile(r"^(?P<sh>[01]\d|2[0-3]):(?P<sm>[0-5]\d)-(?P<eh>[01]\d|2[0-3]):(?P<em>[0-5]\d)$")


@dataclass(frozen=True)
class AvailabilityResult:
    """Result of checking whether a restaurant can accept orders right now."""

    is_open_flag: bool
    within_open_hours: bool
    is_available_now: bool
    reason: str
    checked_at_ist: datetime


def now_ist() -> datetime:
    """Return the current timezone-aware timestamp in Asia/Kolkata (IST)."""
    return datetime.now(IST)


def _to_ist(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware to evaluate IST opening hours safely.")
    return moment.astimezone(IST)


def parse_open_hours(open_hours: str) -> tuple[int, int]:
    """Parse 'HH:MM-HH:MM' into (start_minute_of_day, end_minute_of_day).

    Raises ValueError on malformed strings or out-of-range clock values.
    """
    if not isinstance(open_hours, str):
        raise ValueError(f"open_hours must be a string, got {type(open_hours).__name__}")
    match = _OPEN_HOURS_PATTERN.match(open_hours.strip())
    if not match:
        raise ValueError(f"Invalid open_hours format: {open_hours!r} (expected 'HH:MM-HH:MM')")

    start_min = int(match.group("sh")) * 60 + int(match.group("sm"))
    end_min = int(match.group("eh")) * 60 + int(match.group("em"))
    # Only '00:00-00:00' unambiguously denotes 24-hour service; reject other equal pairs.
    if start_min == end_min and start_min != 0:
        raise ValueError(
            f"Invalid open_hours range: {open_hours!r} (equal non-midnight times are ambiguous; "
            "use '00:00-00:00' for 24-hour service)"
        )
    return start_min, end_min


def is_within_open_hours(open_hours: str, *, at_time: datetime | None = None) -> bool:
    """Return True if `at_time` (converted to IST) falls within `[open, close)`.

    Handles:
    - Normal daytime windows (e.g., '10:00-23:00'): open <= now < close.
    - Overnight windows (e.g., '18:00-02:00'): now >= open OR now < close.
    - Full-day windows ('00:00-00:00'): always open.
    - Other equal start/end pairs (e.g., '12:00-12:00'): rejected as ambiguous ValueError.
    """
    start_min, end_min = parse_open_hours(open_hours)
    checked = _to_ist(at_time) if at_time is not None else now_ist()
    current_min = checked.hour * 60 + checked.minute

    if start_min == end_min:
        return True
    if start_min < end_min:
        return start_min <= current_min < end_min
    # Overnight wraparound (e.g., 18:00-02:00 crosses midnight).
    return current_min >= start_min or current_min < end_min


def check_restaurant_availability(
    *,
    is_open: bool,
    open_hours: str,
    at_time: datetime | None = None,
) -> AvailabilityResult:
    """Evaluate ordering availability combining `is_open` flag and IST `open_hours`.

    `is_open=False` always overrides the schedule (manual store closure).
    """
    checked = _to_ist(at_time) if at_time is not None else now_ist()
    within_hours = is_within_open_hours(open_hours, at_time=checked)

    if not is_open:
        return AvailabilityResult(
            is_open_flag=False,
            within_open_hours=within_hours,
            is_available_now=False,
            reason="restaurant_marked_closed",
            checked_at_ist=checked,
        )

    if not within_hours:
        return AvailabilityResult(
            is_open_flag=True,
            within_open_hours=False,
            is_available_now=False,
            reason="outside_open_hours",
            checked_at_ist=checked,
        )

    return AvailabilityResult(
        is_open_flag=True,
        within_open_hours=True,
        is_available_now=True,
        reason="open",
        checked_at_ist=checked,
    )
