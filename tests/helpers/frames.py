"""Order-entry frames as a client writes them, and the venue's frames read back.

A request's frame takes its sequence number from the test, written as a literal, like
the ids.
"""

from collections.abc import Iterable

from helpers.instruments import INSTRUMENT_ID
from helpers.participants import make_client_order_id
from protocol.codec import (
    HEADER_SIZE_IN_BYTES,
    ProtocolError,
    decode_order_frame,
    encode_order_frame,
)
from protocol.messages import (
    CancelOrder,
    ClientToVenueMessage,
    Logon,
    Logout,
    MassCancel,
    ModifyOrder,
    NewOrder,
    OrderStatusRequest,
    VenueToClientMessage,
)
from protocol.types import UNSEQUENCED, OrderType, ParticipantId, Side


def logon_frame(
    participant_id: ParticipantId,
) -> bytes:
    logon = Logon(
        participant_id=participant_id,
    )
    return encode_order_frame(sequence_number=UNSEQUENCED, message=logon)


def logout_frame() -> bytes:
    return encode_order_frame(sequence_number=UNSEQUENCED, message=Logout())


def new_order_frame(
    *,
    sequence_number: int,
    side: Side,
    price_e2: int,
    quantity_e1: int,
    request_id: int,
    client_order_id: str,
) -> bytes:
    """A limit NewOrder, framed with the participant's own sequence number."""
    order = NewOrder(
        request_id=request_id,
        client_order_id=make_client_order_id(client_order_id),
        instrument_id=INSTRUMENT_ID,
        side=side,
        order_type=OrderType.LIMIT,
        price_e2=price_e2,
        quantity_e1=quantity_e1,
    )
    return encode_order_frame(sequence_number=sequence_number, message=order)


def new_order_frame_with_a_bad_side(*, sequence_number: int) -> bytes:
    """A NewOrder frame whose side is 7, where a side is 1 or 2. Its length is right for
    its type, so the stream can still be split into frames: the venue refuses the
    message and carries on."""
    frame = bytearray(
        new_order_frame(
            sequence_number=sequence_number,
            side=Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    request_id_size, client_order_id_size, instrument_id_size = 4, 32, 4
    side_offset = (
        HEADER_SIZE_IN_BYTES
        + request_id_size
        + client_order_id_size
        + instrument_id_size
    )
    frame[side_offset] = 7
    return bytes(frame)


def cancel_order_frame(
    *, sequence_number: int, request_id: int, client_order_id: str
) -> bytes:
    cancel = CancelOrder(
        request_id=request_id, client_order_id=make_client_order_id(client_order_id)
    )
    return encode_order_frame(sequence_number=sequence_number, message=cancel)


def modify_order_frame(
    *,
    sequence_number: int,
    request_id: int,
    client_order_id: str,
    price_e2: int,
    quantity_e1: int,
) -> bytes:
    modify = ModifyOrder(
        request_id=request_id,
        client_order_id=make_client_order_id(client_order_id),
        price_e2=price_e2,
        quantity_e1=quantity_e1,
    )
    return encode_order_frame(sequence_number=sequence_number, message=modify)


def order_status_request_frame(*, sequence_number: int, request_id: int) -> bytes:
    status_request = OrderStatusRequest(request_id=request_id)
    return encode_order_frame(sequence_number=sequence_number, message=status_request)


def mass_cancel_frame(*, sequence_number: int, request_id: int) -> bytes:
    """The smallest request there is, for tests about numbering rather than orders."""
    mass_cancel = MassCancel(request_id=request_id)
    return encode_order_frame(sequence_number=sequence_number, message=mass_cancel)


def impossible_length_header(*, sequence_number: int) -> bytes:
    """A frame header whose length no frame can have: the stream breaks there."""
    return (
        bytes([0xFF, 0x00])  # length 255
        + bytes([0x07])  # message_type 7, MassCancel
        + bytes([0x00])  # flags, reserved
        + sequence_number.to_bytes(4, "little")
    )


def decode_numbered_messages(
    frames: Iterable[bytes],
) -> list[tuple[int, ClientToVenueMessage | VenueToClientMessage]]:
    """Each frame's sequence number and message. Raises if a frame does not decode:
    in a test, the venue wrote it."""
    numbered_messages = []
    for frame in frames:
        decoded_frame = decode_order_frame(frame)
        assert not isinstance(decoded_frame, ProtocolError), (
            f"{decoded_frame} in {frame!r}"
        )
        header, message = decoded_frame
        numbered_messages.append((header.sequence_number, message))
    return numbered_messages
