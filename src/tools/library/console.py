"""The terminal, full-screen: the one place the client tools touch `curses`.

While the console is entered, it turns the terminal into a grid of characters that a
program redraws whole, and hands over each key as it is typed. When it is left, even by
Ctrl-C or an exception, it gives the terminal back as it was. What is printed while it
is entered is gone when it is left, so a program prints a failure to start before
entering. Nothing here decides what is on the screen: that is a program's view
function, which returns the lines, so that a test can read them. Keys come out as plain
strings, so a program never imports `curses` itself.

The only file in the client tools without tests: a test would need a real terminal.
It runs on Linux and macOS; Python on Windows has no `curses`.
"""

import curses
import os
import sys
import termios
from collections.abc import Sequence
from types import TracebackType
from typing import Self

_CONTROL_OFFSET = 64

ENTER = "\n"
BACKSPACE = "\b"
# Ctrl-P and Ctrl-N, so those keys work too.
UP = chr(ord("P") - _CONTROL_OFFSET)
DOWN = chr(ord("N") - _CONTROL_OFFSET)
# Each begins with Esc, so none is printable and none can be typed as text.
LEFT = "\x1b[D"
RIGHT = "\x1b[C"
HOME = "\x1b[H"
END = "\x1b[F"
DELETE = "\x1b[3~"

_ENTER_CODES = {curses.KEY_ENTER, ord("\n"), ord("\r")}
_BACKSPACE_CODES = {curses.KEY_BACKSPACE, ord("\x7f"), ord("\b")}
_KEYS_BY_ARROW_CODE = {
    curses.KEY_UP: UP,
    curses.KEY_DOWN: DOWN,
    curses.KEY_LEFT: LEFT,
    curses.KEY_RIGHT: RIGHT,
    curses.KEY_HOME: HOME,
    curses.KEY_END: END,
    curses.KEY_DC: DELETE,
}
_FIRST_PRINTABLE_CODE = ord(" ")
_LAST_PRINTABLE_CODE = ord("~")
# Tab is Ctrl-I: left out.
_CONTROL_CODES = set(range(1, 27)) - {ord("\t")}
# After Esc, curses waits this long for the rest of a key's sequence; its default is a
# second.
_ESCAPE_DELAY_MS = 25


def control_key(letter: str) -> str:
    """What `read_keys` gives for Ctrl and `letter`: the control character the terminal
    sends, Ctrl-F as "\\x06"."""
    return chr(ord(letter.upper()) - _CONTROL_OFFSET)


class Console:
    """The terminal as a full screen, while entered."""

    def __init__(self) -> None:
        self._window: curses.window | None = None

    def __enter__(self) -> Self:
        window = curses.initscr()
        try:
            # cbreak, unlike raw mode, leaves Ctrl-C interrupting the program, which is
            # how it ends.
            curses.noecho()
            curses.cbreak()
            _stop_flow_control()
            # Saved as the mode curses restores after Ctrl-Z and `fg`, or flow control
            # comes back.
            curses.def_prog_mode()
            window.keypad(True)
            window.nodelay(True)
            curses.set_escdelay(_ESCAPE_DELAY_MS)
            _hide_cursor()
        except BaseException:
            # Whatever stops the setup, the terminal is given back before the exception
            # is raised again: left half set up, the terminal would not even echo what
            # is typed.
            curses.endwin()
            raise
        self._window = window
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        window = self._get_window()
        window.keypad(False)
        curses.nocbreak()
        curses.echo()
        curses.endwin()
        self._window = None

    def fileno(self) -> int:
        """The keyboard's file descriptor, readable when a key has been typed."""
        return sys.stdin.fileno()

    def read_keys(self) -> list[str]:
        """Every key typed since the last call, oldest first, without waiting:

        - a printable character as itself;
        - Enter as `ENTER`, and Backspace as `BACKSPACE`;
        - the arrows as `UP`, `DOWN`, `LEFT` and `RIGHT`;
        - Home, End and Delete as `HOME`, `END` and `DELETE`;
        - Ctrl and a letter as `control_key` names it.

        Any other key is left out. The terminal keeps Ctrl-C, Ctrl-Z and Ctrl-\\ for
        itself: they never arrive.
        """
        window = self._get_window()
        keys: list[str] = []
        while True:
            key_code = window.getch()
            if key_code == curses.ERR:
                return keys
            if key_code in _ENTER_CODES:
                keys.append(ENTER)
            elif key_code in _BACKSPACE_CODES:
                keys.append(BACKSPACE)
            elif key_code in _KEYS_BY_ARROW_CODE:
                keys.append(_KEYS_BY_ARROW_CODE[key_code])
            elif _FIRST_PRINTABLE_CODE <= key_code <= _LAST_PRINTABLE_CODE:
                keys.append(chr(key_code))
            elif key_code in _CONTROL_CODES:
                keys.append(chr(key_code))

    def get_size(self) -> tuple[int, int]:
        """Rows and columns, as the terminal is now: it may have been resized."""
        window = self._get_window()
        # curses learns of a resize only inside a later getch, so a screen drawn
        # before then would be drawn for the old size. Ask the terminal instead.
        width, height = os.get_terminal_size()
        if curses.is_term_resized(height, width):
            curses.resizeterm(height, width)
        return window.getmaxyx()

    def draw(
        self, lines: Sequence[str], *, cursor_at: tuple[int, int] | None = None
    ) -> None:
        """The whole screen: `lines` from the top row down, each cut to the width, and
        the rows below them blank. Lines beyond the last row are left out.

        With `cursor_at`, a row and a column on the screen, the cursor is shown there,
        where the next character typed will appear; without it, the cursor is hidden.
        """
        window = self._get_window()
        height, width = window.getmaxyx()
        # Erased and redrawn whole, yet without flicker: refresh sends the terminal
        # only the characters that changed.
        window.erase()
        for row, line in enumerate(lines[:height]):
            # insstr, not addstr: addstr into the bottom-right cell moves the cursor
            # off the screen, which curses reports as an error.
            window.insstr(row, 0, line[:width])
        if cursor_at is None:
            _hide_cursor()
        else:
            cursor_row, cursor_column = cursor_at
            window.move(cursor_row, cursor_column)
            _show_cursor()
        window.refresh()

    def _get_window(self) -> curses.window:
        assert self._window is not None, "the console is used outside its `with` block"
        return self._window


def _stop_flow_control() -> None:
    """Hand Ctrl-S and Ctrl-Q to the program. The terminal otherwise keeps them, to
    pause its output and resume it: a Ctrl-S typed by mistake would freeze the screen.
    Leaving curses puts the terminal's own setting back."""
    terminal_attributes = termios.tcgetattr(sys.stdin.fileno())
    input_flags_index = 0
    terminal_attributes[input_flags_index] &= ~termios.IXON
    termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, terminal_attributes)


def _hide_cursor() -> None:
    """Hide the cursor where the terminal can; one that cannot goes on showing it."""
    try:
        curses.curs_set(0)
    except curses.error:
        return


def _show_cursor() -> None:
    """Show the cursor where the terminal can; one that cannot shows none."""
    try:
        curses.curs_set(1)
    except curses.error:
        return
