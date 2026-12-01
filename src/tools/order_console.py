"""The order-entry client, full-screen: one participant's orders held in place while
its messages to and from the venue scroll under them.

Logs on as one participant and shows, top to bottom:

- its open orders in a box, each as far as the client has heard about it, and beside
  the box, or below it, its recent trades;
- the messages: a line for every one sent and every one received;
- the edit line, where commands are typed;
- a status line;
- at the bottom, the keys.

An order shows PENDING from the moment it is sent until the venue replies, then OPEN,
its filled quantity growing as its fills arrive. Once it is filled or cancelled, it
leaves the box, and the messages show how.

The commands are `order_prompt`'s, and `help` lists them. Enter sends the line typed:
the pane repeats it after `>`, then shows what was sent. `--script FILE` steps through
a file of commands, one per Enter: the next one waits on the edit line, and Enter on
an edit line with nothing typed sends it. That way a demonstration can be talked over
step by step, and rehearsed. Typing still works between steps: what is typed takes the
script's place on the edit line until it is sent or erased, and the script then
carries on where it was.

A line can be folded: kept, counted on the status line, and hidden until Ctrl-F shows
it; Ctrl-F again hides it. Nothing is folded yet, so the count stays at 0.
A rejected request, a refused logon
and the end of the connection are never folded. The keys that act on the screen rather
than the line are pressed with Ctrl held, so that every letter can be typed: Ctrl-F,
and Ctrl-Q, which ends the program as Ctrl-C does. The line under the status line lists
them.

It never reconnects, retries or resends. After a failure (the logon refused, the
venue's bytes unreadable or the connection closed), the status line says what happened,
and a command typed after it gets one line saying why nothing was sent. If the venue
cannot be reached at startup, that is reported before the screen is taken over.

Run it as `order_console --participant 1`. `order_prompt` is the same client, plain:
one line per message, for a log.

Simplified: a real order-entry screen shows positions, many instruments and controls
for each order; this shows one participant's orders and every message about them.
"""

