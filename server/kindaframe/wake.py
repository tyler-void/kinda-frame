"""Timed refresh while the Kindle sleeps: when should it wake next?

Each frame response carries `X-Frame-Wake`: seconds from *now* until each of the next few
configured wake times (in the server's time zone), e.g. "21000,64200,107400". The plugin turns
them into its own clock's epochs on receipt, so the Kindle's clock and time zone don't matter,
and it keeps enough of them to carry on for a few days if later fetches fail. "none" = off.
"""

from __future__ import annotations

from datetime import datetime, timedelta

AHEAD = 6  # three days at two wakes a day


def next_wakes(minutes: tuple[int, ...], now: datetime, count: int = AHEAD) -> list[int]:
    """Seconds from `now` (aware) to the next `count` wake times; [] when none are configured."""
    if not minutes:
        return []
    out = []
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    while len(out) < count:
        for m in sorted(minutes):
            at = day + timedelta(minutes=m)  # wall-clock time in the zone
            # Compare real instants: subtracting two datetimes that share a tzinfo ignores DST shifts.
            s = int(at.timestamp() - now.timestamp())
            if s > 0 and len(out) < count:
                out.append(s)
        day += timedelta(days=1)
    return out


def header(minutes: tuple[int, ...], now: datetime) -> str:
    return ",".join(str(s) for s in next_wakes(minutes, now)) or "none"
