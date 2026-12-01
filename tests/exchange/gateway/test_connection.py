"""connection.py: one link's refusals, its logon, its liveness and its end, and what
it hands over for each request.
"""

import pytest

from exchange.gateway.connection import ParticipantDisconnect, ParticipantRequest
from helpers.clock import WALL_CLOCK_START_NS
from helpers.frames import (
    impossible_length_header,
    logon_frame,
    logout_frame,
    mass_cancel_frame,
    new_order_frame_with_a_bad_side,
)
from helpers.participants import A, B, make_client_order_id
from helpers.session import SessionHarness
from protocol.codec import encode_order_frame
from protocol.messages import (
    CancelOrder,
    FrameRejected,
    LogonAccepted,
    LogonRejected,
    MassCancel,
    ModifyOrder,
    NewOrder,
    OrderStatusRequest,
    Request,
    RequestComplete,
)
from protocol.types import (
    OrderType,
    ReasonCode,
    Side,
)

FRAMES_THAT_BREAK_THE_STREAM = [
    (
        bytes([0x08, 0x00])  # length 8: a header and no body
        + bytes([0x63])  # message_type 99: no message has it, so no size to check
        + bytes([0x00])  # flags, reserved
        + bytes([0x05, 0x00, 0x00, 0x00])  # sequence_number 5
    ),
    (
        bytes([0x09, 0x00])  # length 9: a header and one byte
        + bytes([0x07])  # message_type 7, MassCancel, whose body is 4 bytes
        + bytes([0x00])  # flags, reserved
        + bytes([0x05, 0x00, 0x00, 0x00])  # sequence_number 5
        + bytes([0x01])  # one byte where a request_id needs four
    ),
]


