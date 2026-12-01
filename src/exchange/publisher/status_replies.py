"""The replies to a status request: what has become of each of a participant's orders.

A participant that has lost track of its orders, after a crash or a lost connection,
asks for them. The venue replies with an OrderStatus for each order the participant has
had, open or finished, then a RequestComplete that says how many came before it.

Simplified: a real venue lets a participant ask about one order, or a few. Here it is
every order or none.
"""

from collections.abc import Sequence

from exchange.engine.orders import Order
from exchange.publisher.outbound_messages import ParticipantMessage
from protocol import messages  # noqa: F401
from protocol.types import ParticipantId, RequestId


def make_order_status_messages(
    orders: Sequence[Order], *, participant_id: ParticipantId, request_id: RequestId
) -> list[ParticipantMessage]:
    """The replies to status request `request_id`, each in a ParticipantMessage to
    `participant_id`: an OrderStatus for each of `orders`, in the order given, then a
    RequestComplete."""
    messages_: list[ParticipantMessage] = [
        _make_order_status(order, participant_id=participant_id, request_id=request_id)
        for order in orders
    ]
    messages_.append(
        ParticipantMessage(
            participant_id=participant_id,
            message=messages.RequestComplete(
                request_id=request_id, reply_count=len(orders)
            ),
        )
    )
    return messages_
    # TODO L2, extension: implement this function - optional
    # Write `_make_order_status` first.
    # raise NotImplementedError("L2: make_order_status_messages is yours to write")


def _make_order_status(
    order: Order, *, participant_id: ParticipantId, request_id: RequestId
) -> ParticipantMessage:
    """The OrderStatus about `order` that replies to status request `request_id`,
    addressed to `participant_id`."""
    quantity = order.filled_e1 + order.remaining_e1
    status = messages.OrderStatus(
        request_id=request_id,
        client_order_id=order.client_order_id,
        instrument_id=order.instrument_id,
        exchange_order_id=order.exchange_order_id,
        filled_e1=order.filled_e1,
        remaining_e1=order.remaining_e1,
        quantity_e1=quantity,
        side=order.side,
        price_e2=order.price_e2,
        state=order.state,
    )
    return ParticipantMessage(participant_id=participant_id, message=status)
    # TODO L2, extension: implement this function - optional
    # raise NotImplementedError("L2: _make_order_status is yours to write")
