"""public_book.py: how the publisher turns the engine's events about orders into
totals per price.
"""

from textwrap import dedent

import pytest

from exchange.events import CommandCompleted
from exchange.publisher.public_book import PriceLevel, PublicBook
from helpers.assertions import assert_events, assert_ladder
from helpers.events import (
    order_accepted,
    order_cancelled_from_book,
    order_cancelled_in_matching,
    order_modified_losing_priority,
    order_modified_retaining_priority,
    order_rested,
    trade,
)
from helpers.participants import A, B
from protocol.types import ReasonCode, Side

# Every test after _apply_event's changes the book through it, so their failures name
# it.
ALSO_YOUR_APPLY_EVENT = (
    "This test changes the book through your _apply_event, whose own tests come first."
)

# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_apply_event:
    def test_an_order_that_rests_adds_its_quantity_to_its_level(self) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )

        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=4
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              101: 14
            bids
            """),
        )

    def test_a_trade_takes_its_quantity_off_the_makers_level(self) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )

        public_book._apply_event(
            trade(
                trade_id=1,
                price_e2=101,
                quantity_e1=4,
                aggressor_side=Side.BUY,
                maker=A,
                maker_exchange_order_id=1,
                maker_remaining_e1=6,
                taker=B,
                taker_exchange_order_id=2,
                taker_remaining_e1=0,
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              101: 6
            bids
            """),
        )

    def test_a_trade_that_fills_its_maker_takes_it_off_its_level(self) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=5
            )
        )
        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=2, price_e2=102, remaining_e1=5
            )
        )

        public_book._apply_event(
            trade(
                trade_id=1,
                price_e2=101,
                quantity_e1=5,
                aggressor_side=Side.BUY,
                maker=A,
                maker_exchange_order_id=1,
                maker_remaining_e1=0,
                taker=B,
                taker_exchange_order_id=3,
                taker_remaining_e1=0,
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              102: 5
            bids
            """),
        )

    def test_a_cancel_from_the_book_takes_off_exactly_what_it_cancelled(self) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )
        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=4
            )
        )

        public_book._apply_event(
            order_cancelled_from_book(
                B,
                exchange_order_id=2,
                cancelled_e1=4,
                reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                request_id=2,
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              101: 10
            bids
            """),
        )

    def test_a_level_that_empties_disappears(self) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )
        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=2, price_e2=102, remaining_e1=5
            )
        )

        public_book._apply_event(
            order_cancelled_from_book(
                A,
                exchange_order_id=1,
                cancelled_e1=10,
                reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                request_id=2,
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              102: 5
            bids
            """),
        )

    def test_a_modify_that_keeps_its_priority_takes_off_only_what_came_off(
        self,
    ) -> None:
        """A's order rested with 10, and a trade left it 6. Its modify to a total of 8,
        of which 4 have filled, leaves it 4, so 2 come off. The bug is taking off the
        difference between the old and the new total, or reading the 4 as what came
        off."""
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )
        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=5
            )
        )
        public_book._apply_event(
            trade(
                trade_id=1,
                price_e2=101,
                quantity_e1=4,
                aggressor_side=Side.BUY,
                maker=A,
                maker_exchange_order_id=1,
                maker_remaining_e1=6,
                taker=B,
                taker_exchange_order_id=3,
                taker_remaining_e1=0,
            )
        )

        public_book._apply_event(
            order_modified_retaining_priority(
                A,
                exchange_order_id=1,
                price_e2=101,
                total_e1=8,
                remaining_e1=4,
                request_id=2,
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              101: 9
            bids
            """),
        )

    def test_a_modify_that_keeps_its_priority_and_takes_nothing_off_changes_nothing(
        self,
    ) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )

        public_book._apply_event(
            order_modified_retaining_priority(
                A,
                exchange_order_id=1,
                price_e2=101,
                total_e1=10,
                remaining_e1=10,
                request_id=2,
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              101: 10
            bids
            """),
        )

    def test_a_modify_to_a_new_price_moves_the_quantity_to_the_new_level(self) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )
        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=5
            )
        )

        public_book._apply_event(
            order_modified_losing_priority(
                A,
                exchange_order_id=1,
                price_e2=102,
                total_e1=10,
                request_id=2,
            )
        )
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=102, remaining_e1=10
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              102: 10
              101: 5
            bids
            """),
        )

    def test_an_ioc_remainder_never_rested_so_its_cancel_changes_no_level(self) -> None:
        """B's IOC had 7 left when matching ended, and they are cancelled in matching
        without ever resting; B's other order rests at 102. The bug is taking every
        cancel off a level, as a cancel from the book is: that fails on the first order
        that never rested."""
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                B, Side.SELL, exchange_order_id=3, price_e2=102, remaining_e1=5
            )
        )

        public_book._apply_event(
            order_cancelled_in_matching(
                B,
                exchange_order_id=2,
                cancelled_e1=7,
                reason_code=ReasonCode.IOC_REMAINDER,
                request_id=1,
            )
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              102: 5
            bids
            """),
        )

    def test_an_event_that_moves_no_order_changes_no_level(self) -> None:
        """The bug is treating an OrderAccepted as the order joining its level: the
        OrderRested that may follow it is what does that."""
        public_book = PublicBook()

        public_book._apply_event(
            order_accepted(
                A,
                Side.SELL,
                exchange_order_id=1,
                price_e2=101,
                total_e1=10,
                request_id=1,
            )
        )
        public_book._apply_event(
            CommandCompleted(participant_id=A, request_id=2, reply_count=0)
        )

        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
            bids
            """),
        )

    def test_a_trade_against_an_order_that_the_public_book_does_not_hold_raises(
        self,
    ) -> None:
        """A public book that skips the trade drifts from the engine's book with no
        error."""
        public_book = PublicBook()

        with pytest.raises(KeyError):
            public_book._apply_event(
                trade(
                    trade_id=1,
                    price_e2=101,
                    quantity_e1=4,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=1,
                    maker_remaining_e1=6,
                    taker=B,
                    taker_exchange_order_id=2,
                    taker_remaining_e1=0,
                )
            )

    def test_resting_an_order_that_the_public_book_already_holds_raises(self) -> None:
        """A public book that takes the second OrderRested counts the order twice."""
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )

        with pytest.raises(ValueError):
            public_book._apply_event(
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            )

    def test_a_cancel_from_the_book_of_an_order_that_the_public_book_does_not_hold_raises(
        self,
    ) -> None:
        """A public book that skips the cancel drifts from the engine's book with no
        error."""
        public_book = PublicBook()

        with pytest.raises(KeyError):
            public_book._apply_event(
                order_cancelled_from_book(
                    A,
                    exchange_order_id=1,
                    cancelled_e1=10,
                    reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                    request_id=2,
                )
            )

    def test_a_modify_that_keeps_its_priority_of_an_order_that_the_public_book_does_not_hold_raises(
        self,
    ) -> None:
        """A public book that skips the modify drifts from the engine's book with no
        error."""
        public_book = PublicBook()

        with pytest.raises(KeyError):
            public_book._apply_event(
                order_modified_retaining_priority(
                    A,
                    exchange_order_id=1,
                    price_e2=101,
                    total_e1=8,
                    remaining_e1=8,
                    request_id=2,
                )
            )

    def test_a_modify_that_loses_its_priority_of_an_order_that_the_public_book_does_not_hold_raises(
        self,
    ) -> None:
        """A public book that skips the modify drifts from the engine's book with no
        error."""
        public_book = PublicBook()

        with pytest.raises(KeyError):
            public_book._apply_event(
                order_modified_losing_priority(
                    A,
                    exchange_order_id=1,
                    price_e2=102,
                    total_e1=10,
                    request_id=2,
                )
            )

    def test_a_trade_that_contradicts_the_public_books_record_raises(self) -> None:
        """The trade says the maker has 1 left after trading 5, but the public book
        holds only those 5 for it, so the two books disagree. The bug is carrying on:
        the public book then drifts from the engine's book with no error."""
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=5
            )
        )

        with pytest.raises(ValueError):
            public_book._apply_event(
                trade(
                    trade_id=1,
                    price_e2=101,
                    quantity_e1=5,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=1,
                    maker_remaining_e1=1,
                    taker=B,
                    taker_exchange_order_id=2,
                    taker_remaining_e1=0,
                )
            )

    def test_a_modify_that_keeps_its_priority_with_nothing_left_raises(self) -> None:
        """A modify that would leave the order nothing cancels it instead, so a modify
        that keeps its priority always leaves it something. The bug is carrying on:
        the order would stay in the public book with nothing left."""
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )

        with pytest.raises(ValueError):
            public_book._apply_event(
                order_modified_retaining_priority(
                    A,
                    exchange_order_id=1,
                    price_e2=101,
                    total_e1=10,
                    remaining_e1=0,
                    request_id=2,
                )
            )


