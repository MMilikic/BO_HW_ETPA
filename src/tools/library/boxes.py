"""Tables in boxes for the full-screen programs, and the rules for where a second box
goes.

A box is a table drawn in box-drawing lines, with its title in its top edge. A
program's screen holds one block at its top, its orders or its book. Beside that block,
or below it, is a box of recent trades, and under both is a pane that scrolls.

Lines in, lines out: nothing here holds state or knows the terminal.
"""

from collections.abc import Sequence
from dataclasses import dataclass

EMPTY_ROW_CELL = "-"
# Top edge, header, header rule, bottom edge.
BOX_FRAME_HEIGHT = 4
RECENT_TRADES_HEIGHT = 6
MIN_PANE_HEIGHT = 10

_GAP = "  "
_CELL_PADDING = 2
_SEPARATOR = "│"
_RULE = "─"
_CROSSING = "┼"
_TOP_LEFT, _TOP_RIGHT, _BOTTOM_LEFT, _BOTTOM_RIGHT = "┌", "┐", "└", "┘"
_LEFT_TEE, _RIGHT_TEE, _BOTTOM_TEE = "├", "┤", "┴"


@dataclass(frozen=True, kw_only=True)
class BoxLayout:
    """Where the box of recent trades goes, beside the block at the top or below it,
    and how many rows the block and the box each have. A box's rows are inside its
    frame; 0 is no box."""

    is_side_by_side: bool
    block_body_height: int
    trades_body_height: int


def make_box_layout(
    *,
    height_for_boxes: int,
    block_body_height: int,
    block_frame_height: int,
    trade_count: int,
    is_wide_enough_for_side_by_side: bool,
) -> BoxLayout:
    """Where the trades go, and how many rows each part gets, in `height_for_boxes`:
    the rows left once the pane has its own `MIN_PANE_HEIGHT`.

    The block at the top wants `block_body_height` rows, inside `block_frame_height`
    rows of its own frame (none for a block that is not a box). The trades want
    `RECENT_TRADES_HEIGHT` rows, or, beside the block, as many rows as the block has
    if that is more. While there are fewer trades than that, they want one row per
    trade, and while there are none, one row, of `EMPTY_ROW_CELL`.

    The trades go:

    - beside the block, when both fit the width (`is_wide_enough_for_side_by_side`);
    - otherwise below it, when that still fits in `height_for_boxes`;
    - otherwise beside it anyway, cut at the screen's edge.

    Side by side, a screen too short gives each part only the rows that fit.
    `is_wide_enough_for_side_by_side` may be judged from the two drawn at their
    side-by-side rows: a box's width depends on its rows only through an id column.
    """
    beside_height = min(
        max(trade_count, 1), max(RECENT_TRADES_HEIGHT, block_body_height)
    )
    below_height = min(max(trade_count, 1), RECENT_TRADES_HEIGHT)
    stacked_height = (
        block_frame_height + block_body_height + BOX_FRAME_HEIGHT + below_height
    )
    if not is_wide_enough_for_side_by_side and stacked_height <= height_for_boxes:
        return BoxLayout(
            is_side_by_side=False,
            block_body_height=block_body_height,
            trades_body_height=below_height,
        )
    return BoxLayout(
        is_side_by_side=True,
        block_body_height=min(
            block_body_height, max(0, height_for_boxes - block_frame_height)
        ),
        trades_body_height=min(
            beside_height, max(0, height_for_boxes - BOX_FRAME_HEIGHT)
        ),
    )


def box(
    title: str,
    header_cells: Sequence[str],
    row_cells: Sequence[Sequence[str] | str],
    widths: Sequence[int],
    *,
    number_columns: set[int],
    note: str | None = None,
) -> list[str]:
    """A table in a box: `title` in its top edge, the header, a rule, `note` if there
    is one, then the rows. Each cell has the width its column has in `widths`. The
    columns in `number_columns` are right-aligned, so that their decimals line up, and
    the rest are left-aligned; each heading is aligned as its column is. A row given
    as one string rather than cells runs across the box's whole width, cut to it."""
    spans = [_RULE * (width + _CELL_PADDING) for width in widths]
    width_inside = inner_width(widths)
    title_segment = f"{_RULE} {title} "
    rule_after_the_title = _RULE * (width_inside - len(title_segment))
    top_edge = f"{_TOP_LEFT}{title_segment}{rule_after_the_title}{_TOP_RIGHT}"
    header_rule = f"{_LEFT_TEE}{_CROSSING.join(spans)}{_RIGHT_TEE}"
    bottom_edge = f"{_BOTTOM_LEFT}{_BOTTOM_TEE.join(spans)}{_BOTTOM_RIGHT}"
    note_lines = []
    if note is not None:
        note_lines = [_full_width_line(f" {note}", width_inside)]
    row_lines = [
        _full_width_line(cells, width_inside)
        if isinstance(cells, str)
        else _table_line(cells, widths, number_columns)
        for cells in row_cells
    ]
    return [
        top_edge,
        _table_line(header_cells, widths, number_columns),
        header_rule,
        *note_lines,
        *row_lines,
        bottom_edge,
    ]


def inner_width(widths: Sequence[int]) -> int:
    """The width inside a box's edges, for columns as wide as `widths`: what a row
    given as one string can fill."""
    return len(_SEPARATOR.join(_RULE * (width + _CELL_PADDING) for width in widths))


def side_by_side(left_lines: Sequence[str], right_lines: Sequence[str]) -> list[str]:
    """Two blocks next to each other, two columns apart, the left one's width kept on
    every row, so that the right one's edges line up."""
    left_width = _width(left_lines)
    lines = []
    for row_index in range(max(len(left_lines), len(right_lines))):
        left_line = left_lines[row_index] if row_index < len(left_lines) else ""
        if row_index < len(right_lines):
            lines.append(f"{left_line.ljust(left_width)}{_GAP}{right_lines[row_index]}")
        else:
            lines.append(left_line)
    return lines


def can_fit_side_by_side(
    left_lines: Sequence[str], right_lines: Sequence[str], *, width: int
) -> bool:
    return _width(left_lines) + len(_GAP) + _width(right_lines) <= width


def _full_width_line(text: str, width: int) -> str:
    return f"{_SEPARATOR}{text.ljust(width)[:width]}{_SEPARATOR}"


def _width(lines: Sequence[str]) -> int:
    return max((len(line) for line in lines), default=0)


def _table_line(
    cells: Sequence[str], widths: Sequence[int], number_columns: set[int]
) -> str:
    aligned_cells = []
    for column, (cell, width) in enumerate(zip(cells, widths, strict=True)):
        is_number = column in number_columns
        aligned_cells.append(f"{cell:>{width}}" if is_number else f"{cell:<{width}}")
    inside_text = f" {_SEPARATOR} ".join(aligned_cells)
    return f"{_SEPARATOR} {inside_text} {_SEPARATOR}"
