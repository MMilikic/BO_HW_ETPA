"""The participant's own table of its orders, kept from what the venue says.

A participant does not see the venue's order store. What it knows about its orders is
what it sent and what the venue replied, and this table is exactly that: a row per
order, changed by each private message about it. It predicts nothing: a sent order is
pending until the venue replies, and a fill is recorded when it arrives,
not when the book looks as if it should trade.

A model: messages go in, and `get_rows()` is called whenever the table is drawn.

An order first heard of part way through its life has a row that shows only what has
been heard, until an OrderStatus, the reply to an OrderStatusRequest, fills in the
rest.

Simplified: a real client also keeps its position, what it has bought and sold, and
at the start of each day reconciles its orders and trades with the venue's records.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from protocol.messages import (
    Fill,
    FrameRejected,
    NewOrder,
    OrderAccepted,
    OrderCancelled,
    OrderModified,
    OrderStatus,
    RequestRejected,
    VenueToClientMessage,
)
from protocol.types import (
    ClientOrderId,
    ExchangeOrderId,
    OrderState,
    OrderType,
    Price,
    Quantity,
    RequestId,
    Side,
)


@dataclass(frozen=True, kw_only=True)
class OrderRow:
    """One order, as far as the participant has heard.

    A `state` of None is pending: sent, with no reply yet. The venue has no such
    state, since it never waits on itself, but every order a client sends is pending
    from its NewOrder until the venue replies. A field is None, too, when nothing heard
    says it: `exchange_order_id` until the order is accepted, and the side, price and
    quantities of an order first heard of part way through its life. So is the price
    of a market order until it is accepted: it is sent without one, and the venue
    chooses its protection price.
    """

    client_order_id: ClientOrderId
    exchange_order_id: ExchangeOrderId | None
    side: Side | None
    price_e2: Price | None
    quantity_e1: Quantity | None
    filled_e1: Quantity | None
    remaining_e1: Quantity | None
    state: OrderState | None


class Orders:
    """The participant's orders, in the order each was first sent or heard of."""

    def __init__(self) -> None:
        self._rows_by_client_order_id: dict[ClientOrderId, OrderRow] = {}
        self._pending_client_order_ids_by_request_id: dict[
            RequestId, ClientOrderId
        ] = {}

    def record_sent(self, new_order: NewOrder) -> None:
        """Record a NewOrder the program has just sent, as pending.

        Its `request_id` must be the session sequence number it went out under, as
        `make_request` makes it and `Connection.frame_request` enforces: a FrameRejected
        names a request by that number alone. An id already in the table leaves its
        row as it is: the venue refuses a second order under one id, and the first is
        still what it was.
        """
        if new_order.client_order_id in self._rows_by_client_order_id:
            return
        self._pending_client_order_ids_by_request_id[new_order.request_id] = (
            new_order.client_order_id
        )
        price_e2 = None
        if new_order.order_type is not OrderType.MARKET:
            price_e2 = new_order.price_e2
        self._rows_by_client_order_id[new_order.client_order_id] = OrderRow(
            client_order_id=new_order.client_order_id,
            exchange_order_id=None,
            side=new_order.side,
            price_e2=price_e2,
            quantity_e1=new_order.quantity_e1,
            filled_e1=0,
            remaining_e1=new_order.quantity_e1,
            state=None,
        )

    def apply(self, message: VenueToClientMessage) -> None:
        """Change the table as a message from the venue says.
        A message about no order, such as a LogonAccepted, changes nothing.
        """
        if isinstance(message, OrderAccepted):
            self._apply_accepted(message)
        elif isinstance(message, Fill):
            self._apply_fill(message)
        elif isinstance(message, OrderCancelled):
            self._apply_cancelled(message)
        elif isinstance(message, OrderModified):
            self._apply_modified(message)
        elif isinstance(message, OrderStatus):
            self._apply_status(message)
        elif isinstance(message, RequestRejected):
            self._apply_rejected(message)
        elif isinstance(message, FrameRejected):
            self._apply_frame_rejected(message)

    def get_rows(self) -> Sequence[OrderRow]:
        return list(self._rows_by_client_order_id.values())

    def _apply_accepted(self, order_accepted: OrderAccepted) -> None:
        self._pending_client_order_ids_by_request_id.pop(
            order_accepted.request_id, None
        )
        self._rows_by_client_order_id[order_accepted.client_order_id] = OrderRow(
            client_order_id=order_accepted.client_order_id,
            exchange_order_id=order_accepted.exchange_order_id,
            side=order_accepted.side,
            price_e2=order_accepted.price_e2,
            quantity_e1=order_accepted.quantity_e1,
            filled_e1=0,
            remaining_e1=order_accepted.quantity_e1,
            state=OrderState.OPEN,
        )

    def _apply_fill(self, fill: Fill) -> None:
        row = self._get_row_or_unknown(fill.client_order_id)
        filled_e1 = None
        if row.filled_e1 is not None:
            filled_e1 = row.filled_e1 + fill.quantity_e1
        state = OrderState.FILLED if fill.remaining_e1 == 0 else OrderState.OPEN
        self._rows_by_client_order_id[fill.client_order_id] = replace(
            row,
            exchange_order_id=fill.exchange_order_id,
            filled_e1=filled_e1,
            remaining_e1=fill.remaining_e1,
            state=state,
        )

    def _apply_cancelled(self, order_cancelled: OrderCancelled) -> None:
        row = self._get_row_or_unknown(order_cancelled.client_order_id)
        self._rows_by_client_order_id[order_cancelled.client_order_id] = replace(
            row,
            exchange_order_id=order_cancelled.exchange_order_id,
            remaining_e1=0,
            state=OrderState.CANCELLED,
        )

    def _apply_modified(self, order_modified: OrderModified) -> None:
        row = self._get_row_or_unknown(order_modified.client_order_id)
        remaining_e1 = None
        if row.filled_e1 is not None:
            remaining_e1 = order_modified.quantity_e1 - row.filled_e1
        self._rows_by_client_order_id[order_modified.client_order_id] = replace(
            row,
            exchange_order_id=order_modified.exchange_order_id,
            price_e2=order_modified.price_e2,
            quantity_e1=order_modified.quantity_e1,
            remaining_e1=remaining_e1,
            state=OrderState.OPEN,
        )

    def _apply_status(self, order_status: OrderStatus) -> None:
        row = self._get_row_or_unknown(order_status.client_order_id)
        self._rows_by_client_order_id[order_status.client_order_id] = replace(
            row,
            exchange_order_id=order_status.exchange_order_id,
            side=order_status.side,
            price_e2=order_status.price_e2,
            quantity_e1=order_status.quantity_e1,
            filled_e1=order_status.filled_e1,
            remaining_e1=order_status.remaining_e1,
            state=order_status.state,
        )

    def _apply_rejected(self, request_rejected: RequestRejected) -> None:
        self._pending_client_order_ids_by_request_id.pop(
            request_rejected.request_id, None
        )
        self._remove_if_pending(request_rejected.client_order_id)

    def _apply_frame_rejected(self, frame_rejected: FrameRejected) -> None:
        # No RequestRejected follows a FrameRejected, so without this the order would
        # stay pending forever.
        client_order_id = self._pending_client_order_ids_by_request_id.pop(
            frame_rejected.offending_sequence_number, None
        )
        if client_order_id is not None:
            self._remove_if_pending(client_order_id)

    def _remove_if_pending(self, client_order_id: ClientOrderId) -> None:
        row = self._rows_by_client_order_id.get(client_order_id)
        is_pending = row is not None and row.state is None
        if is_pending:
            # A rejected cancel or modify leaves its order as it was.
            del self._rows_by_client_order_id[client_order_id]

    def _get_row_or_unknown(self, client_order_id: ClientOrderId) -> OrderRow:
        """The order's row, or one that knows only its id, for an order never
        heard of."""
        row = self._rows_by_client_order_id.get(client_order_id)
        if row is not None:
            return row
        return OrderRow(
            client_order_id=client_order_id,
            exchange_order_id=None,
            side=None,
            price_e2=None,
            quantity_e1=None,
            filled_e1=None,
            remaining_e1=None,
            state=None,
        )
