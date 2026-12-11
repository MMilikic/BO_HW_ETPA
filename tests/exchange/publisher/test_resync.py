"""The listener's side of the feed: a listener that joins late rebuilds the book from a
snapshot and the deltas around it, and ends with the publisher's own book.

These tests are not about what the feed owes; the snapshot channel's own tests are.
They put a small listener, at the bottom of this file, on the feed under test, and show
that a listener applying the resync rule gets the book right, and that one ignoring the
rule gets it silently wrong.
"""

from dataclasses import replace

import pytest

from exchange.config import make_publisher_config
from exchange.publisher.feed import IncrementalChannel, SnapshotChannel
from exchange.publisher.outbound_messages import ChannelMessage
from exchange.publisher.public_book import PublicBook
from exchange.rendering import TotalAtPrice, render_public_book
from helpers.assertions import assert_ladder
from helpers.configs import CONFIG
from helpers.events import (
    order_accepted,
    order_cancelled_from_book,
    order_rested,
    trade,
)
from helpers.feed import publish_on_the_feed
from helpers.participants import A, B
from protocol.messages import (
    Delta,
    FeedHeartbeat,
    SnapshotBegin,
    SnapshotEnd,
    SnapshotLevel,
)
from protocol.types import Price, Quantity, ReasonCode, SequenceNumber, Side

FEED_HEARTBEAT_INTERVAL_NS = 1_000
SNAPSHOT_INTERVAL_NS = 2_000

SNAPSHOT_BEGIN, FIRST_LEVEL, SECOND_LEVEL, SNAPSHOT_END = 0, 1, 2, 3
EACH_WAY_TO_HEAR_PART_OF_A_SNAPSHOT = [
    pytest.param(
        [FIRST_LEVEL, SECOND_LEVEL, SNAPSHOT_END], id="joined after its SnapshotBegin"
    ),
    pytest.param([SNAPSHOT_BEGIN, FIRST_LEVEL, SNAPSHOT_END], id="lost a level"),
    pytest.param(
        [SNAPSHOT_BEGIN, FIRST_LEVEL, FIRST_LEVEL, SNAPSHOT_END],
        id="heard a level twice and lost another",
    ),
]

THIRD_COMMAND_MESSAGES, STALE_SNAPSHOT = 0, 1
EACH_ORDER_TO_HEAR_A_STALE_SNAPSHOT = [
    pytest.param(
        [THIRD_COMMAND_MESSAGES, STALE_SNAPSHOT], id="heard after the first delta"
    ),
    pytest.param(
        [STALE_SNAPSHOT, THIRD_COMMAND_MESSAGES], id="heard before anything else"
    ),
]

# Every book these tests compare comes from the student's code.
YOUR_CODE_BEHIND_BOTH_BOOKS = (
    "Both books come from your code. The publisher's is filled by the public book's "
    "apply. The listener's is rebuilt from what your feed sent: the deltas from the "
    "incremental channel's publish, the heartbeats from its on_time, and the "
    "snapshots from the snapshot channel's on_time and _make_snapshot_messages, "
    "whose valid_as_of the listener judges each snapshot by."
)

RESYNC_CONFIG = replace(
    make_publisher_config(CONFIG),
    feed_heartbeat_interval_ns=FEED_HEARTBEAT_INTERVAL_NS,
    snapshot_interval_ns=SNAPSHOT_INTERVAL_NS,
)


def test_a_listener_that_buffered_deltas_rebuilds_the_publishers_book() -> None:
    public_book = PublicBook()
    incremental_channel = IncrementalChannel(RESYNC_CONFIG)
    snapshot_channel = SnapshotChannel(
        RESYNC_CONFIG,
        public_book=public_book,
        incremental_channel=incremental_channel,
    )
    snapshot_channel.on_time(0)
    publish_on_the_feed(
        incremental_channel,
        public_book,
        [
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        ],
    )
    publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(B, Side.BUY, exchange_order_id=2, price_e2=99, remaining_e1=5)],
    )
    third_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(A, Side.SELL, exchange_order_id=3, price_e2=102, remaining_e1=5)],
    )
    snapshot = snapshot_channel.on_time(SNAPSHOT_INTERVAL_NS)
    fourth_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [
            order_accepted(
                B,
                Side.BUY,
                exchange_order_id=4,
                price_e2=101,
                total_e1=4,
                request_id=2,
            ),
            trade(
                trade_id=1,
                price_e2=101,
                quantity_e1=4,
                aggressor_side=Side.BUY,
                maker=A,
                maker_exchange_order_id=1,
                maker_remaining_e1=6,
                taker=B,
                taker_exchange_order_id=4,
                taker_remaining_e1=0,
            ),
        ],
    )
    fifth_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [
            order_cancelled_from_book(
                A,
                exchange_order_id=3,
                cancelled_e1=5,
                reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                request_id=3,
            )
        ],
    )

    # The snapshot reaches the listener after messages sent later than it: the two
    # channels are separate multicast groups, and nothing orders arrival across them.
    channel_messages_in_arrival_order = (
        third_command_messages
        + fourth_command_messages
        + snapshot
        + fifth_command_messages
    )
    listener = Listener()
    for channel_message in channel_messages_in_arrival_order:
        listener.receive(channel_message)

    assert listener.has_book(), (
        f"The listener {listener.say_what_it_did()}, so it has no book. "
        f"{YOUR_CODE_BEHIND_BOTH_BOOKS}"
    )
    assert_ladder(
        listener.render_ladder(),
        public_book.render_state(),
        causes=f"The listener {listener.say_what_it_did()}. {YOUR_CODE_BEHIND_BOTH_BOOKS}",
    )


