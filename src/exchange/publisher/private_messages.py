"""What each participant hears about its own orders.

Events become the private messages the venue sends over order entry, each in a
`ParticipantMessage` that names the participant it goes to. Each message traces to one
event. The replies to a status request are built from the engine's orders instead, in
`status_replies.py`.

The public trade is built from the same event by the feed. Neither it nor the
`ChannelMessage` that carries it has a field for a participant, so keeping it anonymous
does not depend on anyone remembering to leave a name off: there is nowhere to put
one.
"""

from typing import assert_never

from exchange import events
from exchange.publisher.outbound_messages import ParticipantMessage
from protocol import messages
from protocol.types import Liquidity


def participant_messages_from(event: events.Event) -> list[ParticipantMessage]:
    """The messages `event` becomes, each for the one participant it concerns.

    A Trade becomes two fills, the taker's first: its order is the one that has
    just arrived.
    """
    if isinstance(event, events.OrderAccepted):
        return [_order_accepted_from(event)]
    if isinstance(event, events.OrderRested):
        return []
    if isinstance(event, events.Trade):
        return [_taker_fill_from(event), _maker_fill_from(event)]
    if isinstance(
        event, events.OrderCancelledFromBook | events.OrderCancelledInMatching
    ):
        return [_order_cancelled_from(event)]
    if isinstance(
        event,
        events.OrderModifiedRetainingPriority | events.OrderModifiedLosingPriority,
    ):
        return [_order_modified_from(event)]
    if isinstance(event, events.CommandRejected):
        return [_request_rejected_from(event)]
    if isinstance(event, events.CommandCompleted):
        return [_request_complete_from(event)]
    assert_never(event)


def _order_accepted_from(event: events.OrderAccepted) -> ParticipantMessage:
    return ParticipantMessage(
        participant_id=event.participant_id,
        message=messages.OrderAccepted(
            request_id=event.request_id,
            client_order_id=event.client_order_id,
            exchange_order_id=event.exchange_order_id,
            instrument_id=event.instrument_id,
            side=event.side,
            price_e2=event.price_e2,
            quantity_e1=event.total_e1,
            received_wall_clock_ns=event.received_wall_clock_ns,
        ),
    )


def _taker_fill_from(trade: events.Trade) -> ParticipantMessage:
    return ParticipantMessage(
        participant_id=trade.taker_participant_id,
        message=messages.Fill(
            client_order_id=trade.taker_client_order_id,
            instrument_id=trade.instrument_id,
            exchange_order_id=trade.taker_exchange_order_id,
            trade_id=trade.trade_id,
            price_e2=trade.price_e2,
            quantity_e1=trade.quantity_e1,
            remaining_e1=trade.taker_remaining_e1,
            liquidity=Liquidity.TAKER,
            trade_wall_clock_ns=trade.trade_wall_clock_ns,
        ),
    )


def _maker_fill_from(trade: events.Trade) -> ParticipantMessage:
    return ParticipantMessage(
        participant_id=trade.maker_participant_id,
        message=messages.Fill(
            client_order_id=trade.maker_client_order_id,
            instrument_id=trade.instrument_id,
            exchange_order_id=trade.maker_exchange_order_id,
            trade_id=trade.trade_id,
            price_e2=trade.price_e2,
            quantity_e1=trade.quantity_e1,
            remaining_e1=trade.maker_remaining_e1,
            liquidity=Liquidity.MAKER,
            trade_wall_clock_ns=trade.trade_wall_clock_ns,
        ),
    )


def _order_cancelled_from(
    event: events.OrderCancelledFromBook | events.OrderCancelledInMatching,
) -> ParticipantMessage:
    return ParticipantMessage(
        participant_id=event.participant_id,
        message=messages.OrderCancelled(
            request_id=event.request_id,
            client_order_id=event.client_order_id,
            instrument_id=event.instrument_id,
            exchange_order_id=event.exchange_order_id,
            cancelled_e1=event.cancelled_e1,
            reason_code=event.reason_code,
        ),
    )


def _order_modified_from(
    event: events.OrderModifiedRetainingPriority | events.OrderModifiedLosingPriority,
) -> ParticipantMessage:
    return ParticipantMessage(
        participant_id=event.participant_id,
        message=messages.OrderModified(
            request_id=event.request_id,
            client_order_id=event.client_order_id,
            instrument_id=event.instrument_id,
            exchange_order_id=event.exchange_order_id,
            price_e2=event.price_e2,
            quantity_e1=event.total_e1,
            is_priority_retained=isinstance(
                event, events.OrderModifiedRetainingPriority
            ),
        ),
    )


def _request_rejected_from(event: events.CommandRejected) -> ParticipantMessage:
    return ParticipantMessage(
        participant_id=event.participant_id,
        message=messages.RequestRejected(
            request_id=event.request_id,
            client_order_id=event.client_order_id,
            instrument_id=event.instrument_id,
            reason_code=event.reason_code,
        ),
    )


def _request_complete_from(event: events.CommandCompleted) -> ParticipantMessage:
    return ParticipantMessage(
        participant_id=event.participant_id,
        message=messages.RequestComplete(
            request_id=event.request_id, reply_count=event.reply_count
        ),
    )
