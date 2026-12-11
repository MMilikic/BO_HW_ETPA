"""Print the snapshot channel: every message on it, one line each, and each complete
snapshot as a ladder.

This shows the snapshot channel alone: each message heard, every gap, every overtaken or
duplicate message, every datagram that does not decode, each snapshot that arrived
incomplete, and each complete one as a line and its ladder.

Joined to this channel only, the listener has nothing to judge a snapshot against, so
it reports each complete one as not taken. Those lines are left out here: they are
about a book this program does not keep. `print_feed` shows the resync.

A venue that sends no snapshots gets the startup line and nothing more. Nothing on the
wire says how often snapshots come, so their absence cannot be timed.

Simplified: a real venue's snapshot channel cycles through its instruments, a snapshot
of each in turn, and a listener picks out the ones it trades. This venue has one book,
so every snapshot is of it.
"""

import argparse
import sys
import time
from collections.abc import Sequence

from exchange.config import Config
from protocol.types import Nanos, Price
from tools.library.feed_listener import (
    FeedEvent,
    FeedListener,
    Gap,
    Heard,
    OvertakenOrDuplicate,
    SnapshotComplete,
    SnapshotIncomplete,
    Undecodable,
)
from tools.library.loop import Loop
from tools.library.rendering import render_feed_event, render_ladder
from tools.library.transport import FeedChannelSocket, feed_interface
from tools.library.venue_config import load_venue_config

_CYCLE_TIMEOUT_MS = 1_000


def parse_arguments(arguments: Sequence[str]) -> None:
    """No options but --help; anything else exits with status 2."""
    parser = argparse.ArgumentParser(
        prog="print_snapshot_channel",
        description="Print the snapshot channel: every message on it, one line each, "
        "and each complete snapshot as a ladder.",
    )
    parser.parse_args(arguments)


def main() -> None:
    parse_arguments(sys.argv[1:])
    config = load_venue_config()
    loop = Loop(monotonic_ns=time.monotonic_ns, cycle_timeout_ms=_CYCLE_TIMEOUT_MS)
    try:
        interface, fallback_warning = feed_interface(config.snapshot_interface_name)
        if fallback_warning is not None:
            print(fallback_warning, flush=True)
        snapshot_socket = FeedChannelSocket(
            group=config.snapshot_group,
            port=config.snapshot_port,
            interface=interface,
        )
    except OSError as error:
        print(
            f"cannot join the snapshot channel: {error}; Ctrl-C ends "
            f"print_snapshot_channel",
            flush=True,
        )
        loop.run(on_cycle=lambda now_monotonic_ns: None)
        return
    print(startup_line(config, interface), flush=True)
    listener = FeedListener()
    datagrams_heard: list[bytes] = []

    def on_snapshot_readable() -> None:
        datagrams_heard.extend(snapshot_socket.receive())

    def on_cycle(now_monotonic_ns: Nanos) -> None:
        for datagram in datagrams_heard:
            feed_events = listener.receive_snapshot(datagram, now_monotonic_ns)
            for line in render_feed_events(
                feed_events, tick_size_e2=config.instrument.tick_size_e2
            ):
                print(line, flush=True)
        datagrams_heard.clear()

    loop.watch(snapshot_socket.fileno(), on_snapshot_readable)
    loop.run(on_cycle)
    snapshot_socket.close()


def startup_line(config: Config, interface: str) -> str:
    """The line saying what the program joined, and through which network interface.
    After this line, nothing printed means nothing was heard."""
    return (
        f"listening: snapshot channel {config.snapshot_group}:"
        f"{config.snapshot_port} on {interface}"
    )


def render_feed_events(
    feed_events: Sequence[FeedEvent], *, tick_size_e2: Price
) -> list[str]:
    """One line for each feed event about the channel, and after a complete snapshot's
    line its ladder, on the instrument's tick. Whether the listener's book took the
    snapshot is left out."""
    lines = []
    for feed_event in feed_events:
        is_about_the_channel = isinstance(
            feed_event,
            Heard
            | Gap
            | OvertakenOrDuplicate
            | Undecodable
            | SnapshotComplete
            | SnapshotIncomplete,
        )
        if not is_about_the_channel:
            continue
        lines.extend(render_feed_event(feed_event))
        if isinstance(feed_event, SnapshotComplete):
            lines.extend(
                render_ladder(
                    bids=feed_event.bids,
                    asks=feed_event.asks,
                    tick_size_e2=tick_size_e2,
                )
            )
    return lines
