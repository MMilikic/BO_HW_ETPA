"""The codec: every message survives the trip to bytes and back, at its exact size.

A body's size is written out here for every message, because the sizes are declared
nowhere else: the codec computes them from the dataclasses, and a test that asked the
codec would only be checking the codec against itself.

Bytes a participant sends can be anything. For every way they can be wrong, the
codec returns a ProtocolError saying so, and never raises.
"""

from dataclasses import dataclass, fields, replace
from typing import Any

import pytest

from helpers.participants import A
from protocol.codec import (
    Layout,
    ProtocolError,
    ProtocolProblem,
    decode,
    decode_feed_datagram,
    decode_order_frame,
    encode,
    encode_feed_datagram,
    encode_order_frame,
)
from protocol.messages import (
    WIRE_MESSAGES,
    CancelOrder,
    Delta,
    FeedHeader,
    FeedHeartbeat,
    Fill,
    FrameRejected,
    Logon,
    LogonAccepted,
    LogonRejected,
    Logout,
    MassCancel,
    ModifyOrder,
    NewOrder,
    OrderAccepted,
    OrderCancelled,
    OrderHeader,
    OrderModified,
    OrderStatus,
    OrderStatusRequest,
    PublicTrade,
    RequestComplete,
    RequestRejected,
    SnapshotBegin,
    SnapshotEnd,
    SnapshotLevel,
)
from protocol.types import (
    NO_CLIENT_ORDER_ID,
    Flag,
    Liquidity,
    OrderState,
    OrderType,
    Price,
    ReasonCode,
    SequenceNumber,
    Side,
)

MESSAGE_NAMES = [message_class.__name__ for message_class in WIRE_MESSAGES]

BODY_SIZES_IN_BYTES_BY_MESSAGE_CLASS: dict[type[Any], int] = {
    Logon: 2,
    Logout: 0,
    NewOrder: 54,
    CancelOrder: 36,
    ModifyOrder: 48,
    MassCancel: 4,
    OrderStatusRequest: 4,
    LogonAccepted: 4,
    LogonRejected: 2,
    FrameRejected: 6,
    OrderAccepted: 69,
    OrderCancelled: 54,
    OrderModified: 61,
    Fill: 77,
    RequestRejected: 42,
    OrderStatus: 70,
    RequestComplete: 8,
    Delta: 17,
    PublicTrade: 33,
    FeedHeartbeat: 0,
    SnapshotBegin: 12,
    SnapshotLevel: 17,
    SnapshotEnd: 4,
}

# Each offset, of NewOrder's side and of OrderModified's flag, is the sum of the sizes
# on the wire of the fields before it.
REQUEST_ID_SIZE_IN_BYTES = 4
CLIENT_ORDER_ID_SIZE_IN_BYTES = 32
INSTRUMENT_ID_SIZE_IN_BYTES = 4
EXCHANGE_ORDER_ID_SIZE_IN_BYTES = 8
PRICE_SIZE_IN_BYTES = 8
QUANTITY_SIZE_IN_BYTES = 4
ONE_BYTE_FIELDS_THAT_REFUSE_7 = [
    pytest.param(
        NewOrder,
        REQUEST_ID_SIZE_IN_BYTES
        + CLIENT_ORDER_ID_SIZE_IN_BYTES
        + INSTRUMENT_ID_SIZE_IN_BYTES,
        id="a Side of 7",
    ),
    pytest.param(
        OrderModified,
        REQUEST_ID_SIZE_IN_BYTES
        + CLIENT_ORDER_ID_SIZE_IN_BYTES
        + INSTRUMENT_ID_SIZE_IN_BYTES
        + EXCHANGE_ORDER_ID_SIZE_IN_BYTES
        + PRICE_SIZE_IN_BYTES
        + QUANTITY_SIZE_IN_BYTES,
        id="a Flag of 7",
    ),
]


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_Layout:
    def test_a_dataclass_round_trips_through_its_own_layout(self) -> None:
        record = JournalLikeRecord(
            engine_sequence_number=3, price_e2=-100, is_on=True, side=Side.BUY
        )
        layout = Layout(JournalLikeRecord)

        assert layout.decode(layout.encode(record)) == record

    def test_a_layout_refuses_a_field_with_no_wire_width(self) -> None:
        with pytest.raises(TypeError, match="has no width on the wire"):
            Layout(RecordWithAPlainInt)


