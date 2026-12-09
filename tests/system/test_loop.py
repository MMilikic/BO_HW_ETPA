"""loop.py: the order of work in a cycle, seen from outside, as bytes in and out.

These drive a whole venue on a fake transport and a fake clock, one cycle at a time,
and read back what it wrote, what it journalled and what its engine holds.
"""

from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from exchange import commands
from exchange.gateway.transport import ConnectionId
from exchange.journal import read_journal
from exchange.publisher.outbound_messages import FeedChannel
from helpers.assertions import assert_events, assert_ladder
from helpers.clock import WALL_CLOCK_START_NS
from helpers.commands import (
    cancel_order,
    mass_cancel,
    modify_order,
    new_order,
)
from helpers.configs import CONFIG
from helpers.frames import (
    impossible_length_header,
    logon_frame,
    logout_frame,
    new_order_frame,
    new_order_frame_with_a_bad_side,
    order_status_request_frame,
)
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, B, make_client_order_id
from helpers.transport import FakeTransport
from helpers.venue import (
    Venue,
    decoded_datagrams,
    log_on,
    messages_on,
    messages_to,
    start_venue,
    venue_book,
)
from protocol.codec import encode_order_frame
from protocol.messages import (
    CancelOrder,
    FeedHeartbeat,
    Fill,
    LogonAccepted,
    MassCancel,
    ModifyOrder,
    NewOrder,
    OrderAccepted,
    PublicTrade,
    Request,
    RequestRejected,
)
from protocol.types import (
    NO_CLIENT_ORDER_ID,
    OrderType,
    ReasonCode,
    Side,
)

# Heartbeats a test can reach before a snapshot is due.
HEARTBEAT_INTERVAL_NS = 1_000
QUICK_HEARTBEATS_CONFIG = replace(
    CONFIG,
    feed_heartbeat_interval_ns=HEARTBEAT_INTERVAL_NS,
)
WAIT_BEHIND_THE_CAP_NS = 1_000_000
SEQUENCED_WALL_CLOCK_BEHIND_THE_CAP_NS = WALL_CLOCK_START_NS + WAIT_BEHIND_THE_CAP_NS


@dataclass(frozen=True, kw_only=True)
class RequestCase:
    message: Request
    expected_command: commands.Command


# The participant, the request id and the frame's number all differ, so a field copied
# from the wrong one shows.
REQUEST_CASES = [
    RequestCase(
        message=NewOrder(
            request_id=5,
            client_order_id=make_client_order_id("B-1"),
            instrument_id=INSTRUMENT_ID,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=101,
            quantity_e1=10,
        ),
        expected_command=new_order(
            B,
            Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=5,
            client_order_id="B-1",
            received_wall_clock_ns=WALL_CLOCK_START_NS,
            engine_sequence_number=1,
            sequenced_wall_clock_ns=SEQUENCED_WALL_CLOCK_BEHIND_THE_CAP_NS,
        ),
    ),
    RequestCase(
        message=CancelOrder(request_id=5, client_order_id=make_client_order_id("B-1")),
        expected_command=cancel_order(
            B,
            request_id=5,
            client_order_id="B-1",
            received_wall_clock_ns=WALL_CLOCK_START_NS,
            engine_sequence_number=1,
            sequenced_wall_clock_ns=SEQUENCED_WALL_CLOCK_BEHIND_THE_CAP_NS,
        ),
    ),
    RequestCase(
        message=ModifyOrder(
            request_id=5,
            client_order_id=make_client_order_id("B-1"),
            price_e2=101,
            quantity_e1=4,
        ),
        expected_command=modify_order(
            B,
            request_id=5,
            client_order_id="B-1",
            price_e2=101,
            quantity_e1=4,
            received_wall_clock_ns=WALL_CLOCK_START_NS,
            engine_sequence_number=1,
            sequenced_wall_clock_ns=SEQUENCED_WALL_CLOCK_BEHIND_THE_CAP_NS,
        ),
    ),
    RequestCase(
        message=MassCancel(request_id=5),
        expected_command=mass_cancel(
            B,
            request_id=5,
            received_wall_clock_ns=WALL_CLOCK_START_NS,
            engine_sequence_number=1,
            sequenced_wall_clock_ns=SEQUENCED_WALL_CLOCK_BEHIND_THE_CAP_NS,
        ),
    ),
]
REQUEST_NAMES = [type(request_case.message).__name__ for request_case in REQUEST_CASES]


