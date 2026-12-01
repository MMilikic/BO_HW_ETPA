"""Every message that crosses the wire, in the order a participant meets them.

This file is the protocol's specification. Each message is a frozen dataclass whose
fields, in declaration order, are its bytes on the wire, each typed with the alias or
enum that fixes its width. The two headers are the exception: their fields are plain
integers, packed by formats written out in the codec. The codec turns all of it into
bytes; nothing here does.

Order entry is TCP: a participant connects, logs on to its session, sends requests
and hears back, and every frame starts with an `OrderHeader`.
The session messages are unsequenced and carry no `request_id`: the participant sends
Logon and Logout, and hears back LogonAccepted, LogonRejected and FrameRejected.
Every request is sequenced and starts with a `request_id`: any non-zero
number the participant has not used since the venue started, which need not increase.
Every private message is sequenced too, and goes to one participant.

Every message has a fixed size. A reason is a numeric `ReasonCode`, never text. A list
that a participant asked for is a sequence of fixed-size messages closed by a
terminator.
"""

from dataclasses import dataclass
from typing import ClassVar

from protocol.types import (
    ClientOrderId,
    Count,
    ExchangeOrderId,
    Flag,
    InstrumentId,
    Liquidity,
    Nanos,
    OrderState,
    OrderType,
    ParticipantId,
    Price,
    Quantity,
    ReasonCode,
    RequestId,
    SequenceNumber,
    Side,
    TradeId,
)


@dataclass(frozen=True, kw_only=True)
class OrderHeader:
    """The 8 bytes in front of every order-entry message.

    TCP delivers a stream of bytes, not messages, so `length_in_bytes` says where this
    frame ends. It counts the whole frame, header included, and is never shorter than 8
    nor longer than the longest message's frame. `flags` is reserved and always 0.
    `sequence_number` is the session's.
    """

    length_in_bytes: int
    message_type: int
    flags: int
    sequence_number: int


# Order entry, client → venue.


@dataclass(frozen=True, kw_only=True)
class Logon:
    """Ask for this connection to carry the participant's session."""

    message_type: ClassVar[int] = 1
    participant_id: ParticipantId


@dataclass(frozen=True, kw_only=True)
class Logout:
    """The participant is done. The venue closes the connection at once: it reads
    nothing the participant sends after the Logout, and sends nothing more back. The
    session stays, for a later logon to resume.
    """

    message_type: ClassVar[int] = 2


@dataclass(frozen=True, kw_only=True)
class NewOrder:
    """A new order, which the participant names by its `client_order_id`.

    The `client_order_id` must not have been used since the venue started, by an order
    still open or one long finished. Every later request about this order names it by
    that id, and every message the venue sends about it carries it: a participant never
    has to learn a new id for its own order.
    """

    message_type: ClassVar[int] = 4
    request_id: RequestId
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    side: Side
    order_type: OrderType
    price_e2: Price
    quantity_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class CancelOrder:
    message_type: ClassVar[int] = 5
    request_id: RequestId
    client_order_id: ClientOrderId


@dataclass(frozen=True, kw_only=True)
class ModifyOrder:
    """Modify an open order. It keeps its `exchange_order_id`.

    `quantity_e1` is the order's new total, including whatever has already filled. So
    if 4 trade while a modify to a total of 8 is on its way, the order still fills at
    most 8 in all. A total at or below what has filled leaves nothing to trade, and
    cancels the rest of the order.
    """

    message_type: ClassVar[int] = 6
    request_id: RequestId
    client_order_id: ClientOrderId
    price_e2: Price
    quantity_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class MassCancel:
    """Cancel every resting order. The venue replies with one cancel each, then
    RequestComplete."""

    message_type: ClassVar[int] = 7
    request_id: RequestId


@dataclass(frozen=True, kw_only=True)
class OrderStatusRequest:
    """Ask for the state of every order the participant has had, finished ones included.

    The venue replies with one OrderStatus per order, then RequestComplete.
    """

    message_type: ClassVar[int] = 9
    request_id: RequestId


# Order entry, venue → client.


@dataclass(frozen=True, kw_only=True)
class LogonAccepted:
    """This connection now carries the participant's session.

    `next_outbound_sequence_number` is the number the venue's next message will carry.
    """

    message_type: ClassVar[int] = 10
    next_outbound_sequence_number: SequenceNumber


@dataclass(frozen=True, kw_only=True)
class LogonRejected:
    """The venue refused the logon, and closes the connection after sending this."""

    message_type: ClassVar[int] = 11
    reason_code: ReasonCode


@dataclass(frozen=True, kw_only=True)
class FrameRejected:
    """The gateway refused a frame; the engine never saw it.

    It is not about any order. It names the frame by the session sequence number in the
    frame's header. After a length that no frame can have, it names 0 instead, since
    those bytes may not be a header at all.
    MALFORMED_FRAME means the stream can no longer be split into frames, and the
    venue closes the connection after sending it; for any other reason the connection
    carries on.
    Compare RequestRejected, the reply to a request that got past the connection's
    checks.
    """

    message_type: ClassVar[int] = 12
    reason_code: ReasonCode
    offending_sequence_number: SequenceNumber