import sys
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from protocol.messages import (
    Fill,
    NewOrder,
)
from protocol.types import (
    ClientOrderId,
    InstrumentId,
    Liquidity,
    Nanos,
    OrderState,
    ParticipantId,
    Price,
    Quantity,
    SequenceNumber,
    Side,
)
from tools.library import commands, rendering
from tools.library.boxes import (
    BOX_FRAME_HEIGHT,
    EMPTY_ROW_CELL,
    MIN_PANE_HEIGHT,
    box,
    can_fit_side_by_side,
    make_box_layout,
    side_by_side,
)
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
    ConnectionStatus,
    Received,
)
from tools.library.console import (
    BACKSPACE,
    DELETE,
    DOWN,
    END,
    ENTER,
    HOME,
    LEFT,
    RIGHT,
    UP,
    Console,
    control_key,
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
from tools.library.orders import OrderRow, Orders
from tools.library.pane import PANE_MAX_LINES, Pane, titled_rule
from tools.library.status_line import (
    REDRAW_INTERVAL_MS,
    cropped_status_line,
    format_seconds_since,
)
from tools.library.transport import OrderEntrySocket
from tools.library.venue_config import load_venue_config

_UNFOLD_KEY = control_key("f")
_QUIT_KEY = control_key("q")

_STATUS_LINE_HEIGHT = 1
_KEYS_LINE_HEIGHT = 1
_EDIT_LINE_HEIGHT = 1
_PANE_RULE_HEIGHT = 1
_EDIT_PROMPT = "> "

_NOT_YET_HEARD = "?"
_PENDING = "PENDING"
_PENDING_OR_OPEN_STATES = {None, OrderState.OPEN}
_TABLE_TITLE = "Open Orders"
_ORDER_HEADER_CELLS = [
    "id",
    "side",
    "price",
    "quantity",
    "filled",
    "remaining",
    "state",
]
_NOT_SHOWN_LINE_HEIGHT = 1
_PANE_TITLE = "Messages sent and received"
_SIDE_WIDTH = 4
_PRICE_WIDTH = 10
_QUANTITY_WIDTH = 8
_FILLED_WIDTH = 8
_REMAINING_WIDTH = 9
_STATE_WIDTH = len(_PENDING)
_ORDER_NUMBER_COLUMNS = {
    _ORDER_HEADER_CELLS.index("price"),
    _ORDER_HEADER_CELLS.index("quantity"),
    _ORDER_HEADER_CELLS.index("filled"),
    _ORDER_HEADER_CELLS.index("remaining"),
}
_TRADES_TITLE = "Recent Trades"
_TRADE_HEADER_CELLS = ["UTC time", "side", "quantity", "price", "order", "liquidity"]
_TRADE_NUMBER_COLUMNS = {
    _TRADE_HEADER_CELLS.index("quantity"),
    _TRADE_HEADER_CELLS.index("price"),
}
_CLIENT_ORDER_ID_COLUMN = _ORDER_HEADER_CELLS.index("id")
_TRADE_ORDER_COLUMN = _TRADE_HEADER_CELLS.index("order")
_LIQUIDITY_WIDTH = len("liquidity")
_TIME_WIDTH = len("HH:MM:SS")
_MAX_HISTORY_LINES = 1_000
_MAX_TRADES_KEPT = 100
_MAX_ORDER_ROWS = 8


@dataclass(frozen=True, kw_only=True)
class TradeRow:
    """One of the participant's trades, from its Fill; `side` is its order's, which a
    Fill does not carry."""

    trade_wall_clock_ns: Nanos
    side: Side | None
    quantity_e1: Quantity
    price_e2: Price
    client_order_id: ClientOrderId
    liquidity: Liquidity


@dataclass(frozen=True, kw_only=True)
class Options:
    """What the command line asked for: the flags every order-entry client takes, and
    `script_lines`, the script file's lines, empty without `--script`."""

    order_entry_options: OrderEntryOptions
    script_lines: list[str]


class EditLine:
    """The line being typed, with a cursor, and a history of lines handed over, as a
    shell keeps one."""

    def __init__(self) -> None:
        self._text = ""
        self._cursor_index = 0
        self._history: deque[str] = deque(maxlen=_MAX_HISTORY_LINES)
        self._shown_history_index: int | None = None
        self._line_before_history = ""
        self._cursor_index_before_history = 0

    def insert(self, character: str) -> None:
        """Add `character` at the cursor, which moves on past it."""
        self._text = (
            self._text[: self._cursor_index]
            + character
            + self._text[self._cursor_index :]
        )
        self._cursor_index += 1

    def backspace(self) -> None:
        """Take back the character before the cursor. At the line's start, nothing
        happens."""
        if self._cursor_index == 0:
            return
        self._text = (
            self._text[: self._cursor_index - 1] + self._text[self._cursor_index :]
        )
        self._cursor_index -= 1

    def delete(self) -> None:
        """Take out the character under the cursor. At the line's end, nothing
        happens."""
        self._text = (
            self._text[: self._cursor_index] + self._text[self._cursor_index + 1 :]
        )

    def move_left(self) -> None:
        self._cursor_index = max(0, self._cursor_index - 1)

    def move_right(self) -> None:
        self._cursor_index = min(len(self._text), self._cursor_index + 1)

    def move_to_start(self) -> None:
        self._cursor_index = 0

    def move_to_end(self) -> None:
        self._cursor_index = len(self._text)

    def get_cursor_index(self) -> int:
        """Where the cursor is: how many characters are before it."""
        return self._cursor_index

    def enter(self) -> str:
        """The line as typed, leaving the edit line empty. It joins the history unless
        it is blank, or the same as the line before it."""
        line = self._text
        self._text = ""
        self._cursor_index = 0
        self._shown_history_index = None
        is_repeat = bool(self._history) and self._history[-1] == line
        if line.strip() and not is_repeat:
            self._history.append(line)
        return line

    def recall_previous(self) -> None:
        """Recall the line handed over before the one shown, or the newest when no
        recalled line is shown, as after Enter or while typing. Up on the oldest line
        kept leaves it shown."""
        if not self._history:
            return
        if self._shown_history_index is None:
            self._line_before_history, self._cursor_index_before_history = (
                self._text,
                self._cursor_index,
            )
            self._shown_history_index = len(self._history) - 1
        else:
            self._shown_history_index = max(0, self._shown_history_index - 1)
        self._text = self._history[self._shown_history_index]
        self._cursor_index = len(self._text)

    def recall_next(self) -> None:
        """Recall the line handed over after the one shown. Past the newest, the line
        comes back as it was before the first Up."""
        if self._shown_history_index is None:
            return
        self._shown_history_index += 1
        if self._shown_history_index == len(self._history):
            self._shown_history_index = None
            self._text, self._cursor_index = (
                self._line_before_history,
                self._cursor_index_before_history,
            )
            return
        self._text = self._history[self._shown_history_index]
        self._cursor_index = len(self._text)

    def get_text(self) -> str:
        return self._text

    def is_empty(self) -> bool:
        return self._text == ""


class Script:
    """The commands of a script file, to be sent one at a time, in order.

    A line that is no command, a blank line or a `#` comment, is skipped. A line that
    is a mistake is kept: sending it shows the mistake, as typing it would.
    """

    def __init__(self, lines: Sequence[str]) -> None:
        self._lines = [
            line.strip() for line in lines if parse_command(line) is not None
        ]
        self._completed_step_count = 0

    def get_next_command(self) -> str | None:
        """The command the next step sends; None once every step has been taken."""
        if self._completed_step_count == len(self._lines):
            return None
        return self._lines[self._completed_step_count]

    def take_step(self) -> str:
        """The next command, which the script then moves past. Only while
        `get_next_command` has one."""
        line = self.get_next_command()
        assert line is not None, "a step taken after the script's last"
        self._completed_step_count += 1
        return line

    def get_completed_step_count(self) -> int:
        return self._completed_step_count

    def get_step_count(self) -> int:
        return len(self._lines)


class OrderConsole:
    """One participant's orders and messages over one connection, as a screen and the
    frames to send.

    It holds the connection, the participant's table of its orders, the pane, the edit
    line and the script. It reads no clock and touches no socket and no terminal:
    each call returns the frames to send, and `render_screen` the lines to draw.
    """

    def __init__(
        self,
        connection: Connection,
        *,
        participant_id: ParticipantId,
        instrument_id: InstrumentId,
        script: Script,
    ) -> None:
        """`participant_id` is the one `connection` logs on as."""
        self._connection = connection
        self._participant_id = participant_id
        self._instrument_id = instrument_id
        self._script = script
        self._orders = Orders()
        self._trades: deque[TradeRow] = deque(maxlen=_MAX_TRADES_KEPT)
        self._pane = Pane(max_lines=PANE_MAX_LINES)
        self._edit_line = EditLine()
        self._is_unfolded = False
        self._has_quit = False

    def log_on(self) -> list[bytes]:
        """The Logon, which goes first."""
        return self._send([self._connection.frame_logon()])

    def on_key(self, key: str, now_monotonic_ns: Nanos) -> list[bytes]:
        """Act on one key, named as `Console.read_keys` names it, and return the frames
        to send. Enter with nothing typed sends the script's next command."""
        is_edit_line_empty = self._edit_line.is_empty()
        if key == _QUIT_KEY:
            self._has_quit = True
            return []
        if key == _UNFOLD_KEY:
            self._is_unfolded = not self._is_unfolded
            return []
        if key == BACKSPACE:
            self._edit_line.backspace()
            return []
        actions_by_key = {
            UP: self._edit_line.recall_previous,
            DOWN: self._edit_line.recall_next,
            LEFT: self._edit_line.move_left,
            RIGHT: self._edit_line.move_right,
            HOME: self._edit_line.move_to_start,
            END: self._edit_line.move_to_end,
            DELETE: self._edit_line.delete,
        }
        if key in actions_by_key:
            actions_by_key[key]()
            return []
        if key != ENTER:
            if key.isprintable():
                self._edit_line.insert(key)
            return []
        if is_edit_line_empty and self._script.get_next_command() is not None:
            if self._connection.get_status().state is ConnectionState.LOGGING_ON:
                # The step waits rather than be spent on a refusal: one lost to an
                # early Enter would put every later step of a rehearsed script out.
                return self._say(
                    "nothing sent: the venue has not accepted the logon yet, and the "
                    "script's step waits"
                )
            line = self._script.take_step()
            # Enter, as on a typed line, starts the history's stepping afresh.
            self._edit_line.enter()
        else:
            line = self._edit_line.enter()
        return self._run(line, now_monotonic_ns)

    def receive(self, received_bytes: bytes, now_monotonic_ns: Nanos) -> list[bytes]:
        """Put every message that `received_bytes` completes into the table of orders,
        with a line for each in the pane.
        """
        frames: list[bytes] = []
        for connection_event in self._connection.receive(
            received_bytes, now_monotonic_ns
        ):
            is_folded = False
            self._pane.add(
                rendering.render_connection_event(connection_event), folded=is_folded
            )
            if not isinstance(connection_event, Received):
                continue
            self._orders.apply(connection_event.message)
            if isinstance(connection_event.message, Fill):
                self._trades.append(self._make_trade_row(connection_event.message))
        return frames

    def get_cursor_column(self, *, width: int) -> int:
        """The column of the cursor on the edit line `render_screen` draws."""
        return _edit_line_view(self._edit_line, self._script, width=width)[1]

    def _make_trade_row(self, fill: Fill) -> TradeRow:
        side = None
        for order_row in self._orders.get_rows():
            if order_row.client_order_id == fill.client_order_id:
                side = order_row.side
        return TradeRow(
            trade_wall_clock_ns=fill.trade_wall_clock_ns,
            side=side,
            quantity_e1=fill.quantity_e1,
            price_e2=fill.price_e2,
            client_order_id=fill.client_order_id,
            liquidity=fill.liquidity,
        )

    def on_connection_ended(self) -> None:
        """The venue has closed the connection: say so in the pane. Nothing more will
        happen after it."""
        ended = self._connection.on_connection_ended()
        self._pane.add(rendering.render_connection_event(ended), folded=False)
        self._pane.add(
            "the connection is closed; Ctrl-Q or Ctrl-C ends order_console",
            folded=False,
        )

    def has_quit(self) -> bool:
        """Whether Ctrl-Q has been pressed: the program should end."""
        return self._has_quit

    def render_screen(
        self, *, now_monotonic_ns: Nanos, height: int, width: int
    ) -> list[str]:
        """The lines `order_screen` draws for everything held here."""
        return order_screen(
            self._orders,
            list(self._trades),
            self._connection.get_status(),
            self._pane,
            self._edit_line,
            participant_id=self._participant_id,
            script=self._script,
            now_monotonic_ns=now_monotonic_ns,
            height=height,
            width=width,
            unfolded=self._is_unfolded,
        )

    def _run(self, line: str, now_monotonic_ns: Nanos) -> list[bytes]:
        """Act on a line sent from the edit line: send the request it stands for, show
        the help, or add one line saying why nothing was sent."""
        command = parse_command(line)
        if command is None:
            return []
        self._pane.add(f"{_EDIT_PROMPT}{line}", folded=False)
        if isinstance(command, CommandError):
            return self._say(command.text)
        if isinstance(command, HelpCommand):
            for help_line in commands.HELP.splitlines():
                self._pane.add(help_line, folded=False)
            return []
        reason = reason_if_cannot_send(self._connection.get_status())
        if reason is not None:
            return self._say(reason)
        if isinstance(command, LogoutCommand):
            return self._send([self._connection.frame_logout(now_monotonic_ns)])
        return self._send_request(command, now_monotonic_ns)

    def _send_request(
        self, command: commands.RequestCommand, now_monotonic_ns: Nanos
    ) -> list[bytes]:
        request = make_request(
            command,
            sequence_number=self._connection.get_next_sent_sequence_number(),
            instrument_id=self._instrument_id,
        )
        frame = self._connection.frame_request(request, now_monotonic_ns)
        if isinstance(request, NewOrder):
            self._orders.record_sent(request)
        return self._send([frame])

    def _send(self, frames: list[bytes]) -> list[bytes]:
        """`frames`, each with its line added to the pane."""
        for frame in frames:
            sequence_number, message = decode_sent_message(frame)
            is_folded = False
            self._pane.add(
                rendering.render_sent(sequence_number, message), folded=is_folded
            )
        return frames

    def _say(self, line: str) -> list[bytes]:
        self._pane.add(line, folded=False)
        return []


def parse_arguments(arguments: Sequence[str]) -> Options:
    """The options asked for by `arguments`, the command line after the program's
    name, with the script file read.

    For arguments it cannot take, or a script it cannot read, it prints why and exits
    with status 2, as command-line programs do.
    """
    parser = make_shared_argument_parser(
        program_name="order_console",
        description="The order-entry client, full-screen: the orders in place, the "
        "conversation under them, commands typed at the bottom. Type help for the "
        "commands.",
    )
    parser.add_argument(
        "--script",
        "-s",
        metavar="FILE",
        help="a file of commands, sent one per Enter: the next waits on the edit "
        "line, and Enter with nothing typed sends it",
    )
    parsed_arguments = parser.parse_args(arguments)

    order_entry_options = make_order_entry_options(parser, parsed_arguments)
    script_lines: list[str] = []
    if parsed_arguments.script is not None:
        try:
            script_text = Path(parsed_arguments.script).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as error:
            parser.error(
                f"--script {parsed_arguments.script} cannot be read: {error.strerror}"
            )
        script_lines = script_text.splitlines()
    return Options(order_entry_options=order_entry_options, script_lines=script_lines)


def main() -> None:
    options = parse_arguments(sys.argv[1:])
    config = load_venue_config()
    order_entry_options = options.order_entry_options
    loop = Loop(monotonic_ns=time.monotonic_ns, cycle_timeout_ms=REDRAW_INTERVAL_MS)
    order_entry_socket = connect_or_wait(
        loop, port=config.listen_port, program_name="order_console"
    )
    if order_entry_socket is None:
        return

    connection = Connection(
        order_entry_options.participant_id,
        now_monotonic_ns=loop.now_monotonic_ns(),
    )
    order_console = OrderConsole(
        connection,
        participant_id=order_entry_options.participant_id,
        instrument_id=instrument_id_for_new_orders(
            order_entry_options, venue_instrument_id=config.instrument.instrument_id
        ),
        script=Script(options.script_lines),
    )
    with Console() as console:
        program = _OrderConsoleProgram(
            order_console,
            console=console,
            order_entry_socket=order_entry_socket,
            loop=loop,
        )
        program.send(order_console.log_on())
        loop.watch(order_entry_socket.fileno(), program.on_socket_readable)
        loop.watch(console.fileno(), program.on_keys)
        loop.run(program.on_cycle)
    order_entry_socket.close()


def order_screen(
    orders: Orders,
    trades: Sequence[TradeRow],
    connection_status: ConnectionStatus,
    pane: Pane,
    edit_line: EditLine,
    *,
    participant_id: ParticipantId,
    script: Script,
    now_monotonic_ns: Nanos,
    height: int,
    width: int,
    unfolded: bool,
) -> list[str]:
    """Every line the screen shows, top to bottom: `height` lines, each at most `width`
    long. They are:

    - the open orders, pending or open, and the participant's recent trades, placed by
      `make_box_layout`;
    - a titled rule;
    - the pane's newest lines;
    - the edit line, as `_edit_line_view` draws it;
    - the status line and the keys.

    On a screen too short for all of it, the lines at the top go first, so the edit
    line, the status line and the keys are kept. With fewer than three rows, the edit
    line is kept first, then the status line.
    """
    fixed_height = (
        _PANE_RULE_HEIGHT + _EDIT_LINE_HEIGHT + _STATUS_LINE_HEIGHT + _KEYS_LINE_HEIGHT
    )
    open_rows = [
        row for row in orders.get_rows() if row.state in _PENDING_OR_OPEN_STATES
    ]
    orders_body_height = min(max(len(open_rows), 1), _MAX_ORDER_ROWS)
    widest_layout = make_box_layout(
        height_for_boxes=height,
        block_body_height=orders_body_height,
        block_frame_height=BOX_FRAME_HEIGHT,
        trade_count=len(trades),
        is_wide_enough_for_side_by_side=True,
    )
    layout = make_box_layout(
        height_for_boxes=max(0, height - fixed_height - MIN_PANE_HEIGHT),
        block_body_height=orders_body_height,
        block_frame_height=BOX_FRAME_HEIGHT,
        trade_count=len(trades),
        is_wide_enough_for_side_by_side=can_fit_side_by_side(
            _orders_table(open_rows, body_height=widest_layout.block_body_height),
            _trades_table(trades, body_height=widest_layout.trades_body_height),
            width=width,
        ),
    )
    order_lines = _orders_table(open_rows, body_height=layout.block_body_height)
    trade_lines = _trades_table(trades, body_height=layout.trades_body_height)
    if layout.is_side_by_side:
        table_lines = side_by_side(order_lines, trade_lines)
    else:
        table_lines = [*order_lines, *trade_lines]
    status_line = _status_line(
        connection_status,
        pane,
        participant_id=participant_id,
        now_monotonic_ns=now_monotonic_ns,
        width=width,
    )
    rule = titled_rule(_PANE_TITLE, width=width)
    pane_height = max(0, height - len(table_lines) - fixed_height)
    pane_lines = pane.get_visible_lines(pane_height, unfolded=unfolded)
    blank_lines = [""] * (pane_height - len(pane_lines))
    edit_line_text, _ = _edit_line_view(edit_line, script, width=width)
    keys_line = _keys_line(width=width, unfolded=unfolded)
    bottom_lines = [edit_line_text, status_line, keys_line][:height]
    screen_lines = [*table_lines, rule, *pane_lines, *blank_lines, *bottom_lines]
    cut_lines = [line[:width] for line in screen_lines]
    return cut_lines[len(cut_lines) - height :]


def cursor_position(
    screen_lines: Sequence[str], *, cursor_column: int
) -> tuple[int, int]:
    """The row and column of the cursor on a screen that `order_screen` drew, where the
    next character typed will appear. The row is the edit line's: the third from the
    bottom, or the top one on a screen of fewer than three rows. The column is
    `cursor_column`, which `get_cursor_column` gives."""
    edit_row = max(
        0,
        len(screen_lines) - _EDIT_LINE_HEIGHT - _STATUS_LINE_HEIGHT - _KEYS_LINE_HEIGHT,
    )
    return edit_row, cursor_column


class _OrderConsoleProgram:
    """The program the loop calls each cycle."""

    def __init__(
        self,
        order_console: OrderConsole,
        *,
        console: Console,
        order_entry_socket: OrderEntrySocket,
        loop: Loop,
    ) -> None:
        self._order_console = order_console
        self._console = console
        self._order_entry_socket = order_entry_socket
        self._loop = loop
        self._reads_this_cycle: list[bytes] = []
        self._keys_this_cycle: list[str] = []
        self._has_connection_ended = False
        self._is_connection_end_shown = False

    def send(self, frames: list[bytes]) -> None:
        for frame in frames:
            self._order_entry_socket.send(frame)
        self._order_entry_socket.flush()

    def on_socket_readable(self) -> None:
        received_bytes = self._order_entry_socket.read()
        if received_bytes is None:
            self._loop.unwatch(self._order_entry_socket.fileno())
            self._has_connection_ended = True
        else:
            self._reads_this_cycle.append(received_bytes)

    def on_keys(self) -> None:
        self._keys_this_cycle.extend(self._console.read_keys())

    def on_cycle(self, now_monotonic_ns: Nanos) -> None:
        frames: list[bytes] = []
        for received_bytes in self._reads_this_cycle:
            frames.extend(self._order_console.receive(received_bytes, now_monotonic_ns))
        if self._has_connection_ended and not self._is_connection_end_shown:
            self._order_console.on_connection_ended()
            self._is_connection_end_shown = True
        for key in self._keys_this_cycle:
            frames.extend(self._order_console.on_key(key, now_monotonic_ns))
        self._reads_this_cycle = []
        self._keys_this_cycle = []
        self.send(frames)
        if self._order_console.has_quit():
            self._loop.stop()
        height, width = self._console.get_size()
        screen_lines = self._order_console.render_screen(
            now_monotonic_ns=now_monotonic_ns, height=height, width=width
        )
        cursor_column = self._order_console.get_cursor_column(width=width)
        self._console.draw(
            screen_lines,
            cursor_at=cursor_position(screen_lines, cursor_column=cursor_column),
        )


def _orders_table(order_rows: Sequence[OrderRow], *, body_height: int) -> list[str]:
    """The open orders in a box titled with what it holds: the header, then a line per
    order, newest last, in `body_height` rows inside the box. With more orders than
    that, the box shows the newest that fit, under a line saying how many earlier ones
    are not shown. With no row to give, there is no box, only one line saying how many
    orders there are."""
    if body_height < 1:
        order_count = len(order_rows)
        return [
            f"{order_count} open {_orders_noun(order_count)}: too few rows to show them"
        ]
    if len(order_rows) <= body_height:
        shown_rows = order_rows
        not_shown_text = None
    else:
        shown_count = body_height - _NOT_SHOWN_LINE_HEIGHT
        shown_rows = order_rows[len(order_rows) - shown_count :]
        not_shown_count = len(order_rows) - shown_count
        not_shown_noun = _orders_noun(not_shown_count)
        earlier = "earlier " if shown_rows else ""
        not_shown_text = f"({not_shown_count} {earlier}open {not_shown_noun} not shown)"
    shown_ids = [
        rendering.format_client_order_id(order_row.client_order_id)
        for order_row in shown_rows
    ]
    row_cells = [
        [
            shown_id,
            _format_side(order_row.side),
            _format_price(order_row.price_e2),
            _format_quantity(order_row.quantity_e1),
            _format_quantity(order_row.filled_e1),
            _format_quantity(order_row.remaining_e1),
            _format_state(order_row.state),
        ]
        for order_row, shown_id in zip(shown_rows, shown_ids, strict=True)
    ]
    if not order_rows:
        row_cells = [[EMPTY_ROW_CELL] * len(_ORDER_HEADER_CELLS)]
    # The id fits the ids shown; every other column has room for any open order, so
    # the box keeps its width as orders come and go.
    widths = [
        max(
            len(cells[_CLIENT_ORDER_ID_COLUMN])
            for cells in [_ORDER_HEADER_CELLS, *row_cells]
        ),
        _SIDE_WIDTH,
        _PRICE_WIDTH,
        _QUANTITY_WIDTH,
        _FILLED_WIDTH,
        _REMAINING_WIDTH,
        _STATE_WIDTH,
    ]
    return box(
        _TABLE_TITLE,
        _ORDER_HEADER_CELLS,
        row_cells,
        widths,
        number_columns=_ORDER_NUMBER_COLUMNS,
        note=not_shown_text,
    )


def _trades_table(trade_rows: Sequence[TradeRow], *, body_height: int) -> list[str]:
    """The participant's recent trades in a box, newest first: the newest `body_height`
    of them. `trade_rows` holds them oldest first, as they arrived. With `body_height`
    below 1 there is no row to give, and no box at all."""
    if body_height < 1:
        return []
    shown_rows = list(reversed(trade_rows))[:body_height]
    row_cells = [
        [
            rendering.format_wall_clock(trade_row.trade_wall_clock_ns)[:_TIME_WIDTH],
            _format_side(trade_row.side),
            rendering.format_quantity(trade_row.quantity_e1),
            rendering.format_price(trade_row.price_e2),
            rendering.format_client_order_id(trade_row.client_order_id),
            trade_row.liquidity.name,
        ]
        for trade_row in shown_rows
    ]
    if not row_cells:
        row_cells = [[EMPTY_ROW_CELL] * len(_TRADE_HEADER_CELLS)]
    widths = [
        _TIME_WIDTH,
        _SIDE_WIDTH,
        _QUANTITY_WIDTH,
        _PRICE_WIDTH,
        max(
            len(cells[_TRADE_ORDER_COLUMN])
            for cells in [_TRADE_HEADER_CELLS, *row_cells]
        ),
        _LIQUIDITY_WIDTH,
    ]
    return box(
        _TRADES_TITLE,
        _TRADE_HEADER_CELLS,
        row_cells,
        widths,
        number_columns=_TRADE_NUMBER_COLUMNS,
        note=None,
    )


def _orders_noun(order_count: int) -> str:
    return "order" if order_count == 1 else "orders"


def _format_side(side: Side | None) -> str:
    if side is None:
        return _NOT_YET_HEARD
    return side.name


def _format_price(price_e2: Price | None) -> str:
    if price_e2 is None:
        return _NOT_YET_HEARD
    return rendering.format_price(price_e2)


def _format_quantity(quantity_e1: Quantity | None) -> str:
    if quantity_e1 is None:
        return _NOT_YET_HEARD
    return rendering.format_quantity(quantity_e1)


def _format_state(state: OrderState | None) -> str:
    if state is None:
        return _PENDING
    return state.name


def _status_line(
    connection_status: ConnectionStatus,
    pane: Pane,
    *,
    participant_id: ParticipantId,
    now_monotonic_ns: Nanos,
    width: int,
) -> str:
    """The status line's parts, most useful first, fitted to `width`."""
    parts = [f"p{participant_id}"]
    parts.append(_format_connection_state(connection_status))
    next_sent_sequence_number_text = _format_sequence_number_or_unknown(
        connection_status.next_sent_sequence_number
    )
    parts.append(f"next seq# {rendering.SENT_ARROW} {next_sent_sequence_number_text}")
    next_received_sequence_number_text = _format_sequence_number_or_unknown(
        connection_status.next_received_sequence_number
    )
    parts.append(
        f"next seq# {rendering.RECEIVED_ARROW} {next_received_sequence_number_text}"
    )
    last_heard_monotonic_ns = connection_status.last_heard_monotonic_ns
    if last_heard_monotonic_ns is None:
        parts.append("no messages yet")
    else:
        since_text = format_seconds_since(
            then_monotonic_ns=last_heard_monotonic_ns, now_monotonic_ns=now_monotonic_ns
        )
        parts.append(f"last recv {since_text}")
    parts.append(f"folded {pane.get_folded_count()}")
    return cropped_status_line(parts, width=width)


def _keys_line(*, width: int, unfolded: bool) -> str:
    """What the keys do, fitted to `width` as the status line is."""
    what_ctrl_f_does = "hide folded" if unfolded else "show folded"
    parts = [
        "[enter] send",
        "[up/down] history",
        f"[ctrl-f] {what_ctrl_f_does}",
        "[ctrl-q/ctrl-c] quit",
        "- 'help' lists commands",
    ]
    return cropped_status_line(parts, width=width)


def _format_connection_state(connection_status: ConnectionStatus) -> str:
    if connection_status.state is ConnectionState.CLOSED:
        if connection_status.closed_reason_code is not None:
            return f"closed: {connection_status.closed_reason_code.name}"
        if connection_status.has_logged_out:
            return "closed: logged out"
        return "closed: the venue closed the connection"
    if connection_status.is_stream_broken:
        return "unreadable: the venue's bytes no longer split into frames"
    if connection_status.state is ConnectionState.LOGGING_ON:
        return "logging on"
    if connection_status.has_logged_out:
        return "logged out, waiting for the venue to close"
    return "logged on"


def _format_sequence_number_or_unknown(sequence_number: SequenceNumber | None) -> str:
    if sequence_number is None:
        return _NOT_YET_HEARD
    return str(sequence_number)


def _edit_line_view(
    edit_line: EditLine, script: Script, *, width: int
) -> tuple[str, int]:
    """The edit line as drawn, and the column of its cursor in it.

    The line is what is typed, after `> `. With nothing typed, it is the script's next
    command, after the number of its step, and the cursor is at its end. The line is
    never longer than `width` - 1, so that a cursor after the last character stays on
    the screen. A longer line shows its start while the cursor is in that part, and
    otherwise the part that ends at the cursor.
    """
    next_command = script.get_next_command()
    if edit_line.is_empty() and next_command is not None:
        step_number = script.get_completed_step_count() + 1
        step_count = script.get_step_count()
        line = f"script {step_number}/{step_count}{_EDIT_PROMPT}{next_command}"
        cursor_column = len(line)
    else:
        line = f"{_EDIT_PROMPT}{edit_line.get_text()}"
        cursor_column = len(_EDIT_PROMPT) + edit_line.get_cursor_index()
    max_line_width = max(0, width - 1)
    start_column = max(0, cursor_column - max_line_width)
    return line[
        start_column : start_column + max_line_width
    ], cursor_column - start_column
