"""The scrolling pane of a full-screen program: the newest lines, under whatever the
program holds in place above them.

Folding is the full-screen programs' answer to noise. A line added as folded, such as
a heartbeat, is kept and counted but left out of what the pane shows until the program
asks for the folded lines too: folded, never discarded, and one key shows them. The pane
keeps at most `max_lines`, so a program left running for hours holds a bounded amount.
Folded lines go first when the pane is full, or an idle venue's heartbeats would push
out every line worth seeing.

A model: lines in, lines out. It knows nothing of the terminal; the program decides
how many rows the pane gets.
"""

from collections import deque
from dataclasses import dataclass

# Far more than any screen shows.
PANE_MAX_LINES = 1_000

_RULE = "─"
_RULE_LEAD_WIDTH = 3


def titled_rule(title: str, *, width: int) -> str:
    """A line across the width with `title` near its start: `─── Messages sent and
    received ───…`. Cut to `width`."""
    legend = f"{_RULE * _RULE_LEAD_WIDTH} {title} "
    return (legend + _RULE * max(0, width - len(legend)))[:width]


@dataclass(frozen=True, kw_only=True)
class _PaneLine:
    text: str
    is_folded: bool


class Pane:
    """The newest lines added, at most `max_lines` of them, which is at least 1."""

    def __init__(self, max_lines: int) -> None:
        self._max_lines = max_lines
        self._lines: deque[_PaneLine] = deque()
        self._folded_count = 0

    def add(self, line: str, *, folded: bool) -> None:
        """Add `line` as the newest. Beyond `max_lines`, the oldest folded line is
        dropped, or, with none folded, the oldest line."""
        if len(self._lines) == self._max_lines:
            self._drop_one()
        self._lines.append(_PaneLine(text=line, is_folded=folded))
        if folded:
            self._folded_count += 1

    def get_visible_lines(self, height: int, *, unfolded: bool) -> list[str]:
        """The newest lines that fit in `height`, the newest last. The folded lines are
        left out, and take no row, unless `unfolded`."""
        visible_lines: list[str] = []
        for pane_line in reversed(self._lines):
            if len(visible_lines) >= height:
                break
            if unfolded or not pane_line.is_folded:
                visible_lines.append(pane_line.text)
        visible_lines.reverse()
        return visible_lines

    def get_folded_count(self) -> int:
        """How many of the lines kept are folded."""
        return self._folded_count

    def _drop_one(self) -> None:
        for index, pane_line in enumerate(self._lines):
            if pane_line.is_folded:
                del self._lines[index]
                self._folded_count -= 1
                return
        self._lines.popleft()
