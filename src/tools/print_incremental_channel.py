"""Print the incremental channel: every message on it, one line each, as it arrives.

This shows the incremental channel alone, with every gap, every overtaken or duplicate
message and every datagram that does not decode, and nothing about a book: the listener
also says what each message does to the book it rebuilds, and those lines are left out
here. `print_feed` shows them.

Less output is `grep -v`'s job: `print_incremental_channel | grep -v FeedHeartbeat`.

Simplified: a real venue has many instruments, often spread over several groups, and
a listener joins the ones it trades. This venue has one instrument on one group.
"""

import argparse
import sys
import time
from collections.abc import Sequence

from exchange.config import Config
from protocol.types import Nanos
from tools.library.feed_listener import (
    FeedEvent,
    FeedListener,
    Gap,
    Heard,
    OvertakenOrDuplicate,
    Undecodable,
)
from tools.library.loop import Loop
from tools.library.rendering import render_feed_event
from tools.library.transport import FeedChannelSocket, feed_interface
from tools.library.venue_config import load_venue_config

_CYCLE_TIMEOUT_MS = 1_000


def parse_arguments(arguments: Sequence[str]) -> None:
    """No options but --help; anything else exits with status 2."""
    parser = argparse.ArgumentParser(
        prog="print_incremental_channel",
        description="Print the incremental channel: every message on it, one line "
        "each, as it arrives.",
    )
    parser.parse_args(arguments)


def main() -> None:
    parse_arguments(sys.argv[1:])
    config = load_venue_config()
    loop = Loop(monotonic_ns=time.monotonic_ns, cycle_timeout_ms=_CYCLE_TIMEOUT_MS)
    try:
        interface, fallback_warning = feed_interface(config.incremental_interface_name)
        if fallback_warning is not None:
            print(fallback_warning, flush=True)
        incremental_socket = FeedChannelSocket(
            group=config.incremental_group,
            port=config.incremental_port,
            interface=interface,
        )
    except OSError as error:
        print(
            f"cannot join the incremental channel: {error}; Ctrl-C ends "
            f"print_incremental_channel",
            flush=True,
        )
        loop.run(on_cycle=lambda now_monotonic_ns: None)
        return
    print(startup_line(config, interface), flush=True)
    listener = FeedListener()
    datagrams_heard: list[bytes] = []

    def on_incremental_readable() -> None:
        datagrams_heard.extend(incremental_socket.receive())

    def on_cycle(now_monotonic_ns: Nanos) -> None:
        for datagram in datagrams_heard:
            feed_events = listener.receive_incremental(datagram, now_monotonic_ns)
            for line in render_feed_events(feed_events):
                print(line, flush=True)
        datagrams_heard.clear()

    loop.watch(incremental_socket.fileno(), on_incremental_readable)
    loop.run(on_cycle)
    incremental_socket.close()


def startup_line(config: Config, interface: str) -> str:
    """The line saying what the program joined, and through which network interface.
    After this line, nothing printed means nothing was heard."""
    return (
        f"listening: incremental channel {config.incremental_group}:"
        f"{config.incremental_port} on {interface}"
    )


def render_feed_events(feed_events: Sequence[FeedEvent]) -> list[str]:
    """One line for each feed event about the channel: a message heard, a gap, an
    overtaken or duplicate message, a datagram that does not decode. The feed events
    about the listener's book are left out."""
    lines = []
    for feed_event in feed_events:
        if isinstance(feed_event, Heard | Gap | OvertakenOrDuplicate | Undecodable):
            lines.extend(render_feed_event(feed_event))
    return lines
