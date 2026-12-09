"""Turn messages into bytes and bytes back into messages.

A message is its fields packed in declaration order, little-endian, with nothing
between them. Each field's width comes from its type: an alias from `protocol.types`
carries its `struct` code, an enum is one byte and a `ReasonCode` two. A client order
id can be shorter than its 32 bytes: it goes out padded with NUL bytes and comes back
without them, so above the codec an id is only its characters.

Decoding a participant's bytes never raises: it returns a `ProtocolError` saying what
was wrong. Encoding raises if a message does not fit: whoever built it, the venue or a
client tool, has a bug.

Not here: finding where one message ends in a stream (framing), and judging whether
a value makes sense (the engine). There is no version negotiation, no optional field
and no extension mechanism, which every real venue protocol has; this one chose a
fixed layout instead. And a real participant would not import the venue's codec: it
would implement the protocol from the venue's written specification.
"""

import struct
from dataclasses import dataclass, fields, replace
from enum import IntEnum
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from protocol.messages import (
    WIRE_MESSAGES,
    ClientToVenueMessage,
    FeedHeader,
    FeedMessage,
    Message,
    OrderHeader,
    VenueToClientMessage,
)
from protocol.types import (
    ONE_BYTE,
    UNSIGNED_2_BYTES,
    ClientOrderId,
    Flag,
    ReasonCode,
)

HEADER_SIZE_IN_BYTES = 8
_ORDER_HEADER_STRUCT = struct.Struct("<HBBI")
_FEED_HEADER_STRUCT = struct.Struct("<B3xI")


class ProtocolProblem(IntEnum):
    UNKNOWN_MESSAGE_TYPE = 1
    WRONG_BODY_LENGTH = 2
    BAD_FIELD_VALUE = 3
    FRAME_LENGTH_OUT_OF_RANGE = 4


@dataclass(frozen=True, kw_only=True)
class ProtocolError:
    """Bytes that could not be decoded, and why.

    `message_type` is the type the bytes claimed to be. It is None when not even a
    header could be read. It is also None in an error from `Layout.decode`, which does
    not know what type number its record has.
    """

    message_type: int | None
    problem: ProtocolProblem


def encode(message: Message) -> bytes:
    """The message's body, without a header."""
    return _WIRE_LAYOUTS_BY_MESSAGE_TYPE[message.message_type].encode(message)


def decode(message_type: int, body: bytes) -> Message | ProtocolError:
    """The wire message `body` holds, or what is wrong with it.

    Only wire messages: a number the wire does not use is UNKNOWN_MESSAGE_TYPE, even
    one the journal uses, so nobody can send a journal record down the order path.
    """
    layout = _WIRE_LAYOUTS_BY_MESSAGE_TYPE.get(message_type)
    if layout is None:
        return ProtocolError(
            message_type=message_type,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )
    message = layout.decode(body)
    if isinstance(message, ProtocolError):
        return replace(message, message_type=message_type)
    assert isinstance(message, WIRE_MESSAGES)
    return message


def encode_order_frame(
    sequence_number: int, message: ClientToVenueMessage | VenueToClientMessage
) -> bytes:
    """A whole order-entry frame: the header, its length filled in, then the body."""
    body = encode(message)
    header = OrderHeader(
        length_in_bytes=HEADER_SIZE_IN_BYTES + len(body),
        message_type=message.message_type,
        flags=0,
        sequence_number=sequence_number,
    )
    return encode_order_header(header) + body


def decode_order_frame(
    frame: bytes,
) -> tuple[OrderHeader, ClientToVenueMessage | VenueToClientMessage] | ProtocolError:
    """The header and message in one whole frame, or what is wrong with it.

    The header is checked here: its `length_in_bytes` must be the frame's, and its
    reserved `flags` must be 0.
    Only order-entry messages: a feed message's type is UNKNOWN_MESSAGE_TYPE here.
    Where several checks would fail, the error returned is the first in this order:
    the frame's length, the type, the body, then the flags.
    """
    if len(frame) < HEADER_SIZE_IN_BYTES:
        return ProtocolError(
            message_type=None,
            problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
        )
    header = decode_order_header(frame[:HEADER_SIZE_IN_BYTES])
    if header.length_in_bytes != len(frame):
        return ProtocolError(
            message_type=header.message_type,
            problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
        )
    if header.message_type not in _ORDER_ENTRY_MESSAGE_TYPES:
        return ProtocolError(
            message_type=header.message_type,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )
    message = decode(header.message_type, frame[HEADER_SIZE_IN_BYTES:])
    if isinstance(message, ProtocolError):
        return message
    if header.flags != 0:
        return ProtocolError(
            message_type=header.message_type,
            problem=ProtocolProblem.BAD_FIELD_VALUE,
        )
    assert isinstance(message, ClientToVenueMessage | VenueToClientMessage)
    return header, message


