"""framing.py: finding whole frames in a stream of bytes that arrives in pieces."""

import pytest

from protocol.codec import ProtocolError, ProtocolProblem, encode_order_frame
from protocol.framing import FrameReader, ReceivedBytes
from protocol.messages import Fill, Logon, Logout
from protocol.types import Liquidity

# A `feed` that never returns would hang pytest; with a five-second limit the test
# fails instead, with a traceback that shows where `feed` was stuck.
pytestmark = pytest.mark.timeout(5)

LENGTHS_SHORTER_THAN_THE_HEADER = [
    bytes([0x00, 0x00]),  # length 0
    bytes([0x07, 0x00]),  # length 7: one byte short of the header
]


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_ReceivedBytes:
    def test_the_first_bytes_are_given_and_left_in_place(self) -> None:
        received_bytes = ReceivedBytes()
        received_bytes.append(b"abc")
        received_bytes.append(b"de")

        first_bytes = received_bytes.get_first_bytes(4)

        assert (first_bytes, received_bytes.get_length_in_bytes()) == (b"abcd", 5), (
            "the first 4 of the 5 bytes come back in the order they arrived, and all "
            "5 are still kept"
        )

    def test_the_first_bytes_taken_are_gone_and_the_rest_follows(self) -> None:
        received_bytes = ReceivedBytes()
        received_bytes.append(b"abcde")

        taken_bytes = received_bytes.take_first_bytes(2)

        assert (taken_bytes, received_bytes.get_first_bytes(3)) == (b"ab", b"cde"), (
            "the 2 bytes taken are gone, and what is left starts after them"
        )

    def test_asking_for_more_bytes_than_have_arrived_raises(self) -> None:
        received_bytes = ReceivedBytes()
        received_bytes.append(b"abc")

        with pytest.raises(ValueError, match=r"Asked for 4 bytes\.\n3 have arrived"):
            received_bytes.get_first_bytes(4)
        with pytest.raises(ValueError, match=r"Asked for 4 bytes\.\n3 have arrived"):
            received_bytes.take_first_bytes(4)

    def test_taking_no_bytes_raises_rather_than_looping(self) -> None:
        received_bytes = ReceivedBytes()
        received_bytes.append(b"abc")

        with pytest.raises(ValueError, match="Asked for 0 bytes"):
            received_bytes.take_first_bytes(0)


