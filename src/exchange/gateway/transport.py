"""The seam between the gateway and the network: bytes in, bytes out.

Order entry is TCP: one connection per participant, a byte stream each way, delivered
in order or not at all. So this file is about TCP: a queue per connection, short
writes, a reader too slow, a careful close.

The transport owns waiting. A cycle of the loop begins with `poll`, which waits up to
the given time for something to happen on the network and reports what did, so the
loop itself never sees a socket. Only bytes cross this seam: finding frames in them
is framing's job, and reading a frame the codec's.

Simplified: the order-entry port listens on this machine only, because the clients run
beside the venue in one container; a real gateway listens on its members' network,
usually behind dedicated lines.
And a client that closes its sending side is taken to have ended the connection.
"""

import selectors
import socket
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from protocol.types import Nanos

ConnectionId = int

# How long a connection the venue has closed is still written to and read from, at
# most.
LINGER_MS = 1_000

_LISTEN_ADDRESS = "127.0.0.1"
# So one connection's flood cannot make a cycle unbounded.
_MAX_READ_BYTES = 65_536
_ONE_MILLISECOND_NS = 1_000_000
_ONE_SECOND_MS = 1_000


@dataclass(frozen=True, kw_only=True)
class Connected:
    connection_id: ConnectionId


@dataclass(frozen=True, kw_only=True)
class Received:
    connection_id: ConnectionId
    received_bytes: bytes


@dataclass(frozen=True, kw_only=True)
class Closed:
    connection_id: ConnectionId


TransportEvent = Connected | Received | Closed


class OrderEntryTransport(Protocol):
    def poll(self, timeout_ms: int) -> list[TransportEvent]:
        """What happened since the last poll, waiting up to `timeout_ms` for it."""
        ...

    def send(self, connection_id: ConnectionId, frame: bytes) -> None:
        """Queue `frame` for the connection; it is written at the next flush."""
        ...

    def flush(self) -> None:
        """Write what each connection will take now; the rest stays queued for the
        next flush."""
        ...

    def close(self, connection_id: ConnectionId) -> None:
        """Write what is still queued for the connection, then end it. What has not
        been written within LINGER_MS is dropped, and nothing more received from it is
        reported.

        A Closed for it follows at the next poll, as for any other end of a
        connection.
        """
        ...


class _TcpConnection:
    def __init__(self, connected_socket: socket.socket) -> None:
        self.socket = connected_socket
        self.queued_bytes = bytearray()
        self.closing_until_monotonic_ns: Nanos | None = None
        self.has_sending_side_ended = False

    def is_closing(self) -> bool:
        return self.closing_until_monotonic_ns is not None


