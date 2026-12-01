"""transport.py: bytes in and out over real sockets on this machine.

The order-entry tests use TCP on 127.0.0.1, which works everywhere. The two feed
delivery tests need real multicast, and are skipped without it.
"""

import socket
import time
from collections.abc import Callable

from exchange.gateway.transport import (
    LINGER_MS,
    Closed,
    Connected,
    ConnectionId,
    Received,
    TcpTransport,
    TransportEvent,
)
from helpers.clock import FakeClock
from helpers.configs import CONFIG

# Long enough for bytes, or a reset, to cross this machine's loopback.
SETTLE_SECONDS = 0.1
GIVE_UP_SECONDS = 5.0
ONE_MILLISECOND_NS = 1_000_000


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_send:
    def test_an_outbound_buffer_overflow_disconnects_rather_than_growing(self) -> None:
        transport = start_transport(max_outbound_bytes_per_connection=100)
        client, connection_id = connect(transport)

        transport.send(connection_id, bytes(100))
        transport_events_at_the_bound = transport.poll(timeout_ms=0)
        transport.send(connection_id, bytes(1))
        transport_events_past_the_bound = transport.poll(timeout_ms=0)

        assert (transport_events_at_the_bound, transport_events_past_the_bound) == (
            [],
            [Closed(connection_id=connection_id)],
        ), (
            "100 bytes fit a bound of 100; one more and the venue cuts the connection "
            "off rather than hold more for a participant that is not reading"
        )
        assert read_until_closed(client) == b"", (
            "an overflowing queue is dropped, not written: the participant recovers "
            "what it missed by replay_from"
        )


class Test_flush:
    def test_a_short_write_leaves_the_rest_queued_for_the_next_flush(self) -> None:
        transport = start_transport(max_outbound_bytes_per_connection=64_000_000)
        client, connection_id = connect(transport, receive_buffer_size_in_bytes=4_096)
        payload_of_16_mebibytes = bytes(range(256)) * 65_536

        transport.send(connection_id, payload_of_16_mebibytes)
        transport.flush()
        received_bytes_after_one_flush = read_until_quiet(client)
        all_received_bytes = received_bytes_after_one_flush
        round_count_without_progress = 0
        while (
            len(all_received_bytes) < len(payload_of_16_mebibytes)
            and round_count_without_progress < 3
        ):
            transport.flush()
            received_bytes_this_round = read_until_quiet(client)
            if received_bytes_this_round:
                round_count_without_progress = 0
            else:
                round_count_without_progress += 1
            all_received_bytes += received_bytes_this_round

        assert len(received_bytes_after_one_flush) < len(payload_of_16_mebibytes), (
            "one flush wrote all 16 MiB, so this test never saw a short write; it "
            "needs a payload larger than the kernel's buffers"
        )
        assert all_received_bytes == payload_of_16_mebibytes, (
            f"the client received {len(all_received_bytes)} of "
            f"{len(payload_of_16_mebibytes)} bytes, or received them changed: what a "
            "short write leaves must stay queued and go out, in order, at the next "
            "flushes"
        )


class Test_poll:
    def test_a_partial_read_reports_only_the_bytes_that_arrived(self) -> None:
        transport = start_transport()
        client, connection_id = connect(transport)

        part_of_a_logon = b"\x0e\x00\x01\x00\x00"
        client.sendall(part_of_a_logon)
        transport_events = poll_until(
            transport, lambda event: isinstance(event, Received)
        )

        assert transport_events == [
            Received(connection_id=connection_id, received_bytes=part_of_a_logon)
        ], (
            "the transport reports bytes as they arrive; waiting for a whole frame is "
            "framing's job, not the transport's"
        )

    def test_a_connection_that_the_venue_closes_is_reported_closed_at_the_next_poll(
        self,
    ) -> None:
        transport = start_transport()
        _, connection_id = connect(transport)

        transport.close(connection_id)
        transport_events_at_the_next_poll = transport.poll(timeout_ms=0)
        transport_events_at_the_one_after = transport.poll(timeout_ms=0)

        assert (
            transport_events_at_the_next_poll,
            transport_events_at_the_one_after,
        ) == (
            [Closed(connection_id=connection_id)],
            [],
        ), (
            "every end of a connection reaches the loop as a Closed, once, including "
            "one the venue made, so the loop handles them all in one place"
        )

    def test_a_connection_that_the_client_closes_is_reported_closed(self) -> None:
        transport = start_transport()
        client, connection_id = connect(transport)

        client.close()
        transport_events = poll_until(
            transport, lambda event: isinstance(event, Closed)
        )

        assert transport_events == [Closed(connection_id=connection_id)], (
            "a client's end of the connection reaches the loop as a Closed, as the "
            "venue's own does"
        )


