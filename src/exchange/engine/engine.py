"""The engine: what the venue does with each command, and in what order.

The work is done by the units beneath it — the book, matching, the order store and
the controls — and this file is the order in which they are asked. A step that
refuses does so with a CommandRejected, never an exception: whatever a participant
sends, the venue owes it a reply.

The engine is closed: it reads no clock, does no I/O and draws no random numbers,
so the same commands always produce the same events.

It runs one book, for the one instrument this venue lists. That is a
simplification: a real engine runs a book per instrument, often split across
machines.
"""

from collections.abc import Sequence
from typing import assert_never

from exchange.commands import (
    CancelOrder,
    Command,
    MassCancel,
    ModifyOrder,
    NewOrder,
)
from exchange.config import EngineConfig
from exchange.engine.book import Book
from exchange.engine.controls import Controls
from exchange.engine.matching import (
    IncomingModify,
    IncomingOrder,
    cancel,
    match,
    modify,
)
from exchange.engine.orders import Order, OrderStore, RequestIdRegistry
from exchange.engine.validation import (
    reason_if_modify_order_invalid,
    reason_if_new_order_invalid,
)
from exchange.events import (
    CommandCompleted,
    CommandRejected,
    Event,
    OrderAccepted,
    OrderCancelledFromBook,
    OrderCancelledInMatching,
    OrderModifiedLosingPriority,
    OrderModifiedRetainingPriority,
    Trade,
)
from exchange.extensions import Extension
from exchange.rendering import render_section
from protocol.types import (
    NO_CLIENT_ORDER_ID,
    ExchangeOrderId,
    OrderState,
    OrderType,
    ParticipantId,
    Price,
    ReasonCode,
    RequestId,
    TradeId,
)

_ParticipantCommand = NewOrder | CancelOrder | ModifyOrder | MassCancel


