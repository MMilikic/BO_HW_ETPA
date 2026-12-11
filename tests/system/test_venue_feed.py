"""The whole venue as the market sees it: what goes out on the feed, beside what each
participant heard.

Each test is a transcript, written as its own lines: participants log on, write
frames, and the venue runs its cycles. What is asserted is what the venue put out on
the incremental channel, and what its participants heard.
"""

from pathlib import Path
from textwrap import dedent

from exchange.gateway.transport import ConnectionId
from exchange.publisher.outbound_messages import FeedChannel
from exchange.rendering import TotalAtPrice, render_public_book
from helpers.assertions import assert_events, assert_ladder
from helpers.clock import WALL_CLOCK_START_NS
from helpers.frames import cancel_order_frame, modify_order_frame, new_order_frame
from helpers.participants import A, B
from helpers.venue import (
    Venue,
    decoded_datagrams,
    log_on,
    messages_on,
    messages_to,
    start_venue,
    venue_book,
)
from protocol.messages import Delta, Fill, PublicTrade
from protocol.types import Price, Quantity, Side

# What the venue puts on the incremental channel comes from two of the student's
# functions, which a failure here names.
YOUR_FEED_CODE = (
    "The feed's messages come from your code: the public book's apply gives the price "
    "levels each command changed, and the incremental channel's publish turns those "
    "levels and the trades into messages, each with the next number."
)


