"""engine.py: the order in which the venue asks its units, through `Engine.handle`.

Each unit's own tests show that its checks work; these show that the engine asks
them, in the right order, and acts on the answer. So a failure here usually follows
one in `test_orders.py`, `test_validation.py` or `test_matching.py`: fix those first.
"""

from dataclasses import replace
from textwrap import dedent

import pytest

from exchange.commands import Command, NewOrder
from exchange.engine.orders import Order
from exchange.events import (
    CommandCompleted,
    CommandRejected,
    OrderAccepted,
    OrderCancelledFromBook,
    OrderModifiedLosingPriority,
    OrderModifiedRetainingPriority,
    OrderRested,
    Trade,
)
from helpers.assertions import assert_events, assert_ladder
from helpers.commands import (
    cancel_order,
    mass_cancel,
    modify_order,
    new_order,
)
from helpers.configs import (
    COLLAR_MAX_PRICE_E2,
    config_with_tick_and_lot,
)
from helpers.engine import (
    engine_with_a_partly_filled_order,
    make_engine,
    state_section,
)
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, B, make_client_order_id
from helpers.times import RECEIVED_WALL_CLOCK_NS, SEQUENCED_WALL_CLOCK_NS
from protocol.types import (
    MARKET_ORDER_PRICE_E2,
    NO_CLIENT_ORDER_ID,
    ClientOrderId,
    OrderState,
    OrderType,
    ReasonCode,
    Side,
)

EACH_REJECTION_OF_A_NEW_ORDER = [
    pytest.param(
        replace(
            new_order(
                A,
                Side.BUY,
                price_e2=100,
                quantity_e1=10,
                request_id=2,
                client_order_id="A-2",
            ),
            client_order_id=b"A 2",
        ),
        ReasonCode.INVALID_CLIENT_ORDER_ID,
        id="malformed client order id",
    ),
    pytest.param(
        new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-1",
        ),
        ReasonCode.DUPLICATE_CLIENT_ORDER_ID,
        id="client order id used before",
    ),
]

EACH_PARTICIPANT_COMMAND = [
    pytest.param(
        new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        ),
        make_client_order_id("A-1"),
        id="new order",
    ),
    pytest.param(
        cancel_order(A, request_id=1, client_order_id="A-1"),
        make_client_order_id("A-1"),
        id="cancel",
    ),
    pytest.param(
        modify_order(
            A, request_id=1, client_order_id="A-1", price_e2=100, quantity_e1=10
        ),
        make_client_order_id("A-1"),
        id="modify",
    ),
    pytest.param(mass_cancel(A, request_id=1), NO_CLIENT_ORDER_ID, id="mass cancel"),
]


COARSE_CONFIG = config_with_tick_and_lot(tick_size_e2=50, lot_size_e1=10)


EACH_MODIFY_THAT_WOULD_CANCEL_BUT_IS_OFF = [
    pytest.param(125, 10, ReasonCode.PRICE_NOT_ON_TICK, id="off the tick"),
    pytest.param(100, 5, ReasonCode.QUANTITY_NOT_ON_LOT, id="off the lot"),
]


@pytest.mark.parametrize(("command", "client_order_id"), EACH_PARTICIPANT_COMMAND)
def test_every_kind_of_request_is_rejected_when_sent_twice(
    command: Command, client_order_id: ClientOrderId
) -> None:
    engine = make_engine()
    engine.handle(command)

    events = engine.handle(command)

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=1,
                client_order_id=client_order_id,
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.DUPLICATE_REQUEST_ID,
            ),
        ],
    )


def test_a_request_id_resent_after_its_order_filled_is_still_a_duplicate() -> None:
    engine = make_engine()
    a_sell_order = new_order(
        A, Side.SELL, price_e2=100, quantity_e1=10, request_id=1, client_order_id="A-1"
    )
    engine.handle(a_sell_order)
    engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )

    events = engine.handle(a_sell_order)

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=1,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.DUPLICATE_REQUEST_ID,
            ),
        ],
    )


def test_priority_follows_the_sequence_number_not_the_timestamp() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            engine_sequence_number=1,
            received_wall_clock_ns=2_000_000,
        )
    )
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-2",
            engine_sequence_number=2,
            received_wall_clock_ns=1_000_000,
        )
    )

    events = engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
            engine_sequence_number=3,
            received_wall_clock_ns=3_000_000,
        )
    )

    assert_events(
        events,
        [
            OrderAccepted(
                participant_id=B,
                request_id=1,
                client_order_id=make_client_order_id("B-1"),
                exchange_order_id=3,
                instrument_id=INSTRUMENT_ID,
                side=Side.BUY,
                price_e2=100,
                total_e1=10,
                received_wall_clock_ns=3_000_000,
            ),
            Trade(
                trade_id=1,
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
                taker_exchange_order_id=3,
                taker_remaining_e1=0,
            ),
        ],
    )


