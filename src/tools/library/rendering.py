"""Every line the client tools print: a message, a connection event, a feed event, and
the book as a ladder.

This is not the venue's `exchange/rendering.py`, which draws `render_state()` in raw
integers for tests to type by hand. This draws for a person watching, so it applies the
scales: a price reads in euros per MWh and a quantity in MW. Where a value is shown with
its scale applied, its name loses the suffix that says the scale: `price=101.50`, never
`price_e2=101.50`, which would be false. Everywhere else in the code a name keeps its
suffix, because there the value is still scaled. The two renderers share no code: the
tools import nothing from `exchange` but its configuration, and are free to look
different, so the small formatters here are written again rather than borrowed.

A message is one line, every field on it, in the order the wire carries them. Ids
read as the venue's rendered states write them: `#3` is an `exchange_order_id`, `p1` a
participant, `i1` an instrument, and a `client_order_id` is its own text. One message
per line, aligned, and never wrapped; the full-screen programs cut a line at the
screen's edge.

Every feed number carries its channel's label, `inc#` or `snap#`.
"""

import time
from collections.abc import Sequence
from dataclasses import fields
from enum import IntEnum
from typing import assert_never

from protocol.codec import ProtocolError
from protocol.messages import ClientToVenueMessage, Message, NewOrder
from protocol.types import (
    MARKET_ORDER_PRICE_E2,
    UNSEQUENCED,
    ClientOrderId,
    Nanos,
    OrderType,
    Price,
    Quantity,
    SequenceNumber,
)
from tools.library import (
    connection,
    feed_listener,
)
from tools.library.feed_listener import (
    Channel,
    IncompleteReason,
    NotTakenReason,
    PriceLevel,
    UnknownReason,
)

SENT_ARROW = "->"
RECEIVED_ARROW = "<-"

_SEQUENCE_NUMBER_WIDTH = 6
_PRICE_WIDTH = 10
_QUANTITY_WIDTH = 8
_NANOSECONDS_PER_SECOND = 1_000_000_000
_HUNDREDTHS_PER_EURO = 100
_TENTHS_PER_MEGAWATT = 10
_THOUSANDTHS_PER_HUNDREDTH = 10
_THOUSANDTHS_PER_EURO = 1_000

_FIRST_VISIBLE_BYTE = ord("!")
_LAST_VISIBLE_BYTE = ord("~")
_BACKSLASH_BYTE = ord("\\")

_NAMES_BY_CHANNEL = {Channel.INCREMENTAL: "incremental", Channel.SNAPSHOT: "snapshot"}
_NUMBER_LABELS_BY_CHANNEL = {Channel.INCREMENTAL: "inc#", Channel.SNAPSHOT: "snap#"}
_CHANNEL_NUMBER_LABEL_WIDTH = max(
    len(label) for label in _NUMBER_LABELS_BY_CHANNEL.values()
)
_INCREMENTAL_LABEL = _NUMBER_LABELS_BY_CHANNEL[Channel.INCREMENTAL]
_SNAPSHOT_LABEL = _NUMBER_LABELS_BY_CHANNEL[Channel.SNAPSHOT]
_FOLLOWING_INDENT = "  "

_EXPLANATIONS_BY_INCOMPLETE_REASON = {
    IncompleteReason.MISSED_ITS_BEGIN: "its SnapshotBegin was not heard",
    IncompleteReason.LOST_A_MESSAGE: "a message of it was lost",
    IncompleteReason.NOT_AS_ANNOUNCED: (
        "its levels are not the ones its SnapshotBegin announced"
    ),
}
_EXPLANATIONS_BY_UNKNOWN_REASON = {
    UnknownReason.JOINED_LATE: "(joined late): no book until a snapshot",
    UnknownReason.GAP: "(gap): book dropped until a snapshot",
}


def format_price(price_e2: Price) -> str:
    """A price in euros per MWh, with two decimals: 10150 is "101.50", -5 is "-0.05"."""
    sign = "-" if price_e2 < 0 else ""
    # The sign comes off first: divmod(-5, 100) is (-1, 95), which would print -1.95.
    euros, cents = divmod(abs(price_e2), _HUNDREDTHS_PER_EURO)
    return f"{sign}{euros}.{cents:02d}"


def format_quantity(quantity_e1: Quantity) -> str:
    """A quantity in MW, with one decimal: 15 is "1.5"."""
    megawatts, tenths = divmod(quantity_e1, _TENTHS_PER_MEGAWATT)
    return f"{megawatts}.{tenths}"


