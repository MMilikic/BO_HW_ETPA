"""validation.py: whether the market can hold a request at all.

Each test sends a request with one fault, or none, so it passes whichever order the
checks are made in: when a request has several faults, any of their reasons will do.
"""

from dataclasses import replace

import pytest

from exchange.engine.validation import (
    is_valid_client_order_id,
    reason_if_modify_order_invalid,
    reason_if_new_order_invalid,
)
from helpers.commands import modify_order, new_order
from helpers.configs import CONFIG, config_with_tick_and_lot
from helpers.participants import A
from protocol.types import (
    MARKET_ORDER_PRICE_E2,
    ClientOrderId,
    OrderType,
    ReasonCode,
    Side,
)

COARSE_INSTRUMENT = config_with_tick_and_lot(tick_size_e2=50, lot_size_e1=10).instrument

INVALID_CLIENT_ORDER_IDS = [
    pytest.param(b"", id="empty"),
    pytest.param(b"A 1", id="a space"),
    pytest.param(b"A\x001", id="a zero byte inside"),
]

EACH_PRICE_ON_THE_TICK = [
    pytest.param(100, id="a positive price"),
    pytest.param(0, id="zero"),
    pytest.param(-50, id="a negative price"),
]

EACH_PRICE_OFF_THE_TICK = [
    pytest.param(OrderType.LIMIT, 125, id="a limit order"),
    pytest.param(OrderType.LIMIT, -5, id="a negative price"),
    pytest.param(OrderType.IOC, 125, id="an IOC"),
    pytest.param(OrderType.FOK, 125, id="a FOK"),
]

EACH_ORDER_TYPE_OFF_THE_LOT = [
    pytest.param(OrderType.LIMIT, 100, id="a limit order"),
    pytest.param(OrderType.MARKET, MARKET_ORDER_PRICE_E2, id="a market order"),
]

EACH_PRICE_ON_A_MARKET_ORDER = [
    pytest.param(100, id="a price on the tick"),
    pytest.param(-50, id="a negative price"),
]

EACH_MODIFY_OFF_THE_TICK_OR_THE_LOT = [
    pytest.param(125, 10, ReasonCode.PRICE_NOT_ON_TICK, id="off the tick"),
    pytest.param(100, 15, ReasonCode.QUANTITY_NOT_ON_LOT, id="off the lot"),
]


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_is_valid_client_order_id:
    def test_letters_digits_underscores_and_hyphens_make_a_valid_id(self) -> None:
        assert is_valid_client_order_id(b"Ab_9-z"), (
            "a client order id of letters, digits, '_' and '-' is valid"
        )

    @pytest.mark.parametrize("client_order_id", INVALID_CLIENT_ORDER_IDS)
    def test_a_malformed_client_order_id_is_invalid(
        self, client_order_id: ClientOrderId
    ) -> None:
        assert not is_valid_client_order_id(client_order_id), (
            "a client order id should be one or more characters, each a letter, a "
            "digit, '_' or '-'"
        )