class Test_feed:
    def test_one_read_holding_one_frame_gives_that_frame(self) -> None:
        frame = logon_frame()

        frames = FrameReader().feed(frame)

        assert_frames(
            frames, [frame], "one whole frame arrived, so one frame comes out"
        )

    def test_a_frame_with_an_empty_body_comes_out_on_its_own(self) -> None:
        logout_frame = encode_order_frame(sequence_number=0, message=Logout())

        frames = FrameReader().feed(logout_frame)

        assert_frames(
            frames,
            [logout_frame],
            "a Logout has no body, so its frame is its 8-byte header alone: a whole "
            "frame, which comes out",
        )

    def test_one_read_holding_three_frames_gives_all_three_in_order(self) -> None:
        first_frame = logon_frame()
        second_frame = encode_order_frame(sequence_number=0, message=Logout())
        third_frame = longest_frame(sequence_number=1)

        frames = FrameReader().feed(first_frame + second_frame + third_frame)

        assert_frames(
            frames,
            [first_frame, second_frame, third_frame],
            "three frames arrived in one read; a reader that takes each read as one "
            "message loses the second and third",
        )

    def test_a_frame_split_across_two_reads_comes_out_after_the_second(self) -> None:
        frame = logon_frame()
        reader = FrameReader()

        frames_after_the_first_read = reader.feed(frame[:5])
        frames_after_the_second_read = reader.feed(frame[5:])

        assert_frames(
            frames_after_the_first_read,
            [],
            "after the first read, half a frame has arrived, and half a frame is not a "
            "frame: nothing comes out until the rest arrives",
        )
        assert_frames(
            frames_after_the_second_read,
            [frame],
            "the second read brings the rest of the frame, so the whole frame comes out",
        )

    def test_a_frame_whose_header_has_arrived_waits_for_its_body(self) -> None:
        frame = longest_frame(sequence_number=1)
        reader = FrameReader()

        frames_after_the_header = reader.feed(frame[:8])
        frames_after_the_body = reader.feed(frame[8:])

        assert_frames(
            frames_after_the_header,
            [],
            "a whole header has arrived, but its length says 77 more bytes are due: "
            "nothing comes out until they arrive",
        )
        assert_frames(
            frames_after_the_body,
            [frame],
            "the second read brings the body, so the whole frame comes out",
        )

    def test_a_frame_fed_one_byte_at_a_time_comes_out_once_whole(self) -> None:
        """The bug this file exists for is code that works only when every read holds a
        whole frame. On one machine with small messages, every read does."""
        frame = logon_frame()
        reader = FrameReader()

        frames: list[bytes | ProtocolError] = []
        for index in range(len(frame)):
            frames.extend(reader.feed(frame[index : index + 1]))

        assert_frames(
            frames,
            [frame],
            f"after {len(frame)} reads of one byte each, the frame should have come out "
            f"once, whole",
        )

    def test_two_and_a_half_frames_give_two_and_keep_the_half(self) -> None:
        first_frame = logon_frame()
        second_frame = longest_frame(sequence_number=1)
        third_frame = longest_frame(sequence_number=2)
        reader = FrameReader()

        frames_from_the_first_read = reader.feed(
            first_frame + second_frame + third_frame[:10]
        )
        frames_from_the_second_read = reader.feed(third_frame[10:])

        assert_frames(
            frames_from_the_first_read,
            [first_frame, second_frame],
            "the first read holds two whole frames and the first 10 bytes of a third: "
            "the two come out, and the third waits until the rest of it arrives",
        )
        assert_frames(
            frames_from_the_second_read,
            [third_frame],
            "the second read brings the rest of the third frame, which then comes out "
            "whole",
        )

    def test_a_length_above_the_longest_frame_is_refused_and_ends_the_stream(
        self,
    ) -> None:
        too_long_frame = (
            bytes([0x56, 0x00])  # length 86: one more than the longest frame, 85
            + bytes([0x04])  # message_type 4, NewOrder
            + bytes([0x00])  # flags, reserved
            + bytes([0x01, 0x00, 0x00, 0x00])  # sequence_number 1
        )
        reader = FrameReader()

        frames_from_the_bad_header = reader.feed(too_long_frame)
        frames_after_it = reader.feed(logon_frame())

        assert_frames(
            frames_from_the_bad_header,
            [
                ProtocolError(
                    message_type=4, problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE
                )
            ],
            "a length no frame can have is refused at once, not waited for",
        )
        assert_frames(
            frames_after_it,
            [],
            "after a length no frame can have, the stream cannot be split into frames, "
            "so nothing more comes out, not even a good frame",
        )

    @pytest.mark.parametrize(
        "length_bytes", LENGTHS_SHORTER_THAN_THE_HEADER, ids=["length 0", "length 7"]
    )
    def test_a_length_shorter_than_the_header_is_refused_rather_than_looping(
        self,
        length_bytes: bytes,
    ) -> None:
        too_short_frame = (
            length_bytes
            + bytes([0x02])  # message_type 2, Logout
            + bytes([0x00])  # flags, reserved
            + bytes([0x00, 0x00, 0x00, 0x00])  # sequence_number 0
        )

        frames = FrameReader().feed(too_short_frame)

        assert_frames(
            frames,
            [
                ProtocolError(
                    message_type=2, problem=ProtocolProblem.FRAME_LENGTH_OUT_OF_RANGE
                )
            ],
            "a frame is never shorter than its own 8-byte header",
        )

    def test_the_longest_frame_that_the_codec_writes_comes_back_whole(self) -> None:
        frame = longest_frame(sequence_number=1)

        frames = FrameReader().feed(frame)

        assert_frames(
            frames,
            [frame],
            f"the codec wrote a {len(frame)}-byte frame, the longest there is; the "
            f"reader must give it back as it was",
        )

    def test_a_frame_ends_where_its_little_endian_length_says(self) -> None:
        written_out_logout_frame = (
            bytes([0x08, 0x00])  # length 8: the header alone; a Logout has no body
            + bytes([0x02])  # message_type 2, Logout
            + bytes([0x00])  # flags, reserved
            + bytes([0x00, 0x00, 0x00, 0x00])  # sequence_number 0: unsequenced
        )
        three_bytes_of_the_next_frame = written_out_logout_frame[:3]

        frames = FrameReader().feed(
            written_out_logout_frame + three_bytes_of_the_next_frame
        )

        assert_frames(
            frames,
            [written_out_logout_frame],
            "a length of 8, little-endian, ends the frame after 8 bytes; read "
            "big-endian it is 2,048, longer than any frame",
        )


def assert_frames(
    frames: list[bytes | ProtocolError],
    expected_frames: list[bytes | ProtocolError],
    reason: str,
) -> None:
    """Compares the frames that came out with the expected ones: first their count and
    lengths, in words, then their bytes."""
    assert describe_frames(frames) == describe_frames(expected_frames), reason
    assert frames == expected_frames, (
        "each frame has the length it should, but not the bytes: a frame comes out "
        "exactly as it arrived"
    )


def describe_frames(frames: list[bytes | ProtocolError]) -> list[str]:
    return [
        f"a frame of {len(frame)} bytes"
        if isinstance(frame, bytes)
        else f"{frame.problem.name} for message type {frame.message_type}"
        for frame in frames
    ]


def logon_frame() -> bytes:
    return encode_order_frame(
        sequence_number=0,
        message=Logon(
            participant_id=1,
        ),
    )


def longest_frame(*, sequence_number: int) -> bytes:
    fill = Fill(
        client_order_id=b"A-1",
        instrument_id=1,
        exchange_order_id=1,
        trade_id=1,
        price_e2=100,
        quantity_e1=4,
        remaining_e1=6,
        liquidity=Liquidity.MAKER,
        trade_wall_clock_ns=1_000_000,
    )
    return encode_order_frame(sequence_number=sequence_number, message=fill)
