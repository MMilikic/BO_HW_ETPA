"""Builders for the commands the engine is given to handle.

Each defaults to a sequenced command, at a sequenced time (`helpers.times`).
"""

from exchange import commands
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import make_client_order_id
from helpers.times import RECEIVED_WALL_CLOCK_NS, SEQUENCED_WALL_CLOCK_NS
from protocol.types import (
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

# The engine never reads a command's engine sequence number. This one is larger than
# any number that a test's venue issues, so an expectation left at this default never
# matches a journalled command by chance.
ARBITRARY_ENGINE_SEQUENCE_NUMBER: SequenceNumber = 9001


def new_order(
    participant_id: ParticipantId,
    side: Side,
    *,
    price_e2: Price,
    quantity_e1: Quantity,
    request_id: RequestId,
    client_order_id: str,
    order_type: OrderType = OrderType.LIMIT,
    instrument_id: InstrumentId = INSTRUMENT_ID,
    received_wall_clock_ns: Nanos = RECEIVED_WALL_CLOCK_NS,
    engine_sequence_number: SequenceNumber = ARBITRARY_ENGINE_SEQUENCE_NUMBER,
    sequenced_wall_clock_ns: Nanos = SEQUENCED_WALL_CLOCK_NS,
) -> commands.NewOrder:
    return commands.NewOrder(
        engine_sequence_number=engine_sequence_number,
        sequenced_wall_clock_ns=sequenced_wall_clock_ns,
        participant_id=participant_id,
        received_wall_clock_ns=received_wall_clock_ns,
        request_id=request_id,
        client_order_id=make_client_order_id(client_order_id),
        instrument_id=instrument_id,
        side=side,
        order_type=order_type,
        price_e2=price_e2,
        quantity_e1=quantity_e1,
    )


def cancel_order(
    participant_id: ParticipantId,
    *,
    request_id: RequestId,
    client_order_id: str,
    received_wall_clock_ns: Nanos = RECEIVED_WALL_CLOCK_NS,
    engine_sequence_number: SequenceNumber = ARBITRARY_ENGINE_SEQUENCE_NUMBER,
    sequenced_wall_clock_ns: Nanos = SEQUENCED_WALL_CLOCK_NS,
) -> commands.CancelOrder:
    return commands.CancelOrder(
        engine_sequence_number=engine_sequence_number,
        sequenced_wall_clock_ns=sequenced_wall_clock_ns,
        participant_id=participant_id,
        received_wall_clock_ns=received_wall_clock_ns,
        request_id=request_id,
        client_order_id=make_client_order_id(client_order_id),
    )


def modify_order(
    participant_id: ParticipantId,
    *,
    request_id: RequestId,
    client_order_id: str,
    price_e2: Price,
    quantity_e1: Quantity,
    received_wall_clock_ns: Nanos = RECEIVED_WALL_CLOCK_NS,
    engine_sequence_number: SequenceNumber = ARBITRARY_ENGINE_SEQUENCE_NUMBER,
    sequenced_wall_clock_ns: Nanos = SEQUENCED_WALL_CLOCK_NS,
) -> commands.ModifyOrder:
    return commands.ModifyOrder(
        engine_sequence_number=engine_sequence_number,
        sequenced_wall_clock_ns=sequenced_wall_clock_ns,
        participant_id=participant_id,
        received_wall_clock_ns=received_wall_clock_ns,
        request_id=request_id,
        client_order_id=make_client_order_id(client_order_id),
        price_e2=price_e2,
        quantity_e1=quantity_e1,
    )


def mass_cancel(
    participant_id: ParticipantId,
    *,
    request_id: RequestId,
    received_wall_clock_ns: Nanos = RECEIVED_WALL_CLOCK_NS,
    engine_sequence_number: SequenceNumber = ARBITRARY_ENGINE_SEQUENCE_NUMBER,
    sequenced_wall_clock_ns: Nanos = SEQUENCED_WALL_CLOCK_NS,
) -> commands.MassCancel:
    return commands.MassCancel(
        engine_sequence_number=engine_sequence_number,
        sequenced_wall_clock_ns=sequenced_wall_clock_ns,
        participant_id=participant_id,
        received_wall_clock_ns=received_wall_clock_ns,
        request_id=request_id,
    )
