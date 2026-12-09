"""The journal: every command the engine is given, written down before it acts.

It records commands, not events. The engine and the publisher are closed, so the same
commands in the same order rebuild them exactly, and their own tests already pin down
what they do with them.
The gateway writes a journal, and the journal tool, `print_journal`, reads one. So
this module imports nothing of the venue: only the commands and the configuration it
records.

A journal starts with a header that holds the whole configuration the venue ran
under. A journal that does not say what it ran under cannot be reproduced.
Each record after it is one command, its length first, as in an order frame, so
a reader can find where each record ends.

Simplified: each record is flushed to the operating system as it is written, but not
forced to disk. That survives the process dying, not the machine losing power;
forcing every record to disk would cost about a millisecond each.
"""

import json
import struct
from dataclasses import asdict, dataclass
from pathlib import Path

from exchange.commands import (
    CancelOrder,
    Command,
    MassCancel,
    ModifyOrder,
    NewOrder,
)
from exchange.config import Config, InstrumentConfig, ParticipantConfig
from protocol.codec import Layout, ProtocolError

MAGIC = b"EXJOURNL"
FORMAT_VERSION = 2

# The record types are numbered from _LOWEST_RECORD_TYPE up, which no wire message
# type reaches. Pairs rather than a dict literal: a dict would silently keep the second
# of two equal keys.
RECORD_TYPES: tuple[tuple[int, type[Command]], ...] = (
    (200, NewOrder),
    (201, CancelOrder),
    (202, ModifyOrder),
    (203, MassCancel),
)

_LOWEST_RECORD_TYPE = 200
_HIGHEST_RECORD_TYPE = 255
_JOURNAL_HEADER_STRUCT = struct.Struct("<8sHI")
_RECORD_HEADER_STRUCT = struct.Struct("<HB")


class CorruptJournalError(Exception):
    """A journal that `read_journal` refuses, because part of it is damaged. A torn
    last record does not make a journal corrupt."""


@dataclass(frozen=True, kw_only=True)
class JournalHeader:
    """A header that reads. `config_json` is the configuration exactly as stored."""

    format_version: int
    config_length_in_bytes: int
    config: Config
    config_json: bytes


@dataclass(frozen=True, kw_only=True)
class DamagedHeader:
    """A header that does not read, and the bytes the problem is about, from
    `offset`.

    Records follow it only when the rest of the header read and its configuration
    did not: the configuration's length still says where the records start.
    """

    offset: int
    problem: str
    undecoded_bytes: bytes


@dataclass(frozen=True, kw_only=True)
class Record:
    offset: int
    command: Command


@dataclass(frozen=True, kw_only=True)
class DamagedRecord:
    """A record whose type is not one the journal writes, or whose body does not
    decode.

    Its length was sound, so the next record is found after it. Only the last record
    can run past the end of the file, and then `undecoded_bytes` is every byte left.
    """

    offset: int
    record_type: int
    problem: str
    undecoded_bytes: bytes


@dataclass(frozen=True, kw_only=True)
class TornRecord:
    """The last record, cut short. `record_type` and `length_in_bytes` are None when
    its own header was cut too."""

    offset: int
    record_type: int | None
    length_in_bytes: int | None
    undecoded_bytes: bytes


@dataclass(frozen=True, kw_only=True)
class UnsplittableRest:
    """A record length shorter than a record's own header. Nothing from here on can be
    split into records, so `undecoded_bytes` is every byte left."""

    offset: int
    length_in_bytes: int
    problem: str
    undecoded_bytes: bytes


JournalEntry = (
    JournalHeader
    | DamagedHeader
    | Record
    | DamagedRecord
    | TornRecord
    | UnsplittableRest
)


class JournalFile:
    """A journal being written, over any file already at `path`: there is no restart
    mode."""

    def __init__(self, path: Path, config: Config) -> None:
        self._file = path.open("wb")
        self._file.write(_encode_header(config))
        self._file.flush()

    def record(self, command: Command) -> None:
        """Write the command's record, and flush it to the operating system."""
        record_type = _RECORD_TYPES_BY_COMMAND_CLASS[type(command)]
        body = _LAYOUTS_BY_RECORD_TYPE[record_type].encode(command)
        length_in_bytes = _RECORD_HEADER_STRUCT.size + len(body)
        record_header = _RECORD_HEADER_STRUCT.pack(length_in_bytes, record_type)
        self._file.write(record_header + body)
        self._file.flush()

    def close(self) -> None:
        self._file.close()


class NullJournal:
    def record(self, command: Command) -> None:
        pass


