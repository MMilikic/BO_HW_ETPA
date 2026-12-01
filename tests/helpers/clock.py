"""A fake clock for the tests, and where its wall clock and monotonic clock start."""

from protocol.types import Nanos

# Two different numbers, so that a reading from the wrong clock shows.
WALL_CLOCK_START_NS: Nanos = 1_000_000
MONOTONIC_START_NS: Nanos = 2_000


class FakeClock:
    """A wall clock and a monotonic clock that move only when the test says so."""

    def __init__(self, *, monotonic_start_ns: Nanos = MONOTONIC_START_NS) -> None:
        self._wall_clock_ns = WALL_CLOCK_START_NS
        self._monotonic_ns = monotonic_start_ns

    def wall_clock_ns(self) -> int:
        return self._wall_clock_ns

    def monotonic_ns(self) -> int:
        return self._monotonic_ns

    def advance(self, elapsed_ns: int) -> None:
        self._wall_clock_ns += elapsed_ns
        self._monotonic_ns += elapsed_ns

    def step_wall_clock(self, step_ns: int) -> None:
        """Move the wall clock alone, back for a negative `step_ns`, as a time server's
        correction can."""
        self._wall_clock_ns += step_ns