class Test_encode:
    def test_a_new_order_body_is_these_bytes(self) -> None:
        """A round trip cannot catch a wrong byte or field order, because the encoder
        and the decoder would get it wrong in the same way."""
        order = NewOrder(
            request_id=1,
            client_order_id=b"A-1",
            instrument_id=1,
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            price_e2=4250,
            quantity_e1=10,
        )

        assert encode(order) == (
            bytes([0x01, 0x00, 0x00, 0x00])  # request_id 1, lowest byte first
            + b"A-1"  # client_order_id, as the participant chose it
            + bytes(29)  # padded with NUL bytes to 32
            + bytes([0x01, 0x00, 0x00, 0x00])  # instrument_id 1
            + bytes([0x01])  # side BUY
            + bytes([0x01])  # order_type LIMIT
            + bytes([0x9A, 0x10, 0, 0, 0, 0, 0, 0])  # price_e2 4250 (0x109A): €42.50
            + bytes([0x0A, 0x00, 0x00, 0x00])  # quantity_e1 10: 1 MW
        )

    def test_a_fill_body_is_these_bytes(self) -> None:
        fill = Fill(
            client_order_id=b"A-1",
            instrument_id=1,
            exchange_order_id=3,
            trade_id=5,
            price_e2=4250,
            quantity_e1=10,
            remaining_e1=0,
            liquidity=Liquidity.MAKER,
            trade_wall_clock_ns=0x0102030405060708,
        )

        assert encode(fill) == (
            b"A-1"  # client_order_id
            + bytes(29)  # padded with NUL bytes to 32
            + bytes([0x01, 0x00, 0x00, 0x00])  # instrument_id 1
            + bytes([0x03, 0, 0, 0, 0, 0, 0, 0])  # exchange_order_id 3
            + bytes([0x05, 0, 0, 0, 0, 0, 0, 0])  # trade_id 5
            + bytes([0x9A, 0x10, 0, 0, 0, 0, 0, 0])  # price_e2 4250 (0x109A): €42.50
            + bytes([0x0A, 0x00, 0x00, 0x00])  # quantity_e1 10: 1 MW
            + bytes([0x00, 0x00, 0x00, 0x00])  # remaining_e1 0: the order is filled
            + bytes([0x01])  # liquidity MAKER
            # trade_wall_clock_ns 0x0102030405060708, lowest byte first
            + bytes([0x08, 0x07, 0x06, 0x05, 0x04, 0x03, 0x02, 0x01])
        )

    @pytest.mark.parametrize("message_class", WIRE_MESSAGES, ids=MESSAGE_NAMES)
    def test_every_body_has_its_fixed_size(self, message_class: type[Any]) -> None:
        body = encode(example_message(message_class))
        body_size_in_bytes = BODY_SIZES_IN_BYTES_BY_MESSAGE_CLASS.get(message_class)

        assert body_size_in_bytes is not None, (
            f"write {message_class.__name__}'s size in "
            "BODY_SIZES_IN_BYTES_BY_MESSAGE_CLASS"
        )
        assert len(body) == body_size_in_bytes, (
            f"a {message_class.__name__} body is {body_size_in_bytes} bytes; this one "
            f"is {len(body)}"
        )

    def test_the_empty_client_order_id_is_thirty_two_zero_bytes_on_the_wire(
        self,
    ) -> None:
        """A client implements against the sentinel's wire form, and a round trip cannot
        see that form: the round trip would pass whatever the encoder wrote, as long as
        the decoder undid it."""
        request_rejected = RequestRejected(
            request_id=1,
            client_order_id=NO_CLIENT_ORDER_ID,
            instrument_id=1,
            reason_code=ReasonCode.DUPLICATE_REQUEST_ID,
        )

        body = encode(request_rejected)

        assert body == (
            bytes([0x01, 0x00, 0x00, 0x00])  # request_id 1
            + bytes(32)  # client_order_id NO_CLIENT_ORDER_ID: all padding
            + bytes([0x01, 0x00, 0x00, 0x00])  # instrument_id 1
            + bytes([0x01, 0x00])  # reason_code DUPLICATE_REQUEST_ID
        )
        assert decode(RequestRejected.message_type, body) == request_rejected

    def test_a_client_order_id_longer_than_32_bytes_is_not_encoded(self) -> None:
        order = replace(example_message(NewOrder), client_order_id=b"A" * 33)

        with pytest.raises(ValueError, match="must be at most 32 bytes, not 33"):
            encode(order)