class Test_apply:
    def test_the_events_change_the_book_and_their_levels_are_reported(self) -> None:
        public_book = PublicBook()

        changed_levels = public_book.apply(
            [
                order_accepted(
                    A,
                    Side.SELL,
                    exchange_order_id=1,
                    price_e2=101,
                    total_e1=10,
                    request_id=1,
                ),
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                ),
            ]
        )

        assert_events(
            changed_levels,
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=10)],
            causes=ALSO_YOUR_APPLY_EVENT,
        )
        assert_ladder(
            public_book.render_state(),
            dedent("""\
            price_e2: total remaining_e1
            asks
              101: 10
            bids
            """),
            causes=ALSO_YOUR_APPLY_EVENT,
        )

    def test_an_emptied_level_is_reported_with_a_total_of_zero(self) -> None:
        public_book = PublicBook()
        public_book.apply(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ]
        )

        changed_levels = public_book.apply(
            [
                order_cancelled_from_book(
                    A,
                    exchange_order_id=1,
                    cancelled_e1=10,
                    reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                    request_id=2,
                )
            ]
        )

        assert_events(
            changed_levels,
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=0)],
            causes=ALSO_YOUR_APPLY_EVENT,
        )

    def test_a_level_that_one_commands_events_leave_at_its_old_total_is_not_reported(
        self,
    ) -> None:
        """B's order rests at 101 and is cancelled among the same command's events, so
        they touch the level without changing its total. The bug is reporting every
        level that the events touched: this one would be reported, and the feed would
        send a delta that changes nothing."""
        public_book = PublicBook()
        public_book.apply(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
                )
            ]
        )

        changed_levels = public_book.apply(
            [
                order_rested(
                    B, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=5
                ),
                order_cancelled_from_book(
                    B,
                    exchange_order_id=2,
                    cancelled_e1=5,
                    reason_code=ReasonCode.CANCELLED_BY_PARTICIPANT,
                    request_id=1,
                ),
            ]
        )

        assert_events(changed_levels, [], causes=ALSO_YOUR_APPLY_EVENT)

    def test_three_trades_at_one_level_report_it_once_with_its_final_total(
        self,
    ) -> None:
        public_book = PublicBook()
        public_book.apply(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=3
                )
            ]
        )
        public_book.apply(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=2, price_e2=101, remaining_e1=4
                )
            ]
        )
        public_book.apply(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=3, price_e2=101, remaining_e1=5
                )
            ]
        )

        changed_levels = public_book.apply(
            [
                order_accepted(
                    B,
                    Side.BUY,
                    exchange_order_id=4,
                    price_e2=101,
                    total_e1=10,
                    request_id=1,
                ),
                trade(
                    trade_id=1,
                    price_e2=101,
                    quantity_e1=3,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=1,
                    maker_remaining_e1=0,
                    taker=B,
                    taker_exchange_order_id=4,
                    taker_remaining_e1=7,
                ),
                trade(
                    trade_id=2,
                    price_e2=101,
                    quantity_e1=4,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=2,
                    maker_remaining_e1=0,
                    taker=B,
                    taker_exchange_order_id=4,
                    taker_remaining_e1=3,
                ),
                trade(
                    trade_id=3,
                    price_e2=101,
                    quantity_e1=3,
                    aggressor_side=Side.BUY,
                    maker=A,
                    maker_exchange_order_id=3,
                    maker_remaining_e1=2,
                    taker=B,
                    taker_exchange_order_id=4,
                    taker_remaining_e1=0,
                ),
            ]
        )

        assert_events(
            changed_levels,
            [PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=2)],
            causes=ALSO_YOUR_APPLY_EVENT,
        )

    def test_changed_levels_come_out_bids_before_asks_and_best_price_first(
        self,
    ) -> None:
        """A's mass cancel cancels its orders in the order A placed them, which is no
        price order at all. Two bugs: reporting levels in the order the public book
        meets them, or sorting one side the wrong way."""
        public_book = PublicBook()
        public_book.apply(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=1, price_e2=102, remaining_e1=5
                )
            ]
        )
        public_book.apply(
            [
                order_rested(
                    A, Side.BUY, exchange_order_id=2, price_e2=99, remaining_e1=5
                )
            ]
        )
        public_book.apply(
            [
                order_rested(
                    A, Side.SELL, exchange_order_id=3, price_e2=101, remaining_e1=5
                )
            ]
        )
        public_book.apply(
            [
                order_rested(
                    A, Side.BUY, exchange_order_id=4, price_e2=100, remaining_e1=5
                )
            ]
        )
        public_book.apply(
            [
                order_rested(
                    B, Side.BUY, exchange_order_id=5, price_e2=100, remaining_e1=10
                )
            ]
        )

        changed_levels = public_book.apply(
            [
                order_cancelled_from_book(
                    A,
                    exchange_order_id=1,
                    cancelled_e1=5,
                    reason_code=ReasonCode.MASS_CANCEL,
                    request_id=5,
                ),
                order_cancelled_from_book(
                    A,
                    exchange_order_id=2,
                    cancelled_e1=5,
                    reason_code=ReasonCode.MASS_CANCEL,
                    request_id=5,
                ),
                order_cancelled_from_book(
                    A,
                    exchange_order_id=3,
                    cancelled_e1=5,
                    reason_code=ReasonCode.MASS_CANCEL,
                    request_id=5,
                ),
                order_cancelled_from_book(
                    A,
                    exchange_order_id=4,
                    cancelled_e1=5,
                    reason_code=ReasonCode.MASS_CANCEL,
                    request_id=5,
                ),
                CommandCompleted(participant_id=A, request_id=5, reply_count=4),
            ]
        )

        assert_events(
            changed_levels,
            [
                PriceLevel(side=Side.BUY, price_e2=100, total_quantity_e1=10),
                PriceLevel(side=Side.BUY, price_e2=99, total_quantity_e1=0),
                PriceLevel(side=Side.SELL, price_e2=101, total_quantity_e1=0),
                PriceLevel(side=Side.SELL, price_e2=102, total_quantity_e1=0),
            ],
            causes=ALSO_YOUR_APPLY_EVENT,
        )


