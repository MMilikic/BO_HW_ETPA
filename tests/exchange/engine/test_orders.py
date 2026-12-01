"""orders.py: the order store, which keeps orders after they leave the book,
and the request id registry, which refuses a request sent twice.
"""

from textwrap import dedent

import pytest

from exchange.engine.orders import Order, OrderStore, RequestIdRegistry
from helpers.assertions import assert_ladder
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, B, make_client_order_id
from protocol.types import (
    ExchangeOrderId,
    OrderState,
    OrderType,
    ParticipantId,
    Price,
    Quantity,
    ReasonCode,
    Side,
)

# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_has_client_order_id:
    def test_a_client_order_id_stays_used_after_its_order_filled(
        self,
    ) -> None:
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="A-1",
            )
        )
        order_store.record_filled(1, quantity_e1=10)

        assert order_store.has_client_order_id(A, make_client_order_id("A-1")), (
            "A-1 still names A's filled order, so no new order may take it"
        )
        assert not order_store.has_client_order_id(A, make_client_order_id("A-2")), (
            "A-2 is unused"
        )

    def test_a_client_order_id_that_another_participant_used_is_still_free(
        self,
    ) -> None:
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="o-1",
            )
        )

        assert not order_store.has_client_order_id(B, make_client_order_id("o-1")), (
            "a client order id belongs to the participant that chose it: B may use "
            "o-1, though A already has"
        )


class Test_find_open_order:
    def test_a_finished_order_and_an_unknown_one_get_different_reason_codes(
        self,
    ) -> None:
        """The reply to a resent cancel must tell "too late" from "no such order". The
        bug is replying to both with UNKNOWN_ORDER."""
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="A-1",
            )
        )
        order_store.record_cancelled(1)

        assert order_store.find_open_order(A, make_client_order_id("A-1")) == (
            ReasonCode.ORDER_NOT_OPEN
        ), "A-1 was cancelled, so it should be ORDER_NOT_OPEN"
        assert order_store.find_open_order(A, make_client_order_id("A-2")) == (
            ReasonCode.UNKNOWN_ORDER
        ), "A never had an order A-2, so it should be UNKNOWN_ORDER"

    def test_another_participants_order_is_unknown(self) -> None:
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="X-1",
            )
        )

        assert order_store.find_open_order(B, make_client_order_id("X-1")) == (
            ReasonCode.UNKNOWN_ORDER
        ), "a client order id names an order only for the participant who chose it"


class Test_record_filled:
    def test_a_filled_order_is_still_found(self) -> None:
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="A-1",
            )
        )

        order_store.record_filled(1, quantity_e1=10)

        assert order_store.get_order(1) == Order(
            exchange_order_id=1,
            participant_id=A,
            client_order_id=make_client_order_id("A-1"),
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=100,
            total_e1=10,
            filled_e1=10,
            remaining_e1=0,
            state=OrderState.FILLED,
        ), (
            f"order 1 should be FILLED, with 10 filled and 0 remaining:\n"
            f"{order_store.render_state()}"
        )

    @pytest.mark.parametrize("quantity_e1", [0, -4], ids=["zero", "negative"])
    def test_recording_a_fill_of_nothing_or_less_raises(self, quantity_e1: int) -> None:
        order_store = order_store_with_one_order()

        with pytest.raises(ValueError):
            order_store.record_filled(1, quantity_e1=quantity_e1)

    def test_recording_more_filled_than_is_left_raises(self) -> None:
        order_store = order_store_with_one_order()

        with pytest.raises(ValueError):
            order_store.record_filled(1, quantity_e1=11)

    def test_recording_a_fill_on_a_finished_order_raises(self) -> None:
        order_store = order_store_with_one_order()
        order_store.record_cancelled(1)

        with pytest.raises(ValueError):
            order_store.record_filled(1, quantity_e1=4)