@dataclass(frozen=True, kw_only=True)
class OrderAccepted:
    """The venue took the order.

    `price_e2` is the price the venue uses for it: the limit, or for a market order its
    protection price. `received_wall_clock_ns` is when the gateway received the
    NewOrder, by the venue's wall clock.
    """

    message_type: ClassVar[int] = 13
    request_id: RequestId
    client_order_id: ClientOrderId
    exchange_order_id: ExchangeOrderId
    instrument_id: InstrumentId
    side: Side
    price_e2: Price
    quantity_e1: Quantity
    received_wall_clock_ns: Nanos


@dataclass(frozen=True, kw_only=True)
class OrderCancelled:
    """The venue took the order, and then the order, or what was left of it, died.

    `request_id` is the request that caused the cancel, or NO_REQUEST_ID when the
    cancel is venue-initiated. A request the venue would not take at all gets a
    RequestRejected instead: rejected means never taken, cancelled means taken and
    then gone. `cancelled_e1` is the quantity the cancel took away: all the order
    still had.
    """

    message_type: ClassVar[int] = 14
    request_id: RequestId
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    exchange_order_id: ExchangeOrderId
    cancelled_e1: Quantity
    reason_code: ReasonCode


@dataclass(frozen=True, kw_only=True)
class OrderModified:
    """A modify went through.

    `is_priority_retained` says whether the order kept its queue position. At the
    same price with no more quantity than before it keeps it; a new price, or more
    quantity, loses it.
    """

    message_type: ClassVar[int] = 15
    request_id: RequestId
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    exchange_order_id: ExchangeOrderId
    price_e2: Price
    quantity_e1: Quantity
    is_priority_retained: Flag


@dataclass(frozen=True, kw_only=True)
class Fill:
    """This participant's side of one trade.

    A trade produces two fills, one to each side, both carrying its `trade_id`.
    It replies to no request, so it carries no `request_id`. A fill whose
    `remaining_e1` is zero is the last message the venue sends about that order,
    other than a reply to a request that names it or asks for every order's status.

    `trade_wall_clock_ns` is when the venue matched the trade, by its wall clock: the
    moment the venue sequenced the request that caused the trade.
    Both fills carry the same value.
    The wall clock can step backwards, so a later
    trade may carry an earlier time; `trade_id` gives the order trades happened in.
    """

    message_type: ClassVar[int] = 16
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    exchange_order_id: ExchangeOrderId
    trade_id: TradeId
    price_e2: Price
    quantity_e1: Quantity
    remaining_e1: Quantity
    liquidity: Liquidity
    trade_wall_clock_ns: Nanos


@dataclass(frozen=True, kw_only=True)
class RequestRejected:
    """The venue would not take a request. The only reject on the sequenced path.

    `client_order_id` names the order the request concerned, and is
    NO_CLIENT_ORDER_ID for a request about no one order.
    """

    message_type: ClassVar[int] = 17
    request_id: RequestId
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    reason_code: ReasonCode


@dataclass(frozen=True, kw_only=True)
class OrderStatus:
    """One order's state, in reply to an OrderStatusRequest: everything a
    participant that lost its record needs to rebuild it.

    `quantity_e1` is the order's total, including what has filled, as on a NewOrder or
    a ModifyOrder. `filled_e1` and `remaining_e1` add up to it, except for a cancelled
    order, whose `remaining_e1` is 0.
    """

    message_type: ClassVar[int] = 19
    request_id: RequestId
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    exchange_order_id: ExchangeOrderId
    side: Side
    state: OrderState
    price_e2: Price
    quantity_e1: Quantity
    filled_e1: Quantity
    remaining_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class RequestComplete:
    """The last reply to a MassCancel or an OrderStatusRequest.

    `reply_count` is how many replies came before it, so a client can tell it missed
    none.
    """

    message_type: ClassVar[int] = 20
    request_id: RequestId
    reply_count: Count


# Market data, incremental channel.


# Market data, snapshot channel.


WIRE_MESSAGES = (
    Logon,
    Logout,
    NewOrder,
    CancelOrder,
    ModifyOrder,
    MassCancel,
    OrderStatusRequest,
    LogonAccepted,
    LogonRejected,
    FrameRejected,
    OrderAccepted,
    OrderCancelled,
    OrderModified,
    Fill,
    RequestRejected,
    OrderStatus,
    RequestComplete,
)

ClientToVenueSessionMessage = Logon | Logout

Request = NewOrder | CancelOrder | ModifyOrder | MassCancel | OrderStatusRequest

# The requests that only ask: they change nothing at the venue.
Query = OrderStatusRequest

ClientToVenueMessage = ClientToVenueSessionMessage | Request

VenueToClientSessionMessage = LogonAccepted | LogonRejected | FrameRejected

PrivateMessage = (
    OrderAccepted
    | OrderCancelled
    | OrderModified
    | Fill
    | RequestRejected
    | OrderStatus
    | RequestComplete
)

VenueToClientMessage = VenueToClientSessionMessage | PrivateMessage

Message = ClientToVenueMessage | VenueToClientMessage