def format_client_order_id(client_order_id: ClientOrderId) -> str:
    """The id as text, with each byte that is not a visible character written as
    `\\xNN`: a space too, so an id never splits a line, and a backslash, so an escape is
    never the participant's own text. The empty id, which names no order, is `(none)`.
    An id the venue accepts never holds a parenthesis, which is not one of
    `CLIENT_ORDER_ID_CHARACTERS`, so `(none)` cannot be mistaken for one."""
    if client_order_id == b"":
        return "(none)"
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


def format_wall_clock(wall_clock_timestamp_ns: Nanos) -> str:
    """A wall-clock time as the time of day in UTC, to the nanosecond:
    "14:03:07.123456789"."""
    wall_clock_seconds, nanoseconds = divmod(
        wall_clock_timestamp_ns, _NANOSECONDS_PER_SECOND
    )
    time_of_day = time.strftime("%H:%M:%S", time.gmtime(wall_clock_seconds))
    return f"{time_of_day}.{nanoseconds:09d}"


def render_message(message: Message) -> str:
    """The message's type, then every field in wire order, each by what its name says
    it holds: `NewOrder request_id=4 o4 i1 BUY LIMIT price=101.50 quantity=1.5`.

    A market order's price is left out when it is MARKET_ORDER_PRICE_E2. Any other
    price on a market order is shown, since that price is why the venue refuses the
    order.
    """
    parts = [type(message).__name__]
    for field in fields(message):
        if _is_left_out(message, field.name):
            continue
        parts.append(_format_field(field.name, getattr(message, field.name)))
    return " ".join(parts)


def render_sent(sequence_number: SequenceNumber, message: ClientToVenueMessage) -> str:
    """A message the participant sent, under its session sequence number."""
    shown_sequence_number = _format_sequence_number(sequence_number)
    return f"{shown_sequence_number} {SENT_ARROW} {render_message(message)}"


def render_connection_event(connection_event: connection.ConnectionEvent) -> str:
    """One line of what came back on the order-entry connection."""
    if isinstance(connection_event, connection.Received):
        return (
            f"{_format_sequence_number(connection_event.sequence_number)} "
            f"{RECEIVED_ARROW} {render_message(connection_event.message)}"
        )
    if isinstance(connection_event, connection.Undecodable):
        problem_text = _format_protocol_error(connection_event.protocol_error)
        undecoded_hex = connection_event.undecoded_bytes.hex(" ")
        return (
            f"at byte {connection_event.offset}: does not decode, {problem_text}: "
            f"{undecoded_hex}"
        )
    if isinstance(connection_event, connection.Ended):
        if connection_event.unfinished_frame_size_in_bytes == 0:
            return "the venue closed the connection"
        return (
            f"the venue closed the connection partway through a frame, "
            f"{connection_event.unfinished_frame_size_in_bytes} bytes of it received"
        )
    assert_never(connection_event)


