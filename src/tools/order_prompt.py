"""The order-entry client, plain: commands in on stdin, one line out for every message,
both ways.

Run it as `order_prompt --participant 1`. Type commands, or pipe in a script of them,
`order_prompt --participant 1 < script.txt`; `help` lists them. A mistake is reported
on one line, which begins with the line the mistake was in. Nothing typed is read until
the venue has replied to the logon, so a script waits for that reply. Each request is
printed as it is sent, marked `->`, and every message from the venue as it arrives,
marked `<-`. Each line carries the session sequence number the wire gave its message.
Nothing is hidden and
nothing is kept: this is a log of one participant's messages, to read what the venue
said back, not a table of its orders.

Only Ctrl-C ends it: the end of a piped script is not an end, because the replies to
its last orders are still to come. After a failure (the venue unreachable, the logon
refused or the connection closed), it says what happened and goes quiet. It never
reconnects, retries or resends.

It runs on Linux and macOS, not on bare Windows: it waits for stdin and the connection
in one `select`, and Windows cannot `select` on stdin. The course container is the
supported way to run it.

Simplified: a real client keeps its own record of its orders, and after a failure
reconnects and reconciles that record with what the venue says. This one keeps
nothing and shows the log; `order_console` keeps the record.
"""

import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass

from protocol.types import InstrumentId, Nanos
from tools.library import commands, rendering
from tools.library.commands import (
    CommandError,
    HelpCommand,
    LogoutCommand,
    make_request,
    parse_command,
)
from tools.library.connection import (
    Connection,
    ConnectionState,
)
from tools.library.loop import Loop
from tools.library.order_entry import (
    OrderEntryOptions,
    connect_or_wait,
    decode_sent_message,
    instrument_id_for_new_orders,
    make_order_entry_options,
    make_shared_argument_parser,
    reason_if_cannot_send,
)
from tools.library.venue_config import load_venue_config

_CYCLE_TIMEOUT_MS = 100
_STDIN_FILE_DESCRIPTOR = 0
_MAX_STDIN_READ_BYTES = 4_096


@dataclass(frozen=True, kw_only=True)
class Output:
    """What the prompt does about one input: lines to print, and frames to send. Every
    frame sent has its line among the lines."""

    lines: list[str]
    frames: list[bytes]


class OrderPrompt:
    """One connection's messages, as lines to print and frames to send.

    It holds the connection, and keeps nothing else: no orders, no history. It reads no
    clock and touches no socket.
    """

    def __init__(
        self,
        connection: Connection,
        *,
        instrument_id: InstrumentId,
    ) -> None:
        self._connection = connection
        self._instrument_id = instrument_id

    def is_waiting_for_logon(self) -> bool:
        """Whether the venue has yet to reply to the logon, by accepting it, refusing it
        or closing the connection."""
        return self._connection.get_status().state is ConnectionState.LOGGING_ON

    def log_on(self) -> Output:
        """The Logon, which goes first."""
        return _send([self._connection.frame_logon()])

    def on_line(self, line: str, now_monotonic_ns: Nanos) -> Output:
        """Act on one line of stdin: send the request it stands for, give the help, or
        say in one line why nothing was sent. For a mistake, that line begins with the
        line of stdin. A blank line or a comment does nothing."""
        command = parse_command(line)
        if command is None:
            return Output(lines=[], frames=[])
        if isinstance(command, CommandError):
            return _say(f"{line.strip()}: {command.text}")
        if isinstance(command, HelpCommand):
            return Output(lines=commands.HELP.splitlines(), frames=[])
        reason = reason_if_cannot_send(self._connection.get_status())
        if reason is not None:
            return _say(reason)
        if isinstance(command, LogoutCommand):
            return _send([self._connection.frame_logout(now_monotonic_ns)])
        request = make_request(
            command,
            sequence_number=self._connection.get_next_sent_sequence_number(),
            instrument_id=self._instrument_id,
        )
        return _send([self._connection.frame_request(request, now_monotonic_ns)])

    def receive(self, received_bytes: bytes, now_monotonic_ns: Nanos) -> Output:
        """A line for every message that `received_bytes` completes, and one for bytes
        that do not decode.
        """
        lines = []
        frames: list[bytes] = []
        for connection_event in self._connection.receive(
            received_bytes, now_monotonic_ns
        ):
            lines.append(rendering.render_connection_event(connection_event))
        return Output(lines=lines, frames=frames)

    def on_connection_ended(self) -> Output:
        """What to print once the venue has closed the connection. Nothing more will
        happen after it."""
        ended = self._connection.on_connection_ended()
        return Output(
            lines=[
                rendering.render_connection_event(ended),
                "the connection is closed; Ctrl-C ends order_prompt",
            ],
            frames=[],
        )