def encode_feed_datagram(sequence_number: int, message: FeedMessage) -> bytes:
    """A whole market-data datagram: the header, then the body."""
    header = FeedHeader(
        message_type=message.message_type, sequence_number=sequence_number
    )
    return encode_feed_header(header) + encode(message)


def decode_feed_datagram(
    datagram: bytes,
) -> tuple[FeedHeader, FeedMessage] | ProtocolError:
    """The header and message in one datagram, or what is wrong with it.

    Only market-data messages: an order-entry message's type is UNKNOWN_MESSAGE_TYPE
    here.
    """
    if len(datagram) < HEADER_SIZE_IN_BYTES:
        return ProtocolError(
            message_type=None,
            problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
        )
    header = decode_feed_header(datagram[:HEADER_SIZE_IN_BYTES])
    if header.message_type not in _FEED_MESSAGE_TYPES:
        return ProtocolError(
            message_type=header.message_type,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )
    message = decode(header.message_type, datagram[HEADER_SIZE_IN_BYTES:])
    if isinstance(message, ProtocolError):
        return message
    assert isinstance(message, FeedMessage)
    return header, message


def encode_order_header(header: OrderHeader) -> bytes:
    return _ORDER_HEADER_STRUCT.pack(
        header.length_in_bytes,
        header.message_type,
        header.flags,
        header.sequence_number,
    )


def decode_order_header(header_bytes: bytes) -> OrderHeader:
    """The header in `header_bytes`. Its fields are not checked: a length out of range
    comes back as it is. `header_bytes` must be exactly HEADER_SIZE_IN_BYTES long;
    raises struct.error if it is not."""
    length_in_bytes, message_type, flags, sequence_number = _ORDER_HEADER_STRUCT.unpack(
        header_bytes
    )
    return OrderHeader(
        length_in_bytes=length_in_bytes,
        message_type=message_type,
        flags=flags,
        sequence_number=sequence_number,
    )


def encode_feed_header(header: FeedHeader) -> bytes:
    return _FEED_HEADER_STRUCT.pack(header.message_type, header.sequence_number)


def decode_feed_header(header_bytes: bytes) -> FeedHeader:
    """The header in `header_bytes`. `header_bytes` must be exactly
    HEADER_SIZE_IN_BYTES long."""
    message_type, sequence_number = _FEED_HEADER_STRUCT.unpack(header_bytes)
    return FeedHeader(message_type=message_type, sequence_number=sequence_number)


def member_classes(union: object) -> tuple[type[Any], ...]:
    """The classes a union names. A union of one class is just that class, for which
    `get_args` gives nothing, so a single class names only itself."""
    member_classes = get_args(union)
    if member_classes:
        return member_classes
    assert isinstance(union, type), f"{union!r} is neither a union nor a class"
    return (union,)


class Layout:
    """How one frozen dataclass becomes bytes and back.

    Built once per class, from its fields' annotations. Every field must be an alias
    from `protocol.types` or an enum; anything else has no width, and building the
    layout raises TypeError. Works for any such dataclass, including ones this
    package has never heard of, which is how the journal encodes its records.
    """

    def __init__(self, record_class: type[Any]) -> None:
        self._record_class = record_class
        self._fields = _make_wire_fields(record_class)
        wire_format = "<" + "".join(field.struct_code for field in self._fields)
        self._struct = struct.Struct(wire_format)

    def encode(self, record: object) -> bytes:
        """The record's bytes.

        Raises TypeError for a record of another class, and ValueError if a field
        does not fit its width.
        """
        if type(record) is not self._record_class:
            raise TypeError(
                f"this layout encodes {self._record_class.__name__}, not "
                f"{type(record).__name__}"
            )
        values = [getattr(record, field.name) for field in self._fields]
        for field, value in zip(self._fields, values, strict=True):
            if not field.is_padded:
                continue
            size_in_bytes = struct.calcsize(field.struct_code)
            if len(value) > size_in_bytes:
                # struct pads a shorter id with NUL bytes by itself, but cuts a longer
                # one silently, and the id would change
                raise ValueError(
                    f"{self._record_class.__name__}.{field.name} must be at most "
                    f"{size_in_bytes} bytes, not {len(value)}: {value!r}"
                )
        try:
            return self._struct.pack(*values)
        except struct.error as error:
            raise ValueError(f"cannot encode {record!r}: {error}") from error

    def decode(self, body: bytes) -> object | ProtocolError:
        """The record these bytes hold, or what is wrong with them.

        The return type is plain `object`, so mypy will not make a caller check for a
        ProtocolError. A caller checks for one first, then narrows to the record's type.
        """
        if len(body) != self._struct.size:
            return ProtocolError(
                message_type=None,
                problem=ProtocolProblem.WRONG_BODY_LENGTH,
            )
        raw_values = self._struct.unpack(body)
        try:
            values_by_field_name = {
                field.name: _decode_field(field, raw)
                for field, raw in zip(self._fields, raw_values, strict=True)
            }
        except ValueError:
            return ProtocolError(
                message_type=None,
                problem=ProtocolProblem.BAD_FIELD_VALUE,
            )
        record: object = self._record_class(**values_by_field_name)
        return record


