"""Time helpers. Clients and staff live in India, so "today" and month ends are IST.

Windows has no tz database by default, so IST is a fixed offset (India has no DST).
"""

from datetime import UTC, date, datetime, timedelta, timezone

IST_OFFSET = timedelta(hours=5, minutes=30)
IST = timezone(IST_OFFSET)


def now_utc() -> datetime:
    return datetime.now(UTC)


def today_ist() -> date:
    return datetime.now(IST).date()