class Test_close:
    def test_the_venues_last_message_survives_a_client_still_sending(self) -> None:
        transport = start_transport()
        client, connection_id = connect(transport)
        client.sendall(b"bytes the venue never reads")
        time.sleep(SETTLE_SECONDS)

        last_message = b"why the venue hung up"
        transport.send(connection_id, last_message)
        transport.close(connection_id)
        try:
            all_received_bytes = read_until_closed(client)
        except ConnectionResetError:
            all_received_bytes = b"(the connection was reset)"

        assert all_received_bytes == last_message, (
            f"the client received {all_received_bytes!r}; it must receive the venue's "
            "last message and then end-of-stream. A reset, which closing a socket "
            "with unread input causes, can destroy what the client has not read yet"
        )

    def test_the_venues_last_message_arrives_behind_a_backlog(self) -> None:
        clock = FakeClock()
        transport = start_transport(
            max_outbound_bytes_per_connection=64_000_000,
            monotonic_ns=clock.monotonic_ns,
        )
        client, connection_id = connect(transport, receive_buffer_size_in_bytes=4_096)
        backlog_of_4_mebibytes = bytes(range(256)) * 16_384
        last_message = b"why the venue hung up"

        transport.send(connection_id, backlog_of_4_mebibytes)
        transport.send(connection_id, last_message)
        transport.close(connection_id)
        all_received_bytes = read_until_closed_while_the_venue_runs(client, transport)

        assert all_received_bytes == backlog_of_4_mebibytes + last_message, (
            f"the client received {len(all_received_bytes)} of "
            f"{len(backlog_of_4_mebibytes) + len(last_message)} bytes; a closed "
            "connection is still written to until its queue is empty, so the last "
            "message arrives even behind more than the kernel's buffers can hold"
        )

    def test_a_lingering_connection_is_closed_for_good_after_the_limit(self) -> None:
        clock = FakeClock()
        transport = start_transport(monotonic_ns=clock.monotonic_ns)
        client, connection_id = connect(transport)
        transport.close(connection_id)
        transport.poll(timeout_ms=0)

        was_refused_while_lingering = is_sending_refused(client)
        transport_events_while_lingering = transport.poll(timeout_ms=0)
        clock.advance(LINGER_MS * ONE_MILLISECOND_NS)
        transport_events_at_the_limit = transport.poll(timeout_ms=0)
        was_refused_after_the_limit = is_sending_refused(client)

        assert (was_refused_while_lingering, was_refused_after_the_limit) == (
            False,
            True,
        ), (
            "within the limit the venue still reads, and discards, what the client "
            "sends; after it the socket is closed, and the client's next write is "
            "refused"
        )
        assert (transport_events_while_lingering, transport_events_at_the_limit) == (
            [],
            [],
        ), (
            "a connection the venue has closed reports nothing more: what its client "
            "sends is dropped, and its Closed went out when the venue closed it"
        )


def start_transport(
    *,
    max_outbound_bytes_per_connection: int = CONFIG.max_outbound_bytes_per_connection,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
) -> TcpTransport:
    return TcpTransport(
        listen_port=0,
        max_outbound_bytes_per_connection=max_outbound_bytes_per_connection,
        monotonic_ns=monotonic_ns,
    )


def connect(
    transport: TcpTransport, *, receive_buffer_size_in_bytes: int | None = None
) -> tuple[socket.socket, ConnectionId]:
    """A client connected to the transport, and the id the transport gave it."""
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if receive_buffer_size_in_bytes is not None:
        # Before connecting: the buffer's size is what the client advertises then.
        client.setsockopt(
            socket.SOL_SOCKET, socket.SO_RCVBUF, receive_buffer_size_in_bytes
        )
    client.connect(("127.0.0.1", transport.get_listening_port()))
    transport_events = poll_until(transport, lambda event: isinstance(event, Connected))
    connected = transport_events[0]
    assert isinstance(connected, Connected)
    return client, connected.connection_id


def poll_until(
    transport: TcpTransport, is_awaited: Callable[[TransportEvent], bool]
) -> list[TransportEvent]:
    """Poll until an event `is_awaited` arrives; every event polled until then."""
    transport_events: list[TransportEvent] = []
    give_up_monotonic_seconds = time.monotonic() + GIVE_UP_SECONDS
    while time.monotonic() < give_up_monotonic_seconds:
        transport_events.extend(transport.poll(timeout_ms=100))
        if any(is_awaited(event) for event in transport_events):
            return transport_events
    raise AssertionError(
        f"waited {GIVE_UP_SECONDS} seconds and polled only {transport_events}"
    )


def read_until_quiet(client: socket.socket) -> bytes:
    """Everything the client can read until nothing more arrives for a moment."""
    client.settimeout(SETTLE_SECONDS)
    all_received_bytes = b""
    while True:
        try:
            received_bytes = client.recv(1_048_576)
        except TimeoutError:
            return all_received_bytes
        if received_bytes == b"":
            return all_received_bytes
        all_received_bytes += received_bytes


def read_until_closed(client: socket.socket) -> bytes:
    """Everything the client reads until end-of-stream. Raises on a reset."""
    client.settimeout(GIVE_UP_SECONDS)
    all_received_bytes = b""
    while True:
        received_bytes = client.recv(65_536)
        if received_bytes == b"":
            return all_received_bytes
        all_received_bytes += received_bytes


def is_sending_refused(client: socket.socket) -> bool:
    """Whether the venue's side refuses what the client sends. A closed socket answers
    the first write with a reset, so the second write is the one that fails."""
    client.sendall(b"still talking")
    time.sleep(SETTLE_SECONDS)
    try:
        client.sendall(b"still talking")
    except ConnectionError:
        return True
    return False


def read_until_closed_while_the_venue_runs(
    client: socket.socket, transport: TcpTransport
) -> bytes:
    """Everything the client reads until end-of-stream, the venue polling and
    flushing between reads as its loop does each cycle."""
    client.settimeout(SETTLE_SECONDS)
    all_received_bytes = b""
    give_up_monotonic_seconds = time.monotonic() + GIVE_UP_SECONDS
    while time.monotonic() < give_up_monotonic_seconds:
        transport.poll(timeout_ms=0)
        transport.flush()
        try:
            received_bytes = client.recv(1_048_576)
        except TimeoutError:
            continue
        if received_bytes == b"":
            return all_received_bytes
        all_received_bytes += received_bytes
    raise AssertionError(
        f"no end-of-stream after {GIVE_UP_SECONDS} seconds; received "
        f"{len(all_received_bytes)} bytes"
    )