def render_feed_event(
    feed_event: feed_listener.FeedEvent,
) -> list[str]:
    """The lines of one feed event. The lines saying that a snapshot was not taken, or
    that the book was resynced from it, are indented under the complete snapshot's
    line. A BookUnknown's buffering line is indented the same way, under its first
    line."""
    if isinstance(feed_event, feed_listener.Heard):
        label = _NUMBER_LABELS_BY_CHANNEL[feed_event.channel]
        shown_sequence_number = _format_sequence_number(feed_event.sequence_number)
        return [
            f"{label:<{_CHANNEL_NUMBER_LABEL_WIDTH}} {shown_sequence_number} "
            f"{render_message(feed_event.message)}"
        ]
    if isinstance(feed_event, feed_listener.Undecodable):
        return [
            f"a datagram on the {_NAMES_BY_CHANNEL[feed_event.channel]} channel does "
            f"not decode, {_format_protocol_error(feed_event.protocol_error)}: "
            f"{feed_event.undecoded_bytes.hex(' ')}"
        ]
    if isinstance(feed_event, feed_listener.Gap):
        label = _NUMBER_LABELS_BY_CHANNEL[feed_event.channel]
        return [
            f"gap: expected {label} {feed_event.expected}, "
            f"heard {label} {feed_event.heard}"
        ]
    if isinstance(feed_event, feed_listener.OvertakenOrDuplicate):
        label = _NUMBER_LABELS_BY_CHANNEL[feed_event.channel]
        return [
            f"nothing new: {label} {feed_event.sequence_number} was overtaken or is a "
            f"duplicate, not applied"
        ]
    if isinstance(feed_event, feed_listener.SnapshotComplete):
        return [
            f"{_SNAPSHOT_LABEL} {feed_event.begin_sequence_number}–"
            f"{feed_event.end_sequence_number} "
            f"complete, valid as of {_INCREMENTAL_LABEL} {feed_event.valid_as_of}: "
            f"{len(feed_event.bids)} bid and {len(feed_event.asks)} ask levels"
        ]
    if isinstance(feed_event, feed_listener.SnapshotIncomplete):
        reason_text = _EXPLANATIONS_BY_INCOMPLETE_REASON[feed_event.reason]
        if feed_event.valid_as_of is None:
            return [f"snapshot incomplete: {reason_text}"]
        return [
            f"snapshot valid as of {_INCREMENTAL_LABEL} {feed_event.valid_as_of} "
            f"incomplete: {reason_text}"
        ]
    if isinstance(feed_event, feed_listener.SnapshotNotTaken):
        not_taken_text = _render_not_taken(feed_event)
        return [
            f"{_FOLLOWING_INDENT}snapshot valid as of {_INCREMENTAL_LABEL} "
            f"{feed_event.valid_as_of} not taken: {not_taken_text}"
        ]
    if isinstance(feed_event, feed_listener.BookSynced):
        if feed_event.includes_through == 0:
            return [f"book synced at {_INCREMENTAL_LABEL} 0: nothing sent yet"]
        return [f"book synced at {_INCREMENTAL_LABEL} {feed_event.includes_through}"]
    if isinstance(feed_event, feed_listener.BookUnknown):
        explanation = _EXPLANATIONS_BY_UNKNOWN_REASON[feed_event.reason]
        return [
            f"missed {_render_missed(feed_event)} {explanation}",
            f"{_FOLLOWING_INDENT}buffering from {_INCREMENTAL_LABEL} "
            f"{feed_event.anchor}, waiting for a snapshot",
        ]
    if isinstance(feed_event, feed_listener.BookResynced):
        return [
            f"{_FOLLOWING_INDENT}snapshot taken: the book as of {_INCREMENTAL_LABEL} "
            f"{feed_event.valid_as_of}",
            f"{_FOLLOWING_INDENT}{_render_buffered_applied(feed_event)}",
            f"{_FOLLOWING_INDENT}book synced at {_INCREMENTAL_LABEL} "
            f"{feed_event.includes_through}",
        ]
    assert_never(feed_event)


def render_ladder(
    bids: Sequence[PriceLevel], asks: Sequence[PriceLevel], *, tick_size_e2: Price
) -> list[str]:
    """The book as on a trading screen, from `bids` and `asks` each given best price
    first. The asks go above the bids, mirrored, so that the two best prices meet in
    the middle, and the spread goes between them, as `render_spread` says it.

            asks
                101.50      1.5
                101.00      3.0
            spread 0.50 (1 tick) · mid 100.75
            bids
                100.50      2.0
    """
    ask_lines = [_render_level(level) for level in asks]
    bid_lines = [_render_level(level) for level in bids]
    spread = render_spread(bids, asks, tick_size_e2=tick_size_e2)
    return ["asks", *reversed(ask_lines), spread, "bids", *bid_lines]


def render_spread(
    bids: Sequence[PriceLevel],
    asks: Sequence[PriceLevel],
    *,
    tick_size_e2: Price,
    max_width: int | None = None,
) -> str:
    """What lies between a book's two sides, `bids` and `asks`, each given best price
    first: the spread in money and in ticks, and the mid, as in
    `spread 1.00 (2 ticks) · mid 100.50`. With a side empty, it says which side, as in
    `no bids`. Within `max_width`, if given, a part that does not fit is left out
    whole, as `cropped_status_line` crops the status line: the mid first, then the
    ticks. The spread itself is always kept."""
    if not bids and not asks:
        return "no bids, no asks"
    if not bids:
        return "no bids"
    if not asks:
        return "no asks"
    best_bid_e2, best_ask_e2 = bids[0].price_e2, asks[0].price_e2
    spread_e2 = best_ask_e2 - best_bid_e2
    spread_tick_count = spread_e2 // tick_size_e2
    tick_noun = "tick" if spread_tick_count == 1 else "ticks"
    parts = [
        f"spread {format_price(spread_e2)}",
        f"({spread_tick_count} {tick_noun})",
        f"· mid {_format_mid(best_bid_e2, best_ask_e2)}",
    ]
    spread = parts[0]
    for part in parts[1:]:
        longer_spread_text = f"{spread} {part}"
        if max_width is not None and len(longer_spread_text) > max_width:
            break
        spread = longer_spread_text
    return spread