class Engine:
    """The venue's book, its records of orders and requests, and its controls. Only
    `handle` changes them."""

    def __init__(self, config: EngineConfig) -> None:
        self._config = config
        self._book = Book()
        self._order_store = OrderStore()
        self._request_id_registry = RequestIdRegistry()
        self._controls = Controls(config)
        self._next_exchange_order_id: ExchangeOrderId = 1
        self._next_trade_id: TradeId = 1

    def handle(self, command: Command) -> list[Event]:
        """Everything the venue decides about `command`, in the order it decides it."""
        # Idempotency comes first: a resent request must be recognised as a resend
        # before anything about its content is judged, so a second copy is refused
        # as a duplicate whatever it holds.
        reason_code = self._request_id_registry.try_register(
            command.participant_id, request_id=command.request_id
        )
        if reason_code is not None:
            return [self._make_command_rejected_event(command, reason_code)]
        events = self._handle_participant_command(command)
        return events

    def get_all_orders(self, participant_id: ParticipantId) -> Sequence[Order]:
        """As `OrderStore.get_all_orders`."""
        return self._order_store.get_all_orders(participant_id)

    def render_state(self) -> str:
        """The book, the orders, the request ids and the controls, in that order, each
        under its heading."""
        return (
            render_section("book", self._book.render_state())
            + render_section("orders", self._order_store.render_state())
            + render_section("request ids", self._request_id_registry.render_state())
        )

    def _handle_participant_command(self, command: _ParticipantCommand) -> list[Event]:
        if isinstance(command, NewOrder):
            return self._handle_new_order(command)
        if isinstance(command, CancelOrder):
            return self._handle_cancel_order(command)
        if isinstance(command, ModifyOrder):
            return self._handle_modify_order(command)
        if isinstance(command, MassCancel):
            return self._handle_mass_cancel(command)
        assert_never(command)

    def _handle_new_order(self, new_order: NewOrder) -> list[Event]:
        reason_code = self._reason_if_order_type_not_supported(new_order)
        if reason_code is not None:
            return [self._make_command_rejected_event(new_order, reason_code)]
        reason_code = reason_if_new_order_invalid(new_order, self._config.instrument)
        if reason_code is not None:
            return [self._make_command_rejected_event(new_order, reason_code)]
        if self._order_store.has_client_order_id(
            new_order.participant_id, new_order.client_order_id
        ):
            return [
                self._make_command_rejected_event(
                    new_order, ReasonCode.DUPLICATE_CLIENT_ORDER_ID
                )
            ]
        price_e2 = new_order.price_e2
        if new_order.order_type is OrderType.MARKET:
            price_e2 = self._controls.get_protection_price_e2(new_order.side)
        order = _make_order(
            new_order,
            exchange_order_id=self._take_exchange_order_id(),
            price_e2=price_e2,
        )
        self._record_accepted(order)
        order_accepted = _make_order_accepted_event(order, new_order)
        match_events = match(
            self._make_incoming_order(order, new_order),
            self._book,
            self._take_trade_id,
        )
        self._record_events_from_matching(match_events)
        return [order_accepted, *match_events]

    def _handle_cancel_order(self, cancel_order: CancelOrder) -> list[Event]:
        order_or_reason_code = self._order_store.find_open_order(
            cancel_order.participant_id, cancel_order.client_order_id
        )
        if isinstance(order_or_reason_code, ReasonCode):
            return [
                self._make_command_rejected_event(cancel_order, order_or_reason_code)
            ]
        order = order_or_reason_code
        events: list[Event] = [
            cancel(
                order.exchange_order_id,
                self._book,
                request_id=cancel_order.request_id,
                reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
            )
        ]
        self._record_events_from_matching(events)
        return events

    def _handle_modify_order(self, modify_order: ModifyOrder) -> list[Event]:
        # Even a modify that would cancel the order is refused off the lot or the tick.
        reason_code = reason_if_modify_order_invalid(
            modify_order, self._config.instrument
        )
        if reason_code is not None:
            return [self._make_command_rejected_event(modify_order, reason_code)]
        order_or_reason_code = self._order_store.find_open_order(
            modify_order.participant_id, modify_order.client_order_id
        )
        if isinstance(order_or_reason_code, ReasonCode):
            return [
                self._make_command_rejected_event(modify_order, order_or_reason_code)
            ]
        order = order_or_reason_code
        events = modify(
            self._make_incoming_modify(order, modify_order),
            self._book,
            self._take_trade_id,
        )
        self._record_events_from_matching(events)
        return events

    def _handle_mass_cancel(self, mass_cancel: MassCancel) -> list[Event]:
        order_cancelled_events = self._cancel_open_orders(
            mass_cancel.participant_id,
            request_id=mass_cancel.request_id,
            reason_code=ReasonCode.MASS_CANCEL,
        )
        command_completed = CommandCompleted(
            participant_id=mass_cancel.participant_id,
            request_id=mass_cancel.request_id,
            reply_count=len(order_cancelled_events),
        )
        return [*order_cancelled_events, command_completed]

    def _cancel_open_orders(
        self,
        participant_id: ParticipantId,
        *,
        request_id: RequestId,
        reason_code: ReasonCode,
    ) -> list[Event]:
        events: list[Event] = [
            cancel(
                order.exchange_order_id,
                self._book,
                request_id=request_id,
                reason_code=reason_code,
            )
            for order in self._order_store.get_open_orders(participant_id)
        ]
        self._record_events_from_matching(events)
        return events

    def _reason_if_order_type_not_supported(
        self, new_order: NewOrder
    ) -> ReasonCode | None:
        # What the venue offers is checked before the order's own content: a FOK the
        # venue does not offer is refused whatever its instrument, lot or tick.
        if (
            new_order.order_type is OrderType.FOK
            and Extension.FILL_OR_KILL not in self._config.enabled_extensions
        ):
            return ReasonCode.ORDER_TYPE_NOT_SUPPORTED
        return None

    def _make_incoming_order(self, order: Order, new_order: NewOrder) -> IncomingOrder:
        return IncomingOrder(
            exchange_order_id=order.exchange_order_id,
            participant_id=order.participant_id,
            request_id=new_order.request_id,
            sequenced_wall_clock_ns=new_order.sequenced_wall_clock_ns,
            client_order_id=order.client_order_id,
            instrument_id=order.instrument_id,
            side=order.side,
            order_type=order.order_type,
            price_e2=order.price_e2,
            total_e1=order.total_e1,
            remaining_e1=order.remaining_e1,
        )

    def _make_incoming_modify(
        self, order: Order, modify_order: ModifyOrder
    ) -> IncomingModify:
        return IncomingModify(
            exchange_order_id=order.exchange_order_id,
            request_id=modify_order.request_id,
            sequenced_wall_clock_ns=modify_order.sequenced_wall_clock_ns,
            new_price_e2=modify_order.price_e2,
            new_total_e1=modify_order.quantity_e1,
        )

    def _take_exchange_order_id(self) -> ExchangeOrderId:
        exchange_order_id = self._next_exchange_order_id
        self._next_exchange_order_id += 1
        return exchange_order_id

    def _take_trade_id(self) -> TradeId:
        trade_id = self._next_trade_id
        self._next_trade_id += 1
        return trade_id

    def _record_events_from_matching(self, events: Sequence[Event]) -> None:
        """Keep the order store and the controls in step with the book, as matching's
        events report it."""
        for event in events:
            if isinstance(event, Trade):
                self._record_filled(event.maker_exchange_order_id, trade=event)
                self._record_filled(event.taker_exchange_order_id, trade=event)
            elif isinstance(event, OrderCancelledInMatching | OrderCancelledFromBook):
                self._record_cancelled(
                    self._order_store.get_order(event.exchange_order_id)
                )
            elif isinstance(
                event, OrderModifiedRetainingPriority | OrderModifiedLosingPriority
            ):
                self._record_modified(event)

    def _record_accepted(self, order: Order) -> None:
        self._order_store.add(order)

    def _record_filled(
        self, exchange_order_id: ExchangeOrderId, *, trade: Trade
    ) -> None:
        self._order_store.record_filled(
            exchange_order_id, quantity_e1=trade.quantity_e1
        )

    def _record_modified(
        self, event: OrderModifiedRetainingPriority | OrderModifiedLosingPriority
    ) -> None:
        self._order_store.record_modified(
            event.exchange_order_id,
            price_e2=event.price_e2,
            total_e1=event.total_e1,
        )

    def _record_cancelled(self, order: Order) -> None:
        self._order_store.record_cancelled(order.exchange_order_id)

    def _make_command_rejected_event(
        self, command: _ParticipantCommand, reason_code: ReasonCode
    ) -> CommandRejected:
        client_order_id = NO_CLIENT_ORDER_ID
        instrument_id = self._config.instrument.instrument_id
        if isinstance(command, NewOrder):
            client_order_id = command.client_order_id
            instrument_id = command.instrument_id
        elif isinstance(command, CancelOrder | ModifyOrder):
            client_order_id = command.client_order_id
        return CommandRejected(
            participant_id=command.participant_id,
            request_id=command.request_id,
            client_order_id=client_order_id,
            instrument_id=instrument_id,
            reason_code=reason_code,
        )


def _make_order(
    new_order: NewOrder, *, exchange_order_id: ExchangeOrderId, price_e2: Price
) -> Order:
    return Order(
        exchange_order_id=exchange_order_id,
        participant_id=new_order.participant_id,
        client_order_id=new_order.client_order_id,
        instrument_id=new_order.instrument_id,
        side=new_order.side,
        order_type=new_order.order_type,
        price_e2=price_e2,
        total_e1=new_order.quantity_e1,
        filled_e1=0,
        remaining_e1=new_order.quantity_e1,
        state=OrderState.OPEN,
    )


def _make_order_accepted_event(order: Order, new_order: NewOrder) -> OrderAccepted:
    return OrderAccepted(
        participant_id=order.participant_id,
        request_id=new_order.request_id,
        client_order_id=order.client_order_id,
        exchange_order_id=order.exchange_order_id,
        instrument_id=order.instrument_id,
        side=order.side,
        price_e2=order.price_e2,
        total_e1=order.total_e1,
        received_wall_clock_ns=new_order.received_wall_clock_ns,
    )
