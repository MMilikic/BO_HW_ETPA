"""What a run writes down, and what it does not.

Each command gets one journal record and one timing record, under one
`engine_sequence_number`. Only the journal is written while the venue runs. No timing
goes into the journal, since timings differ between runs and a replay must not.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from exchange.journal import read_journal
from helpers.assertions import assert_events
from helpers.clock import MONOTONIC_START_NS, FakeClock
from helpers.configs import CONFIG
from helpers.frames import new_order_frame
from helpers.participants import A, B
from helpers.venue import Venue, log_on, start_venue
from protocol.types import Side

CAP_OF_ONE_CONFIG = replace(CONFIG, max_inbound_frames_per_cycle=1)


def test_each_processed_command_has_one_journal_record_and_one_timing_record_under_the_same_number(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path)

    trade_once(venue)

    _, journalled_commands = read_journal(venue.journal_path)
    assert [command.engine_sequence_number for command in journalled_commands] == [
        1,
        2,
    ], "two orders reached the engine, and each was journalled under its number"
    timed_engine_sequence_numbers = [
        record.engine_sequence_number for record in venue.timing_recorder.get_records()
    ]
    assert timed_engine_sequence_numbers == [1, 2], (
        "one timing record per command, under the number its journal record carries: "
        "that is how a slow command in the timings is found in the journal"
    )


def test_the_journal_is_the_only_file_that_a_run_writes_while_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run in `tmp_path`, so a file written to the working directory lands where the
    test looks."""
    monkeypatch.chdir(tmp_path)
    venue = start_venue(tmp_path)

    trade_once(venue)

    assert list(tmp_path.iterdir()) == [venue.journal_path], (
        "the journal is written as the venue runs; the timings wait until it stops"
    )


def test_two_runs_whose_monotonic_clocks_start_apart_write_the_same_journal(
    tmp_path: Path,
) -> None:
    """A monotonic reading that reached the journal by any route makes the two journals
    differ. A duration in the journal would not, since it is the same in both runs, so
    this test does not catch one."""
    first_run_path = tmp_path / "first"
    second_run_path = tmp_path / "second"
    first_run_path.mkdir()
    second_run_path.mkdir()
    first_venue = start_venue(first_run_path)
    second_venue = start_venue(
        second_run_path,
        clock=FakeClock(monotonic_start_ns=MONOTONIC_START_NS + 5_000_000),
    )

    for venue in (first_venue, second_venue):
        trade_once(venue)
        venue.journal.close()

    _, first_run_commands = read_journal(first_venue.journal_path)
    _, second_run_commands = read_journal(second_venue.journal_path)
    assert_events(second_run_commands, first_run_commands)
    assert first_venue.journal_path.read_bytes() == (
        second_venue.journal_path.read_bytes()
    ), (
        "the same steps, run twice, should write the same journal; different "
        "journals mean that a timing reached it"
    )


def test_frames_that_the_cap_per_cycle_leaves_behind_wait_longer_in_the_queue(
    tmp_path: Path,
) -> None:
    venue = start_venue(tmp_path, CAP_OF_ONE_CONFIG)
    a_connection_id = log_on(venue, A)
    venue.transport.receive(
        a_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
        + new_order_frame(
            sequence_number=2,
            side=Side.SELL,
            price_e2=102,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-2",
        ),
    )

    venue.gateway.run_cycle()
    venue.clock.advance(1_000)
    venue.gateway.run_cycle()

    queue_waits_ns = [
        record.dequeued_monotonic_ns - record.received_monotonic_ns
        for record in venue.timing_recorder.get_records()
    ]
    assert queue_waits_ns == [0, 1_000], (
        "both frames arrived in one read; with a cap of one, the second waited a cycle "
        "in its queue, and its queue wait is that cycle"
    )


def trade_once(venue: Venue) -> None:
    """A sells 4 at 101 and B buys 10 there: 4 trade, and 6 of B's rest."""
    a_connection_id = log_on(venue, A)
    b_connection_id = log_on(venue, B)
    venue.transport.receive(
        a_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.SELL,
            price_e2=101,
            quantity_e1=4,
            request_id=1,
            client_order_id="A-1",
        ),
    )
    venue.transport.receive(
        b_connection_id,
        new_order_frame(
            sequence_number=1,
            side=Side.BUY,
            price_e2=101,
            quantity_e1=10,
            request_id=1,
            client_order_id="B-1",
        ),
    )
    venue.gateway.run_cycle()