def _is_left_out(message: Message, field_name: str) -> bool:
    return (
        isinstance(message, NewOrder)
        and message.order_type is OrderType.MARKET
        and field_name == "price_e2"
        and message.price_e2 == MARKET_ORDER_PRICE_E2
    )


def _format_field(name: str, value: object) -> str:
    if isinstance(value, IntEnum):
        return value.name
    if isinstance(value, bool):
        flag = "yes" if value else "no"
        return f"{name}={flag}"
    if isinstance(value, bytes):
        return format_client_order_id(value)
    assert isinstance(value, int), f"{name} holds {value!r}, which no wire field can"
    if name == "participant_id":
        return f"p{value}"
    if name == "instrument_id":
        return f"i{value}"
    if name == "exchange_order_id":
        return f"#{value}"
    if name.endswith("_e2"):
        return f"{name.removesuffix('_e2')}={format_price(value)}"
    if name.endswith("_e1"):
        return f"{name.removesuffix('_e1')}={format_quantity(value)}"
    if name.endswith("_wall_clock_ns"):
        return f"{name.removesuffix('_ns')}={format_wall_clock(value)}"
    return f"{name}={value}"


def _format_sequence_number(sequence_number: SequenceNumber) -> str:
    """A session or channel sequence number, right-aligned; `-` for UNSEQUENCED."""
    shown = "-" if sequence_number == UNSEQUENCED else str(sequence_number)
    return f"{shown:>{_SEQUENCE_NUMBER_WIDTH}}"


def _format_protocol_error(protocol_error: ProtocolError) -> str:
    if protocol_error.message_type is None:
        return protocol_error.problem.name
    return f"{protocol_error.problem.name} for type {protocol_error.message_type}"


def _render_missed(book_unknown: feed_listener.BookUnknown) -> str:
    """The incremental messages the listener never heard: when it joined late, those
    before the first one it heard; otherwise, those lost in the gap."""
    if book_unknown.reason is UnknownReason.JOINED_LATE:
        first_missed_sequence_number, last_missed_sequence_number = (
            1,
            book_unknown.at - 1,
        )
    else:
        first_missed_sequence_number, last_missed_sequence_number = (
            book_unknown.at,
            book_unknown.anchor - 1,
        )
    if first_missed_sequence_number == last_missed_sequence_number:
        return f"{_INCREMENTAL_LABEL} {first_missed_sequence_number}"
    return (
        f"{_INCREMENTAL_LABEL} {first_missed_sequence_number}–"
        f"{last_missed_sequence_number}"
    )


def _render_buffered_applied(
    book_resynced: feed_listener.BookResynced,
) -> str:
    buffered_applied_count = book_resynced.buffered_applied_count
    if buffered_applied_count == 0:
        return "no buffered message came after it"
    noun = "message" if buffered_applied_count == 1 else "messages"
    return f"{buffered_applied_count} buffered {noun} after it applied on top"


def _render_not_taken(
    snapshot_not_taken: feed_listener.SnapshotNotTaken,
) -> str:
    if snapshot_not_taken.reason is NotTakenReason.NO_ANCHOR_YET:
        return "nothing heard on the incremental channel yet to judge it by"
    if snapshot_not_taken.reason is NotTakenReason.OLDER_THAN_THE_ANCHOR:
        assert snapshot_not_taken.anchor is not None, (
            "a snapshot can be older than the anchor only when there is an anchor"
        )
        return (
            f"does not reach {_INCREMENTAL_LABEL} {snapshot_not_taken.anchor - 1}, "
            f"so a change between the two was never heard"
        )
    assert_never(snapshot_not_taken.reason)


def _format_mid(bid_price_e2: Price, ask_price_e2: Price) -> str:
    """The mid between two prices, exactly: two decimals, or three when it falls
    between two hundredths."""
    if (bid_price_e2 + ask_price_e2) % 2 == 0:
        return format_price((bid_price_e2 + ask_price_e2) // 2)
    sum_e3 = (bid_price_e2 + ask_price_e2) * _THOUSANDTHS_PER_HUNDREDTH
    mid_e3 = sum_e3 // 2
    sign = "-" if mid_e3 < 0 else ""
    whole, thousandths = divmod(abs(mid_e3), _THOUSANDTHS_PER_EURO)
    return f"{sign}{whole}.{thousandths:03d}"


def _render_level(level: PriceLevel) -> str:
    return (
        f"{format_price(level.price_e2):>{_PRICE_WIDTH}} "
        f"{format_quantity(level.total_quantity_e1):>{_QUANTITY_WIDTH}}"
    )
