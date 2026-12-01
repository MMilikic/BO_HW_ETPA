"""The participant's end of one connection to the venue, and of the session it carries:
logon, numbering, frames out and frames in.

The venue's session layer seen from the other side. It frames the logon and every
request under the right number, and finds the venue's frames in the connection's bytes
and decodes them.
One `Connection` lasts as long as its socket; a reconnect makes a new one,
which learns from `LogonAccepted` where the session's numbering stands.

What does not decode is reported, never skipped. Nothing here recovers: no reconnect,
no resend, no retry. Deciding to log on again, and from where, is the participant's
own logic, not this module's.

Simplified: a real client checks that the venue's numbers arrive one after another.
Within one TCP connection they cannot skip, and this one does not look.
"""

from dataclasses import dataclass
from enum import IntEnum

from protocol.codec import (
    ProtocolError,
    ProtocolProblem,
    decode_order_frame,
    encode_order_frame,
)
from protocol.framing import FrameReader
from protocol.messages import (
    FrameRejected,
    Logon,
    LogonAccepted,
    LogonRejected,
    Logout,
    Request,
    VenueToClientMessage,
)
from protocol.types import (
    UNSEQUENCED,
    Nanos,
    ParticipantId,
    ReasonCode,
    SequenceNumber,
)


class ConnectionState(IntEnum):
    LOGGING_ON = 1
    LOGGED_ON = 2
    CLOSED = 3


@dataclass(frozen=True, kw_only=True)
class Received:
    """One message from the venue."""

    sequence_number: SequenceNumber
    message: VenueToClientMessage


@dataclass(frozen=True, kw_only=True)
class Undecodable:
    """Bytes from the venue that are not a message it may send, and why.

    `offset` is where they start in the connection's byte stream, counting from 0.
    """

    offset: int
    undecoded_bytes: bytes
    protocol_error: ProtocolError


@dataclass(frozen=True, kw_only=True)
class Ended:
    """The venue closed the connection.

    `unfinished_frame_size_in_bytes` is how much of a frame had arrived and never
    completed: 0 when the connection ended between frames.
    """

    unfinished_frame_size_in_bytes: int


ConnectionEvent = Received | Undecodable | Ended


@dataclass(frozen=True, kw_only=True)
class ConnectionStatus:
    """Where the connection stands, and the numbers it holds for the session.

    `closed_reason_code` is the venue's reason for closing it, when it gave one: a
    refused logon, or a stream it could no longer split into frames. `has_logged_out` is
    true once the Logout has been framed, and `is_stream_broken` once the venue's bytes
    have stopped splitting into frames; either can be true while still logged on. The
    numbers are None until the logon is accepted.
    `next_outbound_sequence_number` is what the `LogonAccepted` reported;
    `next_received_sequence_number` is the one the venue's next sequenced message should
    carry.
    """

    state: ConnectionState
    closed_reason_code: ReasonCode | None
    has_logged_out: bool
    is_stream_broken: bool
    next_sent_sequence_number: SequenceNumber | None
    next_outbound_sequence_number: SequenceNumber | None
    next_received_sequence_number: SequenceNumber | None
    last_heard_monotonic_ns: Nanos | None


