"""The client's end of the network: a TCP connection for order entry.

The only socket code in the tools, and the venue's transport seen from the other side.
Only bytes cross this module: finding frames in them is framing's job, and reading a
frame the codec's.

Simplified: a real participant connects over dedicated lines to a venue's address on
its own network. Here the venue runs on the same machine, in the course container.
"""

import socket

# At least the largest UDP datagram, which a smaller buffer would silently truncate.
_MAX_READ_BYTES = 65_536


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