class LineReader:
    """Finds the lines in stdin's bytes, as they arrive.

    A read of a terminal is one typed line, but a read of a pipe is whatever the pipe
    holds: several lines, or part of one.
    """

    def __init__(self) -> None:
        self._unfinished_line = b""

    def feed(self, stdin_bytes: bytes) -> list[str]:
        """Every line `stdin_bytes` completes, in order, without its line ending."""
        pieces = (self._unfinished_line + stdin_bytes).split(b"\n")
        self._unfinished_line = pieces[-1]
        return [_decode_line(finished_line) for finished_line in pieces[:-1]]

    def finish(self) -> list[str]:
        """At the end of stdin: the last line, if it had no line ending."""
        if self._unfinished_line == b"":
            return []
        last_line = _decode_line(self._unfinished_line)
        self._unfinished_line = b""
        return [last_line]


def parse_arguments(arguments: Sequence[str]) -> OrderEntryOptions:
    """The options asked for by `arguments`, the command line after the program's
    name: the flags every order-entry client takes, and no others.

    For arguments it cannot take it prints why and exits with status 2, as
    command-line programs do.
    """
    parser = make_shared_argument_parser(
        program_name="order_prompt",
        description="The order-entry client, plain: commands in on stdin, one line "
        "out for every message, both ways. Type help for the commands.",
    )
    return make_order_entry_options(parser, parser.parse_args(arguments))


def main() -> None:
    options = parse_arguments(sys.argv[1:])
    config = load_venue_config()
    loop = Loop(monotonic_ns=time.monotonic_ns, cycle_timeout_ms=_CYCLE_TIMEOUT_MS)
    order_entry_socket = connect_or_wait(
        loop, port=config.listen_port, program_name="order_prompt"
    )
    if order_entry_socket is None:
        return

    connection = Connection(
        options.participant_id,
        now_monotonic_ns=loop.now_monotonic_ns(),
    )
    prompt = OrderPrompt(
        connection,
        instrument_id=instrument_id_for_new_orders(
            options, venue_instrument_id=config.instrument.instrument_id
        ),
    )
    line_reader = LineReader()

    def carry_out(output: Output) -> None:
        for line in output.lines:
            print(line, flush=True)
        for frame in output.frames:
            order_entry_socket.send(frame)
        order_entry_socket.flush()

    def on_socket_readable() -> None:
        was_waiting_for_logon = prompt.is_waiting_for_logon()
        received_bytes = order_entry_socket.read()
        if received_bytes is None:
            loop.unwatch(order_entry_socket.fileno())
            carry_out(prompt.on_connection_ended())
        else:
            carry_out(prompt.receive(received_bytes, loop.now_monotonic_ns()))
        was_logon_just_replied_to = (
            was_waiting_for_logon and not prompt.is_waiting_for_logon()
        )
        if was_logon_just_replied_to:
            # Stdin is read only from here. A piped script is readable at once, so if
            # stdin were read sooner, every command in it would be refused because the
            # logon was not yet accepted.
            loop.watch(_STDIN_FILE_DESCRIPTOR, on_stdin_readable)

    def on_stdin_readable() -> None:
        # Read with os.read, never sys.stdin: sys.stdin keeps what it read ahead in a
        # buffer of its own, where select cannot see it, and those lines would wait.
        stdin_bytes = os.read(_STDIN_FILE_DESCRIPTOR, _MAX_STDIN_READ_BYTES)
        is_end_of_stdin = stdin_bytes == b""
        if is_end_of_stdin:
            loop.unwatch(_STDIN_FILE_DESCRIPTOR)
            lines = line_reader.finish()
        else:
            lines = line_reader.feed(stdin_bytes)
        for line in lines:
            carry_out(prompt.on_line(line, loop.now_monotonic_ns()))

    carry_out(prompt.log_on())
    loop.watch(order_entry_socket.fileno(), on_socket_readable)
    loop.run()
    order_entry_socket.close()


def _send(frames: list[bytes]) -> Output:
    return Output(lines=[_render_sent_frame(frame) for frame in frames], frames=frames)


def _say(line: str) -> Output:
    return Output(lines=[line], frames=[])


def _render_sent_frame(frame: bytes) -> str:
    sequence_number, message = decode_sent_message(frame)
    return rendering.render_sent(sequence_number, message)


def _decode_line(line: bytes) -> str:
    # A byte that is not UTF-8 becomes a replacement character, rather than ending the
    # program: the command it is in is then a mistake, or an id the venue refuses.
    return line.decode(errors="replace")
