"""Print a journal: every command the venue sequenced, one line each, in the order the
engine handled them.

It reads the journal alone, so the venue need not be running, and imports nothing of the
venue but the journal's format and `exchange.rendering`'s formatters, which even a
half-built venue has. A record that does not read is printed where it is, with its
offset and its bytes, and the rest still prints.
The exit status says whether the whole file reads (`exit_status`), or is 2 for a
mistake on the command line.

Simplified: it reads the whole journal before printing a line. A real venue's journal
runs to gigabytes, and its tools stream it, and can follow one as it grows.
"""

import argparse
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, fields
from enum import IntEnum
from pathlib import Path
from typing import assert_never

from exchange.commands import (
    CancelOrder,
    Command,
    MassCancel,
    ModifyOrder,
    NewOrder,
)
from exchange.journal import (
    RECORD_TYPES,
    DamagedHeader,
    DamagedRecord,
    JournalEntry,
    JournalHeader,
    Record,
    TornRecord,
    UnsplittableRest,
    decode_journal_entries,
)
from exchange.rendering import format_client_order_id, format_price, format_quantity
from protocol.types import (
    MARKET_ORDER_PRICE_E2,
    NO_CLIENT_ORDER_ID,
    Nanos,
    OrderType,
    ParticipantId,
)

DEFAULT_JOURNAL_PATH = Path("journal.bin")

COMMAND_NAMES: tuple[tuple[type[Command], str], ...] = (
    (NewOrder, "NewOrder"),
    (CancelOrder, "CancelOrder"),
    (ModifyOrder, "ModifyOrder"),
    (MassCancel, "MassCancel"),
)

_SEQUENCE_NUMBER_LABEL = "seq#"
_SEQUENCED_LABEL = "sequenced UTC"
_QUEUE_WAIT_LABEL = "queue wait"
_PARTICIPANT_LABEL = "part"
_REQUEST_ID_LABEL = "req"
_COMMAND_LABEL = "command"
_FIELDS_LABEL = "fields"

_TIME_OF_DAY_WIDTH = len("14:03:22.123456789")
_QUEUE_WAIT_WIDTH = len("-0.000004211")
_PARTICIPANT_WIDTH = len(_PARTICIPANT_LABEL)
_REQUEST_ID_WIDTH = len(_REQUEST_ID_LABEL)
_COMMAND_WIDTH = max(len(name) for _, name in COMMAND_NAMES)
_COLUMN_GAP = "  "

_HEX_BYTES_PER_LINE = 16
_HEX_OFFSET_WIDTH = 8
_MAX_UNSPLITTABLE_BYTES_SHOWN = 16
_NANOSECONDS_PER_SECOND = 1_000_000_000

# received_wall_clock_ns shows only inside the queue wait.
_FIELD_NAMES_SHOWN_IN_COLUMNS = {
    "engine_sequence_number",
    "sequenced_wall_clock_ns",
    "participant_id",
    "received_wall_clock_ns",
    "request_id",
}

_WHAT_A_REPLAY_DOES = "the engine never saw it"


@dataclass(frozen=True, kw_only=True)
class Options:
    journal_path: Path
    participant_id: ParticipantId | None
    command_name: str | None
    is_json: bool
    is_config_printed: bool


def main(*, default_journal_path: Path = DEFAULT_JOURNAL_PATH) -> None:
    options = parse_arguments(sys.argv[1:], default_journal_path=default_journal_path)
    entries = decode_journal_entries(options.journal_path.read_bytes())
    for line in journal_lines(entries, options):
        print(line)
    sys.exit(exit_status(entries))


def parse_arguments(arguments: Sequence[str], *, default_journal_path: Path) -> Options:
    """The options the command line asks for. For arguments it cannot take, such as a
    journal that is not there, it prints why and exits with status 2."""
    parser = argparse.ArgumentParser(
        prog="print_journal",
        description="Print a journal: every command the venue sequenced, one line "
        "each, in the sequencer's order.",
    )
    parser.add_argument(
        "journal",
        nargs="?",
        type=Path,
        default=default_journal_path,
        help=f"the journal to read (default {default_journal_path})",
    )
    parser.add_argument(
        "--participant",
        "-p",
        type=int,
        action="append",
        metavar="N",
        help="only the records of participant N; damage always prints",
    )
    command_names = [command_name for _, command_name in COMMAND_NAMES]
    parser.add_argument(
        "--command",
        choices=command_names,
        action="append",
        metavar="NAME",
        help=f"only the records of one command, by the name in the command column: "
        f"{', '.join(command_names)}; damage always prints",
    )
    parser.add_argument(
        "--json",
        "-j",
        action="store_true",
        help="each entry as JSON, every value exactly as stored",
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="also print the configuration the venue ran under",
    )
    parsed_arguments = parser.parse_args(arguments)
    if not parsed_arguments.journal.is_file():
        parser.error(f"no journal at {parsed_arguments.journal}")
    # A filter given twice is a usage error: which of the two was meant is a guess.
    for flag, values in [
        ("--participant", parsed_arguments.participant),
        ("--command", parsed_arguments.command),
    ]:
        if values is not None and len(values) > 1:
            parser.error(f"{flag} can be given at most once")
    participant_id = (
        None
        if parsed_arguments.participant is None
        else parsed_arguments.participant[0]
    )
    command_name = (
        None if parsed_arguments.command is None else parsed_arguments.command[0]
    )
    return Options(
        journal_path=parsed_arguments.journal,
        participant_id=participant_id,
        command_name=command_name,
        is_json=parsed_arguments.json,
        is_config_printed=parsed_arguments.print_config,
    )


