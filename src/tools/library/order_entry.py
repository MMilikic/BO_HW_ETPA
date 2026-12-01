"""What the two order-entry clients, the prompt and the console, share: their command
line, their connecting, the rule for when a client may send, and the reading back of
each frame it sends.

The connection and the table of orders stay in their own modules. Nothing here holds
state: these are functions a client calls, around those models.
"""

import argparse
from dataclasses import dataclass

from protocol.codec import ProtocolError, decode_order_frame
from protocol.messages import ClientToVenueMessage
from protocol.types import (
    InstrumentId,
    ParticipantId,
    SequenceNumber,
)
from tools.library.connection import ConnectionState, ConnectionStatus
from tools.library.loop import Loop
from tools.library.transport import OrderEntrySocket

# Not configuration: the venue listens on this machine only.
_VENUE_HOST = "127.0.0.1"

_MAX_PARTICIPANT_ID = 2**16 - 1
_MAX_INSTRUMENT_ID = 2**32 - 1


@dataclass(frozen=True, kw_only=True)
class OrderEntryOptions:
    """What an order-entry client's command line asked for."""

    participant_id: ParticipantId
    # None when not given: `instrument_id_for_new_orders` then gives the venue's.
    instrument_id: InstrumentId | None


def make_shared_argument_parser(
    *, program_name: str, description: str
) -> argparse.ArgumentParser:
    """A parser for the flags every order-entry client takes: `--participant` and
    `--instrument`. Each has a short form, `-p` and `-i`, that means the same in every
    tool. A program may add its own flags before parsing.

    For arguments it cannot take, parsing prints why and exits with status 2, as
    command-line programs do.
    """
    parser = argparse.ArgumentParser(prog=program_name, description=description)
    parser.add_argument(
        "--participant",
        "-p",
        type=int,
        required=True,
        metavar="N",
        help="the participant_id to log on as",
    )
    parser.add_argument(
        "--instrument",
        "-i",
        type=int,
        metavar="N",
        help="the instrument_id new orders are for (default: the venue's instrument)",
    )
    return parser


def make_order_entry_options(
    parser: argparse.ArgumentParser, parsed_arguments: argparse.Namespace
) -> OrderEntryOptions:
    """The options `parsed_arguments` holds. A number the Logon or a request cannot
    carry exits through `parser.error`, status 2."""
    participant_id: int = parsed_arguments.participant
    instrument_id: int | None = parsed_arguments.instrument
    if not 0 <= participant_id <= _MAX_PARTICIPANT_ID:
        parser.error(f"--participant must be 0 to {_MAX_PARTICIPANT_ID}")
    if instrument_id is not None and not 0 <= instrument_id <= _MAX_INSTRUMENT_ID:
        parser.error(f"--instrument must be 0 to {_MAX_INSTRUMENT_ID}")
    return OrderEntryOptions(
        participant_id=participant_id,
        instrument_id=instrument_id,
    )


def instrument_id_for_new_orders(
    options: OrderEntryOptions, *, venue_instrument_id: InstrumentId
) -> InstrumentId:
    """The instrument the command line asked for, or else the venue's."""
    if options.instrument_id is None:
        return venue_instrument_id
    return options.instrument_id


def connect_or_wait(
    loop: Loop, *, port: int, program_name: str
) -> OrderEntrySocket | None:
    """A socket connected to the venue's order-entry `port`, or None when the program
    should end. It ends on Ctrl-C while the connect waits. If the venue cannot be
    reached, the reason is printed in one line, and `loop` waits for Ctrl-C before None
    is returned."""
    host = _VENUE_HOST
    try:
        return OrderEntrySocket(host=host, port=port)
    except KeyboardInterrupt:
        # The loop, which ends quietly on Ctrl-C, is not running yet.
        return None
    except OSError as error:
        print(
            f"cannot reach the venue at {host}:{port}: {error}; Ctrl-C ends "
            f"{program_name}",
            flush=True,
        )
        loop.run(on_cycle=lambda now_monotonic_ns: None)
        return None


def reason_if_cannot_send(connection_status: ConnectionStatus) -> str | None:
    """Called before every send: the line saying why neither a request nor the Logout
    can be sent now, or None when sending is fine."""
    if connection_status.state is ConnectionState.CLOSED:
        return "nothing sent: the connection to the venue is gone"
    if connection_status.is_stream_broken:
        return "nothing sent: the venue's bytes can no longer be read"
    if connection_status.has_logged_out:
        return (
            "nothing sent: already logged out, and the venue reads nothing after a "
            "Logout"
        )
    if connection_status.state is ConnectionState.LOGGING_ON:
        return "nothing sent: the venue has not accepted the logon yet"
    return None


def decode_sent_message(frame: bytes) -> tuple[SequenceNumber, ClientToVenueMessage]:
    """The sequence number and message of a frame the program is about to send, read
    back from its own bytes: what the program shows is then what goes on the wire."""
    decoded_frame = decode_order_frame(frame)
    assert not isinstance(decoded_frame, ProtocolError), (
        f"a frame we built should decode, but {frame!r} gives {decoded_frame}"
    )
    header, message = decoded_frame
    assert isinstance(message, ClientToVenueMessage), (
        f"a frame we built should hold a message a client sends, not {message}"
    )
    return header.sequence_number, message