def read_journal(path: Path) -> tuple[Config, list[Command]]:
    """The configuration a journal was written under, and each complete record in it.

    A torn last record, left by a process killed while writing it, is dropped: it was
    written before the engine acted on it, so the engine never did. Damage anywhere
    else raises CorruptJournalError, naming the offset.

    Simplified: the journal guards against a crash, not against a damaged disk. A
    length overwritten so that it points past the end of the file cannot be told
    from a torn last record, and reads as one; a checksum per record would tell
    them apart.
    """
    config: Config | None = None
    commands: list[Command] = []
    for entry in decode_journal_entries(path.read_bytes()):
        if isinstance(entry, JournalHeader):
            config = entry.config
        elif isinstance(entry, Record):
            commands.append(entry.command)
        elif isinstance(entry, TornRecord):
            continue
        elif isinstance(entry, DamagedHeader):
            raise CorruptJournalError(f"{path}: {entry.problem}")
        else:
            raise CorruptJournalError(
                f"{path}: at offset {entry.offset}: {entry.problem}"
            )
    assert config is not None, f"{path} gave no header and no damaged one"
    return config, commands


def decode_journal_entries(journal_bytes: bytes) -> list[JournalEntry]:
    """Every entry in a journal's bytes, in file order: first the header, read or
    damaged, then each record, read or damaged.

    Damage is an entry, never an exception: a reader that stopped at the first fault
    would hide the rest of the file, which is when it is needed most.
    """
    header_entry, records_start = _decode_header(journal_bytes)
    entries: list[JournalEntry] = [header_entry]
    if records_start is not None:
        entries.extend(_decode_records(journal_bytes, records_start))
    return entries


def _decode_header(
    journal_bytes: bytes,
) -> tuple[JournalHeader | DamagedHeader, int | None]:
    """The header's entry, and where the records start, or None when nothing after the
    header can be trusted."""
    if len(journal_bytes) < _JOURNAL_HEADER_STRUCT.size:
        too_short_header = DamagedHeader(
            offset=0,
            problem=(
                f"the journal is {len(journal_bytes)} bytes, too short for a header"
            ),
            undecoded_bytes=journal_bytes,
        )
        return too_short_header, None
    header_bytes = journal_bytes[: _JOURNAL_HEADER_STRUCT.size]
    magic, format_version, config_length_in_bytes = _JOURNAL_HEADER_STRUCT.unpack(
        header_bytes
    )
    if magic != MAGIC:
        wrong_magic_header = DamagedHeader(
            offset=0,
            problem=f"the journal starts {magic!r}, not {MAGIC!r}",
            undecoded_bytes=header_bytes,
        )
        return wrong_magic_header, None
    if format_version != FORMAT_VERSION:
        wrong_version_header = DamagedHeader(
            offset=0,
            problem=(
                f"the journal is format version {format_version}; this reads "
                f"{FORMAT_VERSION}"
            ),
            undecoded_bytes=header_bytes,
        )
        return wrong_version_header, None
    records_start = _JOURNAL_HEADER_STRUCT.size + config_length_in_bytes
    if records_start > len(journal_bytes):
        header_cut_inside_the_config = DamagedHeader(
            offset=0,
            problem=(
                f"the journal ends inside its configuration: {config_length_in_bytes} "
                f"bytes are promised, "
                f"{len(journal_bytes) - _JOURNAL_HEADER_STRUCT.size} are there"
            ),
            undecoded_bytes=header_bytes,
        )
        return header_cut_inside_the_config, None
    config_json = journal_bytes[_JOURNAL_HEADER_STRUCT.size : records_start]
    config = _decode_config(config_json)
    if config is None:
        unreadable_config_header = DamagedHeader(
            offset=_JOURNAL_HEADER_STRUCT.size,
            problem="the journal's configuration does not read back",
            undecoded_bytes=config_json,
        )
        return unreadable_config_header, records_start
    header = JournalHeader(
        format_version=format_version,
        config_length_in_bytes=config_length_in_bytes,
        config=config,
        config_json=config_json,
    )
    return header, records_start


def _decode_records(journal_bytes: bytes, offset: int) -> list[JournalEntry]:
    entries: list[JournalEntry] = []
    while offset < len(journal_bytes):
        rest = journal_bytes[offset:]
        if len(rest) < _RECORD_HEADER_STRUCT.size:
            entries.append(
                TornRecord(
                    offset=offset,
                    record_type=None,
                    length_in_bytes=None,
                    undecoded_bytes=rest,
                )
            )
            break
        length_in_bytes, record_type = _RECORD_HEADER_STRUCT.unpack_from(
            journal_bytes, offset
        )
        if length_in_bytes < _RECORD_HEADER_STRUCT.size:
            entries.append(
                UnsplittableRest(
                    offset=offset,
                    length_in_bytes=length_in_bytes,
                    problem=(
                        f"a record of length {length_in_bytes}, shorter than its own "
                        f"{_RECORD_HEADER_STRUCT.size}-byte header"
                    ),
                    undecoded_bytes=rest,
                )
            )
            break
        is_a_record_type = record_type in _LAYOUTS_BY_RECORD_TYPE
        is_past_the_end = offset + length_in_bytes > len(journal_bytes)
        if is_past_the_end:
            if is_a_record_type:
                entries.append(
                    TornRecord(
                        offset=offset,
                        record_type=record_type,
                        length_in_bytes=length_in_bytes,
                        undecoded_bytes=rest,
                    )
                )
            else:
                entries.append(_make_unknown_type_record(offset, record_type, rest))
            break
        record_bytes = journal_bytes[offset : offset + length_in_bytes]
        if is_a_record_type:
            entries.append(_decode_record(offset, record_type, record_bytes))
        else:
            entries.append(_make_unknown_type_record(offset, record_type, record_bytes))
        offset += length_in_bytes
    return entries