def test_on_a_quiet_feed_a_heartbeat_anchors_the_snapshot() -> None:
    public_book = PublicBook()
    incremental_channel = IncrementalChannel(RESYNC_CONFIG)
    snapshot_channel = SnapshotChannel(
        RESYNC_CONFIG,
        public_book=public_book,
        incremental_channel=incremental_channel,
    )
    incremental_channel.on_time(0)
    snapshot_channel.on_time(0)
    publish_on_the_feed(
        incremental_channel,
        public_book,
        [
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        ],
    )
    publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(B, Side.BUY, exchange_order_id=2, price_e2=99, remaining_e1=5)],
    )
    incremental_channel.on_time(500)
    heartbeats = incremental_channel.on_time(500 + FEED_HEARTBEAT_INTERVAL_NS)
    snapshot = snapshot_channel.on_time(SNAPSHOT_INTERVAL_NS)
    channel_messages_after_the_snapshot = publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(A, Side.SELL, exchange_order_id=3, price_e2=102, remaining_e1=5)],
    )

    listener = Listener()
    for channel_message in heartbeats + snapshot + channel_messages_after_the_snapshot:
        listener.receive(channel_message)

    assert listener.has_book(), (
        f"The listener {listener.say_what_it_did()}, so it has no book. "
        f"{YOUR_CODE_BEHIND_BOTH_BOOKS}"
    )
    assert_ladder(
        listener.render_ladder(),
        public_book.render_state(),
        causes=f"The listener {listener.say_what_it_did()}. {YOUR_CODE_BEHIND_BOTH_BOOKS}",
    )


@pytest.mark.parametrize(
    "indexes_in_delivery_order", EACH_ORDER_TO_HEAR_A_STALE_SNAPSHOT
)
def test_a_snapshot_too_old_for_the_anchor_is_not_taken(
    indexes_in_delivery_order: list[int],
) -> None:
    public_book = PublicBook()
    incremental_channel = IncrementalChannel(RESYNC_CONFIG)
    snapshot_channel = SnapshotChannel(
        RESYNC_CONFIG,
        public_book=public_book,
        incremental_channel=incremental_channel,
    )
    snapshot_channel.on_time(0)
    publish_on_the_feed(
        incremental_channel,
        public_book,
        [
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        ],
    )
    stale_snapshot = snapshot_channel.on_time(SNAPSHOT_INTERVAL_NS)
    publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(B, Side.BUY, exchange_order_id=2, price_e2=99, remaining_e1=5)],
    )
    third_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(B, Side.BUY, exchange_order_id=3, price_e2=100, remaining_e1=4)],
    )
    current_snapshot = snapshot_channel.on_time(2 * SNAPSHOT_INTERVAL_NS)
    fourth_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(A, Side.SELL, exchange_order_id=4, price_e2=102, remaining_e1=5)],
    )
    parts_heard_first = [third_command_messages, stale_snapshot]

    listener_without_the_rule = ListenerWithoutTheRule()
    listener = Listener()
    for part_index in indexes_in_delivery_order:
        for channel_message in parts_heard_first[part_index]:
            listener_without_the_rule.receive(channel_message)
            listener.receive(channel_message)
    listener_without_the_rule_ladder = listener_without_the_rule.render_ladder()
    was_stale_snapshot_refused = not listener.has_book()
    for channel_message in current_snapshot + fourth_command_messages:
        listener.receive(channel_message)

    assert listener_without_the_rule_ladder != public_book.render_state(), (
        f"the stale snapshot should give a wrong book, missing the bid at 99; the "
        f"listener without the rule has:\n{listener_without_the_rule_ladder}"
        f"{YOUR_CODE_BEHIND_BOTH_BOOKS}"
    )
    assert was_stale_snapshot_refused, (
        "the snapshot is valid as of incremental message 1 and the listener's first "
        "delta is message 3, so message 2 is in neither. The rule should refuse the "
        "snapshot, even when it arrives before the listener has an anchor. "
        f"{YOUR_CODE_BEHIND_BOTH_BOOKS}"
    )
    assert listener.has_book(), (
        f"The listener {listener.say_what_it_did()}, so it has no book. "
        f"{YOUR_CODE_BEHIND_BOTH_BOOKS}"
    )
    assert_ladder(
        listener.render_ladder(),
        public_book.render_state(),
        causes=f"The listener {listener.say_what_it_did()}. {YOUR_CODE_BEHIND_BOTH_BOOKS}",
    )


