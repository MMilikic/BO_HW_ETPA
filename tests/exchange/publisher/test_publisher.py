"""publisher.py: who hears what about each command, and in which order.

The engine's events are written out in full, as the engine would emit them for the
input each test names, because the publisher passes every field on to someone.
"""

from dataclasses import replace
from typing import get_args, get_type_hints

from exchange import events
from exchange.config import make_publisher_config
from exchange.publisher.outbound_messages import (
    ChannelMessage,
    FeedChannel,
    ParticipantMessage,
)
from exchange.publisher.publisher import Publisher
from helpers.assertions import assert_events
from helpers.configs import CONFIG, LONGER_THAN_ANY_TEST_NS
from helpers.events import order_accepted, order_rested
from helpers.feed import participant_identity_fields
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, B, make_client_order_id
from helpers.times import RECEIVED_WALL_CLOCK_NS, SEQUENCED_WALL_CLOCK_NS
from protocol import messages
from protocol.types import (
    ExchangeOrderId,
    Liquidity,
    ParticipantId,
    Price,
    Quantity,
    RequestId,
    Side,
    TradeId,
)

FEED_HEARTBEAT_INTERVAL_NS = 1_000

# What the publisher puts on the feed for a command comes from two of the student's
# functions, which a failure here names.
YOUR_FEED_CODE = (
    "The feed's messages come from your code: the public book's apply gives the price "
    "levels the events changed, and the incremental channel's publish turns those "
    "levels and the trades into messages, each with the next number."
)

# No test but the snapshot's own sets off a snapshot.
PUBLISHER_CONFIG = replace(
    make_publisher_config(CONFIG),
    feed_heartbeat_interval_ns=FEED_HEARTBEAT_INTERVAL_NS,
    snapshot_interval_ns=LONGER_THAN_ANY_TEST_NS,
)

SNAPSHOT_INTERVAL_NS = 1_000

SNAPSHOT_CONFIG = replace(
    make_publisher_config(CONFIG),
    snapshot_interval_ns=SNAPSHOT_INTERVAL_NS,
    feed_heartbeat_interval_ns=LONGER_THAN_ANY_TEST_NS,
)


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_FeedMessage:
    def test_nothing_on_the_feed_carries_a_participant_identity(self) -> None:
        feed_message_classes = get_args(get_type_hints(ChannelMessage)["message"])

        identity_fields = []
        for message_class in (ChannelMessage, *feed_message_classes):
            for field_name in participant_identity_fields(message_class):
                identity_fields.append(f"{message_class.__name__}.{field_name}")

        assert identity_fields == [], (
            f"the feed is for everyone, so nothing on it may say who traded, but "
            f"{identity_fields} could"
        )