def journal_lines(entries: Sequence[JournalEntry], options: Options) -> list[str]:
    if options.is_json:
        return _json_lines(entries, options)
    return _listing_lines(entries, options)


def exit_status(entries: Sequence[JournalEntry]) -> int:
    """0 if the whole journal reads, and 1 if part of it is damaged. A torn last record
    still gives 0: the rest reads.
    """
    for entry in entries:
        if isinstance(entry, DamagedHeader | DamagedRecord | UnsplittableRest):
            return 1
    return 0


def _listing_lines(entries: Sequence[JournalEntry], options: Options) -> list[str]:
    sequence_number_width = _sequence_number_width(entries)
    lines: list[str] = []
    date_shown: str | None = None
    is_column_header_shown = False
    for entry in entries:
        if isinstance(entry, JournalHeader):
            lines.extend(_header_lines(entry, options))
            continue
        if isinstance(entry, DamagedHeader):
            lines.append(f"DAMAGED header: {entry.problem}")
            lines.extend(_hex_lines(entry.offset, entry.undecoded_bytes))
            continue
        if isinstance(entry, Record):
            if not _is_shown(entry.command, options):
                continue
            date = _format_date(entry.command.sequenced_wall_clock_ns)
            if date != date_shown:
                lines.append(f"date {date}")
                date_shown = date
        if not is_column_header_shown:
            lines.append(_column_header(sequence_number_width))
            is_column_header_shown = True
        lines.extend(_entry_lines(entry, sequence_number_width))
    return lines


def _header_lines(header: JournalHeader, options: Options) -> list[str]:
    summary = (
        f"journal format {header.format_version}, configuration "
        f"{header.config_length_in_bytes} bytes"
    )
    if not options.is_config_printed:
        return [f"{summary}; --print-config shows it"]
    stored_config = json.loads(header.config_json)
    config_lines = json.dumps(stored_config, indent=2).splitlines()
    return [f"{summary}:", *config_lines]


def _column_header(sequence_number_width: int) -> str:
    labels = [
        _SEQUENCE_NUMBER_LABEL.rjust(sequence_number_width),
        _SEQUENCED_LABEL.ljust(_TIME_OF_DAY_WIDTH),
        _QUEUE_WAIT_LABEL.ljust(_QUEUE_WAIT_WIDTH),
        _PARTICIPANT_LABEL.ljust(_PARTICIPANT_WIDTH),
        _REQUEST_ID_LABEL.rjust(_REQUEST_ID_WIDTH),
        _COMMAND_LABEL.ljust(_COMMAND_WIDTH),
        _FIELDS_LABEL,
    ]
    return _COLUMN_GAP.join(labels)


def _entry_lines(
    entry: Record | DamagedRecord | TornRecord | UnsplittableRest,
    sequence_number_width: int,
) -> list[str]:
    if isinstance(entry, Record):
        return [_command_line(entry.command, sequence_number_width)]
    if isinstance(entry, DamagedRecord):
        damage_line = _damage_line(
            entry.offset, "DAMAGED", entry.problem, sequence_number_width
        )
        return [damage_line, *_hex_lines(entry.offset, entry.undecoded_bytes)]
    if isinstance(entry, TornRecord):
        torn_line = _damage_line(
            entry.offset, "TORN", _render_torn(entry), sequence_number_width
        )
        return [torn_line, *_hex_lines(entry.offset, entry.undecoded_bytes)]
    if isinstance(entry, UnsplittableRest):
        damage_line = _damage_line(
            entry.offset, "DAMAGED", _render_unsplittable(entry), sequence_number_width
        )
        bytes_shown = entry.undecoded_bytes[:_MAX_UNSPLITTABLE_BYTES_SHOWN]
        return [damage_line, *_hex_lines(entry.offset, bytes_shown)]
    assert_never(entry)


