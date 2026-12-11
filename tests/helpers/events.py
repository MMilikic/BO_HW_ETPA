"""Builders for events, for the tests of the feed and the public book, which never
read a client order id."""

from exchange import events
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import make_client_order_id
from helpers.times import RECEIVED_WALL_CLOCK_NS, SEQUENCED_WALL_CLOCK_NS
from protocol.types import (
    ClientOrderId,
    ExchangeOrderId,
    ParticipantId,
    Price,
    Quantity,
    ReasonCode,
    RequestId,
    Side,
    TradeId,
)


def order_accepted(
    participant_id: ParticipantId,
    side: Side,
    *,
    exchange_order_id: ExchangeOrderId,
    price_e2: Price,
    total_e1: Quantity,
    request_id: RequestId,
) -> events.OrderAccepted:
    return events.OrderAccepted(
        participant_id=participant_id,
        request_id=request_id,
        client_order_id=derived_client_order_id(exchange_order_id),
        exchange_order_id=exchange_order_id,
        instrument_id=INSTRUMENT_ID,
        side=side,
        price_e2=price_e2,
        total_e1=total_e1,
        received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
    )


def order_rested(
    participant_id: ParticipantId,
    side: Side,
    *,
    exchange_order_id: ExchangeOrderId,
    price_e2: Price,
    remaining_e1: Quantity,
    queue_ahead_quantity_e1: Quantity = 0,
) -> events.OrderRested:
    """Its queue position defaults to the front."""
    return events.OrderRested(
        participant_id=participant_id,
        exchange_order_id=exchange_order_id,
        instrument_id=INSTRUMENT_ID,
        side=side,
        price_e2=price_e2,
        remaining_e1=remaining_e1,
        queue_ahead_quantity_e1=queue_ahead_quantity_e1,
    )


def trade(
    *,
    trade_id: TradeId,
    price_e2: Price,
    quantity_e1: Quantity,
    aggressor_side: Side,
    maker: ParticipantId,
    maker_exchange_order_id: ExchangeOrderId,
    maker_remaining_e1: Quantity,
    taker: ParticipantId,
    taker_exchange_order_id: ExchangeOrderId,
    taker_remaining_e1: Quantity,
) -> events.Trade:
    """At SEQUENCED_WALL_CLOCK_NS."""
    return events.Trade(
        trade_id=trade_id,
        instrument_id=INSTRUMENT_ID,
        price_e2=price_e2,
        quantity_e1=quantity_e1,
        aggressor_side=aggressor_side,
        trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
        maker_participant_id=maker,
        maker_client_order_id=derived_client_order_id(maker_exchange_order_id),
        maker_exchange_order_id=maker_exchange_order_id,
        maker_remaining_e1=maker_remaining_e1,
        taker_participant_id=taker,
        taker_client_order_id=derived_client_order_id(taker_exchange_order_id),
        taker_exchange_order_id=taker_exchange_order_id,
        taker_remaining_e1=taker_remaining_e1,
    )


def order_cancelled_from_book(
    participant_id: ParticipantId,
    *,
    exchange_order_id: ExchangeOrderId,
    cancelled_e1: Quantity,
    reason_code: ReasonCode,
    request_id: RequestId,
) -> events.OrderCancelledFromBook:
    return events.OrderCancelledFromBook(
        participant_id=participant_id,
        request_id=request_id,
        client_order_id=derived_client_order_id(exchange_order_id),
        exchange_order_id=exchange_order_id,
        instrument_id=INSTRUMENT_ID,
        cancelled_e1=cancelled_e1,
        reason_code=reason_code,
    )


def order_cancelled_in_matching(
    participant_id: ParticipantId,
    *,
    exchange_order_id: ExchangeOrderId,
    cancelled_e1: Quantity,
    reason_code: ReasonCode,
    request_id: RequestId,
) -> events.OrderCancelledInMatching:
    return events.OrderCancelledInMatching(
        participant_id=participant_id,
        request_id=request_id,
        client_order_id=derived_client_order_id(exchange_order_id),
        exchange_order_id=exchange_order_id,
        instrument_id=INSTRUMENT_ID,
        cancelled_e1=cancelled_e1,
        reason_code=reason_code,
    )


def order_modified_retaining_priority(
    participant_id: ParticipantId,
    *,
    exchange_order_id: ExchangeOrderId,
    price_e2: Price,
    total_e1: Quantity,
    remaining_e1: Quantity,
    request_id: RequestId,
) -> events.OrderModifiedRetainingPriority:
    return events.OrderModifiedRetainingPriority(
        participant_id=participant_id,
        request_id=request_id,
        client_order_id=derived_client_order_id(exchange_order_id),
        exchange_order_id=exchange_order_id,
        instrument_id=INSTRUMENT_ID,
        price_e2=price_e2,
        total_e1=total_e1,
        remaining_e1=remaining_e1,
    )


def order_modified_losing_priority(
    participant_id: ParticipantId,
    *,
    exchange_order_id: ExchangeOrderId,
    price_e2: Price,
    total_e1: Quantity,
    request_id: RequestId,
) -> events.OrderModifiedLosingPriority:
    return events.OrderModifiedLosingPriority(
        participant_id=participant_id,
        request_id=request_id,
        client_order_id=derived_client_order_id(exchange_order_id),
        exchange_order_id=exchange_order_id,
        instrument_id=INSTRUMENT_ID,
        price_e2=price_e2,
        total_e1=total_e1,
    )


def derived_client_order_id(exchange_order_id: ExchangeOrderId) -> ClientOrderId:
    """The client order id these builders give order `exchange_order_id`: `order-1`
    for order 1."""
    return make_client_order_id(f"order-{exchange_order_id}")
