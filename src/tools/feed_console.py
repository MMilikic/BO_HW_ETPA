"""The feed listener, full-screen: the book held in place while the feed scrolls under
it.

Joins both feed channels and shows, top to bottom:

- the book the listener rebuilt from the feed, as a price ladder in a box; while the
  book cannot be drawn, the box says why;
- beside the book, or below it, the public trades heard, newest first;
- the feed scrolling underneath: a line for each datagram heard, and for each thing it
  did to the book;
- a status line;
- at the bottom, the keys.

A level changes on screen as the delta that changed it goes by, and its new total is
marked. Started late, the screen shows the book unknown, then the buffering, then the
snapshot landing and the book appearing.

Heartbeats change nothing, and nor do the messages of a snapshot heard while the book
is already synced, so they are folded: kept, counted on the status line, and hidden
until `f` shows them; `f` again hides them. A gap, an overtaken or duplicate message, a
datagram that does not decode and every change of the book's state are never folded.
Nothing ends the program but `q` or Ctrl-C.

`print_feed` prints the same, one line per message, for a log.

Simplified: a real market-data screen shows many instruments, each with its trades;
this shows the venue's one book and its trades, and every message under them.
"""

import argparse
import textwrap
import time
from collections import deque
from collections.abc import Iterable, Sequence

from protocol.messages import Delta, FeedHeartbeat, PublicTrade
from protocol.types import Nanos, Price, Side
from tools.library.boxes import (
    BOX_FRAME_HEIGHT,
    EMPTY_ROW_CELL,
    MIN_PANE_HEIGHT,
    box,
    can_fit_side_by_side,
    inner_width,
    make_box_layout,
    side_by_side,
)
from tools.library.console import Console
from tools.library.feed_listener import (
    BookUnknown,
    Channel,
    FeedEvent,
    FeedListener,
    Heard,
    NothingHeardYet,
    OvertakenOrDuplicate,
    PriceLevel,
    SnapshotComplete,
    Synced,
    Unknown,
)
from tools.library.loop import Loop
from tools.library.pane import PANE_MAX_LINES, Pane, titled_rule
from tools.library.rendering import (
    format_price,
    format_quantity,
    format_wall_clock,
    render_feed_event,
    render_spread,
)
from tools.library.status_line import (
    REDRAW_INTERVAL_MS,
    cropped_status_line,
    format_seconds_since,
)
from tools.library.transport import FeedChannelSocket, feed_interfaces
from tools.library.venue_config import load_venue_config

_UNFOLD_KEY = "f"
_QUIT_KEY = "q"

_STATUS_LINE_HEIGHT = 1
_PANE_RULE_HEIGHT = 1
_KEYS_LINE_HEIGHT = 1
_FIXED_HEIGHT = _PANE_RULE_HEIGHT + _STATUS_LINE_HEIGHT + _KEYS_LINE_HEIGHT
_BOOK_TITLE = "Book"
_BOOK_HEADER_CELLS = ["bid", "price", "ask"]
_BOOK_WIDTHS = [10, 10, 10]
_BOOK_NUMBER_COLUMNS = {
    _BOOK_HEADER_CELLS.index("bid"),
    _BOOK_HEADER_CELLS.index("price"),
}
_BOOK_PRICE_COLUMN = _BOOK_HEADER_CELLS.index("price")
# A space either side of what sits across the book's box.
_SPACE_EITHER_SIDE_WIDTH = 2
_SCREEN_ROWS_PER_BOOK_ROW = 2
_MIN_BOOK_ROWS_PER_SIDE = 5
_MIN_FEED_HEIGHT = 3
_SPREAD_HEIGHT = 1
_GAP = "┄"
_LAST_DELTA_BID_MARKER = "◂"
_LAST_DELTA_ASK_MARKER = "▸"
_PANE_TITLE = "Feed messages"
_TRADES_TITLE = "Recent Trades"
# Least needed last: a narrow screen cuts from the right.
_TRADE_HEADER_CELLS = ["UTC time", "aggressor", "quantity", "price", "trade"]
_TRADE_NUMBER_COLUMNS = {
    _TRADE_HEADER_CELLS.index("quantity"),
    _TRADE_HEADER_CELLS.index("price"),
    _TRADE_HEADER_CELLS.index("trade"),
}
_TRADE_ID_COLUMN = _TRADE_HEADER_CELLS.index("trade")
_TIME_WIDTH = len("HH:MM:SS")
_QUANTITY_WIDTH = 8
_PRICE_WIDTH = 10
_MAX_TRADES_KEPT = 100