def test_a_trade_happens_when_its_aggressor_was_sequenced_not_when_it_arrived() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )

    events = engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
            received_wall_clock_ns=1_000_000,
            sequenced_wall_clock_ns=5_000_000,
        )
    )

    assert_events(
        events,
        [
            OrderAccepted(
                participant_id=B,
                request_id=1,
                client_order_id=make_client_order_id("B-1"),
                exchange_order_id=2,
                instrument_id=INSTRUMENT_ID,
                side=Side.BUY,
                price_e2=100,
                total_e1=10,
                received_wall_clock_ns=1_000_000,
            ),
            Trade(
                trade_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=100,
                quantity_e1=10,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=5_000_000,
                maker_participant_id=A,
                maker_client_order_id=make_client_order_id("A-1"),
                maker_exchange_order_id=1,
                maker_remaining_e1=0,
                taker_participant_id=B,
                taker_client_order_id=make_client_order_id("B-1"),
                taker_exchange_order_id=2,
                taker_remaining_e1=0,
            ),
        ],
    )


@pytest.mark.parametrize(
    ("rejected_order", "reason_code"), EACH_REJECTION_OF_A_NEW_ORDER
)
def test_each_rejection_stops_a_new_order_before_it_is_accepted(
    rejected_order: NewOrder, reason_code: ReasonCode
) -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=400,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    state_before = engine.render_state()

    events = engine.handle(rejected_order)

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=2,
                client_order_id=rejected_order.client_order_id,
                instrument_id=INSTRUMENT_ID,
                reason_code=reason_code,
            ),
        ],
    )
    assert_ladder(
        state_section(engine.render_state(), "book"),
        state_section(state_before, "book"),
    )


def test_a_fok_is_rejected_while_fill_or_kill_is_not_enabled() -> None:
    engine = make_engine()

    events = engine.handle(
        new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            order_type=OrderType.FOK,
        )
    )

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=1,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.ORDER_TYPE_NOT_SUPPORTED,
            ),
        ],
    )


def test_an_order_type_not_offered_is_rejected_before_its_instrument_is_checked() -> (
    None
):
    engine = make_engine()

    events = engine.handle(
        new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            order_type=OrderType.FOK,
            instrument_id=2,
        )
    )

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=1,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=2,
                reason_code=ReasonCode.ORDER_TYPE_NOT_SUPPORTED,
            ),
        ],
    )


def test_cancelling_an_open_order_cancels_it() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )

    events = engine.handle(cancel_order(A, request_id=2, client_order_id="A-1"))

    assert_events(
        events,
        [
            OrderCancelledFromBook(
                participant_id=A,
                request_id=2,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                cancelled_e1=10,
                reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
            ),
        ],
    )
    assert_ladder(
        state_section(engine.render_state(), "book"),
        dedent("""\
        price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
        asks
        bids
        """),
    )


def test_cancelling_a_finished_order_is_rejected_as_not_open() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=102,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-2",
        )
    )
    engine.handle(cancel_order(A, request_id=3, client_order_id="A-2"))

    events_cancelling_the_filled_order = engine.handle(
        cancel_order(A, request_id=4, client_order_id="A-1")
    )
    events_cancelling_the_cancelled_order = engine.handle(
        cancel_order(A, request_id=5, client_order_id="A-2")
    )

    assert_events(
        [*events_cancelling_the_filled_order, *events_cancelling_the_cancelled_order],
        [
            CommandRejected(
                participant_id=A,
                request_id=4,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.ORDER_NOT_OPEN,
            ),
            CommandRejected(
                participant_id=A,
                request_id=5,
                client_order_id=make_client_order_id("A-2"),
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.ORDER_NOT_OPEN,
            ),
        ],
    )


def test_cancelling_another_participants_order_is_rejected_as_unknown() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="X-1",
        )
    )

    events = engine.handle(cancel_order(B, request_id=1, client_order_id="X-1"))

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=B,
                request_id=1,
                client_order_id=make_client_order_id("X-1"),
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.UNKNOWN_ORDER,
            ),
        ],
    )


def test_a_modify_that_shrinks_an_order_keeps_its_queue_position() -> None:
    engine = engine_with_a_partly_filled_order()

    events = engine.handle(
        modify_order(
            A, request_id=3, client_order_id="A-1", price_e2=100, quantity_e1=8
        )
    )

    assert_events(
        events,
        [
            OrderModifiedRetainingPriority(
                participant_id=A,
                request_id=3,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=100,
                total_e1=8,
                remaining_e1=4,
            ),
        ],
    )
    assert_ladder(
        state_section(engine.render_state(), "book"),
        dedent("""\
        price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
        asks
          100: #1 (p1) 4, #2 (p1) 10
        bids
        """),
    )