class Test_consume:
    def test_one_trade_becomes_two_fills_then_a_public_trade_then_a_delta(self) -> None:
        publisher = Publisher(PUBLISHER_CONFIG)
        rest_an_ask(
            publisher,
            A,
            exchange_order_id=1,
            price_e2=101,
            total_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        rest_an_ask(
            publisher,
            A,
            exchange_order_id=2,
            price_e2=102,
            total_e1=5,
            request_id=2,
            client_order_id="A-2",
        )

        b_buys_4_at_101: list[events.Event] = [
            events.OrderAccepted(
                participant_id=B,
                request_id=1,
                client_order_id=make_client_order_id("B-1"),
                exchange_order_id=3,
                instrument_id=INSTRUMENT_ID,
                side=Side.BUY,
                price_e2=101,
                total_e1=4,
                received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
            ),
            events.Trade(
                trade_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=101,
                quantity_e1=4,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                maker_participant_id=A,
                maker_client_order_id=make_client_order_id("A-1"),
                maker_exchange_order_id=1,
                maker_remaining_e1=6,
                taker_participant_id=B,
                taker_client_order_id=make_client_order_id("B-1"),
                taker_exchange_order_id=3,
                taker_remaining_e1=0,
            ),
        ]
        outbound_messages = publisher.consume(b_buys_4_at_101)

        assert_events(
            outbound_messages,
            [
                ParticipantMessage(
                    participant_id=B,
                    message=messages.OrderAccepted(
                        request_id=1,
                        client_order_id=make_client_order_id("B-1"),
                        exchange_order_id=3,
                        instrument_id=INSTRUMENT_ID,
                        side=Side.BUY,
                        price_e2=101,
                        quantity_e1=4,
                        received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
                    ),
                ),
                ParticipantMessage(
                    participant_id=B,
                    message=fill(
                        client_order_id="B-1",
                        exchange_order_id=3,
                        trade_id=1,
                        price_e2=101,
                        quantity_e1=4,
                        remaining_e1=0,
                        liquidity=Liquidity.TAKER,
                    ),
                ),
                ParticipantMessage(
                    participant_id=A,
                    message=fill(
                        client_order_id="A-1",
                        exchange_order_id=1,
                        trade_id=1,
                        price_e2=101,
                        quantity_e1=4,
                        remaining_e1=6,
                        liquidity=Liquidity.MAKER,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=3,
                    message=messages.PublicTrade(
                        instrument_id=INSTRUMENT_ID,
                        trade_id=1,
                        price_e2=101,
                        quantity_e1=4,
                        aggressor_side=Side.BUY,
                        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=4,
                    message=messages.Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=101,
                        new_total_quantity_e1=6,
                    ),
                ),
            ],
            causes=YOUR_FEED_CODE,
        )

    def test_two_trades_at_one_level_make_two_public_trades_and_one_delta(self) -> None:
        publisher = Publisher(PUBLISHER_CONFIG)
        rest_an_ask(
            publisher,
            A,
            exchange_order_id=1,
            price_e2=101,
            total_e1=3,
            request_id=1,
            client_order_id="A-1",
        )
        rest_an_ask(
            publisher,
            A,
            exchange_order_id=2,
            price_e2=101,
            total_e1=4,
            request_id=2,
            client_order_id="A-2",
        )

        b_buys_7_at_101: list[events.Event] = [
            events.OrderAccepted(
                participant_id=B,
                request_id=1,
                client_order_id=make_client_order_id("B-1"),
                exchange_order_id=3,
                instrument_id=INSTRUMENT_ID,
                side=Side.BUY,
                price_e2=101,
                total_e1=7,
                received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
            ),
            events.Trade(
                trade_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=101,
                quantity_e1=3,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                maker_participant_id=A,
                maker_client_order_id=make_client_order_id("A-1"),
                maker_exchange_order_id=1,
                maker_remaining_e1=0,
                taker_participant_id=B,
                taker_client_order_id=make_client_order_id("B-1"),
                taker_exchange_order_id=3,
                taker_remaining_e1=4,
            ),
            events.Trade(
                trade_id=2,
                instrument_id=INSTRUMENT_ID,
                price_e2=101,
                quantity_e1=4,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                maker_participant_id=A,
                maker_client_order_id=make_client_order_id("A-2"),
                maker_exchange_order_id=2,
                maker_remaining_e1=0,
                taker_participant_id=B,
                taker_client_order_id=make_client_order_id("B-1"),
                taker_exchange_order_id=3,
                taker_remaining_e1=0,
            ),
        ]
        outbound_messages = publisher.consume(b_buys_7_at_101)

        assert_events(
            outbound_messages,
            [
                ParticipantMessage(
                    participant_id=B,
                    message=messages.OrderAccepted(
                        request_id=1,
                        client_order_id=make_client_order_id("B-1"),
                        exchange_order_id=3,
                        instrument_id=INSTRUMENT_ID,
                        side=Side.BUY,
                        price_e2=101,
                        quantity_e1=7,
                        received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
                    ),
                ),
                ParticipantMessage(
                    participant_id=B,
                    message=fill(
                        client_order_id="B-1",
                        exchange_order_id=3,
                        trade_id=1,
                        price_e2=101,
                        quantity_e1=3,
                        remaining_e1=4,
                        liquidity=Liquidity.TAKER,
                    ),
                ),
                ParticipantMessage(
                    participant_id=A,
                    message=fill(
                        client_order_id="A-1",
                        exchange_order_id=1,
                        trade_id=1,
                        price_e2=101,
                        quantity_e1=3,
                        remaining_e1=0,
                        liquidity=Liquidity.MAKER,
                    ),
                ),
                ParticipantMessage(
                    participant_id=B,
                    message=fill(
                        client_order_id="B-1",
                        exchange_order_id=3,
                        trade_id=2,
                        price_e2=101,
                        quantity_e1=4,
                        remaining_e1=0,
                        liquidity=Liquidity.TAKER,
                    ),
                ),
                ParticipantMessage(
                    participant_id=A,
                    message=fill(
                        client_order_id="A-2",
                        exchange_order_id=2,
                        trade_id=2,
                        price_e2=101,
                        quantity_e1=4,
                        remaining_e1=0,
                        liquidity=Liquidity.MAKER,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=3,
                    message=messages.PublicTrade(
                        instrument_id=INSTRUMENT_ID,
                        trade_id=1,
                        price_e2=101,
                        quantity_e1=3,
                        aggressor_side=Side.BUY,
                        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=4,
                    message=messages.PublicTrade(
                        instrument_id=INSTRUMENT_ID,
                        trade_id=2,
                        price_e2=101,
                        quantity_e1=4,
                        aggressor_side=Side.BUY,
                        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                    ),
                ),
                ChannelMessage(
                    channel=FeedChannel.INCREMENTAL,
                    sequence_number=5,
                    message=messages.Delta(
                        instrument_id=INSTRUMENT_ID,
                        side=Side.SELL,
                        price_e2=101,
                        new_total_quantity_e1=0,
                    ),
                ),
            ],
            causes=YOUR_FEED_CODE,
        )


class Test_on_time:
    def test_nothing_is_sent_before_anything_is_due(self) -> None:
        publisher = Publisher(PUBLISHER_CONFIG)

        outbound_messages = publisher.on_time(0) + publisher.on_time(
            FEED_HEARTBEAT_INTERVAL_NS - 1
        )

        assert_events(
            outbound_messages,
            [],
            causes="Your incremental channel's on_time and your snapshot channel's "
            "on_time each send nothing on their first call, and wait an interval "
            "after it.",
        )

    def test_a_heartbeat_leaves_the_state_unchanged(self) -> None:
        publisher = Publisher(PUBLISHER_CONFIG)
        rest_an_ask(
            publisher,
            A,
            exchange_order_id=1,
            price_e2=101,
            total_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        state_before = publisher.render_state()

        publisher.on_time(0)
        heartbeat_messages = publisher.on_time(FEED_HEARTBEAT_INTERVAL_NS)

        assert heartbeat_messages != [], (
            "on_time past the interval should have sent a heartbeat: your incremental "
            "channel's on_time sends it"
        )
        assert publisher.render_state() == state_before, (
            "on_time sent a heartbeat and changed the rendered state; a replay never "
            "calls on_time, so what on_time keeps must stay out of the rendered state. A "
            "heartbeat that took a sequence number would change it"
        )

    def test_a_snapshot_leaves_the_state_unchanged(self) -> None:
        publisher = Publisher(SNAPSHOT_CONFIG)
        publisher.consume(
            [
                order_accepted(
                    A,
                    Side.SELL,
                    exchange_order_id=1,
                    price_e2=101,
                    total_e1=10,
                    request_id=1,
                ),
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                ),
            ]
        )
        state_before = publisher.render_state()

        publisher.on_time(0)
        snapshot_messages = publisher.on_time(SNAPSHOT_INTERVAL_NS)

        assert snapshot_messages != [], (
            "on_time past the interval should have sent a snapshot: your snapshot "
            "channel's on_time sends it, made by your _make_snapshot_messages"
        )
        assert publisher.render_state() == state_before, (
            "on_time sent a snapshot and changed the rendered state; a replay never calls "
            "on_time, so what on_time keeps must stay out of the rendered state: the "
            "snapshot channel's sequence number and the time of the last snapshot"
        )


class Test_render_state:
    def test_the_state_differs_when_the_book_differs(self) -> None:
        publisher = Publisher(PUBLISHER_CONFIG)
        rest_an_ask(
            publisher,
            A,
            exchange_order_id=1,
            price_e2=101,
            total_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        smaller_publisher = Publisher(PUBLISHER_CONFIG)
        rest_an_ask(
            smaller_publisher,
            A,
            exchange_order_id=1,
            price_e2=101,
            total_e1=9,
            request_id=1,
            client_order_id="A-1",
        )

        assert smaller_publisher.render_state() != publisher.render_state(), (
            "two publishers whose books differ in one level's total must render "
            "differently; the publisher's book is filled by your public book's apply"
        )


def rest_an_ask(
    publisher: Publisher,
    participant_id: ParticipantId,
    *,
    exchange_order_id: ExchangeOrderId,
    price_e2: Price,
    total_e1: Quantity,
    request_id: RequestId,
    client_order_id: str,
) -> None:
    """The publisher consumes what the engine emits when an ask that crosses nothing
    arrives: its acceptance, and the order resting."""
    publisher.consume(
        [
            events.OrderAccepted(
                participant_id=participant_id,
                request_id=request_id,
                client_order_id=make_client_order_id(client_order_id),
                exchange_order_id=exchange_order_id,
                instrument_id=INSTRUMENT_ID,
                side=Side.SELL,
                price_e2=price_e2,
                total_e1=total_e1,
                received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
            ),
            events.OrderRested(
                participant_id=participant_id,
                exchange_order_id=exchange_order_id,
                instrument_id=INSTRUMENT_ID,
                side=Side.SELL,
                price_e2=price_e2,
                remaining_e1=total_e1,
                queue_ahead_quantity_e1=0,
            ),
        ]
    )


def fill(
    *,
    client_order_id: str,
    exchange_order_id: ExchangeOrderId,
    trade_id: TradeId,
    price_e2: Price,
    quantity_e1: Quantity,
    remaining_e1: Quantity,
    liquidity: Liquidity,
) -> messages.Fill:
    return messages.Fill(
        client_order_id=make_client_order_id(client_order_id),
        instrument_id=INSTRUMENT_ID,
        exchange_order_id=exchange_order_id,
        trade_id=trade_id,
        price_e2=price_e2,
        quantity_e1=quantity_e1,
        remaining_e1=remaining_e1,
        liquidity=liquidity,
        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
    )