def main() -> None:
    argparse.ArgumentParser(
        prog="feed_console",
        description="The feed listener, full-screen: the book held in place while the "
        "feed scrolls under it.",
    ).parse_args()
    config = load_venue_config()
    loop = Loop(monotonic_ns=time.monotonic_ns, cycle_timeout_ms=REDRAW_INTERVAL_MS)
    try:
        incremental_interface_name, snapshot_interface_name, fallback_warnings = (
            feed_interfaces(
                configured_incremental_interface_name=config.incremental_interface_name,
                configured_snapshot_interface_name=config.snapshot_interface_name,
            )
        )
        for fallback_warning in fallback_warnings:
            print(fallback_warning, flush=True)
        incremental_socket = FeedChannelSocket(
            group=config.incremental_group,
            port=config.incremental_port,
            interface=incremental_interface_name,
        )
        snapshot_socket = FeedChannelSocket(
            group=config.snapshot_group,
            port=config.snapshot_port,
            interface=snapshot_interface_name,
        )
    except OSError as error:
        print(f"cannot join the feed: {error}; Ctrl-C ends feed_console", flush=True)
        loop.run(on_cycle=lambda now_monotonic_ns: None)
        return
    with Console() as console:
        program = _FeedConsoleProgram(
            console=console,
            loop=loop,
            fallback_warnings=fallback_warnings,
            tick_size_e2=config.instrument.tick_size_e2,
        )
        loop.watch(
            incremental_socket.fileno(),
            lambda: program.enqueue_datagrams(
                Channel.INCREMENTAL, incremental_socket.receive()
            ),
        )
        loop.watch(
            snapshot_socket.fileno(),
            lambda: program.enqueue_datagrams(
                Channel.SNAPSHOT, snapshot_socket.receive()
            ),
        )
        loop.watch(console.fileno(), program.on_keys)
        loop.run(program.on_cycle)
    incremental_socket.close()
    snapshot_socket.close()


def hear(
    listener: FeedListener,
    pane: Pane,
    *,
    channel: Channel,
    datagram: bytes,
    now_monotonic_ns: Nanos,
) -> list[FeedEvent]:
    """Hand one datagram to the listener, add its lines to the pane, folded as the
    module says, and return its feed events. Folding is judged by the book's state as
    the datagram arrived."""
    was_book_synced = isinstance(listener.get_book_state(), Synced)
    if channel == Channel.INCREMENTAL:
        feed_events = listener.receive_incremental(datagram, now_monotonic_ns)
    else:
        feed_events = listener.receive_snapshot(datagram, now_monotonic_ns)
    for feed_event in feed_events:
        is_folded = _is_folded(feed_event, was_book_synced=was_book_synced)
        for line in render_feed_event(feed_event):
            pane.add(line, folded=is_folded)
    return feed_events


def new_public_trades(
    feed_events: Sequence[FeedEvent], *, recent_trades: Iterable[PublicTrade]
) -> list[PublicTrade]:
    """The public trades among one datagram's `feed_events` that `recent_trades` does
    not already hold. A duplicate repeats a trade, and its `trade_id` says so; an
    overtaken one is a trade all the same, heard late, and is kept."""
    known_trade_ids = {trade.trade_id for trade in recent_trades}
    return [
        feed_event.message
        for feed_event in feed_events
        if isinstance(feed_event, Heard)
        and isinstance(feed_event.message, PublicTrade)
        and feed_event.message.trade_id not in known_trade_ids
    ]


