"""The connection: what arrives on one TCP link, and everything sent back on it.

A connection reads what arrives on it. It refuses garbage with a FrameRejected, sent on
this link and on no other. Once the participant has logged on, the connection holds
its session (`session.py`).

Simplified: a logon identifies a participant, it does not authenticate one.
"""

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import assert_never

from exchange.gateway.session import Session
from exchange.gateway.timing import NullStopwatch, Stopwatch
from exchange.gateway.transport import ConnectionId, OrderEntryTransport
from protocol import messages
from protocol.codec import (
    HEADER_SIZE_IN_BYTES,
    ProtocolError,
    ProtocolProblem,
    decode_order_frame,
    decode_order_header,
    encode_order_frame,
)
from protocol.framing import FrameReader
from protocol.types import (
    NO_REQUEST_ID,
    UNSEQUENCED,
    Nanos,
    ParticipantId,
    ReasonCode,
    SequenceNumber,
)

_BROKEN_STREAM_SEQUENCE_NUMBER = 0
# Every type has one size, so after any of these the venue cannot tell where the next
# frame starts.
_PROBLEMS_THAT_BREAK_THE_STREAM = (
    ProtocolProblem.UNKNOWN_MESSAGE_TYPE,
    ProtocolProblem.WRONG_BODY_LENGTH,
    ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
)


@dataclass(frozen=True, kw_only=True)
class ParticipantRequest:
    """A participant's request as the connection admitted it, past its checks. It
    carries the participant of the session it came on, and when its frame arrived.
    """

    participant_id: ParticipantId
    received_wall_clock_ns: Nanos
    request: messages.Request


@dataclass(frozen=True, kw_only=True)
class ParticipantDisconnect:
    """The end of a logged-on connection, however it came about, as the connection
    processed it.
    """

    participant_id: ParticipantId
    closed_wall_clock_ns: Nanos


@dataclass(frozen=True, kw_only=True)
class _ReceivedFrame:
    """One whole frame, header included, as framing cut it, and when the read that
    brought it arrived, by both clocks."""

    frame: bytes
    received_wall_clock_ns: Nanos
    received_monotonic_ns: Nanos


@dataclass(frozen=True, kw_only=True)
class _BrokenStream:
    """Where the bytes stopped splitting into frames: a length no frame can have."""

    received_monotonic_ns: Nanos


@dataclass(frozen=True, kw_only=True)
class _ConnectionEnd:
    """The end of the connection, and when the venue learned of it by both clocks."""

    closed_wall_clock_ns: Nanos
    closed_monotonic_ns: Nanos


_InboundItem = _ReceivedFrame | _BrokenStream | _ConnectionEnd


