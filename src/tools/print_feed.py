"""Print the feed: both channels, the book rebuilt from them, and every step of it.

A listener joins both channels and rebuilds the book from the incremental channel's
deltas. Until the book is known, this says why. Each time the book becomes known this
prints it as a ladder, then one line per incremental message: the changes, from which
the reader follows the book. Every message on either channel, every gap, every
overtaken or duplicate message, every datagram that does not decode and every step of
a resync is a line.

If the program joins at incremental message 1, the book is known at once, since the
venue's book starts empty. If it joins later, from a venue that sends no snapshots, the
book stays unknown and no ladder is ever printed.

Simplified: a real listener rebuilds a book for each instrument it trades, from
feeds that carry many; this one rebuilds the venue's one book.
"""

import argparse
import sys
import time
from collections.abc import Sequence

from exchange.config import Config
from protocol.types import Nanos, Price
from tools.library.feed_listener import (
    BookResynced,
    BookSynced,
    Channel,
    FeedEvent,
    FeedListener,
    PriceLevel,
)
from tools.library.loop import Loop
from tools.library.rendering import render_feed_event, render_ladder
from tools.library.transport import FeedChannelSocket, feed_interfaces
from tools.library.venue_config import load_venue_config

_CYCLE_TIMEOUT_MS = 1_000


def parse_arguments(arguments: Sequence[str]) -> None:
    """No options but --help; anything else exits with status 2."""
    parser = argparse.ArgumentParser(
        prog="print_feed",
        description="Print the feed: both channels, the book rebuilt from them, and "
        "every step of it.",
    )
    parser.parse_args(arguments)


def main() -> None:
    parse_arguments(sys.argv[1:])
    config = load_venue_config()
    loop = Loop(monotonic_ns=time.monotonic_ns, cycle_timeout_ms=_CYCLE_TIMEOUT_MS)
    try:
        incremental_interface_name, snapshot_interface_name, fallback_warnings = (
            feed_interfaces(
                configured_incremental_interface_name=config.incremental_interface_name,
                configured_snapshot_interface_name=config.snapshot_interface_name,
            )
        )
        for fallback_warning in fallback_warnings:
            print(fallback_warning, flush=True)
        incremental_socket = FeedChannelSocket(
            group=config.incremental_group,
            port=config.incremental_port,
            interface=incremental_interface_name,
        )
        snapshot_socket = FeedChannelSocket(
            group=config.snapshot_group,
            port=config.snapshot_port,
            interface=snapshot_interface_name,
        )
    except OSError as error:
        print(f"cannot join the feed: {error}; Ctrl-C ends print_feed", flush=True)
        loop.run(on_cycle=lambda now_monotonic_ns: None)
        return
    print(
        startup_line(
            config,
            incremental_interface_name=incremental_interface_name,
            snapshot_interface_name=snapshot_interface_name,
        ),
        flush=True,
    )
    listener = FeedListener()
    datagrams_heard: list[tuple[Channel, bytes]] = []

    def on_incremental_readable() -> None:
        for datagram in incremental_socket.receive():
            datagrams_heard.append((Channel.INCREMENTAL, datagram))

    def on_snapshot_readable() -> None:
        for datagram in snapshot_socket.receive():
            datagrams_heard.append((Channel.SNAPSHOT, datagram))

    def on_cycle(now_monotonic_ns: Nanos) -> None:
        for channel, datagram in datagrams_heard:
            if channel == Channel.INCREMENTAL:
                feed_events = listener.receive_incremental(datagram, now_monotonic_ns)
            else:
                feed_events = listener.receive_snapshot(datagram, now_monotonic_ns)
            for line in render_feed_events(
                feed_events,
                bids=listener.get_bids(),
                asks=listener.get_asks(),
                tick_size_e2=config.instrument.tick_size_e2,
            ):
                print(line, flush=True)
        datagrams_heard.clear()

    loop.watch(incremental_socket.fileno(), on_incremental_readable)
    loop.watch(snapshot_socket.fileno(), on_snapshot_readable)
    loop.run(on_cycle)
    incremental_socket.close()
    snapshot_socket.close()


def startup_line(
    config: Config, *, incremental_interface_name: str, snapshot_interface_name: str
) -> str:
    """The line saying what the program joined, and through which network interfaces,
    naming the interface once when the two are the same. After this line, nothing
    printed means nothing was heard."""
    incremental_channel_text = (
        f"incremental channel {config.incremental_group}:{config.incremental_port}"
    )
    snapshot_channel_text = (
        f"snapshot channel {config.snapshot_group}:{config.snapshot_port}"
    )
    if incremental_interface_name == snapshot_interface_name:
        return (
            f"listening: {incremental_channel_text} and {snapshot_channel_text} on "
            f"{incremental_interface_name}"
        )
    return (
        f"listening: {incremental_channel_text} on {incremental_interface_name} and "
        f"{snapshot_channel_text} on {snapshot_interface_name}"
    )


def render_feed_events(
    feed_events: Sequence[FeedEvent],
    *,
    bids: Sequence[PriceLevel],
    asks: Sequence[PriceLevel],
    tick_size_e2: Price,
) -> list[str]:
    """The lines of each feed event, and after each sync or resync the book as a ladder,
    on the instrument's tick.

    `bids` and `asks` are the listener's book once it has taken the datagram these feed
    events came from. That is the book the sync speaks of: a sync is the last thing a
    datagram does.
    """
    lines = []
    for feed_event in feed_events:
        lines.extend(render_feed_event(feed_event))
        if isinstance(feed_event, BookSynced | BookResynced):
            lines.extend(render_ladder(bids=bids, asks=asks, tick_size_e2=tick_size_e2))
    return lines
