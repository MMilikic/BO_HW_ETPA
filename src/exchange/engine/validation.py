"""Whether the market can hold a request at all: checks that read only the request and
the instrument, never what the venue remembers.

They are not risk checks: whether the participant may trade that much, or at that
price, is not asked here.
"""

from exchange.commands import ModifyOrder, NewOrder
from exchange.config import InstrumentConfig
from protocol.types import (
    CLIENT_ORDER_ID_CHARACTERS,  # noqa: F401
    MARKET_ORDER_PRICE_E2,  # noqa: F401
    NO_CLIENT_ORDER_ID,  # noqa: F401
    ClientOrderId,
    OrderType,  # noqa: F401
    Price,
    Quantity,
    ReasonCode,
)


def reason_if_new_order_invalid(
    new_order: NewOrder, instrument: InstrumentConfig
) -> ReasonCode | None:
    """The reason the market cannot hold `new_order`, or None if it can. When more than
    one of these applies, return any one of them:

    - INVALID_CLIENT_ORDER_ID if its client order id is not valid, as
      `is_valid_client_order_id` says;
    - UNKNOWN_INSTRUMENT if it names an instrument other than `instrument`;
    - INVALID_QUANTITY if its quantity is 0 or less;
    - QUANTITY_NOT_ON_LOT if its quantity is not a whole number of lots;
    - PRICE_NOT_ON_TICK if it is a limit order, an IOC or a FOK and its price is not
      a whole number of ticks; a price of 0 and a negative price are prices like any
      other;
    - PRICE_ON_MARKET_ORDER if it is a market order and its price is anything but
      MARKET_ORDER_PRICE_E2; a market order's price is never checked against the
      tick.
    """
    order_id = new_order.client_order_id
    if not is_valid_client_order_id(order_id):
        return ReasonCode.INVALID_CLIENT_ORDER_ID
    if instrument.instrument_id != new_order.instrument_id:
        return ReasonCode.UNKNOWN_INSTRUMENT
    if new_order.quantity_e1 <= 0:
        return ReasonCode.INVALID_QUANTITY
    if _reason_if_quantity_not_on_lot(new_order.quantity_e1, instrument):
        return ReasonCode.QUANTITY_NOT_ON_LOT
    if _reason_if_price_not_on_tick(new_order.price_e2, instrument):
        return ReasonCode.PRICE_NOT_ON_TICK
    if (
        new_order.order_type is OrderType.MARKET
        and new_order.price_e2 != MARKET_ORDER_PRICE_E2
    ):
        return ReasonCode.PRICE_ON_MARKET_ORDER
    return None
    # TODO L2: implement this function
    # Suggestions:
    # - Write `is_valid_client_order_id`, `_reason_if_quantity_not_on_lot` and
    #   `_reason_if_price_not_on_tick` first: they are below, and this function
    #   builds on them.
    # raise NotImplementedError("L2: reason_if_new_order_invalid is yours to write")


def reason_if_modify_order_invalid(
    modify_order: ModifyOrder, instrument: InstrumentConfig
) -> ReasonCode | None:
    """The reason the market cannot hold what `modify_order` asks for, or None if it
    can:

    - QUANTITY_NOT_ON_LOT if its new total, `quantity_e1`, is not a whole number of
      lots;
    - PRICE_NOT_ON_TICK if its price is not a whole number of ticks.

    When both apply, return either. A new total of 0 passes: whether a modify leaves
    anything to trade is for matching to decide.+
    """

    if (
        reason := _reason_if_quantity_not_on_lot(modify_order.quantity_e1, instrument)
    ) is not None:
        return reason
    if (
        reason := _reason_if_price_not_on_tick(modify_order.price_e2, instrument)
    ) is not None:
        return reason

    return None
    # TODO L2: implement this function
    # raise NotImplementedError("L2: reason_if_modify_order_invalid is yours to write")


def is_valid_client_order_id(client_order_id: ClientOrderId) -> bool:
    """Whether `client_order_id` is valid: not empty, and every byte one of
    `CLIENT_ORDER_ID_CHARACTERS`."""
    if not client_order_id:
        return False
    return all(c in CLIENT_ORDER_ID_CHARACTERS for c in client_order_id)
    # TODO L2: implement this function
    # raise NotImplementedError("L2: is_valid_client_order_id is yours to write")


def _reason_if_quantity_not_on_lot(
    quantity_e1: Quantity, instrument: InstrumentConfig
) -> ReasonCode | None:
    """QUANTITY_NOT_ON_LOT if `quantity_e1` is not a whole number of the instrument's
    lots, else None."""
    if quantity_e1 % instrument.lot_size_e1 != 0:
        return ReasonCode.QUANTITY_NOT_ON_LOT
    return None
    # TODO L2: implement this function
    # The instrument's lot is its `lot_size_e1`.
    # raise NotImplementedError("L2: _reason_if_quantity_not_on_lot is yours to write")


def _reason_if_price_not_on_tick(
    price_e2: Price, instrument: InstrumentConfig
) -> ReasonCode | None:
    """PRICE_NOT_ON_TICK if `price_e2` is not a whole number of the instrument's ticks,
    else None. A negative price is on the tick when it is a whole number of ticks below
    zero."""
    if price_e2 % instrument.tick_size_e2 != 0:
        return ReasonCode.PRICE_NOT_ON_TICK
    return None
    # TODO L2: implement this function
    # The instrument's tick is its `tick_size_e2`.
    # raise NotImplementedError("L2: _reason_if_price_not_on_tick is yours to write")
