"""The status line of the full-screen programs: one line of short parts saying what
the program is connected to and how recently it heard from it.

Nothing here holds state or reads a clock: the program passes the parts and the time.
"""

from collections.abc import Sequence

from protocol.types import Nanos

# Short enough that the seconds on the status line count up smoothly.
REDRAW_INTERVAL_MS = 100

_STATUS_SEPARATOR = "  "
_NANOSECONDS_PER_TENTH_OF_A_SECOND = 100_000_000


def cropped_status_line(parts: Sequence[str], *, width: int) -> str:
    """As many of `parts` as fit in `width`, in order, two spaces apart.

    The line is cropped between parts, never inside one: a part that does not fit is
    left out whole, with every part after it, because a number cut short reads as a
    different number. So the most useful part goes first. The first is always kept,
    however long.
    """
    status_line = parts[0]
    for part in parts[1:]:
        longer_status_line = f"{status_line}{_STATUS_SEPARATOR}{part}"
        if len(longer_status_line) > width:
            break
        status_line = longer_status_line
    return status_line


def format_seconds_since(*, then_monotonic_ns: Nanos, now_monotonic_ns: Nanos) -> str:
    """Seconds with one decimal, cut rather than rounded, so they count up evenly:
    "2.3s ago" from 2.39 seconds."""
    elapsed_ns = now_monotonic_ns - then_monotonic_ns
    elapsed_tenths_of_a_second = elapsed_ns // _NANOSECONDS_PER_TENTH_OF_A_SECOND
    return f"{elapsed_tenths_of_a_second // 10}.{elapsed_tenths_of_a_second % 10}s ago"
