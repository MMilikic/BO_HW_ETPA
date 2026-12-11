"""The public feed: every change to the book, and the whole book now and then.

The feed is two channels, each a multicast group of its own with its own sequence
numbers. The incremental channel carries every change to the book, every trade as a
public trade, and a heartbeat once an interval; the snapshot channel repeats the whole
book, valid as of the incremental channel's last message.

Simplified: the heartbeat goes out on a fixed schedule, busy or quiet. Feeds such as
Nasdaq's MoldUDP64 send one only when the channel has been quiet, since on a busy feed
every message already carries the number.

Simplified too: a snapshot goes out in one burst. At venue scale a book is too large
for that, and a venue copies it at one moment and sends the copy over several cycles.
That keeps `valid_as_of` true; cutting the snapshot short would not.
"""

from collections.abc import Sequence

from exchange.config import PublisherConfig
from exchange.events import Event, Trade  # noqa: F401
from exchange.publisher.outbound_messages import (  # noqa: F401
    ChannelMessage,
    FeedChannel,
)
from exchange.publisher.public_book import PriceLevel, PublicBook
from exchange.rendering import render_value
from protocol.messages import (
    Delta,  # noqa: F401
    FeedHeartbeat,  # noqa: F401
    FeedMessage,  # noqa: F401
    PublicTrade,  # noqa: F401
    SnapshotBegin,  # noqa: F401
    SnapshotEnd,  # noqa: F401
    SnapshotLevel,  # noqa: F401
)
from protocol.types import Nanos, SequenceNumber


class IncrementalChannel:
    def __init__(self, config: PublisherConfig) -> None:
        self._instrument_id = config.instrument_id
        self._feed_heartbeat_interval_ns = config.feed_heartbeat_interval_ns
        self._next_sequence_number: SequenceNumber = 1
        self._last_heartbeat_monotonic_ns: Nanos | None = None

    def publish(
        self, events: Sequence[Event], changed_levels: Sequence[PriceLevel]
    ) -> list[ChannelMessage]:
        """Turn one command's events into the incremental channel's messages.

        Each Trade becomes a PublicTrade, in the order the trades happened. Then each
        price level in `changed_levels`, the ones whose total the events changed,
        becomes a Delta with the level's new total, in the order given and never
        re-sorted. Every other event sends nothing. Each message takes the channel's
        next sequence number.
        """
        messages_: list[ChannelMessage] = []
        for event in events:
            if isinstance(event, Trade):
                messages_.append(
                    ChannelMessage(
                        channel=FeedChannel.INCREMENTAL,
                        sequence_number=self._take_sequence_number(),
                        message=PublicTrade(
                            instrument_id=self._instrument_id,
                            trade_id=event.trade_id,
                            aggressor_side=event.aggressor_side,
                            price_e2=event.price_e2,
                            quantity_e1=event.quantity_e1,
                            trade_wall_clock_ns=event.trade_wall_clock_ns,
                        ),
                    )
                )
        for level in changed_levels:
            messages_.append(
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=self._take_sequence_number(),
                    message=Delta(
                        instrument_id=self._instrument_id,
                        side=level.side,
                        price_e2=level.price_e2,
                        new_total_quantity_e1=level.total_quantity_e1,
                    ),
                )
            )
        return messages_
        # TODO L3: implement this function
        # Every message goes out as a `ChannelMessage` on `FeedChannel.INCREMENTAL`,
        # and `_take_sequence_number` gives each its number. The instrument a Delta
        # carries is `self._instrument_id`.
        # Suggestions:
        # - Start with the deltas; once one changed level comes out as one Delta,
        # `test_a_changed_level_becomes_one_delta_with_its_new_total` passes.
        # Until you write it, the incremental channel sends nothing.

    def on_time(self, now_monotonic_ns: Nanos) -> list[ChannelMessage]:
        """Return a heartbeat if, at `now_monotonic_ns`, at least the configured
        `feed_heartbeat_interval_ns` has passed since the last one, and otherwise
        nothing. Heartbeats go out on that schedule whether the channel has sent other
        messages or not.

        A heartbeat carries the channel's next sequence number but does not take it,
        so the next message still gets that number, and the numbered messages are the
        same however many heartbeats went out.

        The first call only starts the clock that the interval is measured from, and
        returns nothing.
        """
        if self._last_heartbeat_monotonic_ns is None:
            self._last_heartbeat_monotonic_ns = now_monotonic_ns
            return []
        if (
            now_monotonic_ns - self._last_heartbeat_monotonic_ns
            < self._feed_heartbeat_interval_ns
        ):
            return []

        self._last_heartbeat_monotonic_ns = now_monotonic_ns
        return [
            ChannelMessage(
                channel=FeedChannel.INCREMENTAL,
                sequence_number=self._next_sequence_number,
                message=FeedHeartbeat(),
            )
        ]

    def get_last_sent_sequence_number(self) -> SequenceNumber:
        """The last sequence number a message took, or 0 before any."""
        return self._next_sequence_number - 1

    def render_state(self) -> str:
        # What on_time keeps is left out: a replay never calls on_time, so including
        # it would make every live run differ from its replay for a reason that has
        # nothing to do with correctness.
        return render_value("next_sequence_number", self._next_sequence_number)

    def _take_sequence_number(self) -> SequenceNumber:
        """The channel's next sequence number, for a message about to go out."""
        sequence_number = self._next_sequence_number
        self._next_sequence_number += 1
        return sequence_number


