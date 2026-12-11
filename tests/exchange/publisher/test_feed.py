"""feed.py: what the incremental channel says about each change to the book, how it
numbers it, and the heartbeat it sends once an interval; and the snapshot channel, the
whole book now and then.

The incremental channel's tests write out the engine's events and the public book's
changed levels, so it is the only unit under test. The snapshot channel's put the
events through the real public book and incremental channel, which it reads.
"""

from dataclasses import replace

from exchange.config import make_publisher_config
from exchange.publisher.feed import IncrementalChannel, SnapshotChannel
from exchange.publisher.outbound_messages import ChannelMessage, FeedChannel
from exchange.publisher.public_book import PriceLevel, PublicBook
from helpers.assertions import assert_events
from helpers.configs import CONFIG
from helpers.events import (
    order_accepted,
    order_cancelled_from_book,
    order_rested,
    trade,
)
from helpers.feed import participant_identity_fields
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, B
from helpers.times import SEQUENCED_WALL_CLOCK_NS
from protocol.messages import (
    Delta,
    FeedHeartbeat,
    PublicTrade,
    SnapshotBegin,
    SnapshotEnd,
    SnapshotLevel,
)
from protocol.types import ReasonCode, Side

FEED_HEARTBEAT_INTERVAL_NS = 1_000

FEED_CONFIG = replace(
    make_publisher_config(CONFIG),
    feed_heartbeat_interval_ns=FEED_HEARTBEAT_INTERVAL_NS,
)

# Some on_time and snapshot tests also go through others of the student's functions,
# which their failures name.
ALSO_YOUR_PUBLISH = (
    "This test also sends a message through your publish, which must take its "
    "number through _take_sequence_number; publish's own tests come first."
)
ALSO_YOUR_APPLY_EVENT_AND_PUBLISH = (
    "This test fills the public book through your _apply_event and numbers the "
    "incremental channel's messages through your publish; their own tests come first."
)

SNAPSHOT_INTERVAL_NS = 1_000

SNAPSHOT_CONFIG = replace(
    make_publisher_config(CONFIG),
    snapshot_interval_ns=SNAPSHOT_INTERVAL_NS,
)


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_PublicTrade:
    def test_a_public_trade_carries_no_participant_identity(self) -> None:
        identity_fields = participant_identity_fields(PublicTrade)

        assert identity_fields == [], (
            f"a public trade is for everyone, so it may not say who traded, but it has "
            f"{identity_fields}"
        )


