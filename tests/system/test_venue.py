"""The whole venue as its participants see it: bytes in, and what each one heard.

Each test is a transcript, written as its own lines: participants log on, write
frames, and the venue runs its cycles. What is asserted is what the venue put out on
each participant's connection, and its rendered states. Nothing inside it is
inspected.
"""

from pathlib import Path

from exchange.gateway.transport import ConnectionId
from helpers.assertions import (
    assert_events,
)
from helpers.clock import WALL_CLOCK_START_NS
from helpers.frames import (
    cancel_order_frame,
    logout_frame,
    new_order_frame,
)
from helpers.participants import A, B, make_client_order_id
from helpers.venue import (
    Venue,
    log_on,
    messages_to,
    numbered_messages_to,
    start_venue,
)
from protocol.messages import (
    Fill,
    LogonAccepted,
    Message,
    OrderAccepted,
)
from protocol.types import (
    Liquidity,
    Side,
)


def test_one_trade_is_heard_twice_once_by_the_maker_and_once_by_the_taker(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)

    venue.transport.receive(
        a_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        ),
    )
    venue.gateway.run_cycle()
    venue.transport.receive(
        b_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.BUY,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        ),
    )
    venue.gateway.run_cycle()

    assert_events(
        messages_to(venue, a_connection_id),
        [
            LogonAccepted(
                next_outbound_sequence_number=1,
            ),
            OrderAccepted(
                request_id=1,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=1,
                side=Side.SELL,
                price_e2=101,
                quantity_e1=10,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Fill(
                client_order_id=make_client_order_id("A-1"),
                instrument_id=1,
                exchange_order_id=1,
                trade_id=1,
                price_e2=101,
                quantity_e1=10,
                remaining_e1=0,
                liquidity=Liquidity.MAKER,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ],
    )
    assert_events(
        messages_to(venue, b_connection_id),
        [
            LogonAccepted(
                next_outbound_sequence_number=1,
            ),
            OrderAccepted(
                request_id=1,
                client_order_id=make_client_order_id("B-1"),
                exchange_order_id=2,
                instrument_id=1,
                side=Side.BUY,
                price_e2=101,
                quantity_e1=10,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Fill(
                client_order_id=make_client_order_id("B-1"),
                instrument_id=1,
                exchange_order_id=2,
                trade_id=1,
                price_e2=101,
                quantity_e1=10,
                remaining_e1=0,
                liquidity=Liquidity.TAKER,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ],
    )


def test_each_participant_hears_its_side_of_successive_trades_in_order(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)

    venue.transport.receive(
        a_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        ),
    )
    venue.gateway.run_cycle()
    venue.transport.receive(
        b_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.BUY,
            price_e2=101,
            quantity_e1=4,
            request_id=1,
            client_order_id="B-1",
        ),
    )
    venue.gateway.run_cycle()
    venue.transport.receive(
        b_connection_id,
        new_order_frame(
            sequence_number=2,
            side=Side.BUY,
            price_e2=101,
            quantity_e1=6,
            request_id=2,
            client_order_id="B-2",
        ),
    )
    venue.gateway.run_cycle()
    venue.transport.receive(a_connection_id, logout_frame())
    venue.transport.receive(b_connection_id, logout_frame())
    venue.gateway.run_cycle()

    assert_events(
        messages_to(venue, a_connection_id),
        [
            LogonAccepted(
                next_outbound_sequence_number=1,
            ),
            OrderAccepted(
                request_id=1,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=1,
                side=Side.SELL,
                price_e2=101,
                quantity_e1=10,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Fill(
                client_order_id=make_client_order_id("A-1"),
                instrument_id=1,
                exchange_order_id=1,
                trade_id=1,
                price_e2=101,
                quantity_e1=4,
                remaining_e1=6,
                liquidity=Liquidity.MAKER,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Fill(
                client_order_id=make_client_order_id("A-1"),
                instrument_id=1,
                exchange_order_id=1,
                trade_id=2,
                price_e2=101,
                quantity_e1=6,
                remaining_e1=0,
                liquidity=Liquidity.MAKER,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ],
    )
    assert_events(
        messages_to(venue, b_connection_id),
        [
            LogonAccepted(
                next_outbound_sequence_number=1,
            ),
            OrderAccepted(
                request_id=1,
                client_order_id=make_client_order_id("B-1"),
                exchange_order_id=2,
                instrument_id=1,
                side=Side.BUY,
                price_e2=101,
                quantity_e1=4,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Fill(
                client_order_id=make_client_order_id("B-1"),
                instrument_id=1,
                exchange_order_id=2,
                trade_id=1,
                price_e2=101,
                quantity_e1=4,
                remaining_e1=0,
                liquidity=Liquidity.TAKER,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            OrderAccepted(
                request_id=2,
                client_order_id=make_client_order_id("B-2"),
                exchange_order_id=3,
                instrument_id=1,
                side=Side.BUY,
                price_e2=101,
                quantity_e1=6,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Fill(
                client_order_id=make_client_order_id("B-2"),
                instrument_id=1,
                exchange_order_id=3,
                trade_id=2,
                price_e2=101,
                quantity_e1=6,
                remaining_e1=0,
                liquidity=Liquidity.TAKER,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ],
    )
    assert venue.transport.is_closed(a_connection_id), (
        "the venue closes the connection in reply to a Logout"
    )
    assert venue.transport.is_closed(b_connection_id), (
        "B's Logout closes B's connection too"
    )


def test_one_participants_orders_are_never_heard_by_another(tmp_path: Path) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)

    venue.transport.receive(
        a_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        + cancel_order_frame(sequence_number=2, request_id=2, client_order_id="A-1")
        + cancel_order_frame(sequence_number=3, request_id=3, client_order_id="A-1"),
    )
    venue.gateway.run_cycle()

    assert message_names(messages_to(venue, a_connection_id)) == [
        "LogonAccepted",
        "OrderAccepted",
        "OrderCancelled",
        "RequestRejected",
    ], (
        "A heard its logon reply, its order accepted and cancelled, and its second "
        "cancel rejected"
    )
    assert messages_to(venue, b_connection_id) == [
        LogonAccepted(
            next_outbound_sequence_number=1,
        )
    ], "A's replies go to A's connection alone; B heard only its own logon reply"


def test_a_logon_reply_is_unsequenced_and_the_messages_after_it_count_from_1(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(
        a_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        ),
    )
    venue.gateway.run_cycle()

    venue.transport.receive(
        b_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.BUY,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        ),
    )
    venue.gateway.run_cycle()

    assert session_numbered_messages(venue, a_connection_id) == [
        ("LogonAccepted", 0),
        ("OrderAccepted", 1),
        ("Fill", 2),
    ], (
        "only application messages are numbered: the logon reply is the session "
        "layer's own, so it carries 0, and the venue numbers what follows from 1, one "
        "at a time"
    )


def session_numbered_messages(
    venue: Venue, connection_id: ConnectionId
) -> list[tuple[str, int]]:
    """Each message to the connection by name, with its session sequence number."""
    return [
        (type(message).__name__, sequence_number)
        for sequence_number, message in numbered_messages_to(venue, connection_id)
    ]


def message_names(messages: list[Message]) -> list[str]:
    return [type(message).__name__ for message in messages]