class Test_decode:
    @pytest.mark.parametrize("message_class", WIRE_MESSAGES, ids=MESSAGE_NAMES)
    def test_every_message_round_trips(self, message_class: type[Any]) -> None:
        message = example_message(message_class)

        assert decode(message_class.message_type, encode(message)) == message

    def test_a_decoded_enum_is_the_enum_not_a_bare_integer(self) -> None:
        """`Side.SELL == 2` is true, so comparing values would not notice a bare 2."""
        decoded_message = decode(
            NewOrder.message_type, encode(example_message(NewOrder))
        )

        assert isinstance(decoded_message, NewOrder), (
            f"expected a NewOrder, got {decoded_message!r}"
        )
        assert type(decoded_message.side) is Side, (
            f"side decoded as {decoded_message.side!r}, not a Side"
        )
        assert type(decoded_message.order_type) is OrderType, (
            f"order_type decoded as {decoded_message.order_type!r}, not an OrderType"
        )

    def test_a_flag_of_false_round_trips(self) -> None:
        """A decoder that always said True would pass every other flag example."""
        priority_lost = replace(
            example_message(OrderModified), is_priority_retained=False
        )

        assert (
            decode(OrderModified.message_type, encode(priority_lost)) == priority_lost
        )

    def test_a_negative_price_round_trips(self) -> None:
        order = NewOrder(
            request_id=1,
            client_order_id=b"A-1",
            instrument_id=1,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price_e2=-5000,
            quantity_e1=10,
        )

        assert decode(NewOrder.message_type, encode(order)) == order

    def test_the_wire_refuses_a_journal_type(self) -> None:
        """If the wire decoded a journal type, the result would be a command carrying a
        participant_id that the sender chose."""
        record = JournalLikeRecord(
            engine_sequence_number=3, price_e2=-100, is_on=True, side=Side.BUY
        )
        journal_bytes = Layout(JournalLikeRecord).encode(record)
        first_journal_message_type = 200

        assert decode(first_journal_message_type, journal_bytes) == ProtocolError(
            message_type=200,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )

    def test_a_truncated_body_is_the_wrong_length(self) -> None:
        body = encode(example_message(NewOrder))

        assert decode(NewOrder.message_type, body[:-1]) == ProtocolError(
            message_type=4,
            problem=ProtocolProblem.WRONG_BODY_LENGTH,
        )

    def test_a_body_one_byte_too_long_is_the_wrong_length(self) -> None:
        body = encode(example_message(NewOrder))

        assert decode(NewOrder.message_type, body + b"\x00") == ProtocolError(
            message_type=4,
            problem=ProtocolProblem.WRONG_BODY_LENGTH,
        )

    def test_an_unknown_message_type_is_reported_with_its_number(self) -> None:
        unused_message_type = 99

        assert decode(unused_message_type, b"") == ProtocolError(
            message_type=99,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )

    @pytest.mark.parametrize(("message_class", "offset"), ONE_BYTE_FIELDS_THAT_REFUSE_7)
    def test_a_byte_that_its_type_does_not_allow_is_a_bad_field_value(
        self, message_class: type[Any], offset: int
    ) -> None:
        body = bytearray(encode(example_message(message_class)))
        body[offset] = 7

        assert decode(message_class.message_type, bytes(body)) == ProtocolError(
            message_type=message_class.message_type,
            problem=ProtocolProblem.BAD_FIELD_VALUE,
        )

    def test_a_short_client_order_id_round_trips_without_its_padding(self) -> None:
        order = replace(example_message(NewOrder), client_order_id=b"A-1")

        assert decode(NewOrder.message_type, encode(order)) == order

    def test_only_the_trailing_nul_bytes_are_padding(self) -> None:
        order = replace(example_message(NewOrder), client_order_id=b"A\x00B")

        decoded_message = decode(NewOrder.message_type, encode(order))

        assert isinstance(decoded_message, NewOrder), (
            f"expected a NewOrder, got {decoded_message!r}"
        )
        assert decoded_message.client_order_id == b"A\x00B", (
            "a NUL inside an id is the sender's, and the engine must still see it"
        )