class SnapshotChannel:
    """`public_book` must be the book whose changed levels `incremental_channel`
    publishes, or a snapshot's `valid_as_of` is false."""

    def __init__(
        self,
        config: PublisherConfig,
        *,
        public_book: PublicBook,
        incremental_channel: IncrementalChannel,
    ) -> None:
        self._instrument_id = config.instrument_id
        self._snapshot_interval_ns = config.snapshot_interval_ns
        self._public_book = public_book
        self._incremental_channel = incremental_channel
        self._next_sequence_number: SequenceNumber = 1
        self._last_sent_monotonic_ns: Nanos | None = None

    def on_time(self, now_monotonic_ns: Nanos) -> list[ChannelMessage]:
        """Return a snapshot of the public book if, at `now_monotonic_ns`, the last one
        went out at least the configured `snapshot_interval_ns` ago, and otherwise
        nothing.

        The first call only starts the clock that the interval is measured from, and
        returns nothing.
        """
        if self._last_sent_monotonic_ns is None:
            self._last_sent_monotonic_ns = now_monotonic_ns
            return []
        if now_monotonic_ns - self._last_sent_monotonic_ns < self._snapshot_interval_ns:
            return []

        self._last_sent_monotonic_ns = now_monotonic_ns
        return self._make_snapshot_messages()

    def _make_snapshot_messages(self) -> list[ChannelMessage]:
        """The snapshot channel's messages for one snapshot of the public book as it is
        now: a SnapshotBegin, a SnapshotLevel for each price level, then a SnapshotEnd.
        Each message takes the snapshot channel's next sequence number.

        The snapshot holds every level of the book: bids first, then asks, each side
        best price first. Each level's `index` is its position in that order, counting
        from 1 through the bids and on through the asks, so the last one's is the
        `level_count`.

        Its `valid_as_of` is the last sequence number the incremental channel took, or 0
        if it has taken none (a heartbeat takes none): the book the snapshot holds is
        the result of every incremental message up to that one, and of none after it.

        An empty book still makes a snapshot, a SnapshotBegin with no levels and then a
        SnapshotEnd.
        """
        levels = self._public_book.get_levels()
        valid_as_of = self._incremental_channel.get_last_sent_sequence_number()
        messages_: list[ChannelMessage] = [
            ChannelMessage(
                channel=FeedChannel.SNAPSHOT,
                sequence_number=self._take_sequence_number(),
                message=SnapshotBegin(
                    instrument_id=self._instrument_id,
                    level_count=len(levels),
                    valid_as_of=valid_as_of,
                ),
            )
        ]
        for index, level in enumerate(levels, start=1):
            messages_.append(
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=self._take_sequence_number(),
                    message=SnapshotLevel(
                        index=index,
                        side=level.side,
                        price_e2=level.price_e2,
                        total_quantity_e1=level.total_quantity_e1,
                    ),
                )
            )
        messages_.append(
            ChannelMessage(
                channel=FeedChannel.SNAPSHOT,
                sequence_number=self._take_sequence_number(),
                message=SnapshotEnd(
                    instrument_id=self._instrument_id,
                ),
            )
        )
        return messages_

    def _take_sequence_number(self) -> SequenceNumber:
        """The snapshot channel's next sequence number, for a message about to go
        out."""
        sequence_number = self._next_sequence_number
        self._next_sequence_number += 1
        return sequence_number
