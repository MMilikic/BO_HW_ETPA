"""The publisher: who hears what about each command, and in which order.

Its only inputs are each command's events and, once a cycle, the time.
"""

from collections.abc import Sequence

from exchange.config import PublisherConfig
from exchange.events import Event
from exchange.publisher.feed import IncrementalChannel, SnapshotChannel
from exchange.publisher.outbound_messages import OutboundMessage
from exchange.publisher.private_messages import participant_messages_from
from exchange.publisher.public_book import PublicBook
from exchange.rendering import render_section
from protocol.types import Nanos


class Publisher:
    def __init__(self, config: PublisherConfig) -> None:
        self._public_book = PublicBook()
        self._incremental_channel = IncrementalChannel(config)
        self._snapshot_channel = SnapshotChannel(
            config,
            public_book=self._public_book,
            incremental_channel=self._incremental_channel,
        )

    def consume(self, events: Sequence[Event]) -> list[OutboundMessage]:
        """Everything one command's events become: the private messages, in event
        order, then the feed's.
        """
        # A list order, not a promise. The private and public messages leave by
        # different paths, and the venue guarantees nothing about which reaches
        # anyone first: whether a fill beats the public trade is an edge traders
        # measure.
        outbound_messages: list[OutboundMessage] = []
        for event in events:
            outbound_messages.extend(participant_messages_from(event))
        changed_levels = self._public_book.apply(events)
        outbound_messages.extend(
            self._incremental_channel.publish(events, changed_levels)
        )
        return outbound_messages

    def on_time(self, now_monotonic_ns: Nanos) -> list[OutboundMessage]:
        """What is due at `now_monotonic_ns`: a heartbeat, a snapshot, both with the
        heartbeat first, or nothing. The first call sends nothing."""
        outbound_messages: list[OutboundMessage] = []
        outbound_messages.extend(self._incremental_channel.on_time(now_monotonic_ns))
        outbound_messages.extend(self._snapshot_channel.on_time(now_monotonic_ns))
        return outbound_messages

    def render_state(self) -> str:
        """The publisher's book and the incremental channel's next sequence number,
        as text. `on_time` never changes this text, so the snapshot channel, which only
        `on_time` moves, is not in it."""
        return render_section(
            "public book", self._public_book.render_state()
        ) + render_section("feed", self._incremental_channel.render_state())
