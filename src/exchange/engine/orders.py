"""The order store keeps every order the venue has accepted, and the request id
registry keeps every request id it has seen.

We keep orders after they leave the book because a participant can ask what happened
to one, and "I don't know" is not a reply a venue gets to give. A cancel resent
after its order filled must hear "that order is no longer open", not "there is no such
order", and a participant reconciling after a reconnect asks about finished orders
too. So the store keeps finished orders; the book holds only what rests.

Two different ids live here. A request
id names something a participant asked for: every request carries a new one, and the
registry refuses one it has seen. A client order id names something that exists: the
order a NewOrder created, which later requests refer to.

Simplified: this venue forgets neither until it stops. A real one must forget both
eventually, or they would grow without end; one with a trading day forgets them when
the day ends.
"""

from dataclasses import dataclass, replace  # noqa: F401

from exchange.rendering import render_order, render_request_ids
from helpers.commands import new_order
from protocol.types import (
    ClientOrderId,
    ExchangeOrderId,
    InstrumentId,
    OrderState,
    OrderType,
    ParticipantId,
    Price,
    Quantity,
    ReasonCode,
    RequestId,
    Side,
)


@dataclass(frozen=True, kw_only=True)
class Order:
    """The venue's record of one order, from its acceptance on. A finished order's
    `remaining_e1` is 0. Frozen: the store replaces it with a new record, and never
    changes one."""

    exchange_order_id: ExchangeOrderId
    participant_id: ParticipantId
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    side: Side
    order_type: OrderType
    price_e2: Price
    total_e1: Quantity
    filled_e1: Quantity
    remaining_e1: Quantity
    state: OrderState