def test_a_cycle_processes_at_most_the_cap_and_the_rest_wait(tmp_path: Path) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=2))
    a_connection_id = log_on(venue, A)
    venue.transport.receive(
        a_connection_id, sell_frame(1) + sell_frame(2) + sell_frame(3)
    )

    venue.gateway.run_cycle()
    accepted_exchange_order_ids_after_one_cycle = accepted_exchange_order_ids(
        venue, a_connection_id
    )
    venue.gateway.run_cycle()

    assert accepted_exchange_order_ids_after_one_cycle == [1, 2], (
        "a cap of two: two frames this cycle, and the third waits in its queue"
    )
    assert accepted_exchange_order_ids(venue, a_connection_id) == [1, 2, 3], (
        "the third frame goes in the next cycle"
    )


def test_a_cycle_that_starts_with_frames_still_queued_polls_without_waiting(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=1))
    a_connection_id = log_on(venue, A)
    venue.transport.receive(a_connection_id, sell_frame(1) + sell_frame(2))
    venue.gateway.run_cycle()

    venue.gateway.run_cycle()

    assert venue.transport.get_last_poll_timeout_ms() == 0, (
        "a frame was still queued from the cycle before, so the venue must not wait: "
        "waiting with work in hand drains a backlog at the poll's pace, and its queue "
        "wait would measure the venue's own sleep"
    )


def test_a_cycle_with_nothing_queued_waits_for_input(tmp_path: Path) -> None:
    venue = start_venue(tmp_path)
    log_on(venue, A)

    venue.gateway.run_cycle()

    assert venue.transport.get_last_poll_timeout_ms() == CONFIG.poll_timeout_ms, (
        "with nothing queued the venue waits for input, up to poll_timeout_ms: it "
        "shares a laptop, so it sleeps rather than spin. A real low-latency gateway "
        "often spins on a core of its own, trading the core for the wake-up time"
    )


def test_connections_take_turns_one_frame_at_a_time(tmp_path: Path) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(
        a_connection_id, sell_frame(1) + sell_frame(2) + sell_frame(3)
    )
    venue.transport.receive(b_connection_id, buy_frame(1) + buy_frame(2) + buy_frame(3))

    venue.gateway.run_cycle()

    assert accepted_exchange_order_ids(venue, a_connection_id) == [1, 3, 5], (
        "the engine numbers orders as it receives them: A's are every other one, so "
        "the two connections were served in turn, not one drained before the other"
    )
    assert accepted_exchange_order_ids(venue, b_connection_id) == [2, 4, 6]


def test_the_turns_go_on_from_the_connection_after_the_last_one_served(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=1))
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(a_connection_id, sell_frame(1) + sell_frame(2))
    venue.transport.receive(b_connection_id, buy_frame(1) + buy_frame(2))

    venue.gateway.run_cycle()
    venue.gateway.run_cycle()

    assert len(accepted_exchange_order_ids(venue, a_connection_id)) == 1, (
        "a cap of one: one frame a cycle, and over two cycles each connection gets "
        "one. Starting each cycle from the front again, A would get both and B none"
    )
    assert len(accepted_exchange_order_ids(venue, b_connection_id)) == 1


def test_one_connections_burst_does_not_delay_another(tmp_path: Path) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=4))
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    a_burst_of_frames = b"".join(
        sell_frame(sequence_number) for sequence_number in range(1, 101)
    )
    venue.transport.receive(a_connection_id, a_burst_of_frames)
    venue.transport.receive(b_connection_id, buy_frame(1))

    venue.gateway.run_cycle()

    assert len(accepted_exchange_order_ids(venue, b_connection_id)) == 1, (
        "with a hundred of A's frames queued and a cap of four, B's one frame is "
        "still processed in the first cycle: A's burst waits in A's own queue"
    )


def test_an_order_carries_the_time_it_arrived_not_the_time_it_was_processed(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=1))
    a_connection_id = log_on(venue, A)
    venue.transport.receive(a_connection_id, sell_frame(1) + sell_frame(2))

    venue.gateway.run_cycle()
    venue.clock.advance(WAIT_BEHIND_THE_CAP_NS)
    venue.gateway.run_cycle()

    second_order_accepted_message = order_accepted_messages(venue, a_connection_id)[1]
    assert (
        second_order_accepted_message.received_wall_clock_ns == WALL_CLOCK_START_NS
    ), (
        "the second frame waited a cycle behind the cap, a millisecond, but it arrived "
        "with the first: the stamp says when it arrived, so the venue's "
        "own queue wait is not hidden from the participant"
    )


