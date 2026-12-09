"""rendering.py: the one text format every render_state() is drawn in.

Tests throughout the exchange type these ladders out literally, so the format is
written out here, character for character.
"""

from textwrap import dedent

from exchange.rendering import (
    OrderLine,
    QueueAtPrice,
    TotalAtPrice,
    format_client_order_id,
    format_price,
    format_quantity,
    render_book,
    render_order,
    render_public_book,
    render_request_ids,
)
from helpers.participants import A, B
from protocol.types import (
    OrderState,
    OrderType,
    Price,
    Side,
)

# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_format_price:
    def test_a_price_is_drawn_in_euros_with_its_sign(self) -> None:
        assert format_price(10150) == "101.50"
        assert format_price(0) == "0.00"
        assert format_price(-2500) == "-25.00"
        assert format_price(-5) == "-0.05", (
            "-5 hundredths of a euro is -0.05, not -1.95"
        )


class Test_format_quantity:
    def test_a_quantity_is_drawn_in_megawatts_with_one_decimal(self) -> None:
        assert format_quantity(15) == "1.5"
        assert format_quantity(10) == "1.0", "a whole number of MW keeps its decimal"
        assert format_quantity(5) == "0.5", "less than one MW keeps its leading zero"
        assert format_quantity(0) == "0.0"


class Test_format_client_order_id:
    def test_a_client_order_id_escapes_invisible_bytes(self) -> None:
        assert format_client_order_id(b"A-1") == "A-1"
        assert format_client_order_id(b"A\x00\x07") == "A\\x00\\x07", (
            "a NUL and a bell are not visible, so each is drawn as \\xNN"
        )
        assert format_client_order_id(b"A 1") == "A\\x201", (
            "a space is escaped too, so an id never splits a line of the rendered state"
        )
        assert format_client_order_id(b"A\\x00") == "A\\x5cx00", (
            "a backslash is escaped too, so an escape in the rendered state is never "
            "the id's own text"
        )


class Test_render_order:
    def test_an_order_is_drawn_on_one_line_with_every_number_named(self) -> None:
        line = render_order(
            exchange_order_id=1,
            participant_id=A,
            client_order_id=b"A-1",
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=101,
            total_e1=10,
            filled_e1=4,
            remaining_e1=6,
            state=OrderState.OPEN,
        )

        assert line == (
            "#1 (p1) A-1: SELL LIMIT price_e2=101 total_e1=10 filled_e1=4 "
            "remaining_e1=6 OPEN\n"
        )


class Test_render_request_ids:
    def test_request_ids_are_drawn_in_the_order_given(self) -> None:
        assert render_request_ids(A, [16, 9]) == "p1: 16, 9\n", (
            "sorting is the caller's job, so the renderer keeps 16 before 9"
        )


class Test_render_book:
    def test_a_two_sided_book_renders_exactly_as_the_docstring_shows(
        self,
    ) -> None:
        bids = [
            QueueAtPrice(
                price_e2=100,
                order_lines=(
                    OrderLine(exchange_order_id=1, participant_id=A, remaining_e1=10),
                ),
            ),
        ]
        asks = [
            QueueAtPrice(
                price_e2=101,
                order_lines=(
                    OrderLine(exchange_order_id=2, participant_id=B, remaining_e1=10),
                    OrderLine(exchange_order_id=3, participant_id=A, remaining_e1=4),
                ),
            ),
            QueueAtPrice(
                price_e2=102,
                order_lines=(
                    OrderLine(exchange_order_id=4, participant_id=A, remaining_e1=5),
                ),
            ),
        ]

        assert render_book(bids=bids, asks=asks) == dedent("""\
            price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
            asks
              102: #4 (p1) 5
              101: #2 (p2) 10, #3 (p1) 4
            bids
              100: #1 (p1) 10
            """)

    def test_levels_and_orders_are_drawn_in_the_order_given(self) -> None:
        bids = [
            queue_at_price(
                99, [OrderLine(exchange_order_id=2, participant_id=B, remaining_e1=5)]
            ),
            queue_at_price(
                100,
                [
                    OrderLine(exchange_order_id=4, participant_id=A, remaining_e1=3),
                    OrderLine(exchange_order_id=1, participant_id=A, remaining_e1=10),
                ],
            ),
        ]

        assert render_book(bids=bids, asks=[]) == dedent("""\
            price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
            asks
            bids
              99: #2 (p2) 5
              100: #4 (p1) 3, #1 (p1) 10
            """)

    def test_an_empty_side_is_drawn_as_its_heading_alone(self) -> None:
        asks = [
            queue_at_price(
                101, [OrderLine(exchange_order_id=1, participant_id=A, remaining_e1=10)]
            )
        ]

        assert render_book(bids=[], asks=asks) == dedent("""\
            price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
            asks
              101: #1 (p1) 10
            bids
            """)

    def test_the_asks_are_mirrored_so_the_best_prices_meet_in_the_middle(self) -> None:
        bids = [
            queue_at_price(
                100, [OrderLine(exchange_order_id=1, participant_id=A, remaining_e1=10)]
            ),
            queue_at_price(
                99, [OrderLine(exchange_order_id=2, participant_id=A, remaining_e1=10)]
            ),
        ]
        asks = [
            queue_at_price(
                101, [OrderLine(exchange_order_id=3, participant_id=B, remaining_e1=10)]
            ),
            queue_at_price(
                102, [OrderLine(exchange_order_id=4, participant_id=B, remaining_e1=10)]
            ),
        ]

        assert render_book(bids=bids, asks=asks) == dedent("""\
            price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
            asks
              102: #4 (p2) 10
              101: #3 (p2) 10
            bids
              100: #1 (p1) 10
              99: #2 (p1) 10
            """)


class Test_render_public_book:
    def test_the_public_book_draws_totals_under_its_own_legend(self) -> None:
        bids = [TotalAtPrice(price_e2=100, total_quantity_e1=14)]
        asks = [
            TotalAtPrice(price_e2=101, total_quantity_e1=10),
            TotalAtPrice(price_e2=102, total_quantity_e1=5),
        ]

        assert render_public_book(bids=bids, asks=asks) == dedent("""\
            price_e2: total remaining_e1
            asks
              102: 5
              101: 10
            bids
              100: 14
            """)


def queue_at_price(price_e2: Price, order_lines: list[OrderLine]) -> QueueAtPrice:
    return QueueAtPrice(price_e2=price_e2, order_lines=tuple(order_lines))