class Connection:
    """Make it just before the logon is sent: `now_monotonic_ns` counts as the time
    the connection last sent something, until it next sends.
    """

    def __init__(
        self,
        participant_id: ParticipantId,
        *,
        now_monotonic_ns: Nanos,
    ) -> None:
        self._participant_id = participant_id
        self._frame_reader = FrameReader()
        # A copy of what the FrameReader holds, kept here so its interface stays small.
        self._unread_bytes = bytearray()
        self._unread_offset = 0
        self._is_stream_broken = False
        self._state = ConnectionState.LOGGING_ON
        self._closed_reason_code: ReasonCode | None = None
        self._logon_accepted: LogonAccepted | None = None
        self._next_sent_sequence_number: SequenceNumber | None = None
        self._next_received_sequence_number: SequenceNumber | None = None
        self._has_logged_out = False
        self._last_heard_monotonic_ns: Nanos | None = None

    def frame_logon(self) -> bytes:
        """The Logon, unsequenced."""
        logon = Logon(
            participant_id=self._participant_id,
        )
        return encode_order_frame(sequence_number=UNSEQUENCED, message=logon)

    def receive(
        self, received_bytes: bytes, now_monotonic_ns: Nanos
    ) -> list[ConnectionEvent]:
        """Everything that `received_bytes` completes, in order. `received_bytes` is
        one read of the connection.

        A frame that does not decode is an Undecodable, and the frames after it are
        read as usual. A length no frame can have is an Undecodable holding every
        byte not yet read: from there the stream cannot be split into frames, and
        nothing after it is read at all.
        """
        if received_bytes:
            self._last_heard_monotonic_ns = now_monotonic_ns
        if self._is_stream_broken:
            return []
        self._unread_bytes.extend(received_bytes)
        connection_events: list[ConnectionEvent] = []
        for frame in self._frame_reader.feed(received_bytes):
            if isinstance(frame, ProtocolError):
                connection_events.append(self._break_the_stream(frame))
            else:
                connection_events.append(self._read_frame(frame))
        return connection_events

    def get_next_sent_sequence_number(self) -> SequenceNumber:
        """The number the next request goes out under. Raises RuntimeError before the
        logon is accepted."""
        if self._next_sent_sequence_number is None:
            raise RuntimeError(
                "the next sequence number is unknown until the venue accepts the "
                "logon: it is one past the inbound_high_water the LogonAccepted reports"
            )
        return self._next_sent_sequence_number

    def frame_request(self, request: Request, now_monotonic_ns: Nanos) -> bytes:
        """The request's frame, under the next sequence number.

        Raises RuntimeError unless the connection is logged on and has not logged out,
        and ValueError for a `request_id` other than `get_next_sent_sequence_number()`:
        both are the program's bug, not the venue's business.
        """
        if self._has_logged_out:
            raise RuntimeError(
                "no request may be framed after the Logout: the venue closes the "
                "connection on a Logout and reads nothing after it"
            )
        if self._state is not ConnectionState.LOGGED_ON:
            raise RuntimeError(
                f"a request needs a connection that is logged on, and this one is "
                f"{self._state.name}"
            )
        sequence_number = self.get_next_sent_sequence_number()
        if request.request_id != sequence_number:
            raise ValueError(
                f"request_id {request.request_id} is not the next sequence number, "
                f"{sequence_number}: a request's request_id is the number it goes "
                f"out under"
            )
        self._next_sent_sequence_number = sequence_number + 1
        frame = encode_order_frame(sequence_number=sequence_number, message=request)
        return frame

    def frame_logout(self, now_monotonic_ns: Nanos) -> bytes:
        """The Logout. No request follows it."""
        self._has_logged_out = True
        return encode_order_frame(sequence_number=UNSEQUENCED, message=Logout())

    def on_connection_ended(self) -> Ended:
        """What to report once the venue has closed the connection. Its state is then
        CLOSED, keeping any reason the venue gave first."""
        self._state = ConnectionState.CLOSED
        return Ended(unfinished_frame_size_in_bytes=len(self._unread_bytes))

    def get_status(self) -> ConnectionStatus:
        next_outbound_sequence_number = None
        if self._logon_accepted is not None:
            next_outbound_sequence_number = (
                self._logon_accepted.next_outbound_sequence_number
            )
        return ConnectionStatus(
            state=self._state,
            closed_reason_code=self._closed_reason_code,
            has_logged_out=self._has_logged_out,
            is_stream_broken=self._is_stream_broken,
            next_sent_sequence_number=self._next_sent_sequence_number,
            next_outbound_sequence_number=next_outbound_sequence_number,
            next_received_sequence_number=self._next_received_sequence_number,
            last_heard_monotonic_ns=self._last_heard_monotonic_ns,
        )

    def _read_frame(self, frame: bytes) -> Received | Undecodable:
        offset = self._unread_offset
        del self._unread_bytes[: len(frame)]
        self._unread_offset += len(frame)
        decoded_frame = decode_order_frame(frame)
        if isinstance(decoded_frame, ProtocolError):
            return Undecodable(
                offset=offset,
                undecoded_bytes=frame,
                protocol_error=decoded_frame,
            )
        header, message = decoded_frame
        if not isinstance(message, VenueToClientMessage):
            protocol_error = ProtocolError(
                message_type=header.message_type,
                problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
            )
            return Undecodable(
                offset=offset,
                undecoded_bytes=frame,
                protocol_error=protocol_error,
            )
        received = Received(
            sequence_number=header.sequence_number,
            message=message,
        )
        self._record_received(header.sequence_number, message)
        return received

    def _break_the_stream(self, protocol_error: ProtocolError) -> Undecodable:
        undecodable = Undecodable(
            offset=self._unread_offset,
            undecoded_bytes=bytes(self._unread_bytes),
            protocol_error=protocol_error,
        )
        self._is_stream_broken = True
        self._unread_offset += len(self._unread_bytes)
        self._unread_bytes.clear()
        return undecodable

    def _record_received(
        self, sequence_number: SequenceNumber, message: VenueToClientMessage
    ) -> None:
        if isinstance(message, LogonAccepted):
            self._state = ConnectionState.LOGGED_ON
            self._logon_accepted = message
            self._next_received_sequence_number = message.next_outbound_sequence_number
            self._next_sent_sequence_number = 1
        elif isinstance(message, LogonRejected):
            self._close(message.reason_code)
        elif (
            isinstance(message, FrameRejected)
            and message.reason_code is ReasonCode.MALFORMED_FRAME
        ):
            self._close(message.reason_code)
        elif sequence_number != UNSEQUENCED:
            self._next_received_sequence_number = sequence_number + 1

    def _close(self, reason_code: ReasonCode) -> None:
        self._state = ConnectionState.CLOSED
        self._closed_reason_code = reason_code
