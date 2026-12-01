"""timing.py: where the time goes in each command's life, and how it is reported."""

from pathlib import Path

from exchange.gateway.timing import (
    TimingRecord,
    TimingRecorder,
    percentile,
    timing_summary,
    write_timing_records,
)
from helpers.clock import FakeClock
from protocol.types import Nanos, SequenceNumber

# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_record_written:
    def test_each_routed_command_gets_one_record_keyed_by_its_engine_sequence_number(
        self,
    ) -> None:
        clock = FakeClock()
        recorder = TimingRecorder(clock.monotonic_ns)

        time_one_command(recorder, clock, engine_sequence_number=1)
        recorder.record_written()
        logon_stopwatch = recorder.start()
        logon_stopwatch.record_dequeued(clock.monotonic_ns())
        logon_stopwatch.record_decoded()
        time_one_command(recorder, clock, engine_sequence_number=2)
        recorder.record_written()

        engine_sequence_numbers = [
            record.engine_sequence_number for record in recorder.get_records()
        ]
        assert engine_sequence_numbers == [1, 2], (
            "one record per command, closed in the cycle it was written in; a logon "
            "never reaches the engine, so its stopwatch is never routed and leaves no "
            "record"
        )

    def test_a_records_moments_never_go_backwards(self) -> None:
        clock = FakeClock()
        recorder = TimingRecorder(clock.monotonic_ns)

        time_one_command(recorder, clock, engine_sequence_number=1)
        clock.advance(9_000)
        recorder.record_written()

        (record,) = recorder.get_records()
        stamps_monotonic_ns = [
            record.received_monotonic_ns,
            record.dequeued_monotonic_ns,
            record.decoded_monotonic_ns,
            record.journalled_monotonic_ns,
            record.matched_monotonic_ns,
            record.published_monotonic_ns,
            record.routed_monotonic_ns,
            record.written_monotonic_ns,
        ]
        assert stamps_monotonic_ns == sorted(stamps_monotonic_ns), (
            f"each moment should be at or after the one before: {stamps_monotonic_ns}"
        )


class Test_percentile:
    def test_a_percentile_is_a_measured_duration_by_nearest_rank(self) -> None:
        durations_ns = list(reversed(range(1, 101)))

        percentiles_by_percent_e1 = {
            percent_e1: percentile(durations_ns, percent_e1)
            for percent_e1 in (500, 990, 999, 1_000)
        }

        assert percentiles_by_percent_e1 == {500: 50, 990: 99, 999: 100, 1_000: 100}, (
            "of the durations 1 to 100, p50 is 50 and p99 is 99; p99.9 of a hundred is "
            "the slowest, 100, since nearest rank never invents a value between two"
        )


class Test_timing_summary:
    def test_the_summary_says_how_many_commands_each_tail_percentile_rests_on(
        self,
    ) -> None:
        records = [
            timing_record(
                engine_sequence_number=index + 1,
                received_monotonic_ns=index * 1_000,
                step_ns=index + 1,
            )
            for index in range(1_000)
        ]

        summary = timing_summary(records)

        assert (
            "p99 rests on the slowest 11 of them, p99.9 on the slowest 2." in summary
        ), (
            "of a thousand commands, p99 is the 990th: it and the ten slower ones are "
            f"all the tail there is, and the summary must say so:\n{summary}"
        )


class Test_write_timing_records:
    def test_the_timings_file_is_a_header_row_then_one_row_per_record(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "timings.csv"
        records = [
            timing_record(
                engine_sequence_number=1, received_monotonic_ns=100, step_ns=10
            ),
            timing_record(
                engine_sequence_number=2, received_monotonic_ns=200, step_ns=1
            ),
        ]

        write_timing_records(records, path)

        assert path.read_bytes() == (
            b"engine_sequence_number,received_monotonic_ns,dequeued_monotonic_ns,"
            b"decoded_monotonic_ns,journalled_monotonic_ns,matched_monotonic_ns,"
            b"published_monotonic_ns,routed_monotonic_ns,written_monotonic_ns\n"
            b"1,100,110,120,130,140,150,160,170\n"
            b"2,200,201,202,203,204,205,206,207\n"
        )


def time_one_command(
    recorder: TimingRecorder,
    clock: FakeClock,
    *,
    engine_sequence_number: SequenceNumber,
) -> None:
    """One command through every moment up to routed, the clock moving between them."""
    stopwatch = recorder.start()
    received_monotonic_ns = clock.monotonic_ns()
    clock.advance(5_000)
    stopwatch.record_dequeued(received_monotonic_ns)
    clock.advance(1_000)
    stopwatch.record_decoded()
    stopwatch.record_sequenced(engine_sequence_number)
    clock.advance(2_000)
    stopwatch.record_journalled()
    clock.advance(3_000)
    stopwatch.record_matched()
    clock.advance(1_000)
    stopwatch.record_published()
    clock.advance(1_000)
    stopwatch.record_routed()


def timing_record(
    *,
    engine_sequence_number: SequenceNumber,
    received_monotonic_ns: Nanos,
    step_ns: Nanos,
) -> TimingRecord:
    """A record whose moments are `step_ns` apart, from `received_monotonic_ns`."""
    return TimingRecord(
        engine_sequence_number=engine_sequence_number,
        received_monotonic_ns=received_monotonic_ns,
        dequeued_monotonic_ns=received_monotonic_ns + step_ns,
        decoded_monotonic_ns=received_monotonic_ns + 2 * step_ns,
        journalled_monotonic_ns=received_monotonic_ns + 3 * step_ns,
        matched_monotonic_ns=received_monotonic_ns + 4 * step_ns,
        published_monotonic_ns=received_monotonic_ns + 5 * step_ns,
        routed_monotonic_ns=received_monotonic_ns + 6 * step_ns,
        written_monotonic_ns=received_monotonic_ns + 7 * step_ns,
    )