class OrderStore:
    """Every order accepted, open or finished; none is ever removed.

    A participant names an order by its client order id, and only its own: the same
    id from another participant names nothing here.

    Orders are kept in the order they were added, which is ascending exchange order id:
    the engine adds each order the moment it accepts it, with the next id.
    """

    def __init__(self) -> None:
        self._orders_by_exchange_order_id: dict[ExchangeOrderId, Order] = {}
        self._exchange_order_ids_by_client_order_id: dict[
            tuple[ParticipantId, ClientOrderId], ExchangeOrderId
        ] = {}
        self._exchange_order_ids_by_participant_id: dict[
            ParticipantId, list[ExchangeOrderId]
        ] = {}

    def add(self, order: Order) -> None:
        """Keep a newly accepted order, which must be OPEN with nothing filled.

        Raises ValueError if it is not, if its exchange order id is already in the
        store, or if its participant already has an order with its client order id.
        """
        if order.exchange_order_id in self._orders_by_exchange_order_id:
            raise ValueError(
                f"order {order.exchange_order_id} is already in the order store"
            )
        participant_and_client_order_id = (order.participant_id, order.client_order_id)
        if (
            participant_and_client_order_id
            in self._exchange_order_ids_by_client_order_id
        ):
            raise ValueError(
                "add should never receive an order with a client order id that its "
                "participant has already used, as a client order id names one order of "
                "one participant. If this error triggers, your has_client_order_id "
                "said the id was unused when it was not.\n"
                f"The order:\n{_render_order(order)}"
            )
        if (
            order.state is not OrderState.OPEN
            or order.filled_e1 != 0
            or order.remaining_e1 != order.total_e1
        ):
            raise ValueError(
                f"order {order.exchange_order_id} arrives {order.state.name} with "
                f"{order.filled_e1} filled and {order.remaining_e1} of "
                f"{order.total_e1} remaining; a new order is OPEN with nothing "
                f"filled"
            )
        self._orders_by_exchange_order_id[order.exchange_order_id] = order
        self._exchange_order_ids_by_client_order_id[participant_and_client_order_id] = (
            order.exchange_order_id
        )
        participant_exchange_order_ids = self._exchange_order_ids_by_participant_id.get(
            order.participant_id
        )
        if participant_exchange_order_ids is None:
            participant_exchange_order_ids = []
            self._exchange_order_ids_by_participant_id[order.participant_id] = (
                participant_exchange_order_ids
            )
        participant_exchange_order_ids.append(order.exchange_order_id)

    def has_client_order_id(
        self, participant_id: ParticipantId, client_order_id: ClientOrderId
    ) -> bool:
        """Whether this participant has already used `client_order_id`, for an order
        that is open or finished."""
        exchange_order_ids = self._exchange_order_ids_by_participant_id.get(
            participant_id, ()
        )
        for order_id in exchange_order_ids:
            exchange_order = self._orders_by_exchange_order_id.get(order_id)
            if exchange_order and exchange_order.client_order_id == client_order_id:
                return True
        return False

        # TODO L2: implement this function
        # raise NotImplementedError(
        #     "L2: OrderStore.has_client_order_id is yours to write"
        # )

    def find_open_order(
        self, participant_id: ParticipantId, client_order_id: ClientOrderId
    ) -> Order | ReasonCode:
        """The participant's open order with this client order id.

        UNKNOWN_ORDER if the participant never had an order with this id; ORDER_NOT_OPEN
        if it had one that has since filled or been cancelled.
        """
        exchange_order_id = self._exchange_order_ids_by_client_order_id.get(
            (participant_id, client_order_id)
        )
        if exchange_order_id is None:
            return ReasonCode.UNKNOWN_ORDER
        order = self._orders_by_exchange_order_id.get(exchange_order_id)
        order_state = order.state if order else None
        if order_state != OrderState.OPEN:
            return ReasonCode.ORDER_NOT_OPEN
        return order
        # TODO L2: implement this function
        # raise NotImplementedError("L2: OrderStore.find_open_order is yours to write")

    def get_order(self, exchange_order_id: ExchangeOrderId) -> Order:
        """The order, open or finished. Raises KeyError if it is not in the store."""
        order = self._orders_by_exchange_order_id.get(exchange_order_id)
        if order is None:
            raise KeyError(f"order {exchange_order_id} is not in the order store")
        return order

    def record_filled(
        self, exchange_order_id: ExchangeOrderId, quantity_e1: Quantity
    ) -> None:
        """Record that `quantity_e1` more of the order has traded: `filled_e1` grows
        and `remaining_e1` shrinks by it, and once nothing remains the order is FILLED.

        Raises ValueError if `quantity_e1` is 0 or less, if the order is not open, or if
        it has less than that left; KeyError if it is not in the store.
        """
        order = self._get_open_order(exchange_order_id)
        if quantity_e1 <= 0:
            raise ValueError(f"quantity {quantity_e1} is not positive")
        if order.remaining_e1 < quantity_e1:
            raise ValueError(
                f"order {exchange_order_id} has only {order.remaining_e1} remaining, "
                f"cannot fill {quantity_e1}"
            )
        new_remaining_e1 = order.remaining_e1 - quantity_e1
        new_order = replace(
            order,
            remaining_e1=new_remaining_e1,
            filled_e1=order.filled_e1 + quantity_e1,
            state=OrderState.FILLED if new_remaining_e1 == 0 else order.state,
        )
        self._orders_by_exchange_order_id[order.exchange_order_id] = new_order
        # TODO L2: implement this function
        # `_get_open_order` gives you the order, and raises for you if it is not
        # open. An `Order` is frozen, so you don't change it: `replace`, imported at
        # the top, makes a copy with the fields you name changed, as
        # `replace(order, price_e2=101)` is `order` with only its price changed. The
        # copy takes the old one's place in the store.
        # raise NotImplementedError("L2: OrderStore.record_filled is yours to write")

    def record_modified(
        self,
        exchange_order_id: ExchangeOrderId,
        *,
        price_e2: Price,
        total_e1: Quantity,
    ) -> Order:
        """Record that the order now has the price `price_e2` and a total of
        `total_e1`, which includes what has filled; its `remaining_e1` is then what of
        that total has not filled. Returns the record as modified.

        Raises ValueError if the order is not open, or if `total_e1` is not more than
        what has filled; KeyError if it is not in the store.
        """
        order = self._get_open_order(exchange_order_id)
        if total_e1 <= order.filled_e1:
            raise ValueError(
                f"order {exchange_order_id} has {order.filled_e1} filled, cannot "
                f"change total to {total_e1}"
            )
        new_remaining_e1 = total_e1 - order.filled_e1
        new_order = replace(
            order,
            price_e2=price_e2,
            total_e1=total_e1,
            remaining_e1=new_remaining_e1,
        )
        self._orders_by_exchange_order_id[order.exchange_order_id] = new_order
        return new_order

        # TODO L2: implement this function
        # Write `record_filled` first: the same ingredients do the work here.
        # raise NotImplementedError("L2: OrderStore.record_modified is yours to write")

    def record_cancelled(self, exchange_order_id: ExchangeOrderId) -> None:
        """Record that the order is cancelled: its state becomes CANCELLED and its
        `remaining_e1` 0, while what has filled stays.

        Raises ValueError if it is not open; KeyError if it is not in the store.
        """
        order = self._get_open_order(exchange_order_id)
        if order.state is not OrderState.OPEN:
            raise ValueError(f"order {exchange_order_id} is not open")
        new_order = replace(
            order,
            state=OrderState.CANCELLED,
            remaining_e1=0,
        )
        self._orders_by_exchange_order_id[exchange_order_id] = new_order

        # TODO L2: implement this function
        # raise NotImplementedError("L2: OrderStore.record_cancelled is yours to write")

    def get_open_orders(self, participant_id: ParticipantId) -> list[Order]:
        """The participant's open orders, in ascending exchange order id."""
        return [
            order
            for order in self.get_all_orders(participant_id)
            if order.state is OrderState.OPEN
        ]

    def get_all_orders(self, participant_id: ParticipantId) -> list[Order]:
        """Every order the participant has had, open or finished, in ascending
        exchange order id."""
        exchange_order_ids = self._exchange_order_ids_by_participant_id.get(
            participant_id, []
        )
        return [
            self._orders_by_exchange_order_id[exchange_order_id]
            for exchange_order_id in exchange_order_ids
        ]

    def render_state(self) -> str:
        """Every order, open or finished, one line each in ascending exchange order
        id, drawn by `rendering.render_order`."""
        lines = [
            _render_order(order) for order in self._orders_by_exchange_order_id.values()
        ]
        return "".join(lines)

    def _get_open_order(self, exchange_order_id: ExchangeOrderId) -> Order:
        """The order, which must be open. Raises KeyError if it is not in the store,
        and ValueError if it has filled or been cancelled."""
        order = self.get_order(exchange_order_id)
        if order.state is not OrderState.OPEN:
            raise ValueError(
                "record_filled, record_modified and record_cancelled should never be "
                "called for an order that has finished, as an order is finished once "
                "it has filled or been cancelled, and nothing more can happen to it. "
                "If this error triggers, either your record_filled or record_cancelled "
                "finished it too early, or your matching code traded or cancelled it "
                "after it had finished.\n"
                f"The order:\n{_render_order(order)}"
            )
        return order