REQUESTS: list[Request] = [
    NewOrder(
        request_id=1,
        client_order_id=make_client_order_id("B-1"),
        instrument_id=1,
        side=Side.SELL,
        order_type=OrderType.LIMIT,
        price_e2=101,
        quantity_e1=10,
    ),
    CancelOrder(request_id=1, client_order_id=make_client_order_id("B-1")),
    ModifyOrder(
        request_id=1,
        client_order_id=make_client_order_id("B-1"),
        price_e2=101,
        quantity_e1=4,
    ),
    MassCancel(request_id=1),
    OrderStatusRequest(request_id=1),
]
REQUEST_NAMES = [type(request).__name__ for request in REQUESTS]


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_process_next:
    def test_a_logon_for_a_participant_already_logged_on_is_rejected(self) -> None:
        harness = SessionHarness()
        harness.log_on(A)

        second_connection_id = harness.log_on(A)

        assert harness.get_numbered_messages_to(second_connection_id) == [
            (
                0,
                LogonRejected(
                    reason_code=ReasonCode.ALREADY_LOGGED_ON,
                ),
            ),
        ], "A is logged on already, on its first connection"
        assert harness.transport.is_closed(second_connection_id), (
            "a rejected logon gets a reply, then the connection is closed"
        )

    @pytest.mark.parametrize(
        "frame",
        FRAMES_THAT_BREAK_THE_STREAM,
        ids=["unknown type", "length wrong for its type"],
    )
    def test_a_frame_that_breaks_the_stream_is_refused_and_the_connection_closed(
        self,
        frame: bytes,
    ) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(A)

        request_or_disconnect = harness.receive(connection_id, frame)

        assert request_or_disconnect is None, (
            "a frame the venue cannot read is never handed over"
        )
        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonAccepted(
                    next_outbound_sequence_number=1,
                ),
            ),
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.MALFORMED_FRAME, offending_sequence_number=5
                ),
            ),
        ], "the venue says why, naming the frame by its sequence number"
        assert harness.transport.is_closed(connection_id), (
            "every type has one size, so a frame like this one means the client and "
            "the venue no longer agree where frames end: the next one may start at the "
            "wrong byte, so the venue says why and hangs up"
        )

    def test_frames_before_an_impossible_length_are_processed_and_none_after(
        self,
    ) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(A)
        frames_in_one_read = (
            mass_cancel_frame(sequence_number=1, request_id=1)
            + impossible_length_header(sequence_number=2)
            + mass_cancel_frame(sequence_number=3, request_id=3)
        )

        requests_or_disconnects = harness.receive_in_one_read(
            connection_id, frames_in_one_read
        )

        assert requests_or_disconnects == [
            ParticipantRequest(
                participant_id=A,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
                request=MassCancel(request_id=1),
            ),
            None,
            ParticipantDisconnect(
                participant_id=A,
                closed_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ], (
            "the frame read before the break should be processed first; then the "
            "break, then the end that the venue queued when it closed the connection. "
            "Nothing after the break is read: the stream can no longer be split into "
            "frames"
        )
        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonAccepted(
                    next_outbound_sequence_number=1,
                ),
            ),
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.MALFORMED_FRAME, offending_sequence_number=0
                ),
            ),
        ], (
            "no frame can have the length in this header, so its sequence number is "
            "not worth quoting, and the refusal should quote 0"
        )
        assert harness.transport.is_closed(connection_id), (
            "after refusing the frame, the venue should close the connection"
        )

    def test_an_invalid_field_value_is_rejected_and_the_connection_carries_on(
        self,
    ) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(A)
        refused_request_or_disconnect = harness.receive(
            connection_id, new_order_frame_with_a_bad_side(sequence_number=1)
        )
        corrected_request_or_disconnect = harness.receive(
            connection_id, mass_cancel_frame(sequence_number=1, request_id=1)
        )

        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonAccepted(
                    next_outbound_sequence_number=1,
                ),
            ),
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.PROTOCOL_VIOLATION,
                    offending_sequence_number=1,
                ),
            ),
        ]
        assert (refused_request_or_disconnect, corrected_request_or_disconnect) == (
            None,
            ParticipantRequest(
                participant_id=A,
                received_wall_clock_ns=WALL_CLOCK_START_NS,
                request=MassCancel(request_id=1),
            ),
        ), (
            "the frame's length matched its type, so the stream is intact: the venue "
            "refuses the message and carries on, and a message it could not read used "
            "up no number"
        )

    def test_a_request_id_of_0_is_rejected_naming_the_frames_number(self) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(A)

        refused_request_or_disconnect = harness.receive(
            connection_id, mass_cancel_frame(sequence_number=4, request_id=0)
        )

        assert refused_request_or_disconnect is None, (
            "a request_id of 0 should never be handed over"
        )
        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonAccepted(
                    next_outbound_sequence_number=1,
                ),
            ),
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.INVALID_REQUEST_ID,
                    offending_sequence_number=4,
                ),
            ),
        ], "0 is the venue's own request_id, so the reject names the frame's number"

    def test_a_logon_for_a_participant_not_in_the_config_is_rejected(self) -> None:
        harness = SessionHarness()

        connection_id = harness.log_on(99)

        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonRejected(
                    reason_code=ReasonCode.UNKNOWN_PARTICIPANT,
                ),
            ),
        ], "only a participant in the config may log on"
        assert harness.transport.is_closed(connection_id), (
            "a rejected logon gets a reply, then the connection is closed"
        )

    def test_a_request_before_logon_is_rejected(self) -> None:
        harness = SessionHarness()
        connection_id = harness.connect()

        request_or_disconnect = harness.receive(
            connection_id, mass_cancel_frame(sequence_number=1, request_id=1)
        )

        assert request_or_disconnect is None, (
            "nobody is logged on, so there is no participant to act for"
        )
        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.NOT_LOGGED_ON, offending_sequence_number=1
                ),
            ),
        ], "the venue says why, naming the frame by its sequence number"

    def test_a_new_logon_is_rejected_until_the_loop_processes_the_old_connections_end(
        self,
    ) -> None:
        harness = SessionHarness()
        first_connection_id = harness.log_on(A)
        harness.receive(first_connection_id, logout_frame())

        second_connection_id = harness.log_on(A)

        assert harness.get_numbered_messages_to(second_connection_id) == [
            (
                0,
                LogonRejected(
                    reason_code=ReasonCode.ALREADY_LOGGED_ON,
                ),
            ),
        ], (
            "the venue has closed the first connection, but the loop has not yet "
            "processed its end; until it has, cancel-on-disconnect could fire after "
            "anything the new connection does, so a second logon should be rejected"
        )

    def test_a_frame_read_with_the_logout_never_counts(self) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(A)

        logout_and_more_frames = logout_frame() + mass_cancel_frame(
            sequence_number=1, request_id=1
        )
        request_or_disconnect = harness.receive(connection_id, logout_and_more_frames)
        disconnect = harness.on_connection_closed(connection_id)

        assert (request_or_disconnect, disconnect) == (
            None,
            ParticipantDisconnect(
                participant_id=A,
                closed_wall_clock_ns=WALL_CLOCK_START_NS,
            ),
        ), (
            "the frame behind the Logout came in the same read, but the client had "
            "already asked to leave: it is never handed over"
        )

    def test_a_request_numbered_0_is_rejected(self) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(A)

        request_or_disconnect = harness.receive(
            connection_id, mass_cancel_frame(sequence_number=0, request_id=1)
        )

        assert request_or_disconnect is None, (
            "a request numbered 0 is never handed over"
        )
        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonAccepted(
                    next_outbound_sequence_number=1,
                ),
            ),
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.PROTOCOL_VIOLATION,
                    offending_sequence_number=0,
                ),
            ),
        ], (
            "a high-water mark starts at 0, so a request numbered 0 would otherwise be "
            "dropped as a resend, without a reply"
        )

    def test_a_message_that_only_the_venue_sends_is_rejected(self) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(A)
        venue_message_frame = encode_order_frame(
            sequence_number=3, message=RequestComplete(request_id=1, reply_count=0)
        )

        request_or_disconnect = harness.receive(connection_id, venue_message_frame)

        assert request_or_disconnect is None, (
            "a client cannot send what only the venue sends"
        )
        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonAccepted(
                    next_outbound_sequence_number=1,
                ),
            ),
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.PROTOCOL_VIOLATION,
                    offending_sequence_number=3,
                ),
            ),
        ], "the frame is intact, so the venue refuses the message and carries on"

    def test_a_logon_on_a_connection_already_logged_on_is_rejected(self) -> None:
        """A's connection receives a Logon for B. Accepting it would bind both sessions
        to one connection, and A's session would stay bound to that connection after
        the connection ended."""
        harness = SessionHarness()
        connection_id = harness.log_on(A)

        harness.receive(connection_id, logon_frame(B))

        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                LogonAccepted(
                    next_outbound_sequence_number=1,
                ),
            ),
            (
                0,
                LogonRejected(
                    reason_code=ReasonCode.ALREADY_LOGGED_ON,
                ),
            ),
        ], "a connection carries one session"
        assert harness.transport.is_closed(connection_id), (
            "a rejected logon gets a reply, then the connection is closed, even this "
            "one"
        )

    def test_a_frame_that_breaks_the_stream_before_logon_is_still_refused(self) -> None:
        harness = SessionHarness()
        connection_id = harness.connect()

        harness.receive(connection_id, FRAMES_THAT_BREAK_THE_STREAM[0])

        assert harness.get_numbered_messages_to(connection_id) == [
            (
                0,
                FrameRejected(
                    reason_code=ReasonCode.MALFORMED_FRAME, offending_sequence_number=5
                ),
            ),
        ], (
            "the venue checks whether the stream can still be split into frames before "
            "it checks who is logged on: a frame like this one breaks the stream, "
            "logged on or not"
        )
        assert harness.transport.is_closed(connection_id), (
            "the venue says why, then hangs up"
        )

    @pytest.mark.parametrize("client_request", REQUESTS, ids=REQUEST_NAMES)
    def test_each_request_is_handed_over_with_its_participant_and_arrival(
        self,
        client_request: Request,
    ) -> None:
        harness = SessionHarness()
        connection_id = harness.log_on(B)

        participant_request = harness.receive(
            connection_id, encode_order_frame(sequence_number=1, message=client_request)
        )

        assert participant_request == ParticipantRequest(
            participant_id=B,
            received_wall_clock_ns=WALL_CLOCK_START_NS,
            request=client_request,
        ), (
            "the connection hands the request over as sent, with the participant of "
            "the session it came on and the moment its frame arrived; a status request "
            "is handed over like the others"
        )