class Test_publish:
    def test_a_changed_level_becomes_one_delta_with_its_new_total(self) -> None:
        incremental_channel = IncrementalChannel(FEED_CONFIG)
        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
        )

        channel_messages = incremental_channel.publish(
            [
                order_rested(
                    B,
                    Side.SELL,
                    exchange_order_id=2,
                    price_e2=101,
                    remaining_e1=4,
                    queue_ahead_quantity_e1=10,
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=14)],
        )

        assert_events(
            channel_messages,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=2,
                    message=Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=101,
                        new_total_quantity_e1=14,
                    ),
                )
            ],
        )

    def test_an_emptied_level_is_a_delta_with_a_total_of_zero(self) -> None:
        incremental_channel = IncrementalChannel(FEED_CONFIG)
        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
        )

        channel_messages = incremental_channel.publish(
            [
                order_cancelled_from_book(
                    A,
                    exchange_order_id=1,
                    cancelled_e1=10,
                    reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                    request_id=2,
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=0)],
        )

        assert_events(
            channel_messages,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=2,
                    message=Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=101,
                        new_total_quantity_e1=0,
                    ),
                )
            ],
        )

    def test_each_incremental_message_takes_the_next_sequence_number(self) -> None:
        incremental_channel = IncrementalChannel(FEED_CONFIG)

        first_command_messages = incremental_channel.publish(
            [
                trade(
                    trade_id=1,
                    price_e2=101,
                    quantity_e1=4,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=1,
                    maker_remaining_e1=6,
                    taker=B,
                    taker_exchange_order_id=2,
                    taker_remaining_e1=0,
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=6)],
        )
        second_command_messages = incremental_channel.publish(
            [
                order_rested(
                    B, Side.BUY, exchange_order_id=3, price_e2=99, remaining_e1=5
                )
            ],
            [PriceLevel(side=Side.BUY, price_e2=99, total_quantity_e1=5)],
        )

        sequence_numbers = [
            channel_message.sequence_number
            for channel_message in first_command_messages + second_command_messages
        ]
        assert sequence_numbers == [1, 2, 3], (
            "the incremental channel numbers each message from 1, one at a time, "
            f"across commands; it numbered them {sequence_numbers}"
        )

    def test_public_trades_come_before_deltas_and_deltas_keep_the_public_books_order(
        self,
    ) -> None:
        """The levels are handed over out of order on purpose, worst ask first. The bug
        is sorting them, by side or by price; handing them over unsorted makes that
        show."""
        incremental_channel = IncrementalChannel(FEED_CONFIG)

        channel_messages = incremental_channel.publish(
            [
                order_accepted(
                    B,
                    Side.BUY,
                    exchange_order_id=3,
                    price_e2=102,
                    total_e1=10,
                    request_id=1,
                ),
                trade(
                    trade_id=1,
                    price_e2=101,
                    quantity_e1=2,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=1,
                    maker_remaining_e1=0,
                    taker=B,
                    taker_exchange_order_id=3,
                    taker_remaining_e1=8,
                ),
                trade(
                    trade_id=2,
                    price_e2=102,
                    quantity_e1=4,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=2,
                    maker_remaining_e1=0,
                    taker=B,
                    taker_exchange_order_id=3,
                    taker_remaining_e1=4,
                ),
                order_rested(
                    B, Side.BUY, exchange_order_id=3, price_e2=102, remaining_e1=4
                ),
            ],
            [
                PriceLevel(side=Side.SELL, price_e2=102, total_quantity_e1=0),
                PriceLevel(side=Side.BUY, price_e2=102, total_quantity_e1=4),
                PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=0),
            ],
        )

        assert_events(
            channel_messages,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=1,
                    message=PublicTrade(
                        instrument_id=INSTRUMENT_ID,
                        trade_id=1,
                        price_e2=101,
                        quantity_e1=2,
                        aggressor_side=Side.BUY,
                        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=2,
                    message=PublicTrade(
                        instrument_id=INSTRUMENT_ID,
                        trade_id=2,
                        price_e2=102,
                        quantity_e1=4,
                        aggressor_side=Side.BUY,
                        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=3,
                    message=Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=102,
                        new_total_quantity_e1=0,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=4,
                    message=Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.BUY,
                        price_e2=102,
                        new_total_quantity_e1=4,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=5,
                    message=Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=101,
                        new_total_quantity_e1=0,
                    ),
                ),
            ],
        )


class Test_IncrementalChannel_on_time:
    def test_a_heartbeat_uses_up_no_sequence_number(self) -> None:
        incremental_channel = IncrementalChannel(FEED_CONFIG)
        incremental_channel.on_time(0)
        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
        )
        incremental_channel.on_time(500)

        heartbeats = incremental_channel.on_time(500 + FEED_HEARTBEAT_INTERVAL_NS)
        channel_messages_after_the_heartbeat = incremental_channel.publish(
            [
                order_rested(
                    B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=4
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=14)],
        )

        assert_events(
            heartbeats + channel_messages_after_the_heartbeat,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=2,
                    message=FeedHeartbeat(),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=2,
                    message=Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=101,
                        new_total_quantity_e1=14,
                    ),
                ),
            ],
            causes=ALSO_YOUR_PUBLISH,
        )

    def test_a_quiet_feed_sends_a_heartbeat_carrying_the_next_sequence_number(
        self,
    ) -> None:
        incremental_channel = IncrementalChannel(FEED_CONFIG)
        starting_channel_messages = incremental_channel.on_time(0)

        channel_messages_after_an_interval = incremental_channel.on_time(
            FEED_HEARTBEAT_INTERVAL_NS
        )

        assert_events(
            starting_channel_messages + channel_messages_after_an_interval,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=1,
                    message=FeedHeartbeat(),
                )
            ],
        )

    def test_a_quiet_feed_sends_one_heartbeat_per_interval_not_one_per_call(
        self,
    ) -> None:
        """The gateway calls on_time every cycle. A channel that forgets when it last
        sent a heartbeat sends one on every cycle once the first is due."""
        incremental_channel = IncrementalChannel(FEED_CONFIG)
        incremental_channel.on_time(0)

        channel_messages = (
            incremental_channel.on_time(FEED_HEARTBEAT_INTERVAL_NS)
            + incremental_channel.on_time(1_500)
            + incremental_channel.on_time(2 * FEED_HEARTBEAT_INTERVAL_NS)
        )

        assert_events(
            channel_messages,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=1,
                    message=FeedHeartbeat(),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=1,
                    message=FeedHeartbeat(),
                ),
            ],
        )

    def test_a_heartbeat_goes_out_every_interval_whether_the_channel_is_busy_or_quiet(
        self,
    ) -> None:
        """The channel sends a message before each heartbeat is due. Two bugs: holding
        a heartbeat back because the channel has just sent something, or measuring the
        interval from the last message rather than from the last heartbeat."""
        incremental_channel = IncrementalChannel(FEED_CONFIG)
        incremental_channel.on_time(0)

        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
        )
        channel_messages_at_the_first_interval = incremental_channel.on_time(
            FEED_HEARTBEAT_INTERVAL_NS
        )
        incremental_channel.publish(
            [
                order_rested(
                    B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=20)],
        )
        channel_messages_at_the_second_interval = incremental_channel.on_time(
            2 * FEED_HEARTBEAT_INTERVAL_NS
        )

        assert_events(
            channel_messages_at_the_first_interval
            + channel_messages_at_the_second_interval,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=2,
                    message=FeedHeartbeat(),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=3,
                    message=FeedHeartbeat(),
                ),
            ],
            causes=ALSO_YOUR_PUBLISH,
        )

    def test_the_state_shows_the_next_sequence_number_but_not_when_the_channel_last_sent(
        self,
    ) -> None:
        incremental_channel = IncrementalChannel(FEED_CONFIG)
        moved_incremental_channel = IncrementalChannel(FEED_CONFIG)
        moved_incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
        )
        state_before_on_time = incremental_channel.render_state()

        incremental_channel.on_time(0)
        incremental_channel.on_time(FEED_HEARTBEAT_INTERVAL_NS)

        assert (
            moved_incremental_channel.render_state()
            != incremental_channel.render_state()
        ), (
            "two incremental channels whose next sequence numbers differ must render "
            f"differently. {ALSO_YOUR_PUBLISH}"
        )
        assert incremental_channel.render_state() == state_before_on_time, (
            "on_time sent a heartbeat and changed the rendered state; a replay never "
            "calls on_time, so what on_time keeps must stay out of the rendered state. A "
            "heartbeat that took a sequence number would change it"
        )


