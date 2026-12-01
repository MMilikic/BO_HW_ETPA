"""What can arrive at the engine: the commands.

One for each request that can change something. A command is asked for by a
participant, and the engine may refuse it.
A command from a request is its wire message plus what the gateway adds: the
`participant_id` of the session it came on, `received_wall_clock_ns`, the
`engine_sequence_number` that the sequencer issues, and `sequenced_wall_clock_ns`, the
wall clock's reading when that number is issued. What each request means is on its wire
message in `protocol.messages`. A command's field order is its byte order in the
journal.

A real venue's world is larger: products open and close (in intraday power, trading
stops at gate closure, shortly before delivery), trading passes through phases, and
an operator can halt it. None of that exists here: the exchange trades one product
continuously, from start to stop.
"""

from dataclasses import dataclass

from protocol.types import (
    ClientOrderId,
    InstrumentId,
    Nanos,
    OrderType,
    ParticipantId,
    Price,
    Quantity,
    RequestId,
    SequenceNumber,
    Side,
)


@dataclass(frozen=True, kw_only=True)
class NewOrder:
    engine_sequence_number: SequenceNumber
    sequenced_wall_clock_ns: Nanos
    participant_id: ParticipantId
    received_wall_clock_ns: Nanos
    request_id: RequestId
    client_order_id: ClientOrderId
    instrument_id: InstrumentId
    side: Side
    order_type: OrderType
    price_e2: Price
    quantity_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class CancelOrder:
    engine_sequence_number: SequenceNumber
    sequenced_wall_clock_ns: Nanos
    participant_id: ParticipantId
    received_wall_clock_ns: Nanos
    request_id: RequestId
    client_order_id: ClientOrderId


@dataclass(frozen=True, kw_only=True)
class ModifyOrder:
    engine_sequence_number: SequenceNumber
    sequenced_wall_clock_ns: Nanos
    participant_id: ParticipantId
    received_wall_clock_ns: Nanos
    request_id: RequestId
    client_order_id: ClientOrderId
    price_e2: Price
    quantity_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class MassCancel:
    engine_sequence_number: SequenceNumber
    sequenced_wall_clock_ns: Nanos
    participant_id: ParticipantId
    received_wall_clock_ns: Nanos
    request_id: RequestId


Command = NewOrder | CancelOrder | ModifyOrder | MassCancel