def marked_delta(
    feed_events: Sequence[FeedEvent], *, last_delta: Delta | None
) -> Delta | None:
    """The delta whose total the book marks, after one datagram's `feed_events`:

    - the datagram's Delta, unless the feed events say it was overtaken or a duplicate,
      and so not applied;
    - none, once the feed events say the book is unknown;
    - otherwise `last_delta`, still.
    """
    was_applied = not any(
        isinstance(feed_event, OvertakenOrDuplicate) for feed_event in feed_events
    )
    for feed_event in feed_events:
        if isinstance(feed_event, BookUnknown):
            last_delta = None
        elif isinstance(feed_event, Heard) and isinstance(feed_event.message, Delta):
            if was_applied:
                last_delta = feed_event.message
    return last_delta


def feed_screen(
    listener: FeedListener,
    pane: Pane,
    *,
    trades: Sequence[PublicTrade],
    last_delta: Delta | None,
    now_monotonic_ns: Nanos,
    height: int,
    width: int,
    unfolded: bool,
    tick_size_e2: Price,
) -> list[str]:
    """Every line the screen shows, top to bottom: `height` lines, each at most `width`
    long. They are:

    - the book box and the trades, placed by `make_box_layout`;
    - a titled rule;
    - the pane's newest lines;
    - the status line and the keys.

    On a screen too short for all of it, the lines at the top go first, so the status
    line and the keys are kept. `last_delta`'s total is marked; the book's gaps and
    spread are counted in ticks of `tick_size_e2`.
    """
    side_height = _side_height(height)
    book_lines = _book_box(
        listener,
        side_height=side_height,
        last_delta=last_delta,
        tick_size_e2=tick_size_e2,
    )
    book_body_height = 2 * side_height + _SPREAD_HEIGHT
    widest_layout = make_box_layout(
        height_for_boxes=height,
        block_body_height=book_body_height,
        block_frame_height=BOX_FRAME_HEIGHT,
        trade_count=len(trades),
        is_wide_enough_for_side_by_side=True,
    )
    layout = make_box_layout(
        height_for_boxes=max(0, height - _FIXED_HEIGHT - MIN_PANE_HEIGHT),
        block_body_height=book_body_height,
        block_frame_height=BOX_FRAME_HEIGHT,
        trade_count=len(trades),
        is_wide_enough_for_side_by_side=can_fit_side_by_side(
            book_lines,
            _trades_table(trades, body_height=max(1, widest_layout.trades_body_height)),
            width=width,
        ),
    )
    # The book keeps its own rows, not make_box_layout's: here the book comes first.
    trades_body_height = layout.trades_body_height
    if layout.is_side_by_side:
        trades_body_height = min(
            max(trades_body_height, widest_layout.trades_body_height), book_body_height
        )
    trade_lines = _trades_table(trades, body_height=trades_body_height)
    if layout.is_side_by_side:
        top_lines = side_by_side(book_lines, trade_lines)
    else:
        top_lines = [*book_lines, *trade_lines]
    status_line = _status_line(
        listener,
        pane,
        now_monotonic_ns=now_monotonic_ns,
        width=width,
    )
    rule = titled_rule(_PANE_TITLE, width=width)
    pane_height = height - len(top_lines) - _FIXED_HEIGHT
    pane_lines = pane.get_visible_lines(pane_height, unfolded=unfolded)
    blank_lines = [""] * (pane_height - len(pane_lines))
    keys_line = _keys_line(width=width, unfolded=unfolded)
    screen_lines = [
        *top_lines,
        rule,
        *pane_lines,
        *blank_lines,
        status_line,
        keys_line,
    ]
    kept_lines = screen_lines[len(screen_lines) - height :]
    return [line[:width] for line in kept_lines]