class Test_make_snapshot_messages:
    def test_a_snapshot_is_valid_as_of_the_last_incremental_message_before_it(
        self,
    ) -> None:
        """Two incremental messages went out before the snapshot, so it holds the book as
        of message 2. The bug is giving the next number, 3: a listener holding message
        3 would then skip it, as already in the snapshot."""
        public_book = PublicBook()
        incremental_channel = IncrementalChannel(SNAPSHOT_CONFIG)
        snapshot_channel = SnapshotChannel(
            SNAPSHOT_CONFIG,
            public_book=public_book,
            incremental_channel=incremental_channel,
        )
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )
        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
        )
        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=4
            )
        )
        incremental_channel.publish(
            [
                order_rested(
                    B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=4
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=14)],
        )

        snapshot = snapshot_channel._make_snapshot_messages()

        assert_events(
            snapshot,
            [
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=1,
                    message=SnapshotBegin(
                        instrument_id=INSTRUMENT_ID, valid_as_of=2, level_count=1
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=2,
                    message=SnapshotLevel(
                        index=1, side=Side.SELL, price_e2=101, total_quantity_e1=14
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=3,
                    message=SnapshotEnd(instrument_id=INSTRUMENT_ID),
                ),
            ],
            causes=ALSO_YOUR_APPLY_EVENT_AND_PUBLISH,
        )

    def test_a_snapshot_carries_every_level_bids_then_asks_and_best_price_first(
        self,
    ) -> None:
        public_book = PublicBook()
        incremental_channel = IncrementalChannel(SNAPSHOT_CONFIG)
        snapshot_channel = SnapshotChannel(
            SNAPSHOT_CONFIG,
            public_book=public_book,
            incremental_channel=incremental_channel,
        )
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=102, remaining_e1=5
            )
        )
        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=102, remaining_e1=5
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=102, total_quantity_e1=5)],
        )
        public_book._apply_event(
            order_rested(B, Side.BUY, exchange_order_id=2, price_e2=99, remaining_e1=10)
        )
        incremental_channel.publish(
            [
                order_rested(
                    B, Side.BUY, exchange_order_id=2, price_e2=99, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.BUY, price_e2=99, total_quantity_e1=10)],
        )
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=3, price_e2=101, remaining_e1=4
            )
        )
        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=3, price_e2=101, remaining_e1=4
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=4)],
        )
        public_book._apply_event(
            order_rested(B, Side.BUY, exchange_order_id=4, price_e2=100, remaining_e1=3)
        )
        incremental_channel.publish(
            [
                order_rested(
                    B, Side.BUY, exchange_order_id=4, price_e2=100, remaining_e1=3
                )
            ],
            [PriceLevel(side=Side.BUY, price_e2=100, total_quantity_e1=3)],
        )

        snapshot = snapshot_channel._make_snapshot_messages()

        assert_events(
            snapshot,
            [
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=1,
                    message=SnapshotBegin(
                        instrument_id=INSTRUMENT_ID, valid_as_of=4, level_count=4
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=2,
                    message=SnapshotLevel(
                        index=1, side=Side.BUY, price_e2=100, total_quantity_e1=3
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=3,
                    message=SnapshotLevel(
                        index=2, side=Side.BUY, price_e2=99, total_quantity_e1=10
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=4,
                    message=SnapshotLevel(
                        index=3, side=Side.SELL, price_e2=101, total_quantity_e1=4
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=5,
                    message=SnapshotLevel(
                        index=4, side=Side.SELL, price_e2=102, total_quantity_e1=5
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=6,
                    message=SnapshotEnd(instrument_id=INSTRUMENT_ID),
                ),
            ],
            causes=ALSO_YOUR_APPLY_EVENT_AND_PUBLISH,
        )

    def test_an_empty_book_still_makes_a_snapshot(self) -> None:
        """A listener that joins a quiet feed with an empty book needs a snapshot too:
        it is what tells it the book is empty."""
        public_book = PublicBook()
        incremental_channel = IncrementalChannel(SNAPSHOT_CONFIG)
        snapshot_channel = SnapshotChannel(
            SNAPSHOT_CONFIG,
            public_book=public_book,
            incremental_channel=incremental_channel,
        )

        snapshot = snapshot_channel._make_snapshot_messages()

        assert_events(
            snapshot,
            [
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=1,
                    message=SnapshotBegin(
                        instrument_id=INSTRUMENT_ID, valid_as_of=0, level_count=0
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=2,
                    message=SnapshotEnd(instrument_id=INSTRUMENT_ID),
                ),
            ],
        )

    def test_a_snapshot_uses_up_no_incremental_sequence_number(self) -> None:
        public_book = PublicBook()
        incremental_channel = IncrementalChannel(SNAPSHOT_CONFIG)
        snapshot_channel = SnapshotChannel(
            SNAPSHOT_CONFIG,
            public_book=public_book,
            incremental_channel=incremental_channel,
        )
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )
        incremental_channel.publish(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
        )
        snapshot_channel._make_snapshot_messages()

        channel_messages_after_the_snapshot = incremental_channel.publish(
            [
                order_rested(
                    B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=4
                )
            ],
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=14)],
        )

        assert_events(
            channel_messages_after_the_snapshot,
            [
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=2,
                    message=Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=101,
                        new_total_quantity_e1=14,
                    ),
                )
            ],
            causes=ALSO_YOUR_APPLY_EVENT_AND_PUBLISH,
        )


