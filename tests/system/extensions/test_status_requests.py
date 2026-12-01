"""loop.py and a status request, an extension. A status request is replied to between
two commands, is never journalled or timed, and spends no request id.

The replies themselves are built in `status_replies.py`, part of the same extension,
and tested in `tests/exchange/publisher/extensions/test_status_replies.py`.
"""

from pathlib import Path

from exchange.extensions import Extension
from exchange.journal import read_journal
from helpers.assertions import assert_events
from helpers.clock import WALL_CLOCK_START_NS
from helpers.commands import new_order
from helpers.configs import CONFIG_WITH_ORDER_STATUS
from helpers.frames import new_order_frame, order_status_request_frame
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, make_client_order_id
from helpers.venue import Venue, log_on, numbered_messages_to, start_venue
from protocol.messages import OrderAccepted, OrderStatus, RequestComplete
from protocol.types import OrderState, Side

EXTENSION = Extension.ORDER_STATUS


def test_a_status_request_leaves_no_record_in_the_journal(tmp_path: Path) -> None:
    venue = start_venue(tmp_path, CONFIG_WITH_ORDER_STATUS)

    send_an_order_a_status_request_and_an_order(venue)

    _, journalled_commands = read_journal(venue.journal_path)
    assert_events(
        journalled_commands,
        [
            new_order(
                A,
                Side.SELL,
                price_e2=101,
                quantity_e1=10,
                request_id=1,
                client_order_id="A-1",
                received_wall_clock_ns=WALL_CLOCK_START_NS,
                engine_sequence_number=1,
                sequenced_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            new_order(
                A,
                Side.SELL,
                price_e2=102,
                quantity_e1=10,
                request_id=3,
                client_order_id="A-2",
                received_wall_clock_ns=WALL_CLOCK_START_NS,
                engine_sequence_number=2,
                sequenced_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ],
    )


def test_a_status_request_leaves_no_timing_record(tmp_path: Path) -> None:
    venue = start_venue(tmp_path, CONFIG_WITH_ORDER_STATUS)

    send_an_order_a_status_request_and_an_order(venue)

    timed_engine_sequence_numbers = [
        record.engine_sequence_number for record in venue.timing_recorder.get_records()
    ]
    assert timed_engine_sequence_numbers == [1, 2], (
        "the two orders are timed under their numbers; the status request between "
        "them has no number, and no record"
    )


def test_a_status_request_does_not_spend_its_request_id(tmp_path: Path) -> None:
    venue = start_venue(tmp_path, CONFIG_WITH_ORDER_STATUS)
    connection_id = log_on(venue, A)
    venue.transport.receive(
        connection_id,
        order_status_request_frame(sequence_number=1, request_id=1)
        + order_status_request_frame(sequence_number=2, request_id=1)
        + new_order_frame(
            sequence_number=3,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        ),
    )

    venue.gateway.run_cycle()

    assert numbered_messages_to(venue, connection_id)[1:] == [
        (1, RequestComplete(request_id=1, reply_count=0)),
        (2, RequestComplete(request_id=1, reply_count=0)),
        (
            3,
            OrderAccepted(
                request_id=1,
                client_order_id=make_client_order_id("A-1"),
                exchange_order_id=1,
                instrument_id=INSTRUMENT_ID,
                side=Side.SELL,
                price_e2=101,
                quantity_e1=10,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ),
    ], (
        "a status request changes nothing, so there is nothing to deduplicate: the "
        "same one asked twice gets two replies, and an order may take its request id"
    )


def test_the_reply_includes_an_order_sent_just_before_it(tmp_path: Path) -> None:
    venue = start_venue(tmp_path, CONFIG_WITH_ORDER_STATUS)
    connection_id = log_on(venue, A)
    venue.transport.receive(
        connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        + order_status_request_frame(sequence_number=2, request_id=2),
    )

    venue.gateway.run_cycle()

    assert numbered_messages_to(venue, connection_id)[2:] == [
        (
            2,
            OrderStatus(
                request_id=2,
                client_order_id=make_client_order_id("A-1"),
                instrument_id=INSTRUMENT_ID,
                exchange_order_id=1,
                side=Side.SELL,
                state=OrderState.OPEN,
                price_e2=101,
                quantity_e1=10,
                filled_e1=0,
                remaining_e1=10,
            ),
        ),
        (3, RequestComplete(request_id=2, reply_count=1)),
    ], (
        "the loop replies to a status request between two commands, so the order "
        "that reached the engine just before it is in the reply, and the reply "
        "follows that order's OrderAccepted"
    )


def send_an_order_a_status_request_and_an_order(venue: Venue) -> None:
    """A logs on, then sends two sells with a status request between them, in one
    read, and the venue runs a cycle."""
    connection_id = log_on(venue, A)
    venue.transport.receive(
        connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        + order_status_request_frame(sequence_number=2, request_id=2)
        + new_order_frame(
            sequence_number=3,
            side=Side.SELL,
            price_e2=102,
            quantity_e1=10,
            request_id=3,
            client_order_id="A-2",
        ),
    )
    venue.gateway.run_cycle()