def test_a_modify_that_grows_an_order_sends_it_to_the_back() -> None:
    engine = engine_with_a_partly_filled_order()

    events = engine.handle(
        modify_order(
            A, request_id=3, client_order_id="A-1", price_e2=100, quantity_e1=12
        )
    )

    assert_events(
        events,
        [
            OrderModifiedLosingPriority(
                participant_id=A,
                request_id=3,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=100,
                total_e1=12,
            ),
            OrderRested(
                participant_id=A,
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                side=Side.SELL,
                price_e2=100,
                remaining_e1=8,
                queue_ahead_quantity_e1=10,
            ),
        ],
    )


def test_a_modify_to_no_more_than_has_filled_cancels_the_rest() -> None:
    """A-1 has a total of 10, of which 4 have filled, and the modify asks for a total
    of 4. The bug is checking only for less than what has filled, which lets the modify
    through with nothing left to trade."""
    engine = engine_with_a_partly_filled_order()

    events = engine.handle(
        modify_order(
            A, request_id=3, client_order_id="A-1", price_e2=100, quantity_e1=4
        )
    )

    assert_events(
        events,
        [
            OrderCancelledFromBook(
                participant_id=A,
                request_id=3,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                cancelled_e1=6,
                reason_code=ReasonCode.MODIFY_BELOW_FILLED,
            ),
        ],
    )


def test_a_crossing_modify_trades_and_leaves_no_locked_book() -> None:
    """A's bid moves from 99 to 100, where B's ask rests. The bug is a locked book: left
    in place at its new price, the bid would meet B's ask at 100 and never trade."""
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.BUY,
            price_e2=99,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )

    events = engine.handle(
        modify_order(
            A, request_id=2, client_order_id="A-1", price_e2=100, quantity_e1=10
        )
    )

    assert_events(
        events,
        [
            OrderModifiedLosingPriority(
                participant_id=A,
                request_id=2,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=100,
                total_e1=10,
            ),
            Trade(
                trade_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=100,
                quantity_e1=10,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=SEQUENCED_WALL_CLOCK_NS,
                maker_participant_id=B,
                maker_client_order_id=make_client_order_id("B-1"),
                maker_exchange_order_id=2,
                maker_remaining_e1=0,
                taker_participant_id=A,
                taker_client_order_id=make_client_order_id("A-1"),
                taker_exchange_order_id=1,
                taker_remaining_e1=0,
            ),
        ],
    )
    assert_ladder(
        state_section(engine.render_state(), "book"),
        dedent("""\
        price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
        asks
        bids
        """),
    )


def test_a_crossing_modify_trades_when_the_modify_was_sequenced() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.BUY,
            price_e2=99,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            sequenced_wall_clock_ns=1_000_000,
        )
    )
    engine.handle(
        new_order(
            B,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
            sequenced_wall_clock_ns=2_000_000,
        )
    )

    events = engine.handle(
        modify_order(
            A,
            request_id=2,
            client_order_id="A-1",
            price_e2=100,
            quantity_e1=10,
            sequenced_wall_clock_ns=3_000_000,
        )
    )

    assert_events(
        events,
        [
            OrderModifiedLosingPriority(
                participant_id=A,
                request_id=2,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=100,
                total_e1=10,
            ),
            Trade(
                trade_id=1,
                instrument_id=INSTRUMENT_ID,
                price_e2=100,
                quantity_e1=10,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=3_000_000,
                maker_participant_id=B,
                maker_client_order_id=make_client_order_id("B-1"),
                maker_exchange_order_id=2,
                maker_remaining_e1=0,
                taker_participant_id=A,
                taker_client_order_id=make_client_order_id("A-1"),
                taker_exchange_order_id=1,
                taker_remaining_e1=0,
            ),
        ],
    )


def test_a_modify_of_a_filled_order_is_rejected_as_not_open() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )

    events = engine.handle(
        modify_order(
            A, request_id=2, client_order_id="A-1", price_e2=100, quantity_e1=5
        )
    )

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=2,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.ORDER_NOT_OPEN,
            ),
        ],
    )


def test_a_modify_off_the_tick_is_rejected_and_leaves_the_order_as_it_was() -> None:
    engine = make_engine(COARSE_CONFIG)
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    orders_before = state_section(engine.render_state(), "orders")

    events = engine.handle(
        modify_order(
            A, request_id=2, client_order_id="A-1", price_e2=125, quantity_e1=10
        )
    )

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=2,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                reason_code=ReasonCode.PRICE_NOT_ON_TICK,
            ),
        ],
    )
    assert_ladder(
        state_section(engine.render_state(), "book"),
        dedent("""\
        price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
        asks
          100: #1 (p1) 10
        bids
        """),
    )
    assert_ladder(state_section(engine.render_state(), "orders"), orders_before)