def _command_line(command: Command, sequence_number_width: int) -> str:
    columns = [
        str(command.engine_sequence_number).rjust(sequence_number_width),
        _format_time_of_day(command.sequenced_wall_clock_ns),
        _format_queue_wait(command).rjust(_QUEUE_WAIT_WIDTH),
        f"p{command.participant_id}".ljust(_PARTICIPANT_WIDTH),
        _request_id_text(command).rjust(_REQUEST_ID_WIDTH),
        _COMMAND_NAMES_BY_COMMAND_CLASS[type(command)].ljust(_COMMAND_WIDTH),
        " ".join(_command_fields(command)),
    ]
    return _COLUMN_GAP.join(columns).rstrip()


def _request_id_text(command: Command) -> str:
    """The request id column's text: empty for a command that no request asked for."""
    return str(command.request_id)


def _command_fields(command: Command) -> list[str]:
    """The command's own fields, each formatted by what its name says it holds. A
    scaled value has its scale applied and is shown under its name without the
    suffix."""
    shown_fields = []
    for field in fields(command):
        if field.name in _FIELD_NAMES_SHOWN_IN_COLUMNS or _is_left_out(
            command, field.name
        ):
            continue
        shown_fields.append(_format_field(field.name, getattr(command, field.name)))
    return shown_fields


def _is_left_out(command: Command, field_name: str) -> bool:
    """Whether `field_name` is the price of a market order and holds
    MARKET_ORDER_PRICE_E2. A market order with any other price shows it, since that
    price is why the order was refused."""
    return (
        isinstance(command, NewOrder)
        and command.order_type is OrderType.MARKET
        and field_name == "price_e2"
        and command.price_e2 == MARKET_ORDER_PRICE_E2
    )


def _format_field(name: str, value: object) -> str:
    if isinstance(value, IntEnum):
        return value.name
    if isinstance(value, bool):
        flag = "yes" if value else "no"
        return f"{name}={flag}"
    if isinstance(value, bytes):
        # Only a client that sent no id leaves it empty, and printed as nothing it would
        # vanish from the line. A valid id never holds a parenthesis.
        if value == NO_CLIENT_ORDER_ID:
            return "(none)"
        return format_client_order_id(value)
    assert isinstance(value, int), f"{name} holds {value!r}, which no record field can"
    if name == "instrument_id":
        return f"i{value}"
    if name.endswith("_e2"):
        return f"{name.removesuffix('_e2')}={format_price(value)}"
    if name.endswith("_e1"):
        return f"{name.removesuffix('_e1')}={format_quantity(value)}"
    raise ValueError(f"{name}: a command field this does not know how to print")


def _damage_line(
    offset: int, marker: str, text: str, sequence_number_width: int
) -> str:
    """The offset where the sequence number would be, the marker in the command column,
    then what is wrong."""
    widths_before_the_command = [
        sequence_number_width,
        _TIME_OF_DAY_WIDTH,
        _QUEUE_WAIT_WIDTH,
        _PARTICIPANT_WIDTH,
        _REQUEST_ID_WIDTH,
    ]
    gap_count_before_the_command = len(widths_before_the_command) - 1
    width_before_the_command = sum(
        widths_before_the_command
    ) + gap_count_before_the_command * len(_COLUMN_GAP)
    columns = [
        f"offset {offset}".ljust(width_before_the_command),
        marker.ljust(_COMMAND_WIDTH),
        text,
    ]
    return _COLUMN_GAP.join(columns)


def _render_torn(torn_record: TornRecord) -> str:
    if torn_record.record_type is None or torn_record.length_in_bytes is None:
        return (
            f"{len(torn_record.undecoded_bytes)} bytes, its header cut short; "
            f"{_WHAT_A_REPLAY_DOES}"
        )
    class_name = _CLASS_NAMES_BY_RECORD_TYPE[torn_record.record_type]
    return (
        f"{len(torn_record.undecoded_bytes)} of {torn_record.length_in_bytes} bytes, "
        f"type {torn_record.record_type} {class_name}; {_WHAT_A_REPLAY_DOES}"
    )


def _render_unsplittable(unsplittable_rest: UnsplittableRest) -> str:
    return (
        f"{unsplittable_rest.problem}; the {len(unsplittable_rest.undecoded_bytes)} "
        f"bytes from here cannot be split into records"
    )


def _hex_lines(offset: int, raw: bytes) -> list[str]:
    """The bytes as hex, each line starting with the offset of its first byte."""
    lines = []
    for start in range(0, len(raw), _HEX_BYTES_PER_LINE):
        chunk = raw[start : start + _HEX_BYTES_PER_LINE]
        offset_text = str(offset + start).rjust(_HEX_OFFSET_WIDTH)
        lines.append(f"{offset_text}: {chunk.hex(' ')}")
    return lines


