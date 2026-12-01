"""Every line the client tools print: a message and a connection event.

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
"""

import time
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
)

SENT_ARROW = "->"
RECEIVED_ARROW = "<-"

_SEQUENCE_NUMBER_WIDTH = 6
_PRICE_WIDTH = 10
_QUANTITY_WIDTH = 8
_NANOSECONDS_PER_SECOND = 1_000_000_000
_HUNDREDTHS_PER_EURO = 100
_TENTHS_PER_MEGAWATT = 10

_FIRST_VISIBLE_BYTE = ord("!")
_LAST_VISIBLE_BYTE = ord("~")
_BACKSLASH_BYTE = ord("\\")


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
    """A session sequence number, right-aligned; `-` for UNSEQUENCED."""
    shown = "-" if sequence_number == UNSEQUENCED else str(sequence_number)
    return f"{shown:>{_SEQUENCE_NUMBER_WIDTH}}"


def _format_protocol_error(protocol_error: ProtocolError) -> str:
    if protocol_error.message_type is None:
        return protocol_error.problem.name
    return f"{protocol_error.problem.name} for type {protocol_error.message_type}"