class RequestIdRegistry:
    """Every request id each participant has sent the engine, so a request sent twice
    is acted on once. An id is kept even when its request is then rejected."""

    def __init__(self) -> None:
        self._request_ids_by_participant_id: dict[ParticipantId, set[RequestId]] = {}

    def try_register(
        self, participant_id: ParticipantId, request_id: RequestId
    ) -> ReasonCode | None:
        """Remember `request_id` for this participant and return None, or return
        DUPLICATE_REQUEST_ID if this participant has sent it before. Request ids are
        per participant: B may use one that A has used."""
        participant_request_ids = self._request_ids_by_participant_id.get(
            participant_id
        )
        if participant_request_ids is None:
            participant_request_ids = set()
            self._request_ids_by_participant_id[participant_id] = (
                participant_request_ids
            )
        if request_id in participant_request_ids:
            return ReasonCode.DUPLICATE_REQUEST_ID
        participant_request_ids.add(request_id)
        return None
        # TODO L2: implement this function
        # raise NotImplementedError(
        #     "L2: RequestIdRegistry.try_register is yours to write"
        # )

    def render_state(self) -> str:
        """One line per participant, in ascending participant id, its request ids
        sorted: a set's own order is not one we chose."""
        lines = [
            render_request_ids(
                participant_id,
                sorted(self._request_ids_by_participant_id[participant_id]),
            )
            for participant_id in sorted(self._request_ids_by_participant_id)
        ]
        return "".join(lines)


def _render_order(order: Order) -> str:
    return render_order(
        exchange_order_id=order.exchange_order_id,
        participant_id=order.participant_id,
        client_order_id=order.client_order_id,
        side=order.side,
        order_type=order.order_type,
        price_e2=order.price_e2,
        total_e1=order.total_e1,
        filled_e1=order.filled_e1,
        remaining_e1=order.remaining_e1,
        state=order.state,
    )