class Test_SnapshotChannel_on_time:
    def test_the_first_call_sends_no_snapshot(self) -> None:
        """There is no earlier time to measure the interval from, so the first call
        only starts the clock."""
        public_book = PublicBook()
        incremental_channel = IncrementalChannel(SNAPSHOT_CONFIG)
        snapshot_channel = SnapshotChannel(
            SNAPSHOT_CONFIG,
            public_book=public_book,
            incremental_channel=incremental_channel,
        )

        channel_messages = snapshot_channel.on_time(SNAPSHOT_INTERVAL_NS)

        assert_events(channel_messages, [])

    def test_a_snapshot_goes_out_once_per_interval_not_once_per_call(self) -> None:
        """The gateway calls on_time every cycle. A snapshot channel that forgets when it
        last sent a snapshot sends the whole book on every cycle once the first is due."""
        public_book = PublicBook()
        incremental_channel = IncrementalChannel(SNAPSHOT_CONFIG)
        snapshot_channel = SnapshotChannel(
            SNAPSHOT_CONFIG,
            public_book=public_book,
            incremental_channel=incremental_channel,
        )
        snapshot_channel.on_time(0)

        channel_messages = (
            snapshot_channel.on_time(SNAPSHOT_INTERVAL_NS)
            + snapshot_channel.on_time(1_500)
            + snapshot_channel.on_time(2 * SNAPSHOT_INTERVAL_NS)
        )

        assert_events(
            channel_messages,
            [
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=1,
                    message=SnapshotBegin(
                        instrument_id=INSTRUMENT_ID, valid_as_of=0, level_count=0
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=2,
                    message=SnapshotEnd(instrument_id=INSTRUMENT_ID),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=3,
                    message=SnapshotBegin(
                        instrument_id=INSTRUMENT_ID, valid_as_of=0, level_count=0
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.SNAPSHOT,
                    sequence_number=4,
                    message=SnapshotEnd(instrument_id=INSTRUMENT_ID),
                ),
            ],
        )
