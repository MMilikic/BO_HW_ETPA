"""status_replies.py, an extension: the replies to a status request."""

from exchange.engine.orders import Order
from exchange.extensions import Extension
from exchange.publisher.outbound_messages import ParticipantMessage
from exchange.publisher.status_replies import make_order_status_messages
from helpers.assertions import assert_events
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, make_client_order_id
from protocol import messages
from protocol.types import OrderState, OrderType, Side

EXTENSION = Extension.ORDER_STATUS


def test_each_order_becomes_an_order_status_then_a_request_complete() -> None:
    orders = [
        Order(
            exchange_order_id=1,
            participant_id=A,
            client_order_id=make_client_order_id("A-1"),
            instrument_id=INSTRUMENT_ID,
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            price_e2=100,
            total_e1=10,
            filled_e1=4,
            remaining_e1=6,
            state=OrderState.OPEN,
        ),
        Order(
            exchange_order_id=2,
            participant_id=A,
            client_order_id=make_client_order_id("A-2"),
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=101,
            total_e1=5,
            filled_e1=5,
            remaining_e1=0,
            state=OrderState.FILLED,
        ),
    ]

    participant_messages = make_order_status_messages(
        orders, participant_id=A, request_id=3
    )

    assert_events(
        participant_messages,
        [
            ParticipantMessage(
                participant_id=A,
                message=messages.OrderStatus(
                    request_id=3,
                    client_order_id=make_client_order_id("A-1"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=1,
                    side=Side.BUY,
                    state=OrderState.OPEN,
                    price_e2=100,
                    quantity_e1=10,
                    filled_e1=4,
                    remaining_e1=6,
                ),
            ),
            ParticipantMessage(
                participant_id=A,
                message=messages.OrderStatus(
                    request_id=3,
                    client_order_id=make_client_order_id("A-2"),
                    instrument_id=INSTRUMENT_ID,
                    exchange_order_id=2,
                    side=Side.SELL,
                    state=OrderState.FILLED,
                    price_e2=101,
                    quantity_e1=5,
                    filled_e1=5,
                    remaining_e1=0,
                ),
            ),
            ParticipantMessage(
                participant_id=A,
                message=messages.RequestComplete(request_id=3, reply_count=2),
            ),
        ],
    )
