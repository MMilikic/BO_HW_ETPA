"""private_messages.py: what each participant is told about its own orders.

Each event is written out in full, because every field it carries either
reaches the participant's message or deliberately does not.
"""

from dataclasses import fields

import pytest

from exchange import events
from exchange.publisher.outbound_messages import ParticipantMessage
from exchange.publisher.private_messages import participant_messages_from
from helpers.assertions import assert_events
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, B, make_client_order_id
from helpers.times import RECEIVED_WALL_CLOCK_NS, SEQUENCED_WALL_CLOCK_NS
from protocol import messages
from protocol.types import (
    Liquidity,
    ReasonCode,
    Side,
)

RETAINED_AND_LOST_PRIORITY = [
    pytest.param(
        events.OrderModifiedRetainingPriority(
            participant_id=A,
            request_id=2,
            client_order_id=make_client_order_id("A-1"),
            exchange_order_id=1,
            instrument_id=INSTRUMENT_ID,
            price_e2=100,
            total_e1=8,
            remaining_e1=8,
        ),
        True,
        id="retained its priority",
    ),
    pytest.param(
        events.OrderModifiedLosingPriority(
            participant_id=A,
            request_id=2,
            client_order_id=make_client_order_id("A-1"),
            exchange_order_id=1,
            instrument_id=INSTRUMENT_ID,
            price_e2=100,
            total_e1=8,
        ),
        False,
        id="lost its priority",
    ),
]