class _FeedConsoleProgram:
    """The program the loop calls each cycle. The `fallback_warnings` are the pane's
    first lines, never folded: printed before the screen takes over, they would be wiped
    at once."""

    def __init__(
        self,
        *,
        console: Console,
        loop: Loop,
        fallback_warnings: list[str],
        tick_size_e2: Price,
    ) -> None:
        self._console = console
        self._loop = loop
        self._tick_size_e2 = tick_size_e2
        self._listener = FeedListener()
        self._pane = Pane(max_lines=PANE_MAX_LINES)
        for warning in fallback_warnings:
            self._pane.add(warning, folded=False)
        self._trades: deque[PublicTrade] = deque(maxlen=_MAX_TRADES_KEPT)
        self._last_delta: Delta | None = None
        self._is_unfolded = False
        self._datagrams_this_cycle: list[tuple[Channel, bytes]] = []

    def enqueue_datagrams(self, channel: Channel, datagrams: list[bytes]) -> None:
        """Queue what a channel's socket received, to be heard at this cycle's time."""
        for datagram in datagrams:
            self._datagrams_this_cycle.append((channel, datagram))

    def on_keys(self) -> None:
        for key in self._console.read_keys():
            if key == _UNFOLD_KEY:
                self._is_unfolded = not self._is_unfolded
            elif key == _QUIT_KEY:
                self._loop.stop()

    def on_cycle(self, now_monotonic_ns: Nanos) -> None:
        for channel, datagram in self._datagrams_this_cycle:
            feed_events = hear(
                self._listener,
                self._pane,
                channel=channel,
                datagram=datagram,
                now_monotonic_ns=now_monotonic_ns,
            )
            self._trades.extend(
                new_public_trades(feed_events, recent_trades=self._trades)
            )
            self._last_delta = marked_delta(feed_events, last_delta=self._last_delta)
        self._datagrams_this_cycle = []
        height, width = self._console.get_size()
        screen_lines = feed_screen(
            self._listener,
            self._pane,
            trades=list(self._trades),
            last_delta=self._last_delta,
            now_monotonic_ns=now_monotonic_ns,
            height=height,
            width=width,
            unfolded=self._is_unfolded,
            tick_size_e2=self._tick_size_e2,
        )
        self._console.draw(screen_lines)


def _trades_table(trades: Sequence[PublicTrade], *, body_height: int) -> list[str]:
    """The public trades in a box, newest first: the newest `body_height` of them.
    `trades` holds them oldest first, as they arrived. With `body_height` below 1 there
    is no row to give, and no box."""
    if body_height < 1:
        return []
    row_cells = [
        [
            format_wall_clock(trade.trade_wall_clock_ns)[:_TIME_WIDTH],
            trade.aggressor_side.name,
            format_quantity(trade.quantity_e1),
            format_price(trade.price_e2),
            str(trade.trade_id),
        ]
        for trade in list(reversed(trades))[:body_height]
    ]
    if not row_cells:
        row_cells = [[EMPTY_ROW_CELL] * len(_TRADE_HEADER_CELLS)]
    widths = [
        _TIME_WIDTH,
        len("aggressor"),
        _QUANTITY_WIDTH,
        _PRICE_WIDTH,
        max(
            len(cells[_TRADE_ID_COLUMN]) for cells in [_TRADE_HEADER_CELLS, *row_cells]
        ),
    ]
    return box(
        _TRADES_TITLE,
        _TRADE_HEADER_CELLS,
        row_cells,
        widths,
        number_columns=_TRADE_NUMBER_COLUMNS,
    )


def _is_folded(feed_event: FeedEvent, *, was_book_synced: bool) -> bool:
    if isinstance(feed_event, Heard):
        if isinstance(feed_event.message, FeedHeartbeat):
            return True
        is_a_snapshot_message = feed_event.channel == Channel.SNAPSHOT
        return is_a_snapshot_message and was_book_synced
    if isinstance(feed_event, SnapshotComplete):
        return was_book_synced
    return False


def _side_height(height: int) -> int:
    """How many rows each side of the book gets on a screen `height` high. It is about
    half the screen, and at least `_MIN_BOOK_ROWS_PER_SIDE`, unless the screen is too
    small to hold that and `_MIN_FEED_HEIGHT` rows of the feed; then fewer, but always
    at least one, for the side's best level."""
    frame_and_spread_height = BOX_FRAME_HEIGHT + _SPREAD_HEIGHT
    half_screen_side_height = (
        height // _SCREEN_ROWS_PER_BOOK_ROW - frame_and_spread_height
    ) // 2
    max_side_height = (
        height - _FIXED_HEIGHT - _MIN_FEED_HEIGHT - frame_and_spread_height
    ) // 2
    return max(
        1, min(max(_MIN_BOOK_ROWS_PER_SIDE, half_screen_side_height), max_side_height)
    )