def _sequence_number_width(entries: Sequence[JournalEntry]) -> int:
    widths = [
        len(str(entry.command.engine_sequence_number))
        for entry in entries
        if isinstance(entry, Record)
    ]
    return max([len(_SEQUENCE_NUMBER_LABEL), *widths])


def _is_shown(command: Command, options: Options) -> bool:
    if options.participant_id is not None:
        if command.participant_id != options.participant_id:
            return False
    if options.command_name is not None:
        if _COMMAND_NAMES_BY_COMMAND_CLASS[type(command)] != options.command_name:
            return False
    return True


def _format_time_of_day(wall_clock_timestamp_ns: Nanos) -> str:
    """The time of day in UTC, to the nanosecond, by integer arithmetic."""
    wall_clock_seconds, nanoseconds = divmod(
        wall_clock_timestamp_ns, _NANOSECONDS_PER_SECOND
    )
    time_of_day = time.strftime("%H:%M:%S", time.gmtime(wall_clock_seconds))
    return f"{time_of_day}.{nanoseconds:09d}"


def _format_date(wall_clock_timestamp_ns: Nanos) -> str:
    wall_clock_seconds = wall_clock_timestamp_ns // _NANOSECONDS_PER_SECOND
    return time.strftime("%Y-%m-%d", time.gmtime(wall_clock_seconds))


def _format_queue_wait(command: Command) -> str:
    """How long the gateway held the command before the sequencer took it, in seconds
    to the nanosecond. Negative when the wall clock stepped back between the two."""
    queue_wait_ns = command.sequenced_wall_clock_ns - command.received_wall_clock_ns
    sign = "-" if queue_wait_ns < 0 else ""
    # The sign comes off first: divmod(-5, 10**9) would give -1 and 999999995.
    seconds, nanoseconds = divmod(abs(queue_wait_ns), _NANOSECONDS_PER_SECOND)
    return f"{sign}{seconds}.{nanoseconds:09d}"


def _json_lines(entries: Sequence[JournalEntry], options: Options) -> list[str]:
    json_objects: list[dict[str, object]] = []
    for entry in entries:
        if isinstance(entry, JournalHeader):
            json_objects.append(
                {
                    "format_version": entry.format_version,
                    "config_length_in_bytes": entry.config_length_in_bytes,
                }
            )
            if options.is_config_printed:
                json_objects.append({"configuration": json.loads(entry.config_json)})
        elif isinstance(entry, DamagedHeader):
            json_objects.append(
                {
                    "damage": "header",
                    "problem": entry.problem,
                    "offset": entry.offset,
                    "bytes": entry.undecoded_bytes.hex(" "),
                }
            )
        elif isinstance(entry, Record):
            if _is_shown(entry.command, options):
                json_objects.append(_json_object_from(entry))
        elif isinstance(entry, DamagedRecord):
            json_objects.append(
                {
                    "damage": "record",
                    "problem": entry.problem,
                    "offset": entry.offset,
                    "record_type": entry.record_type,
                    "bytes": entry.undecoded_bytes.hex(" "),
                }
            )
        elif isinstance(entry, TornRecord):
            json_objects.append(
                {
                    "damage": "torn",
                    "problem": _render_torn(entry),
                    "offset": entry.offset,
                    "record_type": entry.record_type,
                    "length_in_bytes": entry.length_in_bytes,
                    "bytes": entry.undecoded_bytes.hex(" "),
                }
            )
        elif isinstance(entry, UnsplittableRest):
            json_objects.append(
                {
                    "damage": "unsplittable",
                    "problem": _render_unsplittable(entry),
                    "offset": entry.offset,
                    "length_in_bytes": entry.length_in_bytes,
                    "bytes": entry.undecoded_bytes.hex(" "),
                }
            )
        else:
            assert_never(entry)
    lines = []
    for json_object in json_objects:
        lines.extend(json.dumps(json_object, indent=2).splitlines())
    return lines


def _json_object_from(record: Record) -> dict[str, object]:
    """A record's every field under its own name, as stored: an enum by its name, a
    `client_order_id` as its text."""
    command = record.command
    json_object: dict[str, object] = {
        "offset": record.offset,
        "command": type(command).__name__,
    }
    for field in fields(command):
        value = getattr(command, field.name)
        if isinstance(value, IntEnum):
            json_object[field.name] = value.name
        elif isinstance(value, bytes):
            json_object[field.name] = format_client_order_id(value)
        else:
            json_object[field.name] = value
    return json_object


_COMMAND_NAMES_BY_COMMAND_CLASS = dict(COMMAND_NAMES)
_CLASS_NAMES_BY_RECORD_TYPE = {
    record_type: command_class.__name__ for record_type, command_class in RECORD_TYPES
}


if __name__ == "__main__":
    main()