class Test_reason_if_new_order_invalid:
    @pytest.mark.parametrize("price_e2", EACH_PRICE_ON_THE_TICK)
    def test_an_order_on_the_tick_and_the_lot_is_valid(self, price_e2: int) -> None:
        order = new_order(
            A,
            Side.BUY,
            price_e2=price_e2,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )

        assert reason_if_new_order_invalid(order, COARSE_INSTRUMENT) is None, (
            "a price that is a whole number of ticks is on the tick, 0 and negative "
            "prices included, and 10 is a whole number of lots"
        )

    def test_a_malformed_client_order_id_is_rejected(self) -> None:
        order = replace(
            new_order(
                A,
                Side.BUY,
                price_e2=100,
                quantity_e1=10,
                request_id=1,
                client_order_id="A-1",
            ),
            client_order_id=b"A 1",
        )

        assert (
            reason_if_new_order_invalid(order, COARSE_INSTRUMENT)
            == ReasonCode.INVALID_CLIENT_ORDER_ID
        ), "a space is not allowed in a client order id"

    def test_an_order_for_another_instrument_is_rejected(self) -> None:
        order = new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            instrument_id=CONFIG.instrument.instrument_id + 1,
        )

        assert (
            reason_if_new_order_invalid(order, CONFIG.instrument)
            == ReasonCode.UNKNOWN_INSTRUMENT
        ), "the venue lists one instrument, and this order names another"

    def test_a_quantity_of_zero_is_invalid_though_it_is_on_the_lot(self) -> None:
        """0 is a whole number of lots, so a lot check alone would let it through."""
        order = new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=0,
            request_id=1,
            client_order_id="A-1",
        )

        assert (
            reason_if_new_order_invalid(order, COARSE_INSTRUMENT)
            == ReasonCode.INVALID_QUANTITY
        ), "an order must ask for more than nothing"

    @pytest.mark.parametrize(("order_type", "price_e2"), EACH_ORDER_TYPE_OFF_THE_LOT)
    def test_an_order_off_the_lot_is_rejected(
        self, order_type: OrderType, price_e2: int
    ) -> None:
        order = new_order(
            A,
            Side.BUY,
            price_e2=price_e2,
            quantity_e1=15,
            request_id=1,
            client_order_id="A-1",
            order_type=order_type,
        )

        assert (
            reason_if_new_order_invalid(order, COARSE_INSTRUMENT)
            == ReasonCode.QUANTITY_NOT_ON_LOT
        ), "15 is not a whole number of lots of 10, whatever the order's type"

    @pytest.mark.parametrize(("order_type", "price_e2"), EACH_PRICE_OFF_THE_TICK)
    def test_a_price_off_the_tick_is_rejected(
        self, order_type: OrderType, price_e2: int
    ) -> None:
        order = new_order(
            A,
            Side.BUY,
            price_e2=price_e2,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            order_type=order_type,
        )

        assert (
            reason_if_new_order_invalid(order, COARSE_INSTRUMENT)
            == ReasonCode.PRICE_NOT_ON_TICK
        ), "the price is not a whole number of ticks of 50"

    @pytest.mark.parametrize("price_e2", EACH_PRICE_ON_A_MARKET_ORDER)
    def test_a_market_order_with_a_price_is_rejected(self, price_e2: int) -> None:
        """A check that only asked for the tick would let these through."""
        order = new_order(
            A,
            Side.BUY,
            price_e2=price_e2,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            order_type=OrderType.MARKET,
        )

        assert (
            reason_if_new_order_invalid(order, COARSE_INSTRUMENT)
            == ReasonCode.PRICE_ON_MARKET_ORDER
        ), (
            "a market order carries no price of its own: any price but "
            "MARKET_ORDER_PRICE_E2 is refused, on the tick or not"
        )


class Test_reason_if_modify_order_invalid:
    def test_a_modify_on_the_tick_and_the_lot_is_valid_even_to_a_total_of_0(
        self,
    ) -> None:
        """The bug is refusing a total of 0, which matching turns into a cancel."""
        modify_orders = [
            modify_order(
                A, request_id=2, client_order_id="A-1", price_e2=150, quantity_e1=20
            ),
            modify_order(
                A, request_id=3, client_order_id="A-1", price_e2=150, quantity_e1=0
            ),
        ]

        reasons = [
            reason_if_modify_order_invalid(modify, COARSE_INSTRUMENT)
            for modify in modify_orders
        ]

        assert reasons == [None, None], (
            "a price of 150 and totals of 20 and 0 are whole numbers of ticks of 50 and "
            "lots of 10"
        )

    @pytest.mark.parametrize(
        ("price_e2", "quantity_e1", "reason_code"), EACH_MODIFY_OFF_THE_TICK_OR_THE_LOT
    )
    def test_a_modify_off_the_tick_or_the_lot_is_rejected(
        self, price_e2: int, quantity_e1: int, reason_code: ReasonCode
    ) -> None:
        modify = modify_order(
            A,
            request_id=2,
            client_order_id="A-1",
            price_e2=price_e2,
            quantity_e1=quantity_e1,
        )

        assert (
            reason_if_modify_order_invalid(modify, COARSE_INSTRUMENT) == reason_code
        ), "a modify keeps to the market's increments, as a new order does"
