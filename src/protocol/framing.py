"""Where one frame ends and the next begins, in a stream of bytes.

TCP delivers bytes, not messages. One read can hold half a frame, three frames, or two
and a half, and code that treats each read as one message works on every test run on one
machine and fails the first time it meets a real network. A frame reader collects bytes
until the whole frame has arrived, as many bytes as its header's `length_in_bytes` says,
and only then hands it over, still as bytes: turning a frame into a message is the
codec's job.

A frame still incomplete when its connection ends is never handed over.

Reading only. Writing a frame, the header in front of an encoded body, is the
codec's `encode_order_frame`.
"""

from protocol.codec import (
    HEADER_SIZE_IN_BYTES,  # noqa: F401
    MAX_ORDER_FRAME_LENGTH_IN_BYTES,  # noqa: F401
    ProtocolError,
    ProtocolProblem,  # noqa: F401
    decode_order_header,  # noqa: F401
)


class FrameReader:
    """The frames in one connection's byte stream, in the order they arrive."""

    def __init__(self) -> None:
        self._unread_bytes = ReceivedBytes()
        self._is_stream_broken = False

    def feed(self, received_bytes: bytes) -> list[bytes | ProtocolError]:
        """Add `received_bytes` to the bytes already received, and return every frame
        now complete, in the order the frames arrived.

        A frame is a header followed by a body. The header's `length_in_bytes` is the
        length of the whole frame, header included, so a frame with an empty body is
        its header alone. Each frame comes out whole, header included, exactly as it
        arrived; the bytes of a frame still incomplete are kept for the next call.

        A header whose `length_in_bytes` is below HEADER_SIZE_IN_BYTES or above
        MAX_ORDER_FRAME_LENGTH_IN_BYTES means the stream can no longer be split into
        frames. As soon as that header has arrived, without waiting for more bytes, the
        list ends with a ProtocolError with FRAME_LENGTH_OUT_OF_RANGE and the header's
        message type, after any frames that came before it. From then on, every call
        returns an empty list.
        """
        byte_list: list[bytes | ProtocolError] = []
        if self._is_stream_broken:
            return byte_list
        self._unread_bytes.append(received_bytes)
        while True:
            try:
                header_bytes = self._unread_bytes.get_first_bytes(HEADER_SIZE_IN_BYTES)
            except ValueError:
                break
            header = decode_order_header(header_bytes)
            length_in_bytes = header.length_in_bytes
            message_type = header.message_type
            if (
                length_in_bytes < HEADER_SIZE_IN_BYTES
                or length_in_bytes > MAX_ORDER_FRAME_LENGTH_IN_BYTES
            ):
                self._is_stream_broken = True
                byte_list.append(
                    ProtocolError(
                        message_type=message_type,
                        problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE,
                    )
                )
                break
            try:
                frame_bytes = self._unread_bytes.take_first_bytes(length_in_bytes)
            except ValueError:
                break
            byte_list.append(frame_bytes)
        return byte_list
        # TODO L2: implement this function
        # Everything you look at or take from the bytes goes through
        # `self._unread_bytes`, a `ReceivedBytes` (at the bottom of this file), so
        # you don't need to slice bytes yourself. The codec's `decode_order_header`
        # turns a header's bytes into its fields.
        #
        # Suggestions:
        # - Start with one whole frame in one read:
        #   `test_one_read_holding_one_frame_gives_that_frame`.
        # raise NotImplementedError("L2: FrameReader.feed is yours to write")


class ReceivedBytes:
    """The bytes of one connection that have arrived and have not been taken yet,
    oldest first."""

    def __init__(self) -> None:
        # A bytearray, because deleting from its front does not copy what is left.
        self._bytes = bytearray()

    def append(self, received_bytes: bytes) -> None:
        self._bytes.extend(received_bytes)

    def get_length_in_bytes(self) -> int:
        return len(self._bytes)

    def get_first_bytes(self, length_in_bytes: int) -> bytes:
        """The first `length_in_bytes` bytes, left where they are.

        Raises ValueError if fewer bytes than that have arrived.
        """
        if length_in_bytes > len(self._bytes):
            raise ValueError(
                "get_first_bytes should never be asked for more bytes than have "
                "arrived, as a header or a frame is read only once all of its bytes "
                "are here. If this error triggers, your feed read before checking how "
                "many bytes have arrived.\n"
                f"Asked for {length_in_bytes} bytes.\n"
                f"{len(self._bytes)} have arrived."
            )
        return bytes(self._bytes[:length_in_bytes])

    def take_first_bytes(self, length_in_bytes: int) -> bytes:
        """The first `length_in_bytes` bytes, taken out: what is left starts after them.

        Raises ValueError if `length_in_bytes` is 0 or less, or if fewer bytes than that
        have arrived.
        """
        if length_in_bytes <= 0:
            raise ValueError(
                "take_first_bytes should never be asked for 0 bytes or fewer, as a "
                "frame is never shorter than its 8-byte header. If this error "
                "triggers, your feed took a frame whose length it should have "
                "refused.\n"
                f"Asked for {length_in_bytes} bytes."
            )
        if length_in_bytes > len(self._bytes):
            raise ValueError(
                "take_first_bytes should never be asked for more bytes than have "
                "arrived, as a header or a frame is read only once all of its bytes "
                "are here. If this error triggers, your feed read before checking how "
                "many bytes have arrived.\n"
                f"Asked for {length_in_bytes} bytes.\n"
                f"{len(self._bytes)} have arrived."
            )
        taken_bytes = bytes(self._bytes[:length_in_bytes])
        del self._bytes[:length_in_bytes]
        return taken_bytes