def test_one_trade_is_heard_on_the_feed_as_a_public_trade_between_two_deltas(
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
        messages_on(venue, FeedChannel.INCREMENTAL),
        [
            Delta(
                instrument_id=1, side=Side.SELL, price_e2=101, new_total_quantity_e1=10
            ),
            PublicTrade(
                instrument_id=1,
                trade_id=1,
                price_e2=101,
                quantity_e1=10,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Delta(
                instrument_id=1, side=Side.SELL, price_e2=101, new_total_quantity_e1=0
            ),
        ],
        causes=YOUR_FEED_CODE,
    )


def test_successive_trades_go_out_on_the_feed_in_the_order_they_happened(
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

    assert_events(
        messages_on(venue, FeedChannel.INCREMENTAL),
        [
            Delta(
                instrument_id=1, side=Side.SELL, price_e2=101, new_total_quantity_e1=10
            ),
            PublicTrade(
                instrument_id=1,
                trade_id=1,
                price_e2=101,
                quantity_e1=4,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Delta(
                instrument_id=1, side=Side.SELL, price_e2=101, new_total_quantity_e1=6
            ),
            PublicTrade(
                instrument_id=1,
                trade_id=2,
                price_e2=101,
                quantity_e1=6,
                aggressor_side=Side.BUY,
                trade_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
            Delta(
                instrument_id=1, side=Side.SELL, price_e2=101, new_total_quantity_e1=0
            ),
        ],
        causes=YOUR_FEED_CODE,
    )


def test_the_public_trades_and_each_participants_fills_tell_the_same_trades(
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
            quantity_e1=4,
            request_id=1,
            client_order_id="A-1",
        )
        + new_order_frame(
            sequence_number=2,
            side=Side.SELL,
            price_e2=102,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-2",
        ),
    )
    venue.gateway.run_cycle()

    venue.transport.receive(
        b_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.BUY,
            price_e2=102,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        ),
    )
    venue.gateway.run_cycle()

    public_trades = [
        (message.trade_id, message.price_e2, message.quantity_e1)
        for message in messages_on(venue, FeedChannel.INCREMENTAL)
        if isinstance(message, PublicTrade)
    ]
    assert public_trades == [(1, 101, 4), (2, 102, 6)], (
        "B's buy sweeps two levels: two public trades on the feed, as "
        f"(trade_id, price_e2, quantity_e1). {YOUR_FEED_CODE}"
    )
    assert fills_heard(venue, a_connection_id) == [(1, 101, 4), (2, 102, 6)], (
        "the maker heard each public trade once, as a fill with its trade_id"
    )
    assert fills_heard(venue, b_connection_id) == [(1, 101, 4), (2, 102, 6)], (
        "the taker should also hear each public trade once, as a fill: two fills per "
        "public trade, and no more"
    )


def test_the_incremental_channel_numbers_its_messages_from_1_one_at_a_time(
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

    assert feed_numbered_messages(venue) == [
        ("Delta", 1),
        ("PublicTrade", 2),
        ("Delta", 3),
    ], (
        "every message on the incremental channel takes the next number, so a "
        f"listener that sees one skipped knows it lost a datagram. {YOUR_FEED_CODE}"
    )


def test_the_book_rebuilt_from_the_feed_is_the_engines_book_seen_from_outside(
    tmp_path: Path,
) -> None:
    """The publisher's own tests feed it events typed out by hand. The trap is that
    the real engine's events may not be what those tests assume."""
    venue = start_venue(tmp_path)
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(
        a_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=102,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        + new_order_frame(
            sequence_number=2,
            side=Side.SELL,
            price_e2=102,
            quantity_e1=4,
            request_id=2,
            client_order_id="A-2",
        )
        + new_order_frame(
            sequence_number=3,
            side=Side.SELL,
            price_e2=103,
            quantity_e1=10,
            request_id=3,
            client_order_id="A-3",
        ),
    )
    venue.gateway.run_cycle()
    venue.transport.receive(
        b_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.BUY,
            price_e2=99,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        )
        + new_order_frame(
            sequence_number=2,
            side=Side.BUY,
            price_e2=100,
            quantity_e1=5,
            request_id=2,
            client_order_id="B-2",
        )
        + new_order_frame(
            sequence_number=3,
            side=Side.BUY,
            price_e2=102,
            quantity_e1=6,
            request_id=3,
            client_order_id="B-3",
        )
        + modify_order_frame(
            sequence_number=4,
            request_id=4,
            client_order_id="B-1",
            price_e2=98,
            quantity_e1=8,
        ),
    )
    venue.gateway.run_cycle()
    venue.transport.receive(
        a_connection_id,
        cancel_order_frame(sequence_number=4, request_id=4, client_order_id="A-3")
        + new_order_frame(
            sequence_number=5,
            side=Side.SELL,
            price_e2=100,
            quantity_e1=5,
            request_id=5,
            client_order_id="A-4",
        ),
    )
    venue.gateway.run_cycle()

    assert_ladder(
        venue_book(venue),
        "book\n"
        "  price_e2: #exchange_order_id (p participant_id) remaining_e1, "
        "queue front first\n"
        "  asks\n"
        "    102: #1 (p1) 4, #2 (p1) 4\n"
        "  bids\n"
        "    98: #4 (p2) 8\n",
    )
    assert_ladder(
        book_rebuilt_from_the_incremental_channel(venue),
        dedent("""\
        price_e2: total remaining_e1
        asks
          102: 8
        bids
          98: 8
        """),
        causes=YOUR_FEED_CODE,
    )


def book_rebuilt_from_the_incremental_channel(venue: Venue) -> str:
    """The book a listener rebuilds from every datagram on the incremental channel,
    drawn as the publisher draws its own."""
    totals_e1_by_side_and_price_e2: dict[Side, dict[Price, Quantity]] = {
        Side.BUY: {},
        Side.SELL: {},
    }
    for message in messages_on(venue, FeedChannel.INCREMENTAL):
        if not isinstance(message, Delta):
            continue
        totals_e1_by_price_e2 = totals_e1_by_side_and_price_e2[message.side]
        if message.new_total_quantity_e1 == 0:
            assert message.price_e2 in totals_e1_by_price_e2, (
                f"the feed emptied {message.side.name} {message.price_e2}, a level it "
                f"never announced. {YOUR_FEED_CODE}"
            )
            del totals_e1_by_price_e2[message.price_e2]
        else:
            totals_e1_by_price_e2[message.price_e2] = message.new_total_quantity_e1
    bids = [
        TotalAtPrice(
            price_e2=price_e2,
            total_quantity_e1=totals_e1_by_side_and_price_e2[Side.BUY][price_e2],
        )
        for price_e2 in sorted(totals_e1_by_side_and_price_e2[Side.BUY], reverse=True)
    ]
    asks = [
        TotalAtPrice(
            price_e2=price_e2,
            total_quantity_e1=totals_e1_by_side_and_price_e2[Side.SELL][price_e2],
        )
        for price_e2 in sorted(totals_e1_by_side_and_price_e2[Side.SELL])
    ]
    return render_public_book(bids, asks)


def fills_heard(
    venue: Venue, connection_id: ConnectionId
) -> list[tuple[int, Price, Quantity]]:
    """Each fill the connection heard, as (trade_id, price_e2, quantity_e1)."""
    return [
        (message.trade_id, message.price_e2, message.quantity_e1)
        for message in messages_to(venue, connection_id)
        if isinstance(message, Fill)
    ]


def feed_numbered_messages(venue: Venue) -> list[tuple[str, int]]:
    """Each message on the incremental channel by name, with its sequence number."""
    return [
        (type(message).__name__, header.sequence_number)
        for header, message in decoded_datagrams(venue, FeedChannel.INCREMENTAL)
    ]