def test_a_trade_carries_the_time_it_was_sequenced_not_the_time_its_order_arrived(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=1))
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(a_connection_id, sell_frame(1))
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
    venue.clock.advance(WAIT_BEHIND_THE_CAP_NS)
    venue.gateway.run_cycle()

    b_fill = only_fill(venue, b_connection_id)
    a_fill = only_fill(venue, a_connection_id)
    b_order_accepted = order_accepted_messages(venue, b_connection_id)[0]
    assert b_order_accepted.received_wall_clock_ns == WALL_CLOCK_START_NS, (
        "B's buy arrived in the first cycle, with A's sell"
    )
    assert b_fill.trade_wall_clock_ns == WALL_CLOCK_START_NS + WAIT_BEHIND_THE_CAP_NS, (
        "the buy waited a cycle behind the cap, a millisecond, and matched when it was "
        "sequenced: the trade happened then, not when the buy arrived"
    )
    assert a_fill.trade_wall_clock_ns == b_fill.trade_wall_clock_ns, (
        "one trade, one time: the maker's fill carries the same time as the taker's"
    )


def test_the_public_trade_carries_the_time_its_trade_was_sequenced(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=1))
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(a_connection_id, sell_frame(1))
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
    venue.clock.advance(WAIT_BEHIND_THE_CAP_NS)
    venue.gateway.run_cycle()

    public_trades = [
        message
        for message in messages_on(venue, FeedChannel.INCREMENTAL)
        if isinstance(message, PublicTrade)
    ]
    assert [trade.trade_wall_clock_ns for trade in public_trades] == [
        WALL_CLOCK_START_NS + WAIT_BEHIND_THE_CAP_NS
    ], (
        "the buy waited a cycle behind the cap, a millisecond, and the public trade "
        "carries the time it was sequenced, as the two fills do; your incremental "
        "channel's publish builds it from the trade"
    )