class Test_get_levels:
    def test_the_whole_book_comes_out_best_price_first_with_every_level(self) -> None:
        """A public book that skips a price of 0 or sorts by an unsigned key gets the
        bids wrong: a bid at 0 is above one at -5."""
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(A, Side.BUY, exchange_order_id=1, price_e2=-5, remaining_e1=10)
        )
        public_book._apply_event(
            order_rested(B, Side.BUY, exchange_order_id=2, price_e2=0, remaining_e1=4)
        )
        public_book._apply_event(
            order_rested(A, Side.BUY, exchange_order_id=3, price_e2=-10, remaining_e1=5)
        )
        public_book._apply_event(
            order_rested(B, Side.SELL, exchange_order_id=4, price_e2=10, remaining_e1=5)
        )
        public_book._apply_event(
            order_rested(A, Side.SELL, exchange_order_id=5, price_e2=5, remaining_e1=10)
        )
        public_book._apply_event(
            order_rested(B, Side.SELL, exchange_order_id=6, price_e2=5, remaining_e1=4)
        )

        levels = public_book.get_levels()

        assert_events(
            levels,
            [
                PriceLevel(side=Side.BUY, price_e2=0, total_quantity_e1=4),
                PriceLevel(side=Side.BUY, price_e2=-5, total_quantity_e1=10),
                PriceLevel(side=Side.BUY, price_e2=-10, total_quantity_e1=5),
                PriceLevel(side=Side.SELL, price_e2=5, total_quantity_e1=14),
                PriceLevel(side=Side.SELL, price_e2=10, total_quantity_e1=5),
            ],
            causes=ALSO_YOUR_APPLY_EVENT,
        )


class Test_render_state:
    def test_the_state_shows_each_levels_total(self) -> None:
        public_book = PublicBook()
        public_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=10
            )
        )
        smaller_book = PublicBook()
        smaller_book._apply_event(
            order_rested(
                A, Side.SELL, exchange_order_id=1, price_e2=101, remaining_e1=9
            )
        )

        assert smaller_book.render_state() != public_book.render_state(), (
            "two public books that differ only in one level's total must render "
            f"differently. {ALSO_YOUR_APPLY_EVENT}"
        )