def _book_box(
    listener: FeedListener,
    *,
    side_height: int,
    last_delta: Delta | None,
    tick_size_e2: Price,
) -> list[str]:
    """The book as a ladder in a box, `side_height` a side: asks above the spread
    row, bids below, a bid's total left of its price and an ask's right, so the book
    mirrors around its prices. With no book, the same box says why."""
    body_height = 2 * side_height + _SPREAD_HEIGHT
    book_state = listener.get_book_state()
    if not isinstance(book_state, Synced):
        return _book_frame(
            _why_not_rows(_why_the_book_is_unknown(book_state), body_height)
        )
    marked_side_and_price_e2 = (
        None if last_delta is None else (last_delta.side, last_delta.price_e2)
    )
    ask_rows = _side_rows(
        listener.get_asks(),
        Side.SELL,
        side_height,
        marked_side_and_price_e2=marked_side_and_price_e2,
        tick_size_e2=tick_size_e2,
    )
    bid_rows = _side_rows(
        listener.get_bids(),
        Side.BUY,
        side_height,
        marked_side_and_price_e2=marked_side_and_price_e2,
        tick_size_e2=tick_size_e2,
    )
    empty_row = ["", "", ""]
    padded_ask_rows = [empty_row] * (side_height - len(ask_rows)) + list(
        reversed(ask_rows)
    )
    padded_bid_rows = bid_rows + [empty_row] * (side_height - len(bid_rows))
    spread_row = _spread_row(
        listener.get_bids(), listener.get_asks(), tick_size_e2=tick_size_e2
    )
    return _book_frame([*padded_ask_rows, spread_row, *padded_bid_rows])


def _book_frame(rows: Sequence[Sequence[str] | str]) -> list[str]:
    return box(
        _BOOK_TITLE,
        _BOOK_HEADER_CELLS,
        rows,
        _BOOK_WIDTHS,
        number_columns=_BOOK_NUMBER_COLUMNS,
    )


def _side_rows(
    levels: Sequence[PriceLevel],
    side: Side,
    height: int,
    *,
    marked_side_and_price_e2: tuple[Side, Price] | None,
    tick_size_e2: Price,
) -> list[list[str]]:
    """One side's rows, from the spread outward: its levels, best first, with a row
    for each gap between two of them, in at most `height` rows. A gap is shown only
    with the level beyond it."""
    side_rows: list[list[str]] = []
    previous_level: PriceLevel | None = None
    for level in levels:
        empty_price_count = (
            None
            if previous_level is None
            else _empty_price_count(previous_level, level, tick_size_e2=tick_size_e2)
        )
        height_needed = 1 if not empty_price_count else 2
        if len(side_rows) + height_needed > height:
            break
        if empty_price_count:
            side_rows.append(["", _format_gap(empty_price_count), ""])
        side_rows.append(
            _level_row(
                level,
                side,
                is_marked=marked_side_and_price_e2 == (side, level.price_e2),
            )
        )
        previous_level = level
    return side_rows


def _level_row(level: PriceLevel, side: Side, *, is_marked: bool) -> list[str]:
    quantity = format_quantity(level.total_quantity_e1)
    price = format_price(level.price_e2)
    if side is Side.BUY:
        bid_cell = f"{_LAST_DELTA_BID_MARKER} {quantity}" if is_marked else quantity
        return [bid_cell, price, ""]
    ask_cell = f"{quantity} {_LAST_DELTA_ASK_MARKER}" if is_marked else quantity
    return ["", price, ask_cell]


def _empty_price_count(
    nearer_level: PriceLevel, further_level: PriceLevel, *, tick_size_e2: Price
) -> int:
    """How many prices on the tick lie between two levels of one side."""
    tick_count_apart = (
        abs(further_level.price_e2 - nearer_level.price_e2) // tick_size_e2
    )
    return max(0, tick_count_apart - 1)


