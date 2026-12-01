"""Connections and their sessions on a fake transport and clock, driven as the loop
drives them."""

from exchange.config import Config, make_gateway_config
from exchange.gateway.connection import (
    Connection,
    ParticipantDisconnect,
    ParticipantRequest,
)
from exchange.gateway.session import make_sessions
from exchange.gateway.timing import NullStopwatch
from exchange.gateway.transport import ConnectionId
from helpers.clock import FakeClock
from helpers.configs import CONFIG
from helpers.frames import decode_numbered_messages, logon_frame
from helpers.transport import FakeTransport
from protocol.messages import ClientToVenueMessage, VenueToClientMessage
from protocol.types import ParticipantId


class SessionHarness:
    """Every participant's session, in `sessions_by_participant_id`, and a connection
    for each `connect`, on the harness's own `transport` and `clock`.

    Each frame a test sends is one read, stamped with both clocks' current time and
    processed at once, as the loop would in one cycle. Once the venue has closed the
    connection, `receive` returns None, and the end that the venue queued is left for
    `on_connection_closed` to process.
    """

    def __init__(self, config: Config = CONFIG) -> None:
        gateway_config = make_gateway_config(config)
        self.clock = FakeClock()
        self.transport = FakeTransport()
        self.sessions_by_participant_id = make_sessions(gateway_config)
        self._connections_by_connection_id: dict[ConnectionId, Connection] = {}

    def connect(self) -> ConnectionId:
        connection_id = self.transport.connect()
        self._connections_by_connection_id[connection_id] = Connection(
            connection_id,
            transport=self.transport,
            sessions_by_participant_id=self.sessions_by_participant_id,
            wall_clock_ns=self.clock.wall_clock_ns,
            monotonic_ns=self.clock.monotonic_ns,
        )
        return connection_id

    def receive(
        self, connection_id: ConnectionId, frame: bytes
    ) -> ParticipantRequest | ParticipantDisconnect | None:
        connection = self._connections_by_connection_id[connection_id]
        was_closed_before_this_frame = self.transport.is_closed(connection_id)
        connection.enqueue_bytes(
            frame,
            received_wall_clock_ns=self.clock.wall_clock_ns(),
            received_monotonic_ns=self.clock.monotonic_ns(),
        )
        if was_closed_before_this_frame:
            return None
        return self._process_next(connection_id)

    def receive_in_one_read(
        self, connection_id: ConnectionId, received_bytes: bytes
    ) -> list[ParticipantRequest | ParticipantDisconnect | None]:
        """Receive `received_bytes`, several frames, as one read. Returns the result of
        each item queued, in order, including the end that the venue queues when it
        closes the connection."""
        connection = self._connections_by_connection_id[connection_id]
        connection.enqueue_bytes(
            received_bytes,
            received_wall_clock_ns=self.clock.wall_clock_ns(),
            received_monotonic_ns=self.clock.monotonic_ns(),
        )
        requests_or_disconnects: list[
            ParticipantRequest | ParticipantDisconnect | None
        ] = []
        while connection.has_queued_input():
            requests_or_disconnects.append(connection.process_next(NullStopwatch()))
        return requests_or_disconnects

    def log_on(
        self,
        participant_id: ParticipantId,
    ) -> ConnectionId:
        """A new connection that has sent a Logon, accepted or not; returns its id."""
        connection_id = self.connect()
        self.receive(
            connection_id,
            logon_frame(
                participant_id,
            ),
        )
        return connection_id

    def on_connection_closed(
        self, connection_id: ConnectionId
    ) -> ParticipantDisconnect | None:
        """The connection's end, queued and processed as the loop would; None if no
        participant had logged on."""
        connection = self._connections_by_connection_id[connection_id]
        connection.enqueue_connection_end(
            closed_wall_clock_ns=self.clock.wall_clock_ns(),
            closed_monotonic_ns=self.clock.monotonic_ns(),
        )
        request_or_disconnect = self._process_next(connection_id)
        assert not isinstance(request_or_disconnect, ParticipantRequest), (
            "a connection's end is never a request"
        )
        return request_or_disconnect

    def get_numbered_messages_to(
        self, connection_id: ConnectionId
    ) -> list[tuple[int, ClientToVenueMessage | VenueToClientMessage]]:
        """Everything the venue has written to the connection, each message with its
        session sequence number (0 for a session message), after a flush."""
        self.transport.flush()
        return decode_numbered_messages(self.transport.get_written_to(connection_id))

    def _process_next(
        self, connection_id: ConnectionId
    ) -> ParticipantRequest | ParticipantDisconnect | None:
        """The connection's next item, processed. Raises unless the call queued
        exactly one item, besides the end the venue queues on closing."""
        connection = self._connections_by_connection_id[connection_id]
        assert connection.has_queued_input(), (
            "the call queued nothing: an incomplete frame?"
        )
        request_or_disconnect = connection.process_next(NullStopwatch())
        assert not connection.has_queued_input() or self.transport.is_closed(
            connection_id
        ), "the call queued more than one item"
        return request_or_disconnect