def test_a_trade_becomes_two_fills_with_the_takers_first() -> None:
    trade = events.Trade(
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
        taker_exchange_order_id=2,
        taker_remaining_e1=0,
    )

    fills = participant_messages_from(trade)

    assert_events(
        fills,
        [
            ParticipantMessage(
                participant_id=B,
                message=messages.Fill(
                    client_order_id=make_client_order_id("B-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=2,
                    trade_id=1,
                    price_e2=101,
                    quantity_e1=4,
                    remaining_e1=0,
                    liquidity=Liquidity.TAKER,
                    trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                ),
            ),
            ParticipantMessage(
                participant_id=A,
                message=messages.Fill(
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=1,
                    trade_id=1,
                    price_e2=101,
                    quantity_e1=4,
                    remaining_e1=6,
                    liquidity=Liquidity.MAKER,
                    trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                ),
            ),
        ],
    )


def test_both_fills_carry_the_trades_id() -> None:
    trade = events.Trade(
        trade_id=7,
        instrument_id=INSTRUMENT_ID,
        price_e2=100,
        quantity_e1=10,
        aggressor_side=Side.BUY,
        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
        maker_participant_id=A,
        maker_client_order_id=make_client_order_id("A-1"),
        maker_exchange_order_id=1,
        maker_remaining_e1=0,
        taker_participant_id=B,
        taker_client_order_id=make_client_order_id("B-1"),
        taker_exchange_order_id=2,
        taker_remaining_e1=0,
    )

    fills = participant_messages_from(trade)

    assert_events(
        fills,
        [
            ParticipantMessage(
                participant_id=B,
                message=messages.Fill(
                    client_order_id=make_client_order_id("B-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=2,
                    trade_id=7,
                    price_e2=100,
                    quantity_e1=10,
                    remaining_e1=0,
                    liquidity=Liquidity.TAKER,
                    trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                ),
            ),
            ParticipantMessage(
                participant_id=A,
                message=messages.Fill(
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=1,
                    trade_id=7,
                    price_e2=100,
                    quantity_e1=10,
                    remaining_e1=0,
                    liquidity=Liquidity.MAKER,
                    trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                ),
            ),
        ],
    )


def test_the_aggressor_is_the_taker_and_the_resting_order_the_maker() -> None:
    """Here the seller is the aggressor. The bug is always making the buyer the taker,
    which swaps the two fills."""
    trade = events.Trade(
        trade_id=1,
        instrument_id=INSTRUMENT_ID,
        price_e2=100,
        quantity_e1=5,
        aggressor_side=Side.SELL,
        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
        maker_participant_id=B,
        maker_client_order_id=make_client_order_id("B-1"),
        maker_exchange_order_id=1,
        maker_remaining_e1=5,
        taker_participant_id=A,
        taker_client_order_id=make_client_order_id("A-1"),
        taker_exchange_order_id=2,
        taker_remaining_e1=0,
    )

    fills = participant_messages_from(trade)

    assert_events(
        fills,
        [
            ParticipantMessage(
                participant_id=A,
                message=messages.Fill(
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=2,
                    trade_id=1,
                    price_e2=100,
                    quantity_e1=5,
                    remaining_e1=0,
                    liquidity=Liquidity.TAKER,
                    trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                ),
            ),
            ParticipantMessage(
                participant_id=B,
                message=messages.Fill(
                    client_order_id=make_client_order_id("B-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=1,
                    trade_id=1,
                    price_e2=100,
                    quantity_e1=5,
                    remaining_e1=5,
                    liquidity=Liquidity.MAKER,
                    trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                ),
            ),
        ],
    )


def test_an_order_that_rests_tells_its_owner_nothing() -> None:
    order_rested = events.OrderRested(
        participant_id=A,
        exchange_order_id=1,
        instrument_id=INSTRUMENT_ID,
        side=Side.SELL,
        price_e2=101,
        remaining_e1=10,
        queue_ahead_quantity_e1=20,
    )

    outbound_messages = participant_messages_from(order_rested)

    assert_events(outbound_messages, [])


def test_no_message_that_a_participant_receives_carries_its_queue_position() -> None:
    core_events_one_of_each: list[events.Event] = [
        events.OrderAccepted(
            participant_id=A,
            request_id=1,
            client_order_id=make_client_order_id("A-1"),
            exchange_order_id=1,
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            price_e2=101,
            total_e1=10,
            received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
        ),
        events.OrderRested(
            participant_id=A,
            exchange_order_id=1,
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            price_e2=101,
            remaining_e1=10,
            queue_ahead_quantity_e1=20,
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
            taker_exchange_order_id=2,
            taker_remaining_e1=0,
        ),
        events.OrderModifiedRetainingPriority(
            participant_id=A,
            request_id=2,
            client_order_id=make_client_order_id("A-1"),
            exchange_order_id=1,
            instrument_id=INSTRUMENT_ID,
            price_e2=101,
            total_e1=8,
            remaining_e1=4,
        ),
        events.OrderModifiedLosingPriority(
            participant_id=A,
            request_id=6,
            client_order_id=make_client_order_id("A-1"),
            exchange_order_id=1,
            instrument_id=INSTRUMENT_ID,
            price_e2=102,
            total_e1=8,
        ),
        events.OrderCancelledInMatching(
            participant_id=B,
            request_id=2,
            client_order_id=make_client_order_id("B-2"),
            exchange_order_id=3,
            instrument_id=INSTRUMENT_ID,
            cancelled_e1=2,
            reason_code=ReasonCode.MARKET_REMAINDER,
        ),
        events.OrderCancelledFromBook(
            participant_id=A,
            request_id=3,
            client_order_id=make_client_order_id("A-1"),
            exchange_order_id=1,
            instrument_id=INSTRUMENT_ID,
            cancelled_e1=4,
            reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
        ),
        events.CommandRejected(
            participant_id=A,
            request_id=4,
            client_order_id=make_client_order_id("A-1"),
            instrument_id=INSTRUMENT_ID,
            reason_code=ReasonCode.ORDER_NOT_OPEN,
        ),
    ]

    outbound_messages: list[ParticipantMessage] = []
    for event in core_events_one_of_each:
        outbound_messages.extend(participant_messages_from(event))

    messages_with_queue_position = [
        type(participant_message.message).__name__
        for participant_message in outbound_messages
        if "queue_ahead_quantity_e1" in field_names(participant_message.message)
    ]

    assert messages_with_queue_position == [], (
        f"queue position never leaves the engine, but "
        f"{messages_with_queue_position} carry queue_ahead_quantity_e1"
    )


def test_the_reply_to_a_rejected_request_carries_its_request_id() -> None:
    command_rejected = events.CommandRejected(
        participant_id=A,
        request_id=9,
        client_order_id=make_client_order_id("A-1"),
        instrument_id=INSTRUMENT_ID,
        reason_code=ReasonCode.UNKNOWN_ORDER,
    )

    outbound_messages = participant_messages_from(command_rejected)

    assert_events(
        outbound_messages,
        [
            ParticipantMessage(
                participant_id=A,
                message=messages.RequestRejected(
                    request_id=9,
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    reason_code=ReasonCode.UNKNOWN_ORDER,
                ),
            )
        ],
    )


def test_a_cancel_that_a_participant_asked_for_carries_its_request_id() -> None:
    order_cancelled_from_book = events.OrderCancelledFromBook(
        participant_id=A,
        request_id=3,
        client_order_id=make_client_order_id("A-1"),
        exchange_order_id=1,
        instrument_id=INSTRUMENT_ID,
        cancelled_e1=6,
        reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
    )

    outbound_messages = participant_messages_from(order_cancelled_from_book)

    assert_events(
        outbound_messages,
        [
            ParticipantMessage(
                participant_id=A,
                message=messages.OrderCancelled(
                    request_id=3,
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=1,
                    cancelled_e1=6,
                    reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                ),
            )
        ],
    )


def test_a_cancel_in_matching_reaches_its_owner_as_any_cancel_does() -> None:
    order_cancelled_in_matching = events.OrderCancelledInMatching(
        participant_id=A,
        request_id=2,
        client_order_id=make_client_order_id("A-1"),
        exchange_order_id=1,
        instrument_id=INSTRUMENT_ID,
        cancelled_e1=7,
        reason_code=ReasonCode.IOC_REMAINDER,
    )

    outbound_messages = participant_messages_from(order_cancelled_in_matching)

    assert_events(
        outbound_messages,
        [
            ParticipantMessage(
                participant_id=A,
                message=messages.OrderCancelled(
                    request_id=2,
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=1,
                    cancelled_e1=7,
                    reason_code=ReasonCode.IOC_REMAINDER,
                ),
            )
        ],
    )


def test_an_acceptance_carries_the_gateways_arrival_time_unchanged() -> None:
    order_accepted = events.OrderAccepted(
        participant_id=A,
        request_id=1,
        client_order_id=make_client_order_id("A-1"),
        exchange_order_id=1,
        instrument_id=INSTRUMENT_ID,
        side=Side.BUY,
        price_e2=100,
        total_e1=10,
        received_wall_clock_ns=1_234_567_890,
    )

    outbound_messages = participant_messages_from(order_accepted)

    assert_events(
        outbound_messages,
        [
            ParticipantMessage(
                participant_id=A,
                message=messages.OrderAccepted(
                    request_id=1,
                    client_order_id=make_client_order_id("A-1"),
                    exchange_order_id=1,
                    instrument_id=INSTRUMENT_ID,
                    side=Side.BUY,
                    price_e2=100,
                    quantity_e1=10,
                    received_wall_clock_ns=1_234_567_890,
                ),
            )
        ],
    )


@pytest.mark.parametrize(
    ("order_modified", "is_priority_retained"), RETAINED_AND_LOST_PRIORITY
)
def test_a_modify_says_whether_the_order_retained_its_priority(
    order_modified: events.OrderModifiedRetainingPriority
    | events.OrderModifiedLosingPriority,
    is_priority_retained: bool,
) -> None:
    outbound_messages = participant_messages_from(order_modified)

    assert_events(
        outbound_messages,
        [
            ParticipantMessage(
                participant_id=A,
                message=messages.OrderModified(
                    request_id=2,
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=1,
                    price_e2=100,
                    quantity_e1=8,
                    is_priority_retained=is_priority_retained,
                ),
            )
        ],
    )


def field_names(message: messages.Message) -> list[str]:
    return [field.name for field in fields(message)]
