from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

DISCORD_EPOCH_MS = 1420070400000


def tz_from_offset(hours: int = 8) -> timezone:
    return timezone(timedelta(hours=hours))


def datetime_to_snowflake(dt: datetime, tz_offset: int = 8) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz_from_offset(tz_offset))
    ms = int(dt.astimezone(timezone.utc).timestamp() * 1000)
    delta = max(0, ms - DISCORD_EPOCH_MS)
    return str(delta << 22)


def snowflake_to_datetime(snowflake: str | int, tz_offset: int = 8) -> datetime:
    sf_int = int(snowflake)
    ms = (sf_int >> 22) + DISCORD_EPOCH_MS
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone(
        tz_from_offset(tz_offset)
    )


def parse_timestamp_iso(ts: str, tz_offset: int = 8) -> datetime:
    cleaned = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz_from_offset(tz_offset))


def parse_date_bound(
    value: str | None,
    *,
    is_end: bool = False,
    tz_offset: int = 8,
) -> tuple[datetime | None, str | None]:
    """Parse date/time/relative/snowflake string into (datetime_local, snowflake_str).

    Supported formats:
      - Snowflake string (17-20 digits)
      - Relative shorthand: '7d', '30d', '90d', '24h'
      - YYYY-MM-DD (mapped to 00:00:00 or 23:59:59.999 in local tz)
      - ISO-8601 datetime string
    """
    if not value or not value.strip():
        return None, None
    s = value.strip()
    tz = tz_from_offset(tz_offset)

    # Raw snowflake
    if re.fullmatch(r"\d{17,20}", s):
        return snowflake_to_datetime(s, tz_offset), s

    # Relative shorthand like 30d / 7d / 12h
    rel = re.fullmatch(r"(\d+)\s*([dhDH])", s)
    if rel:
        amount = int(rel.group(1))
        unit = rel.group(2).lower()
        now = datetime.now(tz)
        dt = now - (timedelta(days=amount) if unit == "d" else timedelta(hours=amount))
        return dt, datetime_to_snowflake(dt, tz_offset)

    # YYYY-MM-DD
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        y, m, d = (int(x) for x in s.split("-"))
        if is_end:
            dt = datetime(y, m, d, 23, 59, 59, 999000, tzinfo=tz)
        else:
            dt = datetime(y, m, d, 0, 0, 0, 0, tzinfo=tz)
        return dt, datetime_to_snowflake(dt, tz_offset)

    # ISO-8601 fallback
    cleaned = s.replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    else:
        dt = dt.astimezone(tz)
    return dt, datetime_to_snowflake(dt, tz_offset)


def format_local_ts(ts: str, tz_offset: int = 8) -> str:
    try:
        dt = parse_timestamp_iso(ts, tz_offset)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ts