def _make_unknown_type_record(
    offset: int, record_type: int, record_bytes: bytes
) -> DamagedRecord:
    """A type outside the table is damage wherever it is, even last: a crash tears a
    record, it does not rewrite its type."""
    return DamagedRecord(
        offset=offset,
        record_type=record_type,
        problem=f"record type {record_type} is not one this writes",
        undecoded_bytes=record_bytes,
    )


def _decode_record(
    offset: int, record_type: int, record_bytes: bytes
) -> Record | DamagedRecord:
    body = record_bytes[_RECORD_HEADER_STRUCT.size :]
    command = _LAYOUTS_BY_RECORD_TYPE[record_type].decode(body)
    if isinstance(command, ProtocolError):
        command_class = _COMMAND_CLASSES_BY_RECORD_TYPE[record_type]
        return DamagedRecord(
            offset=offset,
            record_type=record_type,
            problem=(
                f"a {command_class.__name__} record (type "
                f"{record_type}) that does not decode: {command.problem.name}"
            ),
            undecoded_bytes=record_bytes,
        )
    assert isinstance(command, Command)
    return Record(offset=offset, command=command)


def _decode_config(config_json: bytes) -> Config | None:
    try:
        values_by_field_name = json.loads(config_json)
        values_by_field_name["participants"] = tuple(
            ParticipantConfig(**participant_fields)
            for participant_fields in values_by_field_name["participants"]
        )
        values_by_field_name["instrument"] = InstrumentConfig(
            **values_by_field_name["instrument"]
        )
        enabled_extensions = values_by_field_name["enabled_extensions"]
        is_list_of_names = isinstance(enabled_extensions, list) and all(
            isinstance(name, str) for name in enabled_extensions
        )
        if not is_list_of_names:
            return None
        values_by_field_name["enabled_extensions"] = frozenset(enabled_extensions)
        return Config(**values_by_field_name)
    # ValueError covers bytes that are not UTF-8 or not JSON, and a number too long to
    # convert; RecursionError, JSON nested too deep to parse. From Python 3.14 an
    # except clause may list its exceptions without parentheses and catches any of
    # them, as a parenthesised tuple does; ruff writes it so.
    except ValueError, KeyError, TypeError, RecursionError:
        return None


def _encode_header(config: Config) -> bytes:
    # A set has no JSON; sorted, the same configuration is always the same bytes.
    values_by_field_name = asdict(config) | {
        "enabled_extensions": sorted(config.enabled_extensions)
    }
    config_json = json.dumps(values_by_field_name).encode("utf-8")
    return (
        _JOURNAL_HEADER_STRUCT.pack(MAGIC, FORMAT_VERSION, len(config_json))
        + config_json
    )


def _make_layouts_by_record_type() -> dict[int, Layout]:
    """A Layout per record type. Raises ValueError if the table is wrong: our bug."""
    layouts_by_record_type: dict[int, Layout] = {}
    command_classes_seen: list[type[Command]] = []
    for record_type, command_class in RECORD_TYPES:
        if not _LOWEST_RECORD_TYPE <= record_type <= _HIGHEST_RECORD_TYPE:
            raise ValueError(
                f"record type {record_type} is not from {_LOWEST_RECORD_TYPE} to "
                f"{_HIGHEST_RECORD_TYPE}"
            )
        if record_type in layouts_by_record_type:
            raise ValueError(f"record type {record_type} appears twice")
        if command_class in command_classes_seen:
            raise ValueError(f"{command_class.__name__} has two record types")
        layouts_by_record_type[record_type] = Layout(command_class)
        command_classes_seen.append(command_class)
    return layouts_by_record_type


_LAYOUTS_BY_RECORD_TYPE = _make_layouts_by_record_type()
_RECORD_TYPES_BY_COMMAND_CLASS = {
    command_class: record_type for record_type, command_class in RECORD_TYPES
}
_COMMAND_CLASSES_BY_RECORD_TYPE = dict(RECORD_TYPES)