@pytest.mark.parametrize("heard_positions", EACH_WAY_TO_HEAR_PART_OF_A_SNAPSHOT)
def test_an_incomplete_snapshot_is_ignored_until_a_complete_one_arrives(
    heard_positions: list[int],
) -> None:
    public_book = PublicBook()
    incremental_channel = IncrementalChannel(RESYNC_CONFIG)
    snapshot_channel = SnapshotChannel(
        RESYNC_CONFIG,
        public_book=public_book,
        incremental_channel=incremental_channel,
    )
    snapshot_channel.on_time(0)
    publish_on_the_feed(
        incremental_channel,
        public_book,
        [
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        ],
    )
    second_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(B, Side.BUY, exchange_order_id=2, price_e2=99, remaining_e1=5)],
    )
    first_snapshot = snapshot_channel.on_time(SNAPSHOT_INTERVAL_NS)
    third_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(A, Side.SELL, exchange_order_id=3, price_e2=102, remaining_e1=5)],
    )
    second_snapshot = snapshot_channel.on_time(2 * SNAPSHOT_INTERVAL_NS)
    fourth_command_messages = publish_on_the_feed(
        incremental_channel,
        public_book,
        [order_rested(B, Side.BUY, exchange_order_id=4, price_e2=100, remaining_e1=4)],
    )

    assert len(first_snapshot) == 4, (
        "a snapshot of a book with one ask and one bid is four messages: a "
        "SnapshotBegin, a SnapshotLevel for each, and a SnapshotEnd. Your snapshot "
        "channel's on_time sends it, made by your _make_snapshot_messages from the "
        "book your public book's apply fills"
    )
    heard_of_the_first_snapshot = [
        first_snapshot[position] for position in heard_positions
    ]
    listener = Listener()
    for channel_message in second_command_messages + heard_of_the_first_snapshot:
        listener.receive(channel_message)
    was_first_snapshot_ignored = not listener.has_book()
    for channel_message in (
        third_command_messages + second_snapshot + fourth_command_messages
    ):
        listener.receive(channel_message)

    assert was_first_snapshot_ignored, (
        "a snapshot is complete only with its SnapshotBegin and each level it "
        "announces, once; this one is not, so the listener must wait. "
        f"{YOUR_CODE_BEHIND_BOTH_BOOKS}"
    )
    assert listener.has_book(), (
        f"The listener {listener.say_what_it_did()}, so it has no book. "
        f"{YOUR_CODE_BEHIND_BOTH_BOOKS}"
    )
    assert_ladder(
        listener.render_ladder(),
        public_book.render_state(),
        causes=f"The listener {listener.say_what_it_did()}. {YOUR_CODE_BEHIND_BOTH_BOOKS}",
    )