def test_a_trade_carries_the_wall_clock_as_read_even_when_it_steps_back(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(a_connection_id, sell_frame(1))
    venue.transport.receive(b_connection_id, buy_at_frame(1, price_e2=101))
    venue.gateway.run_cycle()
    venue.clock.step_wall_clock(-1_000_000)
    venue.transport.receive(a_connection_id, sell_frame(2))
    venue.transport.receive(b_connection_id, buy_at_frame(2, price_e2=102))

    venue.gateway.run_cycle()

    assert [fill.trade_wall_clock_ns for fill in fills(venue, b_connection_id)] == [
        WALL_CLOCK_START_NS,
        WALL_CLOCK_START_NS - 1_000_000,
    ], (
        "the wall clock stepped back a millisecond between the two trades, and the "
        "second trade carries the reading as the sequencer took it: the sequence "
        "number orders the trades, so the venue does not bend its clock to agree"
    )


def test_a_logout_and_a_close_in_the_same_poll_free_the_participant_to_log_on(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    venue.transport.receive(a_connection_id, logout_frame())
    venue.transport.disconnect(a_connection_id)

    venue.gateway.run_cycle()
    new_connection_id = log_on(venue, A)

    assert messages_to(venue, new_connection_id) == [
        LogonAccepted(
            next_outbound_sequence_number=1,
        )
    ], (
        "the Logout makes the venue close the connection, and the venue's close "
        "replaces the end that the client's close queued, so the session is detached "
        "exactly once and a new logon is accepted"
    )


def test_frames_queued_behind_a_venue_close_are_never_processed(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    venue.transport.receive(a_connection_id, logout_frame() + logon_frame(A))

    venue.gateway.run_cycle()
    new_connection_id = log_on(venue, A)

    assert messages_to(venue, a_connection_id) == [
        LogonAccepted(
            next_outbound_sequence_number=1,
        )
    ], "the Logon behind the Logout is dropped when the venue closes, with no reply"
    assert messages_to(venue, new_connection_id) == [
        LogonAccepted(
            next_outbound_sequence_number=1,
        )
    ], "the dropped Logon bound no session, so a new connection can log on"


def test_a_clients_last_orders_before_it_closes_still_reach_the_engine(
    tmp_path: Path,
) -> None:
    """The bug is detaching the session when the end is read, rather than in its turn.
    The order queued ahead of the end would then be refused as not logged on."""
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    venue.transport.receive(a_connection_id, sell_frame(1))
    venue.transport.disconnect(a_connection_id)

    venue.gateway.run_cycle()

    assert_ladder(
        venue_book(venue),
        "book\n"
        "  price_e2: #exchange_order_id (p participant_id) remaining_e1, "
        "queue front first\n"
        "  asks\n"
        "    101: #1 (p1) 10\n"
        "  bids\n",
    )


def test_a_connection_is_removed_only_once_its_end_has_been_processed(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=1))
    a_connection_id = log_on(venue, A)
    venue.transport.receive(a_connection_id, sell_frame(1))
    venue.transport.disconnect(a_connection_id)

    venue.gateway.run_cycle()
    venue.gateway.run_cycle()
    new_connection_id = log_on(venue, A)

    assert messages_to(venue, new_connection_id)[0] == LogonAccepted(
        next_outbound_sequence_number=2,
    ), (
        "with a cap of one, the order went in the first cycle and the end in the "
        "second; only then was the old connection removed and its session freed. "
        "If the connection were removed while its end still waited, the session "
        "would stay bound for good"
    )


def test_a_cycle_with_no_traffic_still_does_the_time_based_work(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, QUICK_HEARTBEATS_CONFIG)

    venue.clock.advance(2 * HEARTBEAT_INTERVAL_NS)
    venue.gateway.run_cycle()

    assert messages_on(venue, FeedChannel.INCREMENTAL)[-1:] == [FeedHeartbeat()], (
        "a cycle with no traffic should still send the feed's heartbeat: on a quiet "
        "feed it is a listener's only anchor. Your incremental channel's on_time "
        "sends it"
    )


def test_the_time_based_work_comes_after_the_cycles_input_is_processed(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, QUICK_HEARTBEATS_CONFIG)
    a_connection_id = log_on(venue, A)
    venue.clock.advance(2 * HEARTBEAT_INTERVAL_NS)
    venue.transport.receive(a_connection_id, sell_frame(1))

    venue.gateway.run_cycle()

    numbered_feed_messages = [
        (type(message).__name__, header.sequence_number)
        for header, message in decoded_datagrams(venue, FeedChannel.INCREMENTAL)
    ]
    assert numbered_feed_messages == [("Delta", 1), ("FeedHeartbeat", 2)], (
        "the cycle's order goes out on the feed before the publisher is handed the "
        "time, so the heartbeat that falls due in the same cycle carries the number "
        "after the order's delta. Your incremental channel's on_time gives a "
        "heartbeat the next number without taking it"
    )


def test_engine_sequence_numbers_have_no_gaps(tmp_path: Path) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    not_logged_on_connection_id = venue.transport.connect()
    venue.transport.receive(a_connection_id, sell_frame(1) + sell_frame(2))
    venue.transport.receive(not_logged_on_connection_id, buy_frame(1))
    venue.gateway.run_cycle()
    venue.transport.disconnect(a_connection_id)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(b_connection_id, buy_frame(1))
    venue.gateway.run_cycle()

    _, journalled_commands = read_journal(venue.journal_path)

    assert [command.engine_sequence_number for command in journalled_commands] == [
        1,
        2,
        3,
    ], (
        "only what reaches the engine is numbered: logons, refused frames and a "
        "disconnect that cancels nothing take no number, so the sequence runs 1, 2, 3 "
        "with nothing missing"
    )


@pytest.mark.parametrize("request_case", REQUEST_CASES, ids=REQUEST_NAMES)
def test_each_request_is_journalled_as_its_command_for_the_participant(
    tmp_path: Path, request_case: RequestCase
) -> None:
    venue = start_venue(tmp_path, replace(CONFIG, max_inbound_frames_per_cycle=1))
    b_connection_id = log_on(venue, B)
    refused_frame_ahead_of_the_request = new_order_frame_with_a_bad_side(
        sequence_number=2
    )
    venue.transport.receive(
        b_connection_id,
        refused_frame_ahead_of_the_request
        + encode_order_frame(sequence_number=3, message=request_case.message),
    )

    venue.gateway.run_cycle()
    venue.clock.advance(WAIT_BEHIND_THE_CAP_NS)
    venue.gateway.run_cycle()

    _, journalled_commands = read_journal(venue.journal_path)
    assert journalled_commands == [request_case.expected_command], (
        "the command is the request, plus the participant of the session it came on "
        "and the moment it arrived. The sequencer numbers it a cycle later, behind "
        "the refused frame, and gives it the wall clock's time then, so the two times "
        "differ"
    )


def test_a_status_request_is_refused_while_order_status_is_not_enabled(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    connection_id = log_on(venue, A)
    venue.transport.receive(
        connection_id, order_status_request_frame(sequence_number=1, request_id=1)
    )

    venue.gateway.run_cycle()

    messages_after_the_logon = messages_to(venue, connection_id)[1:]
    assert messages_after_the_logon == [
        RequestRejected(
            request_id=1,
            client_order_id=NO_CLIENT_ORDER_ID,
            instrument_id=INSTRUMENT_ID,
            reason_code=ReasonCode.REQUEST_TYPE_NOT_SUPPORTED,
        ),
    ], (
        "order_status is not enabled, so the venue refuses a status request, as it "
        "refuses an order type it does not offer"
    )


def test_a_full_outbound_buffer_disconnects_that_participant_and_no_other(
    tmp_path: Path,
) -> None:
    venue = start_venue(
        tmp_path, transport=FakeTransport(max_outbound_bytes_per_connection=100)
    )
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.stop_reading(a_connection_id)

    venue.transport.receive(a_connection_id, sell_frame(1) + sell_frame(2))
    venue.transport.receive(b_connection_id, buy_frame(1))
    venue.gateway.run_cycle()
    venue.transport.receive(b_connection_id, buy_frame(2))
    venue.gateway.run_cycle()

    assert venue.transport.is_closed(a_connection_id), (
        "A stopped reading, and its second acceptance would take the bytes queued for "
        "A past the bound: the venue hangs up rather than hold more"
    )
    assert accepted_exchange_order_ids(venue, b_connection_id) == [2, 4], (
        "B is served as before, in that cycle and the next"
    )


def test_an_impossible_frame_length_closes_that_connection_and_no_other(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(
        a_connection_id, impossible_length_header(sequence_number=1)
    )
    venue.transport.receive(b_connection_id, buy_frame(1))

    venue.gateway.run_cycle()

    assert venue.transport.is_closed(a_connection_id), (
        "a length no frame can have means the stream cannot be split into frames: "
        "the venue says why and hangs up"
    )
    assert accepted_exchange_order_ids(venue, b_connection_id) == [1], (
        "B's order in the same cycle is processed as if nothing happened"
    )
    # B's order is the whole journal: nothing from A's connection, not even its end,
    # became a command.
    _, journalled_commands = read_journal(venue.journal_path)
    assert_events(
        journalled_commands,
        [
            new_order(
                B,
                Side.BUY,
                price_e2=89,
                quantity_e1=10,
                request_id=1,
                client_order_id="B-1",
                received_wall_clock_ns=WALL_CLOCK_START_NS,
                engine_sequence_number=1,
                sequenced_wall_clock_ns=WALL_CLOCK_START_NS,
            )
        ],
    )


def sell_frame(sequence_number: int) -> bytes:
    """A's sell of 10 at 100 plus `sequence_number`. Its ids are derived from the
    sequence number, so each frame is a new order."""
    return new_order_frame(
        sequence_number=sequence_number,
        side=Side.SELL,
        price_e2=100 + sequence_number,
        quantity_e1=10,
        request_id=sequence_number,
        client_order_id=f"A-{sequence_number}",
    )


def buy_frame(sequence_number: int) -> bytes:
    """B's buy of 10 at 90 minus `sequence_number`, below every sell here, so nothing
    trades. Its ids are derived from the sequence number."""
    return new_order_frame(
        sequence_number=sequence_number,
        side=Side.BUY,
        price_e2=90 - sequence_number,
        quantity_e1=10,
        request_id=sequence_number,
        client_order_id=f"B-{sequence_number}",
    )


def buy_at_frame(sequence_number: int, *, price_e2: int) -> bytes:
    """B's buy of 10 at `price_e2`. Its ids are derived from the sequence number."""
    return new_order_frame(
        sequence_number=sequence_number,
        side=Side.BUY,
        price_e2=price_e2,
        quantity_e1=10,
        request_id=sequence_number,
        client_order_id=f"B-{sequence_number}",
    )


def order_accepted_messages(
    venue: Venue, connection_id: ConnectionId
) -> list[OrderAccepted]:
    return [
        message
        for message in messages_to(venue, connection_id)
        if isinstance(message, OrderAccepted)
    ]


def only_fill(venue: Venue, connection_id: ConnectionId) -> Fill:
    fills_on_the_connection = fills(venue, connection_id)
    assert len(fills_on_the_connection) == 1, (
        f"expected one fill on the connection, found {fills_on_the_connection}"
    )
    return fills_on_the_connection[0]


def fills(venue: Venue, connection_id: ConnectionId) -> list[Fill]:
    return [
        message
        for message in messages_to(venue, connection_id)
        if isinstance(message, Fill)
    ]


def accepted_exchange_order_ids(venue: Venue, connection_id: ConnectionId) -> list[int]:
    """The exchange order id of each order accepted on the connection, in order."""
    return [
        message.exchange_order_id
        for message in order_accepted_messages(venue, connection_id)
    ]
