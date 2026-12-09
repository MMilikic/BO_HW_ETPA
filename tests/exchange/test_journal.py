"""journal.py: the file an exchange's commands are written to, byte for byte."""

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from exchange import commands
from exchange.extensions import Extension
from exchange.journal import (
    CorruptJournalError,
    DamagedHeader,
    DamagedRecord,
    JournalFile,
    JournalHeader,
    Record,
    TornRecord,
    UnsplittableRest,
    decode_journal_entries,
    read_journal,
)
from helpers.commands import (
    cancel_order,
    mass_cancel,
    modify_order,
    new_order,
)
from helpers.configs import CONFIG
from helpers.journal import JOURNAL_HEADER_SIZE_IN_BYTES, first_record_offset
from helpers.participants import A, B
from protocol.types import Side

# A record begins with its 2-byte length, then its type.
RECORD_TYPE_OFFSET = 2
NEW_ORDER_RECORD_SIZE_IN_BYTES = 79

# One of each command, with no field left at zero, so a field dropped in writing
# or reading shows.
ONE_OF_EACH_COMMAND: list[commands.Command] = [
    new_order(
        A,
        Side.SELL,
        price_e2=-5,
        quantity_e1=10,
        request_id=1,
        client_order_id="A-1",
        received_wall_clock_ns=7_000,
        engine_sequence_number=1,
        sequenced_wall_clock_ns=8_000,
    ),
    cancel_order(
        A,
        request_id=2,
        client_order_id="A-1",
        received_wall_clock_ns=7_001,
        engine_sequence_number=2,
        sequenced_wall_clock_ns=8_001,
    ),
    modify_order(
        B,
        request_id=3,
        client_order_id="B-1",
        price_e2=101,
        quantity_e1=4,
        received_wall_clock_ns=7_002,
        engine_sequence_number=3,
        sequenced_wall_clock_ns=8_002,
    ),
    mass_cancel(
        B,
        request_id=4,
        received_wall_clock_ns=7_003,
        engine_sequence_number=4,
        sequenced_wall_clock_ns=8_003,
    ),
]


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_JournalFile:
    def test_the_header_is_the_magic_and_the_format_version_then_the_configurations_length(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "journal.bin"

        JournalFile(path, CONFIG).close()

        journal_file_bytes = path.read_bytes()
        magic = journal_file_bytes[0:8]
        format_version = journal_file_bytes[8:10]
        config_length_in_bytes = int.from_bytes(journal_file_bytes[10:14], "little")
        config = json.loads(journal_file_bytes[JOURNAL_HEADER_SIZE_IN_BYTES:])

        assert magic == b"EXJOURNL"
        assert format_version == bytes([0x02, 0x00])
        assert (
            config_length_in_bytes
            == len(journal_file_bytes) - JOURNAL_HEADER_SIZE_IN_BYTES
        ), "the configuration's length is written lowest byte first"
        assert config["instrument"]["symbol"] == "PWR-2026-09-14-14"

    def test_the_header_stores_the_extensions_sorted(self, tmp_path: Path) -> None:
        path = tmp_path / "journal.bin"
        config = replace(CONFIG, enabled_extensions=frozenset({"b", "a"}))

        JournalFile(path, config).close()

        stored = json.loads(path.read_bytes()[JOURNAL_HEADER_SIZE_IN_BYTES:])
        assert stored["enabled_extensions"] == ["a", "b"], (
            "the extensions should be stored sorted, so that the same configuration is "
            "always the same bytes"
        )


class Test_record:
    def test_a_record_is_its_length_its_type_then_its_fields(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "journal.bin"
        order = new_order(
            A,
            Side.SELL,
            price_e2=-5,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            received_wall_clock_ns=0x0102030405060708,
            engine_sequence_number=3,
            sequenced_wall_clock_ns=0x1112131415161718,
        )

        journal = JournalFile(path, CONFIG)
        journal.record(order)
        journal.close()

        journal_file_bytes = path.read_bytes()
        record = journal_file_bytes[first_record_offset(journal_file_bytes) :]
        assert record == (
            bytes([0x4F, 0x00])  # length 79: this 3-byte header and a 76-byte body
            + bytes([200])  # the journal's type for NewOrder
            + bytes([0x03, 0x00, 0x00, 0x00])  # engine_sequence_number 3
            # sequenced_wall_clock_ns 0x1112131415161718, lowest byte first
            + bytes([0x18, 0x17, 0x16, 0x15, 0x14, 0x13, 0x12, 0x11])
            + bytes([0x01, 0x00])  # participant_id 1
            # received_wall_clock_ns 0x0102030405060708, lowest byte first
            + bytes([0x08, 0x07, 0x06, 0x05, 0x04, 0x03, 0x02, 0x01])
            + bytes([0x01, 0x00, 0x00, 0x00])  # request_id 1
            + b"A-1"  # client_order_id
            + bytes(29)  # padded with NUL bytes to 32
            + bytes([0x01, 0x00, 0x00, 0x00])  # instrument_id 1
            + bytes([0x02])  # side SELL
            + bytes([0x01])  # order_type LIMIT
            + bytes([0xFB, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF])  # price_e2 -5
            + bytes([0x0A, 0x00, 0x00, 0x00])  # quantity_e1 10
        )


class Test_decode_journal_entries:
    @pytest.mark.parametrize(
        "enabled_extensions",
        [[1], "fill_or_kill"],
        ids=["a list of something else", "a name, not a list"],
    )
    def test_a_configuration_whose_enabled_extensions_are_not_a_list_of_names_is_one_damaged_header(
        self, tmp_path: Path, enabled_extensions: object
    ) -> None:
        config_json = json.dumps(
            {
                **json.loads(stored_config_json(tmp_path)),
                "enabled_extensions": enabled_extensions,
            }
        ).encode()
        header = (
            b"EXJOURNL" + bytes([0x02, 0x00]) + len(config_json).to_bytes(4, "little")
        )

        entries = decode_journal_entries(header + config_json)

        assert entries == [
            DamagedHeader(
                offset=JOURNAL_HEADER_SIZE_IN_BYTES,
                problem="the journal's configuration does not read back",
                undecoded_bytes=config_json,
            )
        ], "a journal read back with other extensions would replay a different venue"

    def test_the_entries_of_a_whole_journal_are_its_header_then_each_record(
        self,
        tmp_path: Path,
    ) -> None:
        first_order, second_order, _ = three_orders()
        journal_file_bytes = journal_bytes(tmp_path, [first_order, second_order])
        start = first_record_offset(journal_file_bytes)

        entries = decode_journal_entries(journal_file_bytes)

        assert entries == [
            JournalHeader(
                format_version=2,
                config_length_in_bytes=start - JOURNAL_HEADER_SIZE_IN_BYTES,
                config=CONFIG,
                config_json=journal_file_bytes[JOURNAL_HEADER_SIZE_IN_BYTES:start],
            ),
            Record(offset=start, command=first_order),
            Record(offset=start + NEW_ORDER_RECORD_SIZE_IN_BYTES, command=second_order),
        ]

    def test_a_journal_too_short_for_a_header_is_one_damaged_header(self) -> None:
        entries = decode_journal_entries(b"EXJOUR")

        assert entries == [
            DamagedHeader(
                offset=0,
                problem="the journal is 6 bytes, too short for a header",
                undecoded_bytes=b"EXJOUR",
            )
        ]

    def test_a_journal_not_starting_with_the_magic_is_one_damaged_header_alone(
        self,
        tmp_path: Path,
    ) -> None:
        journal_file_bytes = b"NOTAJRNL" + journal_bytes(tmp_path, three_orders())[8:]

        entries = decode_journal_entries(journal_file_bytes)

        assert entries == [
            DamagedHeader(
                offset=0,
                problem="the journal starts b'NOTAJRNL', not b'EXJOURNL'",
                undecoded_bytes=journal_file_bytes[:JOURNAL_HEADER_SIZE_IN_BYTES],
            )
        ], "a file that is not a journal has no records to trust"

    def test_a_journal_of_another_format_version_is_one_damaged_header_alone(
        self,
        tmp_path: Path,
    ) -> None:
        journal_file_bytes = bytearray(journal_bytes(tmp_path, three_orders()))
        journal_file_bytes[8:10] = bytes([0xFF, 0x00])

        entries = decode_journal_entries(bytes(journal_file_bytes))

        assert entries == [
            DamagedHeader(
                offset=0,
                problem="the journal is format version 255; this reads 2",
                undecoded_bytes=bytes(
                    journal_file_bytes[:JOURNAL_HEADER_SIZE_IN_BYTES]
                ),
            )
        ], "records of another format would read as plausible nonsense"

    def test_a_journal_cut_inside_its_configuration_is_one_damaged_header_alone(
        self,
        tmp_path: Path,
    ) -> None:
        whole_journal_bytes = journal_bytes(tmp_path, [])
        config_length_in_bytes = (
            first_record_offset(whole_journal_bytes) - JOURNAL_HEADER_SIZE_IN_BYTES
        )
        journal_file_bytes = whole_journal_bytes[: JOURNAL_HEADER_SIZE_IN_BYTES + 10]

        entries = decode_journal_entries(journal_file_bytes)

        assert entries == [
            DamagedHeader(
                offset=0,
                problem=(
                    "the journal ends inside its configuration: "
                    f"{config_length_in_bytes} bytes are promised, 10 are there"
                ),
                undecoded_bytes=journal_file_bytes[:JOURNAL_HEADER_SIZE_IN_BYTES],
            )
        ]

    def test_the_records_after_a_damaged_configuration_still_read(
        self,
        tmp_path: Path,
    ) -> None:
        first_order, _, _ = three_orders()
        journal_file_bytes = journal_bytes(tmp_path, [first_order])
        start = first_record_offset(journal_file_bytes)
        garbage = b"x" * (start - JOURNAL_HEADER_SIZE_IN_BYTES)
        journal_file_bytes = (
            journal_file_bytes[:JOURNAL_HEADER_SIZE_IN_BYTES]
            + garbage
            + journal_file_bytes[start:]
        )

        entries = decode_journal_entries(journal_file_bytes)

        assert entries == [
            DamagedHeader(
                offset=JOURNAL_HEADER_SIZE_IN_BYTES,
                problem="the journal's configuration does not read back",
                undecoded_bytes=garbage,
            ),
            Record(offset=start, command=first_order),
        ], "the configuration's length still says where the records start"

    @pytest.mark.parametrize(
        "config_json",
        [b"[" * 100_000, b"1" * 5_000],
        ids=["nested too deep to parse", "a number too long to convert"],
    )
    def test_a_configuration_that_python_cannot_parse_is_damage_not_an_exception(
        self,
        config_json: bytes,
    ) -> None:
        header = (
            b"EXJOURNL" + bytes([0x02, 0x00]) + len(config_json).to_bytes(4, "little")
        )

        entries = decode_journal_entries(header + config_json)

        assert entries == [
            DamagedHeader(
                offset=JOURNAL_HEADER_SIZE_IN_BYTES,
                problem="the journal's configuration does not read back",
                undecoded_bytes=config_json,
            )
        ], (
            "the exception should not escape: it would stop the reader, which must "
            "never stop"
        )

    def test_a_record_of_a_type_that_the_journal_never_writes_is_damaged_and_the_next_reads(
        self,
        tmp_path: Path,
    ) -> None:
        _, second_order, _ = three_orders()
        journal_file_bytes = bytearray(journal_bytes(tmp_path, three_orders()[:2]))
        start = first_record_offset(bytes(journal_file_bytes))
        journal_file_bytes[start + RECORD_TYPE_OFFSET] = 199

        entries = decode_journal_entries(bytes(journal_file_bytes))

        assert entries[1:] == [
            DamagedRecord(
                offset=start,
                record_type=199,
                problem="record type 199 is not one this writes",
                undecoded_bytes=bytes(
                    journal_file_bytes[start : start + NEW_ORDER_RECORD_SIZE_IN_BYTES]
                ),
            ),
            Record(offset=start + NEW_ORDER_RECORD_SIZE_IN_BYTES, command=second_order),
        ], "its length is sound, so the reader steps over it rather than stopping"

    def test_a_record_that_does_not_decode_is_damaged_and_the_next_reads(
        self,
        tmp_path: Path,
    ) -> None:
        _, second_order, _ = three_orders()
        journal_file_bytes = bytearray(journal_bytes(tmp_path, three_orders()[:2]))
        start = first_record_offset(bytes(journal_file_bytes))
        side_offset = start + 65
        journal_file_bytes[side_offset] = 9

        entries = decode_journal_entries(bytes(journal_file_bytes))

        assert entries[1:] == [
            DamagedRecord(
                offset=start,
                record_type=200,
                problem=(
                    "a NewOrder record (type 200) that does not decode: BAD_FIELD_VALUE"
                ),
                undecoded_bytes=bytes(
                    journal_file_bytes[start : start + NEW_ORDER_RECORD_SIZE_IN_BYTES]
                ),
            ),
            Record(offset=start + NEW_ORDER_RECORD_SIZE_IN_BYTES, command=second_order),
        ]

    def test_a_record_that_is_only_its_header_is_damaged_and_the_next_reads(
        self,
        tmp_path: Path,
    ) -> None:
        """A length of 3 is a record's whole header and no body. That is a body of the
        wrong size, which the reader can step over. The bug is reading it as a length
        that the reader cannot split by."""
        _, second_order, _ = three_orders()
        whole_journal_bytes = journal_bytes(tmp_path, three_orders()[1:2])
        start = first_record_offset(whole_journal_bytes)
        header_only_record = bytes([0x03, 0x00, 200])
        journal_file_bytes = (
            whole_journal_bytes[:start]
            + header_only_record
            + whole_journal_bytes[start:]
        )

        entries = decode_journal_entries(journal_file_bytes)

        assert entries[1:] == [
            DamagedRecord(
                offset=start,
                record_type=200,
                problem=(
                    "a NewOrder record (type 200) that does not decode: "
                    "WRONG_BODY_LENGTH"
                ),
                undecoded_bytes=header_only_record,
            ),
            Record(offset=start + 3, command=second_order),
        ]

    def test_a_torn_last_record_keeps_its_type_length_and_bytes(
        self, tmp_path: Path
    ) -> None:
        journal_file_bytes = journal_bytes(tmp_path, three_orders()[:2])
        start = first_record_offset(journal_file_bytes)
        journal_file_bytes = journal_file_bytes[:-1]

        entries = decode_journal_entries(journal_file_bytes)

        assert entries[2:] == [
            TornRecord(
                offset=start + NEW_ORDER_RECORD_SIZE_IN_BYTES,
                record_type=200,
                length_in_bytes=NEW_ORDER_RECORD_SIZE_IN_BYTES,
                undecoded_bytes=journal_file_bytes[
                    start + NEW_ORDER_RECORD_SIZE_IN_BYTES :
                ],
            )
        ]

    def test_a_record_torn_inside_its_own_header_has_no_type_or_length(
        self,
        tmp_path: Path,
    ) -> None:
        journal_file_bytes = journal_bytes(tmp_path, three_orders()[:2])
        start = first_record_offset(journal_file_bytes)
        journal_file_bytes = journal_file_bytes[
            : start + NEW_ORDER_RECORD_SIZE_IN_BYTES + RECORD_TYPE_OFFSET
        ]

        entries = decode_journal_entries(journal_file_bytes)

        assert entries[2:] == [
            TornRecord(
                offset=start + NEW_ORDER_RECORD_SIZE_IN_BYTES,
                record_type=None,
                length_in_bytes=None,
                undecoded_bytes=journal_file_bytes[
                    start + NEW_ORDER_RECORD_SIZE_IN_BYTES :
                ],
            )
        ]

    def test_a_length_shorter_than_a_record_header_ends_what_can_be_split(
        self,
        tmp_path: Path,
    ) -> None:
        journal_file_bytes = bytearray(journal_bytes(tmp_path, three_orders()))
        start = first_record_offset(bytes(journal_file_bytes))
        journal_file_bytes[start : start + 2] = bytes([0x02, 0x00])

        entries = decode_journal_entries(bytes(journal_file_bytes))

        assert entries[1:] == [
            UnsplittableRest(
                offset=start,
                length_in_bytes=2,
                problem=("a record of length 2, shorter than its own 3-byte header"),
                undecoded_bytes=bytes(journal_file_bytes[start:]),
            )
        ], (
            "a length shorter than a record's header cannot move the reader forward, "
            "so nothing after it can be split into records"
        )

    def test_a_type_that_the_journal_never_writes_is_damage_even_in_a_record_cut_short(
        self,
        tmp_path: Path,
    ) -> None:
        """The record is of a type the journal never writes, and is cut short. The bug
        is reading it as torn, which would let a replay drop it silently."""
        journal_file_bytes = bytearray(journal_bytes(tmp_path, three_orders()[:1]))
        start = first_record_offset(bytes(journal_file_bytes))
        journal_file_bytes[start + RECORD_TYPE_OFFSET] = 199
        journal_file_bytes = journal_file_bytes[:-1]

        entries = decode_journal_entries(bytes(journal_file_bytes))

        assert entries[1:] == [
            DamagedRecord(
                offset=start,
                record_type=199,
                problem="record type 199 is not one this writes",
                undecoded_bytes=bytes(journal_file_bytes[start:]),
            )
        ]


class Test_read_journal:
    @pytest.mark.parametrize(
        "command",
        ONE_OF_EACH_COMMAND,
        ids=[type(command).__name__ for command in ONE_OF_EACH_COMMAND],
    )
    def test_every_command_reads_back_as_it_was_written(
        self, tmp_path: Path, command: commands.Command
    ) -> None:
        """CancelOnDisconnect has no wire form, so it is the one a table built from the
        wire messages forgets."""
        path = tmp_path / "journal.bin"

        write_journal(path, [command])
        _, commands_read_back = read_journal(path)

        assert commands_read_back == [command]

    def test_the_header_holds_the_configuration_that_the_journal_was_written_under(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "journal.bin"

        write_journal(path, [])
        config, _ = read_journal(path)

        assert config == CONFIG, (
            "a journal is replayed under the limits it was written under"
        )

    def test_the_header_holds_the_extensions_that_the_venue_ran_with(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "journal.bin"
        config = replace(CONFIG, enabled_extensions=frozenset({Extension.FILL_OR_KILL}))

        JournalFile(path, config).close()
        config_read, _ = read_journal(path)

        assert config_read == config, (
            "a journal is replayed with the extensions it was written with: under "
            "other extensions, a request that was accepted could be refused, or one "
            "that was refused accepted"
        )

    @pytest.mark.parametrize(
        "cut_size_in_bytes",
        [1, 77],  # leaving 78, then 2, of the last record's 79 bytes
        ids=["torn inside the body", "torn inside the record's header"],
    )
    def test_a_torn_last_record_is_dropped_and_every_complete_one_is_read(
        self, tmp_path: Path, cut_size_in_bytes: int
    ) -> None:
        path = tmp_path / "journal.bin"
        first_order, second_order, third_order = three_orders()
        write_journal(path, [first_order, second_order, third_order])
        journal_file_bytes = path.read_bytes()
        path.write_bytes(
            journal_file_bytes[: len(journal_file_bytes) - cut_size_in_bytes]
        )

        _, commands_read_back = read_journal(path)

        assert commands_read_back == [first_order, second_order], (
            "a process killed while writing leaves part of its last record. The record "
            "was written before the engine acted on it, so the engine never did, and "
            "dropping it is right"
        )

    def test_a_damaged_record_raises_naming_its_offset(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "journal.bin"
        write_journal(path, list(three_orders()))
        journal_file_bytes = bytearray(path.read_bytes())
        damaged_record_offset = first_record_offset(bytes(journal_file_bytes))
        record_type_offset = damaged_record_offset + RECORD_TYPE_OFFSET
        a_record_type_never_written = 199
        journal_file_bytes[record_type_offset] = a_record_type_never_written
        path.write_bytes(bytes(journal_file_bytes))

        with pytest.raises(
            CorruptJournalError, match=f"at offset {damaged_record_offset}"
        ):
            read_journal(path)

    def test_a_new_journal_replaces_the_one_already_at_its_path(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "journal.bin"
        write_journal(path, list(three_orders()))

        write_journal(path, [])
        _, commands_read_back = read_journal(path)

        assert commands_read_back == [], (
            "each run starts its journal afresh: there is no restart mode, so the last "
            "run's journal has no part in this one"
        )

    def test_a_damaged_header_raises_naming_the_journal(self, tmp_path: Path) -> None:
        path = tmp_path / "journal.bin"
        write_journal(path, [])
        path.write_bytes(b"NOTAJRNL" + path.read_bytes()[8:])

        with pytest.raises(
            CorruptJournalError, match="journal.bin: the journal starts"
        ):
            read_journal(path)

    def test_a_configuration_that_does_not_read_back_is_refused_by_a_replay(
        self,
        tmp_path: Path,
    ) -> None:
        """A configuration that does not read back is the one header fault that
        decode_journal_entries reads past. The bug is read_journal reading past it
        too."""
        path = tmp_path / "journal.bin"
        write_journal(path, three_orders()[:1])
        journal_file_bytes = path.read_bytes()
        start = first_record_offset(journal_file_bytes)
        path.write_bytes(
            journal_file_bytes[:JOURNAL_HEADER_SIZE_IN_BYTES]
            + b"x" * (start - JOURNAL_HEADER_SIZE_IN_BYTES)
            + journal_file_bytes[start:]
        )

        with pytest.raises(
            CorruptJournalError, match="configuration does not read back"
        ):
            read_journal(path)


def journal_bytes(
    tmp_path: Path, recorded_commands: Sequence[commands.Command]
) -> bytes:
    """The bytes of a journal of these commands, written by JournalFile."""
    path = tmp_path / "journal.bin"
    write_journal(path, recorded_commands)
    return path.read_bytes()


def stored_config_json(tmp_path: Path) -> bytes:
    """CONFIG as a journal's header stores it."""
    journal_file_bytes = journal_bytes(tmp_path, [])
    return journal_file_bytes[JOURNAL_HEADER_SIZE_IN_BYTES:]


def write_journal(path: Path, recorded_commands: Sequence[commands.Command]) -> None:
    journal = JournalFile(path, CONFIG)
    for command in recorded_commands:
        journal.record(command)
    journal.close()


def three_orders() -> tuple[commands.NewOrder, commands.NewOrder, commands.NewOrder]:
    """Three of A's orders, numbered 1 to 3."""
    return (
        new_order(
            A,
            Side.BUY,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
            engine_sequence_number=1,
        ),
        new_order(
            A,
            Side.BUY,
            price_e2=101,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-2",
            engine_sequence_number=2,
        ),
        new_order(
            A,
            Side.BUY,
            price_e2=102,
            quantity_e1=10,
            request_id=3,
            client_order_id="A-3",
            engine_sequence_number=3,
        ),
    )