@pytest.mark.parametrize(
    ("price_e2", "quantity_e1", "reason_code"), EACH_MODIFY_THAT_WOULD_CANCEL_BUT_IS_OFF
)
def test_a_modify_that_would_cancel_is_still_rejected_off_the_tick_or_the_lot(
    price_e2: int, quantity_e1: int, reason_code: ReasonCode
) -> None:
    engine = make_engine(COARSE_CONFIG)
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=20,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )

    events = engine.handle(
        modify_order(
            A,
            request_id=2,
            client_order_id="A-1",
            price_e2=price_e2,
            quantity_e1=quantity_e1,
        )
    )

    assert_events(
        events,
        [
            CommandRejected(
                participant_id=A,
                request_id=2,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                reason_code=reason_code,
            ),
        ],
    )


def test_a_mass_cancel_cancels_the_lowest_exchange_order_id_first_then_completes() -> (
    None
):
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=102,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.SELL,
            price_e2=102,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=101,
            quantity_e1=5,
            request_id=2,
            client_order_id="A-2",
        )
    )

    events = engine.handle(mass_cancel(A, request_id=3))

    assert_events(
        events,
        [
            OrderCancelledFromBook(
                participant_id=A,
                request_id=3,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                cancelled_e1=10,
                reason_code=ReasonCode.MASS_CANCEL,
            ),
            OrderCancelledFromBook(
                participant_id=A,
                request_id=3,
                client_order_id=make_client_order_id("A-2"),
                exchange_order_id=3,
                instrument_id=INSTRUMENT_ID,
                cancelled_e1=5,
                reason_code=ReasonCode.MASS_CANCEL,
            ),
            CommandCompleted(participant_id=A, request_id=3, reply_count=2),
        ],
    )


def test_a_mass_cancel_with_nothing_open_still_replies() -> None:
    engine = make_engine()

    events = engine.handle(mass_cancel(A, request_id=1))

    assert_events(
        events, [CommandCompleted(participant_id=A, request_id=1, reply_count=0)]
    )


def test_the_list_of_all_orders_holds_finished_orders_as_well_as_open_ones() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )
    engine.handle(
        new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-2",
        )
    )

    orders = engine.get_all_orders(A)

    assert_events(
        orders,
        [
            Order(
                exchange_order_id=1,
                participant_id=A,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                side=Side.SELL,
                order_type=OrderType.LIMIT,
                price_e2=101,
                total_e1=10,
                filled_e1=10,
                remaining_e1=0,
                state=OrderState.FILLED,
            ),
            Order(
                exchange_order_id=3,
                participant_id=A,
                client_order_id=make_client_order_id("A-2"),
                instrument_id=INSTRUMENT_ID,
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                price_e2=100,
                total_e1=10,
                filled_e1=0,
                remaining_e1=10,
                state=OrderState.OPEN,
            ),
        ],
    )


def test_a_market_order_is_accepted_at_its_protection_price() -> None:
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )

    events = engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=MARKET_ORDER_PRICE_E2,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
            order_type=OrderType.MARKET,
        )
    )

    assert_events(
        events,
        [
            OrderAccepted(
                participant_id=B,
                request_id=1,
                client_order_id=make_client_order_id("B-1"),
                exchange_order_id=2,
                instrument_id=INSTRUMENT_ID,
                side=Side.BUY,
                price_e2=COLLAR_MAX_PRICE_E2,
                total_e1=10,
                received_wall_clock_ns=RECEIVED_WALL_CLOCK_NS,
            ),
            Trade(
                trade_id=1,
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
            ),
        ],
    )


def test_the_state_shows_every_unit() -> None:
    engine = make_engine()

    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    state = engine.render_state()

    headings = [line for line in state.splitlines() if not line.startswith(" ")]
    assert headings == [
        "book",
        "orders",
        "request ids",
    ], f"the state should have these sections, in this order:\n{state}"
    assert_ladder(
        state_section(state, "book"),
        dedent("""\
        price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
        asks
          101: #1 (p1) 10
        bids
        """),
    )
    assert_ladder(
        state_section(state, "orders"),
        "#1 (p1) A-1: SELL LIMIT price_e2=101 total_e1=10 filled_e1=0 "
        "remaining_e1=10 OPEN\n",
    )
    assert_ladder(state_section(state, "request ids"), "p1: 1\n")


def test_two_orders_that_filled_each_other_still_show_in_the_state() -> None:
    """The book is empty, as a new engine's is. The bug is an order store that drops an
    order once it has filled: the state would then look like a new venue's."""
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
    )

    fresh_state = make_engine().render_state()
    state = engine.render_state()
    assert state_section(state, "orders") != state_section(fresh_state, "orders"), (
        f"the two filled orders should still be in the order store:\n{state}"
    )
