"""A transport without sockets, for tests that drive the session or the gateway."""

from exchange.gateway.transport import (
    Closed,
    Connected,
    ConnectionId,
    Received,
    TransportEvent,
)
from exchange.publisher.outbound_messages import FeedChannel


class FakeTransport:
    """Both transports in memory.

    The test plays the participants: it can `connect`, `receive` bytes from one,
    `disconnect`, and `stop_reading`. The gateway sees each of the first three at its
    next `poll`. What the venue sent is read back with `get_written_to`, for a
    connection, and `get_published`, for a feed channel.

    It keeps OrderEntryTransport's promises and TcpTransport's
    `max_outbound_bytes_per_connection` hang-up, and fails the test when the venue
    sends on a connection it closed.
    """

    def __init__(self, *, max_outbound_bytes_per_connection: int | None = None) -> None:
        self._max_outbound_bytes_per_connection = max_outbound_bytes_per_connection
        self._last_poll_timeout_ms: int | None = None
        self._next_connection_id: ConnectionId = 1
        self._transport_events: list[TransportEvent] = []
        self._closed_connection_ids: list[ConnectionId] = []
        self._hung_up_connection_ids: list[ConnectionId] = []
        self._disconnected_connection_ids: list[ConnectionId] = []
        self._end_reported_connection_ids: list[ConnectionId] = []
        self._stopped_reading_connection_ids: list[ConnectionId] = []
        self._unflushed_frames_by_connection_id: dict[ConnectionId, list[bytes]] = {}
        self._written_frames_by_connection_id: dict[ConnectionId, list[bytes]] = {}
        self._datagrams_by_channel: dict[FeedChannel, list[bytes]] = {
            FeedChannel.INCREMENTAL: [],
            FeedChannel.SNAPSHOT: [],
        }

    def connect(self) -> ConnectionId:
        """A participant opens a connection; returns its id."""
        connection_id = self._next_connection_id
        self._next_connection_id += 1
        self._unflushed_frames_by_connection_id[connection_id] = []
        self._written_frames_by_connection_id[connection_id] = []
        self._transport_events.append(Connected(connection_id=connection_id))
        return connection_id

    def receive(self, connection_id: ConnectionId, received_bytes: bytes) -> None:
        """Bytes arrive from the participant: a whole frame, several, or part of one."""
        if connection_id not in self._written_frames_by_connection_id:
            raise AssertionError(
                f"the test sent on connection {connection_id}, which it never connected"
            )
        if connection_id in self._disconnected_connection_ids:
            raise AssertionError(
                f"the test sent on connection {connection_id} after disconnecting it"
            )
        # A client may write until it notices the hang-up.
        if self.is_closed(connection_id):
            return
        self._transport_events.append(
            Received(connection_id=connection_id, received_bytes=received_bytes)
        )

    def disconnect(self, connection_id: ConnectionId) -> None:
        if connection_id in self._disconnected_connection_ids:
            raise AssertionError(
                f"the test disconnected connection {connection_id} twice"
            )
        self._disconnected_connection_ids.append(connection_id)
        self._report_end(connection_id)

    def stop_reading(self, connection_id: ConnectionId) -> None:
        """The participant stops reading: from then on, what the venue sends it stays
        queued, unwritten."""
        self._stopped_reading_connection_ids.append(connection_id)

    def is_closed(self, connection_id: ConnectionId) -> bool:
        """Whether the venue has closed the connection, or hung up on it."""
        return (
            connection_id in self._closed_connection_ids
            or connection_id in self._hung_up_connection_ids
        )

    def get_written_to(self, connection_id: ConnectionId) -> list[bytes]:
        """Everything the venue wrote to the connection, one entry per send."""
        return list(self._written_frames_by_connection_id[connection_id])

    def get_published(self, channel: FeedChannel) -> list[bytes]:
        return list(self._datagrams_by_channel[channel])

    def get_last_poll_timeout_ms(self) -> int:
        """How long the venue's last poll would have waited; the fake never waits."""
        assert self._last_poll_timeout_ms is not None, "the venue has not polled yet"
        return self._last_poll_timeout_ms

    def poll(self, timeout_ms: int) -> list[TransportEvent]:
        self._last_poll_timeout_ms = timeout_ms
        transport_events = self._transport_events
        self._transport_events = []
        return transport_events

    def send(self, connection_id: ConnectionId, frame: bytes) -> None:
        if (
            connection_id in self._hung_up_connection_ids
            or connection_id in self._disconnected_connection_ids
        ):
            return
        if connection_id in self._closed_connection_ids:
            raise AssertionError(
                f"the venue sent to connection {connection_id} after closing it"
            )
        unflushed_frames = self._unflushed_frames_by_connection_id[connection_id]
        if self._would_exceed_max_outbound_bytes(unflushed_frames, frame):
            unflushed_frames.clear()
            self._hung_up_connection_ids.append(connection_id)
            self._report_end(connection_id)
            return
        unflushed_frames.append(frame)

    def flush(self) -> None:
        for (
            connection_id,
            unflushed_frames,
        ) in self._unflushed_frames_by_connection_id.items():
            if connection_id in self._stopped_reading_connection_ids:
                continue
            self._written_frames_by_connection_id[connection_id].extend(
                unflushed_frames
            )
            unflushed_frames.clear()

    def close(self, connection_id: ConnectionId) -> None:
        if connection_id in self._hung_up_connection_ids:
            return
        is_participant_reading = (
            connection_id not in self._stopped_reading_connection_ids
        )
        if is_participant_reading:
            self._written_frames_by_connection_id[connection_id].extend(
                self._unflushed_frames_by_connection_id[connection_id]
            )
        self._unflushed_frames_by_connection_id[connection_id].clear()
        self._closed_connection_ids.append(connection_id)
        self._report_end(connection_id)

    def publish(self, channel: FeedChannel, datagram: bytes) -> None:
        self._datagrams_by_channel[channel].append(datagram)

    def _would_exceed_max_outbound_bytes(
        self, unflushed_frames: list[bytes], frame: bytes
    ) -> bool:
        if self._max_outbound_bytes_per_connection is None:
            return False
        queued_size_in_bytes = sum(len(queued) for queued in unflushed_frames)
        return (
            queued_size_in_bytes + len(frame) > self._max_outbound_bytes_per_connection
        )

    def _report_end(self, connection_id: ConnectionId) -> None:
        """Report the end at the next poll, unless it has been reported already."""
        if connection_id in self._end_reported_connection_ids:
            return
        self._end_reported_connection_ids.append(connection_id)
        self._transport_events.append(Closed(connection_id=connection_id))