@dataclass(frozen=True, kw_only=True)
class _WireField:
    name: str
    struct_code: str
    enum_class: type[IntEnum] | None
    is_flag: bool
    is_padded: bool


def _make_wire_fields(record_class: type[Any]) -> list[_WireField]:
    """Each field of `record_class` with its `struct` code, in declaration order."""
    hints_by_field_name = get_type_hints(record_class, include_extras=True)
    wire_fields = []
    for field in fields(record_class):
        hint = hints_by_field_name[field.name]
        if isinstance(hint, type) and issubclass(hint, IntEnum):
            # ReasonCode only ever grows, so it alone gets two bytes.
            struct_code = UNSIGNED_2_BYTES if hint is ReasonCode else ONE_BYTE
            wire_field = _WireField(
                name=field.name,
                struct_code=struct_code,
                enum_class=hint,
                is_flag=False,
                is_padded=False,
            )
        elif get_origin(hint) is Annotated:
            struct_code = hint.__metadata__[0]
            if not _is_struct_code(struct_code):
                raise TypeError(
                    f"{record_class.__name__}.{field.name} is annotated with "
                    f"{struct_code!r}, which is not a struct code such as 'I' or '32s'"
                )
            wire_field = _WireField(
                name=field.name,
                struct_code=struct_code,
                enum_class=None,
                is_flag=hint == Flag,
                is_padded=hint == ClientOrderId,
            )
        else:
            raise TypeError(
                f"{record_class.__name__}.{field.name} has no width on the wire: "
                f"annotate it with an alias from protocol.types or an enum, not "
                f"{hint!r}"
            )
        wire_fields.append(wire_field)
    return wire_fields


def _is_struct_code(candidate: object) -> bool:
    if not isinstance(candidate, str):
        return False
    try:
        struct.calcsize(candidate)
    except struct.error:
        return False
    return True


def _decode_field(field: _WireField, raw: Any) -> Any:
    """The field's value from what `struct` unpacked. ValueError if invalid."""
    if field.enum_class is not None:
        return field.enum_class(raw)
    if field.is_flag:
        if raw not in (0, 1):
            raise ValueError(f"{field.name} must be 0 or 1, not {raw}")
        return raw == 1
    if field.is_padded:
        # Only the trailing NULs are padding. One inside the id stays, for the engine
        # to refuse.
        return raw.rstrip(b"\x00")
    return raw


_WIRE_LAYOUTS_BY_MESSAGE_TYPE = {
    message_class.message_type: Layout(message_class) for message_class in WIRE_MESSAGES
}
# These go through member_classes: with get_args alone, a union of one class would
# leave the table empty without any error, and every message of that kind would decode
# as unknown.
_ORDER_ENTRY_MESSAGE_TYPES = {
    message_class.message_type
    for message_class in member_classes(ClientToVenueMessage | VenueToClientMessage)
}
_FEED_MESSAGE_TYPES = {
    message_class.message_type for message_class in member_classes(FeedMessage)
}
_LARGEST_ORDER_ENTRY_BODY_SIZE_IN_BYTES = max(
    _WIRE_LAYOUTS_BY_MESSAGE_TYPE[message_type]._struct.size
    for message_type in _ORDER_ENTRY_MESSAGE_TYPES
)
MAX_ORDER_FRAME_LENGTH_IN_BYTES = (
    HEADER_SIZE_IN_BYTES + _LARGEST_ORDER_ENTRY_BODY_SIZE_IN_BYTES
)