class Connection:
    """One TCP link, from the moment it opens to its end.

    Its refusals and its logon are decided here, and everything the participant
    receives goes out through `write`.
    What arrives waits in the connection's own queue, behind what arrived before it,
    until the loop asks for the next item.
    """

    def __init__(
        self,
        connection_id: ConnectionId,
        *,
        transport: OrderEntryTransport,
        sessions_by_participant_id: Mapping[ParticipantId, Session],
        wall_clock_ns: Callable[[], Nanos],
        monotonic_ns: Callable[[], Nanos],
    ) -> None:
        self._connection_id = connection_id
        self._transport = transport
        self._sessions_by_participant_id = sessions_by_participant_id
        self._wall_clock_ns = wall_clock_ns
        self._monotonic_ns = monotonic_ns
        self._frame_reader = FrameReader()
        self._inbound_queue: deque[_InboundItem] = deque()
        self._session: Session | None = None
        self._was_closed_by_the_venue = False
        self._has_ended = False

    def enqueue_bytes(
        self,
        received_bytes: bytes,
        *,
        received_wall_clock_ns: Nanos,
        received_monotonic_ns: Nanos,
    ) -> None:
        """Queue each frame that `received_bytes` completes, stamped with when the read
        arrived. Bytes that arrive after the venue closed the connection are dropped.

        A length no frame can have queues a broken stream behind the frames read
        before it, so those are processed first.
        """
        if self._was_closed_by_the_venue:
            return
        for frame in self._frame_reader.feed(received_bytes):
            if isinstance(frame, ProtocolError):
                self._inbound_queue.append(
                    _BrokenStream(received_monotonic_ns=received_monotonic_ns)
                )
            else:
                self._inbound_queue.append(
                    _ReceivedFrame(
                        frame=frame,
                        received_wall_clock_ns=received_wall_clock_ns,
                        received_monotonic_ns=received_monotonic_ns,
                    )
                )

    def enqueue_connection_end(
        self, *, closed_wall_clock_ns: Nanos, closed_monotonic_ns: Nanos
    ) -> None:
        """Queue the end of the connection, whoever ended it, behind what was read
        before it and is still queued.

        Until the end has been processed, the connection's session stays bound to it,
        so everything from this connection, its end included, comes before anything
        from the next. An end after the first does nothing.
        """
        self._inbound_queue.append(
            _ConnectionEnd(
                closed_wall_clock_ns=closed_wall_clock_ns,
                closed_monotonic_ns=closed_monotonic_ns,
            )
        )

    def has_queued_input(self) -> bool:
        return bool(self._inbound_queue)

    def has_ended(self) -> bool:
        """Whether the connection's end has been processed. Once it has, the connection
        can be dropped with anything still queued."""
        return self._has_ended

    def process_next(
        self, stopwatch: Stopwatch | NullStopwatch
    ) -> ParticipantRequest | ParticipantDisconnect | None:
        """What the next queued item hands the loop: a request, a participant's
        disconnect, or None. The queue must not be empty."""
        inbound_item = self._inbound_queue.popleft()
        request_or_disconnect: ParticipantRequest | ParticipantDisconnect | None
        if isinstance(inbound_item, _ReceivedFrame):
            stopwatch.record_dequeued(inbound_item.received_monotonic_ns)
            request_or_disconnect = self._process_frame(inbound_item)
        elif isinstance(inbound_item, _BrokenStream):
            stopwatch.record_dequeued(inbound_item.received_monotonic_ns)
            self._process_broken_stream()
            request_or_disconnect = None
        elif isinstance(inbound_item, _ConnectionEnd):
            stopwatch.record_dequeued(inbound_item.closed_monotonic_ns)
            request_or_disconnect = self._process_connection_end(inbound_item)
        else:
            assert_never(inbound_item)
        stopwatch.record_decoded()
        return request_or_disconnect

    def write(self, frame: bytes) -> None:
        """Send `frame`, unless the venue has closed the connection."""
        if self._was_closed_by_the_venue:
            return
        self._transport.send(self._connection_id, frame)

    def close(self) -> None:
        """End the connection. What the venue has already sent it is still written
        out; nothing more is sent, and its frames not yet processed are dropped. The
        end is queued at once, in place of any end already queued, and processed
        next."""
        self._transport.close(self._connection_id)
        self._was_closed_by_the_venue = True
        self._inbound_queue.clear()
        self.enqueue_connection_end(
            closed_wall_clock_ns=self._wall_clock_ns(),
            closed_monotonic_ns=self._monotonic_ns(),
        )

    def _process_frame(
        self, received_frame: _ReceivedFrame
    ) -> ParticipantRequest | None:
        """Process one whole frame: return the request it carries if the connection
        admits one, else None. Before the logon, anything but a Logon is refused with
        NOT_LOGGED_ON; a Logout closes the connection.
        """
        sequence_number_and_message = self._decode_or_refuse(received_frame)
        if sequence_number_and_message is None:
            return None
        sequence_number, message = sequence_number_and_message
        if isinstance(message, messages.Logon):
            self._process_logon(message)
            return None
        if self._session is None:
            self._refuse(ReasonCode.NOT_LOGGED_ON, sequence_number)
            return None
        if isinstance(message, messages.Logout):
            self.close()
            return None
        return self._process_request(
            self._session, sequence_number, message, received_frame
        )

    def _process_broken_stream(self) -> None:
        self._refuse(ReasonCode.MALFORMED_FRAME, _BROKEN_STREAM_SEQUENCE_NUMBER)
        self.close()

    def _process_connection_end(
        self, connection_end: _ConnectionEnd
    ) -> ParticipantDisconnect | None:
        self._has_ended = True
        session = self._session
        if session is None:
            return None
        self._session = None
        session.detach_from_connection()
        return ParticipantDisconnect(
            participant_id=session.participant_id,
            closed_wall_clock_ns=connection_end.closed_wall_clock_ns,
        )

    def _decode_or_refuse(
        self, received_frame: _ReceivedFrame
    ) -> tuple[SequenceNumber, messages.ClientToVenueMessage] | None:
        """The frame's sequence number and message.

        None if the venue cannot read the frame, or if its message is one only the
        venue sends. Either is refused with a FrameRejected first.
        """
        header = decode_order_header(received_frame.frame[:HEADER_SIZE_IN_BYTES])
        header_and_message_or_error = decode_order_frame(received_frame.frame)
        if isinstance(header_and_message_or_error, ProtocolError):
            self._refuse_undecodable(
                header_and_message_or_error, header.sequence_number
            )
            return None
        _, message = header_and_message_or_error
        if not isinstance(message, messages.ClientToVenueMessage):
            self._refuse(ReasonCode.PROTOCOL_VIOLATION, header.sequence_number)
            return None
        return header.sequence_number, message

    def _process_logon(self, logon: messages.Logon) -> None:
        """Log the connection on as the participant that `logon` names, or refuse it.

        If `_find_session_for_logon` gives a reason, the participant gets a
        LogonRejected with it and the connection closes.
        Otherwise the connection takes the session and the participant gets its
        LogonAccepted, unsequenced.
        """
        session_or_reason_code = self._find_session_for_logon(logon)
        if isinstance(session_or_reason_code, ReasonCode):
            self._refuse_logon(logon, session_or_reason_code)
            return
        session = session_or_reason_code
        self._session = session
        session.attach_to_connection(self)
        self._send_session_message(session.make_logon_accepted())

    def _find_session_for_logon(self, logon: messages.Logon) -> Session | ReasonCode:
        """The session the logon names, or why this connection cannot have it: one
        connection carries one session, and one session one connection."""
        if self._session is not None:
            return ReasonCode.ALREADY_LOGGED_ON
        session = self._sessions_by_participant_id.get(logon.participant_id)
        if session is None:
            return ReasonCode.UNKNOWN_PARTICIPANT
        if session.is_bound():
            return ReasonCode.ALREADY_LOGGED_ON
        return session

    def _process_request(
        self,
        session: Session,
        sequence_number: SequenceNumber,
        request: messages.Request,
        received_frame: _ReceivedFrame,
    ) -> ParticipantRequest | None:
        """The request on a logged-on connection, as admitted, or None if it is
        refused.
        """
        if sequence_number == UNSEQUENCED:
            # A request numbered as a session message is at or below any high-water
            # mark. If it were dropped as a resend, it would vanish without a reply.
            self._refuse(ReasonCode.PROTOCOL_VIOLATION, sequence_number)
            return None
        if request.request_id == NO_REQUEST_ID:
            # A RequestRejected would carry the 0 back and read as venue-initiated; the
            # frame's sequence number names the request instead.
            self._refuse(ReasonCode.INVALID_REQUEST_ID, sequence_number)
            return None
        return ParticipantRequest(
            participant_id=session.participant_id,
            received_wall_clock_ns=received_frame.received_wall_clock_ns,
            request=request,
        )

    def _refuse_undecodable(
        self,
        protocol_error: ProtocolError,
        offending_sequence_number: SequenceNumber,
    ) -> None:
        """Refuse the frame with a FrameRejected naming `offending_sequence_number`,
        and close the connection if the problem is one of
        `_PROBLEMS_THAT_BREAK_THE_STREAM`."""
        if protocol_error.problem in _PROBLEMS_THAT_BREAK_THE_STREAM:
            self._refuse(ReasonCode.MALFORMED_FRAME, offending_sequence_number)
            self.close()
        else:
            self._refuse(ReasonCode.PROTOCOL_VIOLATION, offending_sequence_number)

    def _send_session_message(
        self, message: messages.VenueToClientSessionMessage
    ) -> None:
        frame = encode_order_frame(sequence_number=UNSEQUENCED, message=message)
        self.write(frame)

    def _refuse(
        self, reason_code: ReasonCode, offending_sequence_number: SequenceNumber
    ) -> None:
        frame_rejected = messages.FrameRejected(
            reason_code=reason_code,
            offending_sequence_number=offending_sequence_number,
        )
        self._send_session_message(frame_rejected)

    def _refuse_logon(self, logon: messages.Logon, reason_code: ReasonCode) -> None:
        logon_rejected = messages.LogonRejected(
            reason_code=reason_code,
        )
        self._send_session_message(logon_rejected)
        self.close()
