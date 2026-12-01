"""The loop every program runs: wait for the network or the keyboard, act, draw.

One thread. Each cycle waits, for at most its timeout, until a socket has something to
read or a key is pressed. It then hands each source that is ready to the program, and
last gives the program the time, so that it can redraw.
The program does the rest by calling its models, which return what happened:
nothing here or in them calls back into a model, so nothing is ever re-entered.

The loop reads the monotonic clock it is given, and nothing else does: a program that
needs the time anywhere but at the end of a cycle, to build its connection or to stamp
what just arrived, asks the loop for it.

Simplified: one thread, which sleeps in `select` for up to a cycle's timeout. A real
low-latency client busy-polls: it never sleeps, but spins on its sockets on a core of
its own, so that nothing it receives waits for a thread to wake.
"""

import selectors
from collections.abc import Callable

from protocol.types import Nanos

_ONE_SECOND_MS = 1_000


class Loop:
    """Waits on file descriptors: sockets, and the keyboard or stdin."""

    def __init__(
        self, *, monotonic_ns: Callable[[], Nanos], cycle_timeout_ms: int
    ) -> None:
        self._monotonic_ns = monotonic_ns
        self._cycle_timeout_ms = cycle_timeout_ms
        # Not DefaultSelector: on Linux that is epoll, which refuses a regular file, and
        # `order_prompt < script.txt` hands the program one as its stdin. select takes
        # any file descriptor, and a file is always ready to read.
        self._selector = selectors.SelectSelector()
        self._is_running = False

    def watch(self, file_descriptor: int, on_readable: Callable[[], None]) -> None:
        """Call `on_readable` in each cycle in which `file_descriptor` has something to
        read."""
        self._selector.register(file_descriptor, selectors.EVENT_READ, on_readable)

    def unwatch(self, file_descriptor: int) -> None:
        self._selector.unregister(file_descriptor)

    def run(self, on_cycle: Callable[[Nanos], None] | None = None) -> None:
        """Run cycle after cycle until `stop` or Ctrl-C. At the end of each cycle, call
        `on_cycle`, if given, with the time.

        With nothing watched, each cycle only waits out its timeout: a program with
        nothing left to do runs it to wait for Ctrl-C."""
        cycle_timeout_seconds = self._cycle_timeout_ms / _ONE_SECOND_MS
        self._is_running = True
        try:
            while self._is_running:
                for ready_key, _ in self._selector.select(cycle_timeout_seconds):
                    # An earlier callback in this cycle may have unwatched it, or
                    # watched another source under the same number.
                    key_watched_now = self._selector.get_map().get(ready_key.fd)
                    if key_watched_now is not None:
                        key_watched_now.data()
                if on_cycle is not None:
                    on_cycle(self._monotonic_ns())
        except KeyboardInterrupt:
            # Ctrl-C is how every program ends. Returning, rather than letting it
            # through, lets the program restore the terminal and close its sockets.
            return

    def now_monotonic_ns(self) -> Nanos:
        return self._monotonic_ns()

    def stop(self) -> None:
        """End `run` after the cycle it is in."""
        self._is_running = False