class Test_record_modified:
    def test_a_modify_sets_a_new_total_that_includes_what_has_filled(self) -> None:
        """The order has a total of 10, of which 4 have filled, and the modify sets a
        total of 8. The bug is reading the 8 as what is left, which would leave 8 rather
        than 4."""
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="A-1",
            )
        )
        order_store.record_filled(1, quantity_e1=4)

        order_store.record_modified(1, price_e2=101, total_e1=8)

        assert order_store.get_order(1) == Order(
            exchange_order_id=1,
            participant_id=A,
            client_order_id=make_client_order_id("A-1"),
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=101,
            total_e1=8,
            filled_e1=4,
            remaining_e1=4,
            state=OrderState.OPEN,
        ), f"a total of 8 with 4 filled leaves 4:\n{order_store.render_state()}"

    def test_a_modify_returns_the_order_as_modified(self) -> None:
        """The bug is returning the record as it was before the modify."""
        order_store = order_store_with_one_order()

        modified_order = order_store.record_modified(1, price_e2=101, total_e1=8)

        assert modified_order == Order(
            exchange_order_id=1,
            participant_id=A,
            client_order_id=make_client_order_id("A-1"),
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=101,
            total_e1=8,
            filled_e1=0,
            remaining_e1=8,
            state=OrderState.OPEN,
        ), (
            "record_modified returns the order with its new price and total, not as it "
            "was"
        )

    def test_a_total_that_leaves_nothing_to_trade_raises(self) -> None:
        order_store = order_store_with_one_order()
        order_store.record_filled(1, quantity_e1=4)

        with pytest.raises(ValueError):
            order_store.record_modified(1, price_e2=100, total_e1=4)

    def test_modifying_a_finished_order_raises(self) -> None:
        order_store = order_store_with_one_order()
        order_store.record_filled(1, quantity_e1=10)

        with pytest.raises(ValueError):
            order_store.record_modified(1, price_e2=100, total_e1=20)


class Test_record_cancelled:
    def test_a_cancelled_order_is_still_found_with_nothing_remaining(self) -> None:
        """The order has a total of 10, of which 4 have filled, so the cancel cancels 6.
        The bug is keeping the 6 as remaining: a participant adding up what it has open
        would count quantity that can no longer trade."""
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="A-1",
            )
        )
        order_store.record_filled(1, quantity_e1=4)

        order_store.record_cancelled(1)

        assert order_store.get_order(1) == Order(
            exchange_order_id=1,
            participant_id=A,
            client_order_id=make_client_order_id("A-1"),
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=100,
            total_e1=10,
            filled_e1=4,
            remaining_e1=0,
            state=OrderState.CANCELLED,
        ), (
            f"order 1 should be CANCELLED, with 4 filled and 0 remaining:\n"
            f"{order_store.render_state()}"
        )

    def test_cancelling_a_finished_order_raises(self) -> None:
        order_store = order_store_with_one_order()
        order_store.record_filled(1, quantity_e1=10)

        with pytest.raises(ValueError):
            order_store.record_cancelled(1)


class Test_get_all_orders:
    def test_every_order_of_the_participant_is_listed_finished_ones_too(self) -> None:
        order_store = (
            order_store_where_participant_a_has_cancelled_one_of_three_orders()
        )

        assert exchange_order_ids(order_store.get_all_orders(A)) == [1, 3, 4], (
            "all of A's orders are listed, 3 too though it was cancelled, and none of "
            "B's"
        )


class Test_get_open_orders:
    def test_a_cancelled_order_is_left_out(self) -> None:
        order_store = (
            order_store_where_participant_a_has_cancelled_one_of_three_orders()
        )

        assert exchange_order_ids(order_store.get_open_orders(A)) == [1, 4], (
            "A's open orders are 1 and 4: 3 was cancelled, and 2 is B's"
        )


class Test_OrderStore_render_state:
    def test_the_state_shows_how_much_each_order_has_filled(self) -> None:
        order_store = order_store_with_one_order()
        partly_filled_order_store = order_store_with_one_order()
        partly_filled_order_store.record_filled(1, quantity_e1=4)

        assert partly_filled_order_store.render_state() != order_store.render_state(), (
            f"two stores that differ only in one order's filled quantity must render "
            f"differently:\n{partly_filled_order_store.render_state()}"
        )

    def test_the_state_shows_orders_that_have_left_the_book(self) -> None:
        """The bug is removing an order from the store once it has filled."""
        order_store = OrderStore()
        order_store.add(
            accepted_order(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=100,
                total_e1=10,
                client_order_id="A-1",
            )
        )
        order_store.add(
            accepted_order(
                B,
                Side.BUY,
                exchange_order_id=2,
                price_e2=100,
                total_e1=10,
                client_order_id="B-1",
            )
        )
        order_store.record_filled(1, quantity_e1=10)
        order_store.record_filled(2, quantity_e1=10)

        assert_ladder(
            order_store.render_state(),
            "#1 (p1) A-1: SELL LIMIT price_e2=100 total_e1=10 filled_e1=10 "
            "remaining_e1=0 FILLED\n"
            "#2 (p2) B-1: BUY LIMIT price_e2=100 total_e1=10 filled_e1=10 "
            "remaining_e1=0 FILLED\n",
        )


