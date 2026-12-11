"""The publisher's book: how much rests at each price, and nothing about whose.

It rebuilds the book from the engine's events, to know which prices changed and to
snapshot the book. It is not a second priority queue: it totals quantity per price
and keeps no queue within a price.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from exchange.events import (
    Event,
    OrderCancelledFromBook,  # noqa: F401
    OrderModifiedLosingPriority,  # noqa: F401
    OrderModifiedRetainingPriority,  # noqa: F401
    OrderRested,
    Trade,  # noqa: F401
)
from exchange.rendering import TotalAtPrice, render_public_book
from protocol.types import ExchangeOrderId, Price, Quantity, Side


@dataclass(frozen=True, kw_only=True)
class PriceLevel:
    """A price level: one price on one side of the book, and the total of every order
    resting there."""

    side: Side
    price_e2: Price
    total_quantity_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class _RestingOrder:
    """What the public book holds for one resting order."""

    side: Side
    price_e2: Price
    remaining_e1: Quantity


class PublicBook:
    def __init__(self) -> None:
        self._totals_e1_by_side_and_price_e2: dict[Side, dict[Price, Quantity]] = {
            Side.BUY: {},
            Side.SELL: {},
        }
        self._resting_orders_by_exchange_order_id: dict[
            ExchangeOrderId, _RestingOrder
        ] = {}

    def apply(self, events: Sequence[Event]) -> list[PriceLevel]:
        """Apply one command's events to the book, and return the price levels whose
        total they changed.

        Each changed level appears once, with its total after all the events: bids
        first, then asks, each side best price first. A level that has emptied is
        reported with a total of 0. A level that the events changed and then brought
        back to the total it had before is not reported.
        """
        get_events_before = {
            side: self._totals_e1_by_side_and_price_e2[side].copy()
            for side in (Side.BUY, Side.SELL)
        }

        for event in events:
            self._apply_event(event)
        changed_level: list[PriceLevel] = []
        for side in (Side.BUY, Side.SELL):
            changed_level.extend(
                self._get_changed_levels(
                    side=side,
                    totals_before_e1_by_price_e2=get_events_before[side],
                )
            )
        return changed_level
        # TODO L3: implement this function
        # `_apply_event` applies one event, and `_get_changed_levels` compares one
        # side with its totals from before the events. Applying the events changes
        # each side's totals in place, so keep each side's totals from before in a
        # copy of its own: a dict's `copy()` copies one level deep.
        #
        # Until you write it, the public book stays empty.
        # return []

    def get_levels(self) -> list[PriceLevel]:
        """The whole book, bids then asks, each best price first."""
        bids = self._get_levels_at(
            Side.BUY, self._totals_e1_by_side_and_price_e2[Side.BUY]
        )
        asks = self._get_levels_at(
            Side.SELL, self._totals_e1_by_side_and_price_e2[Side.SELL]
        )
        return bids + asks

    def render_state(self) -> str:
        bids = self._get_levels_at(
            Side.BUY, self._totals_e1_by_side_and_price_e2[Side.BUY]
        )
        asks = self._get_levels_at(
            Side.SELL, self._totals_e1_by_side_and_price_e2[Side.SELL]
        )
        return render_public_book(
            bids=[_total_at_price_from(level) for level in bids],
            asks=[_total_at_price_from(level) for level in asks],
        )

    def _apply_event(self, event: Event) -> None:
        """Apply one event to the book, by what its type says happened to the order:

        - OrderRested: the order joins its price level.
        - Trade: the maker loses the traded quantity from its level. If it has nothing
          left, it leaves the book.
        - OrderModifiedRetainingPriority: the order stays, with `remaining_e1` left, and
          its level shrinks by what came off. If nothing came off, nothing changes.
        - OrderModifiedLosingPriority and OrderCancelledFromBook: the order leaves the
          book.
        - Any other event, whatever its type, changes no level.

        Raises KeyError for an event about an order the book does not hold. Raises
        ValueError for an OrderRested of an order it already holds, for a trade that
        says its maker still has something left when, by the book, it would have
        nothing, and for an OrderModifiedRetainingPriority that leaves the order
        nothing.
        """
        if isinstance(event, OrderRested):
            self._add(event)
        elif isinstance(event, Trade):
            order = self._get_order(event.maker_exchange_order_id)
            remaining_after_e1 = order.remaining_e1 - event.quantity_e1
            if (remaining_after_e1 == 0 and event.maker_remaining_e1 > 0) or (
                remaining_after_e1 < 0
            ):
                raise ValueError(
                    self._error_text(
                        "A trade should never say its maker has something left when "
                        "the book shows it does not. Either your _apply_event kept the "
                        "order when an earlier event took it out of the book, or, if "
                        "these events came from your matching code, it reported a "
                        "trade that could not have happened.",
                        event.maker_exchange_order_id,
                        order,
                        f"The trade says {event.quantity_e1} was taken off, leaving "
                        f"{order.remaining_e1 - event.quantity_e1}.",
                    )
                )
            if remaining_after_e1 == 0:
                self._remove(event.maker_exchange_order_id)
            else:
                self._reduce(
                    exchange_order_id=event.maker_exchange_order_id,
                    quantity_e1=event.quantity_e1,
                )
        elif isinstance(event, (OrderModifiedLosingPriority, OrderCancelledFromBook)):
            self._remove(event.exchange_order_id)
        elif isinstance(event, OrderModifiedRetainingPriority):
            if event.remaining_e1 <= 0:
                raise ValueError(
                    self._error_text(
                        "An OrderModifiedRetainingPriority should never leave an order "
                        "with nothing left, as an order with nothing left leaves the "
                        "book instead. Either your _apply_event reduced an order it "
                        "should have removed, or took off the wrong amount for a modify "
                        "that keeps its priority; or, if these events came from your "
                        "matching code, a modify says it has something left when it "
                        "does not.",
                        event.exchange_order_id,
                        self._get_order(event.exchange_order_id),
                        f"The modify says {event.remaining_e1} is left.",
                    )
                )
            order = self._get_order(event.exchange_order_id)
            taken_off_e1 = order.remaining_e1 - event.remaining_e1
            if taken_off_e1 == 0:
                return
            self._reduce(event.exchange_order_id, quantity_e1=taken_off_e1)
        # TODO L3: implement this function
        # The book changes only through `_add`, `_reduce` and `_remove`, each named
        # for what happens to an order: it joins its level, shrinks, or leaves the
        # book. They keep the orders and the level totals in step, and raise for you
        # when an event contradicts the book. `_get_order` gives you what the book
        # holds for an order.
        #
        # Suggestions:
        # - Start with an OrderRested; once it joins its level,
        #   `test_an_order_that_rests_adds_its_quantity_to_its_level` passes.
        # - If you need to debug, `print(self.render_state())` shows the book's
        #   levels.
        # raise NotImplementedError("L3: PublicBook._apply_event is yours to write")

    def _add(self, order_rested: OrderRested) -> None:
        """Rest the order: the book holds it, and its price level's total grows by what
        it has left. Raises ValueError if the book already holds it."""
        resting_order = self._resting_orders_by_exchange_order_id.get(
            order_rested.exchange_order_id
        )
        if resting_order is not None:
            raise ValueError(
                self._error_text(
                    "_add should never receive an order that is already resting, as "
                    "an order rests once and leaves the book before it could rest "
                    "again. Either your _apply_event kept the order when an earlier "
                    "event took it out of the book, or, if these events came from "
                    "your matching code, it reported the order resting twice.",
                    order_rested.exchange_order_id,
                    resting_order,
                )
            )
        order = _RestingOrder(
            side=order_rested.side,
            price_e2=order_rested.price_e2,
            remaining_e1=order_rested.remaining_e1,
        )
        self._resting_orders_by_exchange_order_id[order_rested.exchange_order_id] = (
            order
        )
        self._change_level_total(
            order.side, order.price_e2, change_e1=+order.remaining_e1
        )

    def _reduce(
        self, exchange_order_id: ExchangeOrderId, *, quantity_e1: Quantity
    ) -> None:
        """Take `quantity_e1` off what the order has left, and off its price level's
        total; the order stays in the book. Raises KeyError if the book does not hold
        the order, and ValueError if `quantity_e1` is all it has left, or more."""
        order = self._get_order(exchange_order_id)
        remaining_e1 = order.remaining_e1 - quantity_e1
        if remaining_e1 <= 0:
            raise ValueError(
                self._error_text(
                    "_reduce should never be asked to take off all an order has "
                    "left, or more, as an order with nothing left leaves the book "
                    "instead. Either your _apply_event reduced an order it should "
                    "have removed, or took off the wrong amount for a modify that "
                    "keeps its priority; or, if these events came from your matching "
                    "code, a trade says its maker has something left when it does "
                    "not.",
                    exchange_order_id,
                    order,
                    f"Taking off {quantity_e1} would leave {remaining_e1}.",
                )
            )
        self._resting_orders_by_exchange_order_id[exchange_order_id] = replace(
            order, remaining_e1=remaining_e1
        )
        self._change_level_total(order.side, order.price_e2, change_e1=-quantity_e1)

    def _remove(self, exchange_order_id: ExchangeOrderId) -> None:
        """Take the order out of the book, and what it has left off its price level's
        total. Raises KeyError if the book does not hold it."""
        order = self._get_order(exchange_order_id)
        del self._resting_orders_by_exchange_order_id[exchange_order_id]
        self._change_level_total(
            order.side, order.price_e2, change_e1=-order.remaining_e1
        )

    def _change_level_total(
        self, side: Side, price_e2: Price, *, change_e1: int
    ) -> None:
        totals_e1_by_price_e2 = self._totals_e1_by_side_and_price_e2[side]
        total_e1 = totals_e1_by_price_e2.get(price_e2, 0) + change_e1
        if total_e1 == 0:
            del totals_e1_by_price_e2[price_e2]
        else:
            totals_e1_by_price_e2[price_e2] = total_e1

    def _get_order(self, exchange_order_id: ExchangeOrderId) -> _RestingOrder:
        """What the book holds for the order. Raises KeyError if it holds none."""
        order = self._resting_orders_by_exchange_order_id.get(exchange_order_id)
        if order is None:
            # One paragraph: a KeyError prints its message as a repr, line breaks as \n.
            raise KeyError(
                f"The public book holds no order {exchange_order_id}, but an event "
                "names it. Either your _apply_event removed it earlier or never added "
                "it, or, if these events came from your matching code, it named an "
                "order that never rested."
            )
        return order

    def _error_text(
        self,
        sentence: str,
        exchange_order_id: ExchangeOrderId,
        order: _RestingOrder,
        *further_facts: str,
    ) -> str:
        """The text of a ValueError the book raises. It starts with `sentence`, which
        says what the call should never receive and why. Then come the order as the book
        holds it, any further facts, and the book, since a call that raises changes
        nothing."""
        order_line = (
            f"Order {exchange_order_id}: a {order.side.name} at {order.price_e2}, "
            f"{order.remaining_e1} left."
        )
        return (
            "\n".join([sentence, order_line, *further_facts, "The public book:"])
            + f"\n{self.render_state()}"
        )

    def _get_changed_levels(
        self, side: Side, totals_before_e1_by_price_e2: Mapping[Price, Quantity]
    ) -> list[PriceLevel]:
        """The price levels on `side` whose total now differs from the one in
        `totals_before_e1_by_price_e2`, each with its total now, best price first.

        A price missing from either the old totals or the book counts as a total of 0,
        so a new level is reported with its total and an emptied one with 0.
        """
        totals_now_e1_by_price_e2 = self._totals_e1_by_side_and_price_e2[side]
        prices_e2 = set(totals_before_e1_by_price_e2) | set(totals_now_e1_by_price_e2)
        changed_prices_e2 = {
            price_e2
            for price_e2 in prices_e2
            if totals_before_e1_by_price_e2.get(price_e2, 0)
            != totals_now_e1_by_price_e2.get(price_e2, 0)
        }
        return self._get_levels_at(side, changed_prices_e2)

    def _get_levels_at(
        self, side: Side, prices_e2: Iterable[Price]
    ) -> list[PriceLevel]:
        """The price levels on `side` at `prices_e2`, best price first, each with its
        total now: 0 at a price where the book holds nothing."""
        is_highest_first = side is Side.BUY
        best_first_prices_e2 = sorted(prices_e2, reverse=is_highest_first)
        return [
            PriceLevel(
                side=side,
                price_e2=price_e2,
                total_quantity_e1=self._totals_e1_by_side_and_price_e2[side].get(
                    price_e2, 0
                ),
            )
            for price_e2 in best_first_prices_e2
        ]


def _total_at_price_from(level: PriceLevel) -> TotalAtPrice:
    return TotalAtPrice(
        price_e2=level.price_e2, total_quantity_e1=level.total_quantity_e1
    )
