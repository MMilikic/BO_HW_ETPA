"""The client's end of the network: a TCP connection for order entry, and a multicast
socket for each feed channel.

The only socket code in the tools, and the venue's transport seen from the other side.
Only bytes cross this module: finding frames in them is framing's job, and reading a
frame or a datagram the codec's.

Simplified: a real participant connects over dedicated lines to a venue's address on
its own network. Here the venue runs on the same machine, in the course container. A
real feed handler is configured for each network it joins on. The feed's interface is
the container's; on a machine without that interface, the feed falls back to `lo`,
where it is not guaranteed to arrive.
"""

import socket
import struct

# At least the largest UDP datagram, which a smaller buffer would silently truncate.
_MAX_READ_BYTES = 65_536
_ANY_LOCAL_ADDRESS = "0.0.0.0"


class OrderEntrySocket:
    """The socket of one TCP connection to the venue's order-entry port, non-blocking
    once open."""

    def __init__(self, *, host: str, port: int) -> None:
        """Connects, waiting for the venue to accept. Raises OSError if it cannot be
        reached."""
        self._socket = socket.create_connection((host, port))
        self._socket.setblocking(False)
        # Nagle's algorithm holds a small write until the last is acknowledged, and the
        # venue delays its acknowledgement: one frame at a time, each awaiting a reply,
        # would stall for tens of milliseconds. The venue turns it off too.
        self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._queued_bytes = bytearray()

    def fileno(self) -> int:
        return self._socket.fileno()

    def read(self) -> bytes | None:
        """What one read gives: `b""` when nothing is waiting, and None once the venue
        has ended the connection."""
        try:
            received_bytes = self._socket.recv(_MAX_READ_BYTES)
        except BlockingIOError:
            return b""
        except ConnectionError:
            return None
        has_venue_closed = received_bytes == b""
        if has_venue_closed:
            return None
        return received_bytes

    def send(self, frame: bytes) -> None:
        """Queue `frame`; it is written at the next flush."""
        self._queued_bytes.extend(frame)

    def flush(self) -> None:
        """Write what the socket takes now; the rest stays queued for the next flush.
        Once the venue has ended the connection nothing more is written, and `read`
        is what reports the end."""
        while self._queued_bytes:
            try:
                written_size_in_bytes = self._socket.send(self._queued_bytes)
            except BlockingIOError:
                return
            except ConnectionError:
                self._queued_bytes.clear()
                return
            del self._queued_bytes[:written_size_in_bytes]

    def close(self) -> None:
        self._socket.close()


def feed_interface(
    configured_interface: str, *, fallback_interface: str = "lo"
) -> tuple[str, str | None]:
    """`configured_interface` if this machine has it, else `fallback_interface`, with
    the warning line to print (None when no fallback was needed). Raises OSError naming
    both when this machine has neither."""
    if _has_interface(configured_interface):
        return configured_interface, None
    if not _has_interface(fallback_interface):
        raise OSError(
            f"this machine has no network interface {configured_interface!r} for the "
            f"feed, nor {fallback_interface!r} to fall back on"
        )
    fallback_warning = (
        f"no {configured_interface} here, so the feed goes on {fallback_interface} "
        f"instead, which reaches this machine only. The feed may then not behave as "
        f"expected: run this program in the course container to be sure"
    )
    return fallback_interface, fallback_warning


def feed_interfaces(
    *,
    configured_incremental_interface_name: str,
    configured_snapshot_interface_name: str,
) -> tuple[str, str, list[str]]:
    """The incremental channel's interface and the snapshot channel's, each as
    `feed_interface` chooses it, and the warning lines to print: none when neither fell
    back, one when both name the same missing interface. Raises OSError as
    `feed_interface` does."""
    incremental_interface_name, incremental_warning = feed_interface(
        configured_incremental_interface_name
    )
    snapshot_interface_name, snapshot_warning = feed_interface(
        configured_snapshot_interface_name
    )
    fallback_warnings = []
    if incremental_warning is not None:
        fallback_warnings.append(incremental_warning)
    if snapshot_warning is not None and snapshot_warning != incremental_warning:
        fallback_warnings.append(snapshot_warning)
    return incremental_interface_name, snapshot_interface_name, fallback_warnings


class FeedChannelSocket:
    """One feed channel's multicast group, joined. Receive-only, non-blocking."""

    def __init__(self, *, group: str, port: int, interface: str) -> None:
        """Joins `group` on `port` through the network interface `interface`, such as
        "eth0", which `feed_interface` chooses. Two listeners on one machine can join
        the same channel. Raises OSError for an interface this machine does not have."""
        try:
            interface_index = socket.if_nametoindex(interface)
        except OSError as error:
            raise OSError(
                f"this machine has no network interface {interface!r} for the feed; "
                f"the venue runs in the course container, where it is 'eth0'"
            ) from error
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Several listeners on one machine, the same feed fanned out to each, all bind
        # this port. Without this the second listener would be refused it.
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Bound to the group, not to any address: on Linux a socket bound to a port
        # hears every group on it that anything on this machine has joined.
        self._socket.bind((group, port))
        self._socket.setsockopt(
            socket.IPPROTO_IP,
            socket.IP_ADD_MEMBERSHIP,
            encode_membership_request(group=group, interface_index=interface_index),
        )
        self._socket.setblocking(False)

    def fileno(self) -> int:
        return self._socket.fileno()

    def receive(self) -> list[bytes]:
        """Every datagram waiting, oldest first; none when nothing is waiting."""
        datagrams: list[bytes] = []
        while True:
            try:
                datagram = self._socket.recv(_MAX_READ_BYTES)
            except BlockingIOError:
                return datagrams
            datagrams.append(datagram)

    def close(self) -> None:
        self._socket.close()


def encode_membership_request(*, group: str, interface_index: int) -> bytes:
    """The request to join `group` on one network interface: Linux's `struct ip_mreqn`.

    The interface is named by its index, and the local address is left as any. If the
    kernel chose the interface instead, a listener could join on one interface while
    the feed arrives on another, and hear nothing, with no error anywhere.
    """
    return struct.pack(
        "@4s4si",
        socket.inet_aton(group),
        socket.inet_aton(_ANY_LOCAL_ADDRESS),
        interface_index,
    )


def _has_interface(interface: str) -> bool:
    try:
        socket.if_nametoindex(interface)
    except OSError:
        return False
    return True