class Test_encode_order_frame:
    def test_an_order_frame_is_its_header_then_its_body(self) -> None:
        order = NewOrder(
            request_id=1,
            client_order_id=b"A-1",
            instrument_id=1,
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            price_e2=4250,
            quantity_e1=10,
        )

        frame = encode_order_frame(sequence_number=5, message=order)

        assert frame[:8] == (
            bytes([0x3E, 0x00])  # length 62: this 8-byte header and the 54-byte body
            + bytes([0x04])  # message_type 4, NewOrder
            + bytes([0x00])  # flags, reserved
            + bytes([0x05, 0x00, 0x00, 0x00])  # sequence_number 5
        )
        assert frame[8:] == encode(order)


class Test_decode_order_frame:
    def test_an_order_frame_round_trips_with_its_header(self) -> None:
        message = example_message(NewOrder)

        frame = encode_order_frame(sequence_number=5, message=message)

        assert decode_order_frame(frame) == (
            OrderHeader(
                length_in_bytes=8 + 54, message_type=4, flags=0, sequence_number=5
            ),
            message,
        )

    def test_an_order_frame_carrying_a_feed_message_is_an_unknown_type(
        self,
    ) -> None:
        feed_heartbeat_in_an_order_frame = (
            bytes([0x08, 0x00])  # length 8: a FeedHeartbeat has no body
            + bytes([0x17])  # message_type 23, FeedHeartbeat: a feed message
            + bytes([0x00])  # flags, reserved
            + bytes([0x01, 0x00, 0x00, 0x00])  # sequence_number 1
        )

        assert decode_order_frame(feed_heartbeat_in_an_order_frame) == ProtocolError(
            message_type=23,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )

    def test_a_feed_message_in_an_order_frame_is_unknown_whatever_its_body(
        self,
    ) -> None:
        """The bug is checking the body before the type. A feed message with a bad value
        would then be a bad field value, on which the connection carries on, rather
        than an unknown type, on which it hangs up."""
        delta_with_a_bad_side = (
            bytes([0x19, 0x00])  # length 25: the header and a 17-byte Delta body
            + bytes([0x15])  # message_type 21, Delta: a feed message
            + bytes([0x00])  # flags, reserved
            + bytes([0x01, 0x00, 0x00, 0x00])  # sequence_number 1
            + bytes([0x01, 0x00, 0x00, 0x00])  # instrument_id 1
            + bytes([0x09])  # side 9: no such side
            + bytes([0x64, 0, 0, 0, 0, 0, 0, 0])  # price_e2 100
            + bytes([0x0A, 0x00, 0x00, 0x00])  # new_total_quantity_e1 10
        )

        assert decode_order_frame(delta_with_a_bad_side) == ProtocolError(
            message_type=21,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )

    def test_an_unknown_type_is_unknown_even_with_its_flags_set(self) -> None:
        unknown_type_with_flags = (
            bytes([0x08, 0x00])  # length 8: a header and no body
            + bytes([0x63])  # message_type 99: no message has it
            + bytes([0x01])  # flags 1, where they are reserved and 0
            + bytes([0x01, 0x00, 0x00, 0x00])  # sequence_number 1
        )

        assert decode_order_frame(unknown_type_with_flags) == ProtocolError(
            message_type=99,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        ), "an unknown type breaks the stream, which matters more than its flags"

    def test_an_order_frame_with_reserved_flags_set_is_a_bad_field_value(self) -> None:
        frame = bytearray(
            encode_order_frame(sequence_number=5, message=example_message(Logout))
        )
        flags_offset = 3
        frame[flags_offset] = 1

        assert decode_order_frame(bytes(frame)) == ProtocolError(
            message_type=2,
            problem=ProtocolProblem.BAD_FIELD_VALUE,
        )

    def test_an_order_frame_with_more_bytes_than_its_length_says_is_out_of_range(
        self,
    ) -> None:
        frame = encode_order_frame(
            sequence_number=5, message=example_message(MassCancel)
        )

        assert decode_order_frame(frame + b"\x00") == ProtocolError(
            message_type=7,
            problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
        )

    def test_fewer_bytes_than_a_header_are_out_of_range(self) -> None:
        assert decode_order_frame(bytes(7)) == ProtocolError(
            message_type=None,
            problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
        )