class Test_try_register:
    def test_a_request_id_sent_twice_is_a_duplicate_the_second_time(self) -> None:
        request_id_registry = RequestIdRegistry()

        first_reason_code = request_id_registry.try_register(A, request_id=1)
        second_reason_code = request_id_registry.try_register(A, request_id=1)
        b_reason_code = request_id_registry.try_register(B, request_id=1)

        assert first_reason_code is None, "the first time A sends request 1 it is new"
        assert second_reason_code == ReasonCode.DUPLICATE_REQUEST_ID, (
            "the second time A sends request 1 it is a duplicate"
        )
        assert b_reason_code is None, (
            "request ids belong to their participant: B's request 1 is not A's"
        )

    def test_every_request_id_a_participant_sends_is_remembered(self) -> None:
        request_id_registry = RequestIdRegistry()
        request_id_registry.try_register(A, request_id=1)
        request_id_registry.try_register(A, request_id=2)

        assert request_id_registry.try_register(A, request_id=2) == (
            ReasonCode.DUPLICATE_REQUEST_ID
        ), "A's second request id is remembered as well as its first"


class Test_RequestIdRegistry_render_state:
    def test_the_registry_state_lists_request_ids_in_sorted_order(self) -> None:
        request_id_registry = RequestIdRegistry()
        request_id_registry.try_register(B, request_id=3)
        request_id_registry.try_register(A, request_id=16)
        request_id_registry.try_register(A, request_id=9)

        assert_ladder(
            request_id_registry.render_state(),
            dedent("""\
            p1: 9, 16
            p2: 3
            """),
        )


def accepted_order(
    participant_id: ParticipantId,
    side: Side,
    *,
    exchange_order_id: ExchangeOrderId,
    price_e2: Price,
    total_e1: Quantity,
    client_order_id: str,
) -> Order:
    """An order as the engine adds it on acceptance: open, with nothing filled."""
    return Order(
        exchange_order_id=exchange_order_id,
        participant_id=participant_id,
        client_order_id=make_client_order_id(client_order_id),
        instrument_id=INSTRUMENT_ID,
        side=side,
        order_type=OrderType.LIMIT,
        price_e2=price_e2,
        total_e1=total_e1,
        filled_e1=0,
        remaining_e1=total_e1,
        state=OrderState.OPEN,
    )


def order_store_with_one_order() -> OrderStore:
    order_store = OrderStore()
    order_store.add(
        accepted_order(
            A,
            Side.SELL,
            exchange_order_id=1,
            price_e2=100,
            total_e1=10,
            client_order_id="A-1",
        )
    )
    return order_store


def exchange_order_ids(orders: list[Order]) -> list[ExchangeOrderId]:
    return [order.exchange_order_id for order in orders]


def order_store_where_participant_a_has_cancelled_one_of_three_orders() -> OrderStore:
    """A's orders 1, 3 and 4, and B's order 2; A has cancelled 3."""
    order_store = OrderStore()
    order_store.add(
        accepted_order(
            A,
            Side.BUY,
            exchange_order_id=1,
            price_e2=99,
            total_e1=10,
            client_order_id="A-1",
        )
    )
    order_store.add(
        accepted_order(
            B,
            Side.SELL,
            exchange_order_id=2,
            price_e2=101,
            total_e1=10,
            client_order_id="B-1",
        )
    )
    order_store.add(
        accepted_order(
            A,
            Side.BUY,
            exchange_order_id=3,
            price_e2=98,
            total_e1=10,
            client_order_id="A-2",
        )
    )
    order_store.add(
        accepted_order(
            A,
            Side.BUY,
            exchange_order_id=4,
            price_e2=97,
            total_e1=10,
            client_order_id="A-3",
        )
    )
    order_store.record_cancelled(3)
    return order_store