def _format_gap(empty_price_count: int) -> str:
    return f"{_GAP} {empty_price_count} {_GAP}".center(_BOOK_WIDTHS[_BOOK_PRICE_COLUMN])


def _spread_row(
    bids: Sequence[PriceLevel], asks: Sequence[PriceLevel], *, tick_size_e2: Price
) -> str:
    """The row between the two sides, across the box, a space either side of the
    spread."""
    spread = render_spread(
        bids,
        asks,
        tick_size_e2=tick_size_e2,
        max_width=inner_width(_BOOK_WIDTHS) - _SPACE_EITHER_SIDE_WIDTH,
    )
    return f" {spread} ".center(inner_width(_BOOK_WIDTHS), _GAP)


def _why_not_rows(reason: str, body_height: int) -> list[str]:
    """The reason there is no book, wrapped across the box's middle rows."""
    width = inner_width(_BOOK_WIDTHS) - _SPACE_EITHER_SIDE_WIDTH
    wrapped_lines = [f" {line}" for line in textwrap.wrap(reason, width)][:body_height]
    height_above = (body_height - len(wrapped_lines)) // 2
    return (
        [""] * height_above
        + wrapped_lines
        + [""] * (body_height - height_above - len(wrapped_lines))
    )


def _why_the_book_is_unknown(book_state: NothingHeardYet | Unknown) -> str:
    if isinstance(book_state, NothingHeardYet):
        return "no book: nothing heard on the incremental channel yet"
    # In the same words the pane showed for the BookUnknown that made this state.
    book_unknown = BookUnknown(
        reason=book_state.reason,
        at=book_state.at,
        anchor=book_state.anchor,
    )
    return "; ".join(line.strip() for line in render_feed_event(book_unknown))


def _status_line(
    listener: FeedListener,
    pane: Pane,
    *,
    now_monotonic_ns: Nanos,
    width: int,
) -> str:
    """The status line's parts, most useful first, fitted to `width`. With a synced
    book, it opens with the incremental message the book is up to. With an unknown
    one, the number of the last incremental message heard goes at the end, and the
    book's box says why the book is unknown."""
    last_heartbeat_monotonic_ns = listener.get_last_heartbeat_monotonic_ns()
    last_snapshot_monotonic_ns = listener.get_last_snapshot_monotonic_ns()
    last_incremental_sequence_number = listener.get_last_sequence_number(
        Channel.INCREMENTAL
    )
    parts = []
    is_synced = isinstance(listener.get_book_state(), Synced)
    if is_synced:
        assert last_incremental_sequence_number is not None, (
            "a book synced from nothing heard"
        )
        parts.append(f"book synced at inc# {last_incremental_sequence_number}")
    else:
        parts.append("no book")
    parts.append(f"gaps {listener.get_gap_count()}")
    parts.append(
        f"overtaken or duplicate {listener.get_overtaken_or_duplicate_count()}"
    )
    parts.append(f"folded {pane.get_folded_count()}")
    if last_heartbeat_monotonic_ns is None:
        parts.append("heartbeat none yet")
    else:
        since_text = format_seconds_since(
            then_monotonic_ns=last_heartbeat_monotonic_ns,
            now_monotonic_ns=now_monotonic_ns,
        )
        parts.append(f"heartbeat {since_text}")
    if last_snapshot_monotonic_ns is None:
        parts.append("snapshot none yet")
    else:
        since_text = format_seconds_since(
            then_monotonic_ns=last_snapshot_monotonic_ns,
            now_monotonic_ns=now_monotonic_ns,
        )
        parts.append(f"snapshot {since_text}")
    if not is_synced:
        if last_incremental_sequence_number is None:
            parts.append("last inc# none yet")
        else:
            parts.append(f"last inc# {last_incremental_sequence_number}")
    return cropped_status_line(parts, width=width)


def _keys_line(*, width: int, unfolded: bool) -> str:
    """What the keys do, fitted to `width` as the status line is."""
    what_f_does = "hide folded" if unfolded else "show folded"
    return cropped_status_line([f"[f] {what_f_does}", "[q/ctrl-c] quit"], width=width)