class Test_decode_feed_datagram:
    def test_a_feed_datagram_round_trips_with_its_header(self) -> None:
        message = example_message(Delta)

        datagram = encode_feed_datagram(sequence_number=9, message=message)

        assert decode_feed_datagram(datagram) == (
            FeedHeader(message_type=21, sequence_number=9),
            message,
        )

    def test_a_datagram_carrying_an_order_entry_message_is_an_unknown_type(
        self,
    ) -> None:
        heartbeat_in_a_datagram = (
            bytes([0x03])  # message_type 3, Heartbeat: an order-entry message
            + bytes(3)  # padding
            + bytes([0x01, 0x00, 0x00, 0x00])  # sequence_number 1
        )

        assert decode_feed_datagram(heartbeat_in_a_datagram) == ProtocolError(
            message_type=3,
            problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
        )

    def test_fewer_bytes_than_a_header_are_out_of_range(self) -> None:
        assert decode_feed_datagram(bytes(7)) == ProtocolError(
            message_type=None,
            problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
        )


def example_message(message_class: type[Any]) -> Any:
    """An instance of `message_class`, with its example value in every field."""
    values_by_field_name = {
        field.name: EXAMPLE_VALUES_BY_FIELD_NAME[field.name]
        for field in fields(message_class)
    }
    return message_class(**values_by_field_name)


@dataclass(frozen=True, kw_only=True)
class JournalLikeRecord:
    """Shaped like a journal record: a dataclass the codec has never heard of."""

    engine_sequence_number: SequenceNumber
    price_e2: Price
    is_on: Flag
    side: Side


@dataclass(frozen=True, kw_only=True)
class RecordWithAPlainInt:
    price_e2: int


# Non-zero and distinct, so a value decoded into the wrong field fails the round trip.
EXAMPLE_VALUES_BY_FIELD_NAME: dict[str, Any] = {
    "participant_id": A,
    "replay_from": 12,
    "request_id": 30,
    "client_order_id": b"client-order-from-participant-A0",
    "instrument_id": 13,
    "side": Side.SELL,
    "order_type": OrderType.IOC,
    "price_e2": 14,
    "quantity_e1": 15,
    "is_on": True,
    "inbound_high_water": 16,
    "next_outbound_sequence_number": 17,
    "reason_code": ReasonCode.QUANTITY_NOT_ON_LOT,
    "first_available_sequence_number": 18,
    "offending_sequence_number": 19,
    "exchange_order_id": 20,
    "received_wall_clock_ns": 1_758_800_000_000_000_021,
    "remaining_e1": 22,
    "is_priority_retained": True,
    "trade_id": 23,
    "liquidity": Liquidity.TAKER,
    "state": OrderState.FILLED,
    "filled_e1": 24,
    "reply_count": 25,
    "new_total_quantity_e1": 26,
    "aggressor_side": Side.BUY,
    "valid_as_of": 27,
    "level_count": 28,
    "index": 29,
    "total_quantity_e1": 30,
    "trade_wall_clock_ns": 1_758_800_000_000_000_031,
    "cancelled_e1": 32,
}