class Listener:
    """A feed listener as small as it can be, which joins a feed partway through.

    Until it has a book, it buffers the deltas it hears and waits for a snapshot, and
    the resync rule decides which snapshot to take. The anchor is the sequence number
    of the first delta it buffered or, on a quiet feed, the next sequence number a
    heartbeat announces. It takes the first complete snapshot valid as of at least
    the anchor minus one, drops the buffered deltas the snapshot already includes,
    and applies the rest. From then on it applies each delta as it arrives.

    Simplified: once it has a book it never looks at a sequence number again, so a
    delta lost after that goes unnoticed. A real listener would see the gap and
    resync.
    """

    def __init__(self) -> None:
        self.totals_e1_by_side_and_price_e2: (
            dict[Side, dict[Price, Quantity]] | None
        ) = None
        self.anchor: SequenceNumber | None = None
        self.buffered_deltas: list[tuple[SequenceNumber, Delta]] = []
        self.snapshot_begin: SnapshotBegin | None = None
        self.snapshot_levels: list[SnapshotLevel] = []
        self.taken_valid_as_of: SequenceNumber | None = None

    def receive(self, channel_message: ChannelMessage) -> None:
        message = channel_message.message
        if isinstance(message, Delta):
            self.receive_delta(channel_message.sequence_number, message)
        elif isinstance(message, FeedHeartbeat):
            if self.anchor is None:
                self.anchor = channel_message.sequence_number
        elif isinstance(message, SnapshotBegin):
            self.snapshot_begin = message
            self.snapshot_levels = []
        elif isinstance(message, SnapshotLevel):
            self.snapshot_levels.append(message)
        elif isinstance(message, SnapshotEnd):
            self.resync()
            self.snapshot_begin = None
            self.snapshot_levels = []

    def receive_delta(self, sequence_number: SequenceNumber, delta: Delta) -> None:
        if self.totals_e1_by_side_and_price_e2 is not None:
            self.apply(delta)
            return
        if self.anchor is None:
            self.anchor = sequence_number
        self.buffered_deltas.append((sequence_number, delta))

    def resync(self) -> None:
        """The resync rule, applied to the snapshot that has just ended."""
        if self.totals_e1_by_side_and_price_e2 is not None:
            return
        if self.snapshot_begin is None or not self.has_every_level():
            return
        valid_as_of = self.snapshot_begin.valid_as_of
        if not self.is_recent_enough(valid_as_of):
            return
        self.totals_e1_by_side_and_price_e2 = {Side.BUY: {}, Side.SELL: {}}
        self.taken_valid_as_of = valid_as_of
        for snapshot_level in self.snapshot_levels:
            self.totals_e1_by_side_and_price_e2[snapshot_level.side][
                snapshot_level.price_e2
            ] = snapshot_level.total_quantity_e1
        for sequence_number, delta in self.buffered_deltas:
            # The snapshot already includes the deltas up to valid_as_of.
            if sequence_number > valid_as_of:
                self.apply(delta)
        self.buffered_deltas = []

    def is_recent_enough(self, valid_as_of: SequenceNumber) -> bool:
        """A snapshot older than the incremental message just before the anchor
        leaves a change between the two that this listener never received. With no
        anchor yet, there is nothing to judge it by."""
        if self.anchor is None:
            return False
        return valid_as_of >= self.anchor - 1

    def has_every_level(self) -> bool:
        assert self.snapshot_begin is not None
        indexes = [snapshot_level.index for snapshot_level in self.snapshot_levels]
        return indexes == list(range(1, self.snapshot_begin.level_count + 1))

    def apply(self, delta: Delta) -> None:
        assert self.totals_e1_by_side_and_price_e2 is not None
        totals_e1_by_price_e2 = self.totals_e1_by_side_and_price_e2[delta.side]
        if delta.new_total_quantity_e1 == 0:
            # Unlike the publisher, a listener can hear that a level emptied when it
            # never had that level: the feed duplicates, and a snapshot can already
            # have left the level out.
            if delta.price_e2 in totals_e1_by_price_e2:
                del totals_e1_by_price_e2[delta.price_e2]
        else:
            totals_e1_by_price_e2[delta.price_e2] = delta.new_total_quantity_e1

    def has_book(self) -> bool:
        return self.totals_e1_by_side_and_price_e2 is not None

    def say_what_it_did(self) -> str:
        """What the resync rule made of the feed, for a failure's message."""
        if self.anchor is None:
            return "heard no delta and no heartbeat, so it had no anchor to judge by"
        if self.taken_valid_as_of is None:
            return (
                f"anchored on incremental message {self.anchor} and took no snapshot: "
                f"none was complete and valid as of at least {self.anchor - 1}"
            )
        return (
            f"anchored on incremental message {self.anchor} and took the snapshot "
            f"valid as of {self.taken_valid_as_of}"
        )

    def render_ladder(self) -> str:
        return render_public_book(
            bids=self.get_totals_at(Side.BUY), asks=self.get_totals_at(Side.SELL)
        )

    def get_totals_at(self, side: Side) -> list[TotalAtPrice]:
        if self.totals_e1_by_side_and_price_e2 is None:
            return []
        is_highest_first = side is Side.BUY
        best_first_prices_e2 = sorted(
            self.totals_e1_by_side_and_price_e2[side], reverse=is_highest_first
        )
        return [
            TotalAtPrice(
                price_e2=price_e2,
                total_quantity_e1=self.totals_e1_by_side_and_price_e2[side][price_e2],
            )
            for price_e2 in best_first_prices_e2
        ]


class ListenerWithoutTheRule(Listener):
    """Takes the first complete snapshot, however old, and even before it has an
    anchor: the mistake the rule prevents."""

    def is_recent_enough(self, valid_as_of: SequenceNumber) -> bool:
        return True
