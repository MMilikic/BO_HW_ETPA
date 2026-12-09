"""The text each `render_state()` is drawn with.

Each component writes its own `render_state()`, because only it knows how it stores
its state. None of them invents the text: this module draws it, so a correct book
renders the same whoever wrote it, and a test can compare a rendered state with a
ladder typed into the test.

It draws what it is given and never sorts. Putting the book in order is the
caller's job, and a renderer that sorted would hide exactly the priority bugs a test
exists to catch. The output is plain ASCII, one line per price or per order, nothing
aligned across lines, so that a ladder can be typed by hand. Every rendering ends
with a newline.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from protocol.types import (
    ClientOrderId,
    ExchangeOrderId,
    OrderState,
    OrderType,
    ParticipantId,
    Price,
    Quantity,
    RequestId,
    Side,
)

BOOK_LEGEND = (
    "price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first"
)
PUBLIC_BOOK_LEGEND = "price_e2: total remaining_e1"

_FIRST_VISIBLE_BYTE = ord("!")
_LAST_VISIBLE_BYTE = ord("~")
_BACKSLASH_BYTE = ord("\\")
_HUNDREDTHS_PER_EURO = 100
_TENTHS_PER_MEGAWATT = 10


@dataclass(frozen=True, kw_only=True)
class OrderLine:
    """One order in a queue in the engine's book."""

    exchange_order_id: ExchangeOrderId
    participant_id: ParticipantId
    remaining_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class QueueAtPrice:
    """One price in the engine's book, its orders front of the queue first."""

    price_e2: Price
    order_lines: tuple[OrderLine, ...]


@dataclass(frozen=True, kw_only=True)
class TotalAtPrice:
    """One price in the publisher's book."""

    price_e2: Price
    total_quantity_e1: Quantity


def render_book(bids: Sequence[QueueAtPrice], asks: Sequence[QueueAtPrice]) -> str:
    """The engine's book as a ladder, under its legend.

    Both sides are given best price first. The bids are drawn in the order given
    and the asks mirrored, so the two best prices meet in the middle, as on a
    trading screen:

        price_e2: #exchange_order_id (p participant_id) remaining_e1, queue front first
        asks
          102: #4 (p1) 5
          101: #2 (p2) 10, #3 (p1) 4
        bids
          100: #1 (p1) 10
    """
    bid_lines = [_render_queue_at_price(queue_at_price) for queue_at_price in bids]
    ask_lines = [_render_queue_at_price(queue_at_price) for queue_at_price in asks]
    return _ladder(BOOK_LEGEND, bid_lines=bid_lines, ask_lines=ask_lines)


def render_public_book(
    bids: Sequence[TotalAtPrice], asks: Sequence[TotalAtPrice]
) -> str:
    """The publisher's book: the same ladder as `render_book`, with totals."""
    bid_lines = [_render_total_at_price(total_at_price) for total_at_price in bids]
    ask_lines = [_render_total_at_price(total_at_price) for total_at_price in asks]
    return _ladder(PUBLIC_BOOK_LEGEND, bid_lines=bid_lines, ask_lines=ask_lines)


def render_value(name: str, value: int) -> str:
    """One named value on a line of its own, `name: value`: a number, or a flag as
    True or False."""
    return f"{name}: {value}\n"


def render_section(title: str, body: str) -> str:
    """`title` on a line of its own, then each line of `body`, another rendering,
    indented by two spaces."""
    indented_lines = [f"  {line}" for line in body.splitlines()]
    return "\n".join([title, *indented_lines]) + "\n"


def render_order(
    *,
    exchange_order_id: ExchangeOrderId,
    participant_id: ParticipantId,
    client_order_id: ClientOrderId,
    side: Side,
    order_type: OrderType,
    price_e2: Price,
    total_e1: Quantity,
    filled_e1: Quantity,
    remaining_e1: Quantity,
    state: OrderState,
) -> str:
    """One order on a line of its own, for the order store's rendered state:

    #1 (p1) A-1: SELL LIMIT price_e2=101 total_e1=10 filled_e1=4 remaining_e1=6 OPEN
    """
    return (
        f"#{exchange_order_id} (p{participant_id}) "
        f"{format_client_order_id(client_order_id)}: {side.name} {order_type.name} "
        f"price_e2={price_e2} total_e1={total_e1} filled_e1={filled_e1} "
        f"remaining_e1={remaining_e1} {state.name}\n"
    )


def render_request_ids(
    participant_id: ParticipantId, request_ids: Sequence[RequestId]
) -> str:
    """One participant's request ids on a line, in the order given: `p1: 9, 16`."""
    rendered_request_ids = ", ".join(str(request_id) for request_id in request_ids)
    return f"p{participant_id}: {rendered_request_ids}\n"


# The `format_` functions each turn one value into its text, for the journal tool; a
# rendered state prints the stored integer under its suffixed name, `price_e2=10150`.
def format_price(price_e2: Price) -> str:
    """A price in euros per MWh, with two decimals: 10150 is "101.50", -5 is "-0.05"."""
    sign = "-" if price_e2 < 0 else ""
    # The sign comes off first: divmod(-5, 100) is (-1, 95), which would print -1.95.
    euros, cents = divmod(abs(price_e2), _HUNDREDTHS_PER_EURO)
    return f"{sign}{euros}.{cents:02d}"


def format_quantity(quantity_e1: Quantity) -> str:
    """A quantity in MW, with one decimal: 15 is "1.5", 0 is "0.0"."""
    megawatts, tenths = divmod(quantity_e1, _TENTHS_PER_MEGAWATT)
    return f"{megawatts}.{tenths}"


def format_client_order_id(client_order_id: ClientOrderId) -> str:
    """The id as text, with each byte that is not a visible character written as
    `\\xNN`. Spaces and backslashes are written that way too: a space so that an id
    never splits a line of a rendered state, and a backslash so that every `\\x` in the
    text is an escape, never the participant's own characters. A participant can send
    any bytes, and a rendered state shows every one.
    """
    characters = []
    for byte in client_order_id:
        if (
            _FIRST_VISIBLE_BYTE <= byte <= _LAST_VISIBLE_BYTE
            and byte != _BACKSLASH_BYTE
        ):
            characters.append(chr(byte))
        else:
            characters.append(f"\\x{byte:02x}")
    return "".join(characters)


def _ladder(legend: str, *, bid_lines: list[str], ask_lines: list[str]) -> str:
    lines = [legend, "asks"]
    lines.extend(f"  {line}" for line in reversed(ask_lines))
    lines.append("bids")
    lines.extend(f"  {line}" for line in bid_lines)
    return "\n".join(lines) + "\n"


def _render_queue_at_price(queue_at_price: QueueAtPrice) -> str:
    rendered_orders = ", ".join(
        f"#{order_line.exchange_order_id} (p{order_line.participant_id}) "
        f"{order_line.remaining_e1}"
        for order_line in queue_at_price.order_lines
    )
    return f"{queue_at_price.price_e2}: {rendered_orders}"


def _render_total_at_price(total_at_price: TotalAtPrice) -> str:
    return f"{total_at_price.price_e2}: {total_at_price.total_quantity_e1}"