class TcpTransport:
    """Order entry over TCP: non-blocking sockets behind one selector.

    `listen_port=0` listens on any free port, and `get_listening_port()` says which.
    """

    def __init__(
        self,
        *,
        listen_port: int,
        max_outbound_bytes_per_connection: int,
        monotonic_ns: Callable[[], Nanos],
    ) -> None:
        self._max_outbound_bytes_per_connection = max_outbound_bytes_per_connection
        self._monotonic_ns = monotonic_ns
        self._selector = selectors.DefaultSelector()
        self._listening_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listening_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listening_socket.bind((_LISTEN_ADDRESS, listen_port))
        self._listening_socket.listen()
        self._listening_socket.setblocking(False)
        self._selector.register(self._listening_socket, selectors.EVENT_READ)
        self._next_connection_id: ConnectionId = 1
        self._connections_by_connection_id: dict[ConnectionId, _TcpConnection] = {}
        self._connection_ids_closed_since_last_poll: list[ConnectionId] = []

    def get_listening_port(self) -> int:
        port: int = self._listening_socket.getsockname()[1]
        return port

    def poll(self, timeout_ms: int) -> list[TransportEvent]:
        """Does not wait when an end is already waiting to be reported. Each readable
        connection is read once."""
        if self._connection_ids_closed_since_last_poll:
            timeout_ms = 0
        timeout_seconds = timeout_ms / _ONE_SECOND_MS
        transport_events: list[TransportEvent] = []
        for key, _ in self._selector.select(timeout_seconds):
            ready_socket = key.fileobj
            assert isinstance(ready_socket, socket.socket)
            if ready_socket is self._listening_socket:
                transport_events.extend(self._accept_every_waiting_connection())
            else:
                transport_events.extend(self._read(key.data))
        self._end_closing_connections_whose_time_ran_out()
        for connection_id in self._connection_ids_closed_since_last_poll:
            transport_events.append(Closed(connection_id=connection_id))
        self._connection_ids_closed_since_last_poll = []
        return transport_events

    def send(self, connection_id: ConnectionId, frame: bytes) -> None:
        """If `frame` would take what is queued for the connection past
        `max_outbound_bytes_per_connection`, the connection is closed and what was
        queued is dropped. Bytes for a connection already closed are dropped: its
        Closed, at the next poll, is the report.
        """
        connection = self._connections_by_connection_id.get(connection_id)
        if connection is None or connection.is_closing():
            return
        if (
            len(connection.queued_bytes) + len(frame)
            > self._max_outbound_bytes_per_connection
        ):
            # This participant is not reading. Unlike close, drop the queue rather
            # than write it: writing waits on the very participant being cut off,
            # and its session has stored what it missed.
            self._end(connection_id)
            return
        connection.queued_bytes.extend(frame)

    def flush(self) -> None:
        for connection_id in list(self._connections_by_connection_id):
            self._write_what_the_socket_takes(connection_id)

    def close(self, connection_id: ConnectionId) -> None:
        connection = self._connections_by_connection_id.get(connection_id)
        if connection is None or connection.is_closing():
            return
        # Closing a socket with unread input makes the kernel reset the connection,
        # and a reset can destroy the message saying why the venue hung up. So the
        # connection lingers: each flush writes what is still queued, the sending
        # side ends once the queue is empty, and what the client sends is read and
        # dropped, until the client closes or LINGER_MS passes.
        linger_ns = LINGER_MS * _ONE_MILLISECOND_NS
        connection.closing_until_monotonic_ns = self._monotonic_ns() + linger_ns
        self._connection_ids_closed_since_last_poll.append(connection_id)
        self._write_what_the_socket_takes(connection_id)

    def _accept_every_waiting_connection(self) -> list[TransportEvent]:
        transport_events: list[TransportEvent] = []
        while True:
            try:
                connected_socket, _ = self._listening_socket.accept()
            except BlockingIOError:
                return transport_events
            connected_socket.setblocking(False)
            # Nagle's algorithm holds a small write until the last is acknowledged,
            # and the client delays its acknowledgement. So frames sent one at a time,
            # each awaiting a reply, stall for tens of milliseconds.
            connected_socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            connection_id = self._next_connection_id
            self._next_connection_id += 1
            self._connections_by_connection_id[connection_id] = _TcpConnection(
                connected_socket
            )
            self._selector.register(
                connected_socket, selectors.EVENT_READ, data=connection_id
            )
            transport_events.append(Connected(connection_id=connection_id))

    def _read(self, connection_id: ConnectionId) -> list[TransportEvent]:
        connection = self._connections_by_connection_id[connection_id]
        try:
            received_bytes = connection.socket.recv(_MAX_READ_BYTES)
        except BlockingIOError:
            return []
        except OSError:
            self._end(connection_id)
            return []
        has_client_closed = received_bytes == b""
        if has_client_closed:
            self._end(connection_id)
            return []
        if connection.is_closing():
            return []
        return [Received(connection_id=connection_id, received_bytes=received_bytes)]

    def _write_what_the_socket_takes(self, connection_id: ConnectionId) -> None:
        connection = self._connections_by_connection_id[connection_id]
        chunk_size = 65_536
        while connection.queued_bytes:
            chunk = memoryview(connection.queued_bytes)[:chunk_size]
            chunk_len = len(chunk)
            try:
                written_size_in_bytes = connection.socket.send(chunk)
            except BlockingIOError:
                return
            except OSError:
                self._end(connection_id)
                return
            finally:
                chunk.release()
            if written_size_in_bytes == 0:
                return
            del connection.queued_bytes[:written_size_in_bytes]
            if written_size_in_bytes < chunk_len:
                return
        if connection.is_closing() and not connection.has_sending_side_ended:
            try:
                connection.socket.shutdown(socket.SHUT_WR)
            except OSError:
                self._end(connection_id)
                return
            connection.has_sending_side_ended = True

    def _end(self, connection_id: ConnectionId) -> None:
        """Close the socket. A connection the venue was closing has had its Closed
        reported already."""
        connection = self._connections_by_connection_id.pop(connection_id)
        self._selector.unregister(connection.socket)
        connection.socket.close()
        if not connection.is_closing():
            self._connection_ids_closed_since_last_poll.append(connection_id)

    def _end_closing_connections_whose_time_ran_out(self) -> None:
        now_monotonic_ns = self._monotonic_ns()
        for connection_id, connection in list(
            self._connections_by_connection_id.items()
        ):
            closing_until_monotonic_ns = connection.closing_until_monotonic_ns
            if (
                closing_until_monotonic_ns is not None
                and now_monotonic_ns >= closing_until_monotonic_ns
            ):
                self._end(connection_id)
